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
    script = runtime / 'bin/omarchy-system-wait-drm'
    text = script.read_text()
    legacy = (
        'for fb in "$SIMPLEFB_DIR"/simple-framebuffer.*; do\n'
        '  udevadm wait --timeout=5 --removed "$fb" || true\n'
        'done'
    )
    if text.count(legacy) == 1:
        replace(script, legacy,
                'for fb in "$SIMPLEFB_DIR"/*; do\n'
                '  [[ -L $fb && ${fb##*/} != module ]] || continue\n'
                '  udevadm wait --timeout=5 --removed "$fb" || true\n'
                'done')
        return
    array_assign = 'simplefb=("$SIMPLEFB_DIR"/simple-framebuffer.*)'
    array_loop = (
        'for fb in "${simplefb[@]}"; do\n'
        '  udevadm wait --timeout=5 --removed "$fb" || true\n'
        'done'
    )
    if text.count(array_assign) == 1 and text.count(array_loop) == 1:
        replace(script, array_assign,
                'simplefb=()\n'
                'for fb in "$SIMPLEFB_DIR"/*; do\n'
                '  [[ -L $fb && ${fb##*/} != module ]] || continue\n'
                '  simplefb+=("$fb")\n'
                'done')
        return
    raise ValueError(f'upstream contract changed: {script}: simple-framebuffer wait')


def patch_software_desktop(runtime):
    splash = runtime / 'default/splash'
    selector = '/usr/lib/omarchy-aurora/desktop-session'

    def wrap_exec(name, candidates):
        path = splash / name
        text = path.read_text()
        matched = [cmd for cmd in candidates if text.count(f'exec {cmd}') == 1]
        if len(matched) != 1:
            raise ValueError(f'upstream contract changed: {path}: exec command')
        command = matched[0]
        # Keep greetd's generated commands, user selection and PAM unchanged.
        # omarchy-settings can also be installed without omarchy-aurora.
        replace(path, f'exec {command}',
                f'if [[ -x {selector} ]]; then\n'
                f'  exec {selector} {name} {command}\n'
                f'fi\n'
                f'exec {command}')

    wrap_exec('greeter', (
        'systemd-cat --identifier=omarchy-greeter Hyprland --config /usr/share/omarchy/default/splash/greeter.lua',
    ))
    wrap_exec('login-session', (
        'systemd-cat --identifier=omarchy-session uwsm start -g -1 -e -D Hyprland hyprland.desktop',
        'systemd-cat --identifier=omarchy-session omarchy-system-session start',
    ))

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
    # helper and the terminal setup script (consolidated into
    # bin/omarchy-security-fingerprint on 4.7/quattro).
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

    legacy_terminal = runtime / 'bin/omarchy-setup-security-fingerprint'
    consolidated_terminal = runtime / 'bin/omarchy-security-fingerprint'
    if legacy_terminal.is_file():
        terminal, indent = legacy_terminal, ''
    elif consolidated_terminal.is_file():
        terminal, indent = consolidated_terminal, '  '
    else:
        raise ValueError(f'upstream contract changed: {legacy_terminal}: fingerprint terminal script missing')

    replace(terminal,
            f'{indent}packages=(libfprint-git fprintd usbutils)',
            f'{indent}packages=()')
    replace(terminal,
            f'{indent}libfprint_owner=$(pacman -Qqo /usr/lib/libfprint-2.so.2 2>/dev/null || true)\n'
            f'{indent}if [[ -n $libfprint_owner && $libfprint_owner != "libfprint" && $libfprint_owner != "libfprint-git" ]]; then\n'
            f'{indent}  echo -e "\\e[33mlibfprint is provided by $libfprint_owner; keeping it and skipping libfprint-git.\\e[0m"\n'
            f'{indent}  packages=(fprintd usbutils)\n'
            f'{indent}fi',
            f'{indent}libfprint_owner=$(pacman -Qqo /usr/lib/libfprint-2.so.2 2>/dev/null || true)\n'
            f'{indent}if [[ -n $libfprint_owner && $libfprint_owner != "libfprint" && $libfprint_owner != "libfprint-git" ]]; then\n'
            f'{indent}  echo -e "\\e[33mlibfprint is provided by $libfprint_owner; keeping it and skipping libfprint-git.\\e[0m"\n'
            f'{indent}else\n'
            f'{indent}  packages+=(libfprint-git)\n'
            f'{indent}fi\n'
            f'{indent}fprintd_owner=$(pacman -Qqo /usr/bin/fprintd-enroll 2>/dev/null || true)\n'
            f'{indent}if [[ -n $fprintd_owner && $fprintd_owner != "fprintd" ]]; then\n'
            f'{indent}  echo -e "\\e[33mfprintd is provided by $fprintd_owner; keeping it and skipping fprintd.\\e[0m"\n'
            f'{indent}else\n'
            f'{indent}  packages+=(fprintd)\n'
            f'{indent}fi\n'
            f'{indent}packages+=(usbutils)')


