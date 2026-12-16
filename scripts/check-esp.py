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
"""
import argparse
import hashlib
from pathlib import Path
import re
import sys

KERNEL = 'linux-aurora'
UKI = f'EFI/Linux/omarchy_{KERNEL}.efi'
BRANDING = 'interface_branding: Omarchy Bootloader'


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
    return '; '.join(problems) or None


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('esp', help='the EFI partition contents')
    parser.add_argument('--root-uuid', required=True, help='the root filesystem UUID')
    args = parser.parse_args()
    problem = check(args.esp, args.root_uuid.lower())
    print(f'omarchy esp: boot: {"FAIL: " + problem if problem else "ok"}')
    return 1 if problem else 0


if __name__ == '__main__':
    sys.exit(main())
