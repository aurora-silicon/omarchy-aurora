#!/usr/bin/env python3
"""Check the finished installer ESP boots this image through Omarchy's Limine.

ALARM's check-basics.py checks an ESP whose Limine menu aurora-limine-update
writes (ESP/Aurora/limine/state): `protocol: linux` entries for
Aurora/limine/<pkgbase>/Image. In an Omarchy image limine-setup owns the
loader and the menu instead (/var/lib/omarchy/limine.enabled), and every
aurora-boot Limine helper yields to it. Its menu boots one UKI per kernel,
ESP/EFI/Linux/omarchy_<pkgbase>.efi, through `protocol: efi` sub-entries that
limine-entry-tool writes under the Omarchy entry. This checks that menu with
the same bar: Limine in U-Boot's slot, a linux-aurora UKI that exists, matches
the hash the menu pins and boots the image's root with user4k=on.

Limine boots that UKI's own initramfs (its .initrd section), never boot.img's.
aurora-platform's aurora-root hook adds Aurora's first-boot root (conversion,
encryption, unlock) to an initramfs only once /etc/aurora/image-layout exists,
so the UKI must embed those files and the image's exact layout too.

--bundle runs the same checks on a finished filesystem archive
(omarchy-hyprland-filesystems.tar.zst): its ESP, image-layout and image.json.
"""
import argparse
import bz2
import hashlib
import json
import lzma
from pathlib import Path
import re
import stat
import struct
import subprocess
import sys
import tarfile
import tempfile
import zlib

KERNEL = 'linux-aurora'
UKI = f'EFI/Linux/omarchy_{KERNEL}.efi'
EFI_FILE_LIMIT = 64 << 20  # Installer limit per ESP file, in bytes.
BRANDING = 'interface_branding: Omarchy Bootloader'
# What aurora-root's build() adds once /etc/aurora/image-layout exists
# (aurora-platform mkinitcpio/aurora-root), as boot.img's initramfs carries it.
FIRST_BOOT = (
    'etc/aurora/image-layout',
    'usr/lib/aurora/aurora-initrd-root',
    'usr/lib/systemd/system/aurora-initrd-root.service',
    'usr/lib/systemd/system/sysroot.mount.d/aurora-root.conf',
    'usr/lib/systemd/system/initrd.target.wants/aurora-initrd-root.service',
)
CPIO = (b'070701', b'070702')
COMPRESSED = {b'\x28\xb5\x2f\xfd': 'zstd', b'\x1f\x8b': 'gzip', b'\xfd7zXZ\x00': 'xz',
              b'BZh': 'bzip2', b'\x02\x21\x4c\x18': 'lz4', b'\x5d\x00\x00': 'lzma'}
UNREADABLE = (OSError, ValueError, EOFError, subprocess.CalledProcessError, lzma.LZMAError, zlib.error)


def entries(text):
    """Every menu entry, nested or not, with its own key: value options."""
    found, current = [], None
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith('#'):
            continue
        match = re.fullmatch(r'(/+)\+?(.*)', line)
        if match:
            current = {'title': match[2].strip(), 'depth': len(match[1])}
            found.append(current)
            continue
        if current is not None and ':' in line:
            key, value = (part.strip() for part in line.split(':', 1))
            if key != 'comment':
                current[key] = value
    return found


def check(esp, root_uuid):
    esp = Path(esp)
    for path in (esp / 'EFI').rglob('*'):
        if path.suffix.lower() == '.efi' and path.is_file():
            size = path.stat().st_size
            if size > EFI_FILE_LIMIT:
                return (f'{path.relative_to(esp)} is {size} bytes, '
                        f'exceeding the installer limit of 64 MiB ({EFI_FILE_LIMIT} bytes)')
    loader = esp / 'EFI/BOOT/BOOTAA64.EFI'
    if not loader.is_file() or loader.stat().st_size == 0:
        return 'EFI/BOOT/BOOTAA64.EFI is missing'
    data = loader.read_bytes()
    if b'limine.conf' not in data and 'limine.conf'.encode('utf-16-le') not in data:
        return 'EFI/BOOT/BOOTAA64.EFI is not Limine'
    menu = esp / 'limine.conf'
    if not menu.is_file():
        return 'limine.conf is missing from the ESP'
    text = menu.read_text(errors='replace')
    if BRANDING not in text:
        return "limine.conf is not Omarchy's menu"
    ukis = [entry for entry in entries(text)
            if entry.get('protocol') == 'efi' and entry.get('path', '').split('#', 1)[0] == f'boot():/{UKI}']
    if not ukis:
        return f'limine.conf has no protocol: efi entry for boot():/{UKI}'
    target = esp / UKI
    if not target.is_file() or target.stat().st_size == 0:
        return f'{UKI} is missing from the ESP'
    digest = None
    problems = []
    for entry in ukis:
        title = entry['title']
        if 'dtb_path' in entry:
            problems.append(f'{title}: must not set dtb_path')
        pinned = entry['path'].partition('#')[2].lower()
        if pinned:
            digest = digest or hashlib.blake2b(target.read_bytes()).hexdigest()
            if pinned != digest:
                problems.append(f'{title}: {UKI} does not match the BLAKE2B hash the menu pins')
        words = entry.get('cmdline', '').split()
        if root_uuid and f'root=UUID={root_uuid}' not in words:
            problems.append(f'{title}: cmdline is missing root=UUID={root_uuid}')
        if not any(word.startswith('rootflags=') and 'subvol=root' in word[10:].split(',') for word in words):
            problems.append(f'{title}: cmdline is missing rootflags=subvol=root')
        if 'user4k=on' not in words:
            problems.append(f'{title}: cmdline is missing user4k=on')
    if len(ukis) > 1:
        # A rebuild that added an entry instead of updating the image's own.
        problems.append(f'limine.conf has {len(ukis)} entries for boot():/{UKI}; expected one')
    return '; '.join(problems) or None


