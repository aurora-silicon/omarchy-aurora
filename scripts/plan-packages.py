#!/usr/bin/env python3
"""Decide whether Omarchy packages need rebuilding or can reuse a signed snapshot.

When a commit only updates the pinned Aurora ALARM snapshot (sources.lock.json's
`alarm` section, sources/alarm-*.json, or non-package files), the four Omarchy
desktop packages (`omarchy-settings`, `omarchy`, `omarchy-mac`, `omarchy-aurora`)
and their mac runtime validation are unaffected. This script verifies both the
git diff since the newest ancestor signed `testing-*` release and that release's
GPG-signed `manifest.json` + `compatibility.verify()` evidence before allowing
reuse.
"""
import argparse
import importlib.util
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = Path(__file__).resolve().parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
import compatibility  # noqa: E402

TAG_RE = re.compile(r'^testing-[0-9]{8}\.[0-9]+$')
SHA40_RE = re.compile(r'^[0-9a-f]{40}$')
EXPECTED_PACKAGES = frozenset({'omarchy', 'omarchy-settings', 'omarchy-mac', 'omarchy-aurora'})
PACKAGE_PREFIXES = ('packages/', 'overlay/', 'keys/')
DEV_PACKAGE_PREFIXES = ('packages/omarchy-dev/', 'packages/omarchy-settings-dev/')
PACKAGE_FILES = frozenset({
    'LICENSE',
    'scripts/build-packages',
    'scripts/fetch-inputs.py',
    'scripts/prepare-runtime.py',
    'scripts/pkgrel.py',
    'scripts/check-packages.py',
    'scripts/sign-repository.py',
    'scripts/compatibility.py',
    'scripts/stop-image-key-agents.py',
    'scripts/plan-packages.py',
    'scripts/assemble-pages.py',
    '.github/workflows/packages.yml',
})
ALARM_ONLY_SOURCES = frozenset({
    'sources/alarm-manifest.json',
    'sources/alarm-package-versions.json',
    'sources/alarm-providers.json',
})


