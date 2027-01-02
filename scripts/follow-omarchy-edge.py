#!/usr/bin/env python3
"""Move the Omarchy inputs to what Omarchy edge publishes now.

Nobody edits the Omarchy versions by hand. This reads the edge package
database named in sources.lock.json, takes the versions edge ships for
omarchy, omarchy-settings and omarchy-mac, resolves each to the source it is
built from (omacom/omarchy's release tag v<version>; for omarchy-mac the commit
that omarchy-pkgs' recipe names, as edge moves it without a new tag), and
writes every place that records them: the lock,
sources/omarchy.db, and the version fields of packages/*/PKGBUILD and the
upstream recipe copies (PKGBUILD.reference, kept verbatim). Checked-in Aurora
PKGBUILDs keep edge's pkgver and append .1 to its pkgrel as the base release;
scripts/build-packages replaces the sub-release with the monotonic git commit
count during packaging so every rebuild on main sorts after edge and after
earlier Aurora builds.

If omarchy-pkgs' recipe for omarchy or omarchy-settings changed in anything
but those version fields, the Aurora PKGBUILDs need a reviewed edit, and this
stops instead of guessing.

  follow-omarchy-edge.py           update the files
  follow-omarchy-edge.py --check   exit 1 and list what is behind edge; change nothing

The scheduled track-omarchy-edge workflow runs it and proposes the result.
"""
import argparse
import hashlib
import io
import json
from pathlib import Path
import re
import subprocess
import tarfile
import tempfile
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
LOCK = ROOT / 'sources.lock.json'
DATABASE = ROOT / 'sources/omarchy.db'
VERSION_FIELDS = ('_tag', '_commit', 'pkgver', 'pkgrel')


def fetch(url):
    if not url.startswith('https://'):
        raise ValueError(f'refusing a non-HTTPS input: {url}')
    request = urllib.request.Request(url, headers={'User-Agent': 'omarchy-aurora-follow-edge'})
    with urllib.request.urlopen(request, timeout=60) as response:
        return response.read()


def edge_packages(database):
    """{name: (pkgver, pkgrel)} from a pacman sync database."""
    packages = {}
    if database[:4] == b'\x28\xb5\x2f\xfd':
        # zstd, which tarfile reads only from Python 3.14.
        database = subprocess.run(['zstd', '-dc'], input=database, check=True, capture_output=True).stdout
    with tarfile.open(fileobj=io.BytesIO(database)) as archive:
        for member in archive.getmembers():
            if not member.name.endswith('/desc'):
                continue
            fields, key = {}, None
            for line in archive.extractfile(member).read().decode().splitlines():
                if line.startswith('%') and line.endswith('%'):
                    key = line.strip('%')
                    fields[key] = []
                elif line and key:
                    fields[key].append(line)
            name, version = fields['NAME'][0], fields['VERSION'][0]
            pkgver, _, pkgrel = version.rpartition('-')
            packages[name] = (pkgver, pkgrel)
    return packages


def omarchy_tag(pkgver):
    match = re.fullmatch(r'(\d+\.\d+\.\d+)(?:(rc|beta|alpha)(\d+))?', pkgver)
    if not match:
        raise ValueError(f'unexpected Omarchy version on edge: {pkgver}')
    base, kind, number = match.groups()
    return f'v{base}-{kind}{number}' if kind else f'v{base}'


def peeled_tag(repository, tag):
    out = subprocess.check_output(['git', 'ls-remote', f'https://github.com/{repository}.git',
                                   f'refs/tags/{tag}', f'refs/tags/{tag}^{{}}'], text=True)
    refs = dict(reversed(line.split('\t')) for line in out.splitlines())
    commit = refs.get(f'refs/tags/{tag}^{{}}') or refs.get(f'refs/tags/{tag}')
    if not commit or not re.fullmatch('[0-9a-f]{40}', commit):
        raise ValueError(f'{repository} has no tag {tag} for the version edge ships')
    return commit


