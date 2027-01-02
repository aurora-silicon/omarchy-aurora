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
import io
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
import threading
import zlib

try:
    from compression import zstd as _zstd
except ImportError:
    _zstd = None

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
MAX_MAGIC = max(6, *(len(key) for key in COMPRESSED))
CHUNK_SIZE = 65536
INITRD_CONTENT = frozenset({'etc/aurora/image-layout'})
UNREADABLE = (OSError, ValueError, EOFError, subprocess.SubprocessError, lzma.LZMAError, zlib.error) + (
    (_zstd.ZstdError,) if _zstd is not None else ()
)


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
            if digest is None:
                with target.open('rb') as stream:
                    digest = hashlib.file_digest(stream, 'blake2b').hexdigest()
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


def pe_section_span(stream, name):
    """The (offset, size) of a PE image's section in a seekable binary stream, or None."""
    stream.seek(0, io.SEEK_END)
    file_size = stream.tell()
    if file_size < 0x40:
        raise ValueError('not a PE image')
    stream.seek(0)
    dos = stream.read(0x40)
    if len(dos) < 0x40 or dos[:2] != b'MZ':
        raise ValueError('not a PE image')
    header = struct.unpack_from('<I', dos, 0x3c)[0]
    if header + 24 > file_size:
        raise ValueError('not a PE image')
    stream.seek(header)
    coff = stream.read(24)
    if len(coff) < 24 or coff[:4] != b'PE\0\0':
        raise ValueError('not a PE image')
    count, = struct.unpack_from('<H', coff, 6)
    optional, = struct.unpack_from('<H', coff, 20)
    table = header + 24 + optional
    if count > 0:
        if table > file_size:
            raise ValueError('truncated PE section table')
        stream.seek(table)
    for _ in range(count):
        entry = stream.read(40)
        if len(entry) < 40:
            raise ValueError('truncated PE section table')
        if entry[:8].rstrip(b'\0') != name:
            continue
        virtual, _, raw, offset = struct.unpack_from('<IIII', entry, 8)
        # Raw data is padded to the file alignment; the virtual size is exact.
        size = virtual if 0 < virtual <= raw else raw
        if offset + size > file_size:
            raise ValueError(f'truncated PE section {name.decode()}')
        return offset, size
    return None


def pe_section(data, name):
    """The bytes of a PE image's section, or None if it has none."""
    if isinstance(data, (bytes, bytearray, memoryview)):
        span = pe_section_span(io.BytesIO(data), name)
        if span is None:
            return None
        offset, size = span
        return bytes(data[offset:offset + size])
    span = pe_section_span(data, name)
    if span is None:
        return None
    offset, size = span
    data.seek(offset)
    return data.read(size)


class _BoundedReader:
    """Read-only binary stream restricted to [offset, offset + size) of stream."""

    def __init__(self, stream, offset, size):
        self._stream = stream
        self._remaining = size
        stream.seek(offset)

    def read(self, n=-1):
        if self._remaining <= 0:
            return b''
        if n is None or n < 0 or n > self._remaining:
            n = self._remaining
        chunk = self._stream.read(n)
        self._remaining -= len(chunk)
        return chunk