def _load_overlay_fetch():
    spec = importlib.util.spec_from_file_location('download_overlay', SCRIPTS / 'download-overlay.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.fetch


def path_affects_packages(path):
    """Return True if a change to `path` can alter the Omarchy desktop packages."""
    if path.startswith(DEV_PACKAGE_PREFIXES):
        return False
    if path.startswith(PACKAGE_PREFIXES) or path in PACKAGE_FILES:
        return True
    if path.startswith('sources/') and path not in ALARM_ONLY_SOURCES:
        return True
    return False


def _git(repo, *args, check=True):
    return subprocess.run(
        ['git', '-c', 'safe.directory=*', '-C', str(repo), *args],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=check,
    )


def diff_allows_reuse(repo, base_commit, head='HEAD'):
    """Return (allowed, reason) for reusing packages built at `base_commit` for `head`."""
    # A move out of the overlay removes a package input. Keep both paths
    # and ask Git for unquoted names so prefix checks see the original bytes.
    diff = _git(repo, 'diff', '--no-renames', '--name-only', '-z', base_commit, head)
    changed = diff.stdout.decode(errors='surrogateescape').split('\0')[:-1]
    blocking = sorted(path for path in changed if path_affects_packages(path))
    if blocking:
        return False, f'package inputs changed: {", ".join(blocking)}'
    if 'sources.lock.json' in changed:
        old_lock = _git(repo, 'show', f'{base_commit}:sources.lock.json').stdout
        new_lock = _git(repo, 'show', f'{head}:sources.lock.json').stdout
        if compatibility.package_lock(old_lock) != compatibility.package_lock(new_lock):
            return False, 'non-ALARM fields changed in sources.lock.json'
    return True, 'only ALARM pins or non-package files changed'


def select_ancestor_release(repo, releases, head='HEAD'):
    """Pick the newest non-draft testing-* release whose target commit is an ancestor of `head`."""
    candidates = [
        release for release in releases
        if not release.get('draft')
        and TAG_RE.fullmatch(release.get('tag_name') or '')
        and SHA40_RE.fullmatch(release.get('target_commitish') or '')
    ]
    candidates.sort(key=lambda r: r.get('published_at') or r.get('created_at') or '', reverse=True)
    for release in candidates:
        commit = release['target_commitish']
        if _git(repo, 'merge-base', '--is-ancestor', commit, head, check=False).returncode == 0:
            return release
    return None


def verify_release_manifest(repo_root, repository, tag, lock_bytes, fetch_fn=None):
    """Download and verify the signed manifest.json of `tag` against `lock_bytes`."""
    if not TAG_RE.fullmatch(tag):
        raise ValueError(f'unexpected snapshot tag: {tag}')
    if not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', repository):
        raise ValueError(f'unexpected repository: {repository}')
    fetch = fetch_fn or _load_overlay_fetch()
    base = f'https://github.com/{repository}/releases/download/{tag}'
    repo_root = Path(repo_root)
    with tempfile.TemporaryDirectory(prefix='omarchy-plan-trust-') as temporary:
        tmp = Path(temporary)
        manifest_path = tmp / 'manifest.json'
        sig_path = tmp / 'manifest.json.sig'
        fetch(base + '/manifest.json', manifest_path, 1 << 20)
        fetch(base + '/manifest.json.sig', sig_path, 1 << 20)
        home = tmp / 'gnupg'
        home.mkdir(mode=0o700)
        subprocess.run(['gpg', '--homedir', str(home), '--batch', '--import',
                        str(repo_root / 'keys/aurora-alarm.asc')],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
        subprocess.run(['gpg', '--homedir', str(home), '--batch', '--verify',
                        str(sig_path), str(manifest_path)],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
        manifest = json.loads(manifest_path.read_text())
    expected_fpr = (repo_root / 'keys/fingerprint.txt').read_text().strip()
    if manifest.get('signing_key') != expected_fpr or manifest.get('dry_run'):
        raise ValueError('desktop signer does not match Aurora trust')
    packages = {entry.get('name') for entry in manifest.get('packages', []) if isinstance(entry, dict)}
    if packages != EXPECTED_PACKAGES:
        raise ValueError('desktop snapshot package set is incomplete')
    compatibility.verify(manifest.get('validation', {}), lock_bytes)
    return manifest


def fetch_releases(repository):
    raw = subprocess.check_output(
        ['gh', 'api', f'repos/{repository}/releases?per_page=30'],
        text=True,
    )
    return json.loads(raw)


def plan(repo_root, repository, event, releases=None, head='HEAD', fetch_fn=None):
    """Return (action, reused_snapshot, reason) where action is 'build' or 'reuse'."""
    if event == 'workflow_dispatch':
        return 'build', '', 'workflow_dispatch always rebuilds Omarchy packages'
    if not shutil.which('gpg'):
        return 'build', '', 'gpg unavailable; rebuilding Omarchy packages'
    repo_root = Path(repo_root)
    try:
        release_list = fetch_releases(repository) if releases is None else releases
    except Exception as error:
        return 'build', '', f'could not query published releases ({error}); rebuilding'
    candidate = select_ancestor_release(repo_root, release_list, head=head)
    if candidate is None:
        return 'build', '', 'no ancestor testing-* release found in history'
    tag = candidate['tag_name']
    commit = candidate['target_commitish']
    allowed, reason = diff_allows_reuse(repo_root, commit, head=head)
    if not allowed:
        return 'build', '', reason
    lock_bytes = _git(repo_root, 'show', f'{head}:sources.lock.json').stdout
    try:
        verify_release_manifest(repo_root, repository, tag, lock_bytes, fetch_fn=fetch_fn)
    except Exception as error:
        return 'build', '', f'candidate {tag} did not pass manifest verification ({error}); rebuilding'
    return 'reuse', tag, f'Reusing verified signed package snapshot {tag} (built at {commit[:12]}): {reason}'


def resolve_snapshot(repo_root, repository, package_source='', releases=None, head='HEAD', fetch_fn=None):
    """Resolve the immutable testing-* snapshot for images.yml (direct match or verified reuse)."""
    release_list = fetch_releases(repository) if releases is None else releases
    if package_source and SHA40_RE.fullmatch(package_source):
        direct = [
            release for release in release_list
            if not release.get('draft')
            and TAG_RE.fullmatch(release.get('tag_name') or '')
            and release.get('target_commitish') == package_source
        ]
        direct.sort(key=lambda r: r.get('published_at') or r.get('created_at') or '', reverse=True)
        if direct:
            return direct[0]['tag_name']
    action, snapshot, reason = plan(
        repo_root, repository, event='push', releases=release_list, head=head, fetch_fn=fetch_fn,
    )
    if action == 'reuse' and snapshot:
        return snapshot
    raise ValueError(f'no signed Omarchy package snapshot available for {head}: {reason}')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--repo', type=Path, default=ROOT)
    parser.add_argument('--repository', required=True)
    parser.add_argument('--event', default='push')
    parser.add_argument('--head', default='HEAD')
    parser.add_argument('--releases-json', type=Path, default=None)
    parser.add_argument('--github-output', type=Path, default=None)
    parser.add_argument('--resolve-snapshot', action='store_true',
                        help='print the immutable testing-* snapshot tag for images.yml or exit non-zero')
    parser.add_argument('--package-source', default='',
                        help='triggering workflow_run head_sha for direct release lookup')
    args = parser.parse_args(argv)
    releases = json.loads(args.releases_json.read_text()) if args.releases_json else None
    if args.resolve_snapshot:
        print(resolve_snapshot(args.repo, args.repository, package_source=args.package_source,
                               releases=releases, head=args.head))
        return 0
    action, reused_snapshot, reason = plan(
        args.repo, args.repository, args.event, releases=releases, head=args.head,
    )
    if args.github_output:
        with args.github_output.open('a') as out:
            out.write(f'action={action}\nreused_snapshot={reused_snapshot}\n')
    print(f'Omarchy package plan: {action} ({reason})')
    return 0


if __name__ == '__main__':
    sys.exit(main())
