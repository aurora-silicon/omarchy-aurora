#!/usr/bin/env python3
"""Move the Omarchy dev inputs to what Omarchy edge publishes for quattro.

Reads omarchy-dev and omarchy-settings-dev from the edge package database named
in sources-dev.lock.json, resolves their pinned quattro commit from
omacom/omarchy-pkgs (pkgbuilds/omarchy-dev/PKGBUILD and
pkgbuilds/omarchy-settings-dev/PKGBUILD), verifies both recipes agree with the
published edge versions and have no unreviewed changes beyond their version
fields, and updates sources-dev.lock.json, packages/omarchy-dev/ and
packages/omarchy-settings-dev/.

  follow-omarchy-dev.py           update the dev lock and PKGBUILDs
  follow-omarchy-dev.py --check   exit 1 and list what is behind edge; change nothing

The scheduled track-omarchy-dev workflow runs it and proposes the result.
"""
import argparse
import importlib.util
import json
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = Path(__file__).resolve().parent
LOCK = ROOT / 'sources-dev.lock.json'
DEV_PACKAGES = ('omarchy-dev', 'omarchy-settings-dev')
VERSION_FIELDS = ('_commit', 'pkgver', 'pkgrel')


def _load_edge_follower():
    spec = importlib.util.spec_from_file_location('follow_omarchy_edge', SCRIPTS / 'follow-omarchy-edge.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_edge = _load_edge_follower()
fetch = _edge.fetch
edge_packages = _edge.edge_packages
default_head = _edge.default_head
git_archive_sha256 = _edge.git_archive_sha256
set_field = _edge.set_field
normalised = _edge.normalised


def parse_recipe_metadata(text, path):
    """Extract _commit, pkgver, pkgrel and the git source sha256 from a PKGBUILD."""
    def single(name):
        matches = re.findall(rf"^{re.escape(name)}=['\"]?([^'\"\s]+)['\"]?\s*$", text, re.MULTILINE)
        if len(matches) != 1:
            raise ValueError(f'{path}: expected one {name}= line, found {len(matches)}')
        return matches[0]

    commit = single('_commit')
    if not re.fullmatch(r'[0-9a-f]{40}', commit):
        raise ValueError(f'{path}: invalid _commit: {commit!r}')
    pkgver = single('pkgver')
    pkgrel = single('pkgrel')
    sums = re.findall(r"^sha256sums=\('([0-9a-f]{64})'\)\s*$", text, re.MULTILINE)
    if len(sums) != 1:
        raise ValueError(f'{path}: expected one git source sha256sum, found {len(sums)}')
    return {'commit': commit, 'pkgver': pkgver, 'pkgrel': pkgrel, 'sha256': sums[0]}


def plan():
    lock = json.loads(LOCK.read_text())
    edge = lock['omarchy']['package_repository'].rstrip('/')
    database = fetch(f'{edge}/omarchy.db')
    packages = edge_packages(database)
    for name in DEV_PACKAGES:
        if name not in packages:
            raise ValueError(f'edge package database does not publish {name}')
    dev_ver, dev_rel = packages['omarchy-dev']
    settings_ver, settings_rel = packages['omarchy-settings-dev']
    if settings_ver != dev_ver:
        raise ValueError(
            f'edge ships omarchy-dev {dev_ver} with omarchy-settings-dev {settings_ver}; wait for both'
        )
    for pkg, rel in (('omarchy-dev', dev_rel), ('omarchy-settings-dev', settings_rel)):
        if not re.fullmatch(r'[0-9]+', rel):
            raise ValueError(f'unexpected non-integer pkgrel on edge for {pkg}: {rel}')

    recipes_repository = lock['recipes']['repository']
    recipes_commit = default_head(recipes_repository)
    recipes = {}
    metadata = {}
    for name in DEV_PACKAGES:
        url = f'https://raw.githubusercontent.com/{recipes_repository}/{recipes_commit}/pkgbuilds/{name}/PKGBUILD'
        recipes[name] = fetch(url).decode()
        metadata[name] = parse_recipe_metadata(recipes[name], f'{recipes_repository}/pkgbuilds/{name}/PKGBUILD')

    if metadata['omarchy-dev']['commit'] != metadata['omarchy-settings-dev']['commit']:
        raise ValueError('omarchy-pkgs dev recipes disagree on _commit; wait for both to align')
    if metadata['omarchy-dev']['pkgver'] != metadata['omarchy-settings-dev']['pkgver']:
        raise ValueError('omarchy-pkgs dev recipes disagree on pkgver; wait for both to align')
    if metadata['omarchy-dev']['sha256'] != metadata['omarchy-settings-dev']['sha256']:
        raise ValueError('omarchy-pkgs dev recipes disagree on sha256sums; wait for both to align')
    if metadata['omarchy-dev']['pkgver'] != dev_ver:
        raise ValueError(
            f"omarchy-pkgs dev recipes are at {metadata['omarchy-dev']['pkgver']} "
            f'while edge publishes {dev_ver}; wait for them to match'
        )

    return {
        'version': dev_ver,
        'commit': metadata['omarchy-dev']['commit'],
        'sha256': metadata['omarchy-dev']['sha256'],
        'rel': {'omarchy-dev': dev_rel, 'omarchy-settings-dev': settings_rel},
        'recipes_commit': recipes_commit,
        'recipes': recipes,
    }


def apply(target, check):
    lock = json.loads(LOCK.read_text())
    changes = []
    if lock['omarchy']['commit'] != target['commit'] or lock['omarchy']['version'] != target['version']:
        changes.append(f"omarchy-dev {lock['omarchy']['version']} -> {target['version']}")
    locked_rels = lock['omarchy'].get('pkgrel', {})
    for name in DEV_PACKAGES:
        if locked_rels.get(name) != target['rel'][name]:
            changes.append(f"{name} pkgrel {locked_rels.get(name)} -> {target['rel'][name]}")
    if check:
        return changes

    recipes_repository = lock['recipes']['repository']
    sha = git_archive_sha256(lock['omarchy']['repository'], target['commit'])
    if sha != target['sha256']:
        raise ValueError(
            f"git archive checksum for {lock['omarchy']['repository']}@{target['commit']} ({sha}) "
            f"differs from omarchy-pkgs ({target['sha256']})"
        )

    for name in DEV_PACKAGES:
        upstream = target['recipes'][name]
        reference_path = ROOT / 'packages' / name / 'PKGBUILD.reference'
        if normalised(upstream) != normalised(reference_path.read_text()):
            raise ValueError(
                f'omarchy-pkgs changed the {name} recipe beyond its version; '
                f'update packages/{name} by hand from {recipes_repository}@{target["recipes_commit"]}'
            )
        reference_path.write_text(upstream)
        path = ROOT / 'packages' / name / 'PKGBUILD'
        values = {
            '_commit': target['commit'],
            'pkgver': target['version'],
            'pkgrel': target['rel'][name] + '.1',
        }
        text = path.read_text()
        for field in VERSION_FIELDS:
            text = set_field(text, field, values[field], path)
        text, count = re.subn(r"(sha256sums=\(')[0-9a-f]{64}('\))", rf'\g<1>{sha}\g<2>', text)
        if count != 1:
            raise ValueError(f'{path}: expected one git source checksum')
        path.write_text(text)

    lock['version'] = target['version']
    lock['omarchy'].update(
        commit=target['commit'],
        version=target['version'],
        pkgrel=dict(target['rel']),
    )
    lock['recipes']['commit'] = target['recipes_commit']
    LOCK.write_text(json.dumps(lock, indent=2) + '\n')
    return changes


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--check', action='store_true', help='report what is behind edge; change nothing')
    args = parser.parse_args()
    target = plan()
    changes = apply(target, args.check)
    summary = f"Omarchy dev (quattro): omarchy-dev {target['version']} ({target['commit'][:8]})"
    print(summary)
    for change in changes:
        print(('behind edge: ' if args.check else 'updated: ') + change)
    if args.check and changes:
        raise SystemExit(1)


if __name__ == '__main__':
    main()
