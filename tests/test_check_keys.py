"""scripts/check-keys.py on small roots."""
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / 'scripts/check-keys.py'


class CheckKeysTests(unittest.TestCase):
    def check(self, name, text):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root, name)
            path.parent.mkdir(parents=True)
            path.write_text(text)
            return subprocess.run([sys.executable, str(SCRIPT), root], stdout=subprocess.PIPE, text=True)

    def test_private_key_fails(self):
        for name, text in (('etc/brlapi.key', '0123456789abcdef0123456789abcdef\n'),
                           ('etc/ssh/ssh_host_ed25519_key', 'any\n'),
                           ('etc/pacman.d/gnupg/private-keys-v1.d/0123.key', 'Key: (private-key)\n'),
                           ('var/lib/example/server.pem', 'text\n-----BEGIN RSA PRIVATE KEY-----\n'),
                           ('root/key', '-----BEGIN PRIVATE KEY-----\n')):
            with self.subTest(name=name):
                result = self.check(name, text)
                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertIn('/' + name, result.stdout)

    def test_public_files_and_the_magic_table_pass(self):
        for name, text in (('etc/ImageMagick-7/mime.xml', '<mime magic="-----BEGIN PRIVATE KEY-----" />\n'),
                           ('etc/ssl/certs/example.pem', '-----BEGIN CERTIFICATE-----\n'),
                           ('var/lib/flatpak/runtime/x/test.pem', '-----BEGIN PRIVATE KEY-----\n')):
            with self.subTest(name=name):
                self.assertEqual(self.check(name, text).returncode, 0)


if __name__ == '__main__':
    unittest.main()
