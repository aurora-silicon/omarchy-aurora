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
OLD, NEW = '7.3.0-1-99-ARCH', '7.4.0-1-1-ARCH'
MARGIN = 4 * 1024 * 1024
# limine-entry-tool, as far as this script uses it.
TOOL = '''#!/bin/bash
echo "$*" >>"$FAKE/log"
target=$OMARCHY_AURORA_ESP/EFI/Linux/omarchy_$2.efi menu=$OMARCHY_AURORA_ESP/limine.conf
case $1 in
--add-uki) [[ ! -e $FAKE/refuse ]] || exit 1
  cp "$3" "$target"; grep -qx "  //$2" "$menu" || printf '  //%s\\n' "$2" >>"$menu" ;;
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
        self.free(10 ** 9)
        self.install(OLD)
        self.write_uki(OLD)

    def free(self, size, total=10 ** 9):
        path = self.base / 'bin/df'
        path.write_text(f'#!/bin/bash\n[[ $* == *--output=size* ]] && set {total} || set {size}\n'
                        'printf "head\\n%s\\n" "$1"\n')
        path.chmod(0o755)

    def snapshot(self, *names, machine='a' * 32):
        """Start files that limine-snapper-sync keeps for snapshots in the menu."""
        (self.base / 'machine-id').write_text('a' * 32 + '\n')
        history = self.esp / machine / 'limine_history'
        history.mkdir(parents=True, exist_ok=True)
        for name in names:
            shutil.copy(self.uki, history / f'omarchy_linux-aurora.efi_sha256_{name}')
        (history / 'snapshots.json').write_text('{}')
        return history

    def room(self, status, running=OLD):
        before = sorted(path for path in self.base.rglob('*'))
        out = self.run_script('room', running, status=status)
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

    def run_script(self, mode, running=OLD, pacman='', status=0):
        result = subprocess.run(['bash', str(SCRIPT), mode], capture_output=True, text=True, env=dict(
            os.environ, PATH=f'{self.base / "bin"}:{os.environ["PATH"]}', FAKE=str(self.base),
            OMARCHY_AURORA_ESP=str(self.esp), OMARCHY_AURORA_MACHINE_ID=str(self.base / 'machine-id'),
            OMARCHY_AURORA_LIMINE_GATE=str(self.base / 'gate'),
            OMARCHY_AURORA_LIMINE_DEFAULT=str(self.base / 'limine'), OMARCHY_AURORA_KEEP_OFF=str(self.off),
            OMARCHY_AURORA_MODULES=str(self.modules), OMARCHY_AURORA_KEPT=str(self.kept),
            OMARCHY_AURORA_ENTRY_TOOL=str(self.base / 'tool'), OMARCHY_AURORA_PACMAN=pacman,
            OMARCHY_AURORA_RUNNING=running))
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
        out = self.room(1)
        self.assertIn('nothing was changed', out)
        self.assertIn('in /etc/limine-snapper-sync.conf', out)
        self.assertIn('limine-snapper-remove', out)
        self.free(self.uki.stat().st_size + MARGIN + 1)
        self.assertEqual(self.room(0), '')

    def test_the_advised_limit_leaves_the_room_and_names_the_file_that_sets_it(self):
        self.snapshot('1')
        (self.base / 'limine').write_text('LIMIT_USAGE_PERCENT=92\n')
        need = self.uki.stat().st_size + MARGIN + 1
        short = need - 1
        self.free(short, total=need * 4)
        self.assertIn(f'LIMIT_USAGE_PERCENT=75 in {self.base / "limine"},', self.room(1))
        # At 75 % exactly the room that is one byte short would be left.
        self.free(short, total=(need - 1) * 4)
        self.assertIn('LIMIT_USAGE_PERCENT=74 ', self.room(1))
        self.free(short, total=need * 100)
        self.assertIn('LIMIT_USAGE_PERCENT=85 ', self.room(1))

    def test_the_message_says_how_much_is_missing(self):
        self.snapshot('1')
        need = self.uki.stat().st_size + MARGIN + 1
        self.free(need - 1)
        self.assertIn(' needs 1 byte more free space ', self.room(1))
        self.free(need - 1000)
        self.assertIn(' needs 1000 bytes more free space ', self.room(1))

    def test_no_limit_is_advised_if_the_snapshot_files_are_too_small(self):
        self.snapshot('1')
        self.free(MARGIN)
        out = self.room(1)
        self.assertIn('removing all of them is not enough', out)
        self.assertIn('limine-snapper-remove', out)
        self.assertNotIn('LIMIT_USAGE_PERCENT', out)
        self.free(MARGIN + 1)
        out = self.room(1)
        self.assertIn('LIMIT_USAGE_PERCENT=', out)
        self.assertNotIn('not enough', out)

    def test_only_this_systems_snapshot_files_stop_an_update(self):
        self.free(1000)
        self.assertEqual(self.room(0), '')
        self.snapshot()
        self.snapshot('1', machine='b' * 32)
        self.assertEqual(self.room(0), '')

    def test_a_kept_kernel_that_gives_way_counts_as_room(self):
        self.update()
        self.snapshot('1')
        self.free(MARGIN + 1)
        self.assertEqual(self.room(0, running=NEW), '')
        # It stays if this Mac runs it, or if there is nothing to put in its place.
        self.room(1, running=OLD)
        self.room(1, running='7.5.0-custom')

    def test_a_mac_that_starts_grub_is_not_stopped(self):
        self.snapshot('1')
        self.free(1000)
        (self.base / 'gate').unlink()
        self.assertEqual(self.room(0), '')

    def test_the_room_is_checked_before_anything_is_set_aside(self):
        hook = HOOKS / '10-limine-snapshot-room.hook'
        text = hook.read_text()
        self.assertIn('Operation = Install\nOperation = Upgrade\nType = Package\nTarget = linux-aurora\n', text)
        self.assertIn('When = PreTransaction\nExec = /usr/lib/omarchy-aurora/previous-kernel room\nAbortOnFail\n', text)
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
        for text in (before, after):
            self.assertIn('Target = usr/lib/modules/*/vmlinuz\n', text)
            self.assertNotIn('AbortOnFail', text)
        self.assertTrue(os.access(SCRIPT, os.X_OK))


if __name__ == '__main__':
    unittest.main()
