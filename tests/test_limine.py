import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
CMDLINE = ROOT / 'overlay/usr/lib/omarchy-aurora/limine-cmdline'


class LimineCommandLine(unittest.TestCase):
    def run_cmdline(self, fstab, grub, dropins, env=None):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            (base / 'fstab').write_text(fstab)
            (base / 'grub').write_text(grub)
            (base / 'grub.d').mkdir()
            for name, text in dropins.items():
                (base / 'grub.d' / name).write_text(text)
            limine = base / 'limine'
            limine.write_text('TARGET_OS_NAME="Omarchy"\nKERNEL_CMDLINE[default]="old"\n')
            result = subprocess.run(['bash', str(CMDLINE)], capture_output=True, text=True, env=dict(
                os.environ, OMARCHY_AURORA_FSTAB=str(base / 'fstab'), OMARCHY_AURORA_GRUB_DEFAULT=str(base / 'grub'),
                OMARCHY_AURORA_GRUB_DROPINS=str(base / 'grub.d'), OMARCHY_AURORA_LIMINE_DEFAULT=str(limine),
                OMARCHY_AURORA_IMAGE_LAYOUT=str(base / 'none'), **(env or {})))
            return result.returncode, limine.read_text()

    def test_grub_defaults_and_dropins_make_one_line(self):
        status, text = self.run_cmdline(
            'UUID=0b6f2c1e-6d2a-4c3e-9f45-5a1b2c3d4e5f / btrfs subvol=root,compress=zstd:1 0 0\n',
            'GRUB_CMDLINE_LINUX=""\nGRUB_CMDLINE_LINUX_DEFAULT="loglevel=3 quiet"\n'
            'GRUB_CMDLINE_LINUX="rootflags=subvol=root"\nGRUB_CMDLINE_LINUX_DEFAULT="quiet splash"\n',
            {'40-aurora-console.cfg': 'GRUB_CMDLINE_LINUX="${GRUB_CMDLINE_LINUX:+$GRUB_CMDLINE_LINUX }plymouth.ignore-serial-consoles"\n',
             '50-aurora-user4k.cfg': 'GRUB_CMDLINE_LINUX="$GRUB_CMDLINE_LINUX user4k=on"\n'})
        self.assertEqual(status, 0)
        self.assertEqual(text, 'TARGET_OS_NAME="Omarchy"\nKERNEL_CMDLINE[default]="root=UUID=0b6f2c1e-6d2a-4c3e-9f45-5a1b2c3d4e5f rw '
                         'rootflags=subvol=root plymouth.ignore-serial-consoles user4k=on quiet splash"\n')

    def test_image_build_root_identity_comes_from_the_caller(self):
        status, text = self.run_cmdline('', '', {}, {'OMARCHY_AURORA_ROOT_UUID': '7c8d9e0f-1a2b-4c3d-8e9f-0a1b2c3d4e5f',
                                                    'OMARCHY_AURORA_ROOT_OPTIONS': 'rw,subvolid=256,subvol=/root'})
        self.assertEqual(status, 0)
        self.assertIn('KERNEL_CMDLINE[default]="root=UUID=7c8d9e0f-1a2b-4c3d-8e9f-0a1b2c3d4e5f rw rootflags=subvol=root"', text)

    def test_unknown_root_stops_the_rebuild(self):
        status, text = self.run_cmdline('', '', {})
        self.assertGreaterEqual(status, 100)
        self.assertIn('KERNEL_CMDLINE[default]="old"', text)


if __name__ == '__main__':
    unittest.main()
