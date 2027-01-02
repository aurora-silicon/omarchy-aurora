import hashlib
import importlib.util
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
BUILTIN_LUA = ROOT / "packages/omarchy-settings/builtin-10bit.lua"
HDR_LUA = ROOT / "overlay/usr/lib/omarchy-aurora/display-hdr.lua"
PREPARE_RUNTIME = ROOT / "scripts/prepare-runtime.py"

RGB = bytes.fromhex("e3 05 80 00")
PQ = bytes.fromhex("e6 06 05 01 a0 8a 01")


def load_prepare_runtime():
    spec = importlib.util.spec_from_file_location("prepare_runtime", PREPARE_RUNTIME)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def block(data):
    data = data.ljust(127, b"\0")
    return data + bytes([-sum(data) % 256])


def edid(*collections):
    base = bytes.fromhex("00 ff ff ff ff ff ff 00").ljust(126, b"\0")
    return block(base + bytes([len(collections)])) + b"".join(
        block(bytes([2, 3, 4 + len(data), 0]) + data) for data in collections)


# Faithful Lua harness modeling Hyprland 0.57.2's monitor rule list:
#   - hl.monitor merges fields into an existing rule with the exact output string
#     and moves it to the end of the rule list.
#   - A monitor resolves against the LAST matching rule (exact port name,
#     trimmed desc: prefix, or catch-all "").
#   - Supports loading Omarchy 4.6.1 wide-gamut, Omarchy 4.6.2 wide-gamut,
#     or no wide-gamut wrapper underneath builtin-10bit.lua.
HARNESS = r'''
local builtin_path, hdr_path, drm_dir = ...

local function trim(s)
  return (s or ""):match("^%s*(.-)%s*$")
end

local function make_env(opts)
  opts = opts or {}
  local is_apple = opts.apple ~= false
  local wg_mode = opts.wide_gamut or "4.6.1"
  local monitors = {}
  local rules = {}
  local listeners = {}
  local reloads = 0

  local function copy_table(t)
    local out = {}
    for k, v in pairs(t) do out[k] = v end
    return out
  end

  local function raw_monitor(rule)
    local entry = {}
    for i, existing in ipairs(rules) do
      if existing.output == rule.output then
        entry = table.remove(rules, i)
        break
      end
    end
    for k, v in pairs(rule) do
      entry[k] = v
    end
    rules[#rules + 1] = entry
  end

  local function matches_selector(selector, mon)
    if selector == "" then return true end
    if selector == mon.name then return true end
    if selector:sub(1, 5) == "desc:" then
      local prefix = trim(selector:sub(6))
      if prefix ~= "" and (mon.description or ""):sub(1, #prefix) == prefix then
        return true
      end
    end
    return false
  end

  local function effective(mon)
    local matched = nil
    for _, r in ipairs(rules) do
      if matches_selector(r.output, mon) then
        matched = r
      end
    end
    return matched
  end

  local function reset_lua_state()
    rules = {}
    listeners = {}
    hl = {
      get_monitors = function() return monitors end,
      on = function(event, cb)
        listeners[event] = listeners[event] or {}
        table.insert(listeners[event], cb)
      end,
      monitor = raw_monitor,
      exec_cmd = function(cmd)
        if cmd == "hyprctl reload" then
          reloads = reloads + 1
        end
      end,
    }
    o = {
      shell_quote = function(v) return "'" .. tostring(v) .. "'" end,
      shell_succeeds = function(cmd)
        if cmd:find("omarchy-hw-aarch64-apple", 1, true) then
          return is_apple
        end
        return false
      end,
    }
    package.loaded["default.hypr.paths"] = { omarchy_path = "/usr/share/omarchy" }
  end

  local function load_wide_gamut_461()
    if not is_apple then return end
    local chosen = {}
    local function chosen_for(output)
      if chosen[output] then return chosen[output] end
      for _, mon in ipairs(hl.get_monitors()) do
        if mon.name == output then
          local desc = mon.description or ""
          for key, cm in pairs(chosen) do
            local prefix = key:match("^desc:(.+)$")
            if prefix and desc:sub(1, #prefix) == prefix then
              return cm
            end
          end
        end
      end
      return chosen[""]
    end
    local inner = hl.monitor
    hl.monitor = function(rule)
      if type(rule) == "table" then
        local output = rule.output or ""
        if rule.cm ~= nil then
          chosen[output] = rule.cm
        else
          rule.cm = chosen_for(output) or "edid"
        end
      end
      return inner(rule)
    end
  end

  local function load_wide_gamut_462()
    if not is_apple then return end
    local apple_displays = {
      "Apple Computer Inc ProDisplayXDR",
      "Apple Computer Inc Studio XDR",
      "Apple Computer Inc StudioDisplay",
      "Apple Inc ProDisplayXDR",
      "Apple Inc Studio XDR",
      "Apple Inc StudioDisplay",
    }
    local function starts_with(text, prefix) return text:sub(1, #prefix) == prefix end
    local function desc_prefix(output)
      local p = output:match("^desc:%s*(.-)%s*$")
      if p ~= nil and p ~= "" then return p end
    end
    local function wide_gamut(output, description)
      if output:match("^eDP%-") then return true end
      local desc = desc_prefix(output)
      for _, prefix in ipairs(apple_displays) do
        if starts_with(description, prefix) or (desc and starts_with(desc, prefix)) then
          return true
        end
      end
      return false
    end
    local function copy_output(description) return "desc:" .. description end
    local function user_output(output)
      if output:match("^desc:") then return "desc: " .. output:sub(6) end
      return output
    end
    local function panel_outputs()
      local out = {}
      for _, mon in ipairs(hl.get_monitors()) do
        if (mon.name or ""):match("^eDP%-") and (mon.description or "") ~= "" then
          out[#out + 1] = copy_output(mon.description)
        end
      end
      return out
    end
    local function copy(rule, output, cm, edid_default)
      local sent = copy_table(rule)
      sent.output, sent.cm = output, cm
      if rule.supports_wide_color == nil then
        sent.supports_wide_color = edid_default and -1 or 0
      end
      return sent
    end
    local chosen, named, given, copied = {}, {}, {}, {}
    local shared
    local function monitors_for(output)
      local prefix = desc_prefix(output)
      local found = {}
      for _, mon in ipairs(hl.get_monitors()) do
        local d = mon.description or ""
        if mon.name == output or (prefix and starts_with(d, prefix)) then
          found[#found + 1] = { name = mon.name or "", description = d }
        end
      end
      return found
    end
    local function cm_for(output)
      if chosen[output] then return chosen[output] end
      local matched = monitors_for(output)
      local by_port = not output:match("^desc:")
      for _, mon in ipairs(by_port and matched or {}) do
        for i = #named, 1, -1 do
          local key = named[i].output
          local cm = chosen[key]
          local prefix = cm and desc_prefix(key)
          if prefix and starts_with(mon.description, prefix) then
            return cm
          end
        end
      end
      if chosen[""] then return chosen[""] end
      if wide_gamut(output, "") then return "edid", true end
      for _, mon in ipairs(matched) do
        if wide_gamut(mon.name, mon.description) then return "edid", true end
      end
      return "srgb"
    end
    local function decided(output)
      local cm, edid_default = cm_for(output)
      return edid_default and "default" or cm
    end
    local inner = hl.monitor
    local function apply(rule)
      local output = rule.output
      if rule.cm ~= nil then
        chosen[output] = rule.cm
        return inner(copy(rule, user_output(output), rule.cm, false))
      end
      local cm, edid_default = cm_for(output)
      given[output] = edid_default and "default" or cm
      return inner(copy(rule, user_output(output), cm, edid_default))
    end
    local function send_copy(output)
      copied[output] = true
      return inner(copy(shared, output, shared.cm or "edid", shared.cm == nil))
    end
    hl.monitor = function(rule)
      if type(rule) ~= "table" or type(rule.output) ~= "string" then
        return inner(rule)
      end
      local output = rule.output
      if output ~= "" then
        local entry = {}
        for i, earlier in ipairs(named) do
          if earlier.output == output then
            entry = table.remove(named, i)
            break
          end
        end
        for k, v in pairs(rule) do entry[k] = v end
        named[#named + 1] = entry
        return apply(entry)
      end
      shared = shared or {}
      for k, v in pairs(rule) do shared[k] = v end
      local res = apply(shared)
      for _, out in ipairs(panel_outputs()) do send_copy(out) end
      for _, prefix in ipairs(apple_displays) do send_copy(copy_output(prefix)) end
      for _, earlier in ipairs(named) do apply(earlier) end
      return res
    end
    hl.on("monitor.added", function(added)
      local name = added and added.name
      local description = added and added.description or ""
      local changed = false
      for _, out in ipairs(shared and panel_outputs() or {}) do
        if not copied[out] then
          send_copy(out)
          changed = true
        end
      end
      for _, rule in ipairs(named) do
        local prefix = desc_prefix(rule.output)
        local matches = rule.output == name or (prefix and starts_with(description, prefix))
        if changed or (matches and rule.cm == nil and decided(rule.output) ~= given[rule.output]) then
          changed = true
          apply(rule)
        end
      end
    end)
  end

  local function load_config(user_fn)
    reset_lua_state()
    if wg_mode == "4.6.1" then
      load_wide_gamut_461()
    elseif wg_mode == "4.6.2" then
      load_wide_gamut_462()
    end
    dofile(builtin_path)
    -- default/hypr/monitors.lua
    hl.monitor({ output = "", mode = "preferred", position = "auto", scale = "auto" })
    if user_fn then user_fn() end
  end

  local function connect(mon)
    monitors[#monitors + 1] = mon
    for _, cb in ipairs(listeners["monitor.added"] or {}) do
      cb(mon)
    end
  end

  local function disconnect(name)
    local removed
    for i, m in ipairs(monitors) do
      if m.name == name then
        removed = table.remove(monitors, i)
        break
      end
    end
    if removed then
      for _, cb in ipairs(listeners["monitor.removed"] or {}) do
        cb(removed)
      end
    end
  end

  local function set_monitors(list)
    monitors = list
  end

  return {
    load_config = load_config,
    connect = connect,
    disconnect = disconnect,
    set_monitors = set_monitors,
    effective = effective,
    rules = function() return rules end,
    reloads = function() return reloads end,
  }
end

local edp = { name = "eDP-1", description = "Apple Computer Inc Color LCD",
              hardware_details = { backend = "drm", hdr = true, bt2020 = true } }
local dell = { name = "DP-1", description = "Dell Inc. DELL U2723QE",
               hardware_details = { backend = "drm", hdr = true, bt2020 = true } }
local studio = { name = "DP-2", description = "Apple Computer Inc StudioDisplay" }
local hdmi = { name = "HDMI-A-1", description = "MSI MAG 271QPX" }
local touchbar = { name = "DSI-1", description = "Apple Touch Bar" }

-- 1. Non-Apple hardware: completely untouched.
do
  local env = make_env({ apple = false, wide_gamut = "4.6.2" })
  env.set_monitors({ edp, dell })
  env.load_config()
  assert(o.monitor_sdr_bitdepth == nil)
  assert(env.effective(edp).bitdepth == nil)
  assert(env.effective(dell).bitdepth == nil)
end

-- Run full matrix against BOTH Omarchy 4.6.1 and 4.6.2 wide-gamut.lua, plus standalone.
for _, wg in ipairs({ "4.6.1", "4.6.2", "none" }) do
  local expected_edp_cm = nil
  local expected_ext_cm = nil
  local expected_studio_cm = nil
  if wg == "4.6.1" then
    expected_edp_cm, expected_ext_cm, expected_studio_cm = "edid", "edid", "edid"
  elseif wg == "4.6.2" then
    expected_edp_cm, expected_ext_cm, expected_studio_cm = "edid", "srgb", "edid"
  end

  -- 2. Cold startup (empty hl.get_monitors at config load, then monitor.added):
  --    eDP-1 gets 10-bit; external Dell, Apple Studio Display, HDMI, Touch Bar stay unchanged.
  do
    local env = make_env({ wide_gamut = wg })
    env.load_config()
    env.connect(edp)
    env.connect(dell)
    env.connect(studio)
    env.connect(hdmi)
    env.connect(touchbar)

    local r_edp = env.effective(edp)
    assert(r_edp.bitdepth == 10, wg .. " cold eDP bitdepth")
    assert(r_edp.cm == expected_edp_cm, wg .. " cold eDP cm")
    if wg == "4.6.2" then
      assert(r_edp.supports_wide_color == -1, "4.6.2 cold eDP supports_wide_color")
    end
    for _, ext in ipairs({ dell, studio, hdmi, touchbar }) do
      local r = env.effective(ext)
      assert(r.bitdepth == nil, wg .. " cold external unchanged: " .. ext.name)
    end
    assert(env.effective(dell).cm == expected_ext_cm, wg .. " cold dell cm")
    assert(env.effective(studio).cm == expected_studio_cm, wg .. " cold studio cm")
  end

  -- 3. Reload (monitors already present during config load) + Mac mini (no eDP).
  do
    local env = make_env({ wide_gamut = wg })
    env.set_monitors({ edp, dell, studio })
    env.load_config()
    assert(env.effective(edp).bitdepth == 10, wg .. " reload eDP")
    assert(env.effective(edp).cm == expected_edp_cm, wg .. " reload eDP cm")
    assert(env.effective(dell).bitdepth == nil, wg .. " reload dell")
    assert(env.effective(studio).bitdepth == nil, wg .. " reload studio")
    if wg == "4.6.2" then
      assert(env.effective(edp).supports_wide_color == -1)
      assert(env.effective(dell).supports_wide_color == 0)
      assert(env.effective(studio).supports_wide_color == -1)
    end

    -- Mac mini / Mac Studio: no eDP-* connected.
    local mini = make_env({ wide_gamut = wg })
    mini.set_monitors({ hdmi, dell })
    mini.load_config()
    assert(mini.effective(hdmi).bitdepth == nil, wg .. " mini hdmi")
    assert(mini.effective(dell).bitdepth == nil, wg .. " mini dell")
  end

  -- 4. User hypr/monitors.lua explicit bitdepth ALWAYS wins (port, desc:, and "").
  do
    -- 4a. By port (cold startup + reload + subsequent display panel scaling)
    for _, cold in ipairs({ true, false }) do
      local env = make_env({ wide_gamut = wg })
      if not cold then env.set_monitors({ edp, dell }) end
      env.load_config(function()
        hl.monitor({ output = "eDP-1", bitdepth = 8 })
      end)
      if cold then env.connect(edp); env.connect(dell) end
      assert(env.effective(edp).bitdepth == 8, wg .. " user port 8-bit")
      assert(env.effective(edp).cm == expected_edp_cm, wg .. " user port cm preserved")
      assert(env.effective(dell).bitdepth == nil)
      -- Display panel scaling call omits bitdepth and cm: user 8-bit must survive.
      hl.monitor({ output = "eDP-1", scale = 2 })
      assert(env.effective(edp).bitdepth == 8, wg .. " user port 8-bit after panel scale")
      assert(env.effective(edp).scale == 2)
    end

    -- 4b. By desc: (including user cm in 4.6.1 + subsequent display panel scaling by port)
    for _, cold in ipairs({ true, false }) do
      local env = make_env({ wide_gamut = wg })
      if not cold then env.set_monitors({ edp, dell }) end
      env.load_config(function()
        hl.monitor({ output = "desc:Apple Computer Inc Color LCD", bitdepth = 8, cm = "srgb" })
      end)
      if cold then env.connect(edp); env.connect(dell) end
      assert(env.effective(edp).bitdepth == 8, wg .. " user desc 8-bit")
      assert(env.effective(edp).cm == "srgb", wg .. " user desc cm")
      assert(env.effective(dell).bitdepth == nil)
      hl.monitor({ output = "eDP-1", scale = 1.6 })
      assert(env.effective(edp).bitdepth == 8, wg .. " user desc 8-bit after port scale")
      if wg ~= "none" then
        assert(env.effective(edp).cm == "srgb", wg .. " user desc cm after port scale")
      end
    end

    -- 4c. By catch-all "" (user sets global bitdepth = 8)
    for _, cold in ipairs({ true, false }) do
      local env = make_env({ wide_gamut = wg })
      if not cold then env.set_monitors({ edp, dell }) end
      env.load_config(function()
        hl.monitor({ output = "", mode = "preferred", position = "auto", scale = 1.5, bitdepth = 8 })
      end)
      if cold then env.connect(edp); env.connect(dell) end
      assert(env.effective(edp).bitdepth == 8, wg .. " user global 8-bit")
      assert(env.effective(edp).scale == 1.5)
      assert(env.effective(dell).bitdepth == 8)
      hl.monitor({ output = "eDP-1", scale = 2 })
      assert(env.effective(edp).bitdepth == 8, wg .. " user global 8-bit after panel scale")
    end

    -- 4d. Global 8-bit overridden back to 10-bit for eDP-1
    do
      local env = make_env({ wide_gamut = wg })
      env.set_monitors({ edp, dell })
      env.load_config(function()
        hl.monitor({ output = "", bitdepth = 8 })
        hl.monitor({ output = "eDP-1", bitdepth = 10 })
      end)
      assert(env.effective(edp).bitdepth == 10)
      assert(env.effective(dell).bitdepth == 8)
    end

    -- 4e. Global scale without bitdepth keeps eDP-1 at 10-bit and external unchanged.
    for _, cold in ipairs({ true, false }) do
      local env = make_env({ wide_gamut = wg })
      if not cold then env.set_monitors({ edp, dell }) end
      env.load_config(function()
        hl.monitor({ output = "", mode = "preferred", position = "auto", scale = 1.6 })
      end)
      if cold then env.connect(edp); env.connect(dell) end
      assert(env.effective(edp).scale == 1.6)
      assert(env.effective(edp).bitdepth == 10, wg .. " global scale keeps eDP 10-bit")
      assert(env.effective(dell).scale == 1.6)
      assert(env.effective(dell).bitdepth == nil, wg .. " global scale keeps external unchanged")
    end

    -- 4f. User customizes eDP-1 mode/scale/cm without bitdepth -> still gets 10-bit.
    for _, cold in ipairs({ true, false }) do
      local env = make_env({ wide_gamut = wg })
      if not cold then env.set_monitors({ edp, dell }) end
      env.load_config(function()
        hl.monitor({ output = "eDP-1", mode = "2560x1664@60", scale = 2, cm = "srgb" })
        hl.monitor({ output = "DP-1", mode = "2560x1440@144", scale = 1.5 })
      end)
      if cold then env.connect(edp); env.connect(dell) end
      assert(env.effective(edp).bitdepth == 10, wg .. " custom eDP gets 10-bit")
      assert(env.effective(edp).mode == "2560x1664@60")
      assert(env.effective(edp).cm == "srgb")
      assert(env.effective(dell).bitdepth == nil, wg .. " custom DP-1 stays unchanged")
    end

    -- 4g. User customizes eDP-1 by desc: without bitdepth -> gets 10-bit (cold + reload).
    for _, cold in ipairs({ true, false }) do
      local env = make_env({ wide_gamut = wg })
      if not cold then env.set_monitors({ edp, dell }) end
      env.load_config(function()
        hl.monitor({ output = "desc:Apple Computer Inc Color LCD", scale = 1.6 })
      end)
      if cold then env.connect(edp); env.connect(dell) end
      assert(env.effective(edp).scale == 1.6)
      assert(env.effective(edp).bitdepth == 10, wg .. " user desc without bitdepth gets 10-bit")
      assert(env.effective(dell).bitdepth == nil)
    end

    -- 4h. Broad desc:Apple rule without bitdepth reverts from 10-bit if an external
    --     Apple display later connects, so external Apple displays are not forced 10-bit.
    do
      local env = make_env({ wide_gamut = wg })
      env.set_monitors({ edp })
      env.load_config(function()
        hl.monitor({ output = "desc:Apple", scale = 2 })
      end)
      assert(env.effective(edp).bitdepth == 10)
      env.connect(studio)
      assert(env.effective(studio).bitdepth == 8, wg .. " broad desc does not force external 10-bit")
    end

    -- 4i. User explicitly opts external DP-1 (port or desc:) into 10-bit -> preserved.
    do
      local env = make_env({ wide_gamut = wg })
      env.set_monitors({ edp, dell })
      env.load_config(function()
        hl.monitor({ output = "desc:Dell Inc. DELL U2723QE", bitdepth = 10 })
      end)
      assert(env.effective(dell).bitdepth == 10)
      hl.monitor({ output = "DP-1", scale = 1.5 })
      assert(env.effective(dell).bitdepth == 10, wg .. " external desc 10-bit survives scale")
    end

    -- 4j. Disabled internal display stays disabled.
    do
      local env = make_env({ wide_gamut = wg })
      env.set_monitors({ edp, dell })
      env.load_config(function()
        hl.monitor({ output = "eDP-1", disabled = true })
      end)
      assert(env.effective(edp).disabled == true)
    end

    -- 4k. Display panel scaling on default eDP-1 keeps 10-bit; on default DP-1 keeps nil.
    do
      local env = make_env({ wide_gamut = wg })
      env.set_monitors({ edp, dell })
      env.load_config()
      hl.monitor({ output = "eDP-1", scale = 2 })
      hl.monitor({ output = "DP-1", scale = 1.5 })
      assert(env.effective(edp).bitdepth == 10, wg .. " panel scale keeps eDP 10-bit")
      assert(env.effective(dell).bitdepth == nil, wg .. " panel scale leaves DP-1 unchanged")
    end
  end

  -- 5. Way back after HDR (display-hdr.lua) on both eDP-1 and DP-1, with and
  --    without user overrides in hypr/monitors.lua.
  do
    local real_popen = io.popen
    io.popen = function(cmd) return real_popen((cmd:gsub("/sys/class/drm", drm_dir))) end

    local function run_hdr_case(target, digest, user_fn, expected_after_remove, expected_after_off_depth)
      local env = make_env({ wide_gamut = wg })
      env.set_monitors({ edp, dell })
      env.load_config(function()
        if user_fn then user_fn() end
        assert(loadfile(hdr_path))(target.name, digest)
        -- Simulate monitor-settings.lua running after toggles in toggles.lua.
        hl.monitor({ output = target.name, scale = 2 })
      end)
      assert(env.effective(target).cm == "hdr", wg .. " HDR active on " .. target.name)
      assert(env.effective(target).bitdepth == 10, wg .. " HDR 10-bit on " .. target.name)

      -- Disconnect: display-hdr.lua must drop HDR and restore the right SDR bitdepth before reload.
      local before_reloads = env.reloads()
      env.disconnect(target.name)
      assert(env.reloads() == before_reloads + 1, wg .. " reload triggered on remove")
      assert(env.effective(target).cm ~= "hdr", wg .. " HDR cleared on remove")
      assert(env.effective(target).bitdepth == expected_after_remove,
             wg .. " remove restore on " .. target.name .. ": got " .. tostring(env.effective(target).bitdepth))

      -- HDR off: toggle deleted, hyprctl reload re-runs config without display-hdr.lua.
      env.set_monitors({ edp, dell })
      env.load_config(user_fn)
      assert(env.effective(target).bitdepth == expected_after_off_depth,
             wg .. " off reload on " .. target.name .. ": got " .. tostring(env.effective(target).bitdepth))
      assert(env.effective(target).cm ~= "hdr")
    end

    local digest = _G.TEST_HDR_DIGEST
    -- eDP-1 stock: HDR remove restores 10, HDR off restores 10
    run_hdr_case(edp, digest, nil, 10, 10)
    -- eDP-1 with user 8-bit by port: HDR remove restores 8, HDR off restores 8
    run_hdr_case(edp, digest, function() hl.monitor({ output = "eDP-1", bitdepth = 8 }) end, 8, 8)
    -- eDP-1 with user 8-bit by desc: HDR remove restores 8, HDR off restores 8
    run_hdr_case(edp, digest, function() hl.monitor({ output = "desc:Apple Computer Inc Color LCD", bitdepth = 8 }) end, 8, 8)
    -- eDP-1 with user 8-bit globally: HDR remove restores 8, HDR off restores 8
    run_hdr_case(edp, digest, function() hl.monitor({ output = "", bitdepth = 8 }) end, 8, 8)
    -- DP-1 stock: HDR remove restores 8, HDR off leaves bitdepth nil (8-bit default)
    run_hdr_case(dell, digest, nil, 8, nil)
    -- DP-1 with user 10-bit: HDR remove restores 10, HDR off restores 10
    run_hdr_case(dell, digest, function() hl.monitor({ output = "DP-1", bitdepth = 10 }) end, 10, 10)

    io.popen = real_popen
  end
end
'''