class _BufferedStream:
    """Chunked binary reader with peek, pushback, and bounded skipping."""

    def __init__(self, stream):
        self._stream = stream
        self._buf = bytearray()
        self._pos = 0
        self._eof = False

    def _available(self):
        return len(self._buf) - self._pos

    def _compact(self):
        if self._pos > 0:
            if self._pos >= len(self._buf):
                self._buf.clear()
                self._pos = 0
            elif self._pos >= CHUNK_SIZE:
                del self._buf[:self._pos]
                self._pos = 0

    def _fill(self, n):
        while self._available() < n and not self._eof:
            self._compact()
            chunk = self._stream.read(max(CHUNK_SIZE, n - self._available()))
            if not chunk:
                self._eof = True
                break
            self._buf.extend(chunk)

    def peek(self, n):
        self._fill(n)
        return bytes(self._buf[self._pos:self._pos + n])

    def read(self, n=CHUNK_SIZE):
        if n <= 0:
            return b''
        if self._available() == 0:
            if self._eof:
                return b''
            chunk = self._stream.read(n)
            if not chunk:
                self._eof = True
                return b''
            return chunk
        end = min(len(self._buf), self._pos + n)
        out = bytes(self._buf[self._pos:end])
        self._pos = end
        self._compact()
        return out

    def read_exact(self, n):
        if n <= 0:
            return b''
        if n <= CHUNK_SIZE:
            self._fill(n)
            take = min(n, self._available())
            out = bytes(self._buf[self._pos:self._pos + take])
            self._pos += take
            self._compact()
            return out
        chunks = []
        remaining = n
        if self._available() > 0:
            take = min(remaining, self._available())
            chunks.append(bytes(self._buf[self._pos:self._pos + take]))
            self._pos += take
            remaining -= take
            self._compact()
        while remaining > 0 and not self._eof:
            chunk = self._stream.read(min(remaining, CHUNK_SIZE))
            if not chunk:
                self._eof = True
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        return b''.join(chunks)

    def skip_exact(self, n):
        """Skip up to n bytes in fixed-size chunks; return True if all n bytes existed."""
        remaining = n
        if self._available() > 0:
            take = min(remaining, self._available())
            self._pos += take
            remaining -= take
            self._compact()
        while remaining > 0 and not self._eof:
            chunk = self._stream.read(min(remaining, CHUNK_SIZE))
            if not chunk:
                self._eof = True
                break
            remaining -= len(chunk)
        return remaining == 0

    def skip_zeros(self):
        """Advance past any leading NUL bytes."""
        while True:
            if self._available() == 0:
                self._fill(1)
                if self._available() == 0:
                    return
            view = self._buf[self._pos:]
            stripped = view.lstrip(b'\0')
            self._pos += len(view) - len(stripped)
            self._compact()
            if stripped:
                return

    def unread(self, data):
        if not data:
            return
        if self._pos >= len(data):
            self._pos -= len(data)
            self._buf[self._pos:self._pos + len(data)] = data
        else:
            remaining = self._buf[self._pos:]
            self._buf = bytearray(data)
            self._buf.extend(remaining)
            self._pos = 0


class _ZlibStream:
    """Stream consecutive gzip members from a _BufferedStream."""

    def __init__(self, source, magic):
        self._source = source
        self._magic = magic
        self._decomp = None
        self._pending = b''
        self._done = False

    def read(self, n=CHUNK_SIZE):
        if self._done or n <= 0:
            return b''
        while True:
            if self._decomp is None:
                if self._source.peek(len(self._magic)) != self._magic:
                    self._done = True
                    return b''
                self._decomp = zlib.decompressobj(31)
                self._pending = b''
            if self._pending:
                inp = self._pending
                self._pending = b''
            else:
                inp = self._source.read(CHUNK_SIZE)
                if not inp:
                    raise ValueError('truncated gzip data')
            out = self._decomp.decompress(inp, n)
            self._pending = self._decomp.unconsumed_tail
            if self._decomp.eof:
                if self._decomp.unused_data:
                    self._source.unread(self._decomp.unused_data)
                self._decomp = None
                self._pending = b''
            if out:
                return out


class _NeedsInputStream:
    """Stream consecutive frames for decompressors with needs_input/eof/unused_data."""

    def __init__(self, source, kind, magic, factory):
        self._source = source
        self._kind = kind
        self._magic = magic
        self._factory = factory
        self._decomp = None
        self._done = False

    def read(self, n=CHUNK_SIZE):
        if self._done or n <= 0:
            return b''
        while True:
            if self._decomp is None:
                if self._source.peek(len(self._magic)) != self._magic:
                    self._done = True
                    return b''
                self._decomp = self._factory()
            if self._decomp.needs_input:
                inp = self._source.read(CHUNK_SIZE)
                if not inp:
                    raise ValueError(f'truncated {self._kind} data')
            else:
                inp = b''
            out = self._decomp.decompress(inp, max_length=n)
            if self._decomp.eof:
                if self._decomp.unused_data:
                    self._source.unread(self._decomp.unused_data)
                self._decomp = None
            if out:
                return out


def _feed_zstd_frames(source, write, stop):
    """Stream consecutive RFC 8878 zstd frames from source, leaving trailing bytes unread."""
    magic = b'\x28\xb5\x2f\xfd'
    while not stop() and source.peek(4) == magic:
        write(source.read_exact(4))
        fhd_bytes = source.read_exact(1)
        if len(fhd_bytes) < 1:
            raise ValueError('truncated zstd data')
        write(fhd_bytes)
        fhd = fhd_bytes[0]
        if fhd & 0x08:  # RFC 8878 section 3.1.1.1.1: Reserved_bit must be 0.
            raise ValueError('corrupted zstd frame')
        fcs_flag = fhd >> 6
        single_segment = (fhd >> 5) & 1
        checksum_flag = (fhd >> 2) & 1
        dict_id_flag = fhd & 3
        header_len = (0 if single_segment else 1) + (0, 1, 2, 4)[dict_id_flag] + (
            1 if single_segment else 0, 2, 4, 8
        )[fcs_flag]
        if header_len:
            header = source.read_exact(header_len)
            if len(header) < header_len:
                raise ValueError('truncated zstd data')
            write(header)
        while not stop():
            block_header = source.read_exact(3)
            if len(block_header) < 3:
                raise ValueError('truncated zstd data')
            write(block_header)
            header_val = block_header[0] | (block_header[1] << 8) | (block_header[2] << 16)
            last_block = header_val & 1
            block_type = (header_val >> 1) & 3
            block_size = header_val >> 3
            if block_type == 3:
                raise ValueError('corrupted zstd frame')
            remaining = 1 if block_type == 1 else block_size
            while remaining > 0 and not stop():
                chunk = source.read(min(remaining, CHUNK_SIZE))
                if not chunk:
                    raise ValueError('truncated zstd data')
                write(chunk)
                remaining -= len(chunk)
            if stop():
                return
            if last_block:
                break
        if checksum_flag and not stop():
            checksum = source.read_exact(4)
            if len(checksum) < 4:
                raise ValueError('truncated zstd data')
            write(checksum)


