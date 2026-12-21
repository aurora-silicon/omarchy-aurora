import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def dependencies(package):
    recipe = ROOT / 'packages' / package / 'PKGBUILD'
    return set(subprocess.check_output(
        ['bash', '-eu', '-c', 'source "$1"; printf "%s\\n" "${depends[@]}"', 'bash', str(recipe)],
        text=True).splitlines())


class OverlayDependencies(unittest.TestCase):
    def test_standalone_install_pulls_in_desktop_runtime(self):
        # A direct pacman install never reads the image's omarchy-pkg-defaults.
        runtime = {'qt6-imageformats', 'owe', 'imagemagick', 'herdr',
                   'bluez-tools', 'udisks2', 'omarchy-screensaver'}
        overlay = dependencies('omarchy-aurora')
        self.assertLessEqual(runtime, overlay)
        self.assertTrue(overlay.isdisjoint({'udiskie', 'python-terminaltexteffects'}))

    def test_first_boot_windows_have_a_dialog_tool(self):
        # Without one, the owner only gets a notification about the recovery key.
        self.assertIn('zenity', dependencies('omarchy-aurora'))

    def test_overlay_selects_the_current_audio_stack(self):
        self.assertIn('omarchy-mac', dependencies('omarchy-aurora'))
        platform = dependencies('omarchy-mac')
        self.assertIn('aurora-audio', platform)
        self.assertIn('speakerguardd-v2', platform)
        self.assertNotIn('speakerguardd', platform)
