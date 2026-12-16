import json
import os
from pathlib import Path
import signal
import subprocess
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
WATCHER = ROOT / 'overlay/usr/lib/omarchy-aurora/lid-sleep'
UNIT = ROOT / 'overlay/usr/lib/systemd/user/omarchy-aurora-lid-sleep.service'
M5_SLEEP_POLICY_DROPIN = ROOT / 'overlay/usr/lib/systemd/system/aurora-m5-sleep-policy.service.d/omarchy-aurora.conf'

LID = "/org/freedesktop/login1: org.freedesktop.DBus.Properties.PropertiesChanged ('org.freedesktop.login1.Manager', {{'LidClosed': <{}>}}, @as [])"
INHIBITED = "/org/freedesktop/login1: org.freedesktop.DBus.Properties.PropertiesChanged ('org.freedesktop.login1.Manager', {'BlockInhibited': <''>}, @as [])"
SLEEPING = '/org/freedesktop/login1: org.freedesktop.login1.Manager.PrepareForSleep (true,)'
SLEPT = 'systemctl --no-ask-password'

# logind, the desktop and systemctl as files the scenario sets. A file of
# answers ("displays") is read one line per call, its last line repeating, so a
# display can come and go between the watcher's checks without any timing.
STUBS = {
    'busctl': '''#!/bin/bash
case "$*" in
  *" get-property "*)
    file="$LID_SLEEP_STATE/logind/${@: -1}"
    [[ -f $file ]] || exit 1
    cat "$file"
    ;;
  *" ListInhibitors")
    [[ -f $LID_SLEEP_STATE/inhibitors ]] || exit 1
    cat "$LID_SLEEP_STATE/inhibitors"
    ;;
  *) exit 1 ;;
esac
''',
    'gdbus': '''#!/bin/bash
[[ $* == "monitor --system --dest org.freedesktop.login1 --object-path /org/freedesktop/login1" ]] || exit 1
source "$LID_SLEEP_STATE/events"
exec sleep 60
''',
    'omarchy-hw-laptop-closed': '''#!/bin/bash
[[ $(<"$LID_SLEEP_STATE/lid") == closed ]]
''',
    'omarchy-hw-external-monitors': '''#!/bin/bash
answers="$LID_SLEEP_STATE/displays"
mapfile -t lines <"$answers"
count=0
[[ -f $answers.count ]] && count=$(<"$answers.count")
if [[ -d $LID_SLEEP_STATE/policy-change ]]; then
  mv "$LID_SLEEP_STATE"/policy-change/* "$LID_SLEEP_STATE/logind/"
  rmdir "$LID_SLEEP_STATE/policy-change"
fi
echo $((count + 1)) >"$answers.count"
(( count < ${#lines[@]} )) || count=$((${#lines[@]} - 1))
[[ ${lines[count]} == connected ]]
''',
    'omarchy-toggle-idle': '''#!/bin/bash
[[ $1 == status ]] || exit 1
if [[ -e $LID_SLEEP_STATE/stay-awake ]]; then
  echo '{"enabled":true,"class":"enabled"}'
else
  echo '{"enabled":false,"class":"disabled"}'
fi
''',
    'omarchy-toggle-enabled': '''#!/bin/bash
[[ -e $LID_SLEEP_STATE/toggles/$1 ]]
''',
    'omarchy-sleep-disabled': '''#!/bin/bash
[[ -e $LID_SLEEP_STATE/sleep-disabled ]]
''',
    'systemctl': '''#!/bin/bash
echo "systemctl $*" >>"$LID_SLEEP_STATE/calls"
''',
    # A compositor stalled by the lid close, as Hyprland can be while it
    # reconfigures outputs. The watcher must not wait on it.
    'hyprctl': '''#!/bin/bash
echo "hyprctl $*" >>"$LID_SLEEP_STATE/calls"
exec sleep 60
''',
}

DELAY_LOCK = ['sleep', 'Omarchy', 'Lock screen before suspend', 'delay', 1000, 10]