def recipe(repository, commit, name):
    return fetch(f'https://raw.githubusercontent.com/{repository}/{commit}/pkgbuilds/{name}/PKGBUILD').decode()


def mac_source(text, version, release):
    """The omarchy-mac-pkgs commit in edge's recipe, if it is the recipe of the published package."""
    values = {}
    for field in ('pkgver', 'pkgrel', '_commit'):
        found = re.findall(rf"^{field}=['\"]?([^'\"\s]+)['\"]?\s*$", text, re.MULTILINE)
        if len(found) != 1:
            raise ValueError(f'omarchy-mac recipe: expected one {field}= line')
        values[field] = found[0]
    if (values['pkgver'], values['pkgrel']) != (version, release):
        raise ValueError(f"edge ships omarchy-mac {version}-{release} but its recipe is at "
                         f"{values['pkgver']}-{values['pkgrel']}; wait for both")
    if not re.fullmatch('[0-9a-f]{40}', values['_commit']):
        raise ValueError(f"omarchy-mac recipe: _commit is not a commit: {values['_commit']}")
    return values['_commit']


def default_head(repository):
    out = subprocess.check_output(['git', 'ls-remote', f'https://github.com/{repository}.git', 'HEAD'], text=True)
    return out.split()[0]


def git_archive_sha256(repository, commit):
    """makepkg's checksum of a git source pinned to a commit."""
    with tempfile.TemporaryDirectory() as directory:
        subprocess.run(['git', 'init', '-q', directory], check=True)
        subprocess.run(['git', '-C', directory, 'fetch', '-q', '--depth=1',
                        f'https://github.com/{repository}.git', commit], check=True)
        tar = subprocess.run(['git', '-c', 'core.abbrev=no', '-C', directory, 'archive', '--format', 'tar', commit],
                             check=True, capture_output=True).stdout
        return hashlib.sha256(tar).hexdigest()


def set_field(text, name, value, path):
    pattern = re.compile(rf"^{re.escape(name)}=.*$", re.MULTILINE)
    if len(pattern.findall(text)) != 1:
        raise ValueError(f'{path}: expected one {name}= line')
    return pattern.sub(lambda _: f"{name}={value}", text)


def normalised(text):
    """A recipe without its version fields and checksums, for comparison."""
    lines = []
    for line in text.splitlines():
        if re.match(r"^(_tag|_commit|pkgver|pkgrel)=", line):
            continue
        lines.append(line)
    text = '\n'.join(lines)
    return re.sub(r"sha256sums=\('[0-9a-f]{64}'\)", "sha256sums=(SUM)", text)


def plan():
    lock = json.loads(LOCK.read_text())
    edge = lock['omarchy']['package_repository'].rstrip('/')
    database = fetch(f'{edge}/omarchy.db')
    packages = edge_packages(database)
    omarchy_ver, omarchy_rel = packages['omarchy']
    settings_ver, settings_rel = packages['omarchy-settings']
    mac_ver, mac_rel = packages['omarchy-mac']
    if settings_ver != omarchy_ver:
        raise ValueError(f'edge ships omarchy {omarchy_ver} with omarchy-settings {settings_ver}; wait for both')
    for pkg, rel in (('omarchy', omarchy_rel), ('omarchy-settings', settings_rel), ('omarchy-mac', mac_rel)):
        if not re.fullmatch(r'[0-9]+', rel):
            raise ValueError(f'unexpected non-integer pkgrel on edge for {pkg}: {rel}')
    tag = omarchy_tag(omarchy_ver)
    commit = peeled_tag(lock['omarchy']['repository'], tag)
    recipes = default_head(lock['recipes']['repository'])
    mac_commit = mac_source(recipe(lock['recipes']['repository'], recipes, 'omarchy-mac'), mac_ver, mac_rel)
    return {
        'database': database, 'version': omarchy_ver, 'tag': tag, 'commit': commit,
        'rel': {'omarchy': omarchy_rel, 'omarchy-settings': settings_rel, 'omarchy-mac': mac_rel},
        'mac_version': mac_ver, 'mac_commit': mac_commit, 'recipes': recipes,
    }


