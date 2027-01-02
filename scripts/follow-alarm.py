#!/usr/bin/env python3
"""Move the ALARM base (kernel, Mesa, aura, U-Boot, ...) to a signed snapshot.

Nobody edits the ALARM pins by hand. This takes one published alarm-aurora
snapshot, checks its database signature against keys/aurora-alarm.asc and its
manifest against that database, and writes every place that records it:
sources.json, sources/alarm-manifest.json, sources/alarm-package-versions.json,
sources/alarm-providers.json and the alarm part of sources.lock.json.

All five files are staged before any pin changes. If interrupted during
replacement, fix the write error and rerun the same command before committing.

  follow-alarm.py testing-YYYYMMDD.N                 update the files
  follow-alarm.py testing-YYYYMMDD.N --kernel 7.4    also require that kernel series
  follow-alarm.py testing-YYYYMMDD.N --check         run every check, change nothing

--from DIR --commit SHA reads manifest.json, aurora.db, aurora.db.sig and
ALARM's sources.json from DIR instead of the release, for a rehearsal.

It stops, and changes nothing, when the snapshot's kernel packages differ from
each other or from its sources.json, when Mesa is too old for the kernel, or
when two packages newly provide the same name and a person has to choose.
"""
import argparse
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import subprocess
import tarfile
import tempfile

ROOT = Path(__file__).resolve().parents[1]
REPOSITORY = 'aurora-silicon/alarm-aurora'
TAG = re.compile(r'testing-[0-9]{8}\.[0-9]+')
KERNEL = ('linux-aurora', 'linux-aurora-headers', 'aurora-userpages')
MESA = ('mesa-aurora', 'vulkan-aurora')
# M3 and newer Macs use the GPU driver drm_aurora. Mesa before 27 does not know
# it and draws in software without an error. Older 7.3 snapshots predate that
# driver, so the check starts with 7.4.
MESA_FOR_KERNEL = ((7, 4), 27)


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def dump(value):
    return (json.dumps(value, indent=2) + '\n').encode()


def verify_signature(database, signature, root=ROOT):
    """The database is signed by exactly the Aurora ALARM key in keys/."""
    fingerprint = (root / 'keys/alarm-fingerprint.txt').read_text().strip().replace(' ', '')
    with tempfile.TemporaryDirectory(prefix='omarchy-alarm-trust-') as directory:
        home = Path(directory)
        (home / 'db').write_bytes(database)
        (home / 'db.sig').write_bytes(signature)
        gpg = ['gpg', '--homedir', str(home), '--batch', '--status-fd', '1']
        subprocess.run(gpg + ['--import', str(root / 'keys/aurora-alarm.asc')], check=True, capture_output=True)
        result = subprocess.run(gpg + ['--verify', str(home / 'db.sig'), str(home / 'db')],
                                capture_output=True, text=True)
    valid = [line.split() for line in result.stdout.splitlines() if line.startswith('[GNUPG:] VALIDSIG ')]
    if result.returncode or len(valid) != 1 or fingerprint not in (valid[0][2], valid[0][-1]):
        raise ValueError('the snapshot database is not signed by the Aurora ALARM key')


def read_database(database):
    """{name: {field: [values]}} from a pacman sync database."""
    packages = {}
    with tarfile.open(fileobj=io.BytesIO(database)) as archive:
        for member in archive.getmembers():
            if not member.isfile() or not member.name.endswith('/desc'):
                continue
            fields, key = {}, None
            for line in archive.extractfile(member).read().decode().splitlines():
                if re.fullmatch(r'%[A-Z0-9_]+%', line):
                    key = line.strip('%')
                    fields[key] = []
                elif line and key:
                    fields[key].append(line)
            packages[fields['NAME'][0]] = fields
    return packages


def check_manifest(manifest, packages):
    listed = {entry['name']: entry for entry in manifest['packages']}
    if set(listed) != set(packages):
        raise ValueError('manifest and database list different packages: '
                         + ', '.join(sorted(set(listed) ^ set(packages))))
    for name, entry in listed.items():
        if (entry['filename'], entry['sha256']) != (packages[name]['FILENAME'][0], packages[name]['SHA256SUM'][0]):
            raise ValueError(f'manifest and database disagree about {name}')


def series(version):
    """(7, 4) for 7.4.0.aurora3-1; (27, 0) for 1:27.0.0_devel...-1."""
    match = re.match(r'(?:\d+:)?(\d+)\.(\d+)', version)
    if not match:
        raise ValueError(f'unexpected version: {version}')
    return int(match[1]), int(match[2])


def check_stack(versions, sources, kernel=None):
    """The snapshot's kernel packages, its sources.json and Mesa belong together."""
    missing = [name for name in KERNEL + MESA if name not in versions]
    if missing:
        raise ValueError('the snapshot lacks ' + ', '.join(missing))
    for group in (KERNEL, MESA):
        if len({versions[name] for name in group}) != 1:
            raise ValueError('the snapshot mixes versions: '
                             + ', '.join(f'{name} {versions[name]}' for name in group))
    linux = versions['linux-aurora']
    if series(linux) != series(sources['kernel-aurora']['version']):
        raise ValueError(f"the snapshot carries linux-aurora {linux}, but its sources.json "
                         f"names Linux {sources['kernel-aurora']['version']}; wait for the next snapshot")
    if kernel and series(linux) != series(kernel):
        raise ValueError(f'expected Linux {kernel}, the snapshot carries linux-aurora {linux}')
    needs, mesa = MESA_FOR_KERNEL
    if series(linux) >= needs and series(versions['mesa-aurora'])[0] < mesa:
        raise ValueError(f"linux-aurora {linux} needs Mesa {mesa} or newer, "
                         f"the snapshot carries mesa-aurora {versions['mesa-aurora']}")


