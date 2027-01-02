import contextlib
import importlib.machinery
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
COMMAND = ROOT / 'overlay/usr/bin/omarchy-setup-trackpad'
RULE = ROOT / 'overlay/usr/lib/udev/rules.d/65-omarchy-trackpad.rules'
SETTINGS = ROOT / 'packages/omarchy-settings'


def load(path):
    loader = importlib.machinery.SourceFileLoader(path.stem, str(path))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(path.stem, loader))
    loader.exec_module(module)
    return module


class TrackpadTests(unittest.TestCase):
    def setUp(self):
        sandbox = tempfile.TemporaryDirectory()
        self.addCleanup(sandbox.cleanup)
        self.root = root = Path(sandbox.name)
        self.t = t = load(COMMAND)
        t.PARAMS = root / 'params'
        t.DRIVERS = root / 'drivers'
        t.STATE = root / 'state'
        t.PARAMS.mkdir()
        for name, value in dict(press='Y', click_level='medium', deep_threshold='500',
                                deep_keycode='358', **t.FEEDBACK['haptic']).items():
            self.param(name).write_text(value + '\n')
        for driver, device in [('magicmouse', 'pad:1'), ('hid-apple-mtp-haptic', 'actuator:2')]:
            target = root / 'transport' / device
            target.mkdir(parents=True)
            link = t.DRIVERS / driver / device
            link.parent.mkdir(parents=True)
            link.symlink_to(target)
        self.actuator = link
        (root / 'transport/of_node/actuator').mkdir(parents=True)
        self.pad = root / 'transport/pad:1'
        self.caps = self.pad / 'input/input4/capabilities'
        self.caps.mkdir(parents=True)
        (self.caps / 'abs').write_text('400000000000000\n')
        (self.caps / 'ff').write_text('8000 0\n')
        self.key = self.pad / 'input/input5/capabilities/key'
        self.key.parent.mkdir(parents=True)
        self.key.parent.parent.joinpath('name').write_text('Apple MTP multi-touch Force Click\n')
        self.key.write_text('4000000000 0 0 0 0 0\n')
        self.enterContext(patch.dict(os.environ, HOME=str(root), HYPRLAND_INSTANCE_SIGNATURE=''))
        self.enterContext(patch.object(os, 'geteuid', return_value=1000))
        self.out = self.enterContext(contextlib.redirect_stdout(io.StringIO()))
        self.err = self.enterContext(contextlib.redirect_stderr(io.StringIO()))

    def param(self, name):
        return self.t.PARAMS / ('haptic_' + name)

    def test_read_only_status_and_menu_guard(self):
        self.assertEqual(self.t.main(['--available']), 0)
        self.assertFalse(self.out.getvalue())
        self.assertEqual(self.t.main(['status']), 0)
        self.assertIn('Click Level · Medium', self.out.getvalue())
        self.assertIn('Feedback · Haptic', self.out.getvalue())
        self.assertIn('Force Click · Off (keycode 358)', self.out.getvalue())
        self.assertFalse(self.t.STATE.exists())
        self.assertFalse(self.t.action_path().exists())

    def test_non_apple_or_firmware_owned_never_prompts(self):
        with patch.object(subprocess, 'call') as sudo, patch.object(subprocess, 'run') as run:
            for path in [self.param('press'), self.caps / 'abs', self.caps / 'ff',
                         self.param('click_level')]:
                old = path.read_text()
                path.write_text('0\n')
                self.assertEqual(self.t.main(['--available']), 1)
                self.assertEqual(self.t.main([]), 0)
                self.assertEqual(self.t.main(['level', 'firm']), 1)
                path.write_text(old)
            self.actuator.unlink()
            self.actuator.symlink_to(self.root)
            self.assertEqual(self.t.main(['--available']), 1)
            self.t.PARAMS.rename(self.root / 'absent')
            self.assertEqual(self.t.main(['status']), 0)
            self.assertIn('No supported', self.err.getvalue())
            sudo.assert_not_called()
            run.assert_not_called()
            self.assertFalse(self.t.STATE.exists())

    def test_cli_and_privileged_boundary_reject_untrusted_input(self):
        with patch.object(subprocess, 'call') as sudo:
            for args in [['level'], ['level', 'firm', '/tmp'], ['feedback', '2'],
                         ['force', 'exec'], ['level', 'light\nX=1'], ['level', '1'],
                         ['../level', 'medium'], ['force', '358']]:
                with self.assertRaises(ValueError):
                    self.t.main(args)
                if len(args) == 2:
                    with self.assertRaises(ValueError):
                        self.t.apply(*args)
            sudo.assert_not_called()
        self.assertFalse(self.t.STATE.exists())

    def test_presets_live_readback_and_independent_replay(self):
        with patch.object(os, 'geteuid', return_value=0):
            for level in ('firm', 'light', 'medium'):
                self.assertEqual(self.t.main(['level', level]), 0)
                self.assertEqual(self.t.read('click_level'), level)
                self.assertEqual((self.t.STATE / 'level').read_text(),
                                 f'.OMARCHY_TRACKPAD_LEVEL={level}\n')
        self.assertFalse((self.t.STATE / 'feedback').exists())
        for mode, values in [('silent', ['0', '0', '1']), ('haptic', ['1', '1', '0'])]:
            self.t.apply('feedback', mode)
            self.assertEqual([self.t.read(k) for k in ('press_pulses', 'deep_pulses', 'strength')],
                             values)
            self.assertEqual(self.t.feedback(), mode)
            self.assertEqual((self.t.STATE / 'feedback').read_text(),
                             f'.OMARCHY_TRACKPAD_FEEDBACK={mode}\n')
            self.assertEqual(self.t.read('press'), 'Y')
            self.assertEqual(self.t.read('deep_keycode'), '358')
            self.assertEqual(self.t.read('click_level'), 'medium')

    def test_custom_feedback_is_preserved(self):
        self.param('strength').write_text('47\n')
        self.t.apply('level', 'firm')
        with self.assertRaises(ValueError):
            self.t.apply('feedback', 'silent')
        self.assertEqual(self.t.read('strength'), '47')
        self.assertFalse((self.t.STATE / 'feedback').exists())

    def test_failed_save_or_readback_restores_driver_and_state(self):
        self.t.apply('feedback', 'haptic')
        with patch.object(os, 'replace', side_effect=OSError), self.assertRaises(OSError):
            self.t.apply('feedback', 'silent')
        self.assertEqual(self.t.feedback(), 'haptic')
        self.assertEqual(list(self.t.STATE.iterdir()), [self.t.STATE / 'feedback'])
        self.assertEqual((self.t.STATE / 'feedback').read_text(), '.OMARCHY_TRACKPAD_FEEDBACK=haptic\n')
        with patch.object(self.t, 'read', side_effect=['Y', 'medium', 'medium', 'light']), \
                self.assertRaises(OSError):
            self.t.apply('level', 'firm')
        self.assertEqual(self.t.read('click_level'), 'medium')
        self.assertFalse((self.t.STATE / 'level').exists())

    def test_failed_second_write_rolls_back_first(self):
        write = Path.write_text

        def fail_deep(path, value):
            if path == self.param('deep_pulses'):
                raise PermissionError
            return write(path, value)

        with patch.object(Path, 'write_text', fail_deep), self.assertRaises(PermissionError):
            self.t.apply('feedback', 'silent')
        self.assertEqual(self.t.feedback(), 'haptic')

    def test_gum_selection_sudo_denial_and_escape(self):
        def pick(label):
            return subprocess.CompletedProcess([], 0, label + '\n')

        with patch.object(subprocess, 'run', side_effect=[pick('Click Level · Medium'),
                                                         pick('Firm')]) as gum, \
                patch.object(subprocess, 'call', return_value=1) as sudo:
            self.assertEqual(self.t.main([]), 1)
            self.assertEqual(gum.call_args.args[0][-3:], ['Light', 'Medium', 'Firm'])
            sudo.assert_called_once_with(['/usr/bin/sudo', '--', '/usr/bin/omarchy-setup-trackpad',
                                          'level', 'firm'])
        with patch.object(subprocess, 'run', return_value=subprocess.CompletedProcess([], 130)), \
                patch.object(subprocess, 'call') as sudo:
            self.assertEqual(self.t.main([]), 130)
            sudo.assert_not_called()

    def test_menu_disallows_unavailable_force_key_and_custom_feedback(self):
        self.param('deep_threshold').write_text('0')
        with patch.object(self.t, 'choose', side_effect=['force', None]) as choose:
            self.assertEqual(self.t.main([]), 130)
            self.assertEqual(choose.call_args.args[1], {'off': 'Off'})
        self.param('deep_pulses').write_text('2')
        with patch.object(self.t, 'choose', return_value='feedback'), \
                patch.object(subprocess, 'call') as sudo, self.assertRaises(ValueError):
            self.t.main([])
        sudo.assert_not_called()

    def test_force_action_uses_current_key_without_elevation(self):
        with patch.dict(os.environ, HYPRLAND_INSTANCE_SIGNATURE='fixture'), \
                patch.object(subprocess, 'run') as reload, patch.object(subprocess, 'call') as sudo:
            self.t.main(['force', 'apps'])
            self.assertEqual(self.t.action_path().read_text(), '358 apps\n')
            self.assertIn('Apps', self.t.status(self.pad)['force'])
            self.param('deep_keycode').write_text('183\n')
            self.key.write_text('80000000000000 0 0\n')
            self.assertIn('Off', self.t.status(self.pad)['force'])
            self.t.main(['force', 'emoji'])
            self.assertEqual(self.t.action_path().read_text(), '183 emoji\n')
            self.t.main(['force', 'off'])
            self.assertFalse(self.t.action_path().exists())
            reload.assert_called_with(['hyprctl', 'reload'], check=True)
            sudo.assert_not_called()
            self.assertEqual(self.t.read('deep_keycode'), '183')

    def test_force_disabled_or_missing_keyboard(self):
        for name, bad in [('deep_keycode', '0'), ('deep_keycode', '28'),
                          ('deep_threshold', '0'), ('deep_keycode', '183')]:
            old = self.t.read(name)
            self.param(name).write_text(bad)
            with self.assertRaises(ValueError):
                self.t.main(['force', 'menu'])
            self.param(name).write_text(old)
        self.key.parent.parent.joinpath('name').unlink()
        self.assertIsNone(self.t.force_key(self.pad))
        self.assertFalse(self.t.action_path().exists())


