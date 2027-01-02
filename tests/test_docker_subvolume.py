import importlib.util
from pathlib import Path
import re
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


def load_prepare_base():
    spec = importlib.util.spec_from_file_location('prepare_base', ROOT / 'scripts/prepare-base.py')
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


ALARM_PRODUCER_SAMPLE = (
    'size=6G\n'
    'mount "${loop}p3" "$mountroot"\n'
    'btrfs subvolume create "$mountroot/root"\n'
    'btrfs subvolume create "$mountroot/home"\n'
    'umount "$mountroot"\n'
    'mount -o subvol=root,compress=zstd:1 "${loop}p3" "$mountroot"\n'
    'chroot "$mountroot" userdel -r alarm\n'
    'if [[ $profile == arch-kde ]]; then\nfi\n'
    'if [[ $profile == arch-kde ]]; then\nfi\n'
    "printf 'UUID=%s / btrfs subvol=root,compress=zstd:1 0 0\\n"
    "UUID=%s /home btrfs subvol=home,compress=zstd:1 0 0\\n"
    "UUID=%s /boot ext4 defaults 0 2\\n"
    "UUID=%s /boot/efi vfat umask=0077 0 2\\n' "
    '"$root_uuid" "$root_uuid" "$boot_uuid" "$efi_uuid" > "$mountroot/etc/fstab"\n'
    'chroot "$mountroot" mkinitcpio -P\n'
    'if ! bash "$root/out/finalizer/$revision/images/finalize-image" "$image" "$profile" "$root/out/$profile-installer"; then\nfi\n'
    'python3 "$root/scripts/check-basics.py" --profile "${profile#arch-}" --esp "$root/out/$profile-installer/esp" \\\n'
    '  --boot-image "$root/out/$profile-installer/boot.img" --boot-uuid "$boot_uuid" --efi-uuid "$efi_uuid" \\\n'
    '  --root-uuid "$root_uuid"\n'
    'tar --sparse -C "$root/out/$profile-installer" -cf - . | zstd -T4 -3 -o "$root/out/$profile-filesystems.tar.zst"\n'
    'sha256sum "$root/out/$profile-filesystems.tar.zst" > "$root/out/$profile-filesystems.tar.zst.sha256"\n'
)


class DockerSubvolumeIsolation(unittest.TestCase):
    def setUp(self):
        self.prepare_base = load_prepare_base()
        self.extended = self.prepare_base.extend(ALARM_PRODUCER_SAMPLE)

    def test_docker_subvolume_is_created_as_top_level_sibling_outside_root(self):
        # docker must be created while the Btrfs top-level volume is mounted
        # (before umount and before mounting subvol=root), so Snapper snapshots
        # of the root subvolume never include /var/lib/docker.
        top_level_block = re.search(
            r'mount "\$\{loop\}p3" "\$mountroot"\n(.*?)umount "\$mountroot"\n',
            self.extended,
            re.S,
        )
        self.assertIsNotNone(top_level_block)
        created = re.findall(r'^btrfs subvolume create "\$mountroot/([^"]+)"$', top_level_block.group(1), re.M)
        self.assertEqual(created, ['root', 'home', 'docker'])
        self.assertNotIn('chattr', self.extended)
        self.assertNotIn('nodatacow', self.extended.lower())

    def test_generated_fstab_mounts_docker_subvolume_with_sibling_options(self):
        match = re.search(
            r'^(mkdir -p "\$mountroot/var/lib/docker"\nprintf .*? > "\$mountroot/etc/fstab")$',
            self.extended,
            re.M,
        )
        self.assertIsNotNone(match, 'expected /var/lib/docker mountpoint and fstab writer')
        snippet = match.group(1)
        root_uuid = '11111111-2222-3333-4444-555555555555'
        boot_uuid = '66666666-7777-8888-9999-aaaaaaaaaaaa'
        efi_uuid = 'ABCD-1234'
        with tempfile.TemporaryDirectory() as tmp:
            mountroot = Path(tmp)
            (mountroot / 'etc').mkdir()
            script = (
                'set -euo pipefail\n'
                f'mountroot={mountroot}\n'
                f'root_uuid={root_uuid}\n'
                f'boot_uuid={boot_uuid}\n'
                f'efi_uuid={efi_uuid}\n'
                f'{snippet}\n'
            )
            subprocess.run(['bash', '-c', script], check=True)
            self.assertTrue((mountroot / 'var/lib/docker').is_dir())
            rows = [line.split() for line in (mountroot / 'etc/fstab').read_text().splitlines() if line.strip()]

        by_mount = {row[1]: row for row in rows}
        self.assertEqual(list(by_mount), ['/', '/home', '/var/lib/docker', '/boot', '/boot/efi'])
        self.assertEqual(by_mount['/'], [f'UUID={root_uuid}', '/', 'btrfs', 'subvol=root,compress=zstd:1', '0', '0'])
        self.assertEqual(by_mount['/home'], [f'UUID={root_uuid}', '/home', 'btrfs', 'subvol=home,compress=zstd:1', '0', '0'])
        self.assertEqual(
            by_mount['/var/lib/docker'],
            [f'UUID={root_uuid}', '/var/lib/docker', 'btrfs', 'subvol=docker,compress=zstd:1', '0', '0'],
        )
        # Same Btrfs options (excluding subvol=) as / and /home so CoW + zstd:1
        # stay intact for Docker's overlayfs storage driver.
        root_opts = [opt for opt in by_mount['/'][3].split(',') if not opt.startswith('subvol=')]
        docker_opts = [opt for opt in by_mount['/var/lib/docker'][3].split(',') if not opt.startswith('subvol=')]
        self.assertEqual(docker_opts, root_opts)

    def test_extending_already_extended_producer_fails_closed(self):
        with self.assertRaises(ValueError):
            self.prepare_base.extend(self.extended)


if __name__ == '__main__':
    unittest.main()
