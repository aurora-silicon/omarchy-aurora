#!/usr/bin/env python3
"""Stamp a pacman-monotonic build revision onto staged PKGBUILD pkgrel values.

Checked-in PKGBUILDs carry the upstream/base release (e.g. ``1.1`` for
edge-tracked packages, ``2`` for ``omarchy-aurora``). During packaging, this
stamps the repository's monotonic git commit count as the single dotted
sub-release (``<major>.<commit_count>``), which:

- conforms to makepkg's ``integer[.integer]`` pkgrel grammar (one dot at most),
- sorts strictly after the upstream release ``<major>`` and the base PKGBUILD
  ``pkgrel``, and strictly before the next upstream release ``<major + 1>``,
- increases monotonically on every new commit merged to ``main`` without manual
  PKGBUILD edits, and never resets when ``follow-omarchy-edge.py`` refreshes
  upstream inputs.
"""
import argparse
from pathlib import Path
import re
import subprocess
import sys

EXPECTED_PACKAGES = ('omarchy-settings', 'omarchy', 'omarchy-mac', 'omarchy-aurora')
DEV_PACKAGES = ('omarchy-settings-dev', 'omarchy-dev')
TRACK_PACKAGES = {
    'testing': EXPECTED_PACKAGES,
    'dev': DEV_PACKAGES,
}
PKGREL_RE = re.compile(r'^([0-9]+)(?:\.([0-9]+))?$')
PKGREL_LINE_RE = re.compile(r"""^pkgrel=['"]?([^'"\s]+)['"]?\s*$""", re.MULTILINE)


def parse_pkgrel(value):
    """Parse a makepkg pkgrel into (major, minor_or_None)."""
    match = PKGREL_RE.fullmatch(value)
    if not match:
        raise ValueError(f'invalid makepkg pkgrel (expected integer[.integer]): {value!r}')
    major, minor = match.groups()
    return int(major), (None if minor is None else int(minor))


def pkgrel_key(value):
    """Order key matching pacman/libalpm vercmp for valid makepkg pkgrels."""
    major, minor = parse_pkgrel(value)
    return (major, -1 if minor is None else minor)


def stamped_pkgrel(base, revision):
    """Compute <major>.<revision> and verify it strictly exceeds base."""
    if not isinstance(revision, int) or isinstance(revision, bool) or revision < 1:
        raise ValueError(f'build revision must be a positive integer: {revision!r}')
    major, _ = parse_pkgrel(base)
    result = f'{major}.{revision}'
    if pkgrel_key(result) <= pkgrel_key(base):
        raise ValueError(f'build revision {revision} does not exceed base pkgrel {base}')
    return result


def read_pkgrel(pkgbuild):
    """Read and validate the single pkgrel= declaration from a PKGBUILD."""
    text = Path(pkgbuild).read_text()
    matches = PKGREL_LINE_RE.findall(text)
    if len(matches) != 1:
        raise ValueError(f'{pkgbuild}: expected one pkgrel= line, found {len(matches)}')
    value = matches[0]
    parse_pkgrel(value)
    return value


def git_revision(repo):
    """Return the full git commit count at HEAD, refusing shallow checkouts."""
    repo_path = Path(repo).resolve()
    git = ['git', '-c', 'safe.directory=*', '-C', str(repo_path)]
    shallow = subprocess.check_output(git + ['rev-parse', '--is-shallow-repository'], text=True).strip()
    if shallow != 'false':
        raise ValueError(f'{repo_path}: shallow git checkout cannot compute a monotonic pkgrel '
                         '(check out full history with fetch-depth: 0)')
    count_text = subprocess.check_output(git + ['rev-list', '--count', 'HEAD'], text=True).strip()
    if not re.fullmatch(r'[0-9]+', count_text) or int(count_text) < 1:
        raise ValueError(f'{repo_path}: unexpected git commit count: {count_text!r}')
    return int(count_text)


def stamp_pkgbuild(pkgbuild, revision):
    """Rewrite the staged PKGBUILD's pkgrel in place and return (base, stamped)."""
    path = Path(pkgbuild)
    text = path.read_text()
    base = read_pkgrel(path)
    stamped = stamped_pkgrel(base, revision)
    updated, count = PKGREL_LINE_RE.subn(f'pkgrel={stamped}', text)
    if count != 1:
        raise ValueError(f'{path}: expected one pkgrel= line, replaced {count}')
    path.write_text(updated)
    return base, stamped


def stamp_packages(packages_dir, revision, names=EXPECTED_PACKAGES):
    """Stamp all expected PKGBUILDs under a staged packages directory."""
    directory = Path(packages_dir)
    results = {}
    for name in names:
        pkgbuild = directory / name / 'PKGBUILD'
        if not pkgbuild.is_file():
            raise ValueError(f'missing staged PKGBUILD: {pkgbuild}')
        results[name] = stamp_pkgbuild(pkgbuild, revision)
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--repo', type=Path, required=True, help='git checkout root with full history')
    parser.add_argument('--print-revision', action='store_true',
                        help='print only the numeric build revision on stdout and log the summary on stderr')
    parser.add_argument('--track', choices=tuple(TRACK_PACKAGES), default='testing',
                        help='package track to stamp under <packages> (default: testing)')
    parser.add_argument('packages', type=Path, help='staged copy of packages/ to stamp')
    args = parser.parse_args()
    if args.packages.resolve() == (args.repo.resolve() / 'packages'):
        parser.error('refusing to stamp pkgrel in place inside the source tree; pass the staged copy')
    revision = git_revision(args.repo)
    stamped = stamp_packages(args.packages, revision, names=TRACK_PACKAGES[args.track])
    summary = (f'Stamped build revision {revision}: '
               + ', '.join(f'{name} {base}->{new}' for name, (base, new) in sorted(stamped.items())))
    if args.print_revision:
        print(summary, file=sys.stderr)
        print(revision)
    else:
        print(summary)


if __name__ == '__main__':
    main()
