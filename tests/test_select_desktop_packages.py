import hashlib
import importlib.util
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('selector', ROOT / 'scripts/select-desktop-packages.py')
selector = importlib.util.module_from_spec(spec)
spec.loader.exec_module(selector)


def _fake_pacman(available):
    """Return a runner mimicking `chroot <root> pacman -Si -- <pkgs...>`."""
    calls = []

    def runner(cmd, stdout=None, stderr=None):
        self_prefix = cmd[:5]
        assert self_prefix[0] == 'chroot'
        assert self_prefix[2:5] == ['pacman', '-Si', '--']
        targets = cmd[5:]
        calls.append(tuple(targets))
        rc = 0 if all(t in available for t in targets) else 1
        return subprocess.CompletedProcess(cmd, rc)

    return runner, calls


def _serial_missing(packages, available):
    return [p for p in packages if p not in available]


class SelectDesktopPackagesTests(unittest.TestCase):
    def test_empty_list_makes_no_pacman_calls(self):
        runner, calls = _fake_pacman(set())
        self.assertEqual(selector.find_missing(Path('/mnt'), [], runner=runner), [])
        self.assertEqual(calls, [])

    def test_all_present_including_repo_and_virtual_uses_single_batch(self):
        packages = [
            'aurora/linux-aurora',
            'extra/ffmpeg',
            'omarchy-aurora/omarchy-aurora',
            'foot',
            'neovim',
            'base-devel',
            'virtual-provider',
        ]
        available = set(packages)
        runner, calls = _fake_pacman(available)
        missing = selector.find_missing(Path('/mnt'), packages, runner=runner)
        self.assertEqual(missing, [])
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0], tuple(packages))

    def test_missing_and_virtual_packages_match_serial_probe_order(self):
        packages = [f'pkg-{i:03d}' for i in range(40)]
        packages[5] = 'extra/ffmpeg'
        packages[12] = 'missing-first'
        packages[19] = 'sh'  # virtual name rejected by pacman -Si
        packages[27] = 'aurora/linux-aurora'
        packages[39] = 'missing-last'
        available = {p for p in packages if p not in {'missing-first', 'sh', 'missing-last'}}

        runner, calls = _fake_pacman(available)
        missing = selector.find_missing(Path('/mnt'), packages, runner=runner)
        self.assertEqual(missing, _serial_missing(packages, available))
        self.assertEqual(missing, ['missing-first', 'sh', 'missing-last'])
        self.assertLess(len(calls), len(packages))

    def test_single_missing_in_186_packages_uses_logarithmic_probes(self):
        packages = [f'pkg-{i:03d}' for i in range(186)]
        available = set(packages) - {'pkg-137'}
        runner, calls = _fake_pacman(available)
        missing = selector.find_missing(Path('/mnt'), packages, runner=runner)
        self.assertEqual(missing, ['pkg-137'])
        self.assertLessEqual(len(calls), 20)

    def test_all_missing_preserves_exact_order(self):
        packages = ['a', 'b', 'c', 'd', 'e']
        runner, _calls = _fake_pacman(set())
        self.assertEqual(selector.find_missing(Path('/mnt'), packages, runner=runner), packages)

    def test_batch_size_chunks_large_lists(self):
        packages = [f'pkg-{i}' for i in range(10)]
        runner, calls = _fake_pacman(set(packages))
        self.assertEqual(selector.find_missing(Path('/mnt'), packages, runner=runner, batch_size=4), [])
        self.assertEqual(calls, [
            ('pkg-0', 'pkg-1', 'pkg-2', 'pkg-3'),
            ('pkg-4', 'pkg-5', 'pkg-6', 'pkg-7'),
            ('pkg-8', 'pkg-9'),
        ])

    def test_real_pacman_matches_serial_across_present_missing_and_virtual(self):
        if not shutil.which('pacman'):
            self.skipTest('needs pacman')
        probes = ['bash', 'core/bash', 'sh', 'base-devel', 'nonexistent-omarchy-test-pkg']

        def host_runner(cmd, stdout=None, stderr=None):
            # Strip `chroot <root>` to run pacman -Si directly against the host sync DB.
            return subprocess.run(cmd[2:], stdout=stdout, stderr=stderr)

        serial = [
            name for name in probes
            if subprocess.run(['pacman', '-Si', '--', name],
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode
        ]
        batched = selector.find_missing(Path('/'), probes, runner=host_runner)
        self.assertEqual(batched, serial)


class StreamingImageHashTests(unittest.TestCase):
    def test_build_image_reuses_single_pass_digest(self):
        script = (ROOT / 'scripts/build-image').read_text()
        self.assertNotIn('sha256sum out/omarchy-hyprland-filesystems.tar.zst', script)
        self.assertIn('inputs/alarm/out/arch-minimal-filesystems.tar.zst.sha256', script)
        self.assertIn('out/omarchy-hyprland-filesystems.tar.zst.sha256', script)

    def test_streaming_archive_and_sha256_rewrite_matches_disk_hash(self):
        if not shutil.which('zstd') or not shutil.which('sha256sum'):
            self.skipTest('needs zstd and sha256sum')
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bundle = root / 'bundle'
            (bundle / 'esp').mkdir(parents=True)
            (bundle / 'esp/boot.efi').write_bytes(b'efi-payload')
            (bundle / 'image.json').write_text('{"profile": "omarchy-hyprland"}\n')
            (bundle / 'root.img').write_bytes(b'root-bytes' * 1024)

            archive = root / 'arch-minimal-filesystems.tar.zst'
            alarm_sha = root / 'arch-minimal-filesystems.tar.zst.sha256'
            final_archive = root / 'omarchy-hyprland-filesystems.tar.zst'
            final_sha = root / 'omarchy-hyprland-filesystems.tar.zst.sha256'

            cmd = (
                'set -euo pipefail\n'
                f'archive_sha256=$(\n'
                f'  python3 {ROOT / "scripts/finalize-bundle.py"} --tar-stream "{bundle}" \\\n'
                f'    | zstd -T4 -3 \\\n'
                f'    | tee "{archive}" \\\n'
                f'    | sha256sum\n'
                f')\n'
                'archive_sha256=${archive_sha256%% *}\n'
                '[[ $archive_sha256 =~ ^[0-9a-f]{64}$ ]]\n'
                f'printf \'%s  %s\\n\' "$archive_sha256" "{archive}" > "{alarm_sha}"\n'
                f'mv "{archive}" "{final_archive}"\n'
                f'read -r moved_sha _ < "{alarm_sha}"\n'
                '[[ $moved_sha =~ ^[0-9a-f]{64}$ ]]\n'
                f'printf \'%s  %s\\n\' "$moved_sha" "{final_archive}" > "{final_sha}"\n'
            )
            subprocess.run(['bash', '-c', cmd], check=True)

            expected = hashlib.sha256(final_archive.read_bytes()).hexdigest()
            self.assertEqual(final_sha.read_text(), f'{expected}  {final_archive}\n')
            subprocess.run(['sha256sum', '-c', str(final_sha)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)

    def test_streaming_pipeline_fails_under_pipefail_when_producer_errors(self):
        if not shutil.which('zstd') or not shutil.which('sha256sum'):
            self.skipTest('needs zstd and sha256sum')
        with tempfile.TemporaryDirectory() as tmp:
            archive = Path(tmp) / 'bad.tar.zst'
            cmd = (
                'set -euo pipefail\n'
                f'archive_sha256=$((printf "partial"; exit 7) | zstd -T4 -3 | tee "{archive}" | sha256sum)\n'
            )
            result = subprocess.run(['bash', '-c', cmd], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            self.assertNotEqual(result.returncode, 0)


if __name__ == '__main__':
    unittest.main()
