import hashlib
import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'scripts'
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

spec = importlib.util.spec_from_file_location('plan_packages', SCRIPTS / 'plan-packages.py')
plan_packages = importlib.util.module_from_spec(spec)
spec.loader.exec_module(plan_packages)
import compatibility  # noqa: E402


def _git(repo, *args):
    return subprocess.run(
        ['git', '-C', str(repo), *args],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, check=True,
    ).stdout.strip()


class PlanPackagesTests(unittest.TestCase):
    def setUp(self):
        if not shutil.which('gpg'):
            self.skipTest('needs gpg')
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.repo = self.root / 'repo'
        self.repo.mkdir()
        _git(self.repo, 'init', '-b', 'main')
        _git(self.repo, 'config', 'user.name', 'Test User')
        _git(self.repo, 'config', 'user.email', 'test@example.invalid')

        # Generate a throwaway GPG keypair representing the committed repository key.
        self.gnupg = self.root / 'gnupg'
        self.gnupg.mkdir(mode=0o700)
        self.gpg = ['gpg', '--homedir', str(self.gnupg), '--batch', '--pinentry-mode', 'loopback', '--passphrase', '']
        subprocess.run(
            [*self.gpg, '--quick-gen-key', 'Omarchy Test <test@example.invalid>', 'ed25519', 'sign', '1d'],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True,
        )
        self.fpr = subprocess.check_output(
            [*self.gpg, '--with-colons', '--list-secret-keys'], text=True
        ).split('fpr:::::::::', 1)[1].split(':', 1)[0]
        pub = subprocess.check_output([*self.gpg, '--armor', '--export', self.fpr])
        (self.repo / 'keys').mkdir()
        (self.repo / 'keys/aurora-alarm.asc').write_bytes(pub)
        (self.repo / 'keys/fingerprint.txt').write_text(self.fpr + '\n')

        self.lock = json.loads((ROOT / 'sources.lock.json').read_text())
        self._write('sources.lock.json', json.dumps(self.lock, indent=2) + '\n')
        self._write('sources/alarm-manifest.json', '{"packages": []}\n')
        self._write('sources/alarm-package-versions.json', '{}\n')
        self._write('sources/alarm-providers.json', '{}\n')
        self._write('sources/omarchy.db', 'db-v1\n')
        self._write('sources.json', '{"kernel": "1"}\n')
        self._write('packages/omarchy-aurora/PKGBUILD', 'pkgrel=1\n')
        self._write('overlay/usr/bin/helper', '#!/bin/sh\n')
        self._write('scripts/build-packages', '#!/bin/bash\n')
        self._write('docs/notes.md', 'initial\n')
        self.base_sha = self._commit('base')
        self.base_lock_bytes = (self.repo / 'sources.lock.json').read_bytes()

    def _write(self, rel, text):
        path = self.repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def _commit(self, msg):
        _git(self.repo, 'add', '-A')
        _git(self.repo, 'commit', '-m', msg)
        return _git(self.repo, 'rev-parse', 'HEAD')

    def _make_signed_assets(self, lock_bytes=None, include_pkg_lock=True, dry_run=False,
                            packages=None, tamper_sig=False):
        lock_bytes = lock_bytes or self.base_lock_bytes
        lock_data = json.loads(lock_bytes)
        validation = {
            'schema': 1,
            'mac_unit_suite': True,
            'mac_integration_suite': True,
            'integration_scope': 'omarchy-mac',
            'runtime_tests': lock_data['validation']['mac_runtime_tests'],
            'sources_lock_sha256': hashlib.sha256(lock_bytes).hexdigest(),
            'mac_source': lock_data['omarchy_mac']['commit'],
            'runtime_source': lock_data['omarchy']['commit'],
        }
        if include_pkg_lock:
            validation['package_lock_sha256'] = compatibility.package_lock_sha256(lock_bytes)
        names = packages if packages is not None else ['omarchy', 'omarchy-settings', 'omarchy-mac', 'omarchy-aurora']
        manifest = {
            'schema': 1,
            'architecture': 'aarch64',
            'channel': 'testing',
            'signing_key': self.fpr,
            'dry_run': dry_run,
            'packages': [{'name': n, 'filename': f'{n}-1-1-aarch64.pkg.tar.zst', 'bytes': 10, 'sha256': '0' * 64}
                         for n in names],
            'validation': validation,
        }
        assets_dir = Path(tempfile.mkdtemp(dir=self.root))
        mpath = assets_dir / 'manifest.json'
        spath = assets_dir / 'manifest.json.sig'
        mpath.write_text(json.dumps(manifest, indent=2) + '\n')
        subprocess.run(
            [*self.gpg, '--local-user', self.fpr, '--detach-sign', '--output', str(spath), str(mpath)],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True,
        )
        if tamper_sig:
            mpath.write_text(mpath.read_text() + '\n')

        def fetch(url, dest, maximum):
            name = url.rsplit('/', 1)[-1]
            data = (assets_dir / name).read_bytes()
            if len(data) > maximum:
                raise ValueError('exceeds bound')
            dest.write_bytes(data)

        return fetch

    def _release(self, tag, commit, published_at='2026-12-19T05:00:00Z', draft=False):
        return {
            'tag_name': tag,
            'target_commitish': commit,
            'published_at': published_at,
            'draft': draft,
        }

    def test_alarm_pin_only_bump_reuses_signed_snapshot(self):
        bumped = json.loads(self.base_lock_bytes)
        bumped['alarm']['snapshot'] = 'testing-20261219.9'
        bumped['alarm']['commit'] = 'a' * 40
        bumped['alarm']['manifest_sha256'] = 'b' * 64
        self._write('sources.lock.json', json.dumps(bumped, indent=2) + '\n')
        self._write('sources/alarm-manifest.json', '{"packages": [{"name": "linux-aurora"}]}\n')
        self._write('sources/alarm-package-versions.json', '{"linux-aurora": "7.3.0-2"}\n')
        self._write('sources/alarm-providers.json', '{"providers": {}}\n')
        self._write('sources.json', '{"kernel": "2"}\n')
        head_sha = self._commit('sources: track signed ALARM testing-20261219.9')

        fetch = self._make_signed_assets()
        releases = [self._release('testing-20261219.149', self.base_sha)]
        action, snapshot, reason = plan_packages.plan(
            self.repo, 'aurora-silicon/omarchy-aurora', 'push',
            releases=releases, head=head_sha, fetch_fn=fetch,
        )
        self.assertEqual(action, 'reuse', reason)
        self.assertEqual(snapshot, 'testing-20261219.149')

        # images.yml --resolve-snapshot resolves the verified reused snapshot.
        resolved = plan_packages.resolve_snapshot(
            self.repo, 'aurora-silicon/omarchy-aurora',
            package_source=head_sha, releases=releases, head=head_sha, fetch_fn=fetch,
        )
        self.assertEqual(resolved, 'testing-20261219.149')

        # workflow_dispatch always rebuilds even on an ALARM-pin-only commit.
        action_dispatch, snap_dispatch, _ = plan_packages.plan(
            self.repo, 'aurora-silicon/omarchy-aurora', 'workflow_dispatch',
            releases=releases, head=head_sha, fetch_fn=fetch,
        )
        self.assertEqual(action_dispatch, 'build')
        self.assertEqual(snap_dispatch, '')

    def test_dev_track_only_changes_allow_testing_snapshot_reuse(self):
        self._write('sources-dev.lock.json', '{"track": "dev"}\n')
        self._write('packages/omarchy-dev/PKGBUILD', 'pkgrel=1.1\n')
        self._write('packages/omarchy-settings-dev/PKGBUILD', 'pkgrel=1.1\n')
        self._write('scripts/build-packages-dev', '#!/bin/bash\n')
        self._write('.github/workflows/packages-dev.yml', 'name: dev\n')
        head_sha = self._commit('sources-dev: follow Omarchy quattro')

        fetch = self._make_signed_assets()
        releases = [self._release('testing-20261219.149', self.base_sha)]
        action, snapshot, reason = plan_packages.plan(
            self.repo, 'aurora-silicon/omarchy-aurora', 'push',
            releases=releases, head=head_sha, fetch_fn=fetch,
        )
        self.assertEqual(action, 'reuse', reason)
        self.assertEqual(snapshot, 'testing-20261219.149')

    def test_package_or_non_alarm_lock_changes_force_rebuild(self):
        cases = [
            ('pkgbuild', lambda: self._write('packages/omarchy-aurora/PKGBUILD', 'pkgrel=2\n')),
            ('overlay', lambda: self._write('overlay/usr/bin/helper', '#!/bin/sh\necho hi\n')),
            ('moved_out_of_overlay', lambda: (self.repo / 'overlay/usr/bin/helper').rename(
                self.repo / 'docs/helper')),
            ('quoted_overlay_path', lambda: self._write('overlay/usr/bin/café', '#!/bin/sh\n')),
            ('omarchy_db', lambda: self._write('sources/omarchy.db', 'db-v2\n')),
            ('build_script', lambda: self._write('scripts/build-packages', '#!/bin/bash\n# changed\n')),
            ('omarchy_lock', lambda: self._write(
                'sources.lock.json',
                json.dumps({**self.lock, 'omarchy': {**self.lock['omarchy'], 'commit': 'c' * 40}}, indent=2) + '\n',
            )),
        ]
        fetch = self._make_signed_assets()
        releases = [self._release('testing-20261219.149', self.base_sha)]
        for name, mutate in cases:
            with self.subTest(case=name):
                _git(self.repo, 'checkout', '-f', self.base_sha)
                mutate()
                head_sha = self._commit(f'change {name}')
                action, snapshot, _ = plan_packages.plan(
                    self.repo, 'aurora-silicon/omarchy-aurora', 'push',
                    releases=releases, head=head_sha, fetch_fn=fetch,
                )
                self.assertEqual(action, 'build')
                self.assertEqual(snapshot, '')
                with self.assertRaises(ValueError):
                    plan_packages.resolve_snapshot(
                        self.repo, 'aurora-silicon/omarchy-aurora',
                        package_source=head_sha, releases=releases, head=head_sha, fetch_fn=fetch,
                    )

    def test_unverified_or_legacy_manifest_falls_back_to_build(self):
        bumped = json.loads(self.base_lock_bytes)
        bumped['alarm']['snapshot'] = 'testing-20261219.10'
        self._write('sources.lock.json', json.dumps(bumped, indent=2) + '\n')
        head_sha = self._commit('alarm bump')
        releases = [self._release('testing-20261219.149', self.base_sha)]

        for label, kwargs in [
            ('legacy_without_package_lock_sha256', {'include_pkg_lock': False}),
            ('tampered_signature', {'tamper_sig': True}),
            ('dry_run_manifest', {'dry_run': True}),
            ('missing_package', {'packages': ['omarchy', 'omarchy-settings', 'omarchy-mac']}),
        ]:
            with self.subTest(case=label):
                fetch = self._make_signed_assets(**kwargs)
                action, snapshot, _ = plan_packages.plan(
                    self.repo, 'aurora-silicon/omarchy-aurora', 'push',
                    releases=releases, head=head_sha, fetch_fn=fetch,
                )
                self.assertEqual(action, 'build')
                self.assertEqual(snapshot, '')

    def test_resolve_snapshot_prefers_direct_release_for_package_source(self):
        self._write('packages/omarchy-aurora/PKGBUILD', 'pkgrel=3\n')
        head_sha = self._commit('new pkgbuild')
        releases = [
            self._release('testing-20261219.149', self.base_sha, published_at='2026-12-19T05:00:00Z'),
            self._release('testing-20261219.150', head_sha, published_at='2026-12-19T06:00:00Z'),
        ]
        resolved = plan_packages.resolve_snapshot(
            self.repo, 'aurora-silicon/omarchy-aurora',
            package_source=head_sha, releases=releases, head=head_sha,
        )
        self.assertEqual(resolved, 'testing-20261219.150')


if __name__ == '__main__':
    unittest.main()