class _SubprocessDecompressStream:
    """Stream decompression through an external CLI tool (lz4, or zstd before Python 3.14)."""

    def __init__(self, source, cmd, feed_fn=None):
        self._cmd = cmd
        self._feed_fn = feed_fn
        self._proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        self._feed_error = None
        self._done = False
        self._eof = False
        self._feeder = threading.Thread(target=self._feed, args=(source,), daemon=True)
        self._feeder.start()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False

    def _feed(self, source):
        try:
            if self._feed_fn is not None:
                self._feed_fn(source, self._proc.stdin.write, lambda: self._done)
            else:
                while not self._done:
                    chunk = source.read(CHUNK_SIZE)
                    if not chunk or self._done:
                        break
                    self._proc.stdin.write(chunk)
        except BrokenPipeError:
            pass
        except Exception as exc:
            self._feed_error = exc
        finally:
            try:
                self._proc.stdin.close()
            except OSError:
                pass

    def read(self, n=CHUNK_SIZE):
        if self._done or n <= 0:
            return b''
        chunk = self._proc.stdout.read(n)
        if chunk:
            return chunk
        self._eof = True
        self.close()
        if self._feed_error is not None:
            raise self._feed_error
        if self._proc.returncode != 0:
            raise subprocess.CalledProcessError(self._proc.returncode, self._cmd)
        return b''

    def close(self):
        if not self._done:
            self._done = True
            try:
                self._proc.stdout.close()
            except OSError:
                pass
            if self._eof:
                self._feeder.join(timeout=5)
                try:
                    self._proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    self._proc.kill()
                    self._proc.wait()
                    raise
            else:
                if self._proc.poll() is None:
                    self._proc.kill()
                self._proc.wait()
                self._feeder.join(timeout=5)


def _decompress_stream(source, kind):
    magic = next(key for key, value in COMPRESSED.items() if value == kind)
    if kind == 'zstd':
        if _zstd is None:
            return _SubprocessDecompressStream(source, ['zstd', '-dcq'], _feed_zstd_frames)
        return _NeedsInputStream(source, kind, magic, _zstd.ZstdDecompressor)
    if kind == 'lz4':
        return _SubprocessDecompressStream(source, ['lz4', '-dcq'])
    if kind == 'gzip':
        return _ZlibStream(source, magic)
    factories = {
        'xz': lambda: lzma.LZMADecompressor(lzma.FORMAT_XZ),
        'lzma': lambda: lzma.LZMADecompressor(lzma.FORMAT_ALONE),
        'bzip2': bz2.BZ2Decompressor,
    }
    return _NeedsInputStream(source, kind, magic, factories[kind])


def decompress(data, kind):
    """Every consecutive member of one format; returns (output, the rest)."""
    source = _BufferedStream(io.BytesIO(data))
    stream = _decompress_stream(source, kind)
    try:
        chunks = []
        while chunk := stream.read(CHUNK_SIZE):
            chunks.append(chunk)
    finally:
        if hasattr(stream, 'close'):
            stream.close()
    rest = []
    while chunk := source.read(CHUNK_SIZE):
        rest.append(chunk)
    return b''.join(chunks), b''.join(rest)


def _member_meta(entry):
    """Return (mode, size, data_or_None) for either (mode, bytes) or (mode, size, data)."""
    if len(entry) == 2:
        mode, data = entry
        return mode, len(data), data
    return entry


