import bz2
import gzip
import hashlib
import importlib.util
import io
import json
import lzma
import os
from pathlib import Path
import shutil
import stat
import struct
import subprocess
import sys
import tarfile
import tempfile
import tracemalloc
import unittest
import unittest.mock

ROOT = Path(__file__).resolve().parents[1]
CMDLINE = ROOT / 'overlay/usr/lib/omarchy-aurora/limine-cmdline'
UUID = '3b42ed12-b51f-4bf4-9ada-89e659d0f9da'

spec = importlib.util.spec_from_file_location('check_esp', ROOT / 'scripts/check-esp.py')
check_esp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check_esp)

LAYOUT = f'format=1\nroot_uuid={UUID}\nboot_uuid=6f1d2c3b-4a59-4e8d-9c7b-1a2b3c4d5e6f\nroot_subvolume=root\n'.encode()
# An initramfs as configure-root built it, before /etc/aurora/image-layout:
# aurora-root's build() returned at once.
BASE = [('init', 0o100755, b'#!/usr/lib/systemd/systemd\n'), ('usr', 0o40755, b''),
        ('usr/lib/modules/7.3.0-1-69-ARCH/kernel/drivers/usb/host/xhci-pci.ko.zst', 0o100644, b'\x28\xb5\x2f\xfd')]
# What it adds once the layout exists, as boot.img's initramfs carries it.
FIRST_BOOT = [('etc/aurora/image-layout', 0o100644, LAYOUT),
              ('usr/lib/aurora/aurora-initrd-root', 0o100755, b'#!/bin/bash\n'),
              ('usr/lib/systemd/system/aurora-initrd-root.service', 0o100644, b'[Unit]\n'),
              ('usr/lib/systemd/system/sysroot.mount.d/aurora-root.conf', 0o100644,
               b'[Unit]\nRequires=aurora-initrd-root.service\nAfter=aurora-initrd-root.service\n'),
              ('usr/lib/systemd/system/initrd.target.wants/aurora-initrd-root.service', 0o120777,
               b'../aurora-initrd-root.service')]


def cpio(entries):
    """A newc archive, as mkinitcpio writes it."""
    out = bytearray()
    for index, (name, mode, data) in enumerate(list(entries) + [('TRAILER!!!', 0, b'')]):
        encoded = name.encode() + b'\0'
        fields = [index + 1, mode, 0, 0, 1, 0, len(data), 0, 0, 0, 0, len(encoded), 0]
        out += b'070701' + b''.join(b'%08X' % field for field in fields) + encoded
        out += b'\0' * (-len(out) % 4) + data
        out += b'\0' * (-len(out) % 4)
    return bytes(out)


def pe(sections):
    """A minimal arm64 PE image with these (name, bytes) sections, padded as
    objcopy pads a UKI's: raw data to 512 bytes, exact virtual size."""
    header = 0x40
    table = header + 24
    offset = (table + 40 * len(sections) + 511) & ~511
    out = bytearray(b'MZ' + b'\0' * 0x3a + struct.pack('<I', header))
    out += b'PE\0\0' + struct.pack('<HHIIIHH', 0xaa64, len(sections), 0, 0, 0, 0, 0x22)
    bodies = bytearray()
    for name, data in sections:
        raw = (len(data) + 511) & ~511
        out += name.ljust(8, b'\0') + struct.pack('<IIIIIIHHI', len(data), 0x1000, raw, offset + len(bodies), 0, 0, 0, 0, 0)
        bodies += data + b'\0' * (raw - len(data))
    out += b'\0' * (offset - len(out))
    return bytes(out + bodies)


def uki(initrd):
    return pe([(b'.linux', b'kernel'), (b'.osrel', b'ID=arch\n'), (b'.cmdline', b'root=UUID= rw'), (b'.initrd', initrd)])


def zstd(data):
    try:
        from compression import zstd as module
        return module.compress(data)
    except ImportError:
        if not shutil.which('zstd'):
            raise unittest.SkipTest('needs compression.zstd or zstd')
        return subprocess.run(['zstd', '-q', '-c'], input=data, stdout=subprocess.PIPE, check=True).stdout


def image_cmdline(root_uuid):
    """The line limine-cmdline derives in an image build: no fstab yet, the
    mounted root's identity from configure-root, ALARM's GRUB defaults and
    aurora-boot's drop-ins."""
    with tempfile.TemporaryDirectory() as directory:
        base = Path(directory)
        (base / 'grub').write_text('GRUB_CMDLINE_LINUX="rootflags=subvol=root"\n'
                                   'GRUB_CMDLINE_LINUX_DEFAULT="quiet loglevel=3 console=tty0 splash"\n')
        (base / 'grub.d').mkdir()
        (base / 'grub.d/50-aurora-user4k.cfg').write_text('GRUB_CMDLINE_LINUX="$GRUB_CMDLINE_LINUX user4k=on"\n')
        limine = base / 'limine'
        limine.write_text('ESP_PATH="/boot/efi"\n')
        subprocess.run(['bash', str(CMDLINE)], check=True, env=dict(
            os.environ, OMARCHY_AURORA_FSTAB=str(base / 'fstab'), OMARCHY_AURORA_GRUB_DEFAULT=str(base / 'grub'),
            OMARCHY_AURORA_GRUB_DROPINS=str(base / 'grub.d'), OMARCHY_AURORA_LIMINE_DEFAULT=str(limine),
            OMARCHY_AURORA_IMAGE_LAYOUT=str(base / 'none'), OMARCHY_AURORA_ROOT_UUID=root_uuid,
            OMARCHY_AURORA_ROOT_OPTIONS='rw,relatime,compress=zstd:1,subvol=/root'))
        line = limine.read_text().split('KERNEL_CMDLINE[default]=', 1)[1].strip()
        return line.strip('"')


