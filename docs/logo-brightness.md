# Rear Apple logo brightness

On MacBooks with an illuminated lid logo, the kernel's `apple-panel` trigger
switches the logo off and on with the display. To also match the logo to the
built-in display's brightness setting, install the optional `python-dbus`
package and run these commands from your Omarchy session:

```sh
systemctl --user daemon-reload
systemctl --user enable --now omarchy-aurora-logo-brightness.service
```

This is off by default. Stop any other logo brightness controller first.
The service maps the backlight slider to the nearest nonzero LED step. It
doesn't read the ambient light sensor, adjust the screen or control the
keyboard. It skips a dark logo or a different LED trigger. Stop the service
before taking manual control: an in-flight logind request can still land
after a trigger or power change. Low-brightness wake depends on the kernel.

To stop matching brightness:

```sh
systemctl --user disable --now omarchy-aurora-logo-brightness.service
```

The last level stays until the kernel next blanks and restores the logo.
