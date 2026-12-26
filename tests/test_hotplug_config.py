"""Verify the hotplug peripheral kernel config gate and Omarchy dependencies."""
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"


class HotplugPeripheralTests(unittest.TestCase):
    def test_manifest_parses_and_gate_enforces_required_drivers(self):
        manifest = SCRIPTS / "hotplug.config"
        gate = SCRIPTS / "check-hotplug-config.py"
        self.assertTrue(manifest.is_file())
        self.assertTrue(gate.is_file())
        with tempfile.TemporaryDirectory() as td:
            bad_cfg = Path(td) / ".config"
            bad_cfg.write_text("# Linux/arm64 7.3.0 Kernel Configuration\n# CONFIG_MT7925U is not set\n")
            res = subprocess.run([sys.executable, str(gate), str(manifest), str(bad_cfg)],
                                 capture_output=True, text=True)
            self.assertNotEqual(res.returncode, 0)
            self.assertIn("CONFIG_MT7925U", res.stderr)

    def test_omarchy_aurora_declares_hotplug_peripheral_userspace(self):
        pkgbuild = (ROOT / "packages/omarchy-aurora/PKGBUILD").read_text()
        for pkg in ("linux-firmware-marvell", "linux-firmware-qlogic", "usb_modeswitch",
                    "modemmanager", "exfatprogs", "ntfs-3g", "f2fs-tools", "xfsprogs",
                    "udftools", "pcsclite", "ccid", "ipp-usb", "sane-airscan", "libwacom"):
            with self.subTest(pkg=pkg):
                self.assertIn(f"'{pkg}'", pkgbuild)


if __name__ == "__main__":
    unittest.main()
