import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "overlay/usr/bin/omarchy-display-hdr"
LUA = ROOT / "overlay/usr/lib/omarchy-aurora/display-hdr.lua"
RGB = bytes.fromhex("e3 05 80 00")
PQ = bytes.fromhex("e6 06 05 01 a0 8a 01")
HLG = bytes.fromhex("e3 06 09 01")


def block(data):
    data = data.ljust(127, b"\0")
    return data + bytes([-sum(data) % 256])


def edid(*collections):
    base = bytes.fromhex("00 ff ff ff ff ff ff 00").ljust(126, b"\0")
    return block(base + bytes([len(collections)])) + b"".join(
        block(bytes([2, 3, 4 + len(data), 0]) + data) for data in collections)


def output(name, **changes):
    return dict({"name": name, "disabled": False, "mirrorOf": "none",
                 "width": 2560, "height": 1440, "scale": 1.5, "transform": 1,
                 "x": -960, "y": 0, "refreshRate": 120.0,
                 "colorManagementPreset": "edid", "currentFormat": "XRGB8888"}, **changes)


class DisplayHDR(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.drm = self.root / "drm"
        self.toggles = self.root / "omarchy/toggles/hypr"
        self.dp = self.toggles / "aurora-hdr-DP-1.lua"
        self.sdr = output("eDP-1", currentFormat="XBGR2101010")
        self.panel = output("DP-1", hardwareDetails={"backend": "drm", "hdr": True, "bt2020": True})
        self.active = dict(self.panel, currentFormat="XRGB2101010", colorManagementPreset="hdr")
        self.connect("DP-1", edid(RGB + PQ))
        self.connect("eDP-1", edid())
        with patch.dict(os.environ, XDG_STATE_HOME=str(self.root)):
            self.cli = runpy.run_path(str(CLI))["main"]
        self.cli.__globals__["DRM"] = self.drm

    def connect(self, name, data, card=0):
        path = self.drm / f"card{card}-{name}"
        path.mkdir(parents=True, exist_ok=True)
        (path / "edid").write_bytes(data)

    def command(self, *args, answers=(), errors=""):
        calls = self.calls = []
        replies = iter(answers)

        def hyprctl(argv, **kwargs):
            calls.append(argv)
            if argv == ["hyprctl", "reload"]:
                return "ok\n"
            if argv == ["hyprctl", "configerrors"]:
                return errors
            self.assertEqual(argv, ["hyprctl", "monitors", "-j"])
            return json.dumps(next(replies))

        with patch("sys.argv", [str(CLI), *args]), patch.object(subprocess, "check_output", hyprctl):
            self.cli()
        return calls

    def test_edid_boundaries_and_eotfs(self):
        supported = self.cli.__globals__["supports_pq"]
        self.assertTrue(supported(edid(RGB + PQ)))
        self.assertTrue(supported(edid(bytes.fromhex("e3 06 05 01"), RGB)))
        valid = edid(RGB + PQ)
        for data in (b"", edid(), edid(RGB), edid(PQ), edid(RGB + HLG),
                     edid(RGB + b"\xe2\x06\x04"), edid(RGB + PQ + b"\xff"),
                     valid[:-1], valid[:-1] + bytes([valid[-1] ^ 1]), valid + block(b"")):
            with self.subTest(data=data[:10]):
                self.assertFalse(supported(data))

    def test_list_separates_capability_from_current_state(self):
        with contextlib.redirect_stdout(io.StringIO()) as text:
            self.command(answers=[[self.sdr, self.panel]])
        self.assertEqual(text.getvalue(), "eDP-1\tunavailable\tedid\tXBGR2101010\n"
                         "DP-1\tPQ\tedid\tXRGB8888\n")
        self.assertFalse(self.toggles.exists())

    def test_reject_unsupported_outputs_without_reload(self):
        for monitor in (self.sdr, dict(self.sdr, colorManagementPreset="hdr"),
                        dict(self.panel, disabled=True), dict(self.panel, mirrorOf="0"),
                        dict(self.panel, width=0), dict(self.panel, hardwareDetails=None),
                        dict(self.panel, hardwareDetails={"backend": "wayland", "hdr": True, "bt2020": True}),
                        dict(self.panel, hardwareDetails={"backend": "drm", "hdr": False, "bt2020": True}),
                        dict(self.panel, hardwareDetails={"backend": "drm", "hdr": True, "bt2020": False}),
                        output("HDMI-A-1")):
            with self.subTest(monitor=monitor), self.assertRaisesRegex(ValueError, "lacks verified"):
                self.command("on", monitor["name"], answers=[[monitor]])
            self.assertEqual(self.calls, [["hyprctl", "monitors", "-j"]])
        self.connect("DP-1", edid(RGB + PQ), card=1)
        with self.assertRaisesRegex(ValueError, "lacks verified"):
            self.command("on", "DP-1", answers=[[self.panel]])
        self.assertFalse(self.toggles.exists())

    def test_ambiguous_or_unsafe_names(self):
        for outputs in ([], [self.panel, self.panel]):
            with self.assertRaisesRegex(ValueError, "unique"):
                self.command("on", "DP-1", answers=[outputs])
        for name in ("", "../DP-1", "*", "DP-1;id", 'DP-1"\n', "desc:panel"):
            with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
                self.command("off", name)

    def test_independent_toggles_off_restores_original_config_even_unplugged(self):
        self.connect("eDP-1", edid(PQ + RGB))
        self.toggles.mkdir(parents=True)
        other = self.toggles / "other.lua"
        other.write_text("-- unrelated")
        self.command("on", "DP-1", answers=[[self.sdr, self.panel], [self.sdr, self.active]])
        self.assertIn(hashlib.sha256(edid(RGB + PQ)).hexdigest(), self.dp.read_text())
        self.assertNotIn("eDP-1", self.dp.read_text())
        # 0.56 has no hardwareDetails. The internal panel advertises PQ via CTA.
        active = dict(self.sdr, colorManagementPreset="hdr")
        self.command("on", "eDP-1", answers=[[self.active, self.sdr], [self.active, active]])
        internal = self.toggles / "aurora-hdr-eDP-1.lua"
        saved = internal.read_bytes()
        shutil.rmtree(self.drm)
        calls = self.command("off", "DP-1")
        self.assertEqual(calls, [["hyprctl", "reload"], ["hyprctl", "configerrors"]])
        self.assertFalse(self.dp.exists())
        self.assertEqual(internal.read_bytes(), saved)
        self.command("off", "eDP-1")
        self.assertEqual(list(self.toggles.iterdir()), [other])
        self.assertEqual(other.read_text(), "-- unrelated")

    def test_failed_modeset_or_layout_change_rolls_back(self):
        for after in ([], [dict(self.active, currentFormat="XRGB8888")],
                      [dict(self.active, colorManagementPreset="srgb")],
                      [dict(self.active, scale=1)]):
            with self.subTest(after=after), self.assertRaises(ValueError):
                self.command("on", "DP-1", answers=[[self.panel], after])
            self.assertEqual(self.calls.count(["hyprctl", "reload"]), 2)
            self.assertFalse(self.dp.exists())

    def test_bad_config_drops_new_toggle(self):
        with self.assertRaisesRegex(ValueError, "configerrors"):
            self.command("on", "DP-1", answers=[[self.panel]], errors="Lua error")
        self.assertFalse(self.dp.exists())

    def test_overlay_leaves_capture_and_global_color_settings_alone(self):
        self.assertTrue(os.access(CLI, os.X_OK))
        hook = LUA.read_text()
        self.assertIn('hl.monitor({ output = output, bitdepth = 10, cm = "hdr" })', hook)
        for setting in ("hl.config", "supports_hdr", "supports_wide_color", "sdrbrightness",
                        "sdrsaturation", "cm_auto_hdr", "cm_fs_passthrough", "xx_color_management_v4",
                        "omasnap", "screenshot", "monitors.lua", "hyprland.lua"):
            self.assertNotIn(setting, hook)

    @unittest.skipUnless(shutil.which("lua"), "Lua interpreter unavailable")
    def test_lua_reload_and_connector_reuse(self):
        self.command("on", "DP-1", answers=[[self.panel], [self.active]])
        # Execute the installed toggle and hook with real sha256sum on fake DRM.
        code = r'''
local toggle, hook, drm = ...
local open, load = io.popen, loadfile
io.popen = function(cmd) return open((cmd:gsub("/sys/class/drm", drm))) end
loadfile = function(path)
  assert(path == "/usr/lib/omarchy-aurora/display-hdr.lua")
  return load(hook)
end
local target = {name="DP-1", hardware_details={backend="drm", hdr=true, bt2020=true}}
local other = {name="eDP-1"}
local events, rules, reloads = {}, {}, 0
hl = {
  get_monitors = function() return {other, target} end,
  on = function(event, cb) events[event] = cb end,
  monitor = function(rule) table.insert(rules, rule) end,
  exec_cmd = function(cmd) assert(cmd == "hyprctl reload") reloads = reloads + 1 end,
}
local function check()
  local rule = rules[#rules]
  assert(rule.output == target.name and rule.bitdepth == 10 and rule.cm == "hdr")
  for key in pairs(rule) do assert(key == "output" or key == "bitdepth" or key == "cm") end
end
dofile(toggle)
assert(#rules == 1)
check()
events["monitor.removed"](other)
events["monitor.added"](other)
assert(#rules == 1 and reloads == 0)
events["monitor.removed"](target)
assert(#rules == 2 and rules[2].bitdepth == 8 and rules[2].cm == "edid" and reloads == 1)
target.hardware_details.hdr = false
events["monitor.added"](target)
assert(#rules == 2)
target.hardware_details.hdr = true
-- Reject both a second digest and a partial read with just the correct digest.
local second = drm .. "/card1-DP-1"
for _, path in ipairs({drm .. "/card0-eDP-1", drm .. "/unreadable"}) do
  assert(os.rename(path, second))
  events["monitor.added"](target)
  assert(#rules == 2)
  assert(os.rename(second, path))
end
events["monitor.added"](target)
assert(#rules == 3)
check()
events["monitor.removed"](target)
assert(os.rename(drm .. "/card0-eDP-1/edid", drm .. "/card0-DP-1/edid"))
events["monitor.added"](target)
dofile(toggle)
assert(#rules == 4)
assert(os.remove(drm .. "/card0-DP-1/edid"))
dofile(toggle)
assert(#rules == 4)
'''
        (self.drm / "unreadable/edid").mkdir(parents=True)  # sha256sum cannot read a directory
        # Ignoring SIGCHLD reproduces Hyprland's SA_NOCLDWAIT: pclose gets ECHILD.
        for prefix in ([], ["env", "--ignore-signal=CHLD"]):
            with self.subTest(prefix=prefix):
                self.connect("DP-1", edid(RGB + PQ))
                self.connect("eDP-1", edid())
                subprocess.run([*prefix, "lua", "-", self.dp, LUA, self.drm],
                               input=code, text=True, check=True)

    @unittest.skipUnless(shutil.which("lua"), "Lua interpreter unavailable")
    def test_lua_restore_bitdepth_on_monitor_removed(self):
        self.connect("eDP-1", edid(RGB + PQ))
        self.connect("DP-1", edid(RGB + PQ))
        internal = self.toggles / "aurora-hdr-eDP-1.lua"
        self.command("on", "eDP-1", answers=[[self.sdr], [dict(self.sdr, colorManagementPreset="hdr")]])
        self.command("on", "DP-1", answers=[[self.panel], [self.active]])
        code = r'''
local toggle, hook, drm, name, helper_depth, expected_restore = ...
local open, load = io.popen, loadfile
io.popen = function(cmd) return open((cmd:gsub("/sys/class/drm", drm))) end
loadfile = function(path)
  assert(path == "/usr/lib/omarchy-aurora/display-hdr.lua")
  return load(hook)
end
local current_depth = tonumber(helper_depth)
if current_depth then
  o = { monitor_sdr_bitdepth = function(out) assert(out == name) return current_depth end }
else
  o = nil
end
local target = {name=name, hardware_details={backend="drm", hdr=true, bt2020=true}}
local events, rules, reloads = {}, {}, 0
hl = {
  get_monitors = function() return {target} end,
  on = function(event, cb) events[event] = cb end,
  monitor = function(rule)
    table.insert(rules, rule)
    -- Simulate builtin-10bit recording explicit bitdepth after HDR applies.
    if rule.bitdepth then current_depth = rule.bitdepth end
  end,
  exec_cmd = function(cmd) assert(cmd == "hyprctl reload") reloads = reloads + 1 end,
}
dofile(toggle)
assert(#rules == 1 and rules[1].bitdepth == 10 and rules[1].cm == "hdr")
-- A duplicate monitor.added while HDR is active must not overwrite the saved SDR depth.
events["monitor.added"](target)
assert(#rules == 2 and rules[2].bitdepth == 10 and rules[2].cm == "hdr")
events["monitor.removed"](target)
assert(#rules == 3 and reloads == 1)
assert(rules[3].output == name and rules[3].bitdepth == tonumber(expected_restore) and rules[3].cm == "edid")
'''
        cases = [
            (internal, "eDP-1", "", "10"),
            (internal, "eDP-1", "10", "10"),
            (internal, "eDP-1", "8", "8"),
            (self.dp, "DP-1", "", "8"),
            (self.dp, "DP-1", "8", "8"),
            (self.dp, "DP-1", "10", "10"),
        ]
        for toggle, name, helper_depth, expected in cases:
            with self.subTest(name=name, helper_depth=helper_depth, expected=expected):
                subprocess.run(["lua", "-", toggle, LUA, self.drm, name, helper_depth, expected],
                               input=code, text=True, check=True)
