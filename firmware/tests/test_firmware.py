"""Verify the archived DPM artifacts without connecting to an MCU."""
import ast
import hashlib
import json
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
DPM = ROOT / "mcu/ahub/dpm/releases/0.1.0"


class Firmware(unittest.TestCase):
    def test_release_files(self):
        expected = {
            "uf2": "f09aea7dbede3ebfc4fcac22e957a9235f542c8f4dbc0bcd668c9174d03b5fc3",
            "dict": "ed0935946647343c8a5db9ea128a42fc574ea3f5f7af5331535521d6ce1329d6",
        }
        for ext, digest in expected.items():
            data = (DPM / f"U1X12_AHUB_DPM.{ext}").read_bytes()
            self.assertEqual(hashlib.sha256(data).hexdigest(), digest)

    def test_host_command_formats(self):
        commands = json.loads((DPM / "U1X12_AHUB_DPM.dict").read_bytes())["commands"]
        host = ast.parse((ROOT / "src/klipper/extras/u1x12_dpm.py").read_bytes())
        expected = {"CONFIG_COMMAND", "RATE_COMMAND"}
        formats = {n.targets[0].id: ast.literal_eval(n.value) for n in host.body
                   if isinstance(n, ast.Assign) and isinstance(n.targets[0], ast.Name)
                   and n.targets[0].id in expected}
        self.assertEqual(set(formats), expected)
        for fmt in formats.values():
            self.assertIn(fmt, commands)