class PackageTests(unittest.TestCase):
    def test_setup_entry_and_binding_respect_upstream_defaults(self):
        installer = load(SETTINGS / 'trackpad.py')
        for anchor_key, expected_key in (
            ('setup.input', 'setup.trackpad'),
            ('setup.hardware.input', 'setup.hardware.trackpad'),
        ):
            with self.subTest(anchor=anchor_key), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                menu = root / 'default/omarchy/omarchy-menu.jsonc'
                menu.parent.mkdir(parents=True)
                menu.write_text('{\n  "' + anchor_key + '": {"label":"Input"}\n}\n')
                lua = root / 'default/hypr/omarchy.lua'
                (lua.parent / 'bindings').mkdir(parents=True)
                lua.write_text('if _G.omarchy_default_bindings ~= false then\n'
                               '  require("default.hypr.bindings.utilities")\nend\n')
                installer.prepare(root)
                entries = json.loads(menu.read_text())
                self.assertEqual(entries[anchor_key]['label'], 'Input')
                self.assertIn('omarchy-setup-trackpad --available', entries[expected_key]['when'])
                self.assertTrue(entries[expected_key]['action'].endswith(' omarchy-setup-trackpad'))
                self.assertIn('  require("default.hypr.bindings.force-click")\n', lua.read_text())
                self.assertEqual((lua.parent / 'bindings/force-click.lua').read_bytes(),
                                 (SETTINGS / 'force-click.lua').read_bytes())
                with self.assertRaises(ValueError):
                    installer.prepare(root)

    @unittest.skipUnless(shutil.which('lua'), 'requires Lua')
    def test_hyprland_bindings_use_only_allowed_actions_and_matching_keys(self):
        subprocess.run(['lua', '-', str(SETTINGS / 'force-click.lua')], check=True, input=r"""
local saved, key, host, threshold, bound = nil, '358', 'Y', '500', nil
io.open = function(path)
  local data = path:match('deep_keycode$') and key or path:match('press$') and host
    or path:match('deep_threshold$') and threshold or saved
  if data then return {read=function() return data end, close=function() end} end
end
o = {bind=function(code, label, action) bound = {code, action} end}
local function check(value, expected, field, target)
  saved, bound = value, nil
  dofile(arg[1])
  if expected then assert(bound[1] == expected and bound[2][field] == target)
  else assert(not bound) end
end
check(nil)
check('358 menu', 'code:366', 'menu', 'root')
check('358 apps', 'code:366', 'ipc', 'omarchy.dock.apps')
check('358 exec')
check('183 emoji')
key = '183'
check('183 emoji', 'code:191', 'panel', 'omarchy.emojis')
threshold = '0'
check('183 emoji')
threshold, host = '500', 'N'
check('183 emoji')
""", text=True)

    def test_replay_restricts_driver_and_only_accepts_known_values(self):
        rules = RULE.read_text()
        self.assertIn('DRIVER!="magicmouse"', rules)
        self.assertIn('parameters/haptic_press}!="Y"', rules)
        self.assertIn('ENV{.OMARCHY_TRACKPAD_LEVEL}=="light|medium|firm"', rules)
        self.assertNotIn('haptic_deep_keycode', rules)
        for name, values in load(COMMAND).FEEDBACK.items():
            block = rules.split(f'ENV{{.OMARCHY_TRACKPAD_FEEDBACK}}=="{name}"')[1].split('ENV{')[0]
            for param, value in values.items():
                self.assertIn('parameters/haptic_' + param + '}="' + value + '"', block)
