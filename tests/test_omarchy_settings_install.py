from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
INSTALL_SCRIPT = ROOT / 'packages/omarchy-settings/omarchy-settings.install'
PREPARE_ROOT = ROOT / 'scripts/prepare-root'

HARNESS = r'''set -euo pipefail
source "$INSTALL_SCRIPT"
uname() {
  printf '%s\n' "$FAKE_ARCH"
}
grep() {
  local args=() arg
  for arg in "$@"; do
    case "$arg" in
      /proc/device-tree/compatible) args+=("$FAKE_ROOT/proc/device-tree/compatible") ;;
      /var/lib/omarchy/image/target) args+=("$FAKE_ROOT/var/lib/omarchy/image/target") ;;
      *) args+=("$arg") ;;
    esac
  done
  command grep "${args[@]}"
}
_apple_silicon
'''


class OmarchySettingsInstallTests(unittest.TestCase):
    def run_apple_silicon(self, arch, compatible=None, target=None):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            if compatible is not None:
                dt = root / 'proc/device-tree/compatible'
                dt.parent.mkdir(parents=True, exist_ok=True)
                dt.write_bytes(compatible)
            if target is not None:
                tf = root / 'var/lib/omarchy/image/target'
                tf.parent.mkdir(parents=True, exist_ok=True)
                tf.write_text(target)
            result = subprocess.run(
                ['bash', '-c', HARNESS],
                capture_output=True,
                text=True,
                env={
                    'PATH': '/usr/bin:/bin',
                    'INSTALL_SCRIPT': str(INSTALL_SCRIPT),
                    'FAKE_ARCH': arch,
                    'FAKE_ROOT': str(root),
                },
            )
            return result.returncode

    def test_install_script_has_valid_bash_syntax(self):
        result = subprocess.run(['bash', '-n', str(INSTALL_SCRIPT)], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_live_apple_silicon_device_tree_detected(self):
        rc = self.run_apple_silicon('aarch64', compatible=b'apple,j274\x00apple,t8103\x00apple,arm-platform\x00')
        self.assertEqual(rc, 0)

    def test_chroot_image_target_detected_without_apple_device_tree(self):
        for compatible in (None, b'linux,dummy-virt\x00'):
            with self.subTest(compatible=compatible):
                rc = self.run_apple_silicon(
                    'aarch64',
                    compatible=compatible,
                    target='format=1\nplatform=aarch64-apple\n',
                )
                self.assertEqual(rc, 0)

    def test_non_apple_aarch64_is_not_detected(self):
        for target in (
            None,
            'format=1\nplatform=aarch64-generic\n',
            'format=1\nplatform=aarch64-apple-extra\n',
            'format=1\n#platform=aarch64-apple\n',
        ):
            with self.subTest(target=target):
                rc = self.run_apple_silicon('aarch64', compatible=b'linux,dummy-virt\x00', target=target)
                self.assertNotEqual(rc, 0)

    def test_x86_64_is_never_detected_as_apple_silicon(self):
        rc = self.run_apple_silicon(
            'x86_64',
            compatible=b'apple,j274\x00',
            target='format=1\nplatform=aarch64-apple\n',
        )
        self.assertNotEqual(rc, 0)

    def test_prepare_root_writes_target_before_installing_omarchy_settings(self):
        prepare = PREPARE_ROOT.read_text()
        target_pos = prepare.index('platform=aarch64-apple')
        install_pos = prepare.index('pacman_install omarchy-aurora/omarchy-settings')
        self.assertLess(target_pos, install_pos)
        install_script = INSTALL_SCRIPT.read_text()
        self.assertIn('if _apple_silicon; then', install_script)
        self.assertIn('ln -s ../usr/lib/os-release /etc/os-release', install_script)


if __name__ == '__main__':
    unittest.main()