def apply(target, check):
    lock = json.loads(LOCK.read_text())
    changes = []
    if lock['omarchy']['commit'] != target['commit']:
        changes.append(f"omarchy {lock['omarchy']['version']} -> {target['version']}")
    if lock['omarchy_mac']['commit'] != target['mac_commit']:
        changes.append(f"omarchy-mac {lock['omarchy_mac']['version']} ({lock['omarchy_mac']['commit'][:8]})"
                       f" -> {target['mac_version']} ({target['mac_commit'][:8]})")
    database_sha = hashlib.sha256(target['database']).hexdigest()
    if lock['omarchy']['package_database_sha256'] != database_sha:
        changes.append('edge package database')
    if check:
        return changes

    recipes_repository = lock['recipes']['repository']
    sha = git_archive_sha256(lock['omarchy']['repository'], target['commit'])
    for name in ('omarchy', 'omarchy-settings'):
        upstream = recipe(recipes_repository, target['recipes'], name)
        reference_path = ROOT / 'packages' / name / 'PKGBUILD.reference'
        if normalised(upstream) != normalised(reference_path.read_text()):
            raise ValueError(f'omarchy-pkgs changed the {name} recipe beyond its version; '
                             f'update packages/{name} by hand from {recipes_repository}@{target["recipes"]}')
        # The reference stays a verbatim copy of the upstream recipe.
        reference_path.write_text(upstream)
        path = ROOT / 'packages' / name / 'PKGBUILD'
        values = {'_tag': f"'{target['tag']}'", '_commit': f"'{target['commit']}'",
                  'pkgver': target['version'], 'pkgrel': target['rel'][name] + '.1'}
        text = path.read_text()
        for field in VERSION_FIELDS:
            text = set_field(text, field, values[field], path)
        text, count = re.subn(r"(sha256sums=\(')[0-9a-f]{64}('\))", rf"\g<1>{sha}\g<2>", text)
        if count != 1:
            raise ValueError(f'{path}: expected one git source checksum')
        path.write_text(text)

    mac = ROOT / 'packages/omarchy-mac/PKGBUILD'
    text = mac.read_text()
    text = set_field(text, 'pkgver', target['mac_version'], mac)
    text = set_field(text, 'pkgrel', target['rel']['omarchy-mac'] + '.1', mac)
    text, count = re.subn(r"printf '%s\\n' '[0-9a-f]{40}'", f"printf '%s\\\\n' '{target['mac_commit']}'", text)
    if count != 1:
        raise ValueError(f'{mac}: expected one source-revision line')
    mac.write_text(text)

    aurora = ROOT / 'packages/omarchy-aurora/PKGBUILD'
    text = aurora.read_text()
    if set_field(text, 'pkgver', target['version'], aurora) != text:
        text = set_field(set_field(text, 'pkgver', target['version'], aurora), 'pkgrel', '1', aurora)
        aurora.write_text(text)

    DATABASE.write_bytes(target['database'])
    lock['version'] = target['version']
    lock['omarchy'].update(commit=target['commit'], tag=target['tag'], version=target['version'],
                           package_database_sha256=database_sha)
    lock['omarchy_mac'].update(commit=target['mac_commit'], version=target['mac_version'])
    lock['recipes']['commit'] = target['recipes']
    LOCK.write_text(json.dumps(lock, indent=2) + '\n')
    return changes


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--check', action='store_true', help='report what is behind edge; change nothing')
    args = parser.parse_args()
    target = plan()
    changes = apply(target, args.check)
    summary = (f"Omarchy edge: omarchy {target['version']} ({target['tag']}, {target['commit'][:8]}), "
               f"omarchy-mac {target['mac_version']} ({target['mac_commit'][:8]})")
    print(summary)
    for change in changes:
        print(('behind edge: ' if args.check else 'updated: ') + change)
    if args.check and changes:
        raise SystemExit(1)


if __name__ == '__main__':
    main()