def menu(cmdline, uki_hash=None, extra=''):
    """Omarchy's limine.conf as limine-setup and limine-entry-tool leave it."""
    path = 'boot():/EFI/Linux/omarchy_linux-aurora.efi' + (f'#{uki_hash}' if uki_hash else '')
    return ('timeout: 3\ndefault_entry: 1\ninterface_branding: Omarchy Bootloader\n'
            'interface_branding_color: 85\n\n'
            '/+Omarchy\n'
            '### This OS entry is auto-generated by limine-entry-tool\n'
            'comment: Omarchy\n'
            'comment: order-priority=50\n'
            '  //linux-aurora\n'
            '  ### This kernel entry is auto-generated by limine-entry-tool\n'
            '  comment: Kernel version: 7.3.0-1-61-ARCH\n'
            '  comment: kernel-id=linux-aurora\n'
            '  protocol: efi\n'
            f'  path: {path}\n'
            f'  cmdline: {cmdline}\n' + extra)


class OmarchyEsp(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.esp = Path(self.directory.name)
        (self.esp / 'EFI/BOOT').mkdir(parents=True)
        (self.esp / 'EFI/Linux').mkdir(parents=True)
        (self.esp / 'Aurora/limine').mkdir(parents=True)
        # ALARM's producer writes this after configure-root; Omarchy's gate wins.
        (self.esp / 'Aurora/limine/state').write_text('native\n')
        (self.esp / 'EFI/BOOT/BOOTAA64.EFI').write_bytes(b'MZ\0limine\0limine.conf\0')
        self.uki = self.esp / 'EFI/Linux/omarchy_linux-aurora.efi'
        self.uki.write_bytes(uki(gzip.compress(cpio(BASE + FIRST_BOOT))))
        self.layout = self.esp.parent / (self.esp.name + '-image-layout')
        self.layout.write_bytes(LAYOUT)
        self.addCleanup(self.layout.unlink, missing_ok=True)
        self.cmdline = image_cmdline(UUID)
        self.digest = hashlib.blake2b(self.uki.read_bytes()).hexdigest()

    def check(self, text, root_uuid=UUID):
        (self.esp / 'limine.conf').write_text(text)
        return check_esp.check(self.esp, root_uuid)

    def test_image_command_line_names_the_mounted_root(self):
        self.assertEqual(self.cmdline, f'root=UUID={UUID} rw rootflags=subvol=root user4k=on quiet loglevel=3 console=tty0 splash')

    def test_omarchy_uki_menu_passes(self):
        self.assertIsNone(self.check(menu(self.cmdline)))
        self.assertIsNone(self.check(menu(self.cmdline, self.digest)))
        self.assertIsNone(self.check(menu(self.cmdline, self.digest.upper())))

    def test_uki_at_installer_limit_passes(self):
        os.truncate(self.uki, 64 * 1024 * 1024)
        self.assertIsNone(self.check(menu(self.cmdline)))

    def test_uki_one_byte_over_installer_limit_fails_before_hash_check(self):
        os.truncate(self.uki, 64 * 1024 * 1024 + 1)
        self.assertEqual(self.check(menu(self.cmdline, self.digest)),
                         'EFI/Linux/omarchy_linux-aurora.efi is 67108865 bytes, '
                         'exceeding the installer limit of 64 MiB (67108864 bytes)')

    def test_installer_limit_also_applies_to_other_efi_files(self):
        loader = self.esp / 'EFI/BOOT/BOOTAA64.EFI'
        os.truncate(loader, 64 * 1024 * 1024 + 1)
        self.assertIn('EFI/BOOT/BOOTAA64.EFI is 67108865 bytes', self.check(menu(self.cmdline)))

    def test_package_installs_compression_after_aurora_defaults(self):
        with tempfile.TemporaryDirectory() as pkgdir:
            env = dict(os.environ, OMARCHY_AURORA_SOURCE=str(ROOT), pkgdir=pkgdir)
            subprocess.run(['bash', '-ec', 'source packages/omarchy-aurora/PKGBUILD && package'],
                           cwd=ROOT, env=env, check=True)
            configs = Path(pkgdir) / 'etc/mkinitcpio.conf.d'
            self.assertTrue((configs / '99-omarchy-aurora-compression.conf').is_file())
            (configs / '90-aurora.conf').write_text('COMPRESSION=zstd\nCOMPRESSION_OPTIONS=(-1 -T0)\n')
            effective = subprocess.check_output(['bash', '-ec', """
                for conf in *.conf; do source "./$conf"; done
                printf '%s\\n' "$COMPRESSION" "${COMPRESSION_OPTIONS[@]}"
            """], cwd=configs, text=True)
            self.assertEqual(effective.splitlines(), ['zstd', '-12', '-T0'])

    def test_package_adds_the_snapshot_hook_to_aurora_hooks(self):
        with tempfile.TemporaryDirectory() as pkgdir:
            env = dict(os.environ, OMARCHY_AURORA_SOURCE=str(ROOT), pkgdir=pkgdir)
            subprocess.run(['bash', '-ec', 'source packages/omarchy-aurora/PKGBUILD && package'],
                           cwd=ROOT, env=env, check=True)
            # pacman's hooks rebuild the start file for a new usr/lib/initcpio/*.
            self.assertTrue((Path(pkgdir) / 'usr/lib/initcpio/install/omarchy-aurora-snapshots').is_file())
            configs = Path(pkgdir) / 'etc/mkinitcpio.conf.d'
            effective = ['bash', '-ec', 'for conf in *.conf; do source "./$conf"; done; printf "%s" "${HOOKS[*]}"']
            for hooks, added in (('base systemd asahi block sd-encrypt aurora-root filesystems fsck',
                                  ' omarchy-aurora-snapshots'),
                                 ('base udev asahi block encrypt filesystems fsck', '')):
                (configs / '90-aurora.conf').write_text('HOOKS=(' + hooks + ')\n')
                self.assertEqual(subprocess.check_output(effective, cwd=configs, text=True), hooks + added)

    def test_snapshot_hook_runs_the_overlay_hook_or_warns(self):
        with tempfile.TemporaryDirectory() as initcpio:
            env = dict(os.environ, OMARCHY_AURORA_INITCPIO=initcpio)
            run = ['bash', '-euc', 'warning() { printf "warning: $1\\n" "${@:2}"; }; '
                   'source overlay/usr/lib/initcpio/install/omarchy-aurora-snapshots; build']
            out = subprocess.run(run, cwd=ROOT, env=env, capture_output=True, text=True)
            self.assertEqual(out.returncode, 0, out.stderr)
            self.assertIn('warning: No ' + initcpio + '/install/sd-btrfs-overlayfs', out.stdout)
            (Path(initcpio) / 'install').mkdir()
            (Path(initcpio) / 'install/sd-btrfs-overlayfs').write_text('build() { echo overlay hook; }\n')
            out = subprocess.run(run, cwd=ROOT, env=env, capture_output=True, text=True)
            self.assertEqual((out.returncode, out.stdout), (0, 'overlay hook\n'), out.stderr)

    def test_cli_reports_ok_and_fail(self):
        script = ROOT / 'scripts/check-esp.py'
        (self.esp / 'limine.conf').write_text(menu(self.cmdline, self.digest))
        listing = self.esp.parent / (self.esp.name + '-listing.txt')
        self.addCleanup(listing.unlink, missing_ok=True)
        result = subprocess.run(['python3', str(script), str(self.esp), '--root-uuid', UUID.upper(),
                                 '--image-layout', str(self.layout), '--initrd-listing', str(listing)],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('omarchy esp: boot: ok', result.stdout)
        self.assertIn('omarchy esp: uki first-boot initramfs: ok', result.stdout)
        self.assertIn('-rw-r--r--    ' + str(len(LAYOUT)) + ' etc/aurora/image-layout', result.stdout)
        self.assertIn('lrwxrwxrwx         29 usr/lib/systemd/system/initrd.target.wants/aurora-initrd-root.service'
                      ' -> ../aurora-initrd-root.service\n', listing.read_text())
        result = subprocess.run(['python3', str(script), str(self.esp), '--root-uuid', '0' * 8 + UUID[8:],
                                 '--image-layout', str(self.layout)], capture_output=True, text=True)
        self.assertEqual(result.returncode, 1)
        self.assertIn('FAIL: linux-aurora: cmdline is missing root=UUID=', result.stdout)
        # The menu is right, but the UKI is configure-root's.
        self.uki.write_bytes(uki(gzip.compress(cpio(BASE))))
        (self.esp / 'limine.conf').write_text(menu(self.cmdline, hashlib.blake2b(self.uki.read_bytes()).hexdigest()))
        result = subprocess.run(['python3', str(script), str(self.esp), '--root-uuid', UUID,
                                 '--image-layout', str(self.layout)], capture_output=True, text=True)
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn('omarchy esp: boot: ok', result.stdout)
        self.assertIn("uki first-boot initramfs: FAIL: EFI/Linux/omarchy_linux-aurora.efi: initramfs lacks "
                      "Aurora's first-boot root: etc/aurora/image-layout, usr/lib/aurora/aurora-initrd-root", result.stdout)
        # The layout is part of the gate: it cannot be left out.
        result = subprocess.run(['python3', str(script), str(self.esp), '--root-uuid', UUID],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 2)

    def test_uki_initramfs_carries_the_first_boot_root(self):
        self.assertIsNone(check_esp.check_initrd(self.esp, self.layout))
        # mkinitcpio's early, uncompressed archive may come first; frames may repeat.
        early = cpio([('kernel', 0o40755, b''), ('kernel/x', 0o100644, b'early')])
        self.uki.write_bytes(uki(early + gzip.compress(cpio(BASE)) + gzip.compress(cpio(FIRST_BOOT))))
        self.assertIsNone(check_esp.check_initrd(self.esp, self.layout))
        members = check_esp.uki_initramfs(self.esp)
        self.assertEqual(members['kernel/x'], (0o100644, b'early'))
        self.assertEqual(members['etc/aurora/image-layout'], (0o100644, LAYOUT))

    def test_zstd_initramfs_as_omarchy_compresses_it(self):
        self.uki.write_bytes(uki(zstd(cpio(BASE + FIRST_BOOT))))
        self.assertIsNone(check_esp.check_initrd(self.esp, self.layout))

    def test_uki_built_before_the_layout_fails(self):
        self.uki.write_bytes(uki(zstd(cpio(BASE))))
        problem = check_esp.check_initrd(self.esp, self.layout)
        self.assertIn("initramfs lacks Aurora's first-boot root", problem)
        for name, _, _ in FIRST_BOOT:
            self.assertIn(name, problem)
        for index in range(len(FIRST_BOOT)):
            with self.subTest(missing=FIRST_BOOT[index][0]):
                self.uki.write_bytes(uki(gzip.compress(cpio(BASE + FIRST_BOOT[:index] + FIRST_BOOT[index + 1:]))))
                self.assertIn(FIRST_BOOT[index][0], check_esp.check_initrd(self.esp, self.layout))

    def test_another_images_layout_or_wrong_types_fail(self):
        self.layout.write_bytes(LAYOUT.replace(UUID.encode(), b'0' * 8 + UUID[8:].encode()))
        self.assertIn("image-layout differs from the image's", check_esp.check_initrd(self.esp, self.layout))
        self.layout.write_bytes(LAYOUT)
        wants = FIRST_BOOT[-1][0]
        self.uki.write_bytes(uki(gzip.compress(cpio(BASE + FIRST_BOOT[:-1] + [(wants, 0o100644, b'')]))))
        self.assertIn(f'{wants} is not a symlink', check_esp.check_initrd(self.esp, self.layout))

    def test_unreadable_uki_initramfs_fails(self):
        for data, message in [(b'MZ UKI linux-aurora', 'not a PE image'),
                              (pe([(b'.linux', b'kernel')]), 'has no .initrd section'),
                              (uki(b'not an initramfs'), 'unrecognized initramfs data'),
                              (uki(gzip.compress(cpio(BASE + FIRST_BOOT))[:-40]), 'cannot read its initramfs'),
                              (uki(cpio(BASE + FIRST_BOOT)[:-200]), 'truncated cpio member')]:
            with self.subTest(message=message):
                self.uki.write_bytes(data)
                self.assertIn(message, check_esp.check_initrd(self.esp, self.layout))
        self.uki.unlink()
        self.assertIn('cannot read its initramfs', check_esp.check_initrd(self.esp, self.layout))

    def test_a_second_uki_entry_fails(self):
        entry = menu(self.cmdline, self.digest).split('/+Omarchy\n', 1)[1]
        self.assertIn('2 entries for boot():/EFI/Linux/omarchy_linux-aurora.efi',
                      self.check(menu(self.cmdline, self.digest) + '\n/+Omarchy\n' + entry))

    def test_bundle_checks_the_archive_it_would_sign(self):
        if not shutil.which('zstd'):
            self.skipTest('needs zstd')
        (self.esp / 'limine.conf').write_text(menu(self.cmdline, self.digest))
        bundle = Path(self.directory.name + '-bundle')
        bundle.mkdir()
        self.addCleanup(shutil.rmtree, bundle)
        archive = bundle / 'omarchy-hyprland-filesystems.tar.zst'

        def pack(layout):
            # finalize-image's root.img may come before the ESP; the check reads past it.
            buffer = io.BytesIO()
            with tarfile.open(fileobj=buffer, mode='w', format=tarfile.GNU_FORMAT) as tar:
                tar.add(self.esp.parent / '.', './', recursive=False)
                for name, data in [('root.img', b'\0' * 65536),
                                   ('image.json', json.dumps({'root_uuid': UUID}).encode()), ('image-layout', layout)]:
                    if name == 'image.json':
                        tar.add(self.esp, './esp')
                    info = tarfile.TarInfo('./' + name)
                    info.size = len(data)
                    tar.addfile(info, io.BytesIO(data))
            archive.write_bytes(subprocess.run(['zstd', '-q', '-c'], input=buffer.getvalue(),
                                               stdout=subprocess.PIPE, check=True).stdout)
            Path(str(archive) + '.sha256').write_text(hashlib.sha256(archive.read_bytes()).hexdigest() + '  ' + archive.name + '\n')

        script = ROOT / 'scripts/check-esp.py'
        pack(LAYOUT)
        result = subprocess.run(['python3', str(script), '--bundle', str(archive)], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('omarchy esp: uki first-boot initramfs: ok', result.stdout)
        pack(LAYOUT.replace(b'boot_uuid=6f', b'boot_uuid=7f'))
        result = subprocess.run(['python3', str(script), '--bundle', str(archive)], capture_output=True, text=True)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("image-layout differs from the image's", result.stdout)
        Path(str(archive) + '.sha256').write_text('0' * 64 + '\n')
        result = subprocess.run(['python3', str(script), '--bundle', str(archive)], capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('does not match its .sha256', result.stderr)

    def test_tar_stream_places_metadata_first_and_unpack_stops_before_disk_images(self):
        if not shutil.which('zstd') or not shutil.which('tar'):
            self.skipTest('needs zstd and tar')
        (self.esp / 'limine.conf').write_text(menu(self.cmdline, self.digest))
        bundle_dir = Path(self.directory.name + '-ordered')
        bundle_dir.mkdir()
        self.addCleanup(shutil.rmtree, bundle_dir)
        shutil.copytree(self.esp, bundle_dir / 'esp')
        (bundle_dir / 'image-layout').write_bytes(LAYOUT)
        (bundle_dir / 'image.json').write_text(json.dumps({'root_uuid': UUID}) + '\n')
        (bundle_dir / 'omarchy-provenance.json').write_text('{"schema": 1}\n')
        (bundle_dir / 'boot.img').write_bytes(b'\xaa' * (256 * 1024))
        (bundle_dir / 'root.img').write_bytes(b'\x55' * (4 * 1024 * 1024))

        finalize_spec = importlib.util.spec_from_file_location('finalize_bundle', ROOT / 'scripts/finalize-bundle.py')
        finalize_bundle = importlib.util.module_from_spec(finalize_spec)
        finalize_spec.loader.exec_module(finalize_bundle)
        members = finalize_bundle.ordered_members(bundle_dir)
        self.assertEqual(members[:3], ['./esp', './image-layout', './image.json'])
        self.assertEqual(members[-2:], ['./boot.img', './root.img'])

        archive = Path(self.directory.name + '-ordered.tar.zst')
        self.addCleanup(archive.unlink, missing_ok=True)
        sha_path = Path(str(archive) + '.sha256')
        self.addCleanup(sha_path.unlink, missing_ok=True)
        tar_proc = subprocess.Popen(
            ['python3', str(ROOT / 'scripts/finalize-bundle.py'), '--tar-stream', str(bundle_dir)],
            stdout=subprocess.PIPE,
        )
        zstd_res = subprocess.run(['zstd', '-q', '-1', '-o', str(archive)], stdin=tar_proc.stdout)
        tar_proc.stdout.close()
        self.assertEqual(tar_proc.wait(), 0)
        self.assertEqual(zstd_res.returncode, 0)
        sha_path.write_text(hashlib.sha256(archive.read_bytes()).hexdigest() + '  ' + archive.name + '\n')

        # Confirm the emitted archive places all ESP files, image-layout, and
        # image.json strictly ahead of boot.img and root.img.
        listed = subprocess.check_output(['tar', '--zstd', '-tf', str(archive)], text=True).splitlines()
        normalized = [entry.removeprefix('./') for entry in listed]
        self.assertLess(normalized.index('image-layout'), normalized.index('boot.img'))
        self.assertLess(normalized.index('image.json'), normalized.index('boot.img'))
        self.assertLess(normalized.index('boot.img'), normalized.index('root.img'))
        self.assertIn('omarchy-provenance.json', normalized)
        for index, name in enumerate(normalized):
            if name == 'esp' or name.startswith('esp/'):
                self.assertLess(index, normalized.index('image-layout'))

        # Verify unpack_bundle stops before visiting boot.img or root.img.
        visited = []
        real_open = tarfile.open

        class TrackingTar:
            def __init__(self, inner):
                self._inner = inner

            def __enter__(self):
                self._inner.__enter__()
                return self

            def __exit__(self, *exc):
                return self._inner.__exit__(*exc)

            def __iter__(self):
                for member in self._inner:
                    visited.append(member.name.removeprefix('./'))
                    yield member

            def extract(self, *args, **kwargs):
                return self._inner.extract(*args, **kwargs)

        with tempfile.TemporaryDirectory() as out_dir:
            orig_tar_open = check_esp.tarfile.open
            check_esp.tarfile.open = lambda *a, **kw: TrackingTar(real_open(*a, **kw))
            try:
                unpacked = check_esp.unpack_bundle(archive, out_dir)
                self.assertEqual(check_esp.run(unpacked / 'esp', UUID, unpacked / 'image-layout'), 0)
            finally:
                check_esp.tarfile.open = orig_tar_open
        self.assertNotIn('boot.img', visited)
        self.assertNotIn('root.img', visited)
        self.assertIn('image-layout', visited)
        self.assertIn('image.json', visited)

    def test_aurora_native_menu_is_not_omarchys(self):
        text = ('timeout: 3\n\n/Aurora (linux-aurora)\n  protocol: linux\n'
                '  path: boot():/Aurora/limine/linux-aurora/Image\n'
                '  module_path: boot():/Aurora/limine/linux-aurora/initramfs.img\n'
                f'  cmdline: {self.cmdline}\n')
        self.assertEqual(self.check(text), "limine.conf is not Omarchy's menu")

    def test_menu_without_the_uki_entry_fails(self):
        text = menu(self.cmdline).replace('omarchy_linux-aurora.efi', 'omarchy_linux-other.efi')
        self.assertIn('no protocol: efi entry', self.check(text))
        self.assertIn('no protocol: efi entry', self.check(menu(self.cmdline).replace('protocol: efi', 'protocol: linux')))

    def test_missing_or_stale_uki_fails(self):
        self.uki.write_bytes(b'MZ rebuilt after the menu')
        self.assertIn('does not match the BLAKE2B hash', self.check(menu(self.cmdline, self.digest)))
        self.uki.unlink()
        self.assertEqual(self.check(menu(self.cmdline)), 'EFI/Linux/omarchy_linux-aurora.efi is missing from the ESP')

    def test_command_line_must_boot_the_image_root(self):
        other = image_cmdline('0b6f2c1e-6d2a-4c3e-9f45-5a1b2c3d4e5f')
        self.assertIn(f'cmdline is missing root=UUID={UUID}', self.check(menu(other)))
        self.assertIn('missing user4k=on', self.check(menu(self.cmdline.replace(' user4k=on', ''))))
        self.assertIn('missing rootflags=subvol=root',
                      self.check(menu(self.cmdline.replace('rootflags=subvol=root', 'rootflags=subvol=@'))))
        self.assertIn('cmdline is missing root=UUID=', self.check(menu('quiet user4k=on rootflags=subvol=root')))

    def test_dtb_path_and_foreign_loader_fail(self):
        self.assertIn('must not set dtb_path',
                      self.check(menu(self.cmdline, extra='  dtb_path: boot():/dtbs/apple/t8103-j274.dtb\n')))
        (self.esp / 'EFI/BOOT/BOOTAA64.EFI').write_bytes(b'MZ GRUB core /EFI/BOOT')
        self.assertEqual(self.check(menu(self.cmdline)), 'EFI/BOOT/BOOTAA64.EFI is not Limine')
        (self.esp / 'EFI/BOOT/BOOTAA64.EFI').write_bytes(b'')
        self.assertEqual(self.check(menu(self.cmdline)), 'EFI/BOOT/BOOTAA64.EFI is missing')

    def test_pe_section_span_avoids_reading_full_uki(self):
        payload = gzip.compress(cpio(BASE + FIRST_BOOT))
        big_kernel = b'\xaa' * (2 * 1024 * 1024)
        self.uki.write_bytes(pe([(b'.linux', big_kernel), (b'.osrel', b'ID=arch\n'), (b'.initrd', payload)]))

        class CountingStream:
            def __init__(self, inner):
                self._inner = inner
                self.bytes_read = 0

            def seek(self, *args):
                return self._inner.seek(*args)

            def tell(self):
                return self._inner.tell()

            def read(self, n=-1):
                chunk = self._inner.read(n)
                self.bytes_read += len(chunk)
                return chunk

        with self.uki.open('rb') as raw:
            counting = CountingStream(raw)
            span = check_esp.pe_section_span(counting, b'.initrd')
            self.assertIsNotNone(span)
            offset, size = span
            self.assertEqual(size, len(payload))
            self.assertLess(counting.bytes_read, 4096)
            raw.seek(offset)
            self.assertEqual(raw.read(size), payload)

        # Truncated PE section table and truncated section body raise ValueError.
        raw_pe = self.uki.read_bytes()
        self.assertEqual(check_esp.pe_section(raw_pe, b'.initrd'), payload)
        with self.assertRaisesRegex(ValueError, 'truncated PE section .initrd'):
            check_esp.pe_section(raw_pe[:-100], b'.initrd')
        with self.assertRaisesRegex(ValueError, 'truncated PE section table'):
            check_esp.pe_section(raw_pe[:0x40 + 24 + 20], b'.initrd')

    def test_streaming_initramfs_bounds_memory_on_large_regular_files(self):
        large_size = 4 * 1024 * 1024
        large_entries = [(f'usr/lib/firmware/blob-{i}.bin', 0o100644, bytes([i + 1]) * large_size) for i in range(4)]
        early = cpio([('kernel/x', 0o100644, b'early')])
        # Separate segments with NUL padding and concatenated compressed frames.
        archive = early + b'\0' * 16 + zstd(cpio(large_entries + BASE)) + b'\0' * 12 + gzip.compress(cpio(FIRST_BOOT))
        self.uki.write_bytes(uki(archive))

        tracemalloc.start()
        try:
            self.assertIsNone(check_esp.check_initrd(self.esp, self.layout))
            members = check_esp.uki_initramfs(self.esp, keep=check_esp.INITRD_CONTENT)
            _, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()

        # 16 MiB of regular-file payloads must not be retained in Python heap.
        self.assertLess(peak, 4 * 1024 * 1024)
        self.assertEqual(members['etc/aurora/image-layout'], (0o100644, len(LAYOUT), LAYOUT))
        self.assertEqual(members['usr/lib/firmware/blob-0.bin'], (0o100644, large_size, None))
        wants = FIRST_BOOT[-1][0]
        self.assertEqual(members[wants], (0o120777, len(b'../aurora-initrd-root.service'), b'../aurora-initrd-root.service'))

        # listing() output matches the full-bytes representation identically.
        rendered = check_esp.listing(members)
        self.assertIn(f'-rw-r--r-- {large_size:>10} usr/lib/firmware/blob-0.bin\n', rendered)
        self.assertIn(f'lrwxrwxrwx         29 {wants} -> ../aurora-initrd-root.service\n', rendered)
        self.assertIn(f'-rw-r--r-- {len(LAYOUT):>10} etc/aurora/image-layout\n', rendered)
        full_small = check_esp.initramfs(cpio(BASE + FIRST_BOOT))
        stream_small = check_esp.initramfs(io.BytesIO(cpio(BASE + FIRST_BOOT)), keep=check_esp.INITRD_CONTENT)
        self.assertEqual(check_esp.listing(stream_small), check_esp.listing(full_small))

    def test_streaming_decompress_formats_duplicates_and_corruption(self):
        raw_base = cpio(BASE)
        raw_first = cpio(FIRST_BOOT)
        for name, encode in [('gzip', gzip.compress),
                             ('xz', lambda b: lzma.compress(b, format=lzma.FORMAT_XZ)),
                             ('lzma', lambda b: lzma.compress(b, format=lzma.FORMAT_ALONE)),
                             ('bzip2', bz2.compress),
                             ('zstd', zstd)]:
            with self.subTest(format=name):
                # Duplicate entry in later frame overrides earlier entry.
                stale_layout = cpio([('etc/aurora/image-layout', 0o100644, b'stale')])
                combined = encode(stale_layout + raw_base) + encode(raw_first)
                self.uki.write_bytes(uki(combined))
                self.assertIsNone(check_esp.check_initrd(self.esp, self.layout))
                # Backward-compatible decompress(bytes, kind) preserves trailing bytes.
                out, rest = check_esp.decompress(encode(b'hello') + b'TAIL', name)
                self.assertEqual((out, rest), (b'hello', b'TAIL'))
                # Truncated compressed stream fails cleanly.
                self.uki.write_bytes(uki(encode(raw_base + raw_first)[:-20]))
                self.assertIn('cannot read its initramfs', check_esp.check_initrd(self.esp, self.layout))

        # 070702 (crc newc) magic is accepted identically to 070701.
        crc_cpio = cpio(BASE + FIRST_BOOT).replace(b'070701', b'070702')
        self.uki.write_bytes(uki(crc_cpio))
        self.assertIsNone(check_esp.check_initrd(self.esp, self.layout))

        # Corrupted zstd frame is caught as unreadable rather than crashing.
        self.uki.write_bytes(uki(b'\x28\xb5\x2f\xfd\xff\xff\xff\xff'))
        self.assertIn('cannot read its initramfs', check_esp.check_initrd(self.esp, self.layout))

    def test_buffered_stream_read_exact_clamps_to_requested_length(self):
        part1 = bytes(i % 251 for i in range(65532))
        part2 = bytes((i * 7 + 3) % 251 for i in range(65537))
        tail = b'TRAILING-BYTES-17'
        stream = check_esp._BufferedStream(io.BytesIO(part1 + part2 + tail))

        self.assertEqual(stream.read_exact(65532), part1)
        self.assertEqual(stream.peek(6), part2[:6])
        self.assertGreater(stream._available(), 65537)
        got = stream.read_exact(65537)
        self.assertEqual(len(got), 65537)
        self.assertEqual(got, part2)
        self.assertEqual(stream.read_exact(len(tail)), tail)
        self.assertEqual(stream.read_exact(1), b'')

    def test_subprocess_decompress_stream_zstd_fallback_and_early_abort(self):
        raw = cpio(BASE + FIRST_BOOT)
        orig_zstd = check_esp._zstd
        check_esp._zstd = None
        try:
            if shutil.which('zstd'):
                compressed = subprocess.run(['zstd', '-q', '-c'], input=raw,
                                            stdout=subprocess.PIPE, check=True).stdout
                for _ in range(50):
                    out, rest = check_esp.decompress(compressed, 'zstd')
                    self.assertEqual((out, rest), (raw, b''))
            else:
                cmd = [sys.executable, '-c', 'import sys; sys.stdout.buffer.write(sys.stdin.buffer.read())']
                for _ in range(50):
                    with check_esp._SubprocessDecompressStream(io.BytesIO(raw), cmd) as stream:
                        chunks = []
                        while chunk := stream.read(check_esp.CHUNK_SIZE):
                            chunks.append(chunk)
                    self.assertEqual(b''.join(chunks), raw)
        finally:
            check_esp._zstd = orig_zstd

        # Early abort halfway through a multi-MB stream must leave no zombie child or leaked pipes.
        big_raw = (b'0123456789abcdef' * 4096) * 64  # 4 MiB
        if shutil.which('zstd'):
            big_in = subprocess.run(['zstd', '-q', '-1', '-c'], input=big_raw,
                                    stdout=subprocess.PIPE, check=True).stdout
            abort_cmd = ['zstd', '-dcq']
        else:
            big_in = big_raw
            abort_cmd = [sys.executable, '-c', 'import sys; sys.stdout.buffer.write(sys.stdin.buffer.read())']

        stream = check_esp._SubprocessDecompressStream(io.BytesIO(big_in), abort_cmd)
        with self.assertRaisesRegex(RuntimeError, 'early abort'):
            with stream:
                first_chunk = stream.read(4096)
                self.assertTrue(first_chunk)
                raise RuntimeError('early abort')
        self.assertIsNotNone(stream._proc.poll())
        self.assertFalse(stream._feeder.is_alive())
        self.assertTrue(stream._proc.stdin.closed)
        self.assertTrue(stream._proc.stdout.closed)
        with self.assertRaises(ChildProcessError):
            os.waitpid(stream._proc.pid, os.WNOHANG)

    def test_subprocess_decompress_stream_lz4_repeated(self):
        if not shutil.which('lz4'):
            self.skipTest('needs lz4')
        raw = cpio(BASE + FIRST_BOOT)
        compressed = subprocess.run(['lz4', '-l', '-q', '-c'], input=raw,
                                    stdout=subprocess.PIPE, check=True).stdout
        self.assertTrue(compressed.startswith(b'\x02\x21\x4c\x18'))
        for _ in range(50):
            out, rest = check_esp.decompress(compressed, 'lz4')
            self.assertEqual((out, rest), (raw, b''))

    def test_zstd_framing_blocks_checksums_and_truncation(self):
        if not shutil.which('zstd'):
            self.skipTest('needs zstd')
        # Exercise empty, RLE (repeated), incompressible (raw), and normal compressed
        # blocks, both with and without content checksums, plus trailing bytes.
        payloads = [
            b'',
            b'A' * 200000,
            os.urandom(150000),
            cpio(BASE + FIRST_BOOT),
        ]
        for flags in (['--check'], ['--no-check']):
            frames = [
                subprocess.run(['zstd', '-q', '-c', *flags], input=payload,
                               stdout=subprocess.PIPE, check=True).stdout
                for payload in payloads
            ]
            combined = b''.join(frames) + b'TAIL-BYTES'
            expected = b''.join(payloads)
            out, rest = check_esp.decompress(combined, 'zstd')
            self.assertEqual((out, rest), (expected, b'TAIL-BYTES'))
            # Truncation at frame header, block header, block body, and checksum fails cleanly.
            sample = frames[-1]
            for cut in (5, 8, len(sample) // 2, len(sample) - 1):
                with self.assertRaises(check_esp.UNREADABLE):
                    check_esp.decompress(sample[:cut], 'zstd')


class OmarchyEspZstdSubprocessFallback(OmarchyEsp):
    """Run streaming zstd and UKI initramfs tests with check_esp._zstd forced to None."""

    def setUp(self):
        if not shutil.which('zstd'):
            self.skipTest('needs zstd')
        super().setUp()
        patcher = unittest.mock.patch.object(check_esp, '_zstd', None)
        patcher.start()
        self.addCleanup(patcher.stop)

    # Keep this subclass focused on the zstd decompression & UKI initramfs paths
    # so Python 3.14+ hosts always exercise the Python <3.14 zstd -dcq fallback.
    test_image_command_line_names_the_mounted_root = None
    test_omarchy_uki_menu_passes = None
    test_uki_at_installer_limit_passes = None
    test_uki_one_byte_over_installer_limit_fails_before_hash_check = None
    test_installer_limit_also_applies_to_other_efi_files = None
    test_package_installs_compression_after_aurora_defaults = None
    test_package_adds_the_snapshot_hook_to_aurora_hooks = None
    test_snapshot_hook_runs_the_overlay_hook_or_warns = None
    test_cli_reports_ok_and_fail = None
    test_a_second_uki_entry_fails = None
    test_bundle_checks_the_archive_it_would_sign = None
    test_tar_stream_places_metadata_first_and_unpack_stops_before_disk_images = None
    test_aurora_native_menu_is_not_omarchys = None
    test_menu_without_the_uki_entry_fails = None
    test_missing_or_stale_uki_fails = None
    test_command_line_must_boot_the_image_root = None
    test_dtb_path_and_foreign_loader_fail = None
    test_pe_section_span_avoids_reading_full_uki = None
    test_buffered_stream_read_exact_clamps_to_requested_length = None
    test_subprocess_decompress_stream_zstd_fallback_and_early_abort = None
    test_subprocess_decompress_stream_lz4_repeated = None


if __name__ == '__main__':
    unittest.main()