def providers(packages, previous):
    """Which package answers a generic name such as mesa or vulkan-driver.

    A choice made before stays while that package still provides the name:
    vulkan-driver is vulkan-aurora, never the software renderer.
    """
    candidates = {}
    for package, fields in packages.items():
        for name in fields.get('PROVIDES', []):
            name = re.split('[<>=]', name)[0]
            if name not in packages or name in previous:
                candidates.setdefault(name, set()).add(package)
    chosen = {}
    for name, names in sorted(candidates.items()):
        if previous.get(name) in names:
            chosen[name] = previous[name]
        elif len(names) == 1:
            chosen[name], = names
        else:
            raise ValueError(f'{name} is provided by {", ".join(sorted(names))}; '
                             'add the right one to sources/alarm-providers.json')
    return chosen


def plan(root, tag, commit, files, kernel=None):
    """{path: bytes} for the pins of one snapshot. Raises before anything is written."""
    if not TAG.fullmatch(tag) or not re.fullmatch('[0-9a-f]{40}', commit):
        raise ValueError('expected a testing-YYYYMMDD.N snapshot and its full commit')
    verify_signature(files['aurora.db'], files['aurora.db.sig'], root)
    packages = read_database(files['aurora.db'])
    manifest = json.loads(files['manifest.json'])
    check_manifest(manifest, packages)
    if manifest.get('dry_run'):
        raise ValueError('the snapshot is a dry run')
    versions = {name: packages[name]['VERSION'][0] for name in sorted(packages)}
    check_stack(versions, json.loads(files['sources.json']), kernel)
    previous = json.loads((root / 'sources/alarm-providers.json').read_text())['providers']
    version_file = dump(versions)
    lock = json.loads((root / 'sources.lock.json').read_text())
    lock['alarm'].update(
        commit=commit, snapshot=tag, manifest_sha256=sha256(files['manifest.json']),
        sources_sha256=sha256(files['sources.json']), package_versions_sha256=sha256(version_file),
        package_database_sha256=sha256(files['aurora.db']))
    return {
        'sources.json': files['sources.json'],
        'sources/alarm-manifest.json': files['manifest.json'],
        'sources/alarm-package-versions.json': version_file,
        'sources/alarm-providers.json': dump({
            'schema': 1, 'snapshot': tag, 'database_sha256': sha256(files['aurora.db']),
            'providers': providers(packages, previous)}),
        'sources.lock.json': dump(lock),
    }


def edge():
    """follow-omarchy-edge.py's HTTPS fetch and tag lookup."""
    spec = importlib.util.spec_from_file_location('follow_edge', Path(__file__).with_name('follow-omarchy-edge.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def download(tag):
    if not TAG.fullmatch(tag):
        raise ValueError('expected a testing-YYYYMMDD.N snapshot')
    tools = edge()
    commit = tools.peeled_tag(REPOSITORY, tag)
    release = f'https://github.com/{REPOSITORY}/releases/download/{tag}/'
    files = {name: tools.fetch(release + name) for name in ('manifest.json', 'aurora.db', 'aurora.db.sig')}
    files['sources.json'] = tools.fetch(f'https://raw.githubusercontent.com/{REPOSITORY}/{commit}/sources.json')
    return commit, files


def changes(before, after):
    lines = [f'{name}: {before.get(name, "new")} -> {after.get(name, "removed")}'
             for name in sorted(set(before) | set(after)) if before.get(name) != after.get(name)]
    return lines or ['no package version changed']


def write_pins(root, pins):
    """Finish every write before replacing any input needed on retry."""
    with tempfile.TemporaryDirectory(dir=root, prefix='.follow-alarm-') as directory:
        stage = Path(directory)
        for name, data in pins.items():
            target = root / name
            pending = stage / name
            pending.parent.mkdir(exist_ok=True)
            pending.write_bytes(data)
            if target.exists():
                # Rename checks the directory, so respect read-only pins explicitly.
                if not os.access(target, os.W_OK):
                    raise PermissionError(f'cannot update {target}')
                pending.chmod(target.stat().st_mode & 0o777)

        # Each rename is atomic. Keep the lock last so a retry can finish the set.
        for name in pins:
            (stage / name).replace(root / name)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('snapshot')
    parser.add_argument('--kernel', help='kernel series the snapshot must carry, such as 7.4')
    parser.add_argument('--check', action='store_true', help='run every check, change nothing')
    parser.add_argument('--from', dest='directory', type=Path, help='read the snapshot files from here')
    parser.add_argument('--commit', help='the ALARM commit of a --from directory')
    args = parser.parse_args(argv)
    if bool(args.directory) != bool(args.commit):
        parser.error('--from and --commit belong together')
    if args.directory:
        commit = args.commit
        files = {name: (args.directory / name).read_bytes()
                 for name in ('manifest.json', 'aurora.db', 'aurora.db.sig', 'sources.json')}
    else:
        commit, files = download(args.snapshot)
    before = json.loads((ROOT / 'sources/alarm-package-versions.json').read_text())
    result = plan(ROOT, args.snapshot, commit, files, args.kernel)
    print(f'ALARM {args.snapshot} ({commit[:12]}): signature, manifest and kernel stack are good')
    print('\n'.join(changes(before, json.loads(result['sources/alarm-package-versions.json']))))
    if not args.check:
        write_pins(ROOT, result)


if __name__ == '__main__':
    main()
