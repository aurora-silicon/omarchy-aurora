"""scripts/check-boot-pins.py: an image must carry the pinned U-Boot and kernel.

On 20 Dec images were built from a snapshot that still served the previous
U-Boot (g2b7cca5b) after the pin had moved to e03891d1; nothing failed.
These cases pin that down for the versions this repository pins.
"""
from pathlib import Path
import gzip
import importlib.util
import re
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


def load():
    spec = importlib.util.spec_from_file_location('check_boot_pins', ROOT / 'scripts/check-boot-pins.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


pins = load()
VERSIONS = pins.pinned_versions()
UBOOT = VERSIONS['uboot-aurora']
KERNEL = VERSIONS['linux-aurora']
COMMIT = pins.pinned_uboot_commit()
OTHER = 'e03891d1dcb80f94cd7c6f3c7221678547e7c1d2'
if OTHER.startswith(COMMIT[:12]):
    OTHER = '2b7cca5bb0c88cfc0a2c5a6da91d593c88521a82'


class Chain:
    """ALARM bootchain.py's stage2_dtbs and uboot_version, for runs without inputs/alarm."""
    FDT = b'\xd0\x0d\xfe\xed'
    BANNER = re.compile(rb'U-Boot (\d{4}\.\d{2}[^\0()]*) \(([A-Z][a-z]{2} [ 0-9]\d \d{4} - \d{2}:\d{2}:\d{2}) ([+-]\d{4})\)')

    def stage2_dtbs(self, image):
        start = image.find(self.FDT)
        while start >= 0:
            blobs, offset = [], start
            while image[offset:offset + 4] == self.FDT:
                size = int.from_bytes(image[offset + 4:offset + 8], 'big')
                if size < 40 or offset + size > len(image):
                    break
                blobs.append(image[offset:offset + size])
                offset += size
            if blobs and image[offset:offset + 2] == b'\x1f\x8b':
                return blobs
            start = image.find(self.FDT, start + 1)
        return []

    def uboot_version(self, uboot):
        match = self.BANNER.search(uboot or b'')
        return match[1].decode('ascii', 'replace') if match else None


def stage2(*members, trees=2):
    """aura, then FDTs, then gzip members: the shape update-m1n1 composes."""
    fdt = b'\xd0\x0d\xfe\xed' + (64).to_bytes(4, 'big') + bytes(56)
    return b'aura' + bytes(60) + fdt * trees + b''.join(gzip.compress(m) for m in members)


def banner(commit):
    # The version ALARM's uboot-aurora PKGBUILD writes to .scmversion.
    return (b'\0junk\0U-Boot 2026.07-aurora-src.20261220091928-g' + commit[:12].encode() +
            b' (Dec 20 2026 - 09:19:28 +0000)\0more')


class Packages(unittest.TestCase):
    def root(self, packages):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for name, version in packages:
            desc = Path(tmp.name) / 'var/lib/pacman/local' / f'{name}-{version}' / 'desc'
            desc.parent.mkdir(parents=True)
            desc.write_text(f'%NAME%\n{name}\n\n%VERSION%\n{version}\n\n%BASE%\n{name}\n\n%ARCH%\naarch64\n\n')
        return tmp.name

    def test_pinned_versions_pass(self):
        root = self.root([('uboot-aurora', UBOOT), ('linux-aurora', KERNEL), ('linux-aurora-headers', KERNEL)])
        self.assertEqual(pins.check_packages(root), {'uboot-aurora': UBOOT, 'linux-aurora': KERNEL})
        self.assertEqual(pins.main(['--root', root]), 0)

    def test_older_uboot_fails(self):
        root = self.root([('uboot-aurora', '2026.07.aurora15-1'), ('linux-aurora', KERNEL)])
        with self.assertRaisesRegex(pins.Mismatch, 'uboot-aurora 2026.07.aurora15-1 is installed'):
            pins.check_packages(root)
        self.assertEqual(pins.main(['--root', root]), 1)

    def test_older_kernel_fails(self):
        root = self.root([('uboot-aurora', UBOOT), ('linux-aurora', '7.3.0.aurora1-1')])
        with self.assertRaisesRegex(pins.Mismatch, 'linux-aurora 7.3.0.aurora1-1 is installed'):
            pins.check_packages(root)
        self.assertEqual(pins.main(['--root', root]), 1)

    def test_missing_package_fails(self):
        root = self.root([('linux-aurora', KERNEL)])
        with self.assertRaisesRegex(pins.Mismatch, 'uboot-aurora is not installed'):
            pins.check_packages(root)


class BootBin(unittest.TestCase):
    chain = Chain()

    def path(self, data):
        tmp = tempfile.NamedTemporaryFile(delete=False)
        self.addCleanup(Path(tmp.name).unlink)
        tmp.write(data)
        tmp.close()
        return tmp.name

    def test_pinned_commit_passes(self):
        path = self.path(stage2(banner(COMMIT)))
        self.assertIn('-g' + COMMIT[:12], pins.check_boot_bin(path, chain=self.chain))
        self.assertEqual(pins.main(['--boot-bin', path], chain=self.chain), 0)

    def test_banner_in_a_later_member(self):
        path = self.path(stage2(b'no banner here', banner(COMMIT)))
        self.assertIn(COMMIT[:12], pins.check_boot_bin(path, chain=self.chain))

    def test_other_commit_fails(self):
        path = self.path(stage2(banner(OTHER)))
        with self.assertRaisesRegex(pins.Mismatch, 'built from ' + OTHER[:12]):
            pins.check_boot_bin(path, chain=self.chain)
        self.assertEqual(pins.main(['--boot-bin', path], chain=self.chain), 1)

    def test_no_banner_fails(self):
        with self.assertRaisesRegex(pins.Mismatch, 'no U-Boot banner'):
            pins.check_boot_bin(self.path(stage2(b'not u-boot')), chain=self.chain)
        with self.assertRaisesRegex(pins.Mismatch, 'no U-Boot banner'):
            pins.check_boot_bin(self.path(b'aura without trees'), chain=self.chain)

    def test_banner_without_commit_fails(self):
        data = stage2(b'U-Boot 2026.07 (Dec 20 2026 - 10:10:10 +0000)')
        with self.assertRaisesRegex(pins.Mismatch, 'names no source commit'):
            pins.check_boot_bin(self.path(data), chain=self.chain)

    def test_missing_bootchain_fails(self):
        path = self.path(stage2(banner(COMMIT)))
        self.assertEqual(pins.main(['--boot-bin', path, '--bootchain', '/nonexistent/bootchain.py']), 1)


@unittest.skipUnless(pins.BOOTCHAIN.is_file(), 'needs the locked ALARM producer (scripts/fetch-inputs.py)')
class LockedProducerBootBin(BootBin):
    """The same cases through the updater the image build uses."""
    chain = None


class Wiring(unittest.TestCase):
    def test_prepare_root_checks_the_installed_packages(self):
        text = (ROOT / 'scripts/prepare-root').read_text()
        hardware = text.index('python3 /src/scripts/check-hardware-versions.py')
        self.assertGreater(text.index('python3 /src/scripts/check-boot-pins.py --root "$root"\n'), hardware)

    def test_pins_are_full_versions_and_commit(self):
        for version in (UBOOT, KERNEL):
            self.assertRegex(version, r'^(\d+:)?[^-\s]+-[0-9.]+$')
        self.assertRegex(COMMIT, r'^[0-9a-f]{40}$')


if __name__ == '__main__':
    unittest.main()
