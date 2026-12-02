import importlib.util
import json
from pathlib import Path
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

    def test_hardware_aliases_never_resolve_to_the_older_omarchy_stack(self):
        selected, excluded = module('select-desktop-packages').targets(
            ['m1n1-aurora', 'linux-asahi', 'vulkan-asahi', 'libva-v4l2_request-avd',
             'omarchy-mac-boot', 'omarchy-first-boot', 'foot', 'nvim', 'dotnet-runtime',
             'omarchy-power-profiles-daemon'],
            {'aura', 'linux-aurora', 'vulkan-aurora', 'libva-v4l2-request-avd', 'power-profiles-daemon'})
        self.assertEqual(selected, ['aurora/aura', 'aurora/linux-aurora', 'aurora/vulkan-aurora',
                                    'aurora/libva-v4l2-request-avd', 'omarchy-aurora/omarchy-aurora',
                                    'foot', 'neovim', 'dotnet-runtime-bin', 'aurora/power-profiles-daemon'])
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

    def test_producer_extension_refuses_upstream_contract_drift(self):
        extend = module('prepare-base').extend
        source = ('size=6G\nchroot "$mountroot" userdel -r alarm\n'
                  'if [[ $profile == arch-kde ]]; then\nfi\n'
                  'if [[ $profile == arch-kde ]]; then\nfi\n'
                  'chroot "$mountroot" mkinitcpio -P\n'
                  'if ! bash "$root/out/finalizer/$revision/images/finalize-image" "$image" "$profile" "$root/out/$profile-installer"; then\nfi\n'
                  'tar --sparse -C "$root/out/$profile-installer" -cf - . | zstd\n')
        result = extend(source)
        self.assertIn('size=32G', result)
        self.assertEqual(result.count('/src/scripts/prepare-root'), 1)
        self.assertEqual(result.count('/src/scripts/configure-root'), 1)
        self.assertIn('chroot "$mountroot" /usr/bin/mkinitcpio -P', result)
        with self.assertRaises(ValueError):
            extend(source.replace('size=6G', 'size=8G'))
        with self.assertRaises(ValueError):
            extend(source.replace('userdel -r alarm', 'userdel alarm'))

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

    def test_omarchy_mac_gates_touchid_rearm_on_sensor_device_node(self):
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
                'cat > "$dest/usr/bin/omarchy-mac-setup-system" <<\'EOF\'\n'
                'if "$root/usr/lib/omarchy-mac/wifi-supported" && [[ ! -f $marker ]]; then\n'
                '  enable_wifi\n'
                'fi\n'
                'EOF\n'
                'cat > "$dest/usr/lib/systemd/system/aurora-touchid-rearm@.service.d/50-omarchy-mac-touchid.conf" <<\'EOF\'\n'
                '[Unit]\n'
                'ConditionPathExists=/etc/omarchy-mac/touchid-on\n'
                'ConditionPathExists=/dev/sep-bio-rearm\n'
                'EOF\n'
            )
            env = dict(os.environ, OMARCHY_MAC_SOURCE=str(src), pkgdir=str(pkgdir))
            subprocess.run(['bash', '-euo', 'pipefail', '-c', f'source "{pkgbuild}" && package'],
                           env=env, check=True)
            dropin = (pkgdir / 'usr/lib/systemd/system/aurora-touchid-rearm@.service.d/50-omarchy-mac-touchid.conf').read_text()
            self.assertNotIn('/etc/omarchy-mac/touchid-on', dropin)
            self.assertIn('ConditionPathExists=/dev/sep-bio\n', dropin)
            self.assertIn('ConditionPathExists=/dev/sep-bio-rearm\n', dropin)
            # Upstream drift in the drop-in fails packaging loudly.
            (src / 'omarchy-mac/install').write_text(
                (src / 'omarchy-mac/install').read_text().replace(
                    'ConditionPathExists=/etc/omarchy-mac/touchid-on',
                    'ConditionPathExists=/etc/omarchy-mac/other-flag',
                )
            )
            pkgdir2 = Path(tmp) / 'pkg2'
            env2 = dict(os.environ, OMARCHY_MAC_SOURCE=str(src), pkgdir=str(pkgdir2))
            res = subprocess.run(['bash', '-euo', 'pipefail', '-c', f'source "{pkgbuild}" && package'],
                                 env=env2)
            self.assertNotEqual(res.returncode, 0)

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

    def test_package_workflow_fetches_full_history_and_stamps_monotonic_pkgrel(self):
        workflow = (ROOT / '.github/workflows/packages.yml').read_text()
        self.assertIn('scripts/pkgrel.py', workflow)
        build_section = workflow.split('\n  build:\n', 1)[1].split('\n  sign:\n', 1)[0]
        self.assertIn('fetch-depth: 0', build_section)
        build_script = (ROOT / 'scripts/build-packages').read_text()
        self.assertIn('scripts/pkgrel.py --repo "$root" --print-revision "$stage/build/aurora/packages"', build_script)
        self.assertIn('scripts/check-packages.py --expected-revision "$build_revision" out/packages', build_script)


if __name__ == '__main__':
    unittest.main()
