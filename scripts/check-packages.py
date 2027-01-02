#!/usr/bin/env python3
"""Prove the overlay is desktop/platform software, never a replacement hardware stack."""
import argparse
from pathlib import Path
import subprocess
from pkgrel import parse_pkgrel, pkgrel_key, read_pkgrel

ROOT = Path(__file__).resolve().parents[1]
EXPECTED_BY_TRACK = {
    'testing': {'omarchy', 'omarchy-settings', 'omarchy-mac', 'omarchy-aurora'},
    'dev': {'omarchy-dev', 'omarchy-settings-dev'},
}
EXPECTED = EXPECTED_BY_TRACK['testing']
FORBIDDEN = ('usr/lib/modules/', 'boot/', 'usr/share/aura/', 'usr/lib/aurora/aurora-firstboot')
FORBIDDEN_SETTINGS_EXACT = (
    'etc/mkinitcpio.conf.d/omarchy_hooks.conf',
    'etc/mkinitcpio.conf.d/00-omarchy-hooks.conf',
)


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


def check(directory, expected_revision=None, source_packages=ROOT / 'packages', track='testing'):
    if track not in EXPECTED_BY_TRACK:
        raise ValueError(f'unknown package track: {track!r}')
    expected = EXPECTED_BY_TRACK[track]
    names = set()
    for package in sorted(directory.glob('*.pkg.tar.*')):
        info = subprocess.check_output(['bsdtar', '-xOf', str(package), '.PKGINFO'], text=True)
        info_lines = info.splitlines()
        name = next(line[10:] for line in info_lines if line.startswith('pkgname = '))
        if name not in expected or name in names:
            raise ValueError('unexpected or repeated desktop package: ' + name)
        names.add(name)
        if expected_revision is not None:
            full_version = next(line[9:] for line in info_lines if line.startswith('pkgver = '))
            verify_pkgrel(name, full_version, expected_revision, source_packages)
        provides = {line.removeprefix('provides = ') for line in info_lines if line.startswith('provides = ')}
        conflicts = {line.removeprefix('conflict = ') for line in info_lines if line.startswith('conflict = ')}
        if name == 'omarchy-dev':
            if 'omarchy' not in provides or 'omarchy' not in conflicts:
                raise ValueError('omarchy-dev must provide and conflict with omarchy')
        if name == 'omarchy-settings-dev':
            if 'omarchy-settings' not in provides or 'omarchy-settings' not in conflicts:
                raise ValueError('omarchy-settings-dev must provide and conflict with omarchy-settings')
            if 'omarchy-mkinitcpio-hooks-baseline' in provides:
                raise ValueError('omarchy-settings-dev must not advertise omarchy-mkinitcpio-hooks-baseline')
        files = [entry.removeprefix('./') for entry in subprocess.check_output(
            ['bsdtar', '-tf', str(package)], text=True).splitlines()]
        if any(path.startswith(FORBIDDEN) for path in files):
            raise ValueError('overlay attempts to replace boot/kernel files: ' + name)
        if name in ('omarchy-settings', 'omarchy-settings-dev'):
            if any(path in FORBIDDEN_SETTINGS_EXACT for path in files):
                raise ValueError('Omarchy initramfs would replace Aurora hooks')
            if any(path.startswith('etc/limine-entry-tool.d/omarchy-') and path.endswith('.conf') for path in files):
                raise ValueError('Omarchy Limine drop-ins would replace Aurora boot settings')
    if names != expected:
        raise ValueError('incomplete desktop package set')
    label = 'Four desktop/platform' if track == 'testing' else 'Two dev desktop'
    print(f'{label} packages verified; Aurora hardware/boot ownership preserved')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path)
    parser.add_argument('--track', choices=tuple(EXPECTED_BY_TRACK), default='testing',
                        help='package track to validate (default: testing)')
    parser.add_argument('--expected-revision', type=int, default=None,
                        help='require every built package pkgrel to carry this monotonic build revision')
    args = parser.parse_args()
    check(args.directory, expected_revision=args.expected_revision, track=args.track)
