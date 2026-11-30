# Omarchy Aurora

Omarchy on the shared Aurora ALARM hardware stack for Apple Silicon.

This producer pins the same signed ALARM snapshot and hardware sources as the corresponding Aurora ALARM images, adds Omarchy's desktop and the current Aurora fork of Omarchy Mac support, boots with Limine, and retains Aurora's per-install firmware and first-boot encryption/account setup.

`sources.lock.json` records every source revision and the ALARM snapshot. `packages/` builds only the desktop and its integration; kernel, Mesa, aura, U-Boot and device services come from the signed Aurora ALARM repository. `omarchy-mac-boot` and its competing first-boot/encryption stack are not installed.

CI builds and signs the overlay packages, builds the complete image, runs VM checks on a disposable copy and publishes only passing deliveries. VM evidence distinguishes generic virtual hardware from actual Apple firmware/hardware qualification. Device firmware and calibration are never distributed.

Package validation runs the complete `omarchy-mac` unit suite and the runtime integration tests listed in `sources.lock.json`. Those cover the shipped Mac platform package; Aurora's encryption, owner setup, reboot and desktop are qualified through the complete image's VM test.

Development is in progress. Published downloads and exact validation evidence will be linked here once the first complete delivery passes.

Limine starts U-Boot's ESP:/EFI/BOOT/BOOTAA64.EFI and boots one UKI per kernel from ESP:/EFI/Linux, built by limine-mkinitcpio-hook from Aurora's initramfs. Its command line is the one grub-mkconfig would write from `/etc/default/grub` and `/etc/default/grub.d`, so change those. `configure-root` sets Limine up in the target root; on an image whose ESP still carries GRUB, the first boot's hardware setup switches it to Limine. limine-snapper-sync lists Snapper snapshots in the menu. Factory reset stays with the macOS installer.

To rebuild the locked release, run `gh workflow run packages.yml --repo aurora-silicon/omarchy-aurora --ref main`. CI builds and tests the packages, signs an immutable snapshot, deploys the package feed, then builds and VM-tests the image before publishing its signed installer payload.

For an image-only change, run `gh workflow run images.yml --repo aurora-silicon/omarchy-aurora --ref main -f overlay-snapshot=testing-YYYYMMDD.N` with a signed snapshot matching the source lock. A successful image run can also be published explicitly with `publish-payload.yml -f image-run=RUN_ID`; the shared workflow authenticates its artifacts and VM results again.

When updating the ALARM base, keep `sources.json`, the locked snapshot manifest, package versions and provider map aligned with the signed database. The Omarchy inputs follow Omarchy edge and are never edited by hand: `scripts/follow-omarchy-edge.py` reads the versions of omarchy, omarchy-settings and omarchy-mac in edge's package database, resolves them to their release tags, and writes the lock, `sources/omarchy.db` and the PKGBUILD version fields (Aurora's rebuilds keep edge's pkgver with `.1` after its pkgrel, so the `[omarchy-aurora]` feed, which comes before `[omarchy]` in `pacman.conf`, carries the same versions as edge plus Aurora's integration). The hourly `Follow Omarchy edge` workflow runs it and opens a pull request with the package build when edge moves; the package checks warn when the lock is behind edge. If omarchy-pkgs changes a recipe beyond its version, the script stops and the PKGBUILD needs a reviewed edit. No local kernel or desktop compilation is required to install an image.
