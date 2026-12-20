-- Loaded with Omarchy's default bindings, before personal overrides.
local function read_line(path)
  local file = io.open(path, "r")
  if not file then return nil end
  local line = file:read("*l")
  file:close()
  return line
end

local saved = read_line((os.getenv("HOME") or "") .. "/.local/state/omarchy/force-click")
if not saved then return end

local code, action = saved:match("^(%d+) (%a+)$")
local params = "/sys/module/hid_magicmouse/parameters/haptic_"
if not code or code ~= read_line(params .. "deep_keycode") or read_line(params .. "press") ~= "Y" then
  return
end

if (tonumber(read_line(params .. "deep_threshold")) or 0) == 0 then return end

-- KEY_INFO or F13..F24. Hyprland's code: uses the XKB offset of 8.
local key = tonumber(code)
if key ~= 358 and (key < 183 or key > 194) then return end
local actions = {
  menu = { menu = "root" },
  apps = { ipc = "omarchy.dock.apps" },
  emoji = { panel = "omarchy.emojis" },
}
if actions[action] then
  o.bind("code:" .. (key + 8), "Force Click", actions[action])
end
