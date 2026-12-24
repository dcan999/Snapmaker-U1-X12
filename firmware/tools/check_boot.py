"""Read-only U1-X12 boot audit. Does not execute the captured scripts."""
import argparse
import ast
import hashlib
import json
from pathlib import Path


def digest(data):
    return hashlib.sha256(data).hexdigest()


def audit(worker, init, kiosk, app, live=False, config_path=None):
    tree = ast.parse(worker.read_bytes())
    info, = [ast.literal_eval(node.value) for node in tree.body
             if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name)
             and node.targets[0].id == "INFO"]
    pins = info["runtime_sha256"]
    if not pins or any(Path(name).name != name for name in pins):
        raise ValueError("Invalid manifest")
    bad = []
    for name, expected in pins.items():
        path = kiosk / name
        if path.is_symlink() or not path.is_file() or digest(path.read_bytes()) != expected:
            bad.append(name)
    print("Runtime matches", len(pins) - len(bad), "/", len(pins))
    if digest(init.read_bytes()) != info["enable_sha256"]:
        bad.append("S99u1x8ui")
    config = dict(info["defaults"])
    config.update(json.loads((config_path or kiosk / "switcher-config.json").read_bytes()))
    fingerprint = digest(json.dumps(config, sort_keys=True, separators=(",", ":")).encode())
    print("Gesture", config["corner"], config["hold_seconds"], "seconds")
    print("App version", json.loads(app.read_bytes())["version"])
    if live:
        script = Path("/etc/init.d/S90lmd").read_text()
        hook = any("nohup" in line and str(worker) in line
                   for line in script.splitlines() if not line.lstrip().startswith("#"))
        print("S90lmd worker launch line present", hook)
        print("Boot disabled marker present", (worker.parent / "disabled").exists())
        print("Overlay marker present", Path("/oem/.debug").exists())
        proof = json.loads((kiosk / "switcher-state/boot-qualification.json").read_bytes())
        valid = (proof.get("revision") == info["manager_revision"]
                 and proof.get("host_validation") is False
                 and proof.get("config_sha256") == fingerprint
                 and all(proof.get(key) is True for key in
                         ("react_ready", "stock_restored", "gesture_returned")))
        print("Saved device qualification matches", valid)
        if not valid:
            bad.append("device qualification")
    if bad:
        raise ValueError("Mismatch in " + ", ".join(bad))
    print("Manifest and init checksum verified. No services started.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--live", action="store_true")
    group.add_argument("--capture", type=Path, help="Original private reconstruction directory")
    args = parser.parse_args()
    try:
        if args.live:
            audit(Path("/oem/u1x8-boot/boot-start.py"), Path("/etc/init.d/S99u1x8ui"),
                  Path("/userdata/u1x8-kiosk-v0.1.0"),
                  Path("/userdata/u1x8-apps/current/u1x8-app.json"), True)
        else:
            ref = Path(__file__).resolve().parents[1] / "reference/boot"
            audit(ref / "boot-start.py", ref / "S99u1x8ui", args.capture / "kiosk",
                  ref / "u1x8-app.json", config_path=ref / "switcher-config.json")
    except (ValueError, KeyError, OSError, SyntaxError) as exc:
        raise SystemExit("Check incomplete or failed: " + str(exc))
