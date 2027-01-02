import hashlib
import importlib.util
import io
import json
from pathlib import Path
import shutil
import subprocess
import tarfile
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('follow_alarm', ROOT / 'scripts/follow-alarm.py')
follow = importlib.util.module_from_spec(spec)
spec.loader.exec_module(follow)

COMMIT = 'a' * 40
SNAPSHOT = 'testing-20261230.1'
MESA = '1:27.0.0_devel.202612220151.ede6b1ff5d1-1'


def database(versions, provides):
    """A pacman sync database and the manifest that describes it."""
    raw, manifest = io.BytesIO(), {'schema': 1, 'dry_run': False, 'packages': []}
    with tarfile.open(fileobj=raw, mode='w:gz') as archive:
        for name, version in versions.items():
            filename, digest = f'{name}-{version}-aarch64.pkg.tar.xz', hashlib.sha256(name.encode()).hexdigest()
            text = f'%FILENAME%\n{filename}\n\n%NAME%\n{name}\n\n%VERSION%\n{version}\n\n%SHA256SUM%\n{digest}\n\n'
            if name in provides:
                text += '%PROVIDES%\n' + '\n'.join(provides[name]) + '\n\n'
            member = tarfile.TarInfo(f'{name}-{version}/desc')
            member.size = len(text)
            archive.addfile(member, io.BytesIO(text.encode()))
            manifest['packages'].append({'name': name, 'filename': filename, 'sha256': digest})
    return raw.getvalue(), manifest


