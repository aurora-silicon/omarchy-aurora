import importlib.util
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('selector', ROOT / 'scripts/select-desktop-packages.py')
selector = importlib.util.module_from_spec(spec)
spec.loader.exec_module(selector)


class LiveDesktop(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.share = Path(temp.name)
        self.lock = self.share / 'omarchy-aurora/sources.lock.json'
        self.lock.parent.mkdir()
        self.lock.write_bytes((ROOT / 'sources.lock.json').read_bytes())
        self.command = self.share / 'omarchy/bin/omarchy-pkg-defaults'
        self.command.parent.mkdir(parents=True)
        self.command.write_text(
            '#!/bin/sh\nset -eu\ntest "$1" = aarch64-apple\n'
            'cat "$OMARCHY_PATH/defaults"\n')
        self.command.chmod(0o755)
        self.defaults = self.share / 'omarchy/defaults'

    def test_same_providers_and_boot_exclusions_as_image(self):
        names = ['omarchy-mac-boot', 'omarchy-apple-boot', 'alsa-utils', 'foot', 'nvim']
        self.defaults.write_text('\n'.join(names))
        live = selector.live_targets(self.share)
        self.assertEqual(set(live), set(selector.plan(names)['install']) | {'snapper', 'foot'})
        self.assertIn('omarchy-aurora/omarchy-aurora', live)
        self.assertIn('aurora/alsa-utils-aurora', live)
        self.assertNotIn('omarchy-apple-boot', live)
        self.assertEqual(live.count('foot'), 1)

    def test_wrong_release_stops_before_reading_defaults(self):
        self.lock.write_text('{}')
        self.command.unlink()
        with self.assertRaisesRegex(ValueError, 'checkout'):
            selector.live_targets(self.share)

    def test_failed_or_invalid_defaults_do_not_yield_a_partial_plan(self):
        self.command.write_text('#!/bin/sh\necho foot\nexit 7\n')
        with self.assertRaises(subprocess.CalledProcessError):
            selector.live_targets(self.share)
        self.command.write_text('#!/bin/sh\ncat "$OMARCHY_PATH/defaults"\n')
        for bad in ('', 'foot\n--overwrite', 'extra/linux', 'two words'):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, 'invalid'):
                self.defaults.write_text(bad)
                selector.live_targets(self.share)

    def test_live_desktop_doc_pins_basic_font_during_syu(self):
        doc = (ROOT / 'docs/live-desktop.md').read_text()
        self.assertIn('sudo pacman -Syu --needed omarchy/maplemono-nf-cn-basic', doc)
        self.assertNotIn('\nsudo pacman -Syu\n', doc)