def initramfs(data, members=None, *, keep=None):
    """path -> (mode, bytes) or (mode, size, data) when keep is given, for an
    initramfs as the kernel unpacks it: newc cpio archives, each plain or
    compressed, one after another."""
    members = {} if members is None else members
    if isinstance(data, _BufferedStream):
        source = data
    elif isinstance(data, (bytes, bytearray, memoryview)):
        source = _BufferedStream(io.BytesIO(data))
    else:
        source = _BufferedStream(data)
    while True:
        source.skip_zeros()
        head = source.peek(MAX_MAGIC)
        if not head:
            break
        if head[:6] in CPIO:
            while source.peek(6) in CPIO:
                header = source.read_exact(110)
                if len(header) < 110:
                    raise ValueError('truncated cpio member')
                fields = [int(header[6 + 8 * i:14 + 8 * i], 16) for i in range(13)]
                mode, size, length = fields[1], fields[6], fields[11]
                if length == 0:
                    raise ValueError('invalid cpio name length')
                name_raw = source.read_exact(length)
                if len(name_raw) < length:
                    raise ValueError('truncated cpio member')
                name = name_raw[:-1].decode()
                name_pad = (-(110 + length)) & 3
                if name_pad and not source.skip_exact(name_pad):
                    raise ValueError(f'truncated cpio member {name}')
                body_pad = (-size) & 3
                if name == 'TRAILER!!!':
                    if size and not source.skip_exact(size):
                        raise ValueError(f'truncated cpio member {name}')
                    if body_pad:
                        source.skip_exact(body_pad)
                    break
                path = name.lstrip('/').removeprefix('./')
                if keep is None:
                    body = source.read_exact(size)
                    if len(body) < size:
                        raise ValueError(f'truncated cpio member {name}')
                    members[path] = (mode, body)
                elif stat.S_ISLNK(mode) or path in keep:
                    body = source.read_exact(size)
                    if len(body) < size:
                        raise ValueError(f'truncated cpio member {name}')
                    members[path] = (mode, size, body)
                else:
                    if size and not source.skip_exact(size):
                        raise ValueError(f'truncated cpio member {name}')
                    members[path] = (mode, size, None)
                if body_pad:
                    source.skip_exact(body_pad)
            continue
        kind = next((value for key, value in COMPRESSED.items() if head.startswith(key)), None)
        if kind is None:
            raise ValueError('unrecognized initramfs data')
        decompressed = _decompress_stream(source, kind)
        try:
            initramfs(decompressed, members, keep=keep)
        finally:
            if hasattr(decompressed, 'close'):
                decompressed.close()
    return members


def uki_initramfs(esp, *, keep=None):
    with (Path(esp) / UKI).open('rb') as stream:
        span = pe_section_span(stream, b'.initrd')
        if span is None:
            raise ValueError(f'{UKI} has no .initrd section')
        offset, size = span
        return initramfs(_BoundedReader(stream, offset, size), keep=keep)


def check_initrd(esp, layout, members=None):
    """Aurora's first-boot root in the UKI's initramfs, with this image's layout."""
    try:
        members = uki_initramfs(esp, keep=INITRD_CONTENT) if members is None else members
    except UNREADABLE as error:
        return f'{UKI}: cannot read its initramfs: {error}'
    missing = [path for path in FIRST_BOOT if path not in members]
    if missing:
        return f"{UKI}: initramfs lacks Aurora's first-boot root: {', '.join(missing)}"
    for path in FIRST_BOOT[:-1]:
        mode, _, _ = _member_meta(members[path])
        if not stat.S_ISREG(mode):
            return f'{UKI}: initramfs {path} is not a regular file'
    wants_mode, _, _ = _member_meta(members[FIRST_BOOT[-1]])
    if not stat.S_ISLNK(wants_mode):
        return f'{UKI}: initramfs {FIRST_BOOT[-1]} is not a symlink'
    _, _, layout_data = _member_meta(members['etc/aurora/image-layout'])
    if layout_data != Path(layout).read_bytes():
        return f"{UKI}: initramfs /etc/aurora/image-layout differs from the image's"
    return None


def listing(members):
    """One line per initramfs member: mode, size, path (symlinks with target)."""
    lines = []
    for path, entry in sorted(members.items()):
        mode, size, data = _member_meta(entry)
        target = ' -> ' + data.decode(errors='replace') if stat.S_ISLNK(mode) and data is not None else ''
        lines.append(f'{stat.filemode(mode)} {size:>10} {path}{target}')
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
        members = uki_initramfs(esp, keep=INITRD_CONTENT)
    except UNREADABLE as error:
        initrd = f'{UKI}: cannot read its initramfs: {error}'
    initrd = initrd or check_initrd(esp, layout, members)
    print(f'omarchy esp: uki first-boot initramfs: {"FAIL: " + initrd if initrd else "ok"}')
    if members is not None:
        for path in FIRST_BOOT:
            if path in members:
                mode, size, _ = _member_meta(members[path])
                print(f'  {stat.filemode(mode)} {size:>6} {path}')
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
