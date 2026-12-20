"""grub-initcpio: /boot stays current on a Mac that still boots GRUB (omarchy-aurora#98)."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'overlay/usr/lib/omarchy-aurora/grub-initcpio'
HOOK = ROOT / 'overlay/usr/share/libalpm/hooks/90-omarchy-aurora-grub-initcpio.hook'


def write_exec(path, body):
    path.write_text('#!/bin/bash\n' + body)
    path.chmod(0o755)


class GrubInitcpio(unittest.TestCase):
    def run_hook(self, *, mac, gate, default):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            log = base / 'log'
            write_exec(base / 'apple-gate', f'[ "$1" = --mac ] && exit {0 if mac else 1}; exit 2\n')
            write_exec(base / 'mkinitcpio-script', f'printf "%s|" "$*" > {log}; cat >> {log}\n')
            if gate:
                (base / 'limine.enabled').touch()
            if default:
                (base / 'limine').write_text('TARGET_OS_NAME="Omarchy"\n')
            result = subprocess.run(
                ['bash', str(SCRIPT), 'install'], input='usr/lib/modules/7.3.0-1-82-ARCH/vmlinuz\n',
                capture_output=True, text=True, env=dict(
                    os.environ, OMARCHY_AURORA_APPLE_GATE=str(base / 'apple-gate'),
                    OMARCHY_AURORA_LIMINE_GATE=str(base / 'limine.enabled'),
                    OMARCHY_AURORA_LIMINE_DEFAULT=str(base / 'limine'),
                    OMARCHY_AURORA_MKINITCPIO_SCRIPT=str(base / 'mkinitcpio-script')))
            return result.returncode, (log.read_text() if log.exists() else None)

    def test_mac_on_grub_runs_mkinitcpios_own_install_with_the_targets(self):
        status, log = self.run_hook(mac=True, gate=False, default=False)
        self.assertEqual(status, 0)
        self.assertEqual(log, 'install|usr/lib/modules/7.3.0-1-82-ARCH/vmlinuz\n')

    def test_limine_active_or_not_a_mac_leaves_it_to_limine_mkinitcpio_hook(self):
        for mac, gate, default in ((True, True, True), (False, False, False), (False, True, True)):
            with self.subTest(mac=mac, gate=gate, default=default):
                status, log = self.run_hook(mac=mac, gate=gate, default=default)
                self.assertEqual(status, 0)
                self.assertIsNone(log)

    def test_half_activated_limine_still_keeps_grub_booting(self):
        # Both files must exist, as limine-apple-gate requires.
        for gate, default in ((True, False), (False, True)):
            with self.subTest(gate=gate, default=default):
                self.assertIsNotNone(self.run_hook(mac=True, gate=gate, default=default)[1])

    def test_hook_runs_the_script_with_the_kernel_targets_after_the_transaction(self):
        text = HOOK.read_text()
        self.assertIn('Target = usr/lib/modules/*/vmlinuz', text)
        self.assertIn('Exec = /usr/lib/omarchy-aurora/grub-initcpio install', text)
        self.assertIn('NeedsTargets', text)
        self.assertIn('When = PostTransaction', text)
        self.assertTrue(os.access(SCRIPT, os.X_OK))


if __name__ == '__main__':
    unittest.main()
