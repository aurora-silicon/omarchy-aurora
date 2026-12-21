import importlib.util
import json
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, call
import uuid
import zlib

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('vm_test', ROOT / 'scripts/vm-test.py')
vm = importlib.util.module_from_spec(spec)
spec.loader.exec_module(vm)


class VMContract(unittest.TestCase):
    def test_terminal_dispatch_is_retried_and_the_readiness_probe_decides(self):
        source = (ROOT / 'scripts/vm-test.py').read_text()
        launch = "guest(compositor_launch('uwsm-app -- foot --app-id=aurora-ci-terminal /usr/lib/aurora-vm-terminal'))\n"
        probe = "guest('python3 /usr/lib/aurora-vm-desktop-ready --terminal \"$vm_hyprland\"', timeout=360)\n"
        self.assertIn(launch + '        ' + probe, source)
        self.assertNotIn("guest(compositor_exec('uwsm-app -- foot", source)
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            calls = base / 'calls'
            hyprctl = base / 'hyprctl'
            # Fails its first two dispatches, as a reloading Hyprland may.
            hyprctl.write_text('#!/bin/sh\necho "$*" >> "$CALLS"\n'
                               'test "$(wc -l < "$CALLS")" -ge "$SUCCEED_AT"\n')
            hyprctl.chmod(0o755)
            command = vm.compositor_launch('uwsm-app -- foot --app-id=aurora-ci-terminal /usr/lib/aurora-vm-terminal')
            script = 'vm_hyprland=sig; ' + command.replace('sleep 5', 'sleep 0')
            for succeed_at, expected, failures in [(1, 1, 0), (3, 3, 2), (99, 3, 3)]:
                with self.subTest(succeed_at=succeed_at):
                    calls.unlink(missing_ok=True)
                    result = subprocess.run(['bash', '-c', script], capture_output=True, text=True, env={
                        'PATH': f'{base}:/usr/bin:/bin', 'CALLS': str(calls), 'SUCCEED_AT': str(succeed_at)})
                    # The probe, not the dispatch status, fails a missing terminal.
                    self.assertEqual(result.returncode, 0, result.stderr)
                    lines = calls.read_text().splitlines()
                    self.assertEqual(len(lines), expected)
                    self.assertEqual(lines[0], '-i sig dispatch hl.dsp.exec_cmd("uwsm-app -- foot '
                                               '--app-id=aurora-ci-terminal /usr/lib/aurora-vm-terminal")')
                    self.assertEqual(result.stdout.count('reported failure'), failures)

    def test_owner_setup_acknowledges_recovery_before_login_without_logging_it(self):
        console = Mock()
        log = console.logfile_read

        def expect(prompt, **kwargs):
            self.assertIsNone(console.logfile_read)

        console.expect_exact.side_effect = expect
        vm.finish_owner_setup(console, 'test-password')
        self.assertIs(console.logfile_read, log)
        self.assertEqual(console.method_calls, [
            call.sendline('test-password'),
            call.expect_exact('Retype password:'),
            call.sendline('test-password'),
            call.expect_exact('Press Enter once you have written it down.', timeout=1800),
            call.sendline(''),
            call.expect_exact('Aurora setup is complete', timeout=1800),
        ])

    def test_owner_setup_fails_closed_on_missing_prompt_or_completion(self):
        for index, stage in [(1, 'recovery key acknowledgement'), (2, 'owner setup completion')]:
            with self.subTest(stage=stage):
                console = Mock()
                console.expect_exact.side_effect = [None] * index + [TimeoutError('private sentinel')]
                with self.assertRaisesRegex(RuntimeError, stage) as caught:
                    vm.finish_owner_setup(console, 'test-password')
                self.assertNotIn('private sentinel', str(caught.exception))
                self.assertIsNone(console.logfile_read)
                self.assertEqual(console.sendline.call_args_list.count(call('')), index - 1)

    def test_only_owner_and_recovery_slots_may_remain(self):
        for slots in [('2', '1'), ('1',), ('2',), ('0', '1', '2'), ('1', '2', '3')]:
            with self.subTest(slots=slots):
                result = subprocess.run([sys.executable, '-c', vm.CHECK_KEYSLOTS], text=True,
                                        input=json.dumps({'keyslots': dict.fromkeys(slots, {})}))
                self.assertEqual(result.returncode, 0 if slots == ('2', '1') else 1)

    def test_tcg_restores_the_systemd_device_timeout_only_in_the_guest(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dropin = root / 'etc/systemd/system.conf.d/99-aurora-vm-devices.conf'
            vm.configure_device_timeout(root, kvm=True)
            self.assertFalse(dropin.exists())
            vm.configure_device_timeout(root, kvm=False)
            self.assertEqual(dropin.read_text(), '[Manager]\nDefaultDeviceTimeoutSec=90s\n')
            self.assertEqual([p for p in root.rglob('*') if p.is_file()], [dropin])

    def test_tcg_extends_the_owner_setup_deadline_only_in_the_guest(self):
        unit = (ROOT / 'overlay/usr/lib/systemd/system/omarchy-aurora-owners.service').read_text()
        self.assertIn('\nTimeoutStartSec=180\n', unit)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dropin = root / 'etc/systemd/system/omarchy-aurora-owners.service.d/99-aurora-vm.conf'
            vm.configure_owner_timeout(root, kvm=True)
            self.assertFalse(dropin.exists())
            vm.configure_owner_timeout(root, kvm=False)
            self.assertEqual(dropin.read_text(), '[Service]\nTimeoutStartSec=600\n')
            self.assertEqual([p for p in root.rglob('*') if p.is_file()], [dropin])
        # The serial login waits for owner setup with pexpect's 900s default.
        self.assertIn("timeout=900, maxread=65536", (ROOT / 'scripts/vm-test.py').read_text())

    def test_only_first_boot_routes_systemd_warnings_to_the_serial_console(self):
        first = vm.vm_cmdline('test-root', first_boot=True).split()
        unlock = vm.vm_cmdline('test-root', first_boot=False).split()
        self.assertIn('systemd.show_status=error', first)
        self.assertIn('systemd.log_target=console', first)
        self.assertIn('systemd.log_level=warning', first)
        self.assertIn('systemd.show_status=false', unlock)
        self.assertFalse(any(arg.startswith(('systemd.log_target=', 'systemd.log_level=')) for arg in unlock))

    def test_only_the_owner_prompt_allows_setup_to_continue(self):
        class Console:
            def __init__(self, text):
                self.text = text

            def expect_exact(self, prompts, timeout):
                for index, prompt in enumerate(prompts):
                    if prompt in self.text:
                        return index
                raise TimeoutError

        vm.wait_for_owner_prompt(Console('Aurora setup\r\r\nLinux username: '))
        for line in ('You are in emergency mode. After logging in, type "journalctl -xb"',
                     'Cannot open access to console, the root account is locked.'):
            with self.subTest(line=line), self.assertRaisesRegex(RuntimeError, 'emergency mode'):
                vm.wait_for_owner_prompt(Console(line + '\r\r\nPress Enter to continue.'))
        with self.assertRaises(TimeoutError):
            vm.wait_for_owner_prompt(Console('alarm login: '))

    def test_tcg_scales_vm_vcpus_and_extends_first_boot_prompt_deadline(self):
        from unittest.mock import patch
        with patch.object(vm.os, 'cpu_count', return_value=None):
            self.assertEqual(vm.qemu_smp(), 2)
        for host_cpus, expected in [(0, 2), (1, 2), (2, 2), (4, 4), (8, 8), (16, 8)]:
            with self.subTest(host_cpus=host_cpus):
                self.assertEqual(vm.qemu_smp(host_cpus), expected)
        self.assertEqual(vm.owner_prompt_timeout(kvm=True), 1800)
        self.assertEqual(vm.owner_prompt_timeout(kvm=False), 2700)
        console = Mock()
        console.expect_exact.return_value = 0
        vm.wait_for_owner_prompt(console, timeout=vm.owner_prompt_timeout(kvm=False))
        console.expect_exact.assert_called_once_with(
            ['Linux username:', 'You are in emergency mode',
             'Cannot open access to console, the root account is locked'],
            timeout=2700,
        )
        source = (ROOT / 'scripts/vm-test.py').read_text()
        self.assertIn("'-smp', str(qemu_smp())", source)
        self.assertIn("wait_for_owner_prompt(child, timeout=owner_prompt_timeout(kvm=kvm))", source)

    def test_tcg_step_timeouts_scale_reboot_and_second_boot_deadlines(self):
        self.assertEqual(vm.vm_timeout(45, kvm=True), 45)
        self.assertEqual(vm.vm_timeout(45, kvm=False), 135)
        self.assertEqual(vm.vm_timeout(120, kvm=True), 120)
        self.assertEqual(vm.vm_timeout(120, kvm=False), 360)
        self.assertEqual(vm.vm_timeout(360, kvm=True), 360)
        self.assertEqual(vm.vm_timeout(360, kvm=False), 720)
        source = (ROOT / 'scripts/vm-test.py').read_text()
        self.assertIn("child.expect(pexpect.EOF, timeout=vm_timeout(120, kvm=kvm))", source)
        self.assertIn("child.expect(unlock_prompt_pattern(), timeout=vm_timeout(120, kvm=kvm))", source)

    def test_owner_setup_requires_success_and_a_completed_home(self):
        import subprocess

        with tempfile.TemporaryDirectory() as tmp:
            marker = Path(tmp) / '.local/state/omarchy/done/finalize-user'
            marker.parent.mkdir(parents=True)
            for status, complete in [('success', False), ('timeout', True), ('success', True)]:
                with self.subTest(status=status, complete=complete):
                    if complete:
                        marker.touch()
                    check = subprocess.run(
                        ['sh', '-c', 'systemctl() { echo "$RESULT"; }\n' + vm.CHECK_OWNER_READY],
                        env={'HOME': tmp, 'RESULT': status},
                    )
                    self.assertEqual(check.returncode == 0, status == 'success' and complete)

    def test_vm_initrd_uses_the_generator_without_running_limine(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            root = work / 'root'
            (root / 'boot').mkdir(parents=True)

            def generate(*args):
                self.assertEqual(args, ('chroot', root, '/usr/bin/mkinitcpio', '-P'))
                (root / 'boot/initramfs-aurora-vm.img').write_bytes(b'vm initramfs')

            vm.build_vm_initrd(root, work, runner=generate)
            self.assertEqual((work / 'initrd').read_bytes(), b'vm initramfs')

    def test_blank_or_flat_frames_do_not_prove_a_rendered_desktop(self):
        header = b'P6\n2 1\n255\n'
        for pixel in (b'\0\0\0', b'\xff\xff\xff', b'\x20\x30\x40'):
            self.assertFalse(vm.frame_has_content(header + pixel * 2))
        self.assertTrue(vm.frame_has_content(header + b'\0\0\0\xff\xff\xff'))

    def test_a_truncated_frame_is_not_accepted_as_visual_evidence(self):
        with self.assertRaisesRegex(ValueError, 'truncated'):
            vm.frame_has_content(b'P6\n2 1\n255\n\0\0\0')

    def test_unlock_prompt_matches_the_real_aurora_prompt_after_reboot(self):
        pattern = vm.unlock_prompt_pattern()
        captured = '\x1b[0;1;39mUnlock Aurora root: (press TAB for no echo) \x1b[0m'
        self.assertEqual(pattern.search(captured).group(), 'Unlock Aurora root:')
        self.assertIsNotNone(pattern.search('Please enter passphrase for disk root:'))
        self.assertIsNotNone(pattern.search('Password for encrypted root:'))
        self.assertIsNone(pattern.search('omarchy-vm login:'))

    def test_serial_completion_accepts_uart_and_pty_line_endings(self):
        nonce = '28db08f0d3321540001b'
        pattern = vm.completion_pattern(nonce)
        for ending in ('\n', '\r\n', '\r\r\n'):
            self.assertEqual(pattern.search('VM_' + nonce + ':0' + ending).group(1), '0')
        self.assertEqual(pattern.search('VM_' + nonce + ':7\r\r\n').group(1), '7')
        self.assertIsNone(pattern.search("printf '\\nVM_%s:%s\\n' '" + nonce + "' \"$?\""))

    def image(self, path, outside=False):
        entries = bytearray(128 * 128)
        ids = []
        for number in range(3):
            entry = number * 128
            identifier = uuid.UUID(int=number + 1)
            ids.append(str(identifier))
            entries[entry + 16:entry + 32] = identifier.bytes_le
            first = (number + 1) * 128
            last = first + (2048 if outside and number == 2 else 127)
            struct.pack_into('<QQ', entries, entry + 32, first, last)
        header = bytearray(4096)
        header[:8] = b'EFI PART'
        struct.pack_into('<I', header, 12, 92)
        struct.pack_into('<QIII', header, 72, 2, 128, 128, zlib.crc32(entries))
        struct.pack_into('<I', header, 16, zlib.crc32(header[:92]))
        with path.open('wb') as output:
            output.truncate(4 << 20)
            output.seek(4096)
            output.write(header)
            output.seek(8192)
            output.write(entries)
        return ids

    def test_the_vm_uses_production_4k_gpt_geometry_and_uuid_byte_order(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'image'
            ids = self.image(path)
            rows = vm.partitions(path)
            self.assertEqual([row['uuid'] for row in rows], ids)
            self.assertEqual([row['offset'] for row in rows], [128 * 4096, 256 * 4096, 384 * 4096])
            self.assertTrue(all(row['bytes'] == 128 * 4096 for row in rows))

    def test_bad_gpt_crc_and_out_of_image_extents_are_refused_before_mounts(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'image'
            self.image(path)
            with path.open('r+b') as output:
                output.seek(4096 + 20)
                output.write(b'changed')
            with self.assertRaisesRegex(ValueError, 'checksum'):
                vm.partitions(path)
            self.image(path, outside=True)
            with self.assertRaisesRegex(ValueError, 'extent'):
                vm.partitions(path)

    def test_4k_partition_byte_extents_become_exact_512_byte_dm_sectors(self):
        self.assertEqual(vm.linear_table(Path('/dev/nbd0'),
                         {'offset': 133120 * 4096, 'bytes': 262144 * 4096}),
                         '0 2097152 linear /dev/nbd0 1064960')
        for device, row in [('/dev/sda', {'offset': 0, 'bytes': 4096}),
                            ('/dev/nbd0', {'offset': 1, 'bytes': 4096}),
                            ('/dev/nbd0', {'offset': 0, 'bytes': 4097})]:
            with self.assertRaises(ValueError):
                vm.linear_table(Path(device), row)

    def test_vm_publishes_aurora_chosen_esp_with_legacy_alias(self):
        calls = []
        dtb = Path('/tmp/machine.dtb')
        esp_uuid = '11111111-2222-3333-4444-555555555555'
        vm.write_chosen_esp(dtb, esp_uuid, runner=lambda *args: calls.append(args))
        self.assertEqual(calls, [
            ('fdtput', '-t', 's', dtb, '/chosen', 'aurora,efi-system-partition', esp_uuid),
            ('fdtput', '-t', 's', dtb, '/chosen', 'asahi,efi-system-partition', esp_uuid),
        ])

    def test_greetd_starts_the_compositor_entry_under_a_single_uwsm(self):
        greeter = 'command = "/usr/share/omarchy/default/splash/greeter"'
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sessions = root / 'usr/share/wayland-sessions'
            sessions.mkdir(parents=True)
            # The image ships the uwsm wrapper entry beside the compositor entry.
            (sessions / 'hyprland-uwsm.desktop').write_text(
                '[Desktop Entry]\nExec=uwsm start -e -D Hyprland hyprland.desktop\n')
            (sessions / 'hyprland.desktop').write_text(
                '[Desktop Entry]\nName=Hyprland\nExec=/usr/bin/start-hyprland\n')
            config = root / 'etc/greetd/config.toml'
            config.parent.mkdir(parents=True)
            config.write_text('[terminal]\nvt = 1\n\n[default_session]\n' + greeter + '\nuser = "greeter"\n'
                              '\n[initial_session]\ncommand = "/usr/share/omarchy/default/splash/login-session"\n'
                              'user = "previous"\n')
            vm.configure_login_session(root)
            text = config.read_text()
            self.assertIn('command = "/usr/share/omarchy/default/splash/greeter auroravm"\nuser = "greeter"', text)
            self.assertEqual(text.count('[initial_session]'), 1)
            self.assertNotIn('previous', text)
            session = text.split('[initial_session]\n', 1)[1]
            self.assertEqual(session, f'command = "{vm.VM_LOGIN_SESSION}"\nuser = "auroravm"\n')
            # Omarchy's own login-session command, with only the TCG deadline added.
            self.assertEqual(vm.VM_LOGIN_SESSION,
                             'env UWSM_WAIT_VARNAMES_TIMEOUT=300 systemd-cat --identifier=omarchy-session '
                             'uwsm start -g -1 -e -D Hyprland hyprland.desktop')
            self.assertEqual(sorted(p.name for p in sessions.iterdir()), ['hyprland-uwsm.desktop', 'hyprland.desktop'])

            # A compositor entry that launches UWSM itself would nest a second
            # UWSM, which refuses to start while the first holds the session.
            for exec_line in ('uwsm start -e -D Hyprland hyprland.desktop',
                              'env UWSM_WAIT_VARNAMES_TIMEOUT=300 /usr/bin/uwsm start hyprland.desktop'):
                with self.subTest(exec_line=exec_line):
                    (sessions / 'hyprland.desktop').write_text(f'[Desktop Entry]\nExec={exec_line}\n')
                    with self.assertRaisesRegex(ValueError, 'not UWSM'):
                        vm.configure_login_session(root)
            (sessions / 'hyprland.desktop').unlink()
            with self.assertRaisesRegex(ValueError, 'compositor session'):
                vm.configure_login_session(root)


if __name__ == '__main__':
    unittest.main()
