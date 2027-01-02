#!/usr/bin/env python3
"""Apply the bounded Aurora integration to the pinned Omarchy runtime."""
import argparse
import json
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[1]


def replace(path, old, new):
    text = path.read_text()
    if text.count(old) != 1:
        raise ValueError(f'upstream contract changed: {path}: {old!r}')
    path.write_text(text.replace(old, new, 1))


def patch_wait_drm(runtime):
    # On Device-Tree platforms (including Apple Silicon), simple-framebuffer
    # platform devices are named <addr>.framebuffer rather than
    # simple-framebuffer.<n>. Wait on every bound device symlink under
    # $SIMPLEFB_DIR (skipping the driver's module symlink and non-symlink
    # attributes) so both ACPI/EFI and Device-Tree simpledrm handoffs settle
    # before the display manager starts.
    replace(runtime / 'bin/omarchy-system-wait-drm',
            'for fb in "$SIMPLEFB_DIR"/simple-framebuffer.*; do\n'
            '  udevadm wait --timeout=5 --removed "$fb" || true\n'
            'done',
            'for fb in "$SIMPLEFB_DIR"/*; do\n'
            '  [[ -L $fb && ${fb##*/} != module ]] || continue\n'
            '  udevadm wait --timeout=5 --removed "$fb" || true\n'
            'done')


def patch_software_desktop(runtime):
    splash = runtime / 'default/splash'
    selector = '/usr/lib/omarchy-aurora/desktop-session'
    for name, command in (
        ('greeter', 'systemd-cat --identifier=omarchy-greeter Hyprland --config /usr/share/omarchy/default/splash/greeter.lua'),
        ('login-session', 'systemd-cat --identifier=omarchy-session uwsm start -g -1 -e -D Hyprland hyprland.desktop'),
    ):
        # Keep greetd's generated commands, user selection and PAM unchanged.
        # omarchy-settings can also be installed without omarchy-aurora.
        replace(splash / name, f'exec {command}',
                f'if [[ -x {selector} ]]; then\n'
                f'  exec {selector} {name} {command}\n'
                f'fi\n'
                f'exec {command}')

    greeter = splash / 'ui/greeter.qml'
    replace(greeter,
            '  readonly property string user: Quickshell.env("OMARCHY_GREETER_USER") ?? ""\n',
            '  readonly property string user: Quickshell.env("OMARCHY_GREETER_USER") ?? ""\n'
            '  readonly property bool underSway: !!Quickshell.env("SWAYSOCK")\n')
    replace(greeter,
            '      switchLayout.command = ["hyprctl", "switchxkblayout", "all", String(index)]',
            '      switchLayout.command = underSway\n'
            '        ? ["swaymsg", "input", "type:keyboard", "xkb_switch_layout", String(index)]\n'
            '        : ["hyprctl", "switchxkblayout", "all", String(index)]')
    replace(greeter,
            '    command: ["hyprctl", "eval", "hl.config({ cursor = { invisible = false } })"]',
            '    command: root.underSway\n'
            '      ? ["swaymsg", "seat", "*", "hide_cursor", "3000"]\n'
            '      : ["hyprctl", "eval", "hl.config({ cursor = { invisible = false } })"]')


