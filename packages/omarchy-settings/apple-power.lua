-- Apple Silicon Hyprland power defaults:
--   - Keep variable frame rate (VFR) enabled (debug.vfr on Hyprland 0.55+,
--     falling back to misc.vfr on <= 0.54).
--   - Cap background renderunfocused frames (misc.render_unfocused_fps = 5).
--   - Enable fullscreen direct scanout (render.direct_scanout = 1).
--   - When blur is enabled by a theme or user, avoid popup/IM blur wakeups and
--     enable xray without forcing blur.enabled on. Note that opting into
--     Glassy toggles via default/hypr/toggles.lua (default/hypr/glass.lua)
--     intentionally overrides blur.xray = false and blur.popups = true.
--   - Enable always-on VRR (vrr = 1) on built-in Apple panels (eDP-*) while
--     leaving misc.vrr at Omarchy's default (0) so external HDMI/DP displays
--     are never forced into VRR. Per-panel desc: copies follow Hyprland's
--     last-rule-wins semantics (matching wide-gamut.lua / builtin-10bit.lua)
--     so subsequent user desc: or port rules always take precedence.
--
-- Loaded right after default/hypr/looknfeel.lua and before themes and
-- ~/.config/hypr/{monitors,looknfeel}.lua so user overrides always win.

local paths = require("default.hypr.paths")

local function is_apple_silicon()
  if not (o and type(o.shell_succeeds) == "function" and type(o.shell_quote) == "function") then
    return false
  end
  return o.shell_succeeds(o.shell_quote(paths.omarchy_path .. "/bin/omarchy-hw-aarch64-apple"))
end

if not is_apple_silicon() then
  return
end

local function has_config(key)
  if type(hl.get_config) ~= "function" then
    return false
  end
  local ok, value = pcall(hl.get_config, key)
  return ok and value ~= nil
end

local power_config = {
  misc = {
    render_unfocused_fps = 5,
  },
  render = {
    direct_scanout = 1,
  },
  decoration = {
    blur = {
      xray = true,
      popups = false,
      input_methods = false,
    },
  },
}

if has_config("debug.vfr") then
  power_config.debug = { vfr = true }
else
  power_config.misc.vfr = true
end

hl.config(power_config)

