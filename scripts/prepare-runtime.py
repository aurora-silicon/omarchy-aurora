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
    # On an Apple Silicon Mac, Omarchy manages Limine's boot images only once
    # omarchy-aurora's takeover activated it (limine-apple-gate's test). Until
    # then the Mac keeps the loader it boots, and no package hook writes the ESP.
    replace(runtime / 'bin/omarchy-boot-backend',
            'has_limine() { omarchy-cmd-present limine-entry-tool; }',
            'has_limine() {\n'
            '  omarchy-cmd-present limine-entry-tool || return 1\n'
            '  [[ -x /usr/share/libalpm/scripts/limine-apple-gate ]] && /usr/share/libalpm/scripts/limine-apple-gate --mac || return 0\n'
            '  [[ -e /var/lib/omarchy/limine.enabled && -f /etc/default/limine ]]\n'
            '}')
    patch_wait_drm(runtime)
    (runtime / 'version').write_text(lock['version'] + '\n')
    print('Prepared Aurora boot-provider and repository integration in the pinned runtime')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('runtime', type=Path)
    prepare(parser.parse_args().runtime)