def patch_fingerprint_vendor_fprintd(runtime):
    # Upstream's fingerprint setup already preserves a vendor libfprint fork
    # (detected via ownership of /usr/lib/libfprint-2.so.2), but still includes
    # literal `fprintd` in `packages=(fprintd usbutils)`. Even when a vendor
    # fprintd package (such as `fprintd-aurora`) satisfies `pacman -Q fprintd`
    # via `provides=("fprintd=...")`, any other missing package in the list
    # (such as `usbutils`) causes `omarchy-pkg-missing` to invoke
    # `pacman -S --needed --ask 4 -- fprintd usbutils`, where the literal
    # `fprintd` target pulls in stock `fprintd` and conflicts with the vendor
    # stack. Mirror the libfprint ownership check for fprintd in both the panel
    # helper and the terminal setup script.
    enroll = runtime / 'bin/omarchy-setup-security-fingerprint-enroll'
    replace(enroll,
            '  local packages=(libfprint-git fprintd usbutils) libfprint_owner duplicate_check=0 attempt status',
            '  local packages=() libfprint_owner fprintd_owner duplicate_check=0 attempt status')
    replace(enroll,
            '  libfprint_owner=$(pacman -Qqo /usr/lib/libfprint-2.so.2 2>/dev/null || true)\n'
            '  if [[ -n $libfprint_owner && $libfprint_owner != "libfprint" && $libfprint_owner != "libfprint-git" ]]; then\n'
            '    packages=(fprintd usbutils)\n'
            '  fi',
            '  libfprint_owner=$(pacman -Qqo /usr/lib/libfprint-2.so.2 2>/dev/null || true)\n'
            '  if [[ -z $libfprint_owner || $libfprint_owner == "libfprint" || $libfprint_owner == "libfprint-git" ]]; then\n'
            '    packages+=(libfprint-git)\n'
            '  fi\n'
            '  fprintd_owner=$(pacman -Qqo /usr/bin/fprintd-enroll 2>/dev/null || true)\n'
            '  if [[ -z $fprintd_owner || $fprintd_owner == "fprintd" ]]; then\n'
            '    packages+=(fprintd)\n'
            '  fi\n'
            '  packages+=(usbutils)')

    terminal = runtime / 'bin/omarchy-setup-security-fingerprint'
    replace(terminal,
            'packages=(libfprint-git fprintd usbutils)',
            'packages=()')
    replace(terminal,
            'libfprint_owner=$(pacman -Qqo /usr/lib/libfprint-2.so.2 2>/dev/null || true)\n'
            'if [[ -n $libfprint_owner && $libfprint_owner != "libfprint" && $libfprint_owner != "libfprint-git" ]]; then\n'
            '  echo -e "\\e[33mlibfprint is provided by $libfprint_owner; keeping it and skipping libfprint-git.\\e[0m"\n'
            '  packages=(fprintd usbutils)\n'
            'fi',
            'libfprint_owner=$(pacman -Qqo /usr/lib/libfprint-2.so.2 2>/dev/null || true)\n'
            'if [[ -n $libfprint_owner && $libfprint_owner != "libfprint" && $libfprint_owner != "libfprint-git" ]]; then\n'
            '  echo -e "\\e[33mlibfprint is provided by $libfprint_owner; keeping it and skipping libfprint-git.\\e[0m"\n'
            'else\n'
            '  packages+=(libfprint-git)\n'
            'fi\n'
            'fprintd_owner=$(pacman -Qqo /usr/bin/fprintd-enroll 2>/dev/null || true)\n'
            'if [[ -n $fprintd_owner && $fprintd_owner != "fprintd" ]]; then\n'
            '  echo -e "\\e[33mfprintd is provided by $fprintd_owner; keeping it and skipping fprintd.\\e[0m"\n'
            'else\n'
            '  packages+=(fprintd)\n'
            'fi\n'
            'packages+=(usbutils)')


def patch_boot_backend(runtime):
    # On an Apple Silicon Mac, Omarchy manages Limine's boot images only once
    # omarchy-aurora's takeover activated it (limine-apple-gate's test: both
    # limine.enabled and /etc/default/limine exist). Until then the Mac keeps
    # the loader it boots, and no package hook writes the ESP.
    backend = runtime / 'bin/omarchy-boot-backend'
    text = backend.read_text()
    legacy_has_limine = 'has_limine() { omarchy-cmd-present limine-entry-tool; }'
    upstream_has_limine = (
        'has_limine() {\n'
        '  omarchy-cmd-present limine-entry-tool || return 1\n'
        '  if omarchy-hw-aarch64-apple; then\n'
        '    [[ -e $limine_gate || -L $limine_gate ]]\n'
        '  else\n'
        '    return 0\n'
        '  fi\n'
        '}'
    )
    if text.count(legacy_has_limine) == 1:
        replace(backend,
                legacy_has_limine,
                'has_limine() {\n'
                '  omarchy-cmd-present limine-entry-tool || return 1\n'
                '  [[ -x /usr/share/libalpm/scripts/limine-apple-gate ]] && /usr/share/libalpm/scripts/limine-apple-gate --mac || return 0\n'
                '  [[ -e /var/lib/omarchy/limine.enabled && -f /etc/default/limine ]]\n'
                '}')
        return
    if text.count(upstream_has_limine) == 1:
        replace(backend,
                upstream_has_limine,
                'has_limine() {\n'
                '  omarchy-cmd-present limine-entry-tool || return 1\n'
                '  if omarchy-hw-aarch64-apple; then\n'
                '    local limine_default=${OMARCHY_LIMINE_DEFAULT:-/etc/default/limine}\n'
                '    [[ -f $limine_gate && ! -L $limine_gate && -f $limine_default && ! -L $limine_default ]]\n'
                '  else\n'
                '    return 0\n'
                '  fi\n'
                '}')
        return
    raise ValueError(f'upstream contract changed: {backend}: has_limine()')


