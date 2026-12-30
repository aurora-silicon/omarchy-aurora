"""previous-kernel: an update keeps the kernel that runs in Omarchy's Limine menu."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'overlay/usr/lib/omarchy-aurora/previous-kernel'
HOOKS = ROOT / 'overlay/usr/share/libalpm/hooks'
CLEANUP_DROPIN = ROOT / 'overlay/usr/lib/systemd/system/linux-modules-cleanup.service.d/omarchy-aurora-previous-kernel.conf'
INSTALL = ROOT / 'packages/omarchy-aurora/omarchy-aurora.install'
OLD, NEW = '7.3.0-1-99-ARCH', '7.4.0-1-1-ARCH'
MARGIN = 4 * 1024 * 1024
# limine-entry-tool, as far as this script uses it.
TOOL = '''#!/bin/bash
echo "$*" >>"$FAKE/log"
target=$OMARCHY_AURORA_ESP/EFI/Linux/omarchy_$2.efi menu=$OMARCHY_AURORA_ESP/limine.conf
case $1 in
--add-uki) [[ ! -e $FAKE/refuse ]] || exit 1
  cp "$3" "$target"; grep -qx "  //$2" "$menu" || printf '  //%s\\n  comment: %s\\n' "$2" "$5" >>"$menu" ;;
--remove-uki) rm -f "$target"; sed -i "\\\\#^  //$2\\$#d" "$menu" ;;
esac
'''


@unittest.skipUnless(shutil.which('objcopy'), 'needs objcopy')
class PreviousKernel(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name)
        self.esp, self.modules = self.base / 'esp', self.base / 'modules'
        self.kept, self.off = self.base / 'kept', self.base / 'off'
        (self.esp / 'EFI/Linux').mkdir(parents=True)
        self.menu = self.esp / 'limine.conf'
        self.menu.write_text('/+Omarchy\n  //linux-aurora\n')
        self.uki = self.esp / 'EFI/Linux/omarchy_linux-aurora.efi'
        self.previous = self.esp / 'EFI/Linux/omarchy_linux-aurora-previous.efi'
        for name in ('gate', 'limine'):
            (self.base / name).touch()
        (self.base / 'tool').write_text(TOOL)
        (self.base / 'tool').chmod(0o755)
        (self.base / 'bin').mkdir()
        # First in PATH, where the script would find the pacman of the host.
        self.host_pacman = self.base / 'host-pacman'
        path = self.base / 'bin/pacman'
        path.write_text(f'#!/bin/bash\necho "$*" >>"{self.host_pacman}"\nexit 1\n')
        path.chmod(0o755)
        self.started('root')
        self.free(10 ** 9)
        self.install(OLD)
        self.write_uki(OLD)

    def tearDown(self):
        asked = self.host_pacman.read_text() if self.host_pacman.exists() else ''
        self.assertEqual(asked, '', "the script asked the host's pacman")

    def free(self, size, total=10 ** 9):
        path = self.base / 'bin/df'
        path.write_text(f'#!/bin/bash\n[[ $* == *--output=size* ]] && set -- {total} || set -- {size}\n'
                        'printf "head\\n%s\\n" "$1"\n')
        path.chmod(0o755)

    def started(self, subvol):
        (self.base / 'cmdline').write_text(f'root=UUID=x rw rootflags=subvol={subvol} quiet\n')

    def snapshot(self, *names, machine='a' * 32):
        """Start files that limine-snapper-sync keeps for snapshots in the menu."""
        (self.base / 'machine-id').write_text('a' * 32 + '\n')
        history = self.esp / machine / 'limine_history'
        history.mkdir(parents=True, exist_ok=True)
        for name in names:
            shutil.copy(self.uki, history / f'omarchy_linux-aurora.efi_sha256_{name}')
        (history / 'snapshots.json').write_text('{}')
        return history

    def pacman(self, installed, offered, release):
        """A pacman with this linux-aurora installed, holding RELEASE, and that one in its repository."""
        path = self.base / 'pacman'
        path.write_text(f"""#!/bin/bash
