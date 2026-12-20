#!/usr/bin/env python3
"""Adapt aurora-platform's pinned image finalizer to Omarchy's Limine.

finalize-image writes /etc/aurora/image-layout and only then rebuilds the
initramfs, because aurora-root adds Aurora's first-boot root (conversion,
encryption, unlock) only once that file exists. boot.img's initramfs gets it.
Limine boots the UKI on the ESP instead, and configure-root built that UKI
before the file existed, so a fresh install booted without first-boot setup.

Two changes, each at an exact anchor so a new finalizer fails the build:
- mkinitcpio runs as /usr/bin/mkinitcpio: limine-mkinitcpio-hook's
  /usr/local/bin/mkinitcpio also runs limine-mkinitcpio, which refuses the
  image's uninitialized machine-id.
- after that rebuild, `boot image-setup` rebuilds the UKI and the hash its
  menu entry pins from the finished root, as configure-root first built them.
"""
import argparse
from pathlib import Path

MKINITCPIO = '  chroot "$scratch/root" mkinitcpio -P\n'
LIMINE = ('    chroot "$scratch/root" /usr/lib/aurora/aurora-limine-update --no-clean\n'
          '  fi\n')
UKI = ('  # omarchy-aurora: Limine boots ESP:/EFI/Linux/omarchy_linux-aurora.efi, which\n'
       '  # configure-root built before /etc/aurora/image-layout existed. Rebuild it and\n'
       "  # its menu hash from this root, so its initramfs carries Aurora's first boot.\n"
       '  chroot "$scratch/root" /usr/lib/omarchy-aurora/boot image-setup\n')


def extend(text):
    if text.count(MKINITCPIO) != 1:
        raise ValueError('finalizer initramfs boundary changed')
    text = text.replace(MKINITCPIO, '  chroot "$scratch/root" /usr/bin/mkinitcpio -P\n', 1)
    if text.count(LIMINE) != 1:
        raise ValueError('finalizer Limine refresh boundary changed')
    return text.replace(LIMINE, LIMINE + UKI, 1)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('finalizer', type=Path)
    path = parser.parse_args().finalizer
    path.write_text(extend(path.read_text()))