def pe_section(data, name):
    """The bytes of a PE image's section, or None if it has none."""
    if data[:2] != b'MZ' or len(data) < 0x40:
        raise ValueError('not a PE image')
    header = struct.unpack_from('<I', data, 0x3c)[0]
    if data[header:header + 4] != b'PE\0\0':
        raise ValueError('not a PE image')
    count, = struct.unpack_from('<H', data, header + 6)
    optional, = struct.unpack_from('<H', data, header + 20)
    table = header + 24 + optional
    for index in range(count):
        entry = table + 40 * index
        if entry + 40 > len(data):
            raise ValueError('truncated PE section table')
        if data[entry:entry + 8].rstrip(b'\0') != name:
            continue
        virtual, _, raw, offset = struct.unpack_from('<IIII', data, entry + 8)
        # Raw data is padded to the file alignment; the virtual size is exact.
        size = virtual if 0 < virtual <= raw else raw
        if offset + size > len(data):
            raise ValueError(f'truncated PE section {name.decode()}')
        return data[offset:offset + size]
    return None


def decompress(data, kind):
    """Every consecutive member of one format; returns (output, the rest)."""
    if kind == 'zstd':
        try:
            from compression import zstd
        except ImportError:
            # Python before 3.14: the zstd tool reads every frame to the end.
            return subprocess.run(['zstd', '-dcq'], input=data, stdout=subprocess.PIPE, check=True).stdout, b''
        new = zstd.ZstdDecompressor
    elif kind == 'lz4':
        return subprocess.run(['lz4', '-dcq'], input=data, stdout=subprocess.PIPE, check=True).stdout, b''
    else:
        new = {'gzip': lambda: zlib.decompressobj(31), 'xz': lambda: lzma.LZMADecompressor(lzma.FORMAT_XZ),
               'lzma': lambda: lzma.LZMADecompressor(lzma.FORMAT_ALONE), 'bzip2': bz2.BZ2Decompressor}[kind]
    output = []
    magic = next(key for key, value in COMPRESSED.items() if value == kind)
    while data.startswith(magic):
        decompressor = new()
        output.append(decompressor.decompress(data))
        if not decompressor.eof:
            raise ValueError(f'truncated {kind} data')
        data = decompressor.unused_data
    return b''.join(output), data


def initramfs(data, members=None):
    """path -> (mode, bytes) for an initramfs as the kernel unpacks it:
    newc cpio archives, each plain or compressed, one after another."""
    members = {} if members is None else members
    while data := data.lstrip(b'\0'):
        if data[:6] in CPIO:
            position = 0
            while data[position:position + 6] in CPIO:
                fields = [int(data[position + 6 + 8 * i:position + 14 + 8 * i], 16) for i in range(13)]
                mode, size, length = fields[1], fields[6], fields[11]
                start = position + 110
                name = data[start:start + length - 1].decode()
                body = (start + length + 3) & ~3
                if body + size > len(data):
                    raise ValueError(f'truncated cpio member {name}')
                position = (body + size + 3) & ~3
                if name == 'TRAILER!!!':
                    break
                members[name.lstrip('/').removeprefix('./')] = (mode, data[body:body + size])
            data = data[position:]
            continue
        kind = next((value for key, value in COMPRESSED.items() if data.startswith(key)), None)
        if kind is None:
            raise ValueError('unrecognized initramfs data')
        output, data = decompress(data, kind)
        initramfs(output, members)
    return members


def uki_initramfs(esp):
    section = pe_section((Path(esp) / UKI).read_bytes(), b'.initrd')
    if section is None:
        raise ValueError(f'{UKI} has no .initrd section')
    return initramfs(section)


