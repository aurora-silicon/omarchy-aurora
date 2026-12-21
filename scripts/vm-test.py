#!/usr/bin/env python3
"""Qualify real Aurora encryption and Omarchy userland on a disposable QEMU disk.

QEMU virt needs a generic kernel. The release image and its Apple boot/kernel
files remain unchanged; only a qcow2 test overlay gets VM modules and test I/O.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shlex
import shutil
import socket
import struct
import subprocess
import time
import uuid
import zlib

ROOT = Path(__file__).resolve().parents[1]

# The serial getty is ordered after owner setup even when the oneshot fails.
# Check its result and the user's completion marker before any graphical retry.
CHECK_OWNER_READY = (
    'systemctl show omarchy-aurora-owners.service -p Result --value | grep -qx success && '
    'test -f "$HOME/.local/state/omarchy/done/finalize-user"'
)

CHOSEN_ESP_PROPERTIES = (
    'aurora,efi-system-partition',
    # LEGACY-ASAHI(2027-02-28): keep the legacy alias alongside the canonical
    # property while older ALARM snapshots still read asahi,efi-system-partition.
    'asahi,efi-system-partition',
)


def run(*args, capture=False):
    return subprocess.run([str(a) for a in args], check=True, text=True,
                          stdout=subprocess.PIPE if capture else None).stdout


def write_chosen_esp(dtb, esp_uuid, runner=run):
    for prop in CHOSEN_ESP_PROPERTIES:
        runner('fdtput', '-t', 's', dtb, '/chosen', prop, esp_uuid)


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def completion_pattern(nonce):
    # A guest UART and its host PTY can both translate LF to CRLF.
    return re.compile(r'VM_' + re.escape(nonce) + r':([0-9]+)\r*\n')


def unlock_prompt_pattern():
    return re.compile(r'(?i)(?:Unlock Aurora root:|(?:passphrase|password)[^\r\n]*:)')


def vm_cmdline(root_uuid, *, first_boot):
    # PID 1 warnings about systemd-ask-password can look like unlock prompts
    # on the shared UART. Keep the original quiet console for the second boot.
    status = ('systemd.show_status=error systemd.log_target=console systemd.log_level=warning'
              if first_boot else 'systemd.show_status=false')
    return (f'root=UUID={root_uuid} rootflags=subvol=root rootfstype=btrfs rw console=ttyAMA0,115200 '
            f'aurora.firstboot=text plymouth.enable=0 systemd.unit=multi-user.target {status} quiet loglevel=3')


def qemu_smp(cpu_count=None):
    # Scale the acceptance VM across available host cores so multi-threaded
    # initrd encryption and first-boot services do not stall on slower ARM64
    # TCG runners, while keeping guest memory overhead bounded.
    count = os.cpu_count() if cpu_count is None else cpu_count
    return max(2, min(count or 2, 8))


def owner_prompt_timeout(*, kvm):
    # Full-disk initrd LUKS2 encryption under TCG takes ~20m on fast ARM64
    # runners and can cross 30m on slower single-core runners.
    return 1800 if kvm else 2700


def vm_timeout(seconds, *, kvm):
    # Keep tight deadlines under KVM while giving TCG runs headroom for
    # systemd stop timeouts (~90s+ on reboot), Argon2id unlock verification,
    # and compositor startup on slower ARM64 runners.
    if kvm:
        return seconds
    return seconds * 3 if seconds <= 120 else seconds * 2


def wait_for_owner_prompt(child, *, timeout=1800):
    # Emergency mode cannot continue unattended on an image with locked root.
    # Only the real wizard prompt permits sending the owner name.
    if child.expect_exact(['Linux username:', 'You are in emergency mode',
                           'Cannot open access to console, the root account is locked'], timeout=timeout):
        raise RuntimeError('VM entered emergency mode before owner setup. See serial.log for failed units.')


def finish_owner_setup(child, password):
    # The text wizard prints a one-time recovery key before it accepts Enter.
    # Keep that screen out of serial.log, pexpect errors and failure screenshots.
    log = child.logfile_read
    child.logfile_read = None
    stage = 'password confirmation'
    try:
        child.sendline(password)
        child.expect_exact('Retype password:')
        child.sendline(password)
        stage = 'recovery key acknowledgement'
        child.expect_exact('Press Enter once you have written it down.', timeout=1800)
        child.sendline('')
        stage = 'owner setup completion'
        child.expect_exact('Aurora setup is complete', timeout=1800)
    except Exception:
        # pexpect includes the last console bytes in its exception text.
        raise RuntimeError(f'VM failed during {stage} (private console output omitted)') from None
    child.logfile_read = log


# On the fresh VM disk, slot 1 is the owner and 2 is recovery. The installer
# slot (0) must be gone. A separate test also tries the retired temporary key.
CHECK_KEYSLOTS = 'import json,sys; sys.exit(sorted(json.load(sys.stdin)["keyslots"]) != ["1", "2"])'


def compositor_exec(command):
    # Current Hyprland's Lua provider wraps dispatch arguments in hl.dispatch().
    expression = 'hl.dsp.exec_cmd(' + json.dumps(command) + ')'
    return 'command hyprctl -i "$vm_hyprland" dispatch ' + shlex.quote(expression)


def compositor_launch(command, attempts=3):
    # Under software rendering hyprctl can report a failure for a dispatch it
    # carried out: Omarchy reloads Hyprland's settings as the shell starts,
    # and image run 49871636704 failed here while uwsm started foot. A failed
    # dispatch is retried, and its status decides nothing: the readiness
    # probe that follows requires the command to have run in a mapped,
    # visible window. A second copy of the command is harmless there.
    return (f'for n in $(seq 1 {attempts}); do {compositor_exec(command)} && break; '
            'echo "hyprctl dispatch attempt $n of ' + str(attempts) + ' reported failure"; '
            'sleep 5; done; true')


def frame_has_content(data):
    kind, dimensions, maximum, pixels = data.split(b'\n', 3)
    width, height = map(int, dimensions.split())
    if (kind != b'P6' or maximum != b'255' or width <= 0 or height <= 0
            or width * height > 16_777_216):
        raise ValueError('unexpected QEMU screenshot format')
    if len(pixels) != width * height * 3:
        raise ValueError('truncated QEMU screenshot')
    first = pixels[:3]
    return any(pixels[offset:offset + 3] != first for offset in range(3, len(pixels), 3))


def desktop_screenshot(qmp_path, work):
    deadline = time.monotonic() + 180
    ppm = work / 'desktop.ppm'
    while True:
        qmp(qmp_path, 'screendump', {'filename': str(ppm)})
        if ppm.stat().st_size > 50_331_700:
            raise ValueError('QEMU screenshot exceeds its bounded frame size')
        if frame_has_content(ppm.read_bytes()):
            subprocess.run(['convert', str(ppm), str(work / 'desktop.png')], check=True, timeout=20)
            return
        if time.monotonic() >= deadline:
            raise RuntimeError('The terminal mapped, but the VM display remained a blank frame')
        time.sleep(2)


def partitions(image):
    with image.open('rb') as stream:
        stream.seek(4096)
        header = bytearray(stream.read(4096))
        if header[:8] != b'EFI PART':
            raise ValueError('VM source must have the production 4096-byte GPT')
        length, recorded = struct.unpack_from('<II', header, 12)
        struct.pack_into('<I', header, 16, 0)
        if zlib.crc32(header[:length]) != recorded:
            raise ValueError('GPT header checksum differs')
        table, count, size, checksum = struct.unpack_from('<QIII', header, 72)
        if not 3 <= count <= 256 or size != 128:
            raise ValueError('unexpected GPT table bounds')
        stream.seek(table * 4096)
        data = stream.read(count * size)
        if zlib.crc32(data) != checksum:
            raise ValueError('GPT partition table checksum differs')
        result = []
        for index in range(3):
            entry = data[index * size:(index + 1) * size]
            first, last = struct.unpack_from('<QQ', entry, 32)
            if last < first or (last + 1) * 4096 > image.stat().st_size:
                raise ValueError('invalid GPT extent')
            result.append({'offset': first * 4096, 'bytes': (last - first + 1) * 4096,
                           'uuid': str(uuid.UUID(bytes_le=entry[16:32]))})
        return result


def qmp(path, command, arguments=None):
    with socket.socket(socket.AF_UNIX) as connection:
        connection.settimeout(20)
        connection.connect(str(path))
        stream = connection.makefile('rwb', buffering=0)
        json.loads(stream.readline())
        for name, params in [('qmp_capabilities', {}), (command, arguments or {})]:
            stream.write(json.dumps({'execute': name, 'arguments': params}).encode() + b'\n')
            while True:
                answer = json.loads(stream.readline())
                if 'error' in answer:
                    raise RuntimeError(answer['error'])
                if 'return' in answer:
                    break
        return answer['return']


def write(root, name, text, executable=False):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(0o755 if executable else 0o644)


def linear_table(device, row):
    if (not re.fullmatch(r'/dev/nbd[0-9]+', str(device)) or row['offset'] < 0
            or row['bytes'] <= 0 or row['offset'] % 512 or row['bytes'] % 512):
        raise ValueError('invalid disposable NBD partition mapping')
    # Device-mapper tables always count 512-byte sectors, even for a 4K GPT.
    return f"0 {row['bytes'] // 512} linear {device} {row['offset'] // 512}"


def wait_size(device, expected):
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        answer = subprocess.run(['blockdev', '--getsize64', str(device)], capture_output=True, text=True)
        if answer.returncode == 0 and answer.stdout.strip() == str(expected):
            return
        time.sleep(0.1)
    raise RuntimeError('block device did not expose the expected byte extent: ' + str(device))


# Omarchy's login session runs this UWSM command on the compositor entry.
# TCG software-rendered startup can exceed UWSM's native 30-second deadline;
# `uwsm start` reads its documented timeout when it generates the compositor
# and waitenv unit deadlines.
VM_LOGIN_SESSION = ('env UWSM_WAIT_VARNAMES_TIMEOUT=300 systemd-cat --identifier=omarchy-session '
                    'uwsm start -g -1 -e -D Hyprland hyprland.desktop')


def configure_login_session(root):
    # UWSM must start the compositor entry. omarchy.desktop and
    # hyprland-uwsm.desktop run UWSM themselves; a second UWSM inside the
    # first finds graphical-session-pre.target already active and exits.
    entry = root / 'usr/share/wayland-sessions/hyprland.desktop'
    if not entry.is_file():
        raise ValueError('Omarchy has no installed Hyprland compositor session')
    execs = re.findall(r'^Exec=(.*)$', entry.read_text(), re.MULTILINE)
    if len(execs) != 1 or any(Path(arg).name == 'uwsm' for arg in shlex.split(execs[0])):
        raise ValueError('hyprland.desktop must start the compositor, not UWSM')
    # greetd's configuration as omarchy-system-login writes it for
    # autologin, with the VM session; the user exists only after the
    # first boot's wizard, which the tool would refuse.
    config = (root / 'etc/greetd/config.toml').read_text()
    greeter = re.search(r'^command = "(/usr/share/omarchy/default/splash/greeter)[^"]*"$', config, re.MULTILINE)
    if greeter is None:
        raise ValueError('greetd has no Omarchy login screen to keep')
    config = config.replace(greeter.group(0), f'command = "{greeter.group(1)} auroravm"')
    config = re.sub(r'\n\[initial_session\]\n(?:[^\[\n][^\n]*\n?)*', '\n', config)
    config = config.rstrip('\n') + f'\n\n[initial_session]\ncommand = "{VM_LOGIN_SESSION}"\nuser = "auroravm"\n'
    write(root, 'etc/greetd/config.toml', config)


def build_vm_initrd(root, work, runner=run):
    # QEMU boots the generic kernel and initrd directly. The Limine wrapper
    # would also rebuild the Mac UKI before the image has a machine ID.
    runner('chroot', root, '/usr/bin/mkinitcpio', '-P')
    shutil.copyfile(root / 'boot/initramfs-aurora-vm.img', work / 'initrd')


def configure_device_timeout(root, *, kvm):
    # aurora-system-fixes bounds device jobs to 30s on Macs. Under TCG both
    # boot devices can time out during coldplug after switch-root. Restore
    # systemd's 90s default only in the disposable guest, after building its
    # initrd. Keep fstab, filesystem checks and the required mounts intact.
    if not kvm:
        write(root, 'etc/systemd/system.conf.d/99-aurora-vm-devices.conf',
              '[Manager]\nDefaultDeviceTimeoutSec=90s\n')


def configure_owner_timeout(root, *, kvm):
    # Macs keep finalize-owners' 180s start deadline. Under TCG the same
    # first-login provisioning runs many times slower while greetd and the
    # serial login wait on it. Extend only the disposable guest's deadline;
    # both boots still check the oneshot result and its completion marker.
    if not kvm:
        write(root, 'etc/systemd/system/omarchy-aurora-owners.service.d/99-aurora-vm.conf',
              '[Service]\nTimeoutStartSec=600\n')


def prepare(image, work, *, kvm):
    rows = partitions(image)
    required = rows[2]['bytes'] + (10 << 30)
    if shutil.disk_usage(work).free < required:
        raise RuntimeError('VM encryption would cross the 8 GiB free floor; more off-host space is required')
    overlay = work / 'vm.qcow2'
    run('qemu-img', 'create', '-f', 'qcow2', '-F', 'raw', '-b', image, overlay)
    run('modprobe', 'nbd', 'max_part=0')
    candidates = sorted(Path('/sys/block').glob('nbd*'))
    device = next((Path('/dev') / p.name for p in candidates if not (p / 'pid').exists()), None)
    if device is None:
        raise RuntimeError('no unused VM NBD device')
    root = work / 'root'
    root.mkdir()
    mappings, mounts = [], []
    run('qemu-nbd', '--connect=' + str(device), '--format=qcow2', overlay)
    try:
        wait_size(device, image.stat().st_size)
        run('modprobe', 'dm_mod')
        prefix = 'omarchy-vm-' + secrets.token_hex(6)
        for index, row in enumerate(rows):
            name = prefix + '-' + str(index)
            run('dmsetup', '--noudevsync', 'create', name, '--table', linear_table(device, row))
            mappings.append(name)
            run('dmsetup', 'mknodes', name)
            block = Path('/dev/mapper') / name
            wait_size(block, row['bytes'])
            kind = run('blkid', '-p', '-s', 'TYPE', '-o', 'value', block, capture=True).strip()
            if kind != ['vfat', 'ext4', 'btrfs'][index]:
                raise ValueError(f'VM partition {index} has {kind!r}, not its exported filesystem')
            print('VM partition:', name, kind, row, flush=True)
        blocks = [Path('/dev/mapper') / name for name in mappings]
        for block, target, options in [(blocks[2], root, 'subvol=root'),
                                        (blocks[1], root / 'boot', None),
                                        (blocks[0], root / 'boot/efi', None)]:
            target.mkdir(parents=True, exist_ok=True)
            run('mount', *(['-o', options] if options else []), block, target)
            mounts.append(target)
        layout = dict(line.split('=', 1) for line in (root / 'etc/aurora/image-layout').read_text().splitlines())
        for name in ['dev', 'proc', 'sys', 'run']:
            path = root / name
            path.mkdir(exist_ok=True)
            if name in ('dev', 'sys'):
                run('mount', '--rbind', '/' + name, path)
                run('mount', '--make-rslave', path)
            else:
                run('mount', '-t', 'proc' if name == 'proc' else 'tmpfs', name, path)
            mounts.append(path)
        resolver = root / 'etc/resolv.conf'
        original_resolver = ('link', os.readlink(resolver)) if resolver.is_symlink() else ('file', resolver.read_bytes())
        resolver.unlink(missing_ok=True)
        shutil.copyfile('/etc/resolv.conf', resolver)
        run('chroot', root, 'pacman-key', '--init')
        run('chroot', root, 'pacman-key', '--populate')
        run('chroot', root, 'pacman', '-Swdd', '--noconfirm', 'core/linux-aarch64')
        archives = [p for p in (root / 'var/cache/pacman/pkg').glob('linux-aarch64-*.pkg.tar.*')
                    if not p.name.endswith('.sig')]
        if len(archives) != 1:
            raise ValueError('expected one authenticated generic VM kernel')
        generic = work / 'generic-kernel'
        generic.mkdir()
        run('bsdtar', '-xpf', archives[0], '-C', generic)
        modules = list((generic / 'usr/lib/modules').iterdir())
        if len(modules) != 1:
            raise ValueError('ambiguous VM kernel modules')
        version = modules[0].name
        shutil.copytree(modules[0], root / 'usr/lib/modules' / version, symlinks=True)
        # Extraction deliberately avoids package scriptlets; perform the
        # kernel's depmod hook before mkinitcpio resolves module dependencies.
        run('chroot', root, 'depmod', '-a', version)
        run('chroot', root, 'modinfo', '-k', version, 'virtio_net')
        kernels = [generic / p for p in ['boot/Image', 'boot/vmlinuz-linux-aarch64',
                                         'usr/lib/modules/' + version + '/vmlinuz']]
        kernel = next((p for p in kernels if p.is_file()), None)
        if kernel is None:
            raise ValueError('generic VM kernel image is absent')
        shutil.copyfile(kernel, work / 'Image')
        shutil.copyfile(kernel, root / 'boot/vmlinuz-aurora-vm')
        saved = root / 'var/lib/aurora-vm'
        saved.mkdir(parents=True, exist_ok=True)
        for name in ['mkinitcpio.conf.d', 'mkinitcpio.d']:
            original = root / 'etc' / name
            if original.exists():
                shutil.move(original, saved / name)
            original.mkdir()
        write(root, 'etc/mkinitcpio.conf',
              'MODULES=(virtio_pci virtio_blk virtio_net virtio_gpu)\n'
              'BINARIES=()\nFILES=()\nHOOKS=(base systemd modconf block sd-encrypt aurora-root filesystems fsck)\n')
        write(root, 'etc/mkinitcpio.d/aurora-vm.preset',
              'ALL_config="/etc/mkinitcpio.conf"\nALL_kver="/boot/vmlinuz-aurora-vm"\n'
              'PRESETS=(default)\ndefault_image="/boot/initramfs-aurora-vm.img"\n')
        build_vm_initrd(root, work)
        configure_device_timeout(root, kvm=kvm)
        configure_owner_timeout(root, kvm=kvm)
        write(root, 'etc/systemd/system/aurora-firstboot.service.d/99-vm.conf',
              '[Unit]\nBefore=serial-getty@ttyAMA0.service\n[Service]\n'
              'Environment=AURORA_FIRSTBOOT_TTY=/dev/ttyAMA0\nStandardInput=tty-force\n'
              'StandardOutput=tty\nStandardError=tty\nTTYPath=/dev/ttyAMA0\nTTYReset=yes\n')
        write(root, 'etc/systemd/system/serial-getty@ttyAMA0.service.d/99-vm.conf',
              '[Unit]\nAfter=aurora-firstboot.service omarchy-aurora-owners.service\n')
        run('chroot', root, 'systemctl', 'enable', 'serial-getty@ttyAMA0.service')
        write(root, 'usr/lib/aurora-vm-save-key',
              '#!/bin/bash\nset -euo pipefail\n'
              'if [[ -f /boot/omarchy/luks-key ]]; then install -m600 /boot/omarchy/luks-key /run/aurora-vm-temporary.key; fi\n', True)
        write(root, 'etc/systemd/system/aurora-vm-save-key.service',
              '[Unit]\nAfter=local-fs.target\nBefore=aurora-firstboot.service\n'
              '[Service]\nType=oneshot\nExecStart=/usr/lib/aurora-vm-save-key\n[Install]\nWantedBy=multi-user.target\n')
        run('chroot', root, 'systemctl', 'enable', 'aurora-vm-save-key.service')
        if (root / 'etc/systemd/system/display-manager.service').resolve().name != 'greetd.service':
            raise ValueError('image display-manager.service must resolve to greetd.service')
        configure_login_session(root)
        write(root, 'boot/efi/omarchy/install.conf', 'format=1\nencrypt=1\n')
        shutil.copyfile(ROOT / 'scripts/vm-desktop-ready.py', root / 'usr/lib/aurora-vm-desktop-ready')
        write(root, 'usr/lib/aurora-vm-terminal', '#!/bin/sh\nset -eu\n'
              'test -t 1\nprintf "Omarchy Aurora\\n"\n'
              ': > "$XDG_RUNTIME_DIR/aurora-ci-terminal-ready"\nexec sleep 600\n', True)
        resolver.unlink(missing_ok=True)
        if original_resolver[0] == 'link':
            resolver.symlink_to(original_resolver[1])
        else:
            resolver.write_bytes(original_resolver[1])
        # Kernel authentication needs a temporary builder keyring. The real
        # guest must recreate trust on first boot just like the release image.
        run('python3', ROOT / 'scripts/stop-image-key-agents.py', root)
        shutil.rmtree(root / 'etc/pacman.d/gnupg')
    finally:
        if mounts:
            run('python3', ROOT / 'scripts/stop-image-key-agents.py', root)
        failed = False
        for path in reversed(mounts):
            if subprocess.run(['umount', '-R', str(path)]).returncode:
                failed = True
        if failed:
            raise RuntimeError('preserving mounted VM preparation root for recovery')
        for name in reversed(mappings):
            run('dmsetup', '--noudevsync', 'remove', name)
        run('qemu-nbd', '--disconnect', device)
    return overlay, rows, layout, version


def validate(image, work, report_path):
    import pexpect
    work.mkdir(parents=True, exist_ok=True)
    before = digest(image)
    kvm = os.access('/dev/kvm', os.R_OK | os.W_OK)
    overlay, rows, layout, version = prepare(image, work, kvm=kvm)
    result = {'schema': 1, 'generic_vm_kernel': version, 'kernel_override': True,
              'vm_session_startup_timeout_seconds': 300,
              'physical_qualification': 'not tested', 'source_sha256': before}
    report_path.write_text(json.dumps(result, indent=2) + '\n')
    result['acceleration'] = 'kvm' if kvm else 'tcg'
    command = ['qemu-system-aarch64', '-machine', 'virt,gic-version=3', '-cpu', 'host' if kvm else 'max',
               '-accel', 'kvm' if kvm else 'tcg', '-m', '4096', '-smp', str(qemu_smp()),
               '-drive', 'if=none,id=os,format=qcow2,file=' + str(overlay),
               '-device', 'virtio-blk-pci,drive=os,logical_block_size=4096,physical_block_size=4096',
               '-device', 'virtio-net-pci,netdev=net', '-netdev', 'user,id=net',
               '-device', 'virtio-gpu-pci,xres=1280,yres=800', '-display', 'none',
               '-chardev', 'stdio,id=console,signal=off', '-serial', 'chardev:console',
               '-monitor', 'none', '-no-reboot']
    dtb = work / 'machine.dtb'
    dump = command.copy()
    dump[dump.index('virt,gic-version=3')] += ',dumpdtb=' + str(dtb)
    run(*dump)
    write_chosen_esp(dtb, rows[0]['uuid'])
    qmp_path = work / 'qmp.sock'
    command += ['-dtb', str(dtb), '-kernel', str(work / 'Image'), '-initrd', str(work / 'initrd'),
                '-qmp', 'unix:' + str(qmp_path) + ',server=on,wait=off']
    password = 'Vm-' + secrets.token_hex(12)
    child = None
    guest_ready = False
    log = (work / 'serial.log').open('w')

    def start(*, first_boot):
        qmp_path.unlink(missing_ok=True)
        args = command[1:] + ['-append', vm_cmdline(layout['root_uuid'], first_boot=first_boot)]
        process = pexpect.spawn(command[0], args, encoding='utf-8', codec_errors='replace', timeout=900, maxread=65536)
        process.logfile_read = log
        return process

    def guest(code, sudo=False, timeout=120):
        print('VM guest: ' + code.splitlines()[0][:160], flush=True)
        nonce = secrets.token_hex(10)
        command_text = code
        if sudo:
            child.sendline('sudo -k')
            command_text = "sudo -S -p 'VM_AUTH> ' sh -c " + shlex.quote(code)
        child.sendline(command_text + "; printf '\\nVM_%s:%s\\n' '" + nonce + "' \"$?\"")
        effective_timeout = vm_timeout(timeout, kvm=kvm)
        if sudo:
            child.expect('VM_AUTH> ', timeout=min(effective_timeout, vm_timeout(45, kvm=kvm)))
            child.sendline(password)
        child.expect(completion_pattern(nonce), timeout=effective_timeout)
        if child.match.group(1) != '0':
            raise RuntimeError('guest assertion failed: ' + code.splitlines()[0])

    def login():
        child.expect(r'login:')
        child.sendline('auroravm')
        child.expect(r'[Pp]assword:')
        child.sendline(password)
        if child.expect([r'❯', r'\$ ', r'# ', 'Login incorrect'], timeout=vm_timeout(120, kvm=kvm)) == 3:
            raise RuntimeError('VM owner login was rejected')
        nonce = secrets.token_hex(10)
        child.sendline("stty -echo; printf '\\nVM_%s\\n' '" + nonce + "'")
        child.expect('VM_' + nonce)
        # Require the actual exported GPT partitions on both boots.
        guest('findmnt -n --mountpoint /boot --source PARTUUID=' + rows[1]['uuid'] +
              ' && findmnt -n --mountpoint /boot/efi --source PARTUUID=' + rows[0]['uuid'], sudo=True)

    try:
        print('VM: first boot and real encryption/owner wizard', flush=True)
        child = start(first_boot=True)
        wait_for_owner_prompt(child, timeout=owner_prompt_timeout(kvm=kvm))
        result['boot'] = True
        child.sendline('auroravm')
        child.expect(r'Computer name.*:')
        child.sendline('omarchy-vm')
        child.expect('Linux password')
        finish_owner_setup(child, password)
        login()
        guest_ready = True
        root_device = '/dev/disk/by-partuuid/' + rows[2]['uuid']
        guest("test \"$(id -u)\" -ge 1000 && id -nG | tr ' ' '\\n' | grep -qx wheel")
        result['owner'] = True
        guest('test "$(id -u)" = 0 && visudo -cf /etc/sudoers.d/10-aurora-owner', sudo=True)
        result['sudo'] = True
        guest('test -f /var/lib/aurora/omarchy-keyring-ready && '
              'pacman-key --list-keys 40DFB630FF42BCFFB047046CF0134EE680CAC571 >/dev/null', sudo=True)
        result['package_trust'] = True
        guest("grep -qx 'phase=finished' /boot/omarchy/encrypt.state && "
              "test -f /var/lib/aurora/firstboot/disk-rekeyed && "
              "test -f /var/lib/aurora/firstboot/recovery-key-shown && "
              "test ! -e /var/lib/aurora/firstboot/recovery-key && "
              "test ! -e /var/lib/aurora/firstboot/pending && "
              "test ! -e /boot/omarchy/luks-key && "
              "test ! -e /var/lib/aurora/firstboot/luks-key && "
              "test ! -e /boot/omarchy/luks-header-before-recovery.bin && "
              "cryptsetup luksDump --dump-json-metadata " + root_device +
              " | python3 -c " + shlex.quote(CHECK_KEYSLOTS), sudo=True)
        result['encryption'] = True
        guest('set -e; test -s /run/aurora-vm-temporary.key; '
              'trap \'rm -f /run/aurora-vm-temporary.key\' EXIT; set +e; cryptsetup open --test-passphrase --key-file /run/aurora-vm-temporary.key ' + root_device +
              ' >/dev/null 2>&1; status=$?; set -e; test \"$status\" -eq 2', sudo=True)
        result['temporary_key_rejected'] = True
        guest(CHECK_OWNER_READY)
        guest_ready = False
        child.sendline("sudo -k; sudo -S -p 'VM_AUTH> ' systemctl reboot")
        child.expect('VM_AUTH> ')
        child.sendline(password)
        child.expect(pexpect.EOF, timeout=vm_timeout(120, kvm=kvm))
        child.close()
        print('VM: second boot, incorrect disk password rejection, owner unlock/login', flush=True)
        child = start(first_boot=False)
        child.expect(unlock_prompt_pattern(), timeout=vm_timeout(900, kvm=kvm))
        child.sendline('definitely-not-the-owner-password')
        child.expect(unlock_prompt_pattern(), timeout=vm_timeout(120, kvm=kvm))
        child.sendline(password)
        login()
        guest_ready = True
        result['second_boot'] = True
        guest('systemctl is-active --quiet NetworkManager && ip -4 route show default | grep -q default && ping -c1 -W3 10.0.2.2')
        result['network'] = True
        guest(CHECK_OWNER_READY)
        print('VM: actual Hyprland, Omarchy shell and terminal', flush=True)
        # Wait on compositor readiness below, rather than holding the serial
        # sudo session open for the complete graphical target transaction.
        guest('systemctl --no-block start graphical.target', sudo=True, timeout=60)
        guest("for n in $(seq 1 120); do pgrep -u $(id -u) -x Hyprland >/dev/null && break; sleep 2; done; pgrep -u $(id -u) -x Hyprland", timeout=260)
        # The probe has already validated a real monitor on this exact instance.
        # A numeric index can select a different instance from the SDDM greeter.
        guest('vm_hyprland=$(python3 /usr/lib/aurora-vm-desktop-ready) && '
              'test -n "$vm_hyprland" && printf "Hyprland instance: %s\\n" "$vm_hyprland"',
              timeout=360)
        guest('systemctl is-active --quiet graphical.target && '
              'systemctl is-active --quiet display-manager.service')
        result['desktop'] = True
        guest('for n in $(seq 1 120); do (pgrep -u $(id -u) -x quickshell || pgrep -u $(id -u) -x qs) && break; sleep 2; done; pgrep -u $(id -u) -x quickshell || pgrep -u $(id -u) -x qs', timeout=260)
        result['shell'] = True
        guest(compositor_launch('uwsm-app -- foot --app-id=aurora-ci-terminal /usr/lib/aurora-vm-terminal'))
        guest('python3 /usr/lib/aurora-vm-desktop-ready --terminal "$vm_hyprland"', timeout=360)
        desktop_screenshot(qmp_path, work)
        result['terminal'] = True
        result['original_unchanged'] = digest(image) == before
        if not result['original_unchanged']:
            raise RuntimeError('VM mutated the release image')
    except Exception as error:
        result['failure'] = str(error)
        if child is not None and child.logfile_read is not None and child.isalive():
            try:
                (work / 'failure-qmp.json').write_text(json.dumps(qmp(qmp_path, 'query-status'), indent=2) + '\n')
                qmp(qmp_path, 'screendump', {'filename': str(work / 'failure.ppm')})
                subprocess.run(['convert', str(work / 'failure.ppm'), str(work / 'failure.png')],
                               check=True, timeout=20)
            except Exception as diagnostic_error:
                print('VM failure screenshot unavailable: ' + str(diagnostic_error), flush=True)
        if guest_ready and child is not None and child.isalive():
            try:
                child.sendcontrol('c')
                guest('systemctl list-jobs --no-pager; '
                      'systemctl status graphical.target display-manager.service '
                      'aurora-firstboot.service omarchy-aurora-keyring.service '
                      'omarchy-aurora-hardware.service omarchy-aurora-owners.service '
                      'omarchy-provision-hardware.service --no-pager -l; '
                      'journalctl -b -u omarchy-aurora-owners.service --no-pager -n 30; '
                      'tail -n 120 /var/log/omarchy-install.log; '
                      'cat /var/lib/omarchy/image/deferred-steps; '
                      'journalctl -b --no-pager -n 200; '
                      'journalctl -b --no-pager _UID=$(id -u auroravm) -n 150; '
                      'for log in /run/user/1000/hypr/*/hyprland.log '
                      '/home/auroravm/.cache/hyprland/*.txt; do '
                      'if test -f "$log"; then tail -n 100 "$log"; fi; done; true',
                      sudo=True, timeout=45)
            except Exception:
                print('VM guest diagnostics unavailable; retaining serial output and failure report', flush=True)
        raise
    finally:
        if child is not None and child.isalive():
            child.terminate(force=True)
        log.close()
        report_path.write_text(json.dumps(result, indent=2) + '\n')
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('image', type=Path)
    parser.add_argument('--work', type=Path, required=True)
    parser.add_argument('--report', type=Path, required=True)
    args = parser.parse_args()
    validate(args.image.resolve(), args.work.resolve(), args.report)