class Builtin10BitTests(unittest.TestCase):
    def test_prepare_runtime_wires_builtin_10bit_for_461_and_462(self):
        prepare_runtime = load_prepare_runtime()
        variants = {
            "4.6.1": (
                'require("default.hypr.helpers")\n'
                'require("default.hypr.autostart")\n'
                'require("default.hypr.wide-gamut")\n'
                'require("default.hypr.monitors")\n'
            ),
            "4.6.2": (
                'require("default.hypr.helpers")\n'
                'local cloud = require("default.hypr.cloud")\n'
                'if not o.tiny() then\n'
                '  require("default.hypr.autostart")\n'
                'end\n'
                'require("default.hypr.wide-gamut")\n'
                'require("default.hypr.monitors")\n'
            ),
        }
        for label, source in variants.items():
            with self.subTest(version=label), tempfile.TemporaryDirectory() as tmp:
                runtime = Path(tmp)
                omarchy_lua = runtime / "default/hypr/omarchy.lua"
                omarchy_lua.parent.mkdir(parents=True)
                omarchy_lua.write_text(source)
                prepare_runtime.patch_builtin_10bit(runtime)
                patched = omarchy_lua.read_text()
                self.assertIn(
                    'require("default.hypr.wide-gamut")\nrequire("default.hypr.builtin-10bit")\n',
                    patched,
                )
                self.assertLess(
                    patched.index('require("default.hypr.builtin-10bit")'),
                    patched.index('require("default.hypr.monitors")'),
                )
                installed = runtime / "default/hypr/builtin-10bit.lua"
                self.assertEqual(installed.read_bytes(), BUILTIN_LUA.read_bytes())
                # Double-patching fails loudly.
                with self.assertRaises(ValueError):
                    prepare_runtime.patch_builtin_10bit(runtime)

        # Missing anchor fails loudly.
        with tempfile.TemporaryDirectory() as tmp:
            runtime = Path(tmp)
            omarchy_lua = runtime / "default/hypr/omarchy.lua"
            omarchy_lua.parent.mkdir(parents=True)
            omarchy_lua.write_text('require("default.hypr.monitors")\n')
            with self.assertRaisesRegex(ValueError, "upstream contract changed"):
                prepare_runtime.patch_builtin_10bit(runtime)

    @unittest.skipUnless(shutil.which("lua"), "Lua interpreter unavailable")
    def test_builtin_10bit_rules_precedence_and_hdr_restore(self):
        hdr_edid = edid(RGB + PQ)
        digest = hashlib.sha256(hdr_edid).hexdigest()
        with tempfile.TemporaryDirectory() as tmp:
            drm = Path(tmp) / "drm"
            for name in ("eDP-1", "DP-1"):
                path = drm / f"card0-{name}"
                path.mkdir(parents=True)
                (path / "edid").write_bytes(hdr_edid)
            script = f'_G.TEST_HDR_DIGEST = "{digest}"\n' + HARNESS
            subprocess.run(
                ["lua", "-", str(BUILTIN_LUA), str(HDR_LUA), str(drm)],
                input=script,
                text=True,
                check=True,
            )


if __name__ == "__main__":
    unittest.main()
