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

    def test_a_failed_takeover_leaves_no_gate_and_the_old_loader(self):
        setup = (ROOT / 'overlay/usr/lib/omarchy-aurora/limine-setup').read_text()
        undo = setup[setup.index('undo_takeover() {'):setup.index("trap 'rc=$?; ((rc == 0)) || undo_takeover' EXIT")]
        self.assertIn('((had_gate)) || rm -f "$gate"', undo)
        self.assertIn('rm -f "$limine_default"', undo)
        self.assertIn('restore "$esp/EFI/BOOT/BOOTAA64.EFI"', undo)
        # The rollback is armed before anything writes a gate file or derives
        # the command line, and disarmed only after the takeover has finished.
        armed = setup.index("trap 'rc=$?; ((rc == 0)) || undo_takeover' EXIT")
        self.assertLess(armed, setup.index(': >"$gate"'))
        self.assertLess(armed, setup.index('/usr/lib/omarchy-aurora/limine-cmdline ||'))
        self.assertGreater(setup.index('  trap - EXIT\n  # Snapshot entries'),
                           setup.index('/usr/lib/omarchy-aurora/limine-deploy ||'))

    def test_an_old_loader_that_cannot_be_saved_stops_the_takeover(self):
        setup = (ROOT / 'overlay/usr/lib/omarchy-aurora/limine-setup').read_text()
        self.assertIn('fail "cannot back up $file; nothing was changed"', setup)
        self.assertNotIn('cp -a "$file" "$backup/" || true', setup)
        # The backup is checked before the ESP is first written, and the
        # rollback restores the ESP only once this run has written it.
        self.assertLess(setup.index('cannot back up $file'), setup.index('touched_esp=1\n'))
        self.assertLess(setup.index('touched_esp=1\n'), setup.index('install -m600 "$menu_template" "$menu"'))
        self.assertIn('if ((touched_esp)); then', setup)

    def test_the_rollback_restores_only_verified_copies_of_changed_files(self):
        setup = (ROOT / 'overlay/usr/lib/omarchy-aurora/limine-setup').read_text()
        self.assertIn('restore() { [[ ${saved[$1]:-} == 1 ]] && cp -a', setup)
        self.assertIn('saved[$file]=1', setup)
        undo = setup[setup.index('undo_takeover() {'):setup.index("trap 'rc=$?; ((rc == 0)) || undo_takeover' EXIT")]
        self.assertIn('if ((touched_default)); then', undo)
        self.assertIn('restore "$limine_default"', undo)
        self.assertNotIn('cp -a "$backup/', undo)
        # A file counts as saved only after its copy compares equal, and
        # neither the defaults nor the ESP count as changed until every copy
        # has been made.
        self.assertLess(setup.index('cmp -s "$file"'), setup.index('saved[$file]=1'))
        self.assertLess(setup.index('saved[$file]=1'), setup.index('touched_default=1\n'))
        self.assertLess(setup.index('touched_default=1\n'), setup.index('cat >"$limine_default"'))
        self.assertLess(setup.index('touched_default=1\n'), setup.index('/usr/lib/omarchy-aurora/limine-cmdline ||'))

    def test_omarchy_manages_a_macs_limine_images_only_after_the_takeover(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location('prepare_runtime', ROOT / 'scripts/prepare-runtime.py')
        prepare = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(prepare)
        with tempfile.TemporaryDirectory() as directory:
            backend = Path(directory) / 'omarchy-boot-backend'
            backend.write_text('has_limine() { omarchy-cmd-present limine-entry-tool; }\n')
            prepare.replace(backend, 'has_limine() { omarchy-cmd-present limine-entry-tool; }', 'x')
        source = (ROOT / 'scripts/prepare-runtime.py').read_text()
        self.assertIn("limine-apple-gate --mac", source)
        self.assertIn('/var/lib/omarchy/limine.enabled && -f /etc/default/limine', source)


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
