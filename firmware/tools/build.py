"""Reconstruct the base kiosk, Klipper extras and React assets offline."""
import argparse
import base64
import hashlib
import json
import re
import shutil
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
ROUTES = ("/assets/index-BdBzjHQK.js", "/u1x12-offset-calibration.js",
          "/u1x12-filament-service.js", "/u1x12-manual-toolheads.js")
HELPERS = ("Swap_Bench_Test", "Pair_Setup", "Paired_Swap_Bench")
DRIVES = tuple(f"drive_{i}" for i in range(5, 9))
HUBS = ("ahub", "ahub2")


def validate(ids):
    if not isinstance(ids, dict) or set(ids) != set(DRIVES + HUBS):
        raise ValueError("Expected four drive IDs and two hub IDs")
    for key, value in ids.items():
        pattern = r"[1-9][0-9]{0,9}" if key in DRIVES else r"[0-9A-Fa-f]{16}"
        if not isinstance(value, str) or not re.fullmatch(pattern, value):
            raise ValueError(f"Invalid identity for {key}")
        if key in DRIVES and int(value) >= 0xffffffff:
            raise ValueError("Invalid drive serial")
    if len(set(v.lower() for v in ids.values())) != len(ids):
        raise ValueError("Duplicate identity")


def pack(data):
    return base64.b64encode(zlib.compress(data, 9)).decode("ascii")


def render(path, values):
    text = path.read_bytes().decode()
    return re.sub(r"@@(\w+)@@", lambda m: values[m[1]], text).encode()


def build(ids, output):
    validate(ids)
    values = ids.copy()
    helpers = []
    for label in HELPERS:
        name = f"U1X12_UIRobot_{label}_v0.1.0.py"
        path = SRC / "drives" / name
        data = render(path if path.exists() else path.with_suffix(".py.in"), ids)
        compile(data, name, "exec")
        helpers.append((name, hashlib.sha256(data).hexdigest(), pack(data)))
    values["helpers"] = repr(tuple(helpers))
    panel = {r: (SRC / "web/panel" / Path(r).name).read_bytes().decode() for r in ROUTES}
    values["panel"] = repr(pack(json.dumps(panel).encode()))
    for js in (SRC / "web/embedded").glob("*.js"):
        values[js.stem] = repr(js.read_bytes().decode())

    output.mkdir(exist_ok=False)
    for directory in ("kiosk", "klipper/extras"):
        target = output / directory
        target.mkdir(parents=True)
        for path in sorted((SRC / directory).iterdir()):
            if not path.is_file():
                continue
            name = path.stem if path.suffix == ".in" else path.name
            data = render(path, values) if path.suffix == ".in" else path.read_bytes()
            if name.endswith(".py"):
                compile(data, name, "exec")
            (target / name).write_bytes(data)
    shutil.copytree(SRC / "web/base", output / "react")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("identities", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    build(json.loads(args.identities.read_text()), args.output)