def patch_pacman_channels(runtime):
    pacman_helper = runtime / 'install/helpers/pacman.sh'
    replace(pacman_helper,
            'omarchy_pacman_templates() {\n',
            'omarchy_pacman_templates() {\n'
            '  if [[ ${1:-} == aarch64-apple && -d /usr/share/omarchy-aurora/pacman ]]; then\n'
            '    echo /usr/share/omarchy-aurora/pacman\n'
            '    return\n'
            '  fi\n')
    replace(pacman_helper,
            'omarchy_pacman_default_channel() {\n',
            'omarchy_pacman_default_channel() {\n'
            '  if [[ ${1:-} == aarch64-apple && -f /usr/share/omarchy-aurora/pacman/pacman-stable.conf ]]; then\n'
            '    echo stable\n'
            '    return\n'
            '  fi\n')

    # Aurora uses Arch Linux ARM mirrors rather than Omarchy's mirror hosts and
    # publishes its release track at aurorasilicon.org/omarchy-aurora/testing/
    # and its opt-in dev track at aurorasilicon.org/omarchy-aurora/dev/. Report
    # the active channel from /etc/pacman.conf on Aurora so both
    # omarchy-version-channel and omarchy-channel-current resolve cleanly.
    version_channel = runtime / 'bin/omarchy-version-channel'
    replace(version_channel,
            "if grep -Eq '^[[:space:]]*Server[[:space:]]*=[[:space:]]*https://pkgs\\.omarchy\\.org/stable/' /etc/pacman.conf; then\n"
            '  pkgs="stable"\n'
            "elif grep -Eq '^[[:space:]]*Server[[:space:]]*=[[:space:]]*https://pkgs\\.omarchy\\.org/rc/' /etc/pacman.conf; then\n"
            '  pkgs="rc"\n'
            "elif grep -Eq '^[[:space:]]*Server[[:space:]]*=[[:space:]]*https://pkgs\\.omarchy\\.org/edge/' /etc/pacman.conf; then\n"
            '  pkgs="edge"\n'
            'else\n'
            '  pkgs="unknown"\n'
            'fi\n',
            "if grep -Eq '^[[:space:]]*Server[[:space:]]*=[[:space:]]*https://aurorasilicon\\.org/omarchy-aurora/dev/' /etc/pacman.conf; then\n"
            '  pkgs="edge"\n'
            "elif grep -Eq '^[[:space:]]*Server[[:space:]]*=[[:space:]]*https://pkgs\\.omarchy\\.org/rc/' /etc/pacman.conf; then\n"
            '  pkgs="rc"\n'
            "elif grep -Eq '^[[:space:]]*Server[[:space:]]*=[[:space:]]*https://aurorasilicon\\.org/omarchy-aurora/testing/' /etc/pacman.conf; then\n"
            '  pkgs="stable"\n'
            "elif grep -Eq '^[[:space:]]*Server[[:space:]]*=[[:space:]]*https://pkgs\\.omarchy\\.org/stable/' /etc/pacman.conf; then\n"
            '  pkgs="stable"\n'
            "elif grep -Eq '^[[:space:]]*Server[[:space:]]*=[[:space:]]*https://pkgs\\.omarchy\\.org/edge/' /etc/pacman.conf; then\n"
            '  pkgs="edge"\n'
            'else\n'
            '  pkgs="unknown"\n'
            'fi\n')
    replace(version_channel,
            'if [[ $mirror == $pkgs ]]; then\n',
            'if [[ $mirror == "unknown" && $pkgs != "unknown" ]] && '
            "grep -Eq '^[[:space:]]*Server[[:space:]]*=[[:space:]]*https://aurorasilicon\\.org/omarchy-aurora/' /etc/pacman.conf; then\n"
            '  mirror=$pkgs\n'
            'fi\n\n'
            'if [[ $mirror == $pkgs ]]; then\n')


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


def prepare(runtime, lock_path=ROOT / 'sources.lock.json'):
    lock = json.loads(Path(lock_path).read_text())
    revision = subprocess.check_output(['git', '-c', 'safe.directory=' + str(runtime.resolve()), '-C', str(runtime), 'rev-parse', 'HEAD'], text=True).strip()
    if revision != lock['omarchy']['commit']:
        raise ValueError('runtime is not the pinned Omarchy source')
    patch_pacman_channels(runtime)
    replace(runtime / 'bin/omarchy-lifecycle-dispatch',
            'implementation=/usr/lib/omarchy/mac-boot\n    package=omarchy-mac-boot',
            'implementation=/usr/lib/omarchy/aurora-boot\n    package=omarchy-aurora')
    patch_boot_backend(runtime)
    patch_wait_drm(runtime)
    patch_software_desktop(runtime)
    patch_fingerprint_vendor_fprintd(runtime)
    (runtime / 'version').write_text(lock['version'] + '\n')
    print('Prepared Aurora boot-provider and repository integration in the pinned runtime')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--lock', type=Path, default=ROOT / 'sources.lock.json',
                        help='lock file recording the pinned Omarchy commit and version')
    parser.add_argument('runtime', type=Path)
    args = parser.parse_args()
    prepare(args.runtime, lock_path=args.lock)