def patch_update_download_resilience(runtime):
    # Large Aurora packages (>100 MiB such as aurora-flatpak-gl and
    # mesa-aurora-fex-guest) can exceed libalpm's hardcoded 10 s low-speed
    # timeout on cold CDN/edge cache misses or brief Wi-Fi stalls, aborting
    # `omarchy update` with "Operation too slow". Relax libalpm's download
    # timeout in the update pacman wrappers and add bounded retries on
    # transient download failures while keeping conflict handling unchanged.
    replace(runtime / 'bin/omarchy-update-pacman',
            'exec sudo env "${env_args[@]}" "${scope[@]}" pacman "$@"',
            'exec sudo env "${env_args[@]}" "${scope[@]}" pacman --disable-download-timeout "$@"')

    keyring = runtime / 'bin/omarchy-update-keyring'
    replace(keyring,
            '  sudo pacman -Sy\n',
            '  sudo pacman --disable-download-timeout -Sy\n')
    replace(keyring,
            '  sudo pacman -Sy --noconfirm >/dev/null\n',
            '  sudo pacman --disable-download-timeout -Sy --noconfirm >/dev/null\n')
    replace(keyring,
            'sudo pacman "$sync_flag" --needed --noconfirm "${keyrings[@]}"',
            'sudo pacman --disable-download-timeout "$sync_flag" --needed --noconfirm "${keyrings[@]}"')

    system_pkgs = runtime / 'bin/omarchy-update-system-pkgs'
    text = system_pkgs.read_text()
    variants = (
        (
            'if LC_ALL=C omarchy-update-pacman -Syu --noconfirm \\\n'
            '  --overwrite \'/usr/share/omarchy/*\' 2>"$errors"; then\n'
            '  cat "$errors" >&2\n'
            '  exit 0\n'
            'fi\n'
            'cat "$errors" >&2',
            'LC_ALL=C omarchy-update-pacman -Syu --noconfirm \\\n'
            '    --overwrite \'/usr/share/omarchy/*\'',
        ),
        (
            'if LC_ALL=C omarchy-update-pacman -Syu --noconfirm \\\n'
            '  --overwrite \'/usr/share/omarchy/*\' "${also[@]}" 2>"$errors"; then\n'
            '  cat "$errors" >&2\n'
            '  exit 0\n'
            'fi\n'
            'cat "$errors" >&2',
            'LC_ALL=C omarchy-update-pacman -Syu --noconfirm \\\n'
            '    --overwrite \'/usr/share/omarchy/*\' "${also[@]}"',
        ),
    )
    for old_block, cmd in variants:
        if text.count(old_block) == 1:
            retry_block = (
                'download_attempts=${OMARCHY_UPDATE_DOWNLOAD_ATTEMPTS:-3}\n'
                '[[ $download_attempts =~ ^[1-9][0-9]*$ ]] || download_attempts=3\n'
                'download_backoff=${OMARCHY_UPDATE_DOWNLOAD_BACKOFF:-10}\n'
                '[[ $download_backoff =~ ^[0-9]+$ ]] || download_backoff=10\n'
                'attempt=1\n'
                'while :; do\n'
                '  : >"$errors"\n'
                f'  if {cmd} 2>"$errors"; then\n'
                '    cat "$errors" >&2\n'
                '    exit 0\n'
                '  fi\n'
                '  cat "$errors" >&2\n'
                '  if (( attempt < download_attempts )) &&\n'
                '    grep -Eq \'failed to retrieve some files|download library error\' "$errors" &&\n'
                '    ! grep -Eq \'exists in filesystem|unresolvable package conflicts detected\' "$errors"; then\n'
                '    wait_sec=$((attempt * download_backoff))\n'
                '    echo -e "\\e[33m\\nPackage download interrupted (attempt $attempt of $download_attempts); retrying in ${wait_sec}s...\\e[0m" >&2\n'
                '    if (( wait_sec > 0 )); then\n'
                '      sleep "$wait_sec"\n'
                '    fi\n'
                '    attempt=$((attempt + 1))\n'
                '    continue\n'
                '  fi\n'
                '  break\n'
                'done'
            )
            replace(system_pkgs, old_block, retry_block)
            return
    raise ValueError(f'upstream contract changed: {system_pkgs}: omarchy-update-pacman -Syu block')


def prepare(runtime):
    lock = json.loads((ROOT / 'sources.lock.json').read_text())
    revision = subprocess.check_output(['git', '-c', 'safe.directory=' + str(runtime.resolve()), '-C', str(runtime), 'rev-parse', 'HEAD'], text=True).strip()
    if revision != lock['omarchy']['commit']:
        raise ValueError('runtime is not the pinned Omarchy source')
    replace(runtime / 'install/helpers/pacman.sh',
            'omarchy_pacman_templates() {\n',
            'omarchy_pacman_templates() {\n'
            '  if [[ ${1:-} == aarch64-apple && -d /usr/share/omarchy-aurora/pacman ]]; then\n'
            '    echo /usr/share/omarchy-aurora/pacman\n'
            '    return\n'
            '  fi\n')
    replace(runtime / 'bin/omarchy-lifecycle-dispatch',
            'implementation=/usr/lib/omarchy/mac-boot\n    package=omarchy-mac-boot',
            'implementation=/usr/lib/omarchy/aurora-boot\n    package=omarchy-aurora')
    patch_boot_backend(runtime)
    patch_wait_drm(runtime)
    patch_software_desktop(runtime)
    patch_fingerprint_vendor_fprintd(runtime)
    patch_update_download_resilience(runtime)
    (runtime / 'version').write_text(lock['version'] + '\n')
    print('Prepared Aurora boot-provider and repository integration in the pinned runtime')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('runtime', type=Path)
    prepare(parser.parse_args().runtime)
