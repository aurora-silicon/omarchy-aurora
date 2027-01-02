import os
from pathlib import Path
import re
import shutil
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


VISIBLE = ROOT / 'overlay/usr/lib/omarchy-aurora/limine-visible'
TEMPLATE = 'timeout: 1\nquiet: yes\ndefault_entry: 2\ninterface_branding: Omarchy Bootloader\n\n/+Omarchy\ncomment: x\n'


class LimineVisibility(unittest.TestCase):
    def run_visible(self, old=None, grub='', dropins=None):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            (base / 'grub').write_text(grub)
            (base / 'grub.d').mkdir()
            for name, text in (dropins or {}).items():
                (base / 'grub.d' / name).write_text(text)
            menu = base / 'limine.conf'
            menu.write_text(TEMPLATE)
            args = ['bash', str(VISIBLE), str(menu)]
            if old is not None:
                (base / 'old.conf').write_text(old)
                args.append(str(base / 'old.conf'))
            result = subprocess.run(args, capture_output=True, text=True, env=dict(
                os.environ, OMARCHY_AURORA_GRUB_DEFAULT=str(base / 'grub'), OMARCHY_AURORA_GRUB_DROPINS=str(base / 'grub.d')))
            self.assertEqual(result.returncode, 0, result.stderr)
            return menu.read_text()

    def test_a_visible_limine_menu_stays_visible_and_keeps_its_timeout(self):
        text = self.run_visible('timeout: 3\n\n/Aurora\n  protocol: linux\n  cmdline: console=tty0\n')
        self.assertTrue(text.startswith('timeout: 3\nquiet: no\n'))
        self.assertIn('/+Omarchy\ncomment: x\n', text)

    def test_limine_defaults_apply_when_the_old_menu_sets_nothing(self):
        self.assertTrue(self.run_visible('/Aurora\n  timeout: 9\n').startswith('timeout: 5\nquiet: no\n'))

    def test_a_quiet_short_menu_keeps_omarchys_settings(self):
        self.assertTrue(self.run_visible('timeout: 0\nquiet: yes\n/Aurora\n').startswith('timeout: 1\nquiet: yes\n'))

    def test_grub_timeout_and_style_come_from_its_defaults_and_dropins(self):
        self.assertTrue(self.run_visible(grub='GRUB_TIMEOUT=5\n', dropins={'90-x.cfg': 'GRUB_TIMEOUT=8\n'}).startswith('timeout: 8\nquiet: no\n'))
        self.assertTrue(self.run_visible(grub='GRUB_TIMEOUT=0\nGRUB_TIMEOUT_STYLE=hidden\n').startswith('timeout: 1\nquiet: yes\n'))
        self.assertTrue(self.run_visible(grub='GRUB_TIMEOUT=-1\n').startswith('timeout: no\nquiet: no\n'))

    def test_visibility_update_preserves_term_font_scale(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            (base / 'grub').write_text('GRUB_TIMEOUT=5\n')
            (base / 'grub.d').mkdir()
            menu = base / 'limine.conf'
            menu.write_text('timeout: 1\nquiet: yes\nterm_font_scale: 2x2\n\n/+Omarchy\n')
            result = subprocess.run(
                ['bash', str(VISIBLE), str(menu)], capture_output=True, text=True,
                env=dict(os.environ, OMARCHY_AURORA_GRUB_DEFAULT=str(base / 'grub'),
                         OMARCHY_AURORA_GRUB_DROPINS=str(base / 'grub.d')))
            self.assertEqual(result.returncode, 0, result.stderr)
            text = menu.read_text()
            self.assertTrue(text.startswith('timeout: 5\nquiet: no\nterm_font_scale: 2x2\n'))


class LimineTakeover(unittest.TestCase):
    def test_setup_and_updates_never_switch_the_loader(self):
        boot = (ROOT / 'overlay/usr/lib/omarchy-aurora/boot').read_text()
        dispatched = boot[boot.index('  setup-boot|update-takeover)'):boot.index('  update-verify)')]
        self.assertIn('if limine_active; then', dispatched)
        self.assertNotIn('limine-setup takeover', dispatched)
        self.assertIn('limine-setup takeover', boot[boot.index('  takeover)'):boot.index('  setup-boot|update-takeover)')])
        setup = (ROOT / 'overlay/usr/lib/omarchy-aurora/limine-setup').read_text()
        self.assertNotRegex(setup, r'(?m)^\s*systemctl enable')
        self.assertIn('disable limine-snapper-sync.service',
                      (ROOT / 'overlay/usr/lib/systemd/system-preset/79-omarchy-aurora.preset').read_text())

    def test_snapper_cleanup_syncs_limine_only_after_the_takeover(self):
        dropins = ROOT / 'overlay/usr/lib/systemd/system/snapper-cleanup.service.d'
        dropin = dropins / 'omarchy-aurora-limine.conf'
        # Sorts after limine-snapper-sync's limine-snapper-override.conf, so it replaces that list.
        self.assertGreater(dropin.name, 'limine-snapper-override.conf')
        post = [line for line in dropin.read_text().splitlines() if line.startswith('ExecStopPost=')]
        self.assertEqual(post[0], 'ExecStopPost=')
        self.assertIn('ExecStopPost=-/usr/bin/rm -f /run/limine-snapper-cleanup.lock', post)
        sync = [line for line in post if 'limine-snapper-sync' in line]
        self.assertEqual(len(sync), 1)
        self.assertIn('[ -f /var/lib/omarchy/limine.enabled ] && [ -f /etc/default/limine ] || exit 0', sync[0])

    def test_omarchy_manages_a_macs_limine_images_only_after_the_takeover(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location('prepare_runtime', ROOT / 'scripts/prepare-runtime.py')
        prepare = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(prepare)
        with tempfile.TemporaryDirectory() as directory:
            runtime = Path(directory) / 'runtime'
            backend = runtime / 'bin/omarchy-boot-backend'
            backend.parent.mkdir(parents=True)

            # Legacy (pre-v4.6.0) single-line upstream has_limine().
            backend.write_text('has_limine() { omarchy-cmd-present limine-entry-tool; }\n')
            prepare.patch_boot_backend(runtime)
            patched_legacy = backend.read_text()
            self.assertIn('limine-apple-gate --mac', patched_legacy)
            self.assertIn('/var/lib/omarchy/limine.enabled && -f /etc/default/limine', patched_legacy)

            # Upstream v4.6.0 Apple-gated has_limine() also requires /etc/default/limine.
            upstream_46 = (
                '#!/bin/bash\n'
                'limine_gate=${OMARCHY_LIMINE_GATE:-/var/lib/omarchy/limine.enabled}\n'
                'has_limine() {\n'
                '  omarchy-cmd-present limine-entry-tool || return 1\n'
                '  if omarchy-hw-aarch64-apple; then\n'
                '    [[ -e $limine_gate || -L $limine_gate ]]\n'
                '  else\n'
                '    return 0\n'
                '  fi\n'
                '}\n'
                'has_limine\n'
            )
            backend.write_text(upstream_46)
            prepare.patch_boot_backend(runtime)
            gate = Path(directory) / 'limine.enabled'
            default = Path(directory) / 'default-limine'
            stub_bin = Path(directory) / 'bin'
            stub_bin.mkdir()
            (stub_bin / 'omarchy-cmd-present').write_text('#!/bin/sh\nexit 0\n')
            (stub_bin / 'omarchy-cmd-present').chmod(0o755)
            hw_apple = stub_bin / 'omarchy-hw-aarch64-apple'
            hw_apple.write_text('#!/bin/sh\nexit "${STUB_NOT_MAC:-0}"\n')
            hw_apple.chmod(0o755)
            base_env = dict(
                os.environ,
                PATH=f'{stub_bin}:{os.environ["PATH"]}',
                OMARCHY_LIMINE_GATE=str(gate),
                OMARCHY_LIMINE_DEFAULT=str(default),
            )
            # Non-Mac with limine-entry-tool -> active.
            self.assertEqual(subprocess.run([BASH, str(backend)], env=dict(base_env, STUB_NOT_MAC='1')).returncode, 0)
            # Mac before takeover -> inactive.
            self.assertNotEqual(subprocess.run([BASH, str(backend)], env=base_env).returncode, 0)
            # Mac with gate marker alone (missing /etc/default/limine) -> still inactive.
            gate.write_text('')
            self.assertNotEqual(subprocess.run([BASH, str(backend)], env=base_env).returncode, 0)
            # Mac with dangling symlink gate marker and regular defaults -> inactive.
            gate.unlink()
            gate.symlink_to(Path(directory) / 'missing-gate-target')
            default.write_text('TARGET_OS_NAME="Omarchy"\n')
            self.assertNotEqual(subprocess.run([BASH, str(backend)], env=base_env).returncode, 0)
            # Mac with non-dangling symlink gate marker and regular defaults -> inactive.
            real_gate = Path(directory) / 'real-gate'
            real_gate.write_text('')
            gate.unlink()
            gate.symlink_to(real_gate)
            self.assertNotEqual(subprocess.run([BASH, str(backend)], env=base_env).returncode, 0)
            # Mac with regular gate marker and symlinked defaults -> inactive.
            gate.unlink()
            gate.write_text('')
            real_default = Path(directory) / 'real-default-limine'
            real_default.write_text('TARGET_OS_NAME="Omarchy"\n')
            default.unlink()
            default.symlink_to(real_default)
            self.assertNotEqual(subprocess.run([BASH, str(backend)], env=base_env).returncode, 0)
            # Mac with regular (non-symlink) gate marker and defaults -> active.
            default.unlink()
            default.write_text('TARGET_OS_NAME="Omarchy"\n')
            self.assertEqual(subprocess.run([BASH, str(backend)], env=base_env).returncode, 0)

            # Unrecognized upstream drift fails loudly.
            backend.write_text('has_limine() { return 0; }\n')
            with self.assertRaisesRegex(ValueError, 'upstream contract changed'):
                prepare.patch_boot_backend(runtime)


SETUP = ROOT / 'overlay/usr/lib/omarchy-aurora/limine-setup'
HELPERS = ROOT / 'overlay/usr/lib/omarchy-aurora'
BASH = shutil.which('bash')
MACHINE_ID = '0123456789abcdef0123456789abcdef'
GRUB_EFI = b'GRUB loader'
LIMINE_EFI = b'Limine loader'
OLD_MENU = 'timeout: 3\n\n/Aurora\n  protocol: linux\n  cmdline: root=UUID=x rw console=tty0 loglevel=7\n'
OLD_CARRY = '# the owner\'s own\nGRUB_CMDLINE_LINUX_DEFAULT="console=tty0"\n'
OWN_DEFAULT = 'TARGET_OS_NAME="Mine"\nKERNEL_CMDLINE[default]="old"\n'
OLD_UPDATE_GRUB = 'TARGET="/boot/efi/EFI/BOOT/BOOTAA64.EFI"\n'
NEW_UPDATE_GRUB = '# Written by omarchy-aurora: Limine owns ESP:/EFI/BOOT/BOOTAA64.EFI.\nTARGET="/boot/grub/grub-aa64.efi"\n'
# limine-update and limine-deploy stand in for the real ones; STUB_* inject
# their failures. cp truncates the backup copy named by STUB_CORRUPT_BACKUP.
STUBS = {
    # Writes what limine-update writes on the ESP: limine-install's copy of
    # Limine, the entry's history under its machine-id, the UKIs (removing a
    # stale one), then the menu entry.
    'limine-update': """#!/bin/sh
esp="$OMARCHY_AURORA_ESP" id=$(cat "$OMARCHY_AURORA_MACHINE_ID")
mkdir -p "$esp/EFI/Linux" "$esp/EFI/limine" "$esp/$id"
cat "$OMARCHY_AURORA_LIMINE_EFI" >"$esp/EFI/limine/limine_aa64.efi"
echo rebuilt >>"$esp/$id/limine_history"
case "$STUB_UPDATE" in fail) exit 1;; no-uki) exit 0;; esac
rm -f "$esp/EFI/Linux/omarchy_stale.efi"
printf 'new UKI' >"$esp/EFI/Linux/omarchy_linux-aurora.efi"
printf 'new fallback UKI' >"$esp/EFI/Linux/omarchy_linux-aurora-fallback.efi"
[ "$STUB_UPDATE" = no-entry ] || printf '  path: boot():/EFI/Linux/omarchy_linux-aurora.efi\\n' >>"$OMARCHY_AURORA_ESP/limine.conf"
""",
    'limine-deploy': """#!/bin/sh
slot="$OMARCHY_AURORA_ESP/EFI/BOOT/BOOTAA64.EFI"
[ "$STUB_DEPLOY" = fail ] && { printf partial >"$slot"; exit 1; }
cat "$OMARCHY_AURORA_LIMINE_EFI" >"$slot"
""",
    # Every attempt starts in the same second.
    'date': """#!/bin/sh
echo 20261201T000000Z
""",
    'cp': """#!/bin/sh
{real} "$@" || exit
for last; do :; done
case "$last" in
  "$OMARCHY_AURORA_BACKUP_ROOT"/*) [ -n "$STUB_CORRUPT_BACKUP" ] && [ -f "$last/$STUB_CORRUPT_BACKUP" ] && : >"$last/$STUB_CORRUPT_BACKUP" ;;
esac
exit 0
""",
}


def bash_has_associative_arrays():
    if not BASH:
        return False
    result = subprocess.run([BASH, '-c', 'echo ${BASH_VERSINFO[0]}'], capture_output=True, text=True)
    return result.returncode == 0 and int(result.stdout) >= 4


@unittest.skipUnless(bash_has_associative_arrays(), 'limine-setup needs bash 4 or later')
class LimineTakeoverRun(unittest.TestCase):
    """Run limine-setup takeover against a temporary root and check what a
    failed or finished takeover leaves: the ESP loader, the menu, Limine's
    defaults, update-grub's target, the carried command line and the gate."""

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        base = self.base = Path(self.directory.name)
        self.esp = base / 'esp'
        (self.esp / 'EFI/BOOT').mkdir(parents=True)
        self.loader = self.esp / 'EFI/BOOT/BOOTAA64.EFI'
        self.loader.write_bytes(GRUB_EFI)
        # The rest of an Asahi ESP, which the takeover never changes.
        (self.esp / 'm1n1').mkdir()
        (self.esp / 'm1n1/boot.bin').write_bytes(b'm1n1')
        self.menu = self.esp / 'limine.conf'
        (base / 'share').mkdir()
        (base / 'share/BOOTAA64.EFI').write_bytes(LIMINE_EFI)
        (base / 'share/limine.conf').write_text(TEMPLATE)
        (base / 'modules/6.18.0-aurora').mkdir(parents=True)
        (base / 'modules/6.18.0-aurora/pkgbase').write_text('linux-aurora\n')
        (base / 'machine-id').write_text(MACHINE_ID + '\n')
        (base / 'etc/default/grub.d').mkdir(parents=True)
        (base / 'etc/default/grub').write_text('GRUB_TIMEOUT=5\nGRUB_CMDLINE_LINUX_DEFAULT="loglevel=3 quiet"\n')
        (base / 'fstab').write_text('UUID=0b6f2c1e-6d2a-4c3e-9f45-5a1b2c3d4e5f / btrfs subvol=root 0 0\n')
        self.defaults = base / 'etc/default/limine'
        self.update_grub = base / 'etc/default/update-grub'
        self.update_grub.write_text(OLD_UPDATE_GRUB)
        self.carried = base / 'etc/default/grub.d/95-omarchy-aurora-previous-loader.cfg'
        self.gate = base / 'var/lib/omarchy/limine.enabled'
        self.backups = base / 'backups'
        bin_dir = base / 'bin'
        bin_dir.mkdir()
        for name, text in STUBS.items():
            (bin_dir / name).write_text(text.replace('{real}', shutil.which('cp')))
            (bin_dir / name).chmod(0o755)
        (bin_dir / 'update-grub').write_text('#!/bin/sh\n')
        (bin_dir / 'update-grub').chmod(0o755)
        self.env = dict(
            os.environ, PATH=f'{bin_dir}{os.pathsep}{os.environ["PATH"]}',
            OMARCHY_AURORA_ESP=str(self.esp), OMARCHY_AURORA_LIMINE_GATE=str(self.gate),
            OMARCHY_AURORA_LIMINE_DEFAULT=str(self.defaults), OMARCHY_AURORA_MENU_TEMPLATE=str(base / 'share/limine.conf'),
            OMARCHY_AURORA_LIMINE_EFI=str(base / 'share/BOOTAA64.EFI'), OMARCHY_AURORA_MODULES=str(base / 'modules'),
            OMARCHY_AURORA_MACHINE_ID=str(base / 'machine-id'), OMARCHY_AURORA_UPDATE_GRUB=str(bin_dir / 'update-grub'),
            OMARCHY_AURORA_UPDATE_GRUB_DEFAULT=str(self.update_grub), OMARCHY_AURORA_CARRIED=str(self.carried),
            OMARCHY_AURORA_BACKUP_ROOT=str(self.backups), OMARCHY_AURORA_MOUNTPOINT='true',
            OMARCHY_AURORA_LIMINE_UPDATE=str(bin_dir / 'limine-update'), OMARCHY_AURORA_LIMINE_DEPLOY=str(bin_dir / 'limine-deploy'),
            OMARCHY_AURORA_LIMINE_CMDLINE=str(HELPERS / 'limine-cmdline'), OMARCHY_AURORA_LIMINE_VISIBLE=str(HELPERS / 'limine-visible'),
            OMARCHY_AURORA_LIMINE_CARRY_CMDLINE=str(HELPERS / 'limine-carry-cmdline'),
            OMARCHY_AURORA_FSTAB=str(base / 'fstab'), OMARCHY_AURORA_GRUB_DEFAULT=str(base / 'etc/default/grub'),
            OMARCHY_AURORA_GRUB_DROPINS=str(base / 'etc/default/grub.d'), OMARCHY_AURORA_IMAGE_LAYOUT=str(base / 'none'))
        for name in ('STUB_UPDATE', 'STUB_DEPLOY', 'STUB_CORRUPT_BACKUP'):
            self.env.pop(name, None)

    def state(self):
        """Every file and directory on the ESP, and the files outside it."""
        read = lambda path: path.read_bytes() if path.is_file() else None
        esp = {str(path.relative_to(self.esp)): read(path) or 'directory' for path in sorted(self.esp.rglob('*'))}
        return {'esp': esp, 'defaults': read(self.defaults), 'update-grub': read(self.update_grub),
                'carried': read(self.carried), 'gate': self.gate.exists()}

    def esp_file(self, state, path):
        return state['esp'].get(path)

    def takeover(self, **stubs):
        result = subprocess.run([BASH, str(SETUP), 'takeover'], capture_output=True, text=True, env=dict(self.env, **stubs))
        leftovers = [p for p in self.base.rglob('*.new')]
        self.assertEqual(leftovers, [], result.stderr)
        return result

    def assert_failed_unchanged(self, before, **stubs):
        result = self.takeover(**stubs)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn('takeover not completed', result.stderr)
        self.assertEqual(self.state(), before)
        return result

    def old_limine_esp(self, carry=True, defaults=True):
        self.menu.write_text(OLD_MENU)
        if carry:
            self.carried.write_text(OLD_CARRY)
        if defaults:
            self.defaults.write_text(OWN_DEFAULT)

    def limine_trees(self):
        """What an earlier Limine left on the ESP: UKIs, its own copy of
        Limine, and the entry's history."""
        for path, data in (('EFI/Linux/omarchy_linux-aurora.efi', b'old UKI'), ('EFI/Linux/omarchy_stale.efi', b'stale UKI'),
                           ('EFI/Linux/rescue.efi', b'rescue UKI'), ('EFI/limine/limine_aa64.efi', b'old Limine'),
                           (f'{MACHINE_ID}/limine_history', b'old history\n')):
            (self.esp / path).parent.mkdir(parents=True, exist_ok=True)
            (self.esp / path).write_bytes(data)

    def test_a_grub_esp_becomes_limine(self):
        self.update_grub.unlink()
        result = self.takeover()
        self.assertEqual(result.returncode, 0, result.stderr)
        state = self.state()
        self.assertEqual(self.esp_file(state, 'EFI/BOOT/BOOTAA64.EFI'), LIMINE_EFI)
        menu = self.esp_file(state, 'limine.conf')
        self.assertIn(b'interface_branding: Omarchy Bootloader', menu)
        self.assertIn(b'term_font_scale: 2x2\n', menu)
        self.assertLess(menu.index(b'term_font_scale: 2x2\n'), menu.index(b'/+Omarchy'))
        self.assertIn(b'comment: machine-id=' + MACHINE_ID.encode(), menu)
        self.assertIn(b'boot():/EFI/Linux/omarchy_linux-aurora.efi', menu)
        self.assertEqual(self.esp_file(state, 'EFI/Linux/omarchy_linux-aurora.efi'), b'new UKI')
        self.assertEqual(self.esp_file(state, 'm1n1/boot.bin'), b'm1n1')
        self.assertIn(b'KERNEL_CMDLINE[default]="root=UUID=0b6f2c1e-6d2a-4c3e-9f45-5a1b2c3d4e5f rw rootflags=subvol=root', state['defaults'])
        self.assertEqual(state['update-grub'], NEW_UPDATE_GRUB.encode())
        self.assertIsNone(state['carried'])
        self.assertTrue(state['gate'])
        [backup] = self.backups.iterdir()
        self.assertEqual((backup / 'BOOTAA64.EFI').read_bytes(), GRUB_EFI)

    def test_a_limine_esp_keeps_its_command_line_and_its_backups(self):
        self.old_limine_esp(defaults=False)
        result = self.takeover()
        self.assertEqual(result.returncode, 0, result.stderr)
        state = self.state()
        self.assertEqual(self.esp_file(state, 'EFI/BOOT/BOOTAA64.EFI'), LIMINE_EFI)
        menu = self.esp_file(state, 'limine.conf')
        self.assertIn(b'timeout: 3\nquiet: no\n', menu)
        self.assertIn(b'term_font_scale: 2x2\n', menu)
        self.assertLess(menu.index(b'term_font_scale: 2x2\n'), menu.index(b'/+Omarchy'))
        self.assertEqual(self.esp_file(state, 'EFI/Linux/omarchy_linux-aurora.efi'), b'new UKI')
        self.assertIn(b'GRUB_CMDLINE_LINUX_DEFAULT="root=UUID=x rw console=tty0 loglevel=7"', state['carried'])
        self.assertEqual(state['update-grub'], NEW_UPDATE_GRUB.encode())
        self.assertTrue(state['gate'])
        [backup] = self.backups.iterdir()
        self.assertEqual((backup / 'limine.conf').read_text(), OLD_MENU)
        self.assertEqual((backup / self.carried.name).read_text(), OLD_CARRY)

    def test_a_partial_backup_changes_nothing(self):
        self.old_limine_esp()
        self.limine_trees()
        before = self.state()
        # A file of a saved directory is reported as that directory.
        for name, reported in (('BOOTAA64.EFI', 'BOOTAA64.EFI'), ('limine.conf', 'limine.conf'), ('limine', 'limine'),
                               (self.carried.name, self.carried.name), ('omarchy_linux-aurora.efi', 'esp/EFI/Linux'),
                               ('limine_aa64.efi', 'esp/EFI/limine'), ('limine_history', f'esp/{MACHINE_ID}')):
            with self.subTest(name):
                result = self.assert_failed_unchanged(before, STUB_CORRUPT_BACKUP=name)
                self.assertRegex(result.stderr, rf'cannot back up \S*{reported}; nothing was changed')

    def test_a_failed_command_line_changes_nothing(self):
        (self.base / 'fstab').write_text('')
        for setup in (lambda: None, self.old_limine_esp):
            setup()
            with self.subTest(menu=self.menu.exists()):
                self.assert_failed_unchanged(self.state())

    def test_no_uki_on_a_grub_esp_restores_grub_and_its_target(self):
        before = self.state()
        self.assertNotIn('limine.conf', before['esp'])
        self.assert_failed_unchanged(before, STUB_UPDATE='no-uki')

    def test_no_uki_on_a_limine_esp_restores_its_menu(self):
        self.old_limine_esp(carry=False, defaults=False)
        self.assert_failed_unchanged(self.state(), STUB_UPDATE='no-uki')

    def test_an_existing_carried_command_line_is_restored(self):
        self.old_limine_esp()
        self.assert_failed_unchanged(self.state(), STUB_UPDATE='no-uki')

    def test_failures_from_the_update_to_the_last_step_restore_everything(self):
        cases = {'update fails': {'STUB_UPDATE': 'fail'},
                 'no UKI': {'STUB_UPDATE': 'no-uki'},
                 'deploy fails after writing': {'STUB_DEPLOY': 'fail'},
                 'menu has no UKI entry after deploy': {'STUB_UPDATE': 'no-entry'}}
        for esp in ('grub', 'limine menu', 'limine menu and UKIs'):
            if esp == 'limine menu':
                self.old_limine_esp()
            if esp == 'limine menu and UKIs':
                self.limine_trees()
            before = self.state()
            for name, stubs in cases.items():
                with self.subTest(esp=esp, case=name):
                    self.assert_failed_unchanged(before, **stubs)

    def test_an_earlier_backup_is_never_overwritten(self):
        self.assertEqual(self.takeover().returncode, 0)
        [first] = self.backups.iterdir()
        saved = {p.name: p.read_bytes() for p in first.iterdir() if p.is_file()}
        self.assertEqual(saved['BOOTAA64.EFI'], GRUB_EFI)
        result = self.assert_failed_unchanged(self.state(), STUB_CORRUPT_BACKUP='BOOTAA64.EFI')
        self.assertIn('cannot back up', result.stderr)
        self.assertEqual({p.name: p.read_bytes() for p in first.iterdir() if p.is_file()}, saved)
        self.assertEqual(len(list(self.backups.iterdir())), 2)

    def test_a_failed_update_grub_target_restores_everything(self):
        self.update_grub.unlink()
        self.env['OMARCHY_AURORA_UPDATE_GRUB_DEFAULT'] = str(self.base / 'missing/update-grub')
        result = self.assert_failed_unchanged(self.state())
        self.assertIn('cannot point update-grub', result.stderr)
        self.assertFalse((self.base / 'missing').exists())

    def test_native_aurora_limine_state_is_backed_up_removed_and_restored_on_failure(self):
        self.old_limine_esp(defaults=False)
        aurora_state = self.esp / 'Aurora/limine/state'
        aurora_state.parent.mkdir(parents=True, exist_ok=True)
        aurora_state.write_text('native\n')
        before = self.state()

        # Corrupt backup of Aurora's state aborts cleanly without touching anything.
        result = self.assert_failed_unchanged(before, STUB_CORRUPT_BACKUP='state')
        self.assertRegex(result.stderr, r'cannot back up \S*state; nothing was changed')

        # A failure after removal restores Aurora's state file bit-for-bit.
        self.assert_failed_unchanged(before, STUB_UPDATE='fail')
        self.assertEqual(aurora_state.read_text(), 'native\n')

        # A successful takeover removes Aurora's state and preserves it in the backup.
        before_backups = set(self.backups.iterdir()) if self.backups.exists() else set()
        result = self.takeover()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(aurora_state.exists())
        new_backups = list(set(self.backups.iterdir()) - before_backups)
        self.assertEqual(len(new_backups), 1)
        self.assertEqual((new_backups[0] / 'aurora-limine/state').read_text(), 'native\n')

    def test_runtime_mode_removes_aurora_limine_state_and_restores_on_failure(self):
        self.old_limine_esp(defaults=True)
        self.gate.parent.mkdir(parents=True, exist_ok=True)
        self.gate.write_text('')
        aurora_state = self.esp / 'Aurora/limine/state'
        aurora_state.parent.mkdir(parents=True, exist_ok=True)
        aurora_state.write_text('native\n')

        # A corrupt backup aborts before retiring Aurora's state and removes the bad copy.
        result = subprocess.run([BASH, str(SETUP), 'runtime'], capture_output=True, text=True,
                                env={**self.env, 'STUB_CORRUPT_BACKUP': 'state'})
        self.assertNotEqual(result.returncode, 0)
        self.assertRegex(result.stderr, r'cannot back up \S*state; nothing was changed')
        self.assertEqual(aurora_state.read_text(), 'native\n')
        self.assertEqual(list(self.backups.glob('runtime-aurora-state.*')), [])

        # A failed runtime rebuild restores Aurora's native state so its hooks stay intact.
        for failure in ({'STUB_UPDATE': 'fail'}, {'STUB_DEPLOY': 'fail'}):
            with self.subTest(failure=failure):
                result = subprocess.run([BASH, str(SETUP), 'runtime'], capture_output=True, text=True,
                                        env={**self.env, **failure})
                self.assertNotEqual(result.returncode, 0)
                self.assertTrue(aurora_state.is_file())
                self.assertEqual(aurora_state.read_text(), 'native\n')
                self.assertEqual(list(self.backups.glob('runtime-aurora-state.*')), [])

        # If restoration fails (e.g. read-only ESP), keep the verified backup and report its path.
        ro_update = self.base / 'bin/ro-limine-update'
        ro_update.write_text(f'#!/bin/sh\nchmod 0555 "{aurora_state.parent}"\nexit 1\n')
        ro_update.chmod(0o755)
        try:
            result = subprocess.run([BASH, str(SETUP), 'runtime'], capture_output=True, text=True,
                                    env={**self.env, 'OMARCHY_AURORA_LIMINE_UPDATE': str(ro_update)})
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse(aurora_state.exists())
            match = re.search(r'verified backup kept at (\S+)', result.stderr)
            self.assertIsNotNone(match, result.stderr)
            kept = Path(match.group(1))
            self.assertTrue(kept.is_file())
            self.assertEqual(kept.read_text(), 'native\n')
        finally:
            aurora_state.parent.chmod(0o755)
        aurora_state.write_text('native\n')

        # A successful runtime rebuild retires Aurora's native state cleanly.
        result = subprocess.run([BASH, str(SETUP), 'runtime'], capture_output=True, text=True, env=self.env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(aurora_state.exists())

    def test_image_mode_sets_term_font_scale_before_entries_and_runtime_is_idempotent(self):
        # Upstream's default/limine/limine.conf has only global options and no
        # '/' entry until limine-update appends /+Omarchy.
        (self.base / 'share/limine.conf').write_text(
            'timeout: 1\nquiet: yes\ndefault_entry: 2\n'
            'interface_branding: Omarchy Bootloader\n'
            'term_background: 1a1b26\n'
        )
        (self.base / 'machine-id').write_text('uninitialized\n')
        image_update = self.base / 'bin/image-limine-update'
        image_update.write_text(
            '#!/bin/sh\n'
            'esp="$OMARCHY_AURORA_ESP" id=$(cat "$OMARCHY_AURORA_MACHINE_ID")\n'
            'mkdir -p "$esp/EFI/Linux" "$esp/$id"\n'
            'printf "new UKI" >"$esp/EFI/Linux/omarchy_linux-aurora.efi"\n'
            'printf "\\n/+Omarchy\\ncomment: machine-id=%s\\n'
            '  path: boot():/EFI/Linux/omarchy_linux-aurora.efi\\n" "$id" >>"$esp/limine.conf"\n'
        )
        image_update.chmod(0o755)
        env = {**self.env, 'OMARCHY_AURORA_LIMINE_UPDATE': str(image_update)}

        result = subprocess.run([BASH, str(SETUP), 'image'], capture_output=True, text=True, env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(list(self.base.rglob('*.new')), [])
        menu = self.menu.read_text()
        header, entries = menu.split('/+Omarchy', 1)
        self.assertIn('term_font_scale: 2x2\n', header)
        self.assertEqual(menu.count('term_font_scale:'), 1)
        self.assertEqual((self.base / 'machine-id').read_text(), 'uninitialized\n')

        # First-boot runtime keys machine-id and does not duplicate term_font_scale.
        (self.base / 'machine-id').write_text(MACHINE_ID + '\n')
        result = subprocess.run([BASH, str(SETUP), 'runtime'], capture_output=True, text=True, env=self.env)
        self.assertEqual(result.returncode, 0, result.stderr)
        menu = self.menu.read_text()
        self.assertEqual(menu.count('term_font_scale:'), 1)
        self.assertIn(f'comment: machine-id={MACHINE_ID}\n', menu)

    def test_runtime_mode_adds_term_font_scale_to_existing_menu_idempotently(self):
        self.gate.parent.mkdir(parents=True, exist_ok=True)
        self.gate.write_text('')
        self.defaults.write_text(OWN_DEFAULT)
        # Commented-out header lines and post-entry lines must not suppress the global setting.
        self.menu.write_text(
            'timeout: 1\nquiet: yes\ninterface_branding: Omarchy Bootloader\n'
            '# term_font_scale: 1x1\n\n'
            '/+Omarchy\ncomment: machine-id=' + MACHINE_ID + '\n'
            '  term_font_scale: 1x1\n'
        )
        for _ in range(2):
            result = subprocess.run([BASH, str(SETUP), 'runtime'], capture_output=True, text=True, env=self.env)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(list(self.base.rglob('*.new')), [])
            menu = self.menu.read_text()
            header, _ = menu.split('/+Omarchy', 1)
            self.assertIn('# term_font_scale: 1x1\nterm_font_scale: 2x2\n\n', header)
            self.assertEqual(len(re.findall(r'(?m)^\s*term_font_scale:', header)), 1)

    def test_explicit_term_font_scale_is_preserved_across_runtime_and_takeover(self):
        self.gate.parent.mkdir(parents=True, exist_ok=True)
        self.gate.write_text('')
        self.defaults.write_text(OWN_DEFAULT)
        for line in ('term_font_scale: 1x1', '  TERM_FONT_SCALE: 3x3'):
            with self.subTest(mode='runtime', line=line):
                self.menu.write_text(
                    f'timeout: 1\nquiet: yes\ninterface_branding: Omarchy Bootloader\n{line}\n\n'
                    f'/+Omarchy\ncomment: machine-id={MACHINE_ID}\n'
                )
                result = subprocess.run([BASH, str(SETUP), 'runtime'], capture_output=True, text=True, env=self.env)
                self.assertEqual(result.returncode, 0, result.stderr)
                menu = self.menu.read_text()
                header, _ = menu.split('/+Omarchy', 1)
                self.assertIn(f'{line}\n', header)
                self.assertNotIn('term_font_scale: 2x2', menu)

        # If a template already defines term_font_scale, takeover keeps it without duplicating.
        (self.base / 'share/limine.conf').write_text(
            'timeout: 1\nquiet: yes\ndefault_entry: 2\n'
            'interface_branding: Omarchy Bootloader\nterm_font_scale: 3x3\n\n'
            '/+Omarchy\ncomment: x\n'
        )
        self.menu.unlink()
        result = self.takeover()
        self.assertEqual(result.returncode, 0, result.stderr)
        menu = self.menu.read_text()
        header, _ = menu.split('/+Omarchy', 1)
        self.assertIn('term_font_scale: 3x3\n', header)
        self.assertNotIn('term_font_scale: 2x2', menu)


CARRY = ROOT / 'overlay/usr/lib/omarchy-aurora/limine-carry-cmdline'


class LimineCarryCommandLine(unittest.TestCase):
    def carry(self, menu):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            (base / 'old.conf').write_text(menu)
            dropin = base / 'grub.d' / '95-x.cfg'
            result = subprocess.run(['bash', str(CARRY), str(base / 'old.conf'), str(dropin)], capture_output=True, text=True)
            return result.returncode, dropin.read_text() if dropin.exists() else None

    def test_the_default_entrys_line_becomes_the_default_arguments(self):
        status, text = self.carry('timeout: 3\ndefault_entry: 2\n\n/Old\n  cmdline: quiet\n'
                                  '/Aurora\n  protocol: linux\n  cmdline: root=UUID=x rw console=tty0 loglevel=7\n')
        self.assertEqual(status, 0)
        self.assertIn('GRUB_CMDLINE_LINUX_DEFAULT="root=UUID=x rw console=tty0 loglevel=7"\n', text)

    def test_the_first_entry_is_the_default_when_none_is_named(self):
        status, text = self.carry('/A\n  kernel_cmdline: loglevel=6\n/B\n  cmdline: quiet\n')
        self.assertIn('GRUB_CMDLINE_LINUX_DEFAULT="loglevel=6"', text)

    def test_no_line_keeps_grubs_defaults(self):
        self.assertEqual(self.carry('/A\n  protocol: efi\n'), (0, None))

    def test_the_carried_line_reaches_the_uki(self):
        status, text = self.carry('/A\n  cmdline: root=UUID=y rw console=tty0\n')
        line = LimineCommandLine().run_cmdline(
            'UUID=0b6f2c1e-6d2a-4c3e-9f45-5a1b2c3d4e5f / btrfs subvol=root 0 0\n',
            'GRUB_CMDLINE_LINUX_DEFAULT="loglevel=3 quiet"\n', {'40-aurora.cfg': 'GRUB_CMDLINE_LINUX="user4k=on"\n', '95-x.cfg': text})[1]
        self.assertIn('KERNEL_CMDLINE[default]="root=UUID=0b6f2c1e-6d2a-4c3e-9f45-5a1b2c3d4e5f rw rootflags=subvol=root user4k=on console=tty0"', line)
        self.assertNotIn('quiet', line)


if __name__ == '__main__':
    unittest.main()
