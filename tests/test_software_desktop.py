import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
OVERLAY = ROOT / 'overlay/usr/lib/omarchy-aurora'


class SoftwareDesktopTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.fixture = Path(temporary.name)
        self.dri = self.fixture / 'dri'
        self.dri.mkdir()
        self.environment = os.environ.copy()
        self.environment.update(
            PATH=f'{self.fixture}:{os.environ["PATH"]}',
            OMARCHY_SPLASH_XKBLAYOUT='us,de',
            OMARCHY_SPLASH_XKBVARIANT=',nodeadkeys',
        )
        for name in ('WLR_RENDERER', 'QT_QUICK_BACKEND', 'XDG_CURRENT_DESKTOP', 'XDG_SESSION_DESKTOP'):
            self.environment.pop(name, None)

        # Run the installed selector against a private device directory.
        selector = (OVERLAY / 'desktop-session').read_text()
        self.selector = self.fixture / 'desktop-session'
        self.selector.write_text(selector.replace('/dev/dri/', str(self.dri) + '/'))
        self.command('systemd-cat',
                     '#!/usr/bin/env python3\n'
                     'import json, os, sys\n'
                     'names = ("WLR_RENDERER", "QT_QUICK_BACKEND", "XDG_CURRENT_DESKTOP",\n'
                     '         "XDG_SESSION_DESKTOP", "XKB_DEFAULT_LAYOUT", "XKB_DEFAULT_VARIANT")\n'
                     'print(json.dumps([sys.argv[1:], {k: os.environ[k] for k in names if k in os.environ}]))\n')

    def command(self, name, script):
        path = self.fixture / name
        path.write_text(script)
        path.chmod(0o755)

    def select(self, session):
        return json.loads(subprocess.check_output(
            ['bash', self.selector, session, 'systemd-cat', '--identifier=original', 'original'],
            env=self.environment, text=True))

    def test_card_without_render_node_starts_pixman_greeter(self):
        (self.dri / 'card1').symlink_to('/dev/null')
        arguments, environment = self.select('greeter')
        self.assertEqual(arguments, [
            '--identifier=omarchy-greeter', 'sway', '--config',
            '/usr/lib/omarchy-aurora/sway-greeter.conf',
        ])
        self.assertEqual(environment['WLR_RENDERER'], 'pixman')
        self.assertEqual(environment['QT_QUICK_BACKEND'], 'software')
        self.assertEqual(environment['XKB_DEFAULT_LAYOUT'], 'us,de')
        self.assertEqual(environment['XKB_DEFAULT_VARIANT'], ',nodeadkeys')

    def test_login_and_autologin_select_the_software_desktop(self):
        (self.dri / 'card1').symlink_to('/dev/null')
        arguments, environment = self.select('login-session')
        self.assertEqual(arguments, [
            '--identifier=omarchy-session', 'sway', '--config',
            '/usr/lib/omarchy-aurora/sway-desktop.conf',
        ])
        self.assertEqual(environment['WLR_RENDERER'], 'pixman')
        self.assertEqual(environment['XDG_CURRENT_DESKTOP'], 'sway')
        self.assertEqual(environment['XDG_SESSION_DESKTOP'], 'sway')

    def test_render_node_keeps_the_packaged_session_and_environment(self):
        (self.dri / 'renderD128').symlink_to('/dev/null')
        for session in ('greeter', 'login-session'):
            with self.subTest(session=session):
                self.assertEqual(self.select(session), [['--identifier=original', 'original'], {}])

    def test_greeter_exits_after_the_ui_returns(self):
        self.command('quickshell', '#!/bin/bash\nprintf "%s\\n" "$@"\nexit 1\n')
        self.command('swaymsg', '#!/bin/bash\nprintf "%s\\n" "$@"\n')
        completed = subprocess.check_output(
            ['bash', OVERLAY / 'sway-greeter-ui'], env=self.environment, text=True)
        self.assertEqual(completed.splitlines(), [
            '--path', '/usr/share/omarchy/default/splash/ui/greeter.qml', 'exit',
        ])
