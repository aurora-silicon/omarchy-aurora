import hashlib
import importlib.util
import io
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'scripts'
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))


def load_script(name):
    spec = importlib.util.spec_from_file_location(name.replace('-', '_'), SCRIPTS / (name + '.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


follow_dev = load_script('follow-omarchy-dev')
assemble_pages = load_script('assemble-pages')
check_packages = load_script('check-packages')
pkgrel = load_script('pkgrel')
import compatibility  # noqa: E402


def make_db(entries):
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode='w:gz') as archive:
        for name, version in entries:
            text = f'%FILENAME%\n{name}-{version}-aarch64.pkg.tar.zst\n\n%NAME%\n{name}\n\n%VERSION%\n{version}\n\n'.encode()
            info = tarfile.TarInfo(f'{name}-{version}/desc')
            info.size = len(text)
            archive.addfile(info, io.BytesIO(text))
    return data.getvalue()


def make_pkg_tar(path, pkgname, full_version, extra_pkginfo='', extra_files=()):
    pkginfo = f'pkgname = {pkgname}\npkgver = {full_version}\n{extra_pkginfo}'.encode()
    with tarfile.open(path, 'w:gz') as archive:
        info = tarfile.TarInfo('.PKGINFO')
        info.size = len(pkginfo)
        archive.addfile(info, io.BytesIO(pkginfo))
        marker = tarfile.TarInfo(f'usr/share/{pkgname}/marker')
        marker.size = 0
        archive.addfile(marker, io.BytesIO(b''))
        for rel in extra_files:
            entry = tarfile.TarInfo(rel)
            entry.size = 0
            archive.addfile(entry, io.BytesIO(b''))


class DevTrackTests(unittest.TestCase):
    def test_follow_dev_plan_and_guards(self):
        dev_ref = (ROOT / 'packages/omarchy-dev/PKGBUILD.reference').read_text()
        settings_ref = (ROOT / 'packages/omarchy-settings-dev/PKGBUILD.reference').read_text()
        lock = json.loads((ROOT / 'sources-dev.lock.json').read_text())
        ver = lock['omarchy']['version']
        db = make_db([('omarchy-dev', f'{ver}-1'), ('omarchy-settings-dev', f'{ver}-1')])

        def fake_fetch(url):
            if url.endswith('/omarchy.db'):
                return db
            if url.endswith('/pkgbuilds/omarchy-dev/PKGBUILD'):
                return dev_ref.encode()
            if url.endswith('/pkgbuilds/omarchy-settings-dev/PKGBUILD'):
                return settings_ref.encode()
            raise AssertionError(f'unexpected url: {url}')

        with patch.object(follow_dev, 'fetch', side_effect=fake_fetch), \
                patch.object(follow_dev, 'default_head', return_value=lock['recipes']['commit']):
            target = follow_dev.plan()
            self.assertEqual(target['version'], ver)
            self.assertEqual(target['commit'], lock['omarchy']['commit'])
            self.assertEqual(follow_dev.apply(target, check=True), [])

        # Reject version mismatch between omarchy-dev and omarchy-settings-dev in edge DB.
        skew_db = make_db([('omarchy-dev', f'{ver}-1'), ('omarchy-settings-dev', '4.6.0.r1.g0000000-1')])
        with patch.object(follow_dev, 'fetch', return_value=skew_db):
            with self.assertRaisesRegex(ValueError, 'wait for both'):
                follow_dev.plan()

        # Reject non-integer pkgrel on edge.
        bad_rel_db = make_db([('omarchy-dev', f'{ver}-1.1'), ('omarchy-settings-dev', f'{ver}-1')])
        with patch.object(follow_dev, 'fetch', return_value=bad_rel_db):
            with self.assertRaisesRegex(ValueError, 'non-integer pkgrel'):
                follow_dev.plan()

        # Reject recipe/DB version drift.
        moved_db = make_db([('omarchy-dev', '4.7.0.r99999.g1111111-1'),
                            ('omarchy-settings-dev', '4.7.0.r99999.g1111111-1')])
        def fake_fetch_drift(url):
            if url.endswith('/omarchy.db'):
                return moved_db
            return fake_fetch(url)

        with patch.object(follow_dev, 'fetch', side_effect=fake_fetch_drift), \
                patch.object(follow_dev, 'default_head', return_value=lock['recipes']['commit']):
            with self.assertRaisesRegex(ValueError, 'wait for them to match'):
                follow_dev.plan()

    def test_verify_dev_compatibility(self):
        lock_bytes = (ROOT / 'sources-dev.lock.json').read_bytes()
        lock = json.loads(lock_bytes)
        evidence = {
            'schema': 1,
            'track': 'dev',
            'sources_dev_lock_sha256': hashlib.sha256(lock_bytes).hexdigest(),
            'runtime_source': lock['omarchy']['commit'],
        }
        compatibility.verify_dev(evidence, lock_bytes)
        for key in ('track', 'sources_dev_lock_sha256', 'runtime_source'):
            with self.subTest(field=key), self.assertRaises(ValueError):
                compatibility.verify_dev(dict(evidence, **{key: 'bad'}), lock_bytes)

    @unittest.skipUnless(shutil.which('bsdtar'), 'requires bsdtar')
    def test_check_packages_dev_track_validates_provides_and_forbids_boot_dropins(self):
        revision = 100
        dev_base = pkgrel.read_pkgrel(ROOT / 'packages/omarchy-dev/PKGBUILD')
        set_base = pkgrel.read_pkgrel(ROOT / 'packages/omarchy-settings-dev/PKGBUILD')
        dev_ver = f'4.6.0.r10241.g7d5adaf-{pkgrel.stamped_pkgrel(dev_base, revision)}'
        set_ver = f'4.6.0.r10241.g7d5adaf-{pkgrel.stamped_pkgrel(set_base, revision)}'
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            make_pkg_tar(
                out / f'omarchy-dev-{dev_ver}-aarch64.pkg.tar.gz',
                'omarchy-dev', dev_ver,
                extra_pkginfo='provides = omarchy\nconflict = omarchy\n',
            )
            make_pkg_tar(
                out / f'omarchy-settings-dev-{set_ver}-aarch64.pkg.tar.gz',
                'omarchy-settings-dev', set_ver,
                extra_pkginfo='provides = omarchy-settings\nconflict = omarchy-settings\n',
            )
            check_packages.check(out, expected_revision=revision, track='dev')

            # Reject mkinitcpio or Limine drop-ins in omarchy-settings-dev.
            for forbidden in (
                'etc/mkinitcpio.conf.d/omarchy_hooks.conf',
                'etc/mkinitcpio.conf.d/00-omarchy-hooks.conf',
                'etc/limine-entry-tool.d/omarchy-defaults.conf',
            ):
                with self.subTest(forbidden=forbidden):
                    make_pkg_tar(
                        out / f'omarchy-settings-dev-{set_ver}-aarch64.pkg.tar.gz',
                        'omarchy-settings-dev', set_ver,
                        extra_pkginfo='provides = omarchy-settings\nconflict = omarchy-settings\n',
                        extra_files=(forbidden,),
                    )
                    with self.assertRaises(ValueError):
                        check_packages.check(out, expected_revision=revision, track='dev')

            # Reject advertising omarchy-mkinitcpio-hooks-baseline.
            make_pkg_tar(
                out / f'omarchy-settings-dev-{set_ver}-aarch64.pkg.tar.gz',
                'omarchy-settings-dev', set_ver,
                extra_pkginfo='provides = omarchy-settings\nprovides = omarchy-mkinitcpio-hooks-baseline\nconflict = omarchy-settings\n',
            )
            with self.assertRaisesRegex(ValueError, 'omarchy-mkinitcpio-hooks-baseline'):
                check_packages.check(out, expected_revision=revision, track='dev')

    @unittest.skipUnless(shutil.which('gpg'), 'requires gpg')
    def test_assemble_pages_preserves_and_verifies_sibling_feed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            gnupg = root / 'gnupg'
            gnupg.mkdir(mode=0o700)
            gpg = ['gpg', '--homedir', str(gnupg), '--batch', '--pinentry-mode', 'loopback', '--passphrase', '']
            subprocess.run(
                [*gpg, '--quick-gen-key', 'Pages Test <test@example.invalid>', 'ed25519', 'sign', '1d'],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True,
            )
            fpr = subprocess.check_output(
                [*gpg, '--with-colons', '--list-secret-keys'], text=True
            ).split('fpr:::::::::', 1)[1].split(':', 1)[0]
            pub = subprocess.check_output([*gpg, '--armor', '--export', fpr])

            repo_root = root / 'repo'
            (repo_root / 'keys').mkdir(parents=True)
            (repo_root / 'keys/aurora-alarm.asc').write_bytes(pub)
            (repo_root / 'keys/fingerprint.txt').write_text(fpr + '\n')

            def make_signed_feed(channel, pkg_name):
                feed_dir = root / f'feed-{channel}'
                feed_dir.mkdir()
                repo_name = assemble_pages.CHANNELS[channel]['repo_name']
                pkg_file = feed_dir / f'{pkg_name}-1-1-aarch64.pkg.tar.zst'
                pkg_file.write_bytes(f'pkg-{channel}'.encode())
                digest = hashlib.sha256(pkg_file.read_bytes()).hexdigest()
                for target in (pkg_file, feed_dir / f'{repo_name}.db'):
                    if not target.exists():
                        target.write_bytes(b'db')
                    subprocess.run(
                        [*gpg, '--local-user', fpr, '--detach-sign', '--output', str(target) + '.sig', str(target)],
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True,
                    )
                (feed_dir / 'aurora-alarm.asc').write_bytes(pub)
                manifest = {
                    'schema': 1, 'architecture': 'aarch64', 'channel': channel,
                    'signing_key': fpr, 'dry_run': False,
                    'packages': [{'name': pkg_name, 'filename': pkg_file.name, 'bytes': pkg_file.stat().st_size, 'sha256': digest}],
                }
                mpath = feed_dir / 'manifest.json'
                mpath.write_text(json.dumps(manifest, indent=2) + '\n')
                subprocess.run(
                    [*gpg, '--local-user', fpr, '--detach-sign', '--output', str(mpath) + '.sig', str(mpath)],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True,
                )
                return feed_dir

            testing_dir = make_signed_feed('testing', 'omarchy')
            dev_dir = make_signed_feed('dev', 'omarchy-dev')

            # 1. Publishing testing preserves dev when a dev release exists.
            site1 = root / 'site1'
            releases = [
                {'tag_name': 'dev-20270101.10', 'published_at': '2027-01-01T10:00:00Z', 'draft': False},
                {'tag_name': 'dev-20270102.12', 'published_at': '2027-01-02T10:00:00Z', 'draft': False},
                {'tag_name': 'testing-20270102.11', 'published_at': '2027-01-02T09:00:00Z', 'draft': False},
            ]

            def fake_download(repo, tag, dest):
                src = dev_dir if tag.startswith('dev-') else testing_dir
                shutil.copytree(src, dest, dirs_exist_ok=True)

            populated, sibling_tag = assemble_pages.assemble(
                site1, 'testing', testing_dir, 'testing-20270102.15',
                repository='aurora-silicon/omarchy-aurora', repo_root=repo_root,
                releases_fn=lambda _: releases, download_fn=fake_download,
            )
            self.assertEqual(populated, {'testing', 'dev'})
            self.assertEqual(sibling_tag, 'dev-20270102.12')
            self.assertTrue((site1 / 'testing/aarch64/omarchy-aurora.db').is_file())
            self.assertTrue((site1 / 'dev/aarch64/omarchy-aurora-dev.db').is_file())
            root_html = (site1 / 'index.html').read_text()
            self.assertIn('testing/aarch64/', root_html)
            self.assertIn('dev/aarch64/', root_html)

            # 2. Publishing dev preserves testing.
            site2 = root / 'site2'
            populated2, sibling_tag2 = assemble_pages.assemble(
                site2, 'dev', dev_dir, 'dev-20270102.20',
                repository='aurora-silicon/omarchy-aurora', repo_root=repo_root,
                releases_fn=lambda _: releases, download_fn=fake_download,
            )
            self.assertEqual(populated2, {'testing', 'dev'})
            self.assertEqual(sibling_tag2, 'testing-20270102.11')
            self.assertTrue((site2 / 'testing/aarch64/index.html').is_file())
            self.assertTrue((site2 / 'dev/aarch64/index.html').is_file())

            # 3. Publishing testing succeeds cleanly when no dev release exists yet.
            site3 = root / 'site3'
            populated3, sibling_tag3 = assemble_pages.assemble(
                site3, 'testing', testing_dir, 'testing-20270102.15',
                repository='aurora-silicon/omarchy-aurora', repo_root=repo_root,
                releases_fn=lambda _: [], download_fn=fake_download,
            )
            self.assertEqual(populated3, {'testing'})
            self.assertIsNone(sibling_tag3)
            self.assertFalse((site3 / 'dev').exists())

            # 4. Tampered sibling package fails verification loudly.
            tampered_dev = root / 'tampered-dev'
            shutil.copytree(dev_dir, tampered_dev)
            (tampered_dev / 'omarchy-dev-1-1-aarch64.pkg.tar.zst').write_bytes(b'corrupted')
            with self.assertRaisesRegex(ValueError, 'sha256 mismatch'):
                assemble_pages.assemble(
                    root / 'site4', 'testing', testing_dir, 'testing-20270102.15',
                    sibling_dir=tampered_dev, sibling_tag='dev-20270102.12', repo_root=repo_root,
                )


if __name__ == '__main__':
    unittest.main()