@unittest.skipUnless(shutil.which('gpg'), 'gpg is not installed')
class FollowAlarmTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temporary = tempfile.TemporaryDirectory(prefix='fa-')
        cls.addClassCleanup(cls.temporary.cleanup)
        cls.home = Path(cls.temporary.name) / 'gpg'
        cls.home.mkdir(mode=0o700)
        cls.addClassCleanup(subprocess.run, ['gpgconf', '--homedir', str(cls.home), '--kill', 'all'],
                            capture_output=True)
        cls.gpg('--quick-gen-key', 'test@example.invalid', 'ed25519', 'sign', 'never')
        listing = cls.gpg('--list-keys', '--with-colons').decode()
        cls.fingerprint = next(line.split(':')[9] for line in listing.splitlines() if line.startswith('fpr:'))

    @classmethod
    def gpg(cls, *args, data=None):
        return subprocess.run(['gpg', '--homedir', str(cls.home), '--batch', '--passphrase', '',
                               '--pinentry-mode', 'loopback', *args],
                              input=data, check=True, capture_output=True).stdout

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        shutil.copytree(ROOT / 'sources', self.root / 'sources')
        shutil.copy(ROOT / 'sources.lock.json', self.root)
        (self.root / 'keys').mkdir()
        (self.root / 'keys/alarm-fingerprint.txt').write_text(self.fingerprint + '\n')
        (self.root / 'keys/aurora-alarm.asc').write_bytes(self.gpg('--armor', '--export'))
        self.versions = {'linux-aurora': '7.4.0.aurora4-1', 'linux-aurora-headers': '7.4.0.aurora4-1',
                         'aurora-userpages': '7.4.0.aurora4-1', 'mesa-aurora': MESA, 'vulkan-aurora': MESA,
                         'vulkan-lavapipe-aurora': MESA}
        self.provides = {'linux-aurora': ['linux-asahi=7.4.0.aurora4'], 'mesa-aurora': ['mesa'],
                         'vulkan-aurora': ['vulkan-driver'], 'vulkan-lavapipe-aurora': ['vulkan-driver']}
        self.sources = {'kernel-aurora': {'version': '7.4.0'}}

    def files(self):
        data, manifest = database(self.versions, self.provides)
        return {'aurora.db': data, 'aurora.db.sig': self.gpg('--detach-sign', data=data),
                'manifest.json': json.dumps(manifest).encode(), 'sources.json': json.dumps(self.sources).encode()}

    def plan(self, files=None, kernel='7.4'):
        return follow.plan(self.root, SNAPSHOT, COMMIT, files or self.files(), kernel)

    def refuses(self, message, **kwargs):
        with self.assertRaisesRegex(ValueError, message):
            self.plan(**kwargs)

    def test_a_linux_7_4_snapshot_writes_matching_pins(self):
        files = self.files()
        result = self.plan(files)
        lock = json.loads(result['sources.lock.json'])
        for key, path in (('manifest_sha256', 'sources/alarm-manifest.json'), ('sources_sha256', 'sources.json'),
                          ('package_versions_sha256', 'sources/alarm-package-versions.json')):
            self.assertEqual(lock['alarm'][key], hashlib.sha256(result[path]).hexdigest())
        self.assertEqual((lock['alarm']['snapshot'], lock['alarm']['commit']), (SNAPSHOT, COMMIT))
        providers = json.loads(result['sources/alarm-providers.json'])
        self.assertEqual(providers['database_sha256'], lock['alarm']['package_database_sha256'])
        self.assertEqual(providers['providers'], {'linux-asahi': 'linux-aurora', 'mesa': 'mesa-aurora',
                                                  'vulkan-driver': 'vulkan-aurora'})
        # Only the ALARM part moves, so the signed desktop packages stay valid.
        old = json.loads((ROOT / 'sources.lock.json').read_text())
        self.assertEqual({k: v for k, v in lock.items() if k != 'alarm'},
                         {k: v for k, v in old.items() if k != 'alarm'})

    def test_short_write_leaves_every_pin_intact_for_retry(self):
        shutil.copy(ROOT / 'sources.json', self.root)
        files = self.files()
        expected = self.plan(files)
        before = {name: (self.root / name).read_bytes() for name in expected}
        lock = self.root / 'sources.lock.json'
        lock.chmod(0o640)
        write = Path.write_bytes

        def interrupt(path, data):
            if path.name == lock.name:
                write(path, data[:len(data) // 2])
                raise OSError('short write')
            return write(path, data)

        with mock.patch.object(follow, 'ROOT', self.root), \
                mock.patch.object(follow, 'download', return_value=(COMMIT, files)), \
                mock.patch('sys.stdout', new=io.StringIO()):
            with mock.patch.object(Path, 'write_bytes', interrupt):
                with self.assertRaisesRegex(OSError, 'short write'):
                    follow.main([SNAPSHOT])
            for name, data in before.items():
                self.assertEqual((self.root / name).read_bytes(), data, name)
            follow.main([SNAPSHOT])
        for name, data in expected.items():
            self.assertEqual((self.root / name).read_bytes(), data, name)
        self.assertEqual(lock.stat().st_mode & 0o777, 0o640)

    def test_a_foreign_or_damaged_database_is_refused(self):
        files = self.files()
        self.refuses('not signed', files=dict(files, **{'aurora.db': files['aurora.db'] + b'\0'}))
        (self.root / 'keys/alarm-fingerprint.txt').write_text('0' * 40 + '\n')
        self.refuses('not signed', files=files)

    def test_a_manifest_that_differs_from_the_database_is_refused(self):
        files = self.files()
        manifest = json.loads(files['manifest.json'])
        manifest['packages'][0]['sha256'] = '0' * 64
        self.refuses('disagree about linux-aurora', files=dict(files, **{'manifest.json': json.dumps(manifest).encode()}))
        del manifest['packages'][0]
        self.refuses('different packages', files=dict(files, **{'manifest.json': json.dumps(manifest).encode()}))

    def test_the_kernel_packages_and_the_source_pin_must_agree(self):
        self.versions['linux-aurora-headers'] = '7.3.0.aurora1-90'
        self.refuses('mixes versions')
        self.versions['linux-aurora-headers'] = self.versions['linux-aurora']
        self.sources['kernel-aurora']['version'] = '7.3.0'
        self.refuses('wait for the next snapshot')

    def test_the_wrong_kernel_series_is_refused_only_when_one_is_asked_for(self):
        self.refuses('expected Linux 7.5', kernel='7.5')
        self.plan(kernel=None)

    def test_linux_7_4_needs_mesa_27(self):
        for name in ('mesa-aurora', 'vulkan-aurora'):
            self.versions[name] = '1:26.3.2-1'
        self.refuses('needs Mesa 27')
        for name in follow.KERNEL:
            self.versions[name] = '7.3.0.aurora1-90'
        self.sources['kernel-aurora']['version'] = '7.3.0'
        self.plan(kernel='7.3')

    def test_a_new_name_with_two_providers_needs_a_person(self):
        self.provides['mesa-aurora'] = ['mesa', 'new-name']
        self.provides['vulkan-aurora'] = ['vulkan-driver', 'new-name']
        self.refuses('new-name is provided by mesa-aurora, vulkan-aurora')


class PinnedSnapshotTest(unittest.TestCase):
    def test_the_committed_pins_are_one_consistent_snapshot(self):
        sources = (ROOT / 'sources.json').read_bytes()
        lock = json.loads((ROOT / 'sources.lock.json').read_text())
        self.assertEqual(hashlib.sha256(sources).hexdigest(), lock['alarm']['sources_sha256'])
        follow.check_stack(json.loads((ROOT / 'sources/alarm-package-versions.json').read_text()),
                           json.loads(sources))


if __name__ == '__main__':
    unittest.main()
