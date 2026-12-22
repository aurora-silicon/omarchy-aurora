"""Match the rear logo to the built-in panel; leave power to the apple-panel trigger."""

import os
from pathlib import Path
import select
import sys

# Check once per second for silent wake-ups. Panel changes wake poll directly.
RESCAN_MS = 1000
DBUS_TIMEOUT = 2  # seconds per logind request

LOGIN = 'org.freedesktop.login1'
MANAGER = '/org/freedesktop/login1'


def wanted_level(devices):
    panel = devices / 'backlight/apple-panel-bl'
    logo = devices / 'leds/apple::logo'
    try:
        if '[apple-panel]' not in (logo / 'trigger').read_text():
            return
        panel_max = int((panel / 'max_brightness').read_text())
        level = int((panel / 'brightness').read_text())
        logo_max = int((logo / 'max_brightness').read_text())
        current = int((logo / 'brightness').read_text())
        if not (panel_max > 0 and 0 <= level <= panel_max and 0 < current <= logo_max):
            return
        # Zero detaches the LED trigger. Only the kernel should blank the logo.
        target = max(1, (level * logo_max + panel_max // 2) // panel_max)
        if target == current or int((panel / 'bl_power').read_text()):
            return
        outputs = [p for p in (devices / 'drm').iterdir() if p.match('card*-eDP-*')]
        if len(outputs) == 1 and (outputs[0] / 'dpms').read_text().strip() == 'On':
            return target
    except FileNotFoundError:
        # A device or connector can disappear between enumeration and read.
        return


def active_session(bus):
    def prop(path, interface, name):
        return bus.call_blocking(LOGIN, path, 'org.freedesktop.DBus.Properties',
                                 'Get', 'ss', (LOGIN + '.' + interface, name), timeout=DBUS_TIMEOUT)

    if prop(MANAGER, 'Manager', 'LidClosed'):
        return
    _, session = prop(MANAGER + '/seat/seat0', 'Seat', 'ActiveSession')
    if session == '/' or prop(session, 'Session', 'User')[0] != os.getuid():
        return
    return session


def sync_once(devices, bus):
    if wanted_level(devices) is None:
        return
    session = active_session(bus)
    if session is None:
        return
    # Recheck power, trigger and level after the blocking logind round trips.
    target = wanted_level(devices)
    if target is not None:
        bus.call_blocking(LOGIN, session, LOGIN + '.Session', 'SetBrightness',
                          'ssu', ('leds', 'apple::logo', target), timeout=DBUS_TIMEOUT)


def watch(devices, bus):
    with (devices / 'backlight/apple-panel-bl/actual_brightness').open('rb', buffering=0) as source:
        poll = select.poll()
        poll.register(source, select.POLLPRI)
        while True:
            # Read at offset zero to rearm sysfs; follow the requested level,
            # not the instantaneous luminance reported by the panel.
            os.pread(source.fileno(), 64, 0)
            sync_once(devices, bus)
            # DPMS can restore the logo without a backlight notification.
            poll.poll(RESCAN_MS)


if __name__ == '__main__':
    try:
        import dbus
    except ImportError as error:
        print(f'Cannot load python-dbus: {error}', file=sys.stderr)
        sys.exit(os.EX_CONFIG)
    try:
        watch(Path('/sys/class'), dbus.SystemBus())
    except (OSError, ValueError, dbus.DBusException) as error:
        sys.exit(f'Logo brightness sync: {error}')
