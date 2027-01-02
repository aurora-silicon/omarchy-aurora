import importlib.util
import io
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'scripts'
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))


def load_script(name):
    spec = importlib.util.spec_from_file_location(name.replace('-', '_'), SCRIPTS / (name + '.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


pkgrel = load_script('pkgrel')
check_packages = load_script('check-packages')


def git_run(repo, *args):
    env = dict(os.environ,
               GIT_AUTHOR_NAME='Test', GIT_AUTHOR_EMAIL='test@example.invalid',
               GIT_COMMITTER_NAME='Test', GIT_COMMITTER_EMAIL='test@example.invalid')
    return subprocess.run(['git', '-C', str(repo), *args], env=env, check=True,
                          capture_output=True, text=True)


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


class PkgrelTests(unittest.TestCase):
    def test_stamped_pkgrel_grammar_and_downgrade_guards(self):
        self.assertEqual(pkgrel.stamped_pkgrel('1.1', 74), '1.74')
        self.assertEqual(pkgrel.stamped_pkgrel('1.2', 74), '1.74')
        self.assertEqual(pkgrel.stamped_pkgrel('2', 74), '2.74')
        self.assertEqual(pkgrel.stamped_pkgrel('2.1', 80), '2.80')
        for value in ('1.74', '2.74', '2.80'):
            self.assertRegex(value, r'^[0-9]+\.[0-9]+$')

        for bad in ('', '1.1.1', '1.', '.1', '1a', '1-1'):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                pkgrel.parse_pkgrel(bad)

        for bad_rev in (0, -1, True, '74'):
            with self.subTest(bad_rev=bad_rev), self.assertRaises(ValueError):
                pkgrel.stamped_pkgrel('1.1', bad_rev)

        # Refuses revisions that do not strictly exceed an existing dotted pkgrel.
        with self.assertRaisesRegex(ValueError, 'does not exceed'):
            pkgrel.stamped_pkgrel('1.2', 2)
        with self.assertRaisesRegex(ValueError, 'does not exceed'):
            pkgrel.stamped_pkgrel('1.2', 1)

    def test_vercmp_monotonic_upgrade_chains(self):
        # Every chain must be strictly increasing under pacman/libalpm vercmp.
        chains = [
            # omarchy / omarchy-settings across rebuilds, upstream pkgrel bump, and pkgver bump
            [
                ('4.6.0rc2', '1'),
                ('4.6.0rc2', '1.1'),
                ('4.6.0rc2', pkgrel.stamped_pkgrel('1.1', 74)),
                ('4.6.0rc2', pkgrel.stamped_pkgrel('1.1', 76)),
                ('4.6.0rc2', '2'),
                ('4.6.0rc2', pkgrel.stamped_pkgrel('2.1', 78)),
                ('4.6.0rc3', '1'),
                ('4.6.0rc3', pkgrel.stamped_pkgrel('1.1', 80)),
            ],
            # omarchy-mac starting from already-published 0.2.12-1.2
            [
                ('0.2.12', '1'),
                ('0.2.12', '1.2'),
                ('0.2.12', pkgrel.stamped_pkgrel('1.2', 74)),
                ('0.2.12', pkgrel.stamped_pkgrel('1.1', 76)),
                ('0.2.12', '2'),
                ('0.2.12', pkgrel.stamped_pkgrel('2.1', 78)),
                ('0.2.13', '1'),
                ('0.2.13', pkgrel.stamped_pkgrel('1.1', 80)),
            ],
            # omarchy-aurora starting from already-published 4.6.0rc2-2
            [
                ('4.6.0rc2', '2'),
                ('4.6.0rc2', pkgrel.stamped_pkgrel('2', 74)),
                ('4.6.0rc2', pkgrel.stamped_pkgrel('2', 76)),
                ('4.6.0rc3', '1'),
                ('4.6.0rc3', pkgrel.stamped_pkgrel('1', 78)),
            ],
        ]
        vercmp = shutil.which('vercmp')
        for chain in chains:
            for (ver_a, rel_a), (ver_b, rel_b) in zip(chain, chain[1:]):
                if ver_a == ver_b:
                    self.assertLess(pkgrel.pkgrel_key(rel_a), pkgrel.pkgrel_key(rel_b))
                if vercmp:
                    out = subprocess.check_output(
                        [vercmp, f'{ver_a}-{rel_a}', f'{ver_b}-{rel_b}'], text=True).strip()
                    self.assertEqual(out, '-1', f'expected {ver_a}-{rel_a} < {ver_b}-{rel_b}')

    def test_git_revision_is_monotonic_and_refuses_shallow_clones(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / 'repo'
            repo.mkdir()
            git_run(repo, 'init', '-b', 'main')
            (repo / 'file.txt').write_text('one\n')
            git_run(repo, 'add', 'file.txt')
            git_run(repo, 'commit', '-m', 'first')
            rev1 = pkgrel.git_revision(repo)
            self.assertEqual(rev1, 1)

            (repo / 'file.txt').write_text('two\n')
            git_run(repo, 'commit', '-am', 'second')
            rev2 = pkgrel.git_revision(repo)
            self.assertGreater(rev2, rev1)

            # A merged feature branch strictly increases the revision on main.
            git_run(repo, 'checkout', '-b', 'feat')
            (repo / 'feat.txt').write_text('feat\n')
            git_run(repo, 'add', 'feat.txt')
            git_run(repo, 'commit', '-m', 'feature commit')
            git_run(repo, 'checkout', 'main')
            git_run(repo, 'merge', '--no-ff', 'feat', '-m', 'merge feat')
            rev3 = pkgrel.git_revision(repo)
            self.assertGreater(rev3, rev2)

            shallow = Path(tmp) / 'shallow'
            subprocess.run(['git', 'clone', '--depth', '1', f'file://{repo}', str(shallow)],
                           check=True, capture_output=True, text=True)
            with self.assertRaisesRegex(ValueError, 'shallow git checkout'):
                pkgrel.git_revision(shallow)

    def test_stamping_staged_pkgbuilds_preserves_body_and_refuses_source_tree(self):
        with tempfile.TemporaryDirectory() as tmp:
            staged = Path(tmp) / 'packages'
            shutil.copytree(ROOT / 'packages', staged)
            revision = 100
            stamped = pkgrel.stamp_packages(staged, revision)
            self.assertEqual(set(stamped), set(pkgrel.EXPECTED_PACKAGES))
            for name, (base, new) in stamped.items():
                self.assertEqual(new, f'{pkgrel.parse_pkgrel(base)[0]}.{revision}')
                self.assertGreater(pkgrel.pkgrel_key(new), pkgrel.pkgrel_key(base))
                orig_lines = (ROOT / 'packages' / name / 'PKGBUILD').read_text().splitlines()
                new_lines = (staged / name / 'PKGBUILD').read_text().splitlines()
                self.assertEqual(len(orig_lines), len(new_lines))
                diffs = [(a, b) for a, b in zip(orig_lines, new_lines) if a != b]
                self.assertEqual(len(diffs), 1)
                self.assertEqual(diffs[0][1], f'pkgrel={new}')
                subprocess.run(['bash', '-n', str(staged / name / 'PKGBUILD')], check=True)

            # CLI refuses to mutate <repo>/packages in place.
            repo = Path(tmp) / 'repo'
            repo.mkdir()
            git_run(repo, 'init', '-b', 'main')
            shutil.copytree(ROOT / 'packages', repo / 'packages')
            git_run(repo, 'add', 'packages')
            git_run(repo, 'commit', '-m', 'seed')
            res = subprocess.run([sys.executable, str(SCRIPTS / 'pkgrel.py'),
                                  '--repo', str(repo), str(repo / 'packages')],
                                 capture_output=True, text=True)
            self.assertNotEqual(res.returncode, 0)
            self.assertIn('source tree', res.stderr)

            # CLI --print-revision prints only the integer on stdout and logs on stderr.
            staged2 = Path(tmp) / 'staged2'
            shutil.copytree(ROOT / 'packages', staged2)
            for idx in range(5):
                (repo / f'c{idx}').write_text(f'{idx}\n')
                git_run(repo, 'add', f'c{idx}')
                git_run(repo, 'commit', '-m', f'commit {idx}')
            res = subprocess.run([sys.executable, str(SCRIPTS / 'pkgrel.py'),
                                  '--repo', str(repo), '--print-revision', str(staged2)],
                                 check=True, capture_output=True, text=True)
            self.assertEqual(res.stdout.strip(), '6')
            self.assertIn('Stamped build revision 6:', res.stderr)

    def test_check_packages_verifies_expected_build_revision(self):
        revision = 100
        # Valid stamped versions for all four packages.
        for name, ver in (('omarchy', '4.6.0rc2'), ('omarchy-settings', '4.6.0rc2'),
                          ('omarchy-mac', '0.2.12'), ('omarchy-aurora', '4.6.0rc2')):
            base = pkgrel.read_pkgrel(ROOT / 'packages' / name / 'PKGBUILD')
            stamped = pkgrel.stamped_pkgrel(base, revision)
            check_packages.verify_pkgrel(name, f'{ver}-{stamped}', revision, ROOT / 'packages')

        # Unstamped package (the silent-skip regression) is rejected.
        settings_base = pkgrel.read_pkgrel(ROOT / 'packages/omarchy-settings/PKGBUILD')
        settings_major, settings_minor = pkgrel.parse_pkgrel(settings_base)
        with self.assertRaisesRegex(ValueError, 'does not carry expected build revision'):
            check_packages.verify_pkgrel('omarchy-settings', f'4.6.0rc2-{settings_base}', revision, ROOT / 'packages')

        # Wrong major release is rejected.
        with self.assertRaisesRegex(ValueError, 'differs from base pkgrel'):
            check_packages.verify_pkgrel(
                'omarchy-settings', f'4.6.0rc2-{settings_major + 1}.{revision}', revision, ROOT / 'packages')

        # Non-exceeding minor (equal to base) is rejected.
        with self.assertRaisesRegex(ValueError, 'does not exceed base pkgrel'):
            check_packages.verify_pkgrel(
                'omarchy-settings', f'4.6.0rc2-{settings_major}.{settings_minor}',
                settings_minor, ROOT / 'packages')

        # Full archive check when bsdtar is available.
        if shutil.which('bsdtar'):
            with tempfile.TemporaryDirectory() as tmp:
                out = Path(tmp)
                for name, ver in (('omarchy', '4.6.0rc2'), ('omarchy-settings', '4.6.0rc2'),
                                  ('omarchy-mac', '0.2.12'), ('omarchy-aurora', '4.6.0rc2')):
                    base = pkgrel.read_pkgrel(ROOT / 'packages' / name / 'PKGBUILD')
                    stamped = pkgrel.stamped_pkgrel(base, revision)
                    make_pkg_tar(out / f'{name}-{ver}-{stamped}-aarch64.pkg.tar.gz', name, f'{ver}-{stamped}')
                check_packages.check(out, expected_revision=revision, source_packages=ROOT / 'packages')
                with self.assertRaisesRegex(ValueError, 'does not carry expected build revision'):
                    check_packages.check(out, expected_revision=revision + 1, source_packages=ROOT / 'packages')


if __name__ == '__main__':
    unittest.main()
