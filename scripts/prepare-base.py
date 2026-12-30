#!/usr/bin/env python3
"""Extend the immutable ALARM producer without forking its hardware recipes."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import shutil

ROOT = Path(__file__).resolve().parents[1]


def extend(text):
    if text.count('size=6G\n') != 1:
        raise ValueError('ALARM image capacity boundary changed')
    text = text.replace('size=6G\n', 'size=32G\n', 1)
    # Isolate /var/lib/docker in its own top-level Btrfs subvolume so container
    # layer churn stays outside Snapper snapshots of the root subvolume.
    anchor = 'btrfs subvolume create "$mountroot/home"\n'
    if text.count(anchor) != 1:
        raise ValueError('ALARM subvolume boundary changed')
    text = text.replace(anchor,
                        anchor + 'btrfs subvolume create "$mountroot/docker"\n', 1)
    anchor = 'chroot "$mountroot" userdel -r alarm\n'
    if text.count(anchor) != 1:
        raise ValueError('ALARM package/owner boundary changed')
    text = text.replace(anchor,
                        'bash /src/scripts/prepare-root "$mountroot"\n' + anchor, 1)
    anchor = 'if [[ $profile == arch-kde ]]; then\n'
    if text.count(anchor) != 2:
        raise ValueError('ALARM desktop boundary changed')
    text = text.replace(anchor,
                        'bash /src/scripts/configure-root "$mountroot"\n' + anchor, 1)
    # Mount docker at /var/lib/docker with the same Btrfs options as root/home
    # (keeping CoW and compress=zstd:1 for Docker overlayfs compatibility).
    anchor = (
        "printf 'UUID=%s / btrfs subvol=root,compress=zstd:1 0 0\\n"
        "UUID=%s /home btrfs subvol=home,compress=zstd:1 0 0\\n"
        "UUID=%s /boot ext4 defaults 0 2\\n"
        "UUID=%s /boot/efi vfat umask=0077 0 2\\n' "
        '"$root_uuid" "$root_uuid" "$boot_uuid" "$efi_uuid" > "$mountroot/etc/fstab"\n'
    )
    if text.count(anchor) != 1:
        raise ValueError('ALARM fstab boundary changed')
    text = text.replace(
        anchor,
        'mkdir -p "$mountroot/var/lib/docker"\n'
        "printf 'UUID=%s / btrfs subvol=root,compress=zstd:1 0 0\\n"
        "UUID=%s /home btrfs subvol=home,compress=zstd:1 0 0\\n"
        "UUID=%s /var/lib/docker btrfs subvol=docker,compress=zstd:1 0 0\\n"
        "UUID=%s /boot ext4 defaults 0 2\\n"
        "UUID=%s /boot/efi vfat umask=0077 0 2\\n' "
        '"$root_uuid" "$root_uuid" "$root_uuid" "$boot_uuid" "$efi_uuid" > "$mountroot/etc/fstab"\n',
        1,
    )
    # limine-mkinitcpio-hook's /usr/local/bin/mkinitcpio also runs
    # limine-mkinitcpio off a Mac, which refuses the image's uninitialized
    # machine-id. The image builds Aurora's initramfs itself; configure-root
    # built the UKI, and the first boot rebuilds it.
    anchor = 'chroot "$mountroot" mkinitcpio -P\n'
    if text.count(anchor) != 1:
        raise ValueError('ALARM initramfs boundary changed')
    text = text.replace(anchor, 'chroot "$mountroot" /usr/bin/mkinitcpio -P\n', 1)
    # The same for the image finalizer the producer fetches (aurora-platform),
    # which also writes /etc/aurora/image-layout: the UKI is rebuilt after it
    # (scripts/extend-finalizer.py).
    anchor = 'if ! bash "$root/out/finalizer/$revision/images/finalize-image" "$image" "$profile" "$root/out/$profile-installer"; then\n'
    if text.count(anchor) != 1:
        raise ValueError('ALARM finalizer boundary changed')
    text = text.replace(anchor,
        'python3 /src/scripts/extend-finalizer.py "$root/out/finalizer/$revision/images/finalize-image"\n' + anchor, 1)
    # ALARM writes ESP/Aurora/limine/state after configure-root, so its
    # finalizer skips GRUB and its ESP check expects the protocol: linux
    # menu of aurora-limine-update. Omarchy's Limine owns this ESP and
    # every aurora-boot Limine helper yields to it: check its UKI menu, and
    # that the UKI's own initramfs carries this image's first-boot root.
    anchor = ('python3 "$root/scripts/check-basics.py" --profile "${profile#arch-}" --esp "$root/out/$profile-installer/esp" \\\n'
              '  --boot-image "$root/out/$profile-installer/boot.img" --boot-uuid "$boot_uuid" --efi-uuid "$efi_uuid" \\\n'
              '  --root-uuid "$root_uuid"\n')
    if text.count(anchor) != 1:
        raise ValueError('ALARM installer ESP check boundary changed')
    text = text.replace(anchor,
        'python3 /src/scripts/check-esp.py "$root/out/$profile-installer/esp" --root-uuid "$root_uuid" \\\n'
        '  --image-layout "$root/out/$profile-installer/image-layout" --initrd-listing /src/out/uki-initrd.txt\n'
        # No private key made during the build may reach the finished root.
        'mount -o ro,loop,subvol=root "$root/out/$profile-installer/root.img" "$mountroot"\n'
        'python3 /src/scripts/check-keys.py "$mountroot"\n'
        'umount "$mountroot"\n', 1)
    anchor = (
        'tar --sparse -C "$root/out/$profile-installer" -cf - . | zstd -T4 -3 -o "$root/out/$profile-filesystems.tar.zst"\n'
        'sha256sum "$root/out/$profile-filesystems.tar.zst" > "$root/out/$profile-filesystems.tar.zst.sha256"\n'
    )
    if text.count(anchor) != 1:
        raise ValueError('ALARM finalized archive boundary changed')
    text = text.replace(anchor,
        'python3 /src/scripts/finalize-bundle.py "$root/out/$profile-installer"\n'
        'archive_sha256=$(\n'
        '  python3 /src/scripts/finalize-bundle.py --tar-stream "$root/out/$profile-installer" \\\n'
        '    | zstd -T4 -3 \\\n'
        '    | tee "$root/out/$profile-filesystems.tar.zst" \\\n'
        '    | sha256sum\n'
        ')\n'
        'archive_sha256=${archive_sha256%% *}\n'
        '[[ $archive_sha256 =~ ^[0-9a-f]{64}$ ]]\n'
        'printf \'%s  %s\\n\' "$archive_sha256" "$root/out/$profile-filesystems.tar.zst" > "$root/out/$profile-filesystems.tar.zst.sha256"\n', 1)
    return text


def prepare(base):
    lock = json.loads((ROOT / 'sources.lock.json').read_text())
    revision = subprocess.check_output(['git', '-c', 'safe.directory=' + str(base.resolve()), '-C', str(base), 'rev-parse', 'HEAD'], text=True).strip()
    if revision != lock['alarm']['commit']:
        raise ValueError('ALARM builder source is not the pinned revision')
    path = base / 'scripts/build-image'
    original = path.read_bytes()
    path.write_text(extend(original.decode()))
    agent_helper = base / 'scripts/stop-image-key-agents.py'
    agent_original = hashlib.sha256(agent_helper.read_bytes()).hexdigest()
    shutil.copyfile(ROOT / 'scripts/stop-image-key-agents.py', agent_helper)
    (base / 'omarchy-extension.json').write_text(json.dumps({
        'alarm_source': revision, 'producer_sha256': hashlib.sha256(original).hexdigest(),
        'original_agent_helper_sha256': agent_original,
        'agent_helper_sha256': hashlib.sha256(agent_helper.read_bytes()).hexdigest(),
        'profile': lock['profile'], 'snapshot': lock['alarm']['snapshot']}, indent=2) + '\n')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('base', type=Path)
    prepare(parser.parse_args().base)
