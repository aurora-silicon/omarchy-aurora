"""Exercise the boot service with a disposable pacman key listing."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

OVERLAY = Path(__file__).resolve().parents[1] / 'overlay'
UNIT = OVERLAY / 'usr/lib/systemd/system/omarchy-aurora-keyring.service'
KEY = 'A' * 40
VALID = f'pub:f:::::::::\nfpr:::::::::{KEY}:\n'


class OmarchyKeyringTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.ready = self.root / 'ready'
        self.listing = self.root / 'listing'
        (self.root / 'trusted').write_text(f'# release key\n{KEY}:4:\n')
        for name, script in {
            'gpg': 'cat listing',
            'pacman-key': 'echo "$*" >> calls\ncp populated listing',
        }.items():
            command = self.root / name
            command.write_text('#!/bin/sh\n' + script + '\n')
            command.chmod(0o755)

    def boot(self, listing, populated=VALID):
        unit = UNIT.read_text()
        self.assertNotIn('ConditionPathExists=!/var/lib/aurora/omarchy-keyring-ready', unit)
        start = next(line.split('=', 1)[1] for line in unit.splitlines() if line.startswith('ExecStart='))
        helper = OVERLAY / start.lstrip('/')
        self.assertTrue(os.access(helper, os.X_OK))
        script = helper.read_text().replace('/usr/share/pacman/keyrings/omarchy-trusted', 'trusted')
        script = script.replace('/var/lib/aurora/omarchy-keyring-ready', 'ready')
        self.listing.write_text(listing)
        (self.root / 'populated').write_text(populated)
        return subprocess.run(['bash', '-c', script], cwd=self.root, capture_output=True, text=True,
                              env=dict(os.environ, PATH=f'{self.root}:{os.environ["PATH"]}'))

    def test_rebuilt_database_is_repaired_despite_old_marker(self):
        self.ready.touch()
        result = self.boot('')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.listing.read_text(), VALID)
        self.assertEqual((self.root / 'calls').read_text(), '--populate omarchy\n')

    def test_first_boot_populates_before_marking_ready(self):
        result = self.boot('')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(self.ready.exists())
        self.assertEqual(self.listing.read_text(), VALID)

    def test_healthy_boot_leaves_pacman_alone(self):
        self.ready.touch()
        result = self.boot(VALID)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((self.root / 'calls').exists())

    def test_partial_trust_is_repaired_and_checked_before_marking_ready(self):
        self.ready.touch()
        partial = VALID.replace('pub:f:', 'pub:m:')
        result = self.boot(partial, populated=partial)
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(self.ready.exists())
        result = self.boot(partial)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(self.ready.exists())
