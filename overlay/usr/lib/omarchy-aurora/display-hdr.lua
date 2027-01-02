-- Loaded by one Omarchy toggle per opted-in output. Recheck the exact EDID
-- validated by omarchy-display-hdr on every config load and connector change.
local output, digest = ...
local applied = false
local restore_bitdepth = nil

local function matches(monitor)
  if monitor.name ~= output or monitor.is_mirror or monitor.enabled == false then
    return false
  end
  local hw = monitor.hardware_details
  if hw and (hw.backend ~= "drm" or hw.hdr ~= true or hw.bt2020 ~= true) then
    return false
  end

  if not output:match("^[A-Za-z][A-Za-z0-9_%-]*%-%d+$") then
    return false
  end
  -- Hyprland uses SA_NOCLDWAIT, so close() can report ECHILD on success.
  -- Require the shell's success marker and exactly one matching EDID.
  local hashes = io.popen("/usr/bin/sha256sum /sys/class/drm/card[0-9]*-" .. output .. "/edid 2>/dev/null && echo OK")
  if not hashes then return false end
  local first, complete, extra = hashes:read("l", "l", "l")
  hashes:close()
  return first and complete == "OK" and not extra and first:match("^%x+") == digest
end

local function apply(monitor)
  if not matches(monitor) then return end
  if restore_bitdepth == nil then
    if o and o.monitor_sdr_bitdepth then
      restore_bitdepth = o.monitor_sdr_bitdepth(output)
    else
      restore_bitdepth = output:match("^eDP%-") and 10 or 8
    end
  end
  -- Hyprland merges fields for an existing connector. Omarchy's wide-gamut
  -- wrapper remembers this explicit cm for subsequent panel layout updates.
  hl.monitor({ output = output, bitdepth = 10, cm = "hdr" })
  applied = true
end

for _, monitor in ipairs(hl.get_monitors()) do
  apply(monitor)
end
hl.on("monitor.added", apply)
hl.on("monitor.removed", function(monitor)
  if applied and monitor.name == output then
    applied = false
    -- Drop the live connector rule before a different sink can reuse it,
    -- restoring the user's SDR bit depth or the built-in 10-bit default
    -- until the reload finishes.
    hl.monitor({ output = output, bitdepth = restore_bitdepth or 8, cm = "edid" })
    hl.exec_cmd("hyprctl reload")
  end
end)
