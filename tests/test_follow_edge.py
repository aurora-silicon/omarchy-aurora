import importlib.util
import io
from pathlib import Path
import tarfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('follow', ROOT / 'scripts/follow-omarchy-edge.py')
follow = importlib.util.module_from_spec(spec)
spec.loader.exec_module(follow)


def database(entries):
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode='w:gz') as archive:
        for name, version in entries:
            text = f'%FILENAME%\n{name}-{version}-any.pkg.tar.zst\n\n%NAME%\n{name}\n\n%VERSION%\n{version}\n\n'.encode()
            info = tarfile.TarInfo(f'{name}-{version}/desc')
            info.size = len(text)
            archive.addfile(info, io.BytesIO(text))
    return data.getvalue()


class FollowEdge(unittest.TestCase):
    def test_versions_come_from_the_edge_database(self):
        packages = follow.edge_packages(database([('omarchy', '4.6.0rc2-1'), ('omarchy-mac', '0.2.12-3')]))
        self.assertEqual(packages, {'omarchy': ('4.6.0rc2', '1'), 'omarchy-mac': ('0.2.12', '3')})

    def test_a_zstd_database_reads_like_any_other(self):
        import shutil, subprocess
        if not shutil.which('zstd'):
            self.skipTest('zstd is not installed')
        plain = io.BytesIO()
        with tarfile.open(fileobj=plain, mode='w') as archive:
            text = b'%NAME%\nomarchy\n\n%VERSION%\n4.6.0rc2-1\n\n'
            info = tarfile.TarInfo('omarchy-4.6.0rc2-1/desc')
            info.size = len(text)
            archive.addfile(info, io.BytesIO(text))
        compressed = subprocess.run(['zstd', '-c'], input=plain.getvalue(), check=True, capture_output=True).stdout
        self.assertEqual(follow.edge_packages(compressed), {'omarchy': ('4.6.0rc2', '1')})

    def test_edge_versions_name_their_release_tags(self):
        self.assertEqual(follow.omarchy_tag('4.6.0rc2'), 'v4.6.0-rc2')
        self.assertEqual(follow.omarchy_tag('4.6.0'), 'v4.6.0')
        with self.assertRaises(ValueError):
            follow.omarchy_tag('4.6.0.rc2')

    def test_only_version_fields_may_differ_from_the_recipe_copy(self):
        reference = (ROOT / 'packages/omarchy/PKGBUILD.reference').read_text()
        moved = follow.set_field(reference, 'pkgver', '9.9.9', 'x')
        self.assertEqual(follow.normalised(moved), follow.normalised(reference))
        self.assertNotEqual(follow.normalised(reference + "depends+=('x')\n"), follow.normalised(reference))

    def test_plan_rejects_non_integer_edge_pkgrel(self):
        from unittest.mock import patch
        db = database([('omarchy', '4.6.0rc3-1'), ('omarchy-settings', '4.6.0rc3-1'), ('omarchy-mac', '0.2.13-1.1')])
        with patch.object(follow, 'fetch', return_value=db):
            with self.assertRaisesRegex(ValueError, 'non-integer pkgrel'):
                follow.plan()

    def test_omarchy_mac_follows_the_commit_in_edges_recipe(self):
        # Edge moves omarchy-mac by raising pkgrel and naming a newer commit;
        # the omarchy-mac-v<version> tag stays on the source of its -1.
        from unittest.mock import patch
        db = database([('omarchy', '4.6.1-1'), ('omarchy-settings', '4.6.1-3'), ('omarchy-mac', '0.2.14-5')])
        tagged, built, head = 'a' * 40, 'b' * 40, 'c' * 40
        text = f'pkgver=0.2.14\npkgrel=5\n_commit={built}\n'

        def fetch(url):
            if url.endswith('/omarchy.db'):
                return db
            self.assertTrue(url.endswith(f'/{head}/pkgbuilds/omarchy-mac/PKGBUILD'), url)
            return text.encode()

        with patch.object(follow, 'fetch', side_effect=fetch), \
                patch.object(follow, 'peeled_tag', return_value=tagged), \
                patch.object(follow, 'default_head', return_value=head):
            self.assertEqual(follow.plan()['mac_commit'], built)
            text = text.replace('pkgrel=5', 'pkgrel=6')
            with self.assertRaisesRegex(ValueError, 'wait for both'):
                follow.plan()
            text = 'pkgver=0.2.14\npkgrel=5\n_commit=main\n'
            with self.assertRaisesRegex(ValueError, 'not a commit'):
                follow.plan()


if __name__ == '__main__':
    unittest.main()
