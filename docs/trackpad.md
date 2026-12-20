# Apple trackpad settings

Open **Setup → Trackpad** or run `omarchy setup trackpad`. The menu appears for a host-controlled Force Touch trackpad with pressure sensing, haptic feedback and a bound actuator. A firmware-controlled trackpad, a mouse or an older kernel without Click Level keeps its existing behavior. The ordinary **Setup → Input** editor still controls tapping, gestures and scrolling.

Run `omarchy setup trackpad status` to see the live settings. The first two controls use terminal sudo and affect all logins. Force Click belongs to your desktop account.

| Control | Command | Effect |
| --- | --- | --- |
| Click Level | `omarchy setup trackpad level light` | Choose `light`, `medium` (default) or `firm`. The driver scales the click waveform and default thresholds. |
| Feedback | `omarchy setup trackpad feedback silent` | Choose `silent` for reduced feedback or `haptic` for normal feedback. |
| Force Click | `omarchy setup trackpad force apps` | Choose `menu`, `apps`, `emoji` or `off` (default). |

**Silent Click still has a release pulse.** The driver requires it. Silent Click suppresses press and deep pulses and sets the release strength to the lowest override. Haptic restores one pulse per press and deep click and the driver's calibrated strength. Custom pulse counts or strength overrides prevent changing this preset. Turning off `haptic_press` would give control back to firmware, which can still click.

**Force Click** uses the separate keyboard reported by the driver. The kernel chooses `haptic_deep_keycode` at probe and exposes it read-only. The menu maps the current key, normally KEY_INFO (358), or F13 through F24 (183 through 194). A disabled deep threshold, keycode zero or missing keyboard leaves the action unavailable. The command never reloads the input driver.

Omarchy stores the selected code and action in `~/.local/state/omarchy/force-click` and reloads an active Hyprland session. The mapping runs with Omarchy's default bindings, before your personal overrides. Hyprland also applies that binding to other keyboards sending the same key. If you disabled default bindings or want your own action, choose Off and add a binding in `~/.config/hypr/bindings.lua`. For KEY_INFO, the XKB code is 358 + 8.

```lua
o.bind("code:366", "Force Click", { menu = "root" })
```

## Persistence and rollback

Only an explicit selection creates a preference. The system command checks the live driver value before replacing the corresponding file in `/var/lib/omarchy-aurora-trackpad/`. The udev rule replays those choices on device add or bind after ALARM enables host clicks. To restore stock behavior, select Medium, Haptic and Off, then remove the `level` and `feedback` files in that directory to stop replay.
