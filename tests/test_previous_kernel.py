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
PRE_HOOKS = ROOT / 'overlay/etc/boot/hooks/pre.d'
PRE_HOOK = PRE_HOOKS / '30-omarchy-aurora-previous-kernel'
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
--remove-uki) [[ ! -e $FAKE/refuse-remove ]] || exit 1
  rm -f "$target"; sed -i "\\\\#^  //$2\\$#d" "$menu" ;;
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

    def free(self, size, after_drop=None):
        path = self.base / 'bin/df'
        if after_drop is None:
            path.write_text(f'#!/bin/bash\nprintf "Avail\\n%s\\n" {size}\n')
        else:
            path.write_text(f'#!/bin/bash\n[[ -e "{self.previous}" ]] && s={size} || s={after_drop}\n'
                            'printf "Avail\\n%s\\n" "$s"\n')
        path.chmod(0o755)

    def env(self, running=OLD, pacman='', extra=None):
        result = dict(
            os.environ, PATH=f'{self.base / "bin"}:{os.environ["PATH"]}', FAKE=str(self.base),
            OMARCHY_AURORA_ESP=str(self.esp), OMARCHY_AURORA_MACHINE_ID=str(self.base / 'machine-id'),
            OMARCHY_AURORA_LIMINE_GATE=str(self.base / 'gate'),
            OMARCHY_AURORA_LIMINE_DEFAULT=str(self.base / 'limine'), OMARCHY_AURORA_KEEP_OFF=str(self.off),
            OMARCHY_AURORA_MODULES=str(self.modules), OMARCHY_AURORA_KEPT=str(self.kept),
            OMARCHY_AURORA_ENTRY_TOOL=str(self.base / 'tool'), OMARCHY_AURORA_PACMAN=pacman,
            OMARCHY_AURORA_RUNNING=running, OMARCHY_AURORA_PREVIOUS_KERNEL=str(SCRIPT))
        result.pop('HOOK_CALLER', None)
        if extra:
            result.update(extra)
        return result

    def run_script(self, mode, running=OLD, pacman='', status=0, extra_env=None):
        result = subprocess.run(['bash', str(SCRIPT), mode], capture_output=True, text=True,
                                env=self.env(running, pacman, extra_env))
        self.assertEqual(result.returncode, status, result.stdout + result.stderr)
        self.assertEqual(result.stderr, '')
        return result.stdout

    def run_pre_hook(self, caller, running=NEW, pacman='', status=0):
        extra = {} if caller is None else {'HOOK_CALLER': caller}
        result = subprocess.run([str(PRE_HOOK)], capture_output=True, text=True,
                                env=self.env(running, pacman, extra))
        self.assertEqual(result.returncode, status, result.stdout + result.stderr)
        self.assertEqual(result.stderr, '')
        return result.stdout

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

    def check_second_update_hooks(self, prepare_first):
        self.update()
        fallback = self.previous.read_bytes()
        menu = self.menu.read_bytes()
        self.run_script('keep', OLD)
        shutil.rmtree(self.modules / NEW)
        self.install('7.4.1-1-1-ARCH')
        # Even reclaiming the unbootable image would leave us one byte short.
        self.free(MARGIN)
        if prepare_first:
            self.run_pre_hook('limine-mkinitcpio-install', running=OLD, status=100)
            self.assertTrue(self.uki.exists())
            self.assertEqual(self.previous.read_bytes(), fallback)
        self.run_script('room', OLD)
        self.assertFalse(self.uki.exists())
        self.free(MARGIN + len(fallback))
        self.run_pre_hook('limine-mkinitcpio-install', running=OLD, status=100)
        self.assertEqual(self.previous.read_bytes(), fallback)
        self.assertEqual(self.menu.read_bytes(), menu)
        self.assertTrue((self.modules / OLD / 'modules.dep').exists())
        self.free(MARGIN + len(fallback) + 1)
        self.run_pre_hook('limine-mkinitcpio-install', running=OLD)
        self.assertEqual(self.previous.read_bytes(), fallback)
        self.assertEqual(self.menu.read_bytes(), menu)

    def test_prepare_after_room_preserves_the_only_start_file(self):
        self.check_second_update_hooks(prepare_first=False)

    def test_prepare_before_room_preserves_the_running_fallback(self):
        self.check_second_update_hooks(prepare_first=True)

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
        between = (HOOKS / '80-omarchy-aurora-previous-kernel.hook').read_text()
        self.assertIn('When = PostTransaction\nExec = /usr/lib/omarchy-aurora/previous-kernel room\n', between)
        for text in (before, between, after):
            self.assertIn('Target = usr/lib/modules/*/vmlinuz\n', text)
            self.assertNotIn('AbortOnFail', text)
        self.assertTrue(os.access(SCRIPT, os.X_OK))
        self.assertTrue(os.access(PRE_HOOK, os.X_OK))
        order = ['10-limine-reset-enroll', '20-omarchy-aurora-cmdline', PRE_HOOK.name]
        self.assertEqual(order, sorted(order))

    def test_non_kernel_rebuild_drops_previous_kernel_when_short_on_room(self):
        # Simulates installing a DKMS package or running limine-update after a kernel update.
        self.update()
        uki_size = self.uki.stat().st_size
        prev_size = self.previous.stat().st_size
        # Free space is short (below size + margin), but dropping previous makes enough room.
        self.free(uki_size + MARGIN - 1024, after_drop=uki_size + MARGIN + prev_size)
        out = self.run_pre_hook('limine-mkinitcpio-install', running=NEW)
        self.assertIn(f'dropped linux-aurora-previous ({OLD})', out)
        self.assertEqual(self.entries(), ['//linux-aurora'])
        self.assertFalse(self.previous.exists())
        self.assertEqual([path.name for path in self.modules.iterdir()], [NEW])
        # Called inside limine-mkinitcpio-install: must avoid mutex deadlock and hook recursion.
        last_call = (self.base / 'log').read_text().splitlines()[-1]
        self.assertIn('--remove-uki linux-aurora-previous', last_call)
        self.assertIn('--no-mutex', last_call)
        self.assertIn('--no-hooks', last_call)

    def test_non_kernel_rebuild_keeps_previous_kernel_when_room_is_plenty(self):
        self.update()
        size = self.uki.stat().st_size
        self.free(size + size // 4 + MARGIN + 1)
        self.assertEqual(self.run_pre_hook('limine-mkinitcpio-install', running=NEW), '')
        self.assertTrue(self.previous.exists())
        self.assertEqual(self.entries(), ['//linux-aurora', '//linux-aurora-previous'])
        self.assertTrue((self.modules / OLD / 'driver.ko').exists())

    def test_non_kernel_rebuild_uses_same_drop_threshold_as_keep(self):
        self.update()
        size = self.uki.stat().st_size
        prev_size = self.previous.stat().st_size
        # Above size + margin, but at keep's 1.25*size + margin threshold.
        self.free(size + size // 4 + MARGIN, after_drop=size + size // 4 + MARGIN + prev_size)
        out = self.run_pre_hook('limine-mkinitcpio-install', running=NEW)
        self.assertIn('dropped linux-aurora-previous', out)
        self.assertFalse(self.previous.exists())

    def test_non_kernel_rebuild_does_not_drop_running_previous_kernel(self):
        self.update()
        size = self.uki.stat().st_size
        self.free(size + MARGIN - 1024)
        out = self.run_pre_hook('limine-mkinitcpio-install', running=OLD, status=100)
        self.assertTrue(self.previous.exists())
        self.assertEqual(self.entries(), ['//linux-aurora', '//linux-aurora-previous'])
        self.assertIn('nothing on', out)
        self.assertIn(f'kept linux-aurora-previous ({OLD}) because this Mac is running it', out)
        self.assertIn('previous-kernel forget', out)
        self.assertIn('still starts normally', out)
        self.assertIn('sudo limine-update', out)

    def test_rebuild_keeps_the_only_start_file(self):
        self.update()
        before = self.previous.read_bytes()
        self.uki.unlink()
        self.free(len(before) + MARGIN + 1)
        self.assertEqual(self.run_pre_hook('limine-mkinitcpio-install'), '')
        self.assertEqual(self.previous.read_bytes(), before)
        self.free(len(before) + MARGIN, after_drop=2 * len(before) + MARGIN)
        out = self.run_pre_hook('limine-mkinitcpio-install', status=100)
        self.assertIn('nothing on', out)
        self.assertEqual(self.previous.read_bytes(), before)
        self.assertTrue((self.modules / OLD / 'driver.ko').exists())
        self.assertIn('//linux-aurora-previous', self.entries())

    def test_rebuild_keeps_the_fallback_if_the_main_file_is_empty(self):
        self.update()
        before = self.previous.read_bytes()
        self.uki.write_bytes(b'')
        self.free(len(before) + MARGIN, after_drop=2 * len(before) + MARGIN)
        self.run_pre_hook('limine-mkinitcpio-install', status=100)
        self.assertEqual(self.previous.read_bytes(), before)
        self.assertIn('//linux-aurora-previous', self.entries())

    def test_rebuild_estimates_from_the_fallback_if_the_main_file_is_truncated(self):
        self.update()
        before = self.previous.read_bytes()
        self.uki.write_bytes(b'x')
        self.free(len(before) + MARGIN)
        self.run_pre_hook('limine-mkinitcpio-install', status=100)
        self.assertEqual(self.previous.read_bytes(), before)
        self.assertIn('//linux-aurora-previous', self.entries())

    def test_rebuild_keeps_the_fallback_if_removing_the_menu_entry_fails(self):
        self.update()
        before = self.previous.read_bytes()
        size = self.uki.stat().st_size
        self.free(size + MARGIN, after_drop=size + len(before) + MARGIN)
        (self.base / 'refuse-remove').touch()
        out = self.run_pre_hook('limine-mkinitcpio-install', status=100)
        self.assertIn('cannot remove', out)
        self.assertNotIn('dropped', out)
        self.assertEqual(self.previous.read_bytes(), before)
        self.assertTrue((self.modules / OLD / 'driver.ko').exists())
        self.assertIn('//linux-aurora-previous', self.entries())

    def test_rebuild_keeps_a_previous_kernel_it_cannot_identify(self):
        self.update()
        before = self.previous.read_bytes()
        size = self.uki.stat().st_size
        self.free(size + MARGIN, after_drop=size + len(before) + MARGIN)
        objcopy = self.base / 'bin/objcopy'
        objcopy.write_text(
            '#!/bin/bash\n[[ $* != *linux-aurora-previous.efi* ]] || exit 1\n'
            f'exec "{shutil.which("objcopy")}" "$@"\n')
        objcopy.chmod(0o755)
        out = self.run_pre_hook('limine-mkinitcpio-install', running=OLD, status=100)
        self.assertIn('nothing on', out)
        self.assertEqual(self.previous.read_bytes(), before)
        self.assertIn('//linux-aurora-previous', self.entries())

    def test_non_kernel_rebuild_keeps_previous_if_dropping_still_leaves_no_room(self):
        self.update()
        # Even adding previous's size cannot reach size + margin + 1.
        self.free(MARGIN - 1024)
        out = self.run_pre_hook('limine-mkinitcpio-install', running=NEW, status=100)
        self.assertTrue(self.previous.exists())
        self.assertEqual(self.entries(), ['//linux-aurora', '//linux-aurora-previous'])
        self.assertNotIn('dropped linux-aurora-previous', out)
        self.assertIn('rebuild skipped, nothing on', out)
        self.assertIn('still starts normally', out)

    def test_non_kernel_rebuild_stops_without_room_even_with_no_previous_kernel(self):
        self.off.touch()
        size = self.uki.stat().st_size
        self.free(size + MARGIN)
        out = self.run_pre_hook('limine-mkinitcpio-install', running=OLD, status=100)
        self.assertIn('rebuild skipped, nothing on', out)
        self.assertIn('1 byte more', out)
        self.assertIn(f'existing start file ({OLD}) is intact and this Mac still starts normally', out)
        self.assertNotIn('limine-snapper-remove', out)
        # With snapshot UKIs on the ESP, mention how to remove them from the menu.
        (self.base / 'machine-id').write_text('a' * 32 + '\n')
        history = self.esp / ('a' * 32) / 'limine_history'
        history.mkdir(parents=True)
        shutil.copy(self.uki, history / 'omarchy_linux-aurora.efi_sha256_1')
        out = self.run_pre_hook('limine-mkinitcpio-install', running=OLD, status=100)
        self.assertIn('limine-snapper-remove', out)

    def test_prepare_warning_is_accurate_when_old_modules_are_gone(self):
        # Kernel upgrade with no-previous-kernel and old modules removed before rebuild.
        self.off.touch()
        shutil.rmtree(self.modules / OLD)
        self.install(NEW)
        size = self.uki.stat().st_size
        self.free(size + MARGIN)
        out = self.run_pre_hook('limine-mkinitcpio-install', running=OLD, status=100)
        self.assertNotIn('still starts normally', out)
        self.assertIn('its modules are no longer installed', out)
        self.assertIn('before restarting', out)

    def test_prepare_allows_initial_uki_creation_and_grub_systems(self):
        self.uki.unlink()
        self.free(1000)
        self.assertEqual(self.run_pre_hook('limine-mkinitcpio-install', running=OLD), '')
        self.write_uki(OLD)
        (self.base / 'gate').unlink()
        self.assertEqual(self.run_pre_hook('limine-mkinitcpio-install', running=OLD), '')

    def test_pre_hook_only_acts_for_limine_mkinitcpio_install(self):
        self.update()
        self.free(1000)
        for caller in (None, 'limine-install', 'limine-entry-tool', 'limine-mkinitcpio-remove',
                       'limine-snapper-sync'):
            with self.subTest(caller=caller):
                self.assertEqual(self.run_pre_hook(caller, running=NEW, status=0), '')
                self.assertTrue(self.previous.exists())


if __name__ == '__main__':
    unittest.main()