case $1 in
-Q) echo 'linux-aurora {installed}' ;;
-Si) [[ -n '{offered}' ]] || exit 1; printf 'Name            : linux-aurora\\nVersion         : %s\\n' '{offered}' ;;
-Qlq) echo '/usr/lib/modules/{release}/pkgbase' ;;
esac
""")
        path.chmod(0o755)
        return str(path)

    def check(self, status, running=OLD, pacman='false'):
        before = sorted(path for path in self.base.rglob('*'))
        out = self.run_script('check', running, pacman, status)
        self.assertEqual(sorted(path for path in self.base.rglob('*')), before)
        return out

    def write_uki(self, release, path=None):
        (self.base / 'uname').write_bytes(release.encode())
        subprocess.run(['objcopy', '--add-section', f'.uname={self.base / "uname"}',
                        '--set-section-flags', '.uname=alloc,readonly,data', shutil.which('true'),
                        str(path or self.uki)], check=True)

    def install(self, release, generation=None):
        directory = self.modules / release
        directory.mkdir(parents=True)
        for name in ('vmlinuz', 'modules.dep', 'modules.builtin', 'driver.ko'):
            (directory / name).write_text(release)
        (directory / 'pkgbase').write_text('linux-aurora\n')
        if generation:
            (directory / 'dtb-abi').write_text(f'{generation}\n')

    def run_script(self, mode, running=OLD, pacman='false', status=0):
        result = subprocess.run(['bash', str(SCRIPT), mode], capture_output=True, text=True, env=dict(
            os.environ, PATH=f'{self.base / "bin"}:{os.environ["PATH"]}', FAKE=str(self.base),
            OMARCHY_AURORA_ESP=str(self.esp), OMARCHY_AURORA_MACHINE_ID=str(self.base / 'machine-id'),
            OMARCHY_AURORA_LIMINE_GATE=str(self.base / 'gate'),
            OMARCHY_AURORA_LIMINE_DEFAULT=str(self.base / 'limine'), OMARCHY_AURORA_KEEP_OFF=str(self.off),
            OMARCHY_AURORA_MODULES=str(self.modules), OMARCHY_AURORA_KEPT=str(self.kept),
            OMARCHY_AURORA_SNAPPER_CONFIG=str(self.base / 'snapper'),
            OMARCHY_AURORA_LIMINE_CMDLINE=str(self.base / 'bin/cmdline'),
            OMARCHY_AURORA_ENTRY_TOOL=str(self.base / 'tool'), OMARCHY_AURORA_PACMAN=pacman,
            OMARCHY_AURORA_RUNNING=running, OMARCHY_AURORA_PROC_CMDLINE=str(self.base / 'cmdline')))
        self.assertEqual(result.returncode, status, result.stdout + result.stderr)
        self.assertEqual(result.stderr, '')
        return result.stdout

    def update(self, old=OLD, new=NEW, running=OLD, written=True, generation=None):
        """One transaction: our first hook, pacman, limine-mkinitcpio-hook, our second hook."""
        out = self.run_script('keep', running)
        shutil.rmtree(self.modules / old)
        self.install(new, generation)
        if written:
            self.write_uki(new)
        return out + self.run_script('restore', running)

    def entries(self):
        return [line.strip() for line in self.menu.read_text().splitlines() if line.startswith('  //')]

    def assert_only_new(self):
        self.assertEqual(self.entries(), ['//linux-aurora'])
        self.assertFalse(self.previous.exists())
        # What still runs keeps its modules until a later update.
        self.assertFalse((self.modules / OLD / 'pkgbase').exists())
        self.run_script('restore', NEW)
        self.assertEqual([path.name for path in self.modules.iterdir()], [NEW])

    def test_the_hosts_pacman_is_not_asked(self):
        self.run_script('cleanup')
        self.update()
        self.assertFalse(self.host_pacman.exists())
        # An empty name would reach it, so the stand-in is where the host's would be.
        self.run_script('restore', pacman='')
        self.assertIn('-Qlq linux-aurora', self.host_pacman.read_text())
        self.host_pacman.unlink()

    def test_an_update_keeps_the_running_kernel_after_the_new_one(self):
        before = self.uki.read_bytes()
        self.assertIn(f'kept {OLD}', self.update())
        self.assertEqual(self.entries(), ['//linux-aurora', '//linux-aurora-previous'])
        self.assertEqual(self.previous.read_bytes(), before)
        kept = self.modules / OLD
        self.assertEqual((kept / 'driver.ko').read_text(), OLD)
        # No installed kernel to update-aura or limine-setup.
        self.assertFalse((kept / 'pkgbase').exists() or (kept / 'vmlinuz').exists())
        self.assertFalse(self.kept.exists())

    def test_the_next_update_replaces_the_kept_kernel(self):
        self.update()
        self.update(old=NEW, new='7.4.1-1-1-ARCH', running=NEW)
        self.assertEqual(sorted(path.name for path in self.modules.iterdir()), [NEW, '7.4.1-1-1-ARCH'])
        self.assertIn(NEW.encode(), self.previous.read_bytes())

    def test_a_new_kernel_that_never_started_does_not_replace_the_kept_one(self):
        self.update()
        before = self.previous.read_bytes()
        self.update(old=NEW, new='7.4.1-1-1-ARCH', running=OLD)
        self.assertEqual(self.previous.read_bytes(), before)
        self.assertEqual(sorted(path.name for path in self.modules.iterdir()), [OLD, '7.4.1-1-1-ARCH'])

    def second_update_without_restart(self, free, written=True, between=None):
        newest = '7.4.1-1-1-ARCH'
        self.update()
        self.free(free)
        out = self.run_script('keep', OLD)
        shutil.rmtree(self.modules / NEW)
        self.install(newest)
        if between:
            between()
        out += self.run_script('room', OLD)
        seen = self.uki.exists()
        if written:
            self.write_uki(newest)
        return newest, seen, out + self.run_script('restore', OLD)

    def test_a_second_update_without_a_restart_makes_room(self):
        before = self.uki.read_bytes()
        newest, seen, out = self.second_update_without_restart(10 ** 6)
        self.assertFalse(seen)
        self.assertIn(f'removing the start file of {NEW}', out)
        self.assertIn(newest.encode(), self.uki.read_bytes())
        self.assertEqual(self.previous.read_bytes(), before)
        self.assertEqual(self.entries(), ['//linux-aurora', '//linux-aurora-previous'])
        self.assertEqual(sorted(path.name for path in self.modules.iterdir()), [OLD, newest])

    def test_room_changes_nothing_with_enough_space(self):
        self.assertTrue(self.second_update_without_restart(10 ** 9)[1])

    def test_room_keeps_a_start_file_that_still_has_its_modules(self):
        self.assertTrue(self.second_update_without_restart(0, between=lambda: self.install(NEW))[1])

    def test_room_needs_a_complete_kept_kernel(self):
        self.assertTrue(self.second_update_without_restart(
            0, between=lambda: (self.modules / OLD / 'modules.dep').unlink())[1])

    def test_room_needs_the_kept_entry(self):
        self.assertTrue(self.second_update_without_restart(0, between=self.previous.unlink)[1])

    def test_room_never_removes_the_running_kernels_start_file(self):
        self.run_script('keep')
        shutil.rmtree(self.modules / OLD)
        self.install(NEW)
        self.write_uki(OLD, self.previous)
        self.free(0)
        self.assertEqual(self.run_script('room'), '')
        self.assertTrue(self.uki.exists())

    def test_a_failed_second_update_says_what_still_starts(self):
        out = self.second_update_without_restart(0, written=False)[2]
        self.assertIn('choose linux-aurora-previous in the boot menu', out)
        self.assertTrue(self.previous.exists())
        self.assertTrue((self.modules / OLD / 'modules.dep').exists())

    def test_reinstalling_the_same_release_changes_nothing(self):
        self.run_script('keep')
        self.run_script('restore')
        self.assertEqual(self.entries(), ['//linux-aurora'])
        self.assertTrue((self.modules / OLD / 'pkgbase').exists())
        self.assertFalse(self.kept.exists())

    def test_a_new_kernel_that_could_not_be_written_leaves_the_old_one_whole(self):
        self.assertIn('modules are back', self.update(written=False))
        self.assertEqual((self.modules / OLD / 'driver.ko').read_text(), OLD)
        self.assertIn(OLD.encode(), self.uki.read_bytes())

    def test_a_second_update_that_could_not_be_written_says_so_too(self):
        third = '7.4.1-1-1-ARCH'
        self.update(written=False)
        out = self.update(old=NEW, new=third, written=False)
        self.assertIn(f'keeps starting {OLD}', out)
        self.assertIn('limine-update', out)
        self.assertEqual((self.modules / OLD / 'driver.ko').read_text(), OLD)
        self.assertEqual(sorted(path.name for path in self.modules.iterdir()), [OLD, third])

    def test_without_room_only_the_new_kernel_stays(self):
        self.free(1000)
        self.assertIn('no room', self.update())
        self.assert_only_new()

    def test_a_kept_kernel_makes_room_for_the_new_one(self):
        self.update()
        self.free(1000)
        self.run_script('keep', NEW)
        self.assertFalse(self.previous.exists())

    def test_the_running_kept_kernel_does_not_make_room(self):
        self.update()
        self.free(1000)
        self.run_script('keep', OLD)
        self.assertTrue(self.previous.exists())

    def test_snapshot_files_that_leave_no_room_stop_the_update(self):
        self.snapshot('1', '2')
        self.free(self.uki.stat().st_size + MARGIN)
        out = self.check(1)
        self.assertIn('nothing was changed', out)
        self.assertIn('in /etc/limine-snapper-sync.conf', out)
        self.assertIn('limine-snapper-remove', out)
        self.free(self.uki.stat().st_size + MARGIN + 1)
        self.assertEqual(self.check(0), '')

    def test_the_advised_limit_leaves_the_room_and_names_the_file_that_sets_it(self):
        self.snapshot('1')
        (self.base / 'limine').write_text('LIMIT_USAGE_PERCENT=92\n')
        need = self.uki.stat().st_size + MARGIN + 1
        short = need - 1
        self.free(short, total=need * 4)
        self.assertIn(f'LIMIT_USAGE_PERCENT=75 in {self.base / "limine"},', self.check(1))
        # At 75 % exactly the room that is one byte short would be left.
        self.free(short, total=(need - 1) * 4)
        self.assertIn('LIMIT_USAGE_PERCENT=74 ', self.check(1))
        self.free(short, total=need * 100)
        self.assertIn('LIMIT_USAGE_PERCENT=85 ', self.check(1))

    def test_the_message_says_how_much_is_missing(self):
        self.snapshot('1')
        need = self.uki.stat().st_size + MARGIN + 1
        self.free(need - 1)
        self.assertIn(' needs 1 byte more free space ', self.check(1))
        self.free(need - 1000)
        self.assertIn(' needs 1000 bytes more free space ', self.check(1))

    def test_no_limit_is_advised_if_the_snapshot_files_are_too_small(self):
        self.snapshot('1')
        self.free(MARGIN)
        out = self.check(1)
        self.assertIn('removing all of them is not enough', out)
        self.assertIn('limine-snapper-remove', out)
        self.assertNotIn('LIMIT_USAGE_PERCENT', out)
        self.free(MARGIN + 1)
        out = self.check(1)
        self.assertIn('LIMIT_USAGE_PERCENT=', out)
        self.assertNotIn('not enough', out)

    def unreadable(self, *paths):
        """A stat that fails for these files, as if they went away in between."""
        path = self.base / 'bin/stat'
        path.write_text('#!/bin/bash\ncase "${@: -1}" in ' + ' | '.join(f'"{p}"' for p in paths) +
                        f') exit 1 ;; esac\nexec {shutil.which("stat")} "$@"\n')
        path.chmod(0o755)

    def test_a_file_whose_size_cannot_be_read_still_gives_the_advice(self):
        self.update()
        history = self.snapshot('1', '2')
        first, second = (history / f'omarchy_linux-aurora.efi_sha256_{name}' for name in '12')
        self.free(MARGIN)
        for paths in ((first,), (self.previous,)):
            with self.subTest(paths=paths):
                self.unreadable(*paths)
                out = self.check(1, running=NEW if self.previous in paths else OLD)
                self.assertIn('nothing was changed', out)
                self.assertIn('limine-snapper-remove', out)
        # Nothing is known about any snapshot's file, so none is to blame.
        self.unreadable(first, second)
        self.assertEqual(self.check(0), '')

    def test_no_limit_is_advised_that_the_tool_would_refuse(self):
        self.snapshot('1', '2')
        need = self.uki.stat().st_size + MARGIN + 1
        for total in ("''", need, need + 1):
            with self.subTest(total=total):
                self.free(need - 1, total=total)
                out = self.check(1)
                self.assertNotIn('LIMIT_USAGE_PERCENT', out)
                self.assertIn('Make room, then update again', out)
                self.assertIn('sudo limine-snapper-remove NUMBER', out)

    def test_a_malformed_machine_id_names_no_folder(self):
        self.snapshot('1', machine='other')
        self.free(1000)
        for text in ('other\n', f'{"a" * 32}/../other\n', '\n'):
            with self.subTest(text=text):
                (self.base / 'machine-id').write_text(text)
                self.assertEqual(self.check(0), '')

    def test_only_this_systems_snapshot_files_stop_an_update(self):
        self.free(1000)
        self.assertEqual(self.check(0), '')
        self.snapshot()
        self.snapshot('1', machine='b' * 32)
        self.assertEqual(self.check(0), '')

    def test_a_kept_kernel_that_gives_way_counts_as_room(self):
        self.update()
        self.snapshot('1')
        self.free(MARGIN + 1)
        self.assertEqual(self.check(0, running=NEW), '')
        # It stays if nothing is put in its place.
        self.off.touch()
        self.check(1, running=NEW)

    def test_a_start_file_that_never_started_counts_as_room(self):
        self.update()
        self.snapshot('1')
        # Still running OLD: room removes NEW's start file once its modules are gone.
        self.free(MARGIN + 1)
        self.assertEqual(self.check(0, running=OLD), '')
        self.free(MARGIN)
        self.check(1, running=OLD)
        # Not without a complete kept kernel to start instead.
        self.free(MARGIN + 1)
        (self.modules / OLD / 'modules.dep').unlink()
        self.check(1, running=OLD)

    def test_a_start_file_that_keeps_its_modules_is_no_room(self):
        self.update()
        self.snapshot('1')
        self.free(MARGIN + 1)
        # Still running OLD. The next version replaces NEW, so room removes its start file.
        self.assertEqual(self.check(0, pacman=self.pacman('7.4.0-1', '7.5.0-1', NEW)), '')
        # A file given to pacman -U can be in no repository.
        self.assertEqual(self.check(0, pacman=self.pacman('7.4.0-1', '', NEW)), '')
        # The same version again: NEW's modules come back, and room leaves the file.
        same = self.pacman('7.4.0-1', '7.4.0-1', NEW)
        self.check(1, pacman=same)
        self.run_script('room', pacman=same)
        self.assertTrue(self.uki.exists())
        # Modules that are not the package's stay, too.
        other = self.pacman('7.4.0-1', '7.5.0-1', '7.4.0-2-1-ARCH')
        self.check(1, pacman=other)
        self.run_script('room', pacman=other)
        self.assertTrue(self.uki.exists())
        # Without them the file goes, whatever version comes.
        (self.modules / NEW / 'modules.dep').unlink()
        self.assertEqual(self.check(0, pacman=other), '')
        self.run_script('room', pacman=other)
        self.assertFalse(self.uki.exists())

    def test_a_mac_that_starts_grub_is_not_stopped(self):
        self.snapshot('1')
        self.free(1000)
        (self.base / 'gate').unlink()
        self.assertEqual(self.check(0), '')

    def test_the_room_is_checked_before_anything_is_set_aside(self):
        hook = HOOKS / '10-limine-snapshot-room.hook'
        text = hook.read_text()
        self.assertIn('Operation = Install\nOperation = Upgrade\nType = Package\nTarget = linux-aurora\n', text)
        self.assertIn('When = PreTransaction\nExec = /usr/lib/omarchy-aurora/previous-kernel check\nAbortOnFail\n', text)
        order = ['10-limine-snapper-lock.hook', hook.name, '10-linux-modules-pre.hook',
                 '10-omarchy-aurora-previous-kernel.hook', '10-omarchy-hyprland-reload-pause.hook']
        self.assertEqual(order, sorted(order))

    def test_a_menu_tool_that_fails_leaves_the_new_kernel(self):
        (self.base / 'refuse').touch()
        self.assertIn('cannot keep', self.update())
        self.assert_only_new()

    def test_a_kernel_for_older_device_trees_is_not_kept(self):
        self.assertIn('older device trees', self.update(generation=2))
        self.assert_only_new()

    def test_works_with_kernel_modules_hook_restoring_old_pkgbase(self):
        # kernel-modules-hook's 10-linux-modules-post.hook puts the old kernel's
        # directory (including pkgbase/vmlinuz) back before our 95- hook runs.
        fake_pacman = self.base / 'pacman'
        fake_pacman.write_text(f'#!/bin/bash\n[[ $1 == -Qlq ]] && echo "/usr/lib/modules/{NEW}/pkgbase"\n')
        fake_pacman.chmod(0o755)
        self.run_script('keep', OLD, pacman=str(fake_pacman))
        # Simulate pacman replacing OLD with NEW, then 10-linux-modules-post restoring OLD with pkgbase.
        self.install(NEW)
        self.write_uki(NEW)
        out = self.run_script('restore', OLD, pacman=str(fake_pacman))
        self.assertIn(f'kept {OLD}', out)
        self.assertEqual(self.entries(), ['//linux-aurora', '//linux-aurora-previous'])
        self.assertFalse((self.modules / OLD / 'pkgbase').exists())
        self.assertFalse((self.modules / OLD / 'vmlinuz').exists())
        self.assertTrue((self.modules / OLD / '.omarchy-aurora-previous').exists())

    def test_the_update_that_brings_this_package_unlists_the_replaced_kernel(self):
        # No first hook ran, and kernel-modules-hook put OLD back beside NEW.
        fake_pacman = self.base / 'pacman'
        fake_pacman.write_text('#!/bin/bash\ncase $1 in\n'
                               f'-Qlq) echo "/usr/lib/modules/{NEW}/pkgbase" ;;\n'
                               f'-Qo) [[ $2 == */{NEW}/pkgbase ]] ;;\nesac\n')
        fake_pacman.chmod(0o755)
        self.install(NEW)
        self.write_uki(NEW)
        self.run_script('restore', OLD, pacman=str(fake_pacman))
        self.assertFalse((self.modules / OLD / 'pkgbase').exists() or (self.modules / OLD / 'vmlinuz').exists())
        self.assertEqual((self.modules / OLD / 'driver.ko').read_text(), OLD)
        self.assertTrue((self.modules / NEW / 'pkgbase').exists() and (self.modules / NEW / 'vmlinuz').exists())

    def first_update(self, before=lambda: None):
        """The update that brings this package and NEW: no first hook, our install script, our second hook."""
        fake_pacman = self.base / 'pacman'
        fake_pacman.write_text('#!/bin/bash\ncase $1 in\n'
                               f'-Qlq) echo "/usr/lib/modules/{NEW}/pkgbase" ;;\n'
                               f'-Qo) [[ $2 == */{NEW}/pkgbase ]] ;;\nesac\n')
        fake_pacman.chmod(0o755)
        # kernel-modules-hook's first hook, then pacman unpacks the new kernel.
        shutil.copytree(self.modules / OLD, self.modules / 'backup' / OLD)
        shutil.rmtree(self.modules / OLD)
        self.install(NEW)
        before()
        out = self.run_script('late', pacman=str(fake_pacman))
        # Its second hook, then limine-mkinitcpio-hook.
        shutil.copytree(self.modules / 'backup' / OLD, self.modules / OLD)
        shutil.rmtree(self.modules / 'backup')
        self.write_uki(NEW)
        return out + self.run_script('restore', pacman=str(fake_pacman))

    def test_the_update_that_brings_this_package_keeps_the_running_kernel(self):
        before = self.uki.read_bytes()
        self.assertIn(f'kept {OLD}', self.first_update())
        self.assertEqual(self.entries(), ['//linux-aurora', '//linux-aurora-previous'])
        self.assertEqual(self.previous.read_bytes(), before)
        self.assertEqual((self.modules / OLD / 'driver.ko').read_text(), OLD)
        self.assertFalse((self.modules / OLD / 'pkgbase').exists() or (self.modules / OLD / 'vmlinuz').exists())
        self.assertFalse(self.kept.exists())

    def test_the_install_script_does_not_replace_what_the_first_hook_kept(self):
        def first_hook_ran():
            self.kept.mkdir()
            (self.kept / 'release').write_text('first hook')
        self.first_update(first_hook_ran)
        self.assertEqual(self.entries(), ['//linux-aurora'])

    def test_the_install_script_alone_leaves_nothing_behind(self):
        # An update of this package without a kernel, and one switched off.
        self.run_script('late')
        self.assertFalse(self.kept.exists())
        self.off.touch()
        self.first_update()
        self.assertEqual(self.entries(), ['//linux-aurora'])

    def sync(self, status=0, chroot=1, cmdline=0):
        """The install script's second step, with the tools it calls written down."""
        log = self.base / 'log'
        log.write_text('')
        for name, body in (('limine-snapper-sync', f'exit {status}'),
                           ('cmdline', f'echo EXCLUDE_SNAPSHOT_ENTRIES=x >>"{self.base / "limine"}"; exit {cmdline}'),
                           ('systemd-detect-virt', f'exit {chroot}')):
            path = self.base / 'bin' / name
            path.write_text(f'#!/bin/bash\n[[ $0 == *virt ]] || echo "${{0##*/}} $*" >>"{log}"\n{body}\n')
            path.chmod(0o755)
        self.run_script('sync')
        return [line.strip() for line in log.read_text().splitlines()]

    def test_the_install_script_never_fails(self):
        text = INSTALL.read_text()
        path = '/usr/lib/omarchy-aurora/previous-kernel'
        self.assertIn(path, text)
        fake, log = self.base / 'previous-kernel', self.base / 'log'
        fake.write_text(f'#!/bin/bash\necho "$*" >>"{log}"\nexit 1\n')
        fake.chmod(0o755)
        subprocess.run(['bash', '-ec', text.replace(path, str(fake)) + '\npost_upgrade 2-1 1-1\n'], check=True)
        self.assertEqual(log.read_text().split(), ['late', 'sync'])

    def test_only_the_update_that_brings_the_exclusion_syncs_the_snapshots(self):
        (self.base / 'snapper').touch()
        self.assertEqual(self.sync(), ['cmdline', 'limine-snapper-sync'])
        self.assertEqual(self.sync(), [])
        # An owner's own list, too.
        (self.base / 'limine').write_text(' EXCLUDE_SNAPSHOT_ENTRIES = ""\n')
        self.assertEqual(self.sync(), [])

    def test_a_snapshot_tool_that_fails_does_not_stop_the_update(self):
        (self.base / 'snapper').touch()
        self.assertEqual(self.sync(status=1), ['cmdline', 'limine-snapper-sync'])
        (self.base / 'limine').write_text('')
        self.assertEqual(self.sync(cmdline=100), ['cmdline'])

    def test_the_snapshots_are_not_synced_without_snapper_limine_or_in_a_chroot(self):
        self.assertEqual(self.sync(), [])
        (self.base / 'snapper').touch()
        self.assertEqual(self.sync(chroot=0), [])
        (self.base / 'gate').unlink()
        self.assertEqual(self.sync(), [])

    def test_the_snapshots_are_not_synced_if_the_new_kernel_needs_the_room(self):
        (self.base / 'snapper').touch()
        size = self.uki.stat().st_size
        self.free(size + size + size // 4 + MARGIN)
        # The list of what they leave out is written all the same.
        self.assertEqual(self.sync(), ['cmdline'])
        self.assertIn('EXCLUDE_SNAPSHOT_ENTRIES', (self.base / 'limine').read_text())
        (self.base / 'limine').write_text('')
        self.free(size + size + size // 4 + MARGIN + 1)
        self.assertEqual(self.sync(), ['cmdline', 'limine-snapper-sync'])

    def test_the_snapshots_are_not_synced_without_a_start_file_to_measure(self):
        (self.base / 'snapper').touch()
        self.uki.write_bytes(b'')
        self.assertEqual(self.sync(), ['cmdline'])
        (self.base / 'limine').write_text('')
        self.uki.unlink()
        self.assertEqual(self.sync(), ['cmdline'])

    def test_the_kept_entry_stays_if_it_does_not_make_the_room(self):
        (self.base / 'snapper').touch()
        self.update()
        self.kept.mkdir()
        (self.kept / 'release').write_text(OLD)
        size, old = self.uki.stat().st_size, self.previous.stat().st_size
        need = size + size + size // 4 + MARGIN
        self.free(need - old)
        self.assertEqual(self.sync(), ['cmdline'])
        self.assertTrue(self.previous.exists())
        self.assertIn('//linux-aurora-previous', self.entries())
        # One byte more and it does.
        (self.base / 'limine').write_text('')
        self.free(need - old + 1)
        self.sync()
        self.assertFalse(self.previous.exists())

    def test_the_kept_entry_makes_room_for_the_snapshots_one(self):
        (self.base / 'snapper').touch()
        self.update()
        self.free(0)
        # Not while the running kernel is not set aside to take its place.
        self.sync()
        self.assertTrue(self.previous.exists())
        df = self.base / 'bin/df'
        size = self.uki.stat().st_size
        need = size + size + size // 4 + MARGIN
        df.write_text(f'#!/bin/bash\n[[ -e "{self.previous}" ]] && set {need} || set {10 ** 9}\nprintf "head\\n%s\\n" "$1"\n')
        (self.base / 'limine').write_text('')
        self.kept.mkdir()
        (self.kept / 'release').write_text(OLD)
        self.assertEqual(self.sync(), ['cmdline', '--remove-uki linux-aurora-previous --quiet', 'limine-snapper-sync'])
        self.assertFalse(self.previous.exists())

    def test_nothing_is_unlisted_when_pacman_names_no_owner(self):
        self.install(NEW)
        self.write_uki(NEW)
        self.run_script('restore', OLD)
        self.assertTrue((self.modules / OLD / 'pkgbase').exists() and (self.modules / NEW / 'pkgbase').exists())

    def test_cleanup_spares_kept_running_and_owned_modules(self):
        self.update()
        stale = self.modules / '7.2.0-1-1-ARCH'
        stale.mkdir()
        (stale / 'driver.ko').write_text('stale')
        fake_pacman = self.base / 'pacman'
        fake_pacman.write_text(f'#!/bin/bash\n[[ $1 == -Qo && $2 == "{self.modules / NEW}" ]] && exit 0\nexit 1\n')
        fake_pacman.chmod(0o755)
        self.run_script('cleanup', NEW, pacman=str(fake_pacman))
        self.assertTrue((self.modules / NEW).is_dir())
        self.assertTrue((self.modules / OLD).is_dir())
        self.assertFalse(stale.exists())
        self.assertTrue((self.modules / '.old' / '7.2.0-1-1-ARCH' / 'driver.ko').is_file())
        dropin = CLEANUP_DROPIN.read_text()
        self.assertIn('ExecStart=\nExecStart=/usr/lib/omarchy-aurora/previous-kernel cleanup\n', dropin)

    def test_going_back_to_a_snapshot_drops_an_entry_without_modules(self):
        self.update()
        self.run_script('cleanup', NEW, pacman='true')
        self.assertTrue(self.previous.exists())
        # The snapshot is from before OLD: its root has neither OLD's modules nor NEW's.
        third = '7.2.0-1-1-ARCH'
        shutil.rmtree(self.modules)
        self.install(third)
        cmdline = self.base / 'cmdline'
        for text in ('rootflags=subvol=/root/.snapshots/3/snapshot', 'rootflags=subvol=.snapshots/3/snapshot,ro',
                     'rootflags=compress=zstd,subvol=root/.snapshots/3/snapshot', 'rootflags=subvolid=300', None):
            with self.subTest(text=text):
                cmdline.write_text(f'root=UUID=x rw {text} quiet\n') if text else cmdline.unlink()
                self.run_script('cleanup', third, pacman='true')
                self.assertTrue(self.previous.exists())
        self.started('root')
        self.run_script('cleanup', third, pacman='true')
        self.assertFalse(self.previous.exists())
        self.assertEqual(self.entries(), ['//linux-aurora'])

    def test_cleanup_reads_the_kept_kernel_from_its_file(self):
        # Going back to a snapshot entry with both kernels can list the name twice.
        self.update()
        text = self.menu.read_text()
        gone = '  //linux-aurora-previous\n  comment: Previous kernel: 7.2.0-1-1-ARCH\n'
        self.menu.write_text(text.replace('  //linux-aurora-previous\n', gone + '  //linux-aurora-previous\n', 1))
        self.run_script('cleanup', NEW, pacman='true')
        self.assertTrue(self.previous.exists())
        # The other way round: the first line's kernel is there, the file's is not.
        self.menu.write_text(text.replace(OLD, NEW))
        shutil.rmtree(self.modules / OLD)
        self.run_script('cleanup', OLD, pacman='true')
        self.assertTrue(self.previous.exists())
        self.run_script('cleanup', NEW, pacman='true')
        self.assertFalse(self.previous.exists())

    def test_the_switch_turns_it_off_and_forgets(self):
        self.update()
        self.off.touch()
        self.update(old=NEW, new='7.4.1-1-1-ARCH', running=NEW)
        self.assertEqual(self.entries(), ['//linux-aurora'])
        self.assertEqual([path.name for path in self.modules.iterdir()], ['7.4.1-1-1-ARCH'])

    def test_forget_spares_the_running_kernels_modules(self):
        self.update()
        self.run_script('forget')
        self.assertFalse(self.previous.exists())
        self.assertTrue((self.modules / OLD / 'driver.ko').exists())
        self.run_script('forget', NEW)
        self.assert_only_new()

    def test_a_mac_that_starts_grub_is_left_alone(self):
        for name in ('gate', 'limine'):
            (self.base / name).unlink()
            self.assertEqual(self.update(), '')
            self.assertFalse((self.base / 'log').exists())
            shutil.rmtree(self.modules)
            self.install(OLD)
            (self.base / name).touch()

    def test_hooks_run_around_limine_mkinitcpio_hook(self):
        before = (HOOKS / '10-omarchy-aurora-previous-kernel.hook').read_text()
        after = (HOOKS / '95-omarchy-aurora-previous-kernel.hook').read_text()
        self.assertIn('When = PreTransaction\nExec = /usr/lib/omarchy-aurora/previous-kernel keep\n', before)
        self.assertIn('When = PostTransaction\nExec = /usr/lib/omarchy-aurora/previous-kernel restore\n', after)
        between = (HOOKS / '80-omarchy-aurora-previous-kernel.hook').read_text()
        self.assertIn('When = PostTransaction\nExec = /usr/lib/omarchy-aurora/previous-kernel room\n', between)
        for text in (before, between, after):
            self.assertIn('Target = usr/lib/modules/*/vmlinuz\n', text)
            self.assertNotIn('AbortOnFail', text)
        self.assertTrue(os.access(SCRIPT, os.X_OK))


if __name__ == '__main__':
    unittest.main()
