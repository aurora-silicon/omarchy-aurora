#!/usr/bin/env python3
"""Prove the overlay is desktop/platform software, never a replacement hardware stack."""
import argparse
from pathlib import Path
import subprocess
from pkgrel import parse_pkgrel, pkgrel_key, read_pkgrel

ROOT = Path(__file__).resolve().parents[1]
EXPECTED = {'omarchy', 'omarchy-settings', 'omarchy-mac', 'omarchy-aurora'}
FORBIDDEN = ('usr/lib/modules/', 'boot/', 'usr/share/aura/', 'usr/lib/aurora/aurora-firstboot')


def verify_pkgrel(name, full_version, expected_revision, source_packages=ROOT / 'packages'):
    """Verify a built package's pkgrel carries the expected monotonic build revision."""
    _, sep, rel = full_version.rpartition('-')
    if sep != '-':
        raise ValueError(f'{name}: malformed pkgver in .PKGINFO: {full_version!r}')
    major, minor = parse_pkgrel(rel)
    if minor != expected_revision:
        raise ValueError(f'{name}: built pkgrel {rel} does not carry expected build revision {expected_revision}')
    base_rel = read_pkgrel(Path(source_packages) / name / 'PKGBUILD')
    base_major, _ = parse_pkgrel(base_rel)
    if major != base_major:
        raise ValueError(f'{name}: built pkgrel major {major} differs from base pkgrel {base_rel}')
    if pkgrel_key(rel) <= pkgrel_key(base_rel):
        raise ValueError(f'{name}: built pkgrel {rel} does not exceed base pkgrel {base_rel}')


def check(directory, expected_revision=None, source_packages=ROOT / 'packages'):
    names = set()
    for package in sorted(directory.glob('*.pkg.tar.*')):
        info = subprocess.check_output(['bsdtar', '-xOf', str(package), '.PKGINFO'], text=True)
        name = next(line[10:] for line in info.splitlines() if line.startswith('pkgname = '))
        if name not in EXPECTED or name in names:
            raise ValueError('unexpected or repeated desktop package: ' + name)
        names.add(name)
        if expected_revision is not None:
            full_version = next(line[9:] for line in info.splitlines() if line.startswith('pkgver = '))
            verify_pkgrel(name, full_version, expected_revision, source_packages)
        files = [name.removeprefix('./') for name in subprocess.check_output(
            ['bsdtar', '-tf', str(package)], text=True).splitlines()]
        if any(path.startswith(FORBIDDEN) for path in files):
            raise ValueError('overlay attempts to replace boot/kernel files: ' + name)
        if name == 'omarchy-settings' and any(path in files for path in (
                'etc/mkinitcpio.conf.d/omarchy_hooks.conf', 'etc/mkinitcpio.conf.d/00-omarchy-hooks.conf')):
            raise ValueError('Omarchy initramfs would replace Aurora hooks')
    if names != EXPECTED:
        raise ValueError('incomplete desktop package set')
    print('Four desktop/platform packages verified; Aurora hardware/boot ownership preserved')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path)
    parser.add_argument('--expected-revision', type=int, default=None,
                        help='require every built package pkgrel to carry this monotonic build revision')
    args = parser.parse_args()
    check(args.directory, expected_revision=args.expected_revision)
