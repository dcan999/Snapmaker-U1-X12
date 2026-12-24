"""Offline regression checks. All devices are simulated."""
import contextlib
import importlib
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import build

IDS = dict(drive_5="105", drive_6="106", drive_7="107", drive_8="108",
           ahub="0000000000000001", ahub2="0000000000000002")


class Snapshot(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.output = Path(tmp.name) / "output"
        build.build(IDS, cls.output)
        sys.path.insert(0, str(cls.output / "kiosk"))
        cls.addClassCleanup(sys.path.pop, 0)
        cls.ui = importlib.import_module("dock_control")

    def test_invalid_bindings(self):
        for change in ({"drive_5": "106"}, {"drive_7": "0"}, {"ahub": "bad"},
                       {"drive_6": "4294967295"}, {"drive_8": "1+2"}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                build.validate(dict(IDS, **change))

    def test_payload(self):
        self.assertEqual(self.ui.can.SERIALS, {n: 100+n for n in range(5, 9)})
        self.assertEqual(len(self.ui.can.load_releases()), 3)
        for route in build.ROUTES:
            source = ROOT / "src/web/panel" / Path(route).name
            if route == "/u1x12-filament-service.js":
                source = ROOT / "src/web/embedded/filament.js"
            self.assertEqual(self.ui.PANEL_JS[route], source.read_bytes())

    @unittest.skipUnless(shutil.which("node"), "Install Node to check JavaScript")
    def test_javascript(self):
        for root in (ROOT / "src/web", self.output / "kiosk"):
            for path in sorted(root.rglob("*.js")):
                subprocess.run(["node", "--check", str(path)], check=True)

    def test_manual_endpoint(self):
        can = self.ui.can
        for action, errors, expected in [
            ("go_up", (9, -4), "Already raised"),
            ("go_down", (0, 0), "Already lowered"),
            ("go_down", (50, 50), "blocked"),
            ("go_up", (-240, 240), "delegated"),
            ("go_up", (90, -90), "blocked"),
        ]:
            with self.subTest(action=action, errors=errors):
                self.assertEqual(self.simulate(can, action, errors), expected)

    def simulate(self, can, action, errors):
        dock = object.__new__(self.ui.Dock)
        dock.lock = threading.Lock()
        dock.motion_lock = threading.Lock()
        dock.check = lambda: None
        dock.swap_test = SimpleNamespace(native=lambda **kw: {"manual_state": "idle"})
        dock.settings_need_restore = lambda drive: False
        dock.last_position = {}
        dock.last_jobs = {2: {}}
        dock.readings = {2: {}}
        dock.bench = None
        dock.report_path = self.output / "mock-report.json"
        dock.refs = {2: {
            side: dict(up=0, down=sign*85333, ppm=640/3, sign=sign)
            for side, sign in (("left", -1), ("right", 1))
        }}

        def feedback(controller, bus, bank, refs):
            drives = [
                SimpleNamespace(side=side, node=node, before=refs[side][action[3:]]+delta,
                                down_sign=refs[side]["sign"], tolerance=64, ppm=640/3,
                                flags=0, prior_qe=0)
                for node, side, delta in zip(can.NODES[bank], ("left", "right"), errors)
            ]
            return drives, {d.node: d.before for d in drives}

        with contextlib.ExitStack() as stack:
            stack.enter_context(patch.object(can, "require_idle"))
            stack.enter_context(patch.object(can, "bus_session", return_value=contextlib.nullcontext((0, 1))))
            stack.enter_context(patch.object(can, "read_parked_pair", feedback))
            original = stack.enter_context(patch.object(can.Dock, "run"))
            dock.motion_lock.acquire()
            dock.run(dict(id="test", action=action, dock=2, side="both", down_cw="left"))
            if original.called:
                dock.motion_lock.release()
                return "delegated"
            self.assertFalse(dock.motion_lock.locked())
            result = dock.last_jobs[2]["dock"]
            if "error" in result:
                return "blocked"
            self.assertTrue(result["no_motion"])
            return result["outcome"]