-- Built-in eDP-* VRR default: leave misc.vrr untouched (0) so external displays
-- are not perturbed, and apply per-monitor vrr = 1 to connected eDP-* panels
-- (relying on Hyprland's monitor rule vrr support). Any explicit per-monitor
-- vrr in hypr/monitors.lua (by connector, desc:, or "") or an explicit global
-- misc.vrr override in user config wins.
if type(hl.monitor) ~= "function" or type(hl.get_monitors) ~= "function" or type(hl.on) ~= "function" then
  return
end

local function starts_with(text, prefix)
  return text:sub(1, #prefix) == prefix
end

local function desc_prefix(output)
  local prefix = output:match("^desc:%s*(.-)%s*$")
  if prefix ~= nil and prefix ~= "" then
    return prefix
  end
end

local function is_builtin_port(name)
  return type(name) == "string" and name:match("^eDP%-") ~= nil
end

-- Keep our per-panel copy distinct from wide-gamut.lua ("desc:" .. desc),
-- builtin-10bit.lua ("desc:" .. trimmed .. " "), and user desc: rules:
--   - wide-gamut.lua copy:     0 trailing spaces
--   - builtin-10bit.lua copy:  1 trailing space
--   - apple-power.lua copy:    2 trailing spaces
--   - user desc: rule:         unchanged (0 or 1 trailing) or +1 space (>=3)
-- Hyprland trims whitespace around desc: when matching while merging and
-- replacing rules by exact output string.
local function copy_output(description)
  local trimmed = (description or ""):match("^%s*(.-)%s*$")
  if trimmed ~= "" then
    return "desc:" .. trimmed .. "  "
  end
end

local function user_output(output)
  if output:match("^desc:.*  $") then
    return output .. " "
  end
  return output
end

local function panel_outputs()
  local outputs = {}
  local seen = {}
  for _, monitor in ipairs(hl.get_monitors()) do
    if is_builtin_port(monitor.name) then
      local out = copy_output(monitor.description)
      if out and not seen[out] then
        seen[out] = true
        outputs[#outputs + 1] = out
      end
    end
  end
  return outputs
end

local function copy_rule(rule, output, vrr)
  local sent = {}
  for key, value in pairs(rule) do
    sent[key] = value
  end
  sent.output = output
  if vrr ~= nil then
    sent.vrr = vrr
  end
  return sent
end

local chosen, named, given, copied = {}, {}, {}, {}
-- default/hypr/monitors.lua runs before apple-power.lua with these catch-all fields.
local shared = { output = "", mode = "preferred", position = "auto", scale = "auto" }
local user_misc_vrr = false

local function monitors_for(output)
  local prefix = desc_prefix(output)
  local found = {}
  for _, monitor in ipairs(hl.get_monitors()) do
    local description = monitor.description or ""
    if monitor.name == output or (prefix and starts_with(description, prefix)) then
      found[#found + 1] = { name = monitor.name or "", description = description }
    end
  end
  return found
end

-- Resolve effective per-monitor vrr for a rule that omits vrr:
--   1. Explicit vrr chosen for this exact output.
--   2. For a port rule, explicit vrr chosen for a matching desc: rule
--      in Hyprland's last-rule-wins order.
--   3. Explicit vrr chosen for the catch-all "" rule.
--   4. If the user explicitly set global misc.vrr via hl.config after
--      apple-power.lua loaded, leave per-monitor vrr unset so misc.vrr wins.
--   5. Built-in Apple panel default (1), only for eDP-* ports or a desc:
--      rule matching only built-in eDP-* display(s).
--   6. Otherwise nil (external displays inherit misc.vrr).
local function vrr_for(output)
  if chosen[output] ~= nil then
    return chosen[output], false
  end

  local matched = monitors_for(output)
  local by_port = not output:match("^desc:")
  if by_port then
    for _, monitor in ipairs(matched) do
      for i = #named, 1, -1 do
        local key = named[i].output
        local vrr = chosen[key]
        local prefix = vrr ~= nil and desc_prefix(key)
        if prefix and starts_with(monitor.description, prefix) then
          return vrr, false
        end
      end
    end
  end

  if chosen[""] ~= nil then
    return chosen[""], false
  end

  if user_misc_vrr then
    return nil, false
  end

  if is_builtin_port(output) then
    return 1, true
  end

  if desc_prefix(output) and #matched > 0 then
    local all_builtin = true
    for _, monitor in ipairs(matched) do
      if not is_builtin_port(monitor.name) then
        all_builtin = false
        break
      end
    end
    if all_builtin then
      return 1, true
    end
  end

  return nil, false
end

local function decided(output)
  local vrr, is_default = vrr_for(output)
  if is_default then
    return "default"
  end
  if vrr ~= nil then
    return tostring(vrr)
  end
  return "none"
end

local prev_monitor = hl.monitor

local function apply(rule)
  local output = rule.output
  if rule.vrr ~= nil then
    chosen[output] = rule.vrr
    given[output] = nil
    return prev_monitor(copy_rule(rule, user_output(output), rule.vrr))
  end
  if rule.disabled == true then
    local prev = given[output]
    given[output] = nil
    return prev_monitor(copy_rule(rule, user_output(output), prev == "default" and -1 or nil))
  end
  local vrr, is_default = vrr_for(output)
  local prev = given[output]
  given[output] = is_default and "default" or (vrr ~= nil and tostring(vrr) or "none")
  if vrr == nil and prev == "default" then
    vrr = -1
  end
  return prev_monitor(copy_rule(rule, user_output(output), vrr))
end

local function send_copy(output)
  local prev = copied[output]
  local vrr = shared.vrr
  local is_default = false
  if vrr == nil and shared.disabled ~= true and not user_misc_vrr then
    vrr = 1
    is_default = true
  end
  copied[output] = is_default and "default" or (vrr ~= nil and tostring(vrr) or "none")
  if vrr == nil and prev == "default" then
    vrr = -1
  end
  return prev_monitor(copy_rule(shared, output, vrr))
end

-- On config reload, built-in eDP-* panels are already connected.
for _, panel in ipairs(panel_outputs()) do
  send_copy(panel)
end

hl.monitor = function(rule)
  if type(rule) ~= "table" or type(rule.output) ~= "string" then
    return prev_monitor(rule)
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
    for key, value in pairs(rule) do
      entry[key] = value
    end
    named[#named + 1] = entry
    return apply(entry)
  end

  for key, value in pairs(rule) do
    shared[key] = value
  end
  if shared.vrr ~= nil then
    chosen[""] = shared.vrr
  end
  local result = prev_monitor(copy_rule(shared, "", shared.vrr))
  for _, panel in ipairs(panel_outputs()) do
    send_copy(panel)
  end
  for _, earlier in ipairs(named) do
    apply(earlier)
  end
  return result
end

local valid_misc_vrr = {
  [0] = true,
  [1] = true,
  [2] = true,
  [3] = true,
  off = true,
  on = true,
  fullscreen = true,
  fullscreen_game = true,
}

local function has_valid_misc_vrr(tbl)
  if type(tbl) ~= "table" then
    return false
  end
  if type(tbl.misc) == "table" and valid_misc_vrr[tbl.misc.vrr] then
    return true
  end
  return valid_misc_vrr[tbl["misc.vrr"]] == true
end

local prev_config = hl.config
hl.config = function(tbl)
  local result = prev_config(tbl)
  if has_valid_misc_vrr(tbl) then
    if not user_misc_vrr then
      user_misc_vrr = true
      local changed = false
      for _, panel in ipairs(panel_outputs()) do
        if copied[panel] == "default" then
          send_copy(panel)
          changed = true
        end
      end
      for _, rule in ipairs(named) do
        if changed or (rule.vrr == nil and rule.disabled ~= true and given[rule.output] == "default") then
          changed = true
          apply(rule)
        end
      end
    end
  end
  return result
end

hl.on("monitor.added", function(added)
  local name = added and added.name
  local description = added and added.description or ""
  local changed = false
  for _, panel in ipairs(panel_outputs()) do
    if not copied[panel] and not user_misc_vrr and shared.vrr == nil and shared.disabled ~= true then
      send_copy(panel)
      changed = true
    end
  end
  for _, rule in ipairs(named) do
    local prefix = desc_prefix(rule.output)
    local matches = rule.output == name or (prefix and starts_with(description, prefix))
    if changed or (matches and rule.vrr == nil and rule.disabled ~= true and decided(rule.output) ~= given[rule.output]) then
      changed = true
      apply(rule)
    end
  end
end)
