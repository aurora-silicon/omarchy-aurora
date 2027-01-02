import importlib.util
import json
from pathlib import Path
import re
import shutil
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


def module(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / 'scripts' / (name + '.py'))
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result


class Contracts(unittest.TestCase):
    def test_pinned_inputs_are_complete_and_immutable(self):
        lock = json.loads((ROOT / 'sources.lock.json').read_text())
        self.assertEqual(lock['profile'], 'omarchy-hyprland')
        for name in ('alarm', 'omarchy', 'omarchy_mac', 'recipes'):
            self.assertRegex(lock[name]['commit'], r'^[0-9a-f]{40}$')
        # The versions are edge's (scripts/follow-omarchy-edge.py), never typed in:
        # every place that records them agrees with the lock.
        import re
        def field(path, name):
            return re.search(rf"^{name}=['\"]?([^'\"\n]+)", (ROOT / path).read_text(), re.MULTILINE).group(1)
        for name in ('omarchy', 'omarchy-settings'):
            self.assertEqual(field(f'packages/{name}/PKGBUILD', '_commit'), lock['omarchy']['commit'])
            self.assertEqual(field(f'packages/{name}/PKGBUILD', '_tag'), lock['omarchy']['tag'])
            self.assertEqual(field(f'packages/{name}/PKGBUILD', 'pkgver'), lock['omarchy']['version'])
            self.assertRegex(field(f'packages/{name}/PKGBUILD', 'pkgrel'), r'^[0-9]+\.1$')
        self.assertEqual(field('packages/omarchy-aurora/PKGBUILD', 'pkgver'), lock['version'])
        self.assertEqual(lock['version'], lock['omarchy']['version'])
        mac = (ROOT / 'packages/omarchy-mac/PKGBUILD').read_text()
        self.assertEqual(field('packages/omarchy-mac/PKGBUILD', 'pkgver'), lock['omarchy_mac']['version'])
        self.assertIn(f"'{lock['omarchy_mac']['commit']}' > \"$pkgdir/usr/share/omarchy-mac/source-revision\"", mac)
        import hashlib
        self.assertEqual(hashlib.sha256((ROOT / 'sources/omarchy.db').read_bytes()).hexdigest(),
                         lock['omarchy']['package_database_sha256'])
        self.assertEqual(hashlib.sha256((ROOT / 'sources/alarm-manifest.json').read_bytes()).hexdigest(),
                         lock['alarm']['manifest_sha256'])
        self.assertEqual(hashlib.sha256((ROOT / 'sources/alarm-package-versions.json').read_bytes()).hexdigest(),
                         lock['alarm']['package_versions_sha256'])

    def test_omarchy_requires_uboot_with_mtp_live_handoff(self):
        pkgbuild = (ROOT / 'packages/omarchy-aurora/PKGBUILD').read_text()
        self.assertIn("'uboot-aurora>=2026.07.aurora15'", pkgbuild)
        versions = json.loads((ROOT / 'sources/alarm-package-versions.json').read_text())
        uboot = versions['uboot-aurora']
        import re
        match = re.match(r"^(\d+)\.(\d+)\.aurora(\d+)(?:-|$)", uboot)
        self.assertIsNotNone(match, f"unexpected uboot-aurora version: {uboot}")
        self.assertGreaterEqual(tuple(int(g) for g in match.groups()), (2026, 7, 15))

    def test_hardware_aliases_never_resolve_to_the_older_omarchy_stack(self):
        selected, excluded = module('select-desktop-packages').targets(
            ['m1n1-aurora', 'linux-asahi', 'vulkan-asahi', 'libva-v4l2_request-avd',
             'omarchy-mac-boot', 'omarchy-first-boot', 'foot', 'nvim', 'dotnet-runtime',
             'omarchy-power-profiles-daemon', 'vi'],
            {'aura', 'linux-aurora', 'vulkan-aurora', 'libva-v4l2-request-avd', 'power-profiles-daemon'})
        self.assertEqual(selected, ['aurora/aura', 'aurora/linux-aurora', 'aurora/vulkan-aurora',
                                    'aurora/libva-v4l2-request-avd', 'omarchy-aurora/omarchy-aurora',
                                    'foot', 'neovim', 'dotnet-runtime-bin', 'aurora/power-profiles-daemon',
                                    'ex-vi-compat'])
        self.assertEqual(excluded, ['omarchy-first-boot'])

    def test_ffmpeg_comes_from_the_repository_that_provides_its_libplacebo_abi(self):
        selected, excluded = module('select-desktop-packages').targets(
            ['mpv', 'ffmpeg', 'ffmpeg'], set())
        self.assertEqual(selected, ['mpv', 'extra/ffmpeg'])
        self.assertEqual(excluded, [])

    def test_changed_or_removed_hardware_is_a_hard_failure(self):
        check = module('check-hardware-versions').check
        check({'mesa': '30', 'foot': '1'}, {'mesa': '30', 'foot': '2'}, {'mesa'})
        for after in ({'mesa': '31'}, {}):
            with self.assertRaisesRegex(ValueError, 'hardware package set changed'):
                check({'mesa': '30'}, after, {'mesa'})

    def test_signed_alarm_providers_keep_generic_hardware_requests_on_aurora(self):
        data = json.loads((ROOT / 'sources/alarm-providers.json').read_text())
        lock = json.loads((ROOT / 'sources.lock.json').read_text())
        self.assertEqual(data['database_sha256'], lock['alarm']['package_database_sha256'])
        hardware = {p['name'] for p in json.loads((ROOT / 'sources/alarm-manifest.json').read_text())['packages']}
        selected, excluded = module('select-desktop-packages').targets(
            ['alsa-utils', 'alsa-ucm-conf-asahi', 'libfprint', 'networkmanager'],
            hardware, data['providers'])
        self.assertEqual(selected, ['aurora/alsa-utils-aurora', 'aurora/alsa-ucm-conf-aurora',
                                    'aurora/libfprint-aurora', 'aurora/networkmanager-aurora'])
        self.assertEqual(excluded, [])

    def test_hardware_must_match_the_exact_signed_snapshot_even_without_a_desktop_change(self):
        check = module('check-hardware-versions').check
        check({'mesa': '30'}, {'mesa': '30'}, {'mesa'}, {'mesa': '30'})
        with self.assertRaisesRegex(ValueError, 'differs from the signed snapshot'):
            check({'mesa': '31'}, {'mesa': '31'}, {'mesa'}, {'mesa': '30'})

    def test_compatibility_evidence_covers_the_exact_shipped_platform_and_runtime(self):
        import hashlib
        lock = (ROOT / 'sources.lock.json').read_bytes()
        data = json.loads(lock)
        evidence = {'mac_unit_suite': True, 'mac_integration_suite': True,
                    'integration_scope': 'omarchy-mac',
                    'runtime_tests': data['validation']['mac_runtime_tests'],
                    'sources_lock_sha256': hashlib.sha256(lock).hexdigest(),
                    'mac_source': data['omarchy_mac']['commit'], 'runtime_source': data['omarchy']['commit']}
        verify = module('compatibility').verify
        verify(evidence, lock)
        for key in evidence:
            with self.subTest(field=key), self.assertRaises(ValueError):
                verify(dict(evidence, **{key: None}), lock)
        # package_lock_sha256 allows reusing signed Omarchy packages across ALARM-pin-only bumps,
        # while still rejecting any change outside `alarm`.
        compat = module('compatibility')
        evidence_v2 = dict(evidence, package_lock_sha256=compat.package_lock_sha256(lock))
        verify(evidence_v2, lock)
        alarm_bumped = json.loads(lock)
        alarm_bumped['alarm']['snapshot'] = 'testing-20261220.9'
        alarm_bumped['alarm']['commit'] = 'f' * 40
        verify(evidence_v2, json.dumps(alarm_bumped).encode())
        # Legacy evidence without package_lock_sha256 still requires exact sources.lock.json match.
        with self.assertRaises(ValueError):
            verify(evidence, json.dumps(alarm_bumped).encode())
        # Any non-ALARM change in sources.lock.json must fail even with package_lock_sha256.
        for field, mutated in (
            ('version', {**json.loads(lock), 'version': f"{data['version']}.mutated"}),
            ('recipes', {**json.loads(lock), 'recipes': {'repository': 'omacom/omarchy-pkgs', 'commit': '0' * 40}}),
            ('omarchy', {**json.loads(lock), 'omarchy': {**data['omarchy'], 'package_database_sha256': '0' * 64}}),
        ):
            with self.subTest(mutated=field), self.assertRaises(ValueError):
                verify(evidence_v2, json.dumps(mutated).encode())
        with self.assertRaises(ValueError):
            verify(dict(evidence_v2, sources_lock_sha256=None), lock)
        with self.assertRaises(ValueError):
            verify(dict(evidence_v2, package_lock_sha256=None), lock)

    def test_producer_extension_refuses_upstream_contract_drift(self):
        extend = module('prepare-base').extend
        source = ('size=6G\nchroot "$mountroot" userdel -r alarm\n'
                  'if [[ $profile == arch-kde ]]; then\nfi\n'
                  'if [[ $profile == arch-kde ]]; then\nfi\n'
                  'chroot "$mountroot" mkinitcpio -P\n'
                  'if ! bash "$root/out/finalizer/$revision/images/finalize-image" "$image" "$profile" "$root/out/$profile-installer"; then\nfi\n'
                  'python3 "$root/scripts/check-basics.py" --profile "${profile#arch-}" --esp "$root/out/$profile-installer/esp" \\\n'
                  '  --boot-image "$root/out/$profile-installer/boot.img" --boot-uuid "$boot_uuid" --efi-uuid "$efi_uuid" \\\n'
                  '  --root-uuid "$root_uuid"\n'
                  'tar --sparse -C "$root/out/$profile-installer" -cf - . | zstd -T4 -3 -o "$root/out/$profile-filesystems.tar.zst"\n'
                  'sha256sum "$root/out/$profile-filesystems.tar.zst" > "$root/out/$profile-filesystems.tar.zst.sha256"\n')
        result = extend(source)
        self.assertIn('size=32G', result)
        self.assertEqual(result.count('/src/scripts/prepare-root'), 1)
        self.assertEqual(result.count('/src/scripts/configure-root'), 1)
        self.assertIn('chroot "$mountroot" /usr/bin/mkinitcpio -P', result)
        # The fetched finalizer is extended before it runs.
        self.assertIn('python3 /src/scripts/extend-finalizer.py "$root/out/finalizer/$revision/images/finalize-image"\n'
                      'if ! bash "$root/out/finalizer/$revision/images/finalize-image"', result)
        # Omarchy's Limine owns the installer ESP: its UKI menu and the UKI's own
        # initramfs are checked against the finalized layout, not ALARM's menu.
        self.assertNotIn('check-basics.py', result)
        self.assertIn('python3 /src/scripts/check-esp.py "$root/out/$profile-installer/esp" --root-uuid "$root_uuid" \\\n'
                      '  --image-layout "$root/out/$profile-installer/image-layout" --initrd-listing /src/out/uki-initrd.txt\n'
                      'mount -o ro,loop,subvol=root "$root/out/$profile-installer/root.img" "$mountroot"\n'
                      'python3 /src/scripts/check-keys.py "$mountroot"\n'
                      'umount "$mountroot"\n'
                      'python3 /src/scripts/finalize-bundle.py "$root/out/$profile-installer"\n'
                      'archive_sha256=$(\n'
                      '  python3 /src/scripts/finalize-bundle.py --tar-stream "$root/out/$profile-installer" \\\n'
                      '    | zstd -T4 -3 \\\n'
                      '    | tee "$root/out/$profile-filesystems.tar.zst" \\\n'
                      '    | sha256sum\n'
                      ')\n'
                      'archive_sha256=${archive_sha256%% *}\n'
                      '[[ $archive_sha256 =~ ^[0-9a-f]{64}$ ]]\n'
                      'printf \'%s  %s\\n\' "$archive_sha256" "$root/out/$profile-filesystems.tar.zst" > "$root/out/$profile-filesystems.tar.zst.sha256"\n', result)
        self.assertNotIn('sha256sum "$root/out/$profile-filesystems.tar.zst"', result)
        with self.assertRaises(ValueError):
            extend(source.replace('--esp "$root/out/$profile-installer/esp"', '--esp "$root/esp"'))
        with self.assertRaises(ValueError):
            extend(source.replace('size=6G', 'size=8G'))
        with self.assertRaises(ValueError):
            extend(source.replace('userdel -r alarm', 'userdel alarm'))
        with self.assertRaises(ValueError):
            extend(source.replace('zstd -T4 -3', 'zstd -T8 -3'))

    def test_finalizer_rebuilds_the_uki_after_the_image_layout(self):
        extend = module('extend-finalizer').extend
        # aurora-platform 0d7bb188's images/finalize-image, abridged.
        source = ('printf \'format=1\\nroot_uuid=%s\\nboot_uuid=%s\\nroot_subvolume=root\\n\' "$root_uuid" "$boot_uuid" > "$scratch/root/etc/aurora/image-layout"\n'
                  'if [[ $backend == dracut ]]; then\n'
                  '  chroot "$scratch/root" dracut --force --no-hostonly --add \'aurora-root systemd-ask-password\' "$initrd" "$kernel"\n'
                  'else\n'
                  '  chroot "$scratch/root" mkinitcpio -P\n'
                  '  if [[ -f $scratch/root/boot/efi/Aurora/limine/state ]]; then\n'
                  '    chroot "$scratch/root" /usr/lib/aurora/aurora-limine-update --no-clean\n'
                  '  fi\n'
                  '  rm -rf "$scratch/root/etc/pacman.d/gnupg"\n'
                  'fi\n'
                  'cp -a "$scratch/root/boot/efi" "$output/esp"\n'
                  'dd if="${loop}p2" of="$output/boot.img" bs=4M conv=sparse status=none\n'
                  'dd if="${loop}p3" of="$output/root.img" bs=4M conv=sparse status=none\n')
        result = extend(source)
        self.assertNotIn('"$scratch/root" mkinitcpio -P', result)
        rebuild = '  chroot "$scratch/root" /usr/lib/omarchy-aurora/boot image-setup\n'
        self.assertEqual(result.count(rebuild), 1)
        # After the layout and the initramfs rebuild; before the ESP is copied
        # and the root is imaged, so root.img and the ESP agree.
        order = [result.index(text) for text in ('etc/aurora/image-layout', '/usr/bin/mkinitcpio -P',
                                                 'aurora-limine-update --no-clean', rebuild,
                                                 'cp -a "$scratch/root/boot/efi"', 'of="$output/root.img"')]
        self.assertEqual(order, sorted(order))
        with self.assertRaises(ValueError):
            extend(source.replace('mkinitcpio -P', 'mkinitcpio -p linux-aurora'))
        with self.assertRaises(ValueError):
            extend(source.replace('aurora-limine-update --no-clean', 'aurora-limine-update'))
        with self.assertRaises(ValueError):
            extend(result)

    def test_payload_qualification_checks_the_uki_in_the_candidate_archive(self):
        workflow = (ROOT / '.github/workflows/publish-payload.yml').read_text()
        qualification = workflow.split('\n  qualification:\n', 1)[1].split('\n  delivery:\n', 1)[0]
        self.assertIn('gh run download "$IMAGE_RUN" --repo "$GITHUB_REPOSITORY" --name omarchy-hyprland-candidate', qualification)
        self.assertIn('python3 scripts/check-esp.py --bundle "$candidate/out/omarchy-hyprland-filesystems.tar.zst"', qualification)
        images = (ROOT / '.github/workflows/images.yml').read_text()
        self.assertIn('            out/uki-initrd.txt\n', images)

    def test_repository_templates_preserve_required_package_signatures_and_priority(self):
        text = (ROOT / 'overlay/usr/share/omarchy-aurora/pacman/pacman-edge.conf').read_text()
        self.assertLess(text.index('[aurora]'), text.index('[omarchy-aurora]'))
        self.assertLess(text.index('[omarchy-aurora]'), text.index('[omarchy]'))
        self.assertNotIn('TrustAll', text)
        self.assertNotIn('SigLevel = Never', text)
        self.assertEqual(text.count('Required DatabaseRequired'), 2)

    def test_only_the_aurora_boot_provider_is_packaged(self):
        base = ROOT / 'overlay/usr/lib/omarchy'
        self.assertTrue((base / 'aurora-boot/setup-boot').is_file())
        self.assertFalse((base / 'mac-boot').exists())
        self.assertIn('aurora-root', (ROOT / 'docs/boot-contract.txt').read_text())

    def test_greetd_is_the_only_display_manager_in_the_overlay_and_image(self):
        self.assertTrue((ROOT / 'overlay/usr/lib/systemd/system/greetd.service.d/20-aurora-owner.conf').is_file())
        self.assertFalse((ROOT / 'overlay/usr/lib/systemd/system/sddm.service.d').exists())
        configure = (ROOT / 'scripts/configure-root').read_text()
        self.assertIn('systemctl enable greetd.service', configure)
        self.assertNotIn('sddm', configure)

    def test_omarchy_mac_package_overrides(self):
        import os, subprocess, sys
        if sys.platform != 'linux':
            self.skipTest('PKGBUILD package() uses GNU sed -i')
        lock = json.loads((ROOT / 'sources.lock.json').read_text())
        pkgbuild = ROOT / 'packages/omarchy-mac/PKGBUILD'
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / 'src'
            pkgdir = Path(tmp) / 'pkg'
            (src / 'omarchy-mac').mkdir(parents=True)
            (src / 'omarchy-mac/version').write_text(lock['omarchy_mac']['version'] + '\n')
            (src / 'omarchy-mac/install').write_text(
                '#!/bin/bash\n'
                'set -euo pipefail\n'
                'dest=$1\n'
                'mkdir -p "$dest/usr/bin" "$dest/usr/share/omarchy-mac"'
                ' "$dest/usr/lib/systemd/system/aurora-touchid-rearm@.service.d"\n'
                'echo "[Unit]" > "$dest/usr/lib/systemd/system/omarchy-mac-drop-asahi-alarm.service"\n'
                'cat > "$dest/usr/bin/omarchy-mac-setup-system" <<\'EOF\'\n'
                'if "$root/usr/lib/omarchy-mac/wifi-supported" && [[ ! -f $marker ]]; then\n'
                '  enable_wifi\n'
                'fi\n'
                'EOF\n'
                'cat > "$dest/usr/bin/omarchy-mac-setup-user" <<\'EOF\'\n'
                '#!/bin/bash\n'
                'set -euo pipefail\n'
                'config=${XDG_CONFIG_HOME:-$HOME/.config}\n'
                'flag_dirs=("$config")\n'
                '[[ $config == "$HOME/.config" ]] || flag_dirs+=("$HOME/.config")\n'
                'for flags_dir in "${flag_dirs[@]}"; do\n'
                '  for flags in "$flags_dir"/{chromium,chrome,microsoft-edge-stable,brave,brave-origin}-flags.conf; do\n'
                '    [[ -f $flags ]] || continue\n'
                '    if grep -q -- \'^--disable-features=\' "$flags"; then\n'
                '      sed -i -E \'/^--disable-features=/{/[=,]AcceleratedVideoDecoder([,[:space:]]|$)/!s/^(--disable-features=[^[:space:]]*)/\\1,AcceleratedVideoDecoder/;s/^--disable-features=,/--disable-features=/}\' "$flags"\n'
                '    else\n'
                '      [[ -z $(tail -c1 "$flags") ]] || echo >>"$flags"\n'
                '      echo \'--disable-features=AcceleratedVideoDecoder\' >>"$flags"\n'
                '    fi\n'
                '  done\n'
                'done\n'
                'EOF\n'
                'cat > "$dest/usr/lib/systemd/system/omarchy-mac-touchid-wait.service" <<\'EOF\'\n'
                '[Service]\n'
                'ExecStart=/usr/bin/sh -c \'for device in /sys/bus/platform/drivers/apple_sep/*.sep; do [ -e "$device" ] && [ ! -e "$device/of_node/apple,no-biometric-sensor" ] || exit 0; done; attempt=0; while [ ! -e /dev/sep-bio ] && [ "$attempt" -lt 150 ]; do sleep 0.1; attempt=$((attempt + 1)); done; exit 0\'\n'
                'EOF\n'
                'cat > "$dest/usr/lib/systemd/system/omarchy-mac-touchid-activate.service" <<\'EOF\'\n'
                '[Unit]\n'
                'ConditionPathExists=/etc/omarchy-mac/touchid-on\n'
                'ConditionPathExists=/dev/sep-bio\n'
                'ConditionPathExists=/var/lib/aurora-sep-keybag.bin\n'
                'EOF\n'
                'cat > "$dest/usr/lib/systemd/system/aurora-touchid-rearm@.service.d/50-omarchy-mac-touchid.conf" <<\'EOF\'\n'
                '[Unit]\n'
                'ConditionPathExists=/etc/omarchy-mac/touchid-on\n'
                'ConditionPathExists=/dev/sep-bio-rearm\n'
                'EOF\n'
                'install -Dm755 /dev/stdin "$dest/usr/lib/omarchy-mac/touchid-status" <<\'EOF\'\n'
                '#!/bin/bash\n'
                'status_file=${OMARCHY_MAC_TOUCHID_STATUS:-/run/omarchy-mac/touchid}\n'
                'agreed=${OMARCHY_MAC_TOUCHID_AGREED:-/etc/omarchy-mac/touchid-on}\n'
                'helpers=${OMARCHY_MAC_TOUCHID_HELPERS:-/usr/lib/omarchy-mac}\n'
                'omarchy-hw-apple-silicon || exit 0\n'
                'if [[ -e $agreed ]]; then\n'
                '  exit 0\n'
                'fi\n'
                'eligibility=$("$helpers/touchid-eligibility")\n'
                'mkdir -p -m 0755 "${status_file%/*}"\n'
                'printf \'%s\\n\' "$eligibility" >"$status_file"\n'
                'EOF\n'
                'install -Dm755 /dev/stdin "$dest/usr/lib/omarchy/mac/enable-fingerprint" <<\'EOF\'\n'
                '#!/bin/bash\n'
                'omarchy-hw-apple-silicon || exit 0\n'
                'status=$(cat /run/omarchy-mac/touchid 2>/dev/null)\n'
                'recorded_status=${status:-no status}\n'
                'if [[ -z $status ]]; then\n'
                '  status=$(/usr/lib/omarchy-mac/touchid-eligibility 2>/dev/null)\n'
                'fi\n'
                'if [[ -e /etc/omarchy-mac/touchid-on ]]; then\n'
                '  exit 0\n'
                'fi\n'
                '# Only a Touch ID that can be set up stops the setup: anywhere else it goes on,\n'
                '# so a USB reader enrols as it would without Touch ID.\n'
                'case $status in\n'
                '  available | ready) ;;\n'
                '  none | "")\n'
                '    exit 0\n'
                '    ;;\n'
                '  *)\n'
                '    echo "Touch ID can\'t be used on this Mac yet ($status), so setup goes on with"\n'
                '    echo "any other fingerprint reader."\n'
                '    exit 0\n'
                '    ;;\n'
                'esac\n'
                'read -r -p "Turn on Touch ID? [y/N] " answer || answer=""\n'
                'if [[ $answer == [yY] || $answer == [yY][eE][sS] ]]; then\n'
                '  exec /usr/lib/omarchy-mac/touchid-enable\n'
                'else\n'
                '  echo "Touch ID stays off."\n'
                '  exit 1\n'
                'fi\n'
                'EOF\n'
                'install -Dm755 /dev/stdin "$dest/usr/lib/omarchy-mac/touchid-eligibility" <<\'EOF\'\n'
                '#!/bin/bash\n'
                'tree=${OMARCHY_MAC_TOUCHID_TREE:-/proc/device-tree}\n'
                'firmware=${OMARCHY_MAC_TOUCHID_FIRMWARE:-/usr/lib/firmware}\n'
                'extractors=${OMARCHY_MAC_TOUCHID_EXTRACTORS:-/usr/lib/linux-aurora}\n'
                'python=${OMARCHY_MAC_TOUCHID_PYTHON:-python3}\n'
                'esp=${OMARCHY_MAC_TOUCHID_ESP:-/boot/efi}\n'
                'modules_dir=${OMARCHY_MAC_TOUCHID_MODULES_DIR:-/usr/lib/modules}\n'
                'compatible() { [[ -r $tree/compatible ]] && tr \'\\0\' \'\\n\' <"$tree/compatible" | grep -Fxq "$1"; }\n'
                'kernel_reads_factory_records() {\n'
                '  local release pkgbase\n'
                '  release=$(uname -r 2>/dev/null) || return 1\n'
                '  [[ $release =~ ^[0-9]+\\.[0-9]+\\.[0-9]+-[0-9]+-[0-9]+(\\.[0-9]+)*-ARCH$ ]] || return 1\n'
                '  pkgbase=$modules_dir/$release/pkgbase\n'
                '  if [[ -e $pkgbase ]]; then\n'
                '    grep -Fxq linux-aurora "$pkgbase" || return 1\n'
                '  else\n'
                '    grep -Fq \'(linux-aurora@\' "${OMARCHY_MAC_TOUCHID_PROC_VERSION:-/proc/version}" 2>/dev/null || return 1\n'
                '  fi\n'
                '  printf \'%s\\n\' 7.3.0-12-1-ARCH "$release" | sort -VC\n'
                '}\n'
                'if [[ ${1:-} == "factory-ready" ]]; then\n'
                '  omarchy-hw-apple-silicon || exit 1\n'
                '  kernel_reads_factory_records\n'
                '  exit $?\n'
                'fi\n'
                'installed() { [[ -f $firmware/$1 ]]; }\n'
                'can_extract() { [[ -x $extractors/$1 ]] && command -v "$python" >/dev/null; }\n'
                'sensor=""\n'
                'for node in "$tree"/soc/*/fingerprint@* "$tree"/*/fingerprint@*; do\n'
                '  if [[ -r $node/compatible ]] && tr \'\\0\' \'\\n\' <"$node/compatible" | grep -Fxq apple,mesa-fingerprint &&\n'
                '    [[ ! -r $node/status || $(tr -d \'\\0\' <"$node/status") == "okay" ]]; then\n'
                '    sensor=$node\n'
                '    break\n'
                '  fi\n'
                'done\n'
                'if [[ ${1:-} == "sensor" ]]; then\n'
                '  printf \'%s\\n\' "$sensor"\n'
                '  exit 0\n'
                'elif [[ -z $sensor ]]; then\n'
                '  echo none\n'
                '  exit 0\n'
                'fi\n'
                'r3_t8132_board() { return 1; }\n'
                'sealed_board() { return 1; }\n'
                'calibration=apple/mesa_calibration.bin\n'
                'if compatible apple,t8103 || compatible apple,t6000 || compatible apple,t6001; then\n'
                '  echo unsupported:m1-family\n'
                '  exit 0\n'
                'elif ! compatible apple,t8112 && ! compatible apple,t6020 && ! compatible apple,t6021 && ! compatible apple,t8140 &&\n'
                '  ! { compatible apple,t8122 && { compatible apple,j613 || compatible apple,j615; }; } &&\n'
                '  ! r3_t8132_board &&\n'
                '  ! sealed_board; then\n'
                '  echo unsupported:board\n'
                '  exit 0\n'
                'fi\n'
                'if sealed_board; then\n'
                '  :\n'
                'elif compatible apple,t8140; then\n'
                '  if ! installed "$calibration" && ! kernel_reads_factory_records; then\n'
                '    echo unsupported:no-calibration\n'
                '    exit 0\n'
                '  fi\n'
                'elif ! installed "$calibration" && ! can_extract extract-mesa-calibration; then\n'
                '  echo unsupported:no-calibration\n'
                '  exit 0\n'
                'fi\n'
                'echo available\n'
                'EOF\n'
                'install -Dm755 /dev/stdin "$dest/usr/lib/omarchy-mac/m5-display-env" <<\'EOF\'\n'
                '#!/bin/bash\n'
                'omarchy-hw-apple-silicon() { true; }\n'
                'if omarchy-hw-apple-silicon >/dev/null 2>&1; then\n'
                '  echo MESA_LOADER_DRIVER_OVERRIDE=zink\n'
                'fi\n'
                'EOF\n'
                'install -Dm755 /dev/stdin "$dest/usr/bin/omarchy-mac-gpu-check" <<\'EOF\'\n'
                '#!/usr/bin/python3\n'
                'APPLE_GPU_DRIVERS = (\n'
                '    "asahi",\n'
                '    "asahi-g15",\n'
                '    "asahi-g16",\n'
                '    "asahi-g17",\n'
                '    "aurora",\n'
                '    "aurora-g15",\n'
                '    "aurora-g16",\n'
                '    "aurora-g17",\n'
                ')\n'
                'M1_M2_M3_SOCS = frozenset({"t8103"})\n'
                'BASE_GPU_DISABLE_MODULES = frozenset({"asahi", "aurora", "apple_drm"})\n'
                'def bootloader_update_cmd(root, soc):\n'
                '    ctxr_image = root / "boot/efi/m1n1/boot-ctxr.bin"\n'
                '    if ctxr_image.exists() or (soc is not None and soc not in M1_M2_M3_SOCS):\n'
                '        return "sudo /usr/share/libalpm/scripts/omarchy-mac-boot-ctxr"\n'
                '    return "sudo update-m1n1"\n'
                'CMDLINE_HINTS = (\n'
                '                "Run: sudo omarchy-mac-boot-update && reboot",\n'
                '                "On M4 MacBooks, confirm apple_dart.j713_dcp=1 apple_dart.j713_display=1 are in /etc/default/grub and run sudo omarchy-mac-boot-update.",\n'
                ')\n'
                'EOF\n'
            )
            env = dict(os.environ, OMARCHY_MAC_SOURCE=str(src), pkgdir=str(pkgdir))
            subprocess.run(['bash', '-euo', 'pipefail', '-c', f'source "{pkgbuild}" && package'],
                           env=env, check=True)
            cleanup = pkgdir / 'usr/lib/systemd/system/omarchy-mac-drop-asahi-alarm.service'
            self.assertEqual(cleanup.read_text(), '[Unit]\n')
            ordering = cleanup.with_name(cleanup.name + '.d') / '50-aurora-keyring.conf'
            self.assertEqual(ordering.read_text(), '[Unit]\nAfter=aurora-alarm-keyring.service\n')
            dropin = (pkgdir / 'usr/lib/systemd/system/aurora-touchid-rearm@.service.d/50-omarchy-mac-touchid.conf').read_text()
            self.assertNotIn('/etc/omarchy-mac/touchid-on', dropin)
            self.assertIn('ConditionPathExists=/dev/sep-bio\n', dropin)
            self.assertIn('ConditionPathExists=/dev/sep-bio-rearm\n', dropin)
            # Touch ID activation runs on stock Aurora without touchid-on.
            activate = (pkgdir / 'usr/lib/systemd/system/omarchy-mac-touchid-activate.service').read_text()
            self.assertNotIn('ConditionPathExists=/etc/omarchy-mac/touchid-on', activate)
            self.assertIn('ConditionPathExists=/dev/sep-bio\n', activate)
            self.assertIn('ConditionPathExists=/var/lib/aurora-sep-keybag.bin\n', activate)
            # touchid-status preserves an already-activated "ready" state on
            # stock Aurora without touchid-on, and still writes when unready.
            stub_bin = Path(tmp) / 'stub-bin'
            stub_bin.mkdir()
            hw_stub = stub_bin / 'omarchy-hw-apple-silicon'
            hw_stub.write_text('#!/bin/bash\nexit 0\n')
            os.chmod(hw_stub, 0o755)
            uname_stub = stub_bin / 'uname'
            uname_stub.write_text('#!/bin/bash\necho "${TEST_UNAME_R:-7.4.0-aurora22}"\n')
            os.chmod(uname_stub, 0o755)
            touchid_env = dict(os.environ, PATH=f'{stub_bin}:{os.environ.get("PATH", "")}')
            status_file = Path(tmp) / 'run-touchid/touchid'
            status_file.parent.mkdir()
            status_file.write_text('ready\n')
            fake_helpers = Path(tmp) / 'fake-helpers'
            fake_helpers.mkdir()
            fake_elig = fake_helpers / 'touchid-eligibility'
            fake_elig.write_text('#!/bin/bash\necho available\n')
            os.chmod(fake_elig, 0o755)
            status_env = dict(
                touchid_env,
                OMARCHY_MAC_TOUCHID_STATUS=str(status_file),
                OMARCHY_MAC_TOUCHID_AGREED=str(Path(tmp) / 'no-touchid-on'),
                OMARCHY_MAC_TOUCHID_HELPERS=str(fake_helpers),
            )
            subprocess.run(['bash', str(pkgdir / 'usr/lib/omarchy-mac/touchid-status')], env=status_env, check=True)
            self.assertEqual(status_file.read_text(), 'ready\n')
            status_file.unlink()
            subprocess.run(['bash', str(pkgdir / 'usr/lib/omarchy-mac/touchid-status')], env=status_env, check=True)
            self.assertEqual(status_file.read_text(), 'available\n')
            # enable-fingerprint skips the consent prompt and touchid-enable
            # on stock Aurora when Touch ID is already ready or activates via
            # /dev/sep-bio, while preserving the normal prompt without /dev/sep-bio.
            fp_src = (pkgdir / 'usr/lib/omarchy/mac/enable-fingerprint').read_text()
            fp_dir = Path(tmp) / 'enable-fp'
            fp_dir.mkdir()
            fp_status = fp_dir / 'touchid'
            fp_agreed = fp_dir / 'no-touchid-on'
            fp_dev = fp_dir / 'sep-bio'
            fp_helpers = fp_dir / 'helpers'
            fp_helpers.mkdir()
            fp_enable_log = fp_dir / 'touchid-enable.log'
            fp_systemctl_log = fp_dir / 'systemctl.log'
            fp_enable_stub = fp_helpers / 'touchid-enable'
            fp_enable_stub.write_text(f'#!/bin/bash\necho enabled >> "{fp_enable_log}"\n')
            os.chmod(fp_enable_stub, 0o755)
            fp_elig_stub = fp_helpers / 'touchid-eligibility'
            fp_elig_stub.write_text('#!/bin/bash\necho available\n')
            os.chmod(fp_elig_stub, 0o755)
            systemctl_stub = stub_bin / 'systemctl'
            systemctl_stub.write_text(
                '#!/bin/bash\n'
                f'printf "%s\\n" "$*" >> "{fp_systemctl_log}"\n'
                f'if [[ $1 == --no-ask-password && $2 == start && $3 == omarchy-mac-touchid-activate.service ]]; then\n'
                f'  printf "ready\\n" > "{fp_status}"\n'
                'fi\n'
            )
            os.chmod(systemctl_stub, 0o755)
            fp_script = fp_dir / 'enable-fingerprint'
            fp_script.write_text(
                fp_src
                .replace('/run/omarchy-mac/touchid', str(fp_status))
                .replace('/etc/omarchy-mac/touchid-on', str(fp_agreed))
                .replace('/dev/sep-bio', str(fp_dev))
                .replace('/usr/lib/omarchy-mac/', f'{fp_helpers}/')
            )
            # 1) Already ready without touchid-on -> exits 0 without prompt, systemctl, or touchid-enable.
            fp_status.write_text('ready\n')
            res_fp = subprocess.run(['bash', str(fp_script)], env=touchid_env, input='', capture_output=True, text=True)
            self.assertEqual(res_fp.returncode, 0)
            self.assertEqual(res_fp.stdout, '')
            self.assertFalse(fp_systemctl_log.exists())
            self.assertFalse(fp_enable_log.exists())
            # 2) available + /dev/sep-bio -> starts activate service -> ready -> exits 0 without prompt or touchid-enable.
            fp_status.write_text('available\n')
            fp_dev.touch()
            res_fp = subprocess.run(['bash', str(fp_script)], env=touchid_env, input='', capture_output=True, text=True)
            self.assertEqual(res_fp.returncode, 0)
            self.assertEqual(res_fp.stdout, '')
            self.assertEqual(
                fp_systemctl_log.read_text().splitlines(),
                ['--no-ask-password start omarchy-mac-touchid-activate.service'],
            )
            self.assertFalse(fp_enable_log.exists())
            # 3) available without /dev/sep-bio -> preserves normal prompt and touchid-enable behavior.
            fp_dev.unlink()
            fp_systemctl_log.unlink()
            fp_status.write_text('available\n')
            res_fp_no = subprocess.run(['bash', str(fp_script)], env=touchid_env, input='n\n', capture_output=True, text=True)
            self.assertEqual(res_fp_no.returncode, 1)
            self.assertIn('Touch ID stays off.', res_fp_no.stdout)
            self.assertFalse(fp_systemctl_log.exists())
            self.assertFalse(fp_enable_log.exists())
            res_fp_yes = subprocess.run(['bash', str(fp_script)], env=touchid_env, input='y\n', capture_output=True, text=True)
            self.assertEqual(res_fp_yes.returncode, 0)
            self.assertFalse(fp_systemctl_log.exists())
            self.assertEqual(fp_enable_log.read_text().splitlines(), ['enabled'])
            # touchid-eligibility accepts 7.4.0-aurora* kernels, M5 boards
            # (t8142/t6050), and capability-based apple_sep diag/touchid.
            elig = pkgdir / 'usr/lib/omarchy-mac/touchid-eligibility'
            mods = Path(tmp) / 'modules'
            for rel, pkgbase in (
                ('7.4.0-aurora22', 'linux-aurora'),
                ('7.3.0-aurora1', 'linux-aurora'),
                ('7.3.0-12-1-ARCH', 'linux-aurora'),
                ('7.3.0-11-1-ARCH', 'linux-aurora'),
                ('7.2.0-aurora1', 'linux-aurora'),
                ('7.4.0-aurora22-other', 'linux-other'),
            ):
                (mods / rel).mkdir(parents=True)
                (mods / rel / 'pkgbase').write_text(pkgbase + '\n')
            proc_ver = Path(tmp) / 'proc-version'
            proc_ver.write_text('Linux version 7.4.0-aurora (linux-aurora@builder)\n')
            def run_elig(args, release='7.4.0-aurora22', compat=(), sep_state=None,
                         sensor_path='soc/spi@0/fingerprint@0', has_calibration=False):
                dt = Path(tmp) / 'dt'
                if dt.exists():
                    shutil.rmtree(dt)
                dt.mkdir()
                if compat:
                    (dt / 'compatible').write_bytes(b'\x00'.join(c.encode() for c in compat) + b'\x00')
                if sensor_path is not None:
                    snode = dt / sensor_path
                    snode.mkdir(parents=True)
                    (snode / 'compatible').write_bytes(b'apple,mesa-fingerprint\x00')
                    (snode / 'status').write_bytes(b'okay\x00')
                sep_drv = Path(tmp) / 'sep-drv'
                if sep_drv.exists():
                    shutil.rmtree(sep_drv)
                sep_drv.mkdir()
                if sep_state is not None:
                    d = sep_drv / '25e400000.sep/diag'
                    d.mkdir(parents=True)
                    (d / 'touchid').write_text(sep_state + '\n')
                fw_dir = Path(tmp) / 'elig-fw'
                if fw_dir.exists():
                    shutil.rmtree(fw_dir)
                fw_dir.mkdir()
                if has_calibration:
                    (fw_dir / 'apple').mkdir()
                    (fw_dir / 'apple/mesa_calibration.bin').write_bytes(b'cal')
                e = dict(
                    touchid_env,
                    TEST_UNAME_R=release,
                    OMARCHY_MAC_TOUCHID_TREE=str(dt),
                    OMARCHY_MAC_TOUCHID_FIRMWARE=str(fw_dir),
                    OMARCHY_MAC_TOUCHID_EXTRACTORS=str(Path(tmp) / 'empty-ext'),
                    OMARCHY_MAC_TOUCHID_MODULES_DIR=str(mods),
                    OMARCHY_MAC_TOUCHID_PROC_VERSION=str(proc_ver),
                    OMARCHY_MAC_TOUCHID_DRIVER=str(sep_drv),
                )
                return subprocess.run(['bash', str(elig), *args], env=e, capture_output=True, text=True)
            self.assertEqual(run_elig(['factory-ready'], release='7.4.0-aurora22').returncode, 0)
            self.assertEqual(run_elig(['factory-ready'], release='7.4.0-aurora').returncode, 0)
            self.assertNotEqual(run_elig(['factory-ready'], release='7.3.0-aurora1').returncode, 0)
            self.assertEqual(run_elig(['factory-ready'], release='7.3.0-12-1-ARCH').returncode, 0)
            self.assertNotEqual(run_elig(['factory-ready'], release='7.3.0-11-1-ARCH').returncode, 0)
            self.assertNotEqual(run_elig(['factory-ready'], release='7.2.0-aurora1').returncode, 0)
            self.assertNotEqual(run_elig(['factory-ready'], release='7.4.0-aurora22-other').returncode, 0)
            for m5_compat, spath in (
                (('apple,j813', 'apple,t8142'), 'soc/spi@0/fingerprint@0'),
                (('apple,j815', 'apple,t8142'), 'soc/spi@0/fingerprint@0'),
                (('apple,j716c', 'apple,t6050'), 'soc@200000000/spi@505108000/fingerprint@0'),
            ):
                self.assertEqual(run_elig([], release='7.4.0-aurora22', compat=m5_compat, sensor_path=spath).stdout.strip(), 'available', m5_compat)
            self.assertTrue(
                run_elig(['sensor'], release='7.4.0-aurora22', compat=('apple,j716c', 'apple,t6050'),
                         sensor_path='soc@200000000/spi@505108000/fingerprint@0').stdout.strip().endswith(
                    '/soc@200000000/spi@505108000/fingerprint@0'
                )
            )
            self.assertEqual(run_elig([], release='7.4.0-aurora22', compat=('apple,j716c', 'apple,t6050'), sensor_path=None).stdout.strip(), 'none')
            self.assertEqual(run_elig([], release='7.4.0-aurora22', compat=('apple,t9999',)).stdout.strip(), 'unsupported:board')
            for bad_state in ('absent', 'failed', 'disabled', 'error', 'unsupported'):
                self.assertEqual(
                    run_elig([], release='7.4.0-aurora22', compat=('apple,t9999',),
                             sep_state=bad_state, has_calibration=True).stdout.strip(),
                    'unsupported:board',
                    bad_state,
                )
            for good_state in ('ready', 'not-ready', 'unknown'):
                self.assertEqual(
                    run_elig([], release='7.4.0-aurora22', compat=('apple,t9999',),
                             sep_state=good_state, has_calibration=True).stdout.strip(),
                    'available',
                    good_state,
                )
            # Non-M4/M5 boards without on-disk calibration are NOT bypassed by diag/touchid.
            for non_factory_compat in (('apple,t9999',), ('apple,t8112',), ('apple,j613', 'apple,t8122')):
                self.assertEqual(
                    run_elig([], release='7.4.0-aurora22', compat=non_factory_compat,
                             sep_state='ready', has_calibration=False).stdout.strip(),
                    'unsupported:no-calibration',
                    non_factory_compat,
                )
            self.assertEqual(
                run_elig([], release='7.4.0-aurora22', compat=('apple,t8112',),
                         sep_state='ready', has_calibration=True).stdout.strip(),
                'available',
            )
            self.assertEqual(run_elig([], release='7.4.0-aurora22', compat=('apple,t8103',), sep_state='ready', has_calibration=True).stdout.strip(), 'unsupported:m1-family')
            # omarchy-mac-gpu-check recognizes Borealis drm_aurora / aurora-g18
            # and points recovery hints at Aurora's update-aura / limine-update.
            gpu_check = pkgdir / 'usr/bin/omarchy-mac-gpu-check'
            gpu_text = gpu_check.read_text()
            gpu_ns = {}
            exec(compile(gpu_text, str(gpu_check), 'exec'), gpu_ns)
            self.assertIn('drm_aurora', gpu_ns['APPLE_GPU_DRIVERS'])
            self.assertIn('aurora-g18', gpu_ns['APPLE_GPU_DRIVERS'])
            self.assertIn('drm_aurora', gpu_ns['BASE_GPU_DISABLE_MODULES'])
            self.assertEqual(gpu_ns['bootloader_update_cmd'](Path(tmp), 't8142'), 'sudo update-aura')
            self.assertEqual(gpu_ns['bootloader_update_cmd'](Path(tmp), 't8103'), 'sudo update-aura')
            self.assertNotIn('omarchy-mac-boot-update', gpu_text)
            self.assertIn('Run: sudo limine-update && reboot', gpu_text)
            self.assertIn('run sudo limine-update.', gpu_text)
            # Mesa picks the GL driver: the M5 session generator sets nothing.
            generator = pkgdir / 'usr/lib/omarchy-mac/m5-display-env'
            self.assertEqual(subprocess.run([str(generator)], check=True, capture_output=True, text=True).stdout, '')
            # The wait for the Touch ID device ends at once when the device
            # tree says there is no sensor, and still runs otherwise.
            wait_unit = (pkgdir / 'usr/lib/systemd/system/omarchy-mac-touchid-wait.service').read_text()
            command = re.search(r"^ExecStart=/usr/bin/sh -c '(.*)'$", wait_unit, re.M)[1]
            driver = Path(tmp) / 'apple_sep'
            command = command.replace('/sys/bus/platform/drivers/apple_sep', str(driver))
            command = command.replace('/dev/sep-bio', str(Path(tmp) / 'sep-bio')).replace('sleep 0.1', 'echo wait')
            def waits():
                return subprocess.run(['sh', '-c', command], check=True, capture_output=True, text=True).stdout.count('wait')
            self.assertEqual(waits(), 0)
            node = driver / '25e400000.sep/of_node'
            node.mkdir(parents=True)
            self.assertEqual(waits(), 150)
            (node / 'apple,no-biometric-sensor').touch()
            self.assertEqual(waits(), 0)
            # Without the property, only the driver's "absent" ends the wait.
            (node / 'apple,no-biometric-sensor').unlink()
            touchid = driver / '25e400000.sep/diag/touchid'
            touchid.parent.mkdir()
            for state, expected in (('unknown', 150), ('not-ready', 150), ('failed', 150), ('absent', 0)):
                touchid.write_text(state + '\n')
                self.assertEqual(waits(), expected, state)
            # Patched setup-user strips the legacy disable flag once for chromium
            # and chrome while preserving sibling features, prefix-named features,
            # same-line --enable-features, symlinks, read-only targets (warn only)
            # and later opt-outs; brave/edge keep upstream's workaround.
            setup_user = pkgdir / 'usr/bin/omarchy-mac-setup-user'
            home = Path(tmp) / 'home'
            cfg = home / '.config'
            cfg.mkdir(parents=True)
            target = Path(tmp) / 'dotfiles-chromium.conf'
            target.write_text(
                '--enable-features=AcceleratedVideoDecodeLinuxGL\n'
                '--disable-features=OnBeginFrameThrottleVideo,AcceleratedVideoDecoder --enable-features=X,AcceleratedVideoDecoder\n'
                '--disable-features=AcceleratedVideoDecoder,AcceleratedVideoDecoder,Foo\n'
                '--disable-features=AcceleratedVideoDecoderOther\n'
                '--disable-features=AcceleratedVideoDecoder --bar\n'
                '--no-first-run\n'
            )
            (cfg / 'chromium-flags.conf').symlink_to(target)
            (cfg / 'chrome-flags.conf').write_text('--disable-features=AcceleratedVideoDecoder\n')
            (cfg / 'brave-flags.conf').write_text('--no-first-run\n')
            uenv = dict(os.environ, HOME=str(home))
            uenv.pop('XDG_CONFIG_HOME', None)
            uenv.pop('XDG_STATE_HOME', None)
            subprocess.run(['bash', str(setup_user)], env=uenv, check=True)
            self.assertTrue((cfg / 'chromium-flags.conf').is_symlink())
            self.assertEqual(
                target.read_text(),
                '--enable-features=AcceleratedVideoDecodeLinuxGL\n'
                '--disable-features=OnBeginFrameThrottleVideo --enable-features=X,AcceleratedVideoDecoder\n'
                '--disable-features=Foo\n'
                '--disable-features=AcceleratedVideoDecoderOther\n'
                '--bar\n'
                '--no-first-run\n',
            )
            self.assertEqual((cfg / 'chrome-flags.conf').read_text(), '')
            self.assertIn('--disable-features=AcceleratedVideoDecoder', (cfg / 'brave-flags.conf').read_text())
            marker = home / '.local/state/omarchy/mac-chromium-vaapi-reenabled'
            self.assertTrue(marker.is_file())
            # A later manual user opt-out survives subsequent setup-user runs.
            (cfg / 'chrome-flags.conf').write_text('--disable-features=AcceleratedVideoDecoder\n')
            subprocess.run(['bash', str(setup_user)], env=uenv, check=True)
            self.assertEqual((cfg / 'chrome-flags.conf').read_text(), '--disable-features=AcceleratedVideoDecoder\n')
            # Read-only symlink target warns instead of aborting setup-user.
            marker.unlink()
            ro_dir = Path(tmp) / 'ro'
            ro_dir.mkdir()
            ro_file = ro_dir / 'chrome.conf'
            ro_file.write_text('--disable-features=AcceleratedVideoDecoder\n')
            os.chmod(ro_file, 0o444)
            os.chmod(ro_dir, 0o555)
            try:
                (cfg / 'chrome-flags.conf').unlink()
                (cfg / 'chrome-flags.conf').symlink_to(ro_file)
                subprocess.run(['bash', str(setup_user)], env=uenv, check=True, capture_output=True)
                self.assertTrue(marker.is_file())
            finally:
                os.chmod(ro_dir, 0o755)
                os.chmod(ro_file, 0o644)
            # Upstream drift in setup-user fails packaging loudly.
            orig_install = (src / 'omarchy-mac/install').read_text()
            (src / 'omarchy-mac/install').write_text(
                orig_install.replace('flag_dirs=("$config")', 'flag_dirs=("$config" /etc)')
            )
            res_user = subprocess.run(['bash', '-euo', 'pipefail', '-c', f'source "{pkgbuild}" && package'],
                                      env=dict(os.environ, OMARCHY_MAC_SOURCE=str(src), pkgdir=str(Path(tmp) / 'pkg_user')),
                                      capture_output=True)
            self.assertNotEqual(res_user.returncode, 0)
            # Upstream drift in the drop-in fails packaging loudly.
            (src / 'omarchy-mac/install').write_text(
                orig_install.replace(
                    'ConditionPathExists=/etc/omarchy-mac/touchid-on',
                    'ConditionPathExists=/etc/omarchy-mac/other-flag',
                )
            )
            pkgdir2 = Path(tmp) / 'pkg2'
            env2 = dict(os.environ, OMARCHY_MAC_SOURCE=str(src), pkgdir=str(pkgdir2))
            res = subprocess.run(['bash', '-euo', 'pipefail', '-c', f'source "{pkgbuild}" && package'],
                                 env=env2)
            self.assertNotEqual(res.returncode, 0)
            # Upstream drift in touchid-status, touchid-eligibility, or gpu-check fails packaging loudly.
            for label, old_snip, new_snip in (
                ('touchid_status', 'if [[ -e $agreed ]]; then', 'if [[ -f $agreed ]]; then'),
                ('enable_fp', '  available | ready) ;;', '  available) ;;'),
                ('touchid_elig', '! sealed_board; then', '! sealed_board && ! other; then'),
                ('gpu_check', '"aurora-g17",', '"aurora-g19",'),
            ):
                (src / 'omarchy-mac/install').write_text(orig_install.replace(old_snip, new_snip, 1))
                res_drift = subprocess.run(
                    ['bash', '-euo', 'pipefail', '-c', f'source "{pkgbuild}" && package'],
                    env=dict(os.environ, OMARCHY_MAC_SOURCE=str(src), pkgdir=str(Path(tmp) / f'pkg_{label}')),
                    capture_output=True,
                )
                self.assertNotEqual(res_drift.returncode, 0, label)

    def test_wait_drm_waits_for_device_tree_and_acpi_simple_framebuffer_symlinks(self):
        import os, subprocess
        prepare_runtime = module('prepare-runtime')
        upstream_script = (
            '#!/bin/bash\n'
            'set -euo pipefail\n'
            'shopt -s nullglob\n'
            'SIMPLEFB_DIR=/sys/bus/platform/drivers/simple-framebuffer\n'
            'DRI_DIR=/dev/dri\n'
            'for fb in "$SIMPLEFB_DIR"/simple-framebuffer.*; do\n'
            '  udevadm wait --timeout=5 --removed "$fb" || true\n'
            'done\n'
        )
        with tempfile.TemporaryDirectory() as tmp:
            runtime = Path(tmp) / 'runtime'
            script = runtime / 'bin/omarchy-system-wait-drm'
            script.parent.mkdir(parents=True)
            script.write_text(upstream_script)
            prepare_runtime.patch_wait_drm(runtime)
            patched = script.read_text()
            self.assertNotIn('simple-framebuffer.*', patched)
            subprocess.run(['bash', '-n', str(script)], check=True)

            # Execute the patched wait loop against a synthetic sysfs driver
            # directory containing both DT (<addr>.framebuffer) and ACPI
            # (simple-framebuffer.0) device symlinks plus module and driver
            # attribute files.
            sysfs = Path(tmp) / 'simple-framebuffer'
            sysfs.mkdir()
            (sysfs / '10fd805c000.framebuffer').symlink_to('../devices/platform/10fd805c000.framebuffer')
            (sysfs / 'simple-framebuffer.0').symlink_to('../devices/platform/simple-framebuffer.0')
            (sysfs / 'module').symlink_to('../module/simpledrm')
            for attr in ('bind', 'unbind', 'uevent'):
                (sysfs / attr).write_text('')

            calls_log = Path(tmp) / 'udevadm.log'
            stub_bin = Path(tmp) / 'stub-bin'
            stub_bin.mkdir()
            stub_udevadm = stub_bin / 'udevadm'
            stub_udevadm.write_text(
                '#!/bin/bash\n'
                f'printf "%s\\n" "$*" >> "{calls_log}"\n'
            )
            stub_udevadm.chmod(0o755)

            run_script = Path(tmp) / 'run-wait-drm.sh'
            run_script.write_text(patched.replace(
                'SIMPLEFB_DIR=/sys/bus/platform/drivers/simple-framebuffer',
                f'SIMPLEFB_DIR={sysfs}',
            ))
            env = dict(os.environ, PATH=f'{stub_bin}:{os.environ["PATH"]}')
            subprocess.run(['bash', str(run_script)], env=env, check=True)
            waited = calls_log.read_text().splitlines()
            self.assertEqual(waited, [
                f'wait --timeout=5 --removed {sysfs}/10fd805c000.framebuffer',
                f'wait --timeout=5 --removed {sysfs}/simple-framebuffer.0',
            ])

            # Upstream drift in bin/omarchy-system-wait-drm fails loudly.
            script.write_text('#!/bin/bash\nexit 0\n')
            with self.assertRaisesRegex(ValueError, 'upstream contract changed'):
                prepare_runtime.patch_wait_drm(runtime)

    def test_fingerprint_setup_keeps_vendor_fprintd_provider(self):
        import os, subprocess
        prepare_runtime = module('prepare-runtime')
        upstream_enroll = (
            '#!/bin/bash\n'
            'set -uo pipefail\n'
            'emit() { printf "%s\\n" "$*"; }\n'
            'fail() { emit "fail $1"; exit 1; }\n'
            'enroll() {\n'
            '  local finger=$1 user device hook\n'
            '  local packages=(libfprint-git fprintd usbutils) libfprint_owner duplicate_check=0 attempt status\n'
            '  emit "step packages"\n'
            '  omarchy-hw-fingerprint >&2 || fail no-reader\n'
            '  libfprint_owner=$(pacman -Qqo /usr/lib/libfprint-2.so.2 2>/dev/null || true)\n'
            '  if [[ -n $libfprint_owner && $libfprint_owner != "libfprint" && $libfprint_owner != "libfprint-git" ]]; then\n'
            '    packages=(fprintd usbutils)\n'
            '  fi\n'
            '  if omarchy-pkg-missing "${packages[@]}" >&2; then\n'
            '    pacman -S --needed --noconfirm --ask 4 -- "${packages[@]}" </dev/null >&2 || fail packages\n'
            '  fi\n'
            '  emit "step sensor"\n'
            '}\n'
            'enroll "$1"\n'
        )
        upstream_terminal = (
            '#!/bin/bash\n'
            'set -e\n'
            'packages=(libfprint-git fprintd usbutils)\n'
            'libfprint_owner=$(pacman -Qqo /usr/lib/libfprint-2.so.2 2>/dev/null || true)\n'
            'if [[ -n $libfprint_owner && $libfprint_owner != "libfprint" && $libfprint_owner != "libfprint-git" ]]; then\n'
            '  echo -e "\\e[33mlibfprint is provided by $libfprint_owner; keeping it and skipping libfprint-git.\\e[0m"\n'
            '  packages=(fprintd usbutils)\n'
            'fi\n'
            'if omarchy-pkg-missing "${packages[@]}"; then\n'
            '  echo "Installing required packages..."\n'
            '  sudo pacman -S --needed --noconfirm --ask 4 -- "${packages[@]}"\n'
            'fi\n'
        )
        with tempfile.TemporaryDirectory() as tmp:
            runtime = Path(tmp) / 'runtime'
            enroll_script = runtime / 'bin/omarchy-setup-security-fingerprint-enroll'
            terminal_script = runtime / 'bin/omarchy-setup-security-fingerprint'
            enroll_script.parent.mkdir(parents=True)
            enroll_script.write_text(upstream_enroll)
            terminal_script.write_text(upstream_terminal)

            prepare_runtime.patch_fingerprint_vendor_fprintd(runtime)
            subprocess.run(['bash', '-n', str(enroll_script)], check=True)
            subprocess.run(['bash', '-n', str(terminal_script)], check=True)

            stub_bin = Path(tmp) / 'stub-bin'
            stub_bin.mkdir()
            calls_log = Path(tmp) / 'pacman.log'
            (stub_bin / 'omarchy-hw-fingerprint').write_text('#!/bin/bash\nexit 0\n')
            (stub_bin / 'omarchy-pkg-missing').write_text(
                '#!/bin/bash\n'
                'for pkg in "$@"; do\n'
                '  if ! pacman -Q -- "$pkg" &>/dev/null; then exit 0; fi\n'
                'done\n'
                'exit 1\n'
            )
            (stub_bin / 'sudo').write_text('#!/bin/bash\nexec "$@"\n')
            (stub_bin / 'pacman').write_text(
                '#!/bin/bash\n'
                'case "$1" in\n'
                '  -Q)\n'
                '    [[ $2 == -- ]] && shift 2 || shift\n'
                '    grep -qx -- "$1" <<< "${INSTALLED:-}" || {\n'
                '      [[ $1 == "fprintd" ]] && grep -qx -- "fprintd-aurora" <<< "${INSTALLED:-}"\n'
                '    }\n'
                '    ;;\n'
                '  -Qqo)\n'
                '    case "$2" in\n'
                '      /usr/lib/libfprint-2.so.2)\n'
                '        [[ -n ${LIBFPRINT_OWNER:-} ]] || exit 1\n'
                '        printf "%s\\n" "$LIBFPRINT_OWNER"\n'
                '        ;;\n'
                '      /usr/bin/fprintd-enroll)\n'
                '        [[ -n ${FPRINTD_OWNER:-} ]] || exit 1\n'
                '        printf "%s\\n" "$FPRINTD_OWNER"\n'
                '        ;;\n'
                '      *) exit 1 ;;\n'
                '    esac\n'
                '    ;;\n'
                '  -S)\n'
                f'    printf "%s\\n" "$*" >> "{calls_log}"\n'
                '    ;;\n'
                '  *) exit 99 ;;\n'
                'esac\n'
            )
            for p in stub_bin.iterdir():
                p.chmod(0o755)

            cases = [
                # (name, libfprint_owner, fprintd_owner, installed, expected_pacman_calls)
                ('vendor_stack_complete', 'libfprint-aurora', 'fprintd-aurora',
                 'libfprint-aurora\nfprintd-aurora\nusbutils', []),
                ('vendor_stack_missing_usbutils', 'libfprint-aurora', 'fprintd-aurora',
                 'libfprint-aurora\nfprintd-aurora',
                 ['-S --needed --noconfirm --ask 4 -- usbutils']),
                ('tod_libfprint_without_fprintd', 'libfprint-tod', '',
                 'libfprint-tod',
                 ['-S --needed --noconfirm --ask 4 -- fprintd usbutils']),
                ('stock_libfprint_replaces_with_git', 'libfprint', 'fprintd',
                 'libfprint\nfprintd\nusbutils',
                 ['-S --needed --noconfirm --ask 4 -- libfprint-git fprintd usbutils']),
                ('fresh_install', '', '', '',
                 ['-S --needed --noconfirm --ask 4 -- libfprint-git fprintd usbutils']),
                ('stock_stack_complete', 'libfprint-git', 'fprintd',
                 'libfprint-git\nfprintd\nusbutils', []),
            ]
            for name, lib_owner, fpd_owner, installed, expected_calls in cases:
                env = dict(os.environ, PATH=f'{stub_bin}:{os.environ["PATH"]}',
                           LIBFPRINT_OWNER=lib_owner, FPRINTD_OWNER=fpd_owner, INSTALLED=installed)
                with self.subTest(script='enroll', case=name):
                    calls_log.write_text('')
                    res = subprocess.run(['bash', str(enroll_script), 'right-index-finger'],
                                         env=env, check=True, capture_output=True, text=True)
                    self.assertEqual(res.stdout.splitlines(), ['step packages', 'step sensor'])
                    self.assertEqual(calls_log.read_text().splitlines(), expected_calls)
                with self.subTest(script='terminal', case=name):
                    calls_log.write_text('')
                    res = subprocess.run(['bash', str(terminal_script)],
                                         env=env, check=True, capture_output=True, text=True)
                    self.assertEqual(calls_log.read_text().splitlines(), expected_calls)
                    if fpd_owner and fpd_owner != 'fprintd':
                        self.assertIn(f'fprintd is provided by {fpd_owner}; keeping it and skipping fprintd.', res.stdout)

            # Upstream drift in either script fails loudly.
            enroll_script.write_text('#!/bin/bash\nexit 0\n')
            terminal_script.write_text(upstream_terminal)
            with self.assertRaisesRegex(ValueError, 'upstream contract changed'):
                prepare_runtime.patch_fingerprint_vendor_fprintd(runtime)

            enroll_script.write_text(upstream_enroll)
            terminal_script.write_text('#!/bin/bash\nexit 0\n')
            with self.assertRaisesRegex(ValueError, 'upstream contract changed'):
                prepare_runtime.patch_fingerprint_vendor_fprintd(runtime)

    def test_package_workflow_fetches_full_history_and_stamps_monotonic_pkgrel(self):
        workflow = (ROOT / '.github/workflows/packages.yml').read_text()
        self.assertIn('scripts/pkgrel.py', workflow)
        build_section = workflow.split('\n  build:\n', 1)[1].split('\n  sign:\n', 1)[0]
        self.assertIn('fetch-depth: 0', build_section)
        build_script = (ROOT / 'scripts/build-packages').read_text()
        self.assertIn('scripts/pkgrel.py --repo "$root" --print-revision "$stage/build/aurora/packages"', build_script)
        self.assertIn('scripts/check-packages.py --expected-revision "$build_revision" out/packages', build_script)

    def test_payload_publication_uses_the_pinned_shared_signer_after_package_trust(self):
        import re
        workflow = (ROOT / '.github/workflows/publish-payload.yml').read_text()
        # Only a successful main image run publishes, and only its own VM result decides.
        self.assertIn("github.event.workflow_run.conclusion == 'success' && "
                      "github.event.workflow_run.head_branch == 'main'", workflow)
        qualification = workflow.split('\n  qualification:\n', 1)[1].split('\n  delivery:\n', 1)[0]
        self.assertIn('--entry out/vm-result.json', qualification)
        self.assertIn("result.get('package_trust') is True", qualification)
        delivery = workflow.split('\n  delivery:\n', 1)[1]
        self.assertIn('needs: qualification', delivery)
        # aurora-distributions' adopt-delivery.py accepts only attestations signed by this
        # reusable workflow, so it is called directly at an immutable commit.
        self.assertRegex(delivery, r'\n    uses: aurora-silicon/aurora-distributions/\.github/workflows/'
                                   r'build-payload\.yml@[0-9a-f]{40}\n')
        self.assertIn('\n      profile: omarchy-hyprland\n', delivery)
        self.assertIn('INSTALLER_CATALOG_SIGNING_KEY: ${{ secrets.INSTALLER_CATALOG_SIGNING_KEY }}', delivery)
        self.assertEqual(len(re.findall(r'build-payload\.yml@', workflow)), 1)

    def test_workflow_run_chains_accept_only_this_repository_outside_pull_requests(self):
        # A fork can name its branch main; the run's repository and event decide.
        for name in ('images.yml', 'publish-payload.yml'):
            workflow = (ROOT / '.github/workflows' / name).read_text()
            gate = next(line for line in workflow.splitlines()
                        if 'github.event.workflow_run.conclusion' in line)
            self.assertIn("github.event.workflow_run.head_branch == 'main'", gate, name)
            self.assertIn('github.event.workflow_run.head_repository.full_name == github.repository',
                          gate, name)
            self.assertIn("github.event.workflow_run.event != 'pull_request'", gate, name)

    def test_prepare_root_pins_maplemono_nf_cn_basic_for_ttf_font(self):
        script = (ROOT / 'scripts/prepare-root').read_text()
        self.assertIn(
            'omarchy-aurora/omarchy omarchy-aurora/omarchy-mac omarchy-aurora/omarchy-aurora omarchy/maplemono-nf-cn-basic',
            script,
        )


if __name__ == '__main__':
    unittest.main()