def check_initrd(esp, layout, members=None):
    """Aurora's first-boot root in the UKI's initramfs, with this image's layout."""
    try:
        members = uki_initramfs(esp) if members is None else members
    except UNREADABLE as error:
        return f'{UKI}: cannot read its initramfs: {error}'
    missing = [path for path in FIRST_BOOT if path not in members]
    if missing:
        return f"{UKI}: initramfs lacks Aurora's first-boot root: {', '.join(missing)}"
    for path in FIRST_BOOT[:-1]:
        if not stat.S_ISREG(members[path][0]):
            return f'{UKI}: initramfs {path} is not a regular file'
    if not stat.S_ISLNK(members[FIRST_BOOT[-1]][0]):
        return f'{UKI}: initramfs {FIRST_BOOT[-1]} is not a symlink'
    if members['etc/aurora/image-layout'][1] != Path(layout).read_bytes():
        return f"{UKI}: initramfs /etc/aurora/image-layout differs from the image's"
    return None


def listing(members):
    """One line per initramfs member: mode, size, path (symlinks with target)."""
    lines = []
    for path, (mode, data) in sorted(members.items()):
        target = ' -> ' + data.decode(errors='replace') if stat.S_ISLNK(mode) else ''
        lines.append(f'{stat.filemode(mode)} {len(data):>10} {path}{target}')
    return '\n'.join(lines) + '\n'


def unpack_bundle(archive, directory):
    """Extract only the ESP, image-layout and image.json from a filesystem
    archive whose .sha256 file matches it."""
    archive = Path(archive)
    expected = Path(str(archive) + '.sha256').read_text().split()[0]
    with archive.open('rb') as stream:
        if hashlib.file_digest(stream, 'sha256').hexdigest() != expected:
            raise ValueError(f'{archive.name} does not match its .sha256')
    wanted, seen = {'image-layout', 'image.json'}, set()
    esp_started = esp_done = False
    with subprocess.Popen(['zstd', '-dcq', str(archive)], stdout=subprocess.PIPE) as process:
        try:
            with tarfile.open(fileobj=process.stdout, mode='r|', bufsize=1 << 20) as tar:
                for member in tar:
                    name = member.name.removeprefix('./')
                    inside = name == 'esp' or name.startswith('esp/')
                    esp_started |= inside
                    esp_done |= esp_started and not inside
                    if inside or name in wanted:
                        member.name = name
                        tar.extract(member, directory, filter='data')
                        seen |= {name} & wanted
                    if esp_done and seen == wanted:
                        break
        finally:
            process.kill()
    if not esp_started or seen != wanted:
        raise ValueError(f'{archive.name} lacks the ESP, image-layout or image.json')
    return Path(directory)


def run(esp, root_uuid, layout, listing_path=None):
    problem = check(esp, root_uuid.lower())
    print(f'omarchy esp: boot: {"FAIL: " + problem if problem else "ok"}')
    if problem:
        return 1
    members, initrd = None, None
    try:
        members = uki_initramfs(esp)
    except UNREADABLE as error:
        initrd = f'{UKI}: cannot read its initramfs: {error}'
    initrd = initrd or check_initrd(esp, layout, members)
    print(f'omarchy esp: uki first-boot initramfs: {"FAIL: " + initrd if initrd else "ok"}')
    if members is not None:
        for path in FIRST_BOOT:
            if path in members:
                mode, data = members[path]
                print(f'  {stat.filemode(mode)} {len(data):>6} {path}')
        if listing_path:
            Path(listing_path).write_text(listing(members))
    return 1 if initrd else 0


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('esp', nargs='?', help='the EFI partition contents')
    parser.add_argument('--root-uuid', help='the root filesystem UUID')
    parser.add_argument('--image-layout', help="the image's /etc/aurora/image-layout")
    parser.add_argument('--bundle', help='check a filesystem archive (.tar.zst) instead')
    parser.add_argument('--initrd-listing', help="write the UKI initramfs' member list here")
    args = parser.parse_args()
    if args.bundle:
        if args.esp or args.root_uuid or args.image_layout:
            parser.error('--bundle reads the ESP, root UUID and layout from the archive')
        with tempfile.TemporaryDirectory() as directory:
            bundle = unpack_bundle(args.bundle, directory)
            root_uuid = json.loads((bundle / 'image.json').read_text())['root_uuid']
            return run(bundle / 'esp', root_uuid, bundle / 'image-layout', args.initrd_listing)
    if not (args.esp and args.root_uuid and args.image_layout):
        parser.error('an ESP, --root-uuid and --image-layout are required')
    return run(args.esp, args.root_uuid, args.image_layout, args.initrd_listing)


if __name__ == '__main__':
    sys.exit(main())
