-- On Apple Silicon Macs, default built-in displays (eDP-*) to 10-bit SDR so
-- Hyprland scans out a 10-bit format like GNOME instead of 8-bit. External
-- displays stay on Hyprland's default bit depth unless the user sets one, and
-- any explicit bitdepth in hypr/monitors.lua (by connector, desc:, or "") wins.
-- Color management (cm) stays untouched for wide-gamut.lua and user rules.
--
-- Loaded right after wide-gamut.lua and before monitors.lua so every monitor
-- rule (config load, hypr/monitors.lua, toggles, monitor-settings.lua, and
-- hyprctl eval) passes through it. Compatible with both Omarchy 4.6.1 and
-- 4.6.2 wide-gamut.lua.

local paths = require("default.hypr.paths")

local function starts_with(text, prefix)
  return text:sub(1, #prefix) == prefix
end

-- Hyprland trims whitespace around the description matched by a desc: selector.
local function desc_prefix(output)
  local prefix = output:match("^desc:%s*(.-)%s*$")
  if prefix ~= nil and prefix ~= "" then
    return prefix
  end
end

local function is_builtin_port(name)
  return type(name) == "string" and name:match("^eDP%-") ~= nil
end

-- Keep our per-panel copy of "" distinct from user desc: rules and from
-- wide-gamut.lua's own "desc:" .. description copies without inserting a
-- leading space into user desc: selectors (Omarchy 4.6.1 wide-gamut.lua
-- matches ^desc:(.+)$ without trimming):
--   - wide-gamut.lua 4.6.2 copy:  "desc:" .. desc             (0 trailing)
--   - builtin-10bit copy:         "desc:" .. trimmed .. " "   (1 trailing)
--   - user desc: rule:            unchanged (0 trailing) or +1 space (>=2)
-- Hyprland trims leading and trailing whitespace around desc: when matching,
-- while merging and replacing rules by exact output string.
local function copy_output(description)
  local trimmed = (description or ""):match("^%s*(.-)%s*$")
  if trimmed ~= "" then
    return "desc:" .. trimmed .. " "
  end
end

local function user_output(output)
  if output:match("^desc:.* $") then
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

local function copy(rule, output, bitdepth)
  local sent = {}
  for key, value in pairs(rule) do
    sent[key] = value
  end
  sent.output = output
  if bitdepth ~= nil then
    sent.bitdepth = bitdepth
  end
  return sent
end

local chosen, named, given, copied = {}, {}, {}, {}
local shared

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

-- Resolve the effective bitdepth for an output that carries no explicit
-- bitdepth on the current call:
--   1. Explicit bitdepth chosen for this exact output.
--   2. For a port rule, explicit bitdepth chosen for a matching desc: rule
--      in Hyprland's last-rule-wins order.
--   3. Explicit bitdepth chosen for the catch-all "" rule.
--   4. Built-in Apple display default (10), only for eDP-* ports or a desc:
--      rule that currently matches built-in eDP-* display(s) and no external.
--   5. Otherwise nil (leave external displays untouched).
local function bitdepth_for(output)
  if chosen[output] ~= nil then
    return chosen[output], false
  end

  local matched = monitors_for(output)
  local by_port = not output:match("^desc:")
  if by_port then
    for _, monitor in ipairs(matched) do
      for i = #named, 1, -1 do
        local key = named[i].output
        local depth = chosen[key]
        local prefix = depth ~= nil and desc_prefix(key)
        if prefix and starts_with(monitor.description, prefix) then
          return depth, false
        end
      end
    end
  end

  if chosen[""] ~= nil then
    return chosen[""], false
  end

  if is_builtin_port(output) then
    return 10, true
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
      return 10, true
    end
  end

  return nil, false
end

local function decided(output)
  local depth, is_default = bitdepth_for(output)
  if is_default then
    return "default"
  end
  if depth ~= nil then
    return tostring(depth)
  end
  return "none"
end

o = o or {}
o.monitor_sdr_bitdepth = nil

if o.shell_succeeds(o.shell_quote(paths.omarchy_path .. "/bin/omarchy-hw-aarch64-apple")) then
  local monitor = hl.monitor

  -- Expose the resolved SDR bit depth for a connector before an HDR toggle
  -- applies bitdepth = 10, so turning HDR off or disconnecting restores the
  -- user's own setting or the built-in 10-bit default.
  o.monitor_sdr_bitdepth = function(output)
    if type(output) ~= "string" then
      return 8
    end
    local depth = bitdepth_for(output)
    return depth or 8
  end

  local function apply(rule)
    local output = rule.output
    if rule.bitdepth ~= nil then
      chosen[output] = rule.bitdepth
      given[output] = nil
      return monitor(copy(rule, user_output(output), rule.bitdepth))
    end
    if rule.disabled == true then
      given[output] = nil
      return monitor(copy(rule, user_output(output), nil))
    end
    local depth, is_default = bitdepth_for(output)
    local prev = given[output]
    given[output] = is_default and "default" or (depth ~= nil and tostring(depth) or "none")
    if depth == nil and prev == "default" then
      depth = 8
    end
    return monitor(copy(rule, user_output(output), depth))
  end

  local function send_copy(output)
    copied[output] = true
    local depth = shared.bitdepth
    if depth == nil and shared.disabled ~= true then
      depth = 10
    end
    return monitor(copy(shared, output, depth))
  end

  hl.monitor = function(rule)
    if type(rule) ~= "table" or type(rule.output) ~= "string" then
      return monitor(rule)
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

    shared = shared or {}
    for key, value in pairs(rule) do
      shared[key] = value
    end
    if shared.bitdepth ~= nil then
      chosen[""] = shared.bitdepth
    end
    local result = monitor(copy(shared, "", shared.bitdepth))
    for _, panel in ipairs(panel_outputs()) do
      send_copy(panel)
    end
    for _, earlier in ipairs(named) do
      apply(earlier)
    end
    return result
  end

  hl.on("monitor.added", function(added)
    local name = added and added.name
    local description = added and added.description or ""
    local changed = false
    for _, panel in ipairs(shared and panel_outputs() or {}) do
      if not copied[panel] then
        send_copy(panel)
        changed = true
      end
    end
    for _, rule in ipairs(named) do
      local prefix = desc_prefix(rule.output)
      local matches = rule.output == name or (prefix and starts_with(description, prefix))
      if changed or (matches and rule.bitdepth == nil and rule.disabled ~= true and decided(rule.output) ~= given[rule.output]) then
        changed = true
        apply(rule)
      end
    end
  end)
end
