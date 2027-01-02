"""Extend the pinned package defaults without rewriting user configuration."""
from pathlib import Path
import sys


TRACKPAD_ENTRY = (
    '{"icon":"󰟸","label":"Trackpad",'
    '"description":"Apple Click Level, Silent Click and Force Click",'
    '"when":"[[ -r /sys/module/hid_magicmouse/parameters/haptic_click_level '
    '&& -x /usr/bin/omarchy-setup-trackpad ]] && omarchy-setup-trackpad --available",'
    '"action":"omarchy-launch-floating-terminal-with-presentation omarchy-setup-trackpad"}'
)


def insert(path, anchor, addition):
    text = path.read_text()
    if text.count(anchor) != 1 or addition in text:
        raise ValueError(f'Unexpected Omarchy trackpad integration point in {path}')
    path.write_text(text.replace(anchor, addition + anchor))


def insert_menu_entry(path):
    text = path.read_text()
    # 4.6.x keeps Input directly under Setup; 4.7 (quattro) groups it under Setup -> Hardware.
    candidates = (
        ('  "setup.input": ', f'  "setup.trackpad": {TRACKPAD_ENTRY},\n'),
        ('  "setup.hardware.input": ', f'  "setup.hardware.trackpad": {TRACKPAD_ENTRY},\n'),
    )
    matched = [(anchor, addition) for anchor, addition in candidates if text.count(anchor) == 1]
    if len(matched) != 1 or '"setup.trackpad":' in text or '"setup.hardware.trackpad":' in text:
        raise ValueError(f'Unexpected Omarchy trackpad integration point in {path}')
    anchor, addition = matched[0]
    path.write_text(text.replace(anchor, addition + anchor, 1))


def prepare(runtime):
    defaults = runtime / 'default'
    insert_menu_entry(defaults / 'omarchy/omarchy-menu.jsonc')
    insert(defaults / 'hypr/omarchy.lua', '  require("default.hypr.bindings.utilities")',
           '  require("default.hypr.bindings.force-click")\n')
    target = defaults / 'hypr/bindings/force-click.lua'
    with target.open('x') as file:
        file.write(Path(__file__).with_name('force-click.lua').read_text())


if __name__ == '__main__':
    prepare(Path(sys.argv[1]))
