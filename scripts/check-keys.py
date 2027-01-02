#!/usr/bin/env python3
"""Fail an image build whose finished root carries a private key.

check-keys.py ROOT, the root filesystem as the installer writes it: the same
check as alarm-aurora's check-basics.py --keys-root.
"""
import os
from pathlib import Path, PurePosixPath
import re
import stat
import sys

# Keys are made on each Mac, never in the image. Private keys in PEM form are
# found by content; these known ones have no such mark.
KEY_FILES = ('etc/brlapi.key', 'etc/ssh/ssh_host_*_key', 'etc/pacman.d/gnupg/private-keys-v1.d/*',
             'var/lib/NetworkManager/secret_key', 'var/lib/systemd/credential.secret',
             'var/lib/systemd/random-seed')
PRIVATE_KEY = re.compile(rb'-----BEGIN ([A-Z0-9]+ )*PRIVATE KEY')
# ImageMagick's file type table names the PEM header.
KEYS_ALLOWED = ('etc/ImageMagick-*/mime.xml',)
# Flatpak's content is the same downloaded files on every system.
KEYS_SKIPPED = ('var/lib/flatpak',)


def check_keys(base):
    """No private key made during the build is in the image."""
    found = {str(path.relative_to(base)) for pattern in KEY_FILES for path in base.glob(pattern)}
    for top in ('etc', 'var', 'root', 'home'):
        for directory, directories, files in os.walk(base / top):
            here = Path(directory).relative_to(base)
            directories[:] = [name for name in directories if str(here / name) not in KEYS_SKIPPED]
            for name in files:
                path = Path(directory, name)
                if not stat.S_ISREG(path.lstat().st_mode):
                    continue
                with path.open('rb') as stream:
                    if PRIVATE_KEY.search(stream.read(1 << 20)):
                        found.add(str(here / name))
    found = sorted(name for name in found
                   if not any(PurePosixPath(name).match(pattern) for pattern in KEYS_ALLOWED))
    if found:
        return 'private keys made during the build: ' + ', '.join('/' + name for name in found)
    return None


if __name__ == '__main__':
    problem = check_keys(Path(sys.argv[1]))
    print(f'keys: {"FAIL: " + problem if problem else "ok"}')
    sys.exit(1 if problem else 0)
