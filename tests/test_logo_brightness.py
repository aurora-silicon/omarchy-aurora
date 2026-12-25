import os
from pathlib import Path
import runpy
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
HELPER = ROOT / 'overlay/usr/lib/omarchy-aurora/logo-brightness.py'
LOGIN = 'org.freedesktop.login1'
MANAGER = '/org/freedesktop/login1'
SESSION = MANAGER + '/session/_32'


class Logind:
    """The system bus boundary. Record only calls to login1, never touch host LEDs."""

    def __init__(self):
        self.properties = {
            (MANAGER, LOGIN + '.Manager', 'LidClosed'): False,
            (MANAGER + '/seat/seat0', LOGIN + '.Seat', 'ActiveSession'): ('2', SESSION),
            (SESSION, LOGIN + '.Session', 'User'): (os.getuid(), MANAGER + '/user/_31000'),
        }
        self.writes = []

    def call_blocking(self, name, path, interface, method, signature, args, *, timeout):
        if name != LOGIN:
            raise AssertionError(name)
        if (interface, method, signature) == ('org.freedesktop.DBus.Properties', 'Get', 'ss'):
            return self.properties[(path, *args)]
        if method != 'SetBrightness':
            raise AssertionError(method)
        self.writes.append((path, interface, signature, *args))


class LogoBrightness(unittest.TestCase):
    def setUp(self):
        self.sync = runpy.run_path(str(HELPER))['sync_once']
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.devices = Path(tmp.name)
        self.panel = self.devices / 'backlight/apple-panel-bl'
        self.logo = self.devices / 'leds/apple::logo'
        self.output = self.devices / 'drm/card1-eDP-1/dpms'
        for path in (self.panel, self.logo, self.output.parent):
            path.mkdir(parents=True)
        self.output.write_text('On\n')
        (self.panel / 'bl_power').write_text('0')
        (self.panel / 'max_brightness').write_text('1000')
        (self.panel / 'brightness').write_text('290')
        (self.logo / 'max_brightness').write_text('255')
        (self.logo / 'brightness').write_text('128')
        (self.logo / 'trigger').write_text('none [apple-panel] timer')
        self.bus = Logind()

    def test_only_the_logo_tracks_the_panel(self):
        self.sync(self.devices, self.bus)
        self.assertEqual(self.bus.writes, [
            (SESSION, LOGIN + '.Session', 'ssu', 'leds', 'apple::logo', 74)])
        self.assertEqual((self.panel / 'brightness').read_text(), '290')

    def test_scale_from_both_ranges_and_never_unbind_the_trigger_with_zero(self):
        (self.panel / 'max_brightness').write_text('400')
        (self.logo / 'max_brightness').write_text('15')
        (self.logo / 'brightness').write_text('8')
        for level in ('200', '1', '400'):
            (self.panel / 'brightness').write_text(level)
            self.sync(self.devices, self.bus)
        self.assertEqual([call[-1] for call in self.bus.writes], [1, 15])

    def test_blanking_and_manual_override_win_even_if_the_old_level_is_visible(self):
        for path, value in [(self.output, 'Off'), (self.panel / 'bl_power', '4'),
                            (self.logo / 'trigger', '[none] apple-panel'),
                            (self.logo / 'brightness', '0'), (self.panel / 'max_brightness', '0')]:
            with self.subTest(path=path):
                original = path.read_text()
                path.write_text(value)
                bus = Logind()
                self.sync(self.devices, bus)
                path.write_text(original)
                self.assertEqual(bus.writes, [])

    def test_only_the_active_local_user_with_an_open_lid_can_sync(self):
        for key, value in [((MANAGER, LOGIN + '.Manager', 'LidClosed'), True),
                           ((MANAGER + '/seat/seat0', LOGIN + '.Seat', 'ActiveSession'), ('', '/')),
                           ((SESSION, LOGIN + '.Session', 'User'), (os.getuid() + 1, '/'))]:
            with self.subTest(prop=key[-1]):
                bus = Logind()
                bus.properties[key] = value
                self.sync(self.devices, bus)
                self.assertEqual(bus.writes, [])

    def test_missing_hardware_or_ambiguous_panel_is_inert(self):
        self.sync(self.devices / 'absent', self.bus)
        other = self.devices / 'drm/card2-eDP-2/dpms'
        other.parent.mkdir(parents=True)
        other.write_text('On')
        self.sync(self.devices, self.bus)
        self.assertEqual(self.bus.writes, [])

    def test_power_or_trigger_change_during_session_lookup_cancels_the_write(self):
        class ChangingBus(Logind):
            def call_blocking(self, *args, **kwargs):
                path.write_text(value)
                return super().call_blocking(*args, **kwargs)

        for path, value in [(self.output, 'Off'), (self.logo / 'brightness', '0'),
                            (self.logo / 'trigger', '[none] apple-panel')]:
            with self.subTest(path=path):
                original = path.read_text()
                bus = ChangingBus()
                self.sync(self.devices, bus)
                path.write_text(original)
                self.assertEqual(bus.writes, [])

    def test_graphical_session_unit_is_opt_in(self):
        units = ROOT / 'overlay/usr/lib/systemd/user'
        unit = units / 'omarchy-aurora-logo-brightness.service'
        self.assertFalse((units / 'graphical-session.target.wants' / unit.name).is_symlink())
        preset = units.parent / 'user-preset/79-omarchy-aurora.preset'
        self.assertIn('disable ' + unit.name, preset.read_text().splitlines())
        self.assertIn('WantedBy=graphical-session.target', unit.read_text())
        self.assertIn('PartOf=graphical-session.target', unit.read_text())
        self.assertIn('ExecStart=/usr/bin/python -I /usr/lib/omarchy-aurora/logo-brightness.py',
                      unit.read_text())

    def test_broken_drm_directory_is_not_treated_as_missing_hardware(self):
        drm = self.devices / 'drm'
        drm.rename(self.devices / 'unavailable')
        drm.write_text('not a directory')
        with self.assertRaises(NotADirectoryError):
            self.sync(self.devices, self.bus)
        self.assertEqual(self.bus.writes, [])
