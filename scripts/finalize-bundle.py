#!/usr/bin/env python3
"""Bind the finalized ALARM filesystem contract to the Omarchy profile."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys

ROOT = Path(__file__).resolve().parents[1]
# Place the ESP and small metadata first in the tar stream so streaming
# qualification (scripts/check-esp.py --bundle) stops early before boot.img
# and the multi-GiB root.img.
PRIORITY_MEMBERS = ('esp', 'image-layout', 'image.json')


def ordered_members(bundle):
    """Return top-level relative paths placing ESP/metadata before disk images."""
    names = sorted(entry.name for entry in Path(bundle).iterdir())
    first = [name for name in PRIORITY_MEMBERS if name in names]
    rest = [name for name in names if name not in first]
    small = [name for name in rest if not name.endswith('.img')]
    images = [name for name in rest if name.endswith('.img')]
    return ['./' + name for name in (*first, *small, *images)]


def finalize(bundle):
    bundle = Path(bundle)
    path = bundle / 'image.json'
    image = json.loads(path.read_text())
    if image['installation_profile'] != 'arch-minimal' or image['layout_kind'] != 'alarm-btrfs-v1':
        raise ValueError('unexpected base filesystem contract')
    image['installation_profile'] = 'omarchy-hyprland'
    path.write_text(json.dumps(image, indent=2) + '\n')
    for name in ['hardware-versions.json', 'desktop-package-plan.json']:
        shutil.copyfile(ROOT / 'out' / name, bundle / name)
    lock = (ROOT / 'sources.lock.json').read_bytes()
    (bundle / 'omarchy-provenance.json').write_text(json.dumps({
        'schema': 1, 'profile': image['installation_profile'],
        'sources_lock_sha256': hashlib.sha256(lock).hexdigest(),
        'sources': json.loads(lock), 'image_source': os.environ.get('GITHUB_SHA'),
        'overlay_snapshot': os.environ['OMARCHY_OVERLAY_SNAPSHOT']}, indent=2) + '\n')


def tar_stream(bundle):
    """Stream the bundle as a sparse tar archive with ESP/metadata first."""
    members = ordered_members(bundle)
    if not members:
        raise ValueError(f'empty bundle directory: {bundle}')
    os.execvp('tar', ['tar', '--sparse', '--sort=name', '-C', str(bundle), '-cf', '-', '--', *members])


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--tar-stream', action='store_true',
                        help='emit a sparse tar stream on stdout with ESP and metadata before disk images')
    parser.add_argument('bundle', type=Path)
    args = parser.parse_args(argv)
    if args.tar_stream:
        tar_stream(args.bundle)
    else:
        finalize(args.bundle)


if __name__ == '__main__':
    main()
