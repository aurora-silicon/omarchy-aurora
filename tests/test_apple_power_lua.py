import importlib.util
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
APPLE_POWER_LUA = ROOT / "packages/omarchy-settings/apple-power.lua"
PREPARE_RUNTIME = ROOT / "scripts/prepare-runtime.py"


def load_prepare_runtime():
    spec = importlib.util.spec_from_file_location("prepare_runtime", PREPARE_RUNTIME)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


HARNESS = r'''
local power_path = ...

local function trim(s)
  return (s or ""):match("^%s*(.-)%s*$")
end

local function copy_table(t)
  local out = {}
  for k, v in pairs(t) do out[k] = v end
  return out
end

local function make_env(opts)
  opts = opts or {}
  local is_apple = opts.apple ~= false
  local provide_o = opts.provide_o ~= false
  local vfr_mode = opts.vfr_mode or "0.55" -- "0.55", "0.55_false", "0.54_nil", "0.54_throw", "0.54_no_fn"
  local with_wide_gamut = opts.wide_gamut ~= false
  local with_builtin_10bit = opts.builtin_10bit == true

  local config = {}
  local config_calls = 0
  local monitors = {}
  local rules = {}
  local listeners = {}

  local function set_config_walk(prefix, tbl)
    for k, v in pairs(tbl) do
      if type(k) == "string" then
        local full = prefix ~= "" and (prefix .. "." .. k) or k
        if type(v) == "table" then
          set_config_walk(full, v)
        else
          config[full] = v
        end
      end
    end
  end

  local function raw_config(tbl)
    config_calls = config_calls + 1
    set_config_walk("", tbl)
  end

  -- Faithful model of Hyprland 0.57.2 hlMonitor:
  -- merges into an existing rule with the exact output string and moves it to
  -- the end; vrr < 0 resets m_vrr to nil (std::nullopt).
  local function raw_monitor(rule)
    local entry = {}
    for i, existing in ipairs(rules) do
      if existing.output == rule.output then
        entry = table.remove(rules, i)
        break
      end
    end
    for k, v in pairs(rule) do
      if k == "vrr" and type(v) == "number" and v < 0 then
        entry.vrr = nil
      else
        entry[k] = v
      end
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

  local function effective_rule(mon)
    local matched = nil
    for _, r in ipairs(rules) do
      if matches_selector(r.output, mon) then
        matched = r
      end
    end
    return matched
  end

  -- Effective VRR as Hyprland's CMonitorRuleManager::ensureVRR resolves it:
  -- monitor rule m_vrr if set, otherwise misc.vrr.
  local function effective_vrr(mon)
    local r = effective_rule(mon)
    if r and r.vrr ~= nil then
      return r.vrr
    end
    return config["misc.vrr"] or 0
  end

  local function get_config_fn()
    if vfr_mode == "0.54_no_fn" then
      return nil
    end
    return function(key)
      if key == "debug.vfr" then
        if vfr_mode == "0.55" then
          return config["debug.vfr"] ~= nil and config["debug.vfr"] or true
        elseif vfr_mode == "0.55_false" then
          return false
        elseif vfr_mode == "0.54_nil" then
          return nil, "unknown config key 'debug.vfr'"
        elseif vfr_mode == "0.54_throw" then
          error("unknown config key 'debug.vfr'")
        end
      end
      return config[key]
    end
  end

  local function load_wide_gamut()
    if not is_apple then return end
    local apple_displays = {
      "Apple Computer Inc ProDisplayXDR",
      "Apple Computer Inc Studio XDR",
      "Apple Computer Inc StudioDisplay",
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

  -- Minimal model of builtin-10bit.lua (1 trailing space copy_output) to verify
  -- stacking compatibility when both wrappers are loaded.
  local function load_builtin_10bit()
    if not is_apple then return end
    local inner = hl.monitor
    local shared, copied, named = nil, {}, {}
    local function copy_output(desc)
      local t = trim(desc)
      if t ~= "" then return "desc:" .. t .. " " end
    end
    local function user_output(output)
      if output:match("^desc:.* $") then return output .. " " end
      return output
    end
    local function is_edp(name) return type(name) == "string" and name:match("^eDP%-") ~= nil end
    local function matches_only_edp(output)
      if is_edp(output) then return true end
      local p = output:match("^desc:%s*(.-)%s*$")
      if not p or p == "" then return false end
      local count = 0
      for _, m in ipairs(hl.get_monitors()) do
        if (m.description or ""):sub(1, #p) == p then
          count = count + 1
          if not is_edp(m.name) then return false end
        end
      end
      return count > 0
    end
    local function apply(rule)
      local sent = copy_table(rule)
      sent.output = user_output(rule.output)
      if sent.bitdepth == nil and sent.disabled ~= true and matches_only_edp(rule.output) then
        sent.bitdepth = 10
      end
      return inner(sent)
    end
    local function send_copy(out)
      copied[out] = true
      local sent = copy_table(shared)
      sent.output = out
      if sent.bitdepth == nil then sent.bitdepth = 10 end
      return inner(sent)
    end
    hl.monitor = function(rule)
      if rule.output == "" then
        shared = shared or {}
        for k, v in pairs(rule) do shared[k] = v end
        local res = inner(copy_table(shared))
        for _, m in ipairs(hl.get_monitors()) do
          if is_edp(m.name) then
            local out = copy_output(m.description)
            if out then send_copy(out) end
          end
        end
        for _, earlier in ipairs(named) do apply(earlier) end
        return res
      end
      local entry = {}
      for i, earlier in ipairs(named) do
        if earlier.output == rule.output then
          entry = table.remove(named, i)
          break
        end
      end
      for k, v in pairs(rule) do entry[k] = v end
      named[#named + 1] = entry
      return apply(entry)
    end
    hl.on("monitor.added", function(added)
      if shared and added and is_edp(added.name) then
        local out = copy_output(added.description)
        if out and not copied[out] then
          send_copy(out)
          for _, earlier in ipairs(named) do apply(earlier) end
        end
      end
    end)
  end

  local function load_config(user_monitors_fn, user_looknfeel_fn, toggles_fn)
    config = {}
    config_calls = 0
    rules = {}
    listeners = {}
    hl = {
      config = raw_config,
      get_config = get_config_fn(),
      monitor = raw_monitor,
      get_monitors = function() return monitors end,
      on = function(event, cb)
        listeners[event] = listeners[event] or {}
        table.insert(listeners[event], cb)
      end,
    }
    if provide_o then
      o = {
        shell_quote = function(v) return "'" .. tostring(v) .. "'" end,
        shell_succeeds = function(cmd)
          if cmd:find("omarchy-hw-aarch64-apple", 1, true) then
            return is_apple
          end
          return false
        end,
      }
    else
      o = nil
    end
    package.loaded["default.hypr.paths"] = { omarchy_path = "/usr/share/omarchy" }

    -- default/hypr/omarchy.lua sequence:
    if with_wide_gamut then load_wide_gamut() end
    if with_builtin_10bit then load_builtin_10bit() end
    -- default/hypr/monitors.lua
    hl.monitor({ output = "", mode = "preferred", position = "auto", scale = "auto" })
    -- default/hypr/looknfeel.lua (relevant subset)
    hl.config({
      decoration = {
        shadow = { enabled = false },
        blur = { enabled = false },
      },
      misc = {
        vrr = 0,
      },
    })
    -- default/hypr/apple-power.lua
    dofile(power_path)

    -- User overrides (~/.config/hypr/monitors.lua, ~/.config/hypr/looknfeel.lua)
    if user_monitors_fn then user_monitors_fn() end
    if user_looknfeel_fn then user_looknfeel_fn() end
    -- default/hypr/toggles.lua (e.g., glass.lua / monitor-settings.lua)
    if toggles_fn then toggles_fn() end
  end

  local function connect(mon)
    monitors[#monitors + 1] = mon
    for _, cb in ipairs(listeners["monitor.added"] or {}) do
      cb(mon)
    end
  end

  return {
    load_config = load_config,
    connect = connect,
    set_monitors = function(list) monitors = list end,
    config = function() return config end,
    config_calls = function() return config_calls end,
    effective_rule = effective_rule,
    effective_vrr = effective_vrr,
    listeners = function() return listeners end,
  }
end

local edp = { name = "eDP-1", description = "Apple Computer Inc Color LCD" }
local dell = { name = "DP-1", description = "Dell Inc. DELL U2723QE" }
local studio = { name = "DP-2", description = "Apple Computer Inc StudioDisplay" }
local hdmi = { name = "HDMI-A-1", description = "LG Electronics LG HDR 4K" }
local touchbar = { name = "DSI-1", description = "Apple Touch Bar" }

-- 1. Non-Apple hardware and missing guard: clean no-op.
for _, case in ipairs({
  { name = "non-apple", apple = false, provide_o = true, wide_gamut = true },
  { name = "missing-o", apple = true, provide_o = false, wide_gamut = false },
}) do
  local env = make_env({ apple = case.apple, provide_o = case.provide_o, wide_gamut = case.wide_gamut })
  env.set_monitors({ edp, dell })
  env.load_config()
  local cfg = env.config()
  assert(env.config_calls() == 1, case.name .. ": only looknfeel.lua called hl.config")
  assert(cfg["debug.vfr"] == nil, case.name .. ": debug.vfr untouched")
  assert(cfg["misc.vfr"] == nil, case.name .. ": misc.vfr untouched")
  assert(cfg["misc.render_unfocused_fps"] == nil, case.name .. ": render_unfocused_fps untouched")
  assert(cfg["render.direct_scanout"] == nil, case.name .. ": direct_scanout untouched")
  assert(cfg["decoration.blur.xray"] == nil, case.name .. ": blur.xray untouched")
  assert(cfg["decoration.blur.enabled"] == false, case.name .. ": blur.enabled from looknfeel")
  assert(cfg["misc.vrr"] == 0, case.name .. ": misc.vrr stays 0")
  assert(env.effective_vrr(edp) == 0, case.name .. ": eDP VRR untouched")
  assert(env.effective_vrr(dell) == 0, case.name .. ": DP VRR untouched")
  assert(env.listeners()["monitor.added"] == nil, case.name .. ": no monitor.added registered")
end

-- 2. Hyprland 0.55+ (debug.vfr exists, whether true or false) vs <= 0.54 (nil, throws, or no get_config).
for _, mode in ipairs({ "0.55", "0.55_false" }) do
  local env = make_env({ vfr_mode = mode })
  env.load_config()
  local cfg = env.config()
  assert(cfg["debug.vfr"] == true, mode .. ": debug.vfr = true")
  assert(cfg["misc.vfr"] == nil, mode .. ": misc.vfr not set")
  assert(cfg["misc.render_unfocused_fps"] == 5, mode .. ": render_unfocused_fps = 5")
  assert(cfg["render.direct_scanout"] == 1, mode .. ": direct_scanout = 1")
  assert(cfg["decoration.blur.xray"] == true, mode .. ": blur.xray = true")
  assert(cfg["decoration.blur.popups"] == false, mode .. ": blur.popups = false")
  assert(cfg["decoration.blur.input_methods"] == false, mode .. ": blur.input_methods = false")
  assert(cfg["decoration.blur.enabled"] == false, mode .. ": blur.enabled NOT forced true")
  assert(cfg["misc.vrr"] == 0, mode .. ": global misc.vrr stays 0")
end

for _, mode in ipairs({ "0.54_nil", "0.54_throw", "0.54_no_fn" }) do
  local env = make_env({ vfr_mode = mode })
  env.load_config()
  local cfg = env.config()
  assert(cfg["debug.vfr"] == nil, mode .. ": debug.vfr not set")
  assert(cfg["misc.vfr"] == true, mode .. ": misc.vfr fallback = true")
  assert(cfg["misc.render_unfocused_fps"] == 5, mode .. ": render_unfocused_fps = 5")
  assert(cfg["render.direct_scanout"] == 1, mode .. ": direct_scanout = 1")
  assert(cfg["decoration.blur.xray"] == true, mode .. ": blur.xray = true")
  assert(cfg["decoration.blur.popups"] == false, mode .. ": blur.popups = false")
  assert(cfg["decoration.blur.input_methods"] == false, mode .. ": blur.input_methods = false")
  assert(cfg["decoration.blur.enabled"] == false, mode .. ": blur.enabled NOT forced true")
end

-- 3. Built-in eDP-* VRR policy across cold startup, reload, external monitors,
--    desktop Macs, wide-gamut.lua, and builtin-10bit.lua stacking.
for _, stack in ipairs({
  { name = "wide-gamut", wide_gamut = true, builtin_10bit = false },
  { name = "wide-gamut+builtin-10bit", wide_gamut = true, builtin_10bit = true },
  { name = "standalone", wide_gamut = false, builtin_10bit = false },
}) do
  -- 3a. Cold startup
  do
    local env = make_env({ wide_gamut = stack.wide_gamut, builtin_10bit = stack.builtin_10bit })
    env.load_config()
    env.connect(edp)
    env.connect(dell)
    env.connect(studio)
    env.connect(hdmi)
    env.connect(touchbar)
    assert(env.effective_vrr(edp) == 1, stack.name .. " cold eDP vrr = 1")
    for _, ext in ipairs({ dell, studio, hdmi, touchbar }) do
      assert(env.effective_vrr(ext) == 0, stack.name .. " cold external vrr = 0: " .. ext.name)
      assert(env.effective_rule(ext).vrr == nil, stack.name .. " cold external rule.vrr nil: " .. ext.name)
    end
    if stack.wide_gamut then
      assert(env.effective_rule(edp).cm == "edid", stack.name .. " cold eDP keeps wide-gamut cm")
      assert(env.effective_rule(dell).cm == "srgb", stack.name .. " cold dell keeps srgb")
    end
    if stack.builtin_10bit then
      assert(env.effective_rule(edp).bitdepth == 10, stack.name .. " cold eDP keeps bitdepth = 10")
      assert(env.effective_rule(dell).bitdepth == nil, stack.name .. " cold dell bitdepth untouched")
    end
  end

  -- 3b. Config reload + desktop Mac (no eDP-*)
  do
    local env = make_env({ wide_gamut = stack.wide_gamut, builtin_10bit = stack.builtin_10bit })
    env.set_monitors({ edp, dell, studio, hdmi })
    env.load_config()
    assert(env.effective_vrr(edp) == 1, stack.name .. " reload eDP vrr = 1")
    assert(env.effective_vrr(dell) == 0, stack.name .. " reload dell vrr = 0")
    assert(env.effective_vrr(studio) == 0, stack.name .. " reload studio vrr = 0")
    assert(env.effective_vrr(hdmi) == 0, stack.name .. " reload hdmi vrr = 0")
    if stack.wide_gamut then
      assert(env.effective_rule(edp).cm == "edid", stack.name .. " reload eDP keeps wide-gamut cm")
    end
    if stack.builtin_10bit then
      assert(env.effective_rule(edp).bitdepth == 10, stack.name .. " reload eDP keeps bitdepth = 10")
    end

    local studio_mac = make_env({ wide_gamut = stack.wide_gamut, builtin_10bit = stack.builtin_10bit })
    studio_mac.set_monitors({ hdmi, dell })
    studio_mac.load_config()
    assert(studio_mac.effective_vrr(hdmi) == 0, stack.name .. " desktop Mac hdmi vrr = 0")
    assert(studio_mac.effective_vrr(dell) == 0, stack.name .. " desktop Mac dell vrr = 0")
  end

  -- 3c. User overrides in ~/.config/hypr/monitors.lua (port, desc:, catch-all "", disabled)
  for _, cold in ipairs({ true, false }) do
    -- Port override vrr = 0 survives monitor-settings scale update
    local env = make_env({ wide_gamut = stack.wide_gamut, builtin_10bit = stack.builtin_10bit })
    if not cold then env.set_monitors({ edp, dell }) end
    env.load_config(
      function() hl.monitor({ output = "eDP-1", vrr = 0 }) end,
      nil,
      function() hl.monitor({ output = "eDP-1", scale = 2 }) end
    )
    if cold then env.connect(edp); env.connect(dell) end
    assert(env.effective_vrr(edp) == 0, stack.name .. " user port vrr = 0 wins")
    assert(env.effective_rule(edp).scale == 2)

    -- desc: override vrr = 2 survives port scale update
    local env_desc = make_env({ wide_gamut = stack.wide_gamut, builtin_10bit = stack.builtin_10bit })
    if not cold then env_desc.set_monitors({ edp, dell }) end
    env_desc.load_config(
      function() hl.monitor({ output = "desc:Apple Computer Inc Color LCD", vrr = 2 }) end,
      nil,
      function() hl.monitor({ output = "eDP-1", scale = 1.6 }) end
    )
    if cold then env_desc.connect(edp); env_desc.connect(dell) end
    assert(env_desc.effective_vrr(edp) == 2, stack.name .. " user desc vrr = 2 wins")
    assert(env_desc.effective_vrr(dell) == 0)

    -- Catch-all "" override vrr = 0 wins on eDP-1
    local env_all = make_env({ wide_gamut = stack.wide_gamut, builtin_10bit = stack.builtin_10bit })
    if not cold then env_all.set_monitors({ edp, dell }) end
    env_all.load_config(function()
      hl.monitor({ output = "", mode = "preferred", position = "auto", scale = 1.5, vrr = 0 })
    end)
    if cold then env_all.connect(edp); env_all.connect(dell) end
    assert(env_all.effective_vrr(edp) == 0, stack.name .. " user catch-all vrr = 0 wins")
    assert(env_all.effective_rule(edp).scale == 1.5)

    -- Catch-all "" scale without vrr keeps eDP-1 at vrr = 1 and external at 0
    local env_scale = make_env({ wide_gamut = stack.wide_gamut, builtin_10bit = stack.builtin_10bit })
    if not cold then env_scale.set_monitors({ edp, dell }) end
    env_scale.load_config(function()
      hl.monitor({ output = "", mode = "preferred", position = "auto", scale = 1.6 })
    end)
    if cold then env_scale.connect(edp); env_scale.connect(dell) end
    assert(env_scale.effective_vrr(edp) == 1, stack.name .. " catch-all scale keeps eDP vrr = 1")
    assert(env_scale.effective_rule(edp).scale == 1.6)
    assert(env_scale.effective_vrr(dell) == 0, stack.name .. " catch-all scale keeps external vrr = 0")

    -- User global hl.config({ misc = { vrr = 2 } }) in looknfeel.lua overrides default eDP VRR
    local env_misc = make_env({ wide_gamut = stack.wide_gamut, builtin_10bit = stack.builtin_10bit })
    if not cold then env_misc.set_monitors({ edp, dell }) end
    env_misc.load_config(
      function() hl.monitor({ output = "eDP-1", scale = 2 }) end,
      function() hl.config({ misc = { vrr = 2 } }) end
    )
    if cold then env_misc.connect(edp); env_misc.connect(dell) end
    assert(env_misc.effective_vrr(edp) == 2, stack.name .. " user misc.vrr = 2 governs eDP")
    assert(env_misc.effective_vrr(dell) == 2, stack.name .. " user misc.vrr = 2 governs dell")
    assert(env_misc.effective_rule(edp).scale == 2)

    -- User global misc.vrr = 0 turns VRR off on eDP-1, while explicit per-monitor DP-1 vrr = 2 survives
    local env_misc0 = make_env({ wide_gamut = stack.wide_gamut, builtin_10bit = stack.builtin_10bit })
    if not cold then env_misc0.set_monitors({ edp, dell }) end
    env_misc0.load_config(
      function() hl.monitor({ output = "DP-1", vrr = 2 }) end,
      function() hl.config({ ["misc.vrr"] = 0 }) end
    )
    if cold then env_misc0.connect(edp); env_misc0.connect(dell) end
    assert(env_misc0.effective_vrr(edp) == 0, stack.name .. " flat misc.vrr = 0 turns eDP VRR off")
    assert(env_misc0.effective_vrr(dell) == 2, stack.name .. " explicit DP-1 vrr = 2 survives misc.vrr = 0")
  end

  -- 3d. Disabled internal display stays disabled even after misc.vrr override
  do
    local env = make_env({ wide_gamut = stack.wide_gamut, builtin_10bit = stack.builtin_10bit })
    env.set_monitors({ edp, dell })
    env.load_config(
      function() hl.monitor({ output = "eDP-1", disabled = true }) end,
      function() hl.config({ misc = { vrr = 2 } }) end
    )
    assert(env.effective_rule(edp).disabled == true, stack.name .. " disabled eDP stays disabled")
  end

  -- 3e. Broad desc:Apple rule reverts default vrr when an external Apple display connects
  do
    local env = make_env({ wide_gamut = stack.wide_gamut, builtin_10bit = stack.builtin_10bit })
    env.set_monitors({ edp })
    env.load_config(function()
      hl.monitor({ output = "desc:Apple", scale = 2 })
    end)
    assert(env.effective_vrr(edp) == 1)
    env.connect(studio)
    assert(env.effective_vrr(studio) == 0, stack.name .. " broad desc does not force external VRR")
  end

  -- 3f. User desc: rules with 0, 1, 2, and 3 trailing spaces do not collide with
  --     wide-gamut / builtin-10bit / apple-power internal copies.
  for spaces = 0, 3 do
    local suffix = string.rep(" ", spaces)
    local selector = "desc:Apple Computer Inc Color LCD" .. suffix

    -- Explicit vrr = 2 survives catch-all update and port scale update.
    local env_vrr = make_env({ wide_gamut = stack.wide_gamut, builtin_10bit = stack.builtin_10bit })
    env_vrr.set_monitors({ edp, dell })
    env_vrr.load_config(
      function()
        hl.monitor({ output = selector, vrr = 2 })
        hl.monitor({ output = "", mode = "preferred", position = "auto", scale = 1.5 })
      end,
      nil,
      function() hl.monitor({ output = "eDP-1", scale = 2 }) end
    )
    assert(
      env_vrr.effective_vrr(edp) == 2,
      stack.name .. " desc trailing spaces=" .. spaces .. " explicit vrr = 2 wins"
    )
    assert(env_vrr.effective_rule(edp).scale == 2)
    assert(env_vrr.effective_vrr(dell) == 0)

    -- Scale-only user desc: rule preserves built-in eDP vrr = 1 and stacked cm/bitdepth.
    local env_scale = make_env({ wide_gamut = stack.wide_gamut, builtin_10bit = stack.builtin_10bit })
    env_scale.set_monitors({ edp, dell })
    env_scale.load_config(function()
      hl.monitor({ output = selector, scale = 1.75 })
    end)
    assert(
      env_scale.effective_vrr(edp) == 1,
      stack.name .. " desc trailing spaces=" .. spaces .. " keeps eDP vrr = 1"
    )
    assert(env_scale.effective_rule(edp).scale == 1.75)
    if stack.wide_gamut then
      assert(env_scale.effective_rule(edp).cm == "edid")
    end
    if stack.builtin_10bit then
      assert(env_scale.effective_rule(edp).bitdepth == 10)
    end
  end

  -- 3g. Invalid misc.vrr values must not disable built-in eDP VRR, while
  --     accepted string/int values (0..3, off/on/fullscreen/fullscreen_game) do.
  for _, bad in ipairs({ "not-an-int", "", -1, 4, true, false }) do
    local env_nested = make_env({ wide_gamut = stack.wide_gamut, builtin_10bit = stack.builtin_10bit })
    env_nested.set_monitors({ edp, dell })
    env_nested.load_config(
      nil,
      function() hl.config({ misc = { vrr = bad } }) end
    )
    assert(
      env_nested.effective_vrr(edp) == 1 and env_nested.effective_rule(edp).vrr == 1,
      stack.name .. " invalid nested misc.vrr=" .. tostring(bad) .. " keeps eDP vrr = 1"
    )

    local env_flat = make_env({ wide_gamut = stack.wide_gamut, builtin_10bit = stack.builtin_10bit })
    env_flat.set_monitors({ edp, dell })
    env_flat.load_config(
      nil,
      function() hl.config({ ["misc.vrr"] = bad }) end
    )
    assert(
      env_flat.effective_vrr(edp) == 1 and env_flat.effective_rule(edp).vrr == 1,
      stack.name .. " invalid flat misc.vrr=" .. tostring(bad) .. " keeps eDP vrr = 1"
    )
  end

  for _, valid_val in ipairs({ 0, 1, 2, 3, "off", "on", "fullscreen", "fullscreen_game" }) do
    local env_ok = make_env({ wide_gamut = stack.wide_gamut, builtin_10bit = stack.builtin_10bit })
    env_ok.set_monitors({ edp, dell })
    env_ok.load_config(
      nil,
      function() hl.config({ misc = { vrr = valid_val } }) end
    )
    assert(
      env_ok.effective_rule(edp).vrr == nil and env_ok.effective_vrr(edp) == valid_val,
      stack.name .. " valid misc.vrr=" .. tostring(valid_val) .. " overrides eDP default"
    )
  end

  -- 3h. eDP-1 with description = nil fails safe without error on cold startup and reload.
  do
    local edp_nil_desc = { name = "eDP-1", description = nil }

    local env_cold = make_env({ wide_gamut = stack.wide_gamut, builtin_10bit = stack.builtin_10bit })
    env_cold.load_config()
    env_cold.connect(edp_nil_desc)
    env_cold.connect(dell)
    assert(env_cold.effective_vrr(dell) == 0, stack.name .. " nil desc cold dell vrr = 0")

    local env_reload = make_env({ wide_gamut = stack.wide_gamut, builtin_10bit = stack.builtin_10bit })
    env_reload.set_monitors({ edp_nil_desc, dell })
    env_reload.load_config(function()
      hl.monitor({ output = "eDP-1", scale = 2 })
    end)
    assert(env_reload.effective_vrr(edp_nil_desc) == 1, stack.name .. " nil desc port rule eDP vrr = 1")
    assert(env_reload.effective_vrr(dell) == 0, stack.name .. " nil desc reload dell vrr = 0")
  end
end

-- 4. User overrides in ~/.config/hypr/looknfeel.lua win for every power config key,
--    and optional Glassy toggle still applies cleanly when enabled.
do
  local env = make_env({ vfr_mode = "0.55" })
  env.set_monitors({ edp })
  env.load_config(
    nil,
    function()
      hl.config({
        debug = { vfr = false },
        misc = { render_unfocused_fps = 15 },
        render = { direct_scanout = 0 },
        decoration = {
          blur = {
            enabled = true,
            xray = false,
            popups = true,
            input_methods = true,
          },
        },
      })
    end
  )
  local cfg = env.config()
  assert(cfg["debug.vfr"] == false, "user debug.vfr override wins")
  assert(cfg["misc.render_unfocused_fps"] == 15, "user render_unfocused_fps override wins")
  assert(cfg["render.direct_scanout"] == 0, "user direct_scanout override wins")
  assert(cfg["decoration.blur.enabled"] == true, "user blur.enabled override wins")
  assert(cfg["decoration.blur.xray"] == false, "user blur.xray override wins")
  assert(cfg["decoration.blur.popups"] == true, "user blur.popups override wins")
  assert(cfg["decoration.blur.input_methods"] == true, "user blur.input_methods override wins")
end

-- 5. Theme enables blur without overriding xray/popups/input_methods -> power blur
--    flags stay active; Glassy toggle in default/hypr/toggles.lua overrides blur when opted in.
do
  local env = make_env({ vfr_mode = "0.55" })
  env.load_config(
    nil,
    function()
      hl.config({ decoration = { blur = { enabled = true } } })
    end
  )
  local cfg = env.config()
  assert(cfg["decoration.blur.enabled"] == true)
  assert(cfg["decoration.blur.xray"] == true)
  assert(cfg["decoration.blur.popups"] == false)
  assert(cfg["decoration.blur.input_methods"] == false)

  -- Glassy toggle (default/hypr/glass.lua) runs in default/hypr/toggles.lua.
  local env_glass = make_env({ vfr_mode = "0.55" })
  env_glass.load_config(nil, nil, function()
    hl.config({
      decoration = {
        blur = {
          enabled = true,
          xray = false,
          popups = true,
        },
      },
    })
  end)
  local gcfg = env_glass.config()
  assert(gcfg["decoration.blur.enabled"] == true)
  assert(gcfg["decoration.blur.xray"] == false)
  assert(gcfg["decoration.blur.popups"] == true)
  assert(gcfg["decoration.blur.input_methods"] == false)
end
'''


class ApplePowerLuaTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("luac"), "luac unavailable")
    def test_apple_power_lua_syntax(self):
        subprocess.run(["luac", "-p", str(APPLE_POWER_LUA)], check=True)

    def test_prepare_runtime_wires_apple_power_order_and_guards(self):
        prepare_runtime = load_prepare_runtime()
        omarchy_source = (
            'require("default.hypr.helpers")\n'
            'require("default.hypr.wide-gamut")\n'
            'require("default.hypr.monitors")\n'
            'require("default.hypr.envs")\n'
            'require("default.hypr.looknfeel")\n'
            'require("default.hypr.qconsole")\n'
            'require_optional.module("omarchy.current.theme.hyprland")\n'
            'require("default.hypr.software-rendering")\n'
        )
        monitors_source = (
            '-- Omarchy defaults\n'
            'hl.monitor({ output = "", mode = "preferred", position = "auto", scale = "auto" })\n'
            'hl.env("GDK_SCALE", "2")\n'
        )
        with tempfile.TemporaryDirectory() as tmp:
            runtime = Path(tmp)
            hypr_dir = runtime / "default/hypr"
            hypr_dir.mkdir(parents=True)
            omarchy_lua = hypr_dir / "omarchy.lua"
            omarchy_lua.write_text(omarchy_source)
            (hypr_dir / "monitors.lua").write_text(monitors_source)

            prepare_runtime.patch_apple_power(runtime)
            patched = omarchy_lua.read_text()
            self.assertIn(
                'require("default.hypr.looknfeel")\nrequire("default.hypr.apple-power")\n',
                patched,
            )
            self.assertLess(
                patched.index('require("default.hypr.looknfeel")'),
                patched.index('require("default.hypr.apple-power")'),
            )
            self.assertLess(
                patched.index('require("default.hypr.apple-power")'),
                patched.index('require_optional.module("omarchy.current.theme.hyprland")'),
            )
            self.assertEqual(patched.count('require("default.hypr.apple-power")'), 1)

            installed = hypr_dir / "apple-power.lua"
            self.assertEqual(installed.read_bytes(), APPLE_POWER_LUA.read_bytes())

            # Double-patching fails loudly without duplicating the require line.
            with self.assertRaisesRegex(ValueError, "already wired"):
                prepare_runtime.patch_apple_power(runtime)
            self.assertEqual(
                omarchy_lua.read_text().count('require("default.hypr.apple-power")'), 1
            )

        # Missing anchor fails loudly without writing apple-power.lua.
        with tempfile.TemporaryDirectory() as tmp:
            runtime = Path(tmp)
            hypr_dir = runtime / "default/hypr"
            hypr_dir.mkdir(parents=True)
            omarchy_lua = hypr_dir / "omarchy.lua"
            omarchy_lua.write_text('require("default.hypr.monitors")\n')
            (hypr_dir / "monitors.lua").write_text(monitors_source)
            with self.assertRaisesRegex(ValueError, "upstream contract changed"):
                prepare_runtime.patch_apple_power(runtime)
            self.assertFalse((hypr_dir / "apple-power.lua").exists())

        # Drifted or missing upstream monitors.lua catch-all fails loudly and leaves omarchy.lua untouched.
        for drifted in (
            None,
            'hl.monitor({ output = "", mode = "preferred", position = "auto", scale = 2 })\n',
            '-- hl.monitor({ output = "", mode = "preferred", position = "auto", scale = "auto" })\n',
        ):
            with tempfile.TemporaryDirectory() as tmp:
                runtime = Path(tmp)
                hypr_dir = runtime / "default/hypr"
                hypr_dir.mkdir(parents=True)
                omarchy_lua = hypr_dir / "omarchy.lua"
                omarchy_lua.write_text(omarchy_source)
                if drifted is not None:
                    (hypr_dir / "monitors.lua").write_text(drifted)
                with self.assertRaisesRegex(ValueError, "upstream contract changed"):
                    prepare_runtime.patch_apple_power(runtime)
                self.assertEqual(omarchy_lua.read_text(), omarchy_source)
                self.assertFalse((hypr_dir / "apple-power.lua").exists())

        # Pre-existing target raises FileExistsError before mutating omarchy.lua.
        with tempfile.TemporaryDirectory() as tmp:
            runtime = Path(tmp)
            hypr_dir = runtime / "default/hypr"
            hypr_dir.mkdir(parents=True)
            omarchy_lua = hypr_dir / "omarchy.lua"
            omarchy_lua.write_text(omarchy_source)
            (hypr_dir / "monitors.lua").write_text(monitors_source)
            existing_target = hypr_dir / "apple-power.lua"
            existing_target.write_text("-- pre-existing\n")
            with self.assertRaises(FileExistsError):
                prepare_runtime.patch_apple_power(runtime)
            self.assertEqual(omarchy_lua.read_text(), omarchy_source)
            self.assertEqual(existing_target.read_text(), "-- pre-existing\n")

    @unittest.skipUnless(shutil.which("lua"), "Lua interpreter unavailable")
    def test_apple_power_lua_behavior(self):
        subprocess.run(
            ["lua", "-", str(APPLE_POWER_LUA)],
            input=HARNESS,
            text=True,
            check=True,
        )


if __name__ == "__main__":
    unittest.main()
