import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
BOOT = ROOT / 'overlay/usr/lib/omarchy-aurora/boot'

CTXR_COMPAT = b'apple,j714s\0apple,t6050\0apple,arm-platform\0'
LEGACY_COMPAT = b'apple,j314s\0apple,t6000\0apple,arm-platform\0'


class BootUpdateVerifyTests(unittest.TestCase):
    def run_verify(self, m1n1_file, *, compatible=LEGACY_COMPAT, monitor_free=True,
                   cmdline='root=UUID=1234 rw rootflags=subvol=root'):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            fake_bin = base / 'bin'
            fake_bin.mkdir()
            fake_id = fake_bin / 'id'
            fake_id.write_text('#!/bin/sh\necho 0\n')
            fake_id.chmod(0o755)
            esp = base / 'esp'
            (esp / 'EFI/BOOT').mkdir(parents=True)
            (esp / 'EFI/Linux').mkdir(parents=True)
            (esp / 'm1n1').mkdir(parents=True)
            limine_efi = base / 'BOOTAA64.EFI'
            limine_efi.write_bytes(b'LIMINE')
            (esp / 'EFI/BOOT/BOOTAA64.EFI').write_bytes(b'LIMINE')
            (esp / 'EFI/Linux/omarchy_linux-aurora.efi').write_bytes(b'UKI')
            (esp / 'limine.conf').write_text('  path: boot():/EFI/Linux/omarchy_linux-aurora.efi\n')
            if isinstance(m1n1_file, dict):
                for fname, data in m1n1_file.items():
                    (esp / 'm1n1' / fname).write_bytes(data)
            elif m1n1_file is not None:
                (esp / 'm1n1' / m1n1_file).write_bytes(b'STAGE2')
            gate = base / 'limine.enabled'
            gate.write_text('')
            limine_default = base / 'default-limine'
            limine_default.write_text(f'KERNEL_CMDLINE[default]="{cmdline}"\n')
            compat_path = base / 'compatible'
            if compatible is not None:
                compat_path.write_bytes(compatible)
            marker_path = base / 'monitor-free'
            if monitor_free:
                marker_path.write_text('')
            env = dict(
                os.environ,
                PATH=f'{fake_bin}{os.pathsep}{os.environ["PATH"]}',
                OMARCHY_AURORA_ESP=str(esp),
                OMARCHY_AURORA_LIMINE_GATE=str(gate),
                OMARCHY_AURORA_LIMINE_DEFAULT=str(limine_default),
                OMARCHY_AURORA_LIMINE_EFI=str(limine_efi),
                OMARCHY_AURORA_GRUB_CFG=str(base / 'no-grub.cfg'),
                OMARCHY_AURORA_BUILDING=str(base / 'no-building'),
                AURORA_MONITOR_FREE_MARKER=str(marker_path),
                AURORA_DEVICE_TREE_COMPATIBLE=str(compat_path),
            )
            return subprocess.run(['bash', str(BOOT), 'update-verify'], capture_output=True, text=True, env=env)

    def test_ctxr_install_accepts_boot_ctxr_bin_without_boot_bin(self):
        result = self.run_verify('boot-ctxr.bin', compatible=CTXR_COMPAT, monitor_free=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_ctxr_install_rejects_missing_or_empty_boot_ctxr_bin_even_with_boot_bin(self):
        result = self.run_verify('boot.bin', compatible=CTXR_COMPAT, monitor_free=True)
        self.assertNotEqual(result.returncode, 0)
        result = self.run_verify({'boot.bin': b'STAGE2', 'boot-ctxr.bin': b''},
                                 compatible=CTXR_COMPAT, monitor_free=True)
        self.assertNotEqual(result.returncode, 0)

    def test_legacy_install_accepts_boot_bin_and_rejects_unused_ctxr_only(self):
        result = self.run_verify('boot.bin', compatible=LEGACY_COMPAT, monitor_free=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        result = self.run_verify('boot-ctxr.bin', compatible=LEGACY_COMPAT, monitor_free=True)
        self.assertNotEqual(result.returncode, 0)

    def test_ctxr_board_without_monitor_free_marker_requires_boot_bin(self):
        result = self.run_verify('boot.bin', compatible=CTXR_COMPAT, monitor_free=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        result = self.run_verify('boot-ctxr.bin', compatible=CTXR_COMPAT, monitor_free=False)
        self.assertNotEqual(result.returncode, 0)

    def test_fails_when_neither_m1n1_stage2_exists(self):
        self.assertNotEqual(self.run_verify(None, compatible=CTXR_COMPAT, monitor_free=True).returncode, 0)
        self.assertNotEqual(self.run_verify(None, compatible=LEGACY_COMPAT, monitor_free=True).returncode, 0)

    def test_accepts_apfs_root_cmdline(self):
        result = self.run_verify(
            'boot-ctxr.bin',
            compatible=CTXR_COMPAT,
            monitor_free=True,
            cmdline='root=PARTUUID=1234 rw rootfstype=apfs rootflags=volume_uuid=5678',
        )
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == '__main__':
    unittest.main()
