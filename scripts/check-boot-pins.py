#!/usr/bin/env python3
"""Refuse an image whose boot chain is not the one this repository pins.

  check-boot-pins.py --root ROOT
  check-boot-pins.py --boot-bin ESP/m1n1/boot.bin

--root compares the installed uboot-aurora and linux-aurora versions (the
image's pacman database) with sources/alarm-package-versions.json, the signed
ALARM snapshot's versions. A snapshot that does not carry the pinned packages
installs older ones without an error from pacman; this check turns that into a
failed build, also when the package is missing.

--boot-bin reads the U-Boot banner from the composed Stage 2 (the gzip members
after aura and the device trees) and requires its -g<commit> to be the
uboot-aurora commit in sources.json (ALARM's sources.json at the locked
commit). The Stage 2 layout and banner come from the locked ALARM producer's
updater, inputs/alarm/packages/update-aura/bootchain.py, the code that
composed the file.
"""
import argparse
import importlib.util
import json
from pathlib import Path
import re
import sys
import zlib

ROOT = Path(__file__).resolve().parents[1]
BOOTCHAIN = ROOT / 'inputs/alarm/packages/update-aura/bootchain.py'
PINNED_PACKAGES = ('uboot-aurora', 'linux-aurora')
UBOOT_COMMIT = re.compile(r'-g([0-9a-f]{7,40})(?![0-9a-zA-Z])')


class Mismatch(Exception):
    pass


def bootchain(path=BOOTCHAIN):
    spec = importlib.util.spec_from_file_location('bootchain', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def pinned_versions(repo=ROOT):
    return json.loads((repo / 'sources/alarm-package-versions.json').read_text())


def pinned_uboot_commit(repo=ROOT):
    return json.loads((repo / 'sources.json').read_text())['uboot-aurora']['commit']


def installed_versions(root):
    """{package: version} of the packages in ROOT's pacman database."""
    found = {}
    for desc in sorted((Path(root) / 'var/lib/pacman/local').glob('*/desc')):
        key, fields = None, {}
        for line in desc.read_text().splitlines():
            if line.startswith('%') and line.endswith('%'):
                key = line.strip('%')
            elif line and key and key not in fields:
                fields[key] = line
        if 'NAME' in fields:
            found[fields['NAME']] = fields.get('VERSION')
    return found


def check_packages(root, repo=ROOT):
    pinned = pinned_versions(repo)
    installed = installed_versions(root)
    problems = []
    for package in PINNED_PACKAGES:
        want = pinned[package]
        have = installed.get(package)
        if have is None:
            problems.append(f'{package} is not installed (pinned {want})')
        elif have != want:
            problems.append(f'{package} {have} is installed, but sources/alarm-package-versions.json pins {want}')
    if problems:
        raise Mismatch('; '.join(problems))
    return {p: installed[p] for p in PINNED_PACKAGES}


def gzip_members(data, start):
    """Every gzip member from `start` on, decompressed, until the data ends."""
    out = []
    while data[start:start + 2] == b'\x1f\x8b':
        stream = zlib.decompressobj(wbits=31)
        try:
            out.append(stream.decompress(data[start:]))
        except zlib.error:
            break
        if not stream.eof:
            break
        start = len(data) - len(stream.unused_data)
    return out


def stage2_uboot_version(image, chain):
    """The U-Boot banner version in a composed Stage 2, or None."""
    trees = chain.stage2_dtbs(image)
    if not trees:
        return None
    blob = b''.join(trees)
    offset = image.find(blob)
    if offset < 0:
        return None
    for member in gzip_members(image, offset + len(blob)):
        version = chain.uboot_version(member)
        if version:
            return version
    return None


def check_boot_bin(path, repo=ROOT, chain=None):
    pinned = pinned_uboot_commit(repo)
    version = stage2_uboot_version(Path(path).read_bytes(), chain or bootchain())
    if version is None:
        raise Mismatch(f'{path} carries no U-Boot banner after its device trees')
    match = UBOOT_COMMIT.search(version)
    if not match:
        raise Mismatch(f'{path}: U-Boot {version} names no source commit')
    if not pinned.startswith(match[1]):
        raise Mismatch(f'{path}: U-Boot {version} was built from {match[1]}, '
                       f'but sources.json pins uboot-aurora {pinned[:12]}')
    return version


def main(argv=None, chain=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--root', help='the image root (its pacman database)')
    parser.add_argument('--boot-bin', help="the image's ESP m1n1/boot.bin")
    parser.add_argument('--bootchain', type=Path, default=BOOTCHAIN, help='the Stage 2 updater (bootchain.py)')
    args = parser.parse_args(argv)
    if not args.root and not args.boot_bin:
        parser.error('--root or --boot-bin required')
    try:
        if args.root:
            for package, version in check_packages(args.root).items():
                print(f'boot pins: {package} {version} matches the signed ALARM snapshot')
        if args.boot_bin:
            version = check_boot_bin(args.boot_bin, chain=chain or bootchain(args.bootchain))
            print(f'boot pins: {args.boot_bin} carries U-Boot {version}')
    except (Mismatch, OSError, KeyError, ValueError) as error:
        print(f'boot pins: {error}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
