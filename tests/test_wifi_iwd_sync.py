"""Verify first-boot macOS Wi-Fi profile sync to iwd."""
import os
from pathlib import Path
import shlex
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
OVERLAY = ROOT / 'overlay'
HELPER = OVERLAY / 'usr/lib/omarchy-aurora/wifi-iwd-sync'
UNIT = OVERLAY / 'usr/lib/systemd/system/omarchy-aurora-wifi-iwd.service'
DROPIN = OVERLAY / 'usr/lib/systemd/system/aurora-wifisync.service.d/omarchy-aurora-wifi-iwd.conf'
PRESET = OVERLAY / 'usr/lib/systemd/system-preset/79-omarchy-aurora.preset'


class WifiIwdSyncTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name)
        self.bin = base / 'bin'
        self.bin.mkdir()
        self.iwd_state = base / 'iwd'
        self.profiles = base / 'wifi-iwd-profiles'
        self.calls = base / 'calls'
        self.hw_stub(True)
        self.profiles_stub()
        self.nmcli_stub('')

    def _write_exec(self, path, body):
        path.write_text('#!/bin/bash\nset -euo pipefail\n' + body + '\n')
        path.chmod(0o755)

    def hw_stub(self, apple_silicon):
        self._write_exec(
            self.bin / 'omarchy-hw-apple-silicon',
            f'echo "hw" >> {shlex.quote(str(self.calls))}\nexit {0 if apple_silicon else 1}',
        )

    def profiles_stub(self, output='', created=(), exit_code=0):
        lines = [f'echo "profiles" >> {shlex.quote(str(self.calls))}']
        if created:
            lines.append('mkdir -p "${OMARCHY_MAC_IWD_STATE:?}"')
            for filename in created:
                lines.append(f': > "${{OMARCHY_MAC_IWD_STATE}}"/{shlex.quote(filename)}')
        if output:
            lines.append(f"printf '%s\\n' {shlex.quote(output)}")
        lines.append(f'exit {exit_code}')
        self._write_exec(self.profiles, '\n'.join(lines))

    def nmcli_stub(self, device_status, status_rc=0, rescan_rc=0):
        lines = [
            f'echo "nmcli $*" >> {shlex.quote(str(self.calls))}',
            'if [[ $* == *" device status"* ]]; then',
        ]
        if device_status:
            lines.append(f"  printf '%s\\n' {shlex.quote(device_status)}")
        lines.extend([
            f'  exit {status_rc}',
            'fi',
            f'exit {rescan_rc}',
        ])
        self._write_exec(self.bin / 'nmcli', '\n'.join(lines))

    def run_helper(self):
        env = dict(
            os.environ,
            PATH=f'{self.bin}:{os.environ["PATH"]}',
            OMARCHY_AURORA_WIFI_IWD_PROFILES=str(self.profiles),
            OMARCHY_MAC_IWD_STATE=str(self.iwd_state),
        )
        return subprocess.run(
            [str(HELPER)],
            env=env,
            capture_output=True,
            text=True,
            timeout=10,
        )

    def recorded_calls(self):
        return self.calls.read_text().splitlines() if self.calls.exists() else []

    def test_unit_ordering_guards_and_enablement(self):
        self.assertTrue(os.access(HELPER, os.X_OK))
        unit = UNIT.read_text()
        self.assertIn('After=aurora-wifisync.service NetworkManager.service\n', unit)
        self.assertNotIn('Wants=NetworkManager.service', unit)
        self.assertNotIn('RemainAfterExit=yes', unit)
        self.assertIn('ConditionPathExists=/usr/lib/omarchy-mac/wifi-iwd-profiles\n', unit)
        self.assertNotIn('ConditionPathExists=/var/lib/aurora/firstboot/complete', unit)
        self.assertNotIn('Before=display-manager.service', unit)
        self.assertNotIn('Before=aurora-firstboot.service', unit)
        self.assertIn('Type=oneshot\n', unit)
        self.assertIn(f'ExecStart=/{HELPER.relative_to(OVERLAY)}\n', unit)
        self.assertIn('WantedBy=multi-user.target\n', unit)
        self.assertIn('Wants=omarchy-aurora-wifi-iwd.service\n', DROPIN.read_text())
        self.assertIn(f'enable {UNIT.name}', PRESET.read_text().splitlines())
        self.assertIn(UNIT.name, (ROOT / 'scripts/configure-root').read_text())
        self.assertIn(UNIT.name, (ROOT / 'scripts/check-image.py').read_text())

    def test_new_profiles_trigger_scan_when_wifi_disconnected(self):
        # State directory does not exist yet on first boot before iwd starts.
        self.assertFalse(self.iwd_state.exists())
        self.profiles_stub(
            output='Gave iwd the saved Wi-Fi network HomeWifi',
            created=('HomeWifi.psk',),
        )
        self.nmcli_stub('wlan0:wifi:disconnected\nlo:loopback:connected (externally)')
        result = self.run_helper()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('Gave iwd the saved Wi-Fi network HomeWifi', result.stdout)
        self.assertIn('Requested Wi-Fi scan on wlan0', result.stdout)
        self.assertEqual(
            self.recorded_calls(),
            [
                'hw',
                'profiles',
                'nmcli --terse --fields DEVICE,TYPE,STATE device status',
                'nmcli device wifi rescan ifname wlan0',
            ],
        )

    def test_new_profile_detection_does_not_depend_on_helper_log_wording(self):
        self.iwd_state.mkdir()
        (self.iwd_state / 'Existing.psk').write_text('')
        # Silent helper writing a space-containing or hex-encoded profile name.
        self.profiles_stub(output='', created=('My Home Wifi.psk', '=636166c3a9.psk'))
        self.nmcli_stub('wlan0:wifi:disconnected')
        result = self.run_helper()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            self.recorded_calls(),
            [
                'hw',
                'profiles',
                'nmcli --terse --fields DEVICE,TYPE,STATE device status',
                'nmcli device wifi rescan ifname wlan0',
            ],
        )

    def test_new_profiles_leave_connected_or_connecting_interfaces_alone(self):
        self.profiles_stub(
            output='Gave iwd the saved Wi-Fi network OfficeWifi',
            created=('OfficeWifi.psk',),
        )
        for state in ('connected', 'connected (externally)', 'connecting (configuring)', 'unavailable'):
            with self.subTest(state=state):
                if self.calls.exists():
                    self.calls.unlink()
                if (self.iwd_state / 'OfficeWifi.psk').exists():
                    (self.iwd_state / 'OfficeWifi.psk').unlink()
                self.nmcli_stub(f'wlan0:wifi:{state}')
                result = self.run_helper()
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(
                    self.recorded_calls(),
                    ['hw', 'profiles', 'nmcli --terse --fields DEVICE,TYPE,STATE device status'],
                )

    def test_new_profiles_rescan_only_disconnected_wifi_interface(self):
        self.profiles_stub(
            output='Gave iwd the saved Wi-Fi network Café',
            created=('=636166c3a9.psk',),
        )
        self.nmcli_stub('wlan0:wifi:connected\nwlan1:wifi:disconnected\neth0:ethernet:disconnected')
        result = self.run_helper()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            self.recorded_calls(),
            [
                'hw',
                'profiles',
                'nmcli --terse --fields DEVICE,TYPE,STATE device status',
                'nmcli device wifi rescan ifname wlan1',
            ],
        )

    def test_existing_profiles_and_dotfiles_skip_nmcli_scan(self):
        self.iwd_state.mkdir()
        (self.iwd_state / 'Existing.psk').write_text('')
        # Dotfiles such as iwd metadata or temp files must not trigger a scan.
        self.profiles_stub(output='', created=('.known_network.freq', '.omarchy-mac.tmp123'))
        self.nmcli_stub('wlan0:wifi:disconnected')
        result = self.run_helper()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.recorded_calls(), ['hw', 'profiles'])

    def test_non_apple_vm_guest_exits_cleanly_without_sync(self):
        self.hw_stub(False)
        self.profiles_stub(
            output='Gave iwd the saved Wi-Fi network HomeWifi',
            created=('HomeWifi.psk',),
        )
        self.nmcli_stub('wlan0:wifi:disconnected')
        result = self.run_helper()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.recorded_calls(), ['hw'])

    def test_busy_or_unavailable_nmcli_still_exits_zero(self):
        self.profiles_stub(
            output='Gave iwd the saved Wi-Fi network HomeWifi',
            created=('HomeWifi.psk',),
        )
        self.nmcli_stub('wlan0:wifi:disconnected', rescan_rc=4)
        result = self.run_helper()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('Skipped Wi-Fi scan request on wlan0', result.stdout)

        (self.iwd_state / 'HomeWifi.psk').unlink()
        self.nmcli_stub('', status_rc=1)
        result = self.run_helper()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_profile_sync_failure_propagates_and_preserves_stdout(self):
        self.profiles_stub(
            output='Gave iwd the saved Wi-Fi network PartialWifi',
            created=('PartialWifi.psk',),
            exit_code=1,
        )
        result = self.run_helper()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Gave iwd the saved Wi-Fi network PartialWifi', result.stdout)


if __name__ == '__main__':
    unittest.main()
