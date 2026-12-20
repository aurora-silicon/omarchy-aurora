# HDR on one display

Run `omarchy display hdr` in your Omarchy session. Each row shows the connector,
whether PQ is available, the active Hyprland color preset and the scanout
format. Use the exact connector from the first column.

```sh
omarchy display hdr on DP-1
omarchy display hdr
omarchy display hdr off DP-1
```

A successful switch shows `hdr` with `XRGB2101010` or `XBGR2101010`. If
Hyprland rejects the switch, falls back to 8 bits or changes the layout, the
command removes its toggle and reloads the original configuration. For a
custom layout inherited from a wildcard or description, save the layout in
the monitor panel or use an explicit connector rule before trying again.

The same commands work for an internal display such as `eDP-1`. The display
must advertise both PQ and BT.2020 RGB in its CTA EDID. Missing, ambiguous
or malformed EDID, a mirrored output or a negative Hyprland capability
report leaves HDR unavailable. A 10-bit SDR mode alone is insufficient.

Omarchy loads a toggle for each selected connector on login and reload.
It also checks the EDID fingerprint on hotplug, so a replacement display
needs its own opt-in. Moving the display to another connector requires a
new opt-in there. You can turn off the old connector while it is unplugged.
Turning HDR off restores Omarchy and user rules, including any custom SDR
color settings. The command leaves global fullscreen behavior, SDR brightness
and saturation, screenshot tools and user configuration files alone.

## Recovery and verification

If the session is unusable, remove only the affected toggle from a text
console and log in again. For DP-1, run

```sh
rm -f "${XDG_STATE_HOME:-$HOME/.local/state}/omarchy/toggles/hypr/aurora-hdr-DP-1.lua"
```

To verify a mixed setup, record both outputs' presets, formats and layout
before enabling HDR. Check that only the chosen display changes, including
after `hyprctl reload` and a new login. Check an SDR screenshot on both
outputs and compare with the original after switching off. Swap in an SDR
display on the same port and confirm it stays SDR. Hyprland's reported
format and preset cannot verify the physical signal or capture colors.
