# Add Omarchy to a running Aurora ALARM system

This walkthrough covers an existing owner on minimal Aurora ALARM testing
with Aurora first boot complete and GRUB still active. It follows the
[J614s installation report](https://github.com/aurora-silicon/omarchy-aurora/issues/18).
The report used a release candidate. The steps below incorporate the 4.6.0
package changes and still need a full live run.

Use a local console with a working recovery path. Back up the system,
including your home, `/etc/pacman.conf`, the ESP and your network profiles.
Record `systemctl get-default` and `pacman -Q`. Stop if another display
manager owns the login screen. Use a trusted checkout of this repository
matching the signed overlay release. Run the commands from its root in Bash.

## Add the packages

Compare `/etc/pacman.conf` with the [testing configuration](../overlay/usr/share/omarchy-aurora/pacman/pacman-edge.conf).
Keep `[aurora]` first. Copy the complete `[omarchy-aurora]` and `[omarchy]`
sections in that order immediately before `[asahi-alarm]`. Keep all signature
checks. Aurora ALARM already supplies trust for the overlay. Verify the
Omarchy key fingerprint against a trusted Omarchy source and the
`omarchy.signing_fingerprint` in [the release lock](../sources.lock.json)
before trusting the key.

```bash
fingerprint=$(python3 -c 'import json; print(json.load(open("sources.lock.json"))["omarchy"]["signing_fingerprint"])')
echo "$fingerprint"
gpg --show-keys --fingerprint keys/omarchy.asc
```

After verification, run each command separately and stop on any failure.
Check the proposed changes before accepting. Stop on a request to remove
Aurora hardware support or to replace the boot stack.

```bash
sudo pacman-key --add keys/omarchy.asc
sudo pacman-key --lsign-key "${fingerprint:?verify the signing key first}"
sudo pacman -Syu --needed omarchy/maplemono-nf-cn-basic
sudo pacman -S --needed omarchy-aurora/omarchy-settings
sudo pacman -S --needed omarchy-aurora/omarchy omarchy-aurora/omarchy-mac \
    omarchy-aurora/omarchy-aurora omarchy/maplemono-nf-cn-basic
```

Selecting `omarchy/maplemono-nf-cn-basic` during `-Syu` pins it as the
`ttf-font` provider before `omarchy/tiny-dfr` replaces `asahi-alarm/tiny-dfr`,
avoiding a default install of conflicting `maplemono-nf-cn` and also satisfying
sway's `ttf-font` dependency.
Preview the desktop as the owner. The selector checks the installed overlay
lock and uses the image builder's provider mapping. Pacman checks your
current repositories. A matching lock alone cannot guarantee that the
rolling feeds still resolve.

```bash
unset packages
desktop=$(python3 scripts/select-desktop-packages.py --live) &&
    mapfile -t packages <<< "$desktop" &&
    pacman -Sp --needed -- "${packages[@]}"
```

Continue only after a successful preview in this shell. The selector maps
Omarchy's `vi` to `ex-vi-compat`, which replaces it in Arch, so the preview
keeps the compatibility package. Use the same package list for the transaction.

```bash
(( ${#packages[@]} )) && sudo pacman -S --needed -- "${packages[@]}"
```

## Set up the existing owner

Run as the intended non-root owner. The setup command applies system and
hardware settings and can replace `/etc/pacman.conf`. Compare it with your
backup afterwards and reconcile local options. The image builder defers
provisioning because its owner does not exist yet. Leave `scripts/prepare-root`,
`/var/lib/omarchy/image/target` and `/var/lib/omarchy-aurora/building` out
of this installation.

```bash
sudo omarchy-apply-system --install-user "$(id -un)" --first-install
systemctl is-enabled greetd.service
systemctl get-default
```

If greetd is enabled and the default is still `multi-user.target`, run
`sudo systemctl set-default graphical.target` to select graphical login for
the next boot. The image builder sets this explicitly. Check any saved
NetworkManager interface names before restarting, since iwd can change
the interface name.

Greetd requires `omarchy-aurora-owners.service`. On first provisioning it
copies missing skeleton entries for eligible accounts. Existing files win.
If the owner's account cannot be prepared, the login screen does not start. The
failure of another account, or a step of it that takes over two minutes, is only
logged and tried again at the next boot.
If Hyprland starts with a generic configuration, compare
`~/.config/hypr/hyprland.lua` with `/etc/skel/.config/hypr/hyprland.lua`
and merge your changes by hand. Avoid bulk overwrites and
`omarchy-reinstall-configs`.

After login check `systemctl --failed`, `systemctl status greetd` and
`journalctl -b -u omarchy-aurora-owners -u aurora-speaker-upgrade`.
Speaker protection can intentionally keep playback silent. Leave protection
in place. Boot takeover is separate and optional. Keep the current loader
throughout this procedure.
