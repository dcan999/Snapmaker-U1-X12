"""Prepare a private U1-X12 v1.0.0 review directory on Linux. No printer access."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "direct"))
from assemble import integrate
from check import EXPECTED
import build
from check_boot import audit

WARNING = """OFFLINE REVIEW ONLY. Clean installation remains unverified.
The generated files contain machine identifiers. Keep this directory private.
Do not copy the directory onto a printer. No stock configuration was merged.
Physical Dock 2 uses AHub2 and [u1x8_presence Dock3].
Physical Dock 3 uses ahub and [u1x8_presence]. Verify both banks physically.
Verify /userdata/u1x12-setup-v1/usb.json, all 12 Direct dependencies,
display runtime, service permissions, local calibration and boot qualification.
Boot integrity checks are unchanged. Reconcile any mismatch before deployment.
See docs/manual-installation.md at the repository root for remaining checks.
"""


# Only these generated modules embed local serials in the v1.0.0 boot set.
IDENTITY_FILES = {"can_dock_motion.py", "uirobot_four_drive.py", "x12_setup.py"}
INPUTS = {
    "reference/boot/boot-start.py": "3f74c6336d1876573b6d89721783290792a1f16563202f8307afe28ac6cb2858",
    "reference/boot/u1x8-app.json": "0636f1be4fb25fe1d89c943707eead556833dc7440eb7c96cfdc4eaa7b44f8ff",
    "tools/build.py": "e6f91dd8e24362ea8d49d6c4ec21ee43f22052830dc5d013fbe0d8c7c804e5d8",
    "src/kiosk/can_dock_motion.py.in": "888ca966e0e244b850579fd81f50da663b86bb97f67dcb136391611c118a546d",
    "src/kiosk/uirobot_four_drive.py.in": "8a85644b07c8f567e2064e96faaff542fe67212e40980a7620adfb26c2bcb273",
    "src/kiosk/x12_setup.py.in": "7fc4782a032387062563d067028f83672a8cbad0aaa00af34f4d2f158990beff",
    "src/drives/U1X12_UIRobot_Pair_Setup_v0.1.0.py": "f347a2524875813e61353c4113c1194a29128aeed6b9176a116c72939a4965d5",
    "src/drives/U1X12_UIRobot_Paired_Swap_Bench_v0.1.0.py.in": "9392cfb75a601f0fba83b81aaf1a111f74fd2d75b020db2185e814311bb0f777",
    "src/drives/U1X12_UIRobot_Swap_Bench_Test_v0.1.0.py.in": "c8fe758325d5bf6ea0977a255b91af7b2dcb867648b1ee07e8cbc413e8b36c70",
}


def verify_inputs():
    for name, expected in INPUTS.items():
        path = ROOT / name
        if path.is_symlink() or hashlib.sha256(path.read_bytes()).hexdigest() != expected:
            raise ValueError("Unexpected v1.0.0 input: " + name)
    for label in build.HELPERS:
        path = ROOT / "src/drives" / f"U1X12_UIRobot_{label}_v0.1.0.py"
        if path.exists() and str(path.relative_to(ROOT)) not in INPUTS:
            raise ValueError("Unexpected helper override: " + path.name)


def unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("Duplicate JSON key")
    return obj


def prepare(ids, dest):
    verify_inputs()
    build.build(ids, dest)
    identity_hashes = {name: hashlib.sha256((dest / "kiosk" / name).read_bytes()).digest()
                       for name in IDENTITY_FILES}
    shutil.copy2(ROOT / "reference/boot/u1x8-app.json", dest / "react/u1x8-app.json")
    extras = dest / "klipper/extras"
    demo = extras / "u1x12_print_demo.py"
    digest = hashlib.sha256(demo.read_bytes()).hexdigest()
    if digest != EXPECTED["/home/lava/klipper/klippy/extras/" + demo.name]:
        raise ValueError("Unexpected base print module")
    demo.write_text(integrate(demo.read_text()))
    ignore = shutil.ignore_patterns("__pycache__", "*.pyc")
    shutil.copytree(ROOT / "direct/x12_direct", extras / "x12_direct", ignore=ignore)
    service = dest / "direct"
    service.mkdir()
    for name in ("broker.py", "S98x12direct"):
        shutil.copy2(ROOT / "direct" / name, service / name)
    boot = dest / "boot-review"
    shutil.copytree(ROOT / "reference/boot", boot, ignore=ignore)
    subprocess.run(["patch", "--batch", "--forward", "--fuzz=0", "-p3",
                    "-i", str(ROOT / "direct/boot-start.patch")], cwd=boot, check=True)
    for script in (service / "S98x12direct", boot / "S99u1x8ui"):
        subprocess.run(["sh", "-n", str(script)], check=True)
    for path in dest.rglob("*.py"):
        compile(path.read_bytes(), str(path), "exec")
    if not (extras / "x12_direct/sd_bridge.py").is_file():
        raise ValueError("Missing Direct adapter")
    if "S98x12direct" not in (boot / "boot-start.py").read_text():
        raise ValueError("Missing boot fallback")
    report = check_manifest(dest, identity_hashes)
    print(report)
    (dest / "READ-FIRST.txt").write_text(WARNING + "\n" + report + "\n")
    lines = [hashlib.sha256(p.read_bytes()).hexdigest() + "  " +
             str(p.relative_to(dest)) + "\n" for p in sorted(dest.rglob("*")) if p.is_file()]
    (dest / "SHA256SUMS").write_text("".join(lines))
    print(f"Prepared {len(lines)} files and a local checksum list.")


def check_manifest(dest, identity_hashes):
    boot = dest / "boot-review"
    for name in IDENTITY_FILES:
        path = dest / "kiosk" / name
        if path.is_symlink() or hashlib.sha256(path.read_bytes()).digest() != identity_hashes[name]:
            raise ValueError("Generated identity module changed: " + name)
    try:
        audit(boot / "boot-start.py", boot / "S99u1x8ui", dest / "kiosk",
              boot / "u1x8-app.json", config_path=boot / "switcher-config.json")
        report = "Reference runtime hashes match. Hardware qualification still required."
    except ValueError as exc:
        prefix = "Mismatch in "
        names = set(str(exc).removeprefix(prefix).split(", "))
        if not str(exc).startswith(prefix) or not names <= IDENTITY_FILES:
            raise
        report = "WARNING: Local identity hashes differ. Do not deploy. " + str(exc)
    return report



def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ids", type=Path, help="Private identities JSON")
    parser.add_argument("--output", type=Path, help="New directory outside the repository")
    args = parser.parse_args()
    if bool(args.ids) != bool(args.output):
        parser.error("Use --ids and --output together, or neither for a temporary demo")
    if sys.version_info < (3, 10) or sys.platform != "linux":
        parser.error("Use Linux or WSL with Python 3.10+")
    for command in ("patch", "sh", "node"):
        if not shutil.which(command):
            parser.error("Missing command: " + command)
    if int(subprocess.check_output(["node", "-p", "process.versions.node.split('.')[0]"])) < 18:
        parser.error("Use Node.js 18+")
    os.umask(0o077)
    if args.ids:
        target = args.output.resolve()
        if target.is_relative_to(ROOT.parent) or os.path.lexists(args.output):
            parser.error("Choose a new directory outside the project")
        ids = json.loads(args.ids.read_text(), object_pairs_hook=unique)
    else:
        ids = dict(drive_5="105", drive_6="106", drive_7="107", drive_8="108",
                   ahub="0000000000000001", ahub2="0000000000000002")
    build.validate(ids)
    suite = unittest.defaultTestLoader.discover(str(ROOT / "tests"))
    if suite.countTestCases() < 11 or not unittest.TextTestRunner().run(suite).wasSuccessful():
        raise SystemExit("Offline checks failed or incomplete")
    with tempfile.TemporaryDirectory(dir=target.parent if args.ids else None) as tmp:
        stage = Path(tmp) / "review"
        prepare(ids, stage)
        if args.ids:
            target.mkdir(mode=0o700)
            for item in stage.iterdir():
                item.rename(target / item.name)
            print("Private review directory:", target)
        else:
            print("Demo complete. Synthetic output discarded.")
    print(WARNING)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        raise SystemExit("Preparation failed: " + str(exc))