class LidSleep(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        base = Path(self.temporary.name)
        self.bin = base / 'bin'
        self.state = base / 'state'
        self.bin.mkdir()
        (self.state / 'logind').mkdir(parents=True)
        (self.state / 'toggles').mkdir()
        for name, text in STUBS.items():
            (self.bin / name).write_text(text)
            (self.bin / name).chmod(0o755)
        # A MacBook on its charger, under Omarchy's #20325 drop-in, with lid
        # closes left to Omarchy and logind's dock holdoff shortened for the test.
        self.logind(OnExternalPower='b true', HandleLidSwitch='s "suspend"',
                    HandleLidSwitchExternalPower='s "ignore"', HoldoffTimeoutUSec='t 1000000')
        self.inhibitors(DELAY_LOCK)
        self.displays('disconnected')
        (self.state / 'lid').write_text('open\n')

    def logind(self, **properties):
        for name, value in properties.items():
            (self.state / 'logind' / name).write_text(value + '\n')

    def change_logind_after_arming(self, name, value):
        # The first display check follows arming the wait under the old policy.
        change = self.state / 'policy-change'
        change.mkdir()
        (change / name).write_text(value + '\n')

    def inhibitors(self, *locks):
        (self.state / 'inhibitors').write_text(json.dumps({'type': 'a(ssssuu)', 'data': [list(locks)]}))

    def displays(self, *answers):
        (self.state / 'displays').write_text('\n'.join(answers) + '\n')

    def run_watcher(self, events, until, timeout=10, linger=0):
        """Feed the watcher logind events (bash, with close/open helpers) and
        stop `linger` seconds after its log or the calls it made hold `until`."""
        # Events start once the watcher has read the lid it starts with.
        (self.state / 'events').write_text(
            f'lid() {{ echo "$1" >"$LID_SLEEP_STATE/lid"; }}\n'
            f'close() {{ lid closed; echo "{LID.format("true")}"; }}\n'
            f'open() {{ lid open; echo "{LID.format("false")}"; }}\n'
            'until grep -q "following logind" "$LID_SLEEP_STATE/log"; do sleep 0.02; done\n' + events + '\n')
        log = self.state / 'log'
        calls = self.state / 'calls'
        seen = lambda: log.read_text() + (calls.read_text() if calls.exists() else '')
        env = dict(os.environ, PATH=f'{self.bin}:{os.environ["PATH"]}', LID_SLEEP_STATE=str(self.state))
        with open(log, 'w') as stderr:
            process = subprocess.Popen([str(WATCHER)], env=env, stdin=subprocess.DEVNULL,
                                       stdout=subprocess.DEVNULL, stderr=stderr, start_new_session=True)
        try:
            end = time.monotonic() + timeout
            while time.monotonic() < end and until not in seen():
                self.assertIsNone(process.poll(), log.read_text())
                time.sleep(0.05)
            time.sleep(linger)
        finally:
            os.killpg(process.pid, signal.SIGKILL)
            process.wait()
        self.log = log.read_text()
        self.assertIn(until, seen())
        self.calls = calls.read_text().splitlines() if calls.exists() else []

    def assert_slept(self, action='suspend'):
        self.assertEqual(self.calls, [f'systemctl --no-ask-password {action}'], self.log)

    def assert_awake(self, reason):
        self.assertEqual(self.calls, [], self.log)
        self.assertIn(reason, self.log)

    def test_closed_on_power_with_no_display_sleeps_after_the_holdoff(self):
        # Hyprland stalls (the hyprctl stub hangs) and plays no part.
        started = time.monotonic()
        self.run_watcher('close', SLEPT)
        self.assertGreaterEqual(time.monotonic() - started, 1)
        self.assert_slept()

    def test_switching_to_battery_during_the_wait_leaves_sleep_to_logind(self):
        self.change_logind_after_arming('OnExternalPower', 'b false')
        self.run_watcher('close', 'logind no longer leaves')
        self.assert_awake('logind no longer leaves')

    def test_changing_the_battery_action_to_ignore_cancels_sleep(self):
        self.change_logind_after_arming('HandleLidSwitch', 's "ignore"')
        self.run_watcher('close', 'logind no longer leaves')
        self.assert_awake('logind no longer leaves')

    def test_changing_the_battery_sleep_action_refreshes_the_action(self):
        self.change_logind_after_arming('HandleLidSwitch', 's "suspend-then-hibernate"')
        self.run_watcher('close', SLEPT)
        self.assert_slept('suspend-then-hibernate')

    def test_on_battery_logind_suspends_by_itself(self):
        self.logind(OnExternalPower='b false')
        self.run_watcher('close', 'logind handles it')
        self.assert_awake('logind handles it')

    def test_without_omarchys_drop_in_logind_suspends_by_itself(self):
        self.logind(HandleLidSwitchExternalPower='s ""')
        self.run_watcher('close', 'logind handles it')
        self.assert_awake('logind handles it')

    def test_the_battery_lid_action_is_the_one_taken(self):
        self.logind(HandleLidSwitch='s "suspend-then-hibernate"')
        self.run_watcher('close', SLEPT)
        self.assert_slept('suspend-then-hibernate')

    def test_an_owner_who_keeps_the_lid_awake_on_battery_is_left_alone(self):
        self.logind(HandleLidSwitch='s "ignore"')
        self.run_watcher('close', 'logind handles it')
        self.assert_awake('logind handles it')

    def test_a_docked_lid_close_never_sleeps(self):
        self.displays('connected')
        self.run_watcher('close', 'staying awake')
        self.assert_awake('an external display is connected')

    def test_a_display_re_enumerating_at_the_close_keeps_it_awake(self):
        # The Thunderbolt XDR of #20325: gone when the lid closes, back a moment
        # later, and gone again by the end of the wait.
        self.displays('disconnected', 'connected', 'disconnected')
        self.run_watcher('close', 'staying awake')
        self.assert_awake('an external display is connected')

    def test_undocking_while_closed_stays_awake_as_clamshell(self):
        self.displays('connected', 'disconnected')
        self.run_watcher('close', 'staying awake')
        self.assert_awake('an external display is connected')

    def test_opening_the_lid_during_the_wait_cancels_it(self):
        self.run_watcher('close; sleep 0.3; open', 'the lid opened', linger=1.2)
        self.assert_awake('the lid opened; staying awake')

    def test_a_lid_found_open_at_the_end_never_sleeps(self):
        # The open event never arrived; the last check reads the lid itself.
        self.run_watcher('close; sleep 0.3; lid open', 'the lid opened')
        self.assert_awake('the lid opened')

    def test_closing_again_after_opening_restarts_the_wait_and_sleeps_once(self):
        # Closed, opened, closed again (and that close reported twice): one
        # sleep, a whole wait after the lid last shut.
        started = time.monotonic()
        self.run_watcher('close; sleep 0.5; open; sleep 0.2; close; sleep 0.2; close', SLEPT, linger=1.2)
        self.assertGreaterEqual(time.monotonic() - started, 0.7 + 1)
        self.assert_slept()
        self.assertEqual(self.log.count('running systemctl'), 1, self.log)

    def test_a_lid_already_shut_is_not_a_close(self):
        # Shut when the session started, or through a sleep: a repeated report
        # of it is not a close, so a docked display slow to come back after a
        # wake cannot send the machine back to sleep.
        (self.state / 'lid').write_text('closed\n')
        self.run_watcher(f'sleep 0.2; echo "{LID.format("true")}"', "following logind's lid events", linger=1.5)
        self.assertEqual(self.calls, [], self.log)
        self.assertNotIn('staying awake', self.log)

    def test_a_sleep_started_elsewhere_ends_the_wait(self):
        self.run_watcher(f'close; sleep 0.2; echo "{SLEEPING}"', 'going to sleep anyway', linger=1.2)
        self.assert_awake('going to sleep anyway')

    def test_the_usb_c_clamshell_inhibitor_holds_it_off_until_released(self):
        # omarchy-system-lid-inhibit's lock, still held for a display that has
        # just left, then released: the closed lid sleeps after a new wait.
        self.inhibitors(DELAY_LOCK)
        (self.state / 'inhibitors').rename(self.state / 'released')
        self.inhibitors(DELAY_LOCK, ['handle-lid-switch', 'Omarchy', 'External display in use', 'block', 1000, 20])
        self.run_watcher(f'close; sleep 1.6; mv "$LID_SLEEP_STATE/released" "$LID_SLEEP_STATE/inhibitors"; '
                         f'echo "{INHIBITED}"', SLEPT, linger=1.2)
        self.assertIn('Omarchy holds handle-lid-switch (External display in use); staying awake', self.log)
        self.assert_slept()

    def test_sleep_inhibitors_hold_it_off_and_delay_ones_do_not(self):
        for mode in ('block', 'block-weak'):
            with self.subTest(mode=mode):
                (self.state / 'lid').write_text('open\n')
                self.inhibitors(DELAY_LOCK, ['sleep:idle', 'omarchy-update', 'Omarchy update in progress', mode, 0, 30])
                self.run_watcher('close', 'staying awake')
                self.assert_awake('omarchy-update holds sleep:idle')

    def test_an_unanswered_inhibitor_list_keeps_it_awake(self):
        (self.state / 'inhibitors').unlink()
        self.run_watcher('close', 'staying awake')
        self.assert_awake('logind did not list its inhibitors')

    def test_stay_awake_keeps_it_awake(self):
        (self.state / 'stay-awake').touch()
        self.run_watcher('close', 'staying awake')
        self.assert_awake('Stay Awake is on')

    def test_suspend_removed_from_the_menu_keeps_it_awake(self):
        (self.state / 'toggles' / 'suspend-off').touch()
        self.run_watcher('close', 'staying awake')
        self.assert_awake('Suspend is turned off in the menu')

    def test_sleep_turned_off_on_the_machine_keeps_it_awake(self):
        (self.state / 'sleep-disabled').touch()
        self.run_watcher('close', 'staying awake')
        self.assert_awake('sleep is turned off on this machine')

    def test_a_lost_event_stream_restarts_the_watcher(self):
        (self.bin / 'gdbus').write_text('#!/bin/bash\nexit 0\n')
        log = self.state / 'log'
        env = dict(os.environ, PATH=f'{self.bin}:{os.environ["PATH"]}', LID_SLEEP_STATE=str(self.state))
        with open(log, 'w') as stderr:
            result = subprocess.run([str(WATCHER)], env=env, stdin=subprocess.DEVNULL, stderr=stderr, timeout=10)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("lost logind's event stream", log.read_text())

    def test_the_session_starts_the_watcher_on_apple_silicon_laptops_only(self):
        wants = UNIT.parent / 'graphical-session.target.wants' / UNIT.name
        self.assertEqual(wants.resolve(), UNIT.resolve())
        unit = UNIT.read_text()
        self.assertIn('ExecCondition=/usr/bin/omarchy-hw-aarch64-apple\n', unit)
        self.assertIn('ExecCondition=/usr/bin/omarchy-hw-laptop\n', unit)
        self.assertIn(f'ExecStart=/{WATCHER.relative_to(ROOT / "overlay")}\n', unit)

    def test_m5_sleep_policy_dropin_defers_lid_policy_to_omarchy(self):
        self.assertTrue(M5_SLEEP_POLICY_DROPIN.is_file())
        lines = [line.strip() for line in M5_SLEEP_POLICY_DROPIN.read_text().splitlines()
                 if line.strip() and not line.lstrip().startswith('#')]
        self.assertEqual(lines, ['[Service]', 'ExecStart=', 'ExecStart=/usr/bin/true'])

        pkgbuild = ROOT / 'packages/omarchy-aurora/PKGBUILD'
        with tempfile.TemporaryDirectory() as tmp:
            pkgdir = Path(tmp) / 'pkg'
            pkgdir.mkdir()
            env = dict(os.environ, OMARCHY_AURORA_SOURCE=str(ROOT), pkgdir=str(pkgdir))
            subprocess.run(['bash', '-euo', 'pipefail', '-c', f'source "{pkgbuild}" && package'],
                           env=env, check=True)
            packaged = pkgdir / M5_SLEEP_POLICY_DROPIN.relative_to(ROOT / 'overlay')
            self.assertTrue(packaged.is_file())
            self.assertEqual(packaged.read_text(), M5_SLEEP_POLICY_DROPIN.read_text())


if __name__ == '__main__':
    unittest.main()
