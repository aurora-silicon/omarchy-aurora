#!/usr/bin/env python3
"""Resolve the Omarchy desktop while keeping Aurora's hardware providers."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
ALIASES = {
    'nvim': 'neovim', 'dotnet-runtime': 'dotnet-runtime-bin',
    'omarchy-power-profiles-daemon': 'power-profiles-daemon',
    'linux': 'linux-aurora', 'linux-aarch64': 'linux-aurora', 'linux-asahi': 'linux-aurora',
    'linux-headers': 'linux-aurora-headers', 'linux-asahi-headers': 'linux-aurora-headers',
    'm1n1': 'aura', 'm1n1-aurora': 'aura', 'uboot-asahi': 'uboot-aurora',
    'mesa': 'mesa-aurora', 'vulkan-asahi': 'vulkan-aurora',
    'asahi-audio': 'aurora-audio', 'alsa-ucm-conf-asahi': 'alsa-ucm-conf-aurora',
    'asahi-bless': 'aurora-bless', 'libva-v4l2_request-avd': 'libva-v4l2-request-avd',
    'upower': 'upower-aurora', 'networkmanager': 'networkmanager-aurora',
    'omarchy-mac-boot': 'omarchy-aurora',
    # Arch's ex-vi-compat replaces the legacy vi package (Replaces: vi).
    'vi': 'ex-vi-compat',
}
# Aurora's boot provider (omarchy-aurora) brings Limine; omarchy-mac-boot's
# first-boot and encryption stack stays out.
EXCLUDED_BOOT = {'omarchy-first-boot', 'omarchy-apple-boot'}
# ALARM's FFmpeg follows the libplacebo ABI in its Extra repository.
# Select it in the same transaction as the desktop's multimedia consumers.
ALARM_DESKTOP = {'ffmpeg'}
OVERLAY = {'omarchy', 'omarchy-settings', 'omarchy-mac', 'omarchy-aurora'}


def targets(names, hardware, providers=None):
    providers = providers or {}
    result, excluded = [], []
    for original in names:
        if original in EXCLUDED_BOOT:
            excluded.append(original)
            continue
        name = ALIASES.get(original, original if original in hardware else providers.get(original, original))
        if name in hardware:
            name = 'aurora/' + name
        elif name in ALARM_DESKTOP:
            name = 'extra/' + name
        elif name in OVERLAY:
            name = 'omarchy-aurora/' + name
        if name not in result:
            result.append(name)
    return result, excluded


def plan(defaults):
    hardware = {p['name'] for p in json.loads((ROOT / 'sources/alarm-manifest.json').read_text())['packages']}
    provider_data = json.loads((ROOT / 'sources/alarm-providers.json').read_text())
    lock = json.loads((ROOT / 'sources.lock.json').read_text())
    if (provider_data['database_sha256'] != lock['alarm']['package_database_sha256']
            or provider_data['snapshot'] != lock['alarm']['snapshot']
            or not set(provider_data['providers'].values()) <= hardware):
        raise ValueError('hardware provider table differs from the pinned signed snapshot')
    names = defaults + sorted(ALARM_DESKTOP)
    install, excluded = targets(names, hardware, provider_data['providers'])
    return {'install': install, 'replaced': ALIASES, 'hardware_providers': provider_data,
            'excluded_boot_stack': excluded}


def live_targets(share):
    installed = json.loads((share / 'omarchy-aurora/sources.lock.json').read_text())
    current = json.loads((ROOT / 'sources.lock.json').read_text())
    if ({k: v for k, v in installed.items() if k != 'alarm'}
            != {k: v for k, v in current.items() if k != 'alarm'}):
        raise ValueError('use the checkout matching the installed Omarchy Aurora package')
    runtime = share / 'omarchy'
    defaults = subprocess.check_output(
        [str(runtime / 'bin/omarchy-pkg-defaults'), 'aarch64-apple'],
        env=dict(os.environ, OMARCHY_PATH=str(runtime)), text=True).splitlines()
    if not defaults or any(not re.fullmatch(r'[a-zA-Z0-9@_+][a-zA-Z0-9@_.+-]*', name)
                           for name in defaults):
        raise ValueError('invalid desktop package list')
    return plan(defaults + ['snapper', 'foot'])['install']


def find_missing(root, packages, runner=subprocess.run, batch_size=256):
    """Return packages that `pacman -Si` reports unavailable in `root`, in order."""
    if not packages:
        return []

    def probe(batch):
        return runner(
            ['chroot', str(root), 'pacman', '-Si', '--', *batch],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        ).returncode == 0

    def locate(batch):
        if not batch or probe(batch):
            return []
        if len(batch) == 1:
            return list(batch)
        mid = len(batch) // 2
        return locate(batch[:mid]) + locate(batch[mid:])

    missing = []
    for start in range(0, len(packages), batch_size):
        missing.extend(locate(packages[start:start + batch_size]))
    return missing


if __name__ == '__main__':
    if sys.argv[1:] == ['--live']:
        print(*live_targets(Path('/usr/share')), sep='\n')
        sys.exit(0)
    root, defaults, output = map(Path, sys.argv[1:])
    result = plan(defaults.read_text().splitlines())
    missing = find_missing(root, result['install'])
    if missing:
        raise ValueError('Omarchy desktop packages unavailable: ' + ', '.join(missing))
    output.write_text(json.dumps(result, indent=2) + '\n')
