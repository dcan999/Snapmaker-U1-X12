# U1X8 ADock carriage path preview for the Snapmaker U1 Klipper fork.
# SPDX-License-Identifier: GPL-3.0-or-later
"""Add [u1x8_adock_preview] to load the two supervised bench commands."""

import json
import math
import os
from pathlib import Path
import tempfile


PREVIEW_SPEED = 5.0  # mm/s
PREVIEW_REVISION = "0.9.11"
BENCH_SPEED_SCALE = 1.0
FIXED_TEST_SPEED = 5.0  # mm/s fallback when no saved test profile exists.
FIXED_TEST_ACCEL = 100.0  # mm/s^2; preserve any lower native/current limit.
POSITION_TOLERANCE = 0.05  # mm
DEFAULT_DOCK_Y = 112.2  # Stock Y332.2 translated 220 mm forward.
DEFAULT_CLEAR_Y = 1.0  # ADock lowering and withdrawal staging for the dry run.
BENCH_TRANSFER_Y = 20.0  # Rear edge of the front transfer corridor.
STOCK_TRANSFER_LIMIT_Y = 250.0  # Nominal forward edge of the stock approach.
STOCK_APPROACH_DISTANCE = 82.2  # Nominal stock idle Y250 to seated Y332.2.
STOCK_ALIGNMENT_LEAD = 0.5  # Approach X from the same side as the OEM routine.
# Stock X and pickup direction, in station order, for a dock translated only in Y.
STOCK_STATIONS = ((35.0, 1), (102.7, -1), (170.2, -1), (237.7, -1))
STOCK_TOOLS = ("extruder", "extruder1", "extruder2", "extruder3")
PROFILE_PATH = "/userdata/u1x8-fixed-dock-test-v0.1.0/profile/settings.json"


def validate_profile(value, rear_y=None):
    if not isinstance(value, dict) or type(value.get("schema")) is not int:
        raise ValueError("Expected a schema 1 or 2 AUX test profile")
    keys = {"schema", "speed_scale", "clear_y"}
    if value["schema"] == 2:
        keys |= {"accel", "queued"}
    elif value["schema"] != 1:
        raise ValueError("Expected a schema 1 or 2 AUX test profile")
    if set(value) != keys:
        raise ValueError("Unexpected AUX test profile fields")
    scale, clear_y = value["speed_scale"], value["clear_y"]
    if (type(scale) not in (int, float) or type(clear_y) not in (int, float)
            or not math.isfinite(scale) or not math.isfinite(clear_y)
            or not 0 < scale <= 1 or clear_y < 0
            or (rear_y is not None and not clear_y < rear_y)):
        raise ValueError("Require 0 < SPEED_SCALE <= 1 and 0 <= CLEAR_Y < pickup Y")
    accel, queued = value.get("accel", FIXED_TEST_ACCEL), value.get("queued", False)
    if (accel != "stock" and (type(accel) not in (int, float)
            or not math.isfinite(accel) or accel <= 0)) or type(queued) is not bool:
        raise ValueError("Require ACCEL=STOCK or a positive finite acceleration, and QUEUED=0 or 1")
    return {"schema": 2, "speed_scale": float(scale), "clear_y": float(clear_y),
            "accel": accel if accel == "stock" else float(accel), "queued": queued}


def make_path(path, x, y, clear_y, direction, insertion, latch, relief, *, stage_at_clear_y=False):
    approach_y = max(clear_y, y - insertion)
    # Keep lateral travel in front of the dock approach. Custom previews with
    # insufficient approach distance retain their original square alignment.
    transfer_y = clear_y
    if not stage_at_clear_y:
        transfer_y = max(clear_y, min(BENCH_TRANSFER_Y, y - STOCK_APPROACH_DISTANCE, approach_y))
    latch_x = x + direction * latch
    withdrawal_x = x + direction * (latch - relief)
    lead_x = direction * STOCK_ALIGNMENT_LEAD
    if path == "PICK":
        return [
            ("pre-align", x - lead_x, transfer_y),
            ("align", x, transfer_y),
            ("approach", x, approach_y),
            ("insert", x, y),
            ("latch", latch_x, y),
            ("relieve", withdrawal_x, y),
            ("withdraw", withdrawal_x, clear_y),
        ]
    return [
        ("pre-align", withdrawal_x - lead_x, transfer_y),
        ("align", withdrawal_x, transfer_y),
        ("approach", withdrawal_x, approach_y),
        ("insert", withdrawal_x, y),
        ("unlatch", x, y),
        ("withdraw", x, clear_y),
    ]


def describe_cleaning(tool, x, dock_y, direction, withdrawal_x):
    y_shift = dock_y - DEFAULT_DOCK_Y
    purge_y = 80.5 + y_shift
    purge_x = x + direction * 10.0
    brush_x = x + direction * 5.0
    cutoff_x = x + direction * 0.5
    return "\n".join([
        f"T{tool} CLEAN preview, machine coordinates (CAD readout only)",
        f"Half-length brush envelope: Y{98.0 + y_shift:.3f} to Y{105.5 + y_shift:.3f}, "
        f"X{min(brush_x, purge_x):.3f} to X{max(brush_x, purge_x):.3f}",
        f"Purge: X{purge_x:.3f} Y{purge_y:.3f}",
        f"PTFE cutoff: Y{purge_y - 1.0:.3f}, three round trips from X{purge_x:.3f} to X{cutoff_x:.3f}",
        f"Waste knock-off: Y{purge_y - 8.0:.3f} to Y{purge_y - 5.5:.3f} "
        f"in 0.5 mm increments, two round trips from X{purge_x:.3f} to X{x:.3f}",
        f"Withdrawal: return to X{withdrawal_x:.3f}, then pull straight to Y{DEFAULT_CLEAR_Y:.3f}",
        "X positions assume stock brush, cutoff bar and catcher offsets. Verify each station in CAD.",
    ])


class ADockPreview:
    def __init__(self, config):
        self.printer = config.get_printer()
        self.reactor = self.printer.get_reactor()
        self.plan = None
        self.bench_z = None
        self.simulated_tool = None
        self.test_speed_scale = None
        self.test_accel = FIXED_TEST_ACCEL
        self.test_queued = False
        self.clear_y = DEFAULT_CLEAR_Y
        path = config.get("profile_path", PROFILE_PATH)
        self.profile_path = Path(path) if path else None
        if self.profile_path is not None and os.path.lexists(self.profile_path):
            if self.profile_path.is_symlink() or not self.profile_path.is_file():
                raise config.error("AUX test profile must be a regular file")
            try:
                fixed = self.fixed_guard()
                profile = validate_profile(json.loads(self.profile_path.read_text()),
                                           fixed.rear_y if fixed is not None else None)
            except (OSError, ValueError) as exc:
                raise config.error("Invalid AUX test profile: " + str(exc)) from exc
            self.test_speed_scale, self.clear_y = profile["speed_scale"], profile["clear_y"]
            self.test_accel, self.test_queued = profile["accel"], profile["queued"]
        self.printer.register_event_handler("klippy:shutdown", self.clear_plan)
        self.printer.register_event_handler("klippy:shutdown", self.disarm_bench)
        gcode = self.printer.lookup_object("gcode")
        self.gcode = gcode
        gcode.register_command(
            "UX_ADOCK_PREVIEW", self.cmd_preview,
            desc="List provisional ADock pickup, place, or cleaning coordinates",
        )
        gcode.register_command(
            "UX_ADOCK_STEP", self.cmd_step,
            desc="Move the empty U1 carriage through one preview segment",
        )
        gcode.register_command(
            "UX_ADOCK_BENCH", self.cmd_bench,
            desc="Arm or run a supervised raised-dock tool exchange dry run",
        )
        gcode.register_command("UX_ADOCK_TEST_CONFIG", self.cmd_test_config,
                               desc="Read or set the idle, disarmed fixed-dock test profile")

    def get_status(self, eventtime):
        fixed = self.fixed_guard()
        return {"bench_version": 2, "armed": self.bench_z is not None,
                "simulated_tool": self.simulated_tool, "speed_scale": BENCH_SPEED_SCALE,
                "preview_revision": PREVIEW_REVISION,
                "fixture_mode": "fixed_down" if fixed is not None else "raised_dry_run",
                "motion_mode": ("stock_scaled" if self.test_speed_scale is not None else "slow_test") if fixed is not None else "stock",
                "test_speed_mm_s": FIXED_TEST_SPEED if fixed is not None and self.test_speed_scale is None else None,
                "test_speed_scale": self.test_speed_scale if fixed is not None else None,
                "test_clear_y": self.clear_y if fixed is not None else None,
                "test_dock_y": fixed.rear_y if fixed is not None else None,
                "test_profile_version": 2,
                "test_accel_mode": ("stock" if self.test_accel == "stock" else "capped") if fixed is not None else None,
                "test_accel_mm_s2": self.test_accel if fixed is not None and self.test_accel != "stock" else None,
                "test_queued": self.test_queued if fixed is not None else None}

    def fixed_guard(self):
        return self.printer.lookup_object("u1x8_adock_y_guard", None)

    def disarm_bench(self):
        self.bench_z = None
        self.simulated_tool = None

    def clear_plan(self):
        self.plan = None

    def cmd_test_config(self, gcmd):
        params = gcmd.get_command_parameters()
        fixed = self.fixed_guard()
        if fixed is None:
            raise gcmd.error("Test profile settings require the fixed-dock guard")
        if not params:
            gcmd.respond_info(json.dumps(self.get_status(self.reactor.monotonic()), sort_keys=True))
            return
        if (set(params) - {"SPEED_SCALE", "CLEAR_Y", "PULL_OUT", "ACCEL", "QUEUED"}
                or {"CLEAR_Y", "PULL_OUT"}.issubset(params)):
            raise gcmd.error("Use SPEED_SCALE, ACCEL, QUEUED and either CLEAR_Y or PULL_OUT")
        if self.bench_z is not None or self.simulated_tool is not None:
            raise gcmd.error("Place the AUX tool and disarm before changing the test profile")
        toolhead = self.printer.lookup_object("toolhead")
        toolhead.wait_moves()
        self.check_bench_state(gcmd, self.reactor.monotonic())
        if self.test_speed_scale is None and "SPEED_SCALE" not in params:
            raise gcmd.error("Specify SPEED_SCALE when creating the first saved test profile")
        scale = gcmd.get_float("SPEED_SCALE", self.test_speed_scale) if "SPEED_SCALE" in params else self.test_speed_scale
        clear_y = (fixed.rear_y - gcmd.get_float("PULL_OUT", above=0)
                   if "PULL_OUT" in params else gcmd.get_float("CLEAR_Y", self.clear_y))
        accel = self.test_accel
        if "ACCEL" in params:
            accel = "stock" if str(gcmd.get("ACCEL")).upper() == "STOCK" else gcmd.get_float("ACCEL", above=0)
        queued = bool(gcmd.get_int("QUEUED", int(self.test_queued), minval=0, maxval=1))
        try:
            profile = validate_profile({"schema": 2, "speed_scale": scale, "clear_y": clear_y,
                                        "accel": accel, "queued": queued}, fixed.rear_y)
            fixed.validate_y(profile["clear_y"])
        except ValueError as exc:
            raise gcmd.error(str(exc)) from exc
        if self.profile_path is None or self.profile_path.parent.is_symlink() or not self.profile_path.parent.is_dir():
            raise gcmd.error("Install the matching writable profile directory before saving settings")
        if os.path.lexists(self.profile_path) and (self.profile_path.is_symlink() or not self.profile_path.is_file()):
            raise gcmd.error("Refusing an unexpected profile file")
        raw = (json.dumps(profile, sort_keys=True, indent=2) + "\n").encode()
        temporary = None
        try:
            fd, temporary = tempfile.mkstemp(prefix=".profile-", dir=str(self.profile_path.parent))
            with os.fdopen(fd, "wb") as stream:
                os.fchmod(stream.fileno(), 0o600)
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.profile_path)
        except OSError as exc:
            raise gcmd.error("Could not save the profile; settings unchanged: " + str(exc)) from exc
        finally:
            if temporary is not None and os.path.exists(temporary):
                os.unlink(temporary)
        self.test_speed_scale, self.clear_y = profile["speed_scale"], profile["clear_y"]
        self.test_accel, self.test_queued = profile["accel"], profile["queued"]
        self.clear_plan()
        gcmd.respond_info("Saved AUX test: %.1f%% stock speeds, machine CLEAR_Y=%.3f, pull-out %.3f mm; acceleration %s; %s"
                          % (100*self.test_speed_scale, self.clear_y, fixed.rear_y-self.clear_y,
                             "native per station" if accel == "stock" else "cap %.0f mm/s^2" % accel,
                             "queued per pickup/place" if queued else "stop after each segment"))

    def cmd_preview(self, gcmd):
        self.clear_plan()
        tool = gcmd.get_int("TOOL", minval=4, maxval=7)
        path = gcmd.get("PATH").upper()
        if path not in ("PICK", "PLACE", "CLEAN"):
            raise gcmd.error("Use PATH=PICK, PLACE or CLEAN")
        stock_x, stock_direction = STOCK_STATIONS[tool - 4]
        fixed = self.fixed_guard()
        direction = gcmd.get_int("DIR", stock_direction)
        if direction not in (-1, 1):
            raise gcmd.error("DIR must be -1 or 1 and denotes the pickup latch direction")
        x = gcmd.get_float("X", stock_x + (fixed.x_offset if fixed is not None else 0.0))
        y = gcmd.get_float("Y", fixed.rear_y if fixed is not None else DEFAULT_DOCK_Y)
        latch = gcmd.get_float("LATCH", 10.0, above=0.0)
        relief = gcmd.get_float("RELIEF", 1.5, minval=0.0)
        if not all(map(math.isfinite, (x, y, latch, relief))):
            raise gcmd.error("All coordinates and distances must be finite")
        if relief >= latch:
            raise gcmd.error("Require RELIEF < LATCH")
        if path == "CLEAN":
            gcmd.respond_info(describe_cleaning(tool, x, y, direction, x + direction * (latch - relief)))
            return
        clear_y = gcmd.get_float("CLEAR_Y", self.clear_y if fixed is not None else DEFAULT_CLEAR_Y)
        insertion = gcmd.get_float("INSERT", 5.0, above=0.0)
        if not (math.isfinite(clear_y) and math.isfinite(insertion)) or clear_y >= y:
            raise gcmd.error("Require finite INSERT and CLEAR_Y < Y")

        toolhead = self.printer.lookup_object("toolhead")
        status = toolhead.get_status(self.reactor.monotonic())
        lo, hi = status["axis_minimum"], status["axis_maximum"]
        points = make_path(path, x, y, clear_y, direction, insertion, latch, relief)
        for label, px, py in points:
            if fixed is not None:
                fixed.validate_y(py)
            if not (lo[0] <= px <= hi[0] and lo[1] <= py <= hi[1]):
                raise gcmd.error(f"{label} X{px:.3f} Y{py:.3f} is outside configured XY limits")

        current = tuple(toolhead.get_position()[:3])
        report = [f"T{tool} {path} preview, machine XY, {PREVIEW_SPEED:g} mm/s"]
        report.extend(f"{i}. {label}: X{px:.3f} Y{py:.3f}"
                      for i, (label, px, py) in enumerate(points, 1))
        if fixed is not None and not fixed.get_status(self.reactor.monotonic())["ready"]:
            report.append("Motion locked. Empty the carriage, clear the front homing path, "
                          "then use UX_ADOCK_GUARD_PREPARE FRONT_CLEAR=1.")
        elif not set("xy").issubset(status["homed_axes"]):
            report.append("Path listed. Home XY with the normal U1 procedure before staging.")
        elif abs(current[1] - clear_y) > POSITION_TOLERANCE:
            report.append(f"Path listed. Stage at machine Y{clear_y:.3f} and preview again.")
        else:
            self.plan = (tool, path, current, points, 0)
            report.append(f"Start X{current[0]:.3f} Y{current[1]:.3f} Z{current[2]:.3f}")
            report.append("Confirm fixture clearance and an empty carriage before each step.")
        gcmd.respond_info("\n".join(report))

    def check_bench_state(self, gcmd, eventtime, allow_stock_attached=False):
        print_stats = self.printer.lookup_object("print_stats")
        if print_stats.get_status(eventtime)["state"] not in ("standby", "complete", "cancelled"):
            raise gcmd.error("Preview requires an idle printer with no paused job")
        sdcard = self.printer.lookup_object("virtual_sdcard", None)
        pause_resume = self.printer.lookup_object("pause_resume", None)
        if ((sdcard is not None and sdcard.is_active())
                or (pause_resume is not None
                    and pause_resume.get_status(eventtime)["is_paused"])):
            raise gcmd.error("Preview requires an idle printer with no paused job")
        attached = None
        for index, name in enumerate(STOCK_TOOLS):
            extruder = self.printer.lookup_object(name, None)
            state = extruder.get_park_detector_status() if extruder is not None else None
            if (state and state.get("state") == "PARKED"
                    and state.get("park_pin") is True and state.get("active_pin") is False
                    and state.get("grab_valid_pin") is False):
                continue
            if (allow_stock_attached and attached is None and state
                    and state.get("state") == "ACTIVATE" and state.get("park_pin") is False
                    and state.get("active_pin") is True and state.get("grab_valid_pin") is True):
                attached = index
                continue
            raise gcmd.error(f"Unverified stock tool state for {name}")
        heaters = self.printer.lookup_object("heaters")
        for name in heaters.get_all_heaters():
            heater = heaters.lookup_heater(name.split()[-1])
            if heater.get_status(eventtime)["target"] != 0:
                raise gcmd.error("Set all heater targets to zero before preview motion")
        return attached

    def bench_motion_status(self, gcmd, toolhead, *, require_xy=True, allow_z_hop=False):
        fixed = self.fixed_guard()
        if fixed is not None:
            fixed.require_ready()
        toolhead.wait_moves()
        if self.printer.is_shutdown():
            raise gcmd.error("Klipper is shut down")
        status = toolhead.get_status(self.reactor.monotonic())
        if require_xy and not set("xy").issubset(status["homed_axes"]):
            raise gcmd.error("XY must be homed")
        if toolhead.get_kinematics().ignore_check_move_limit:
            raise gcmd.error("Normal U1 travel limit checks must be active")
        if (not allow_z_hop and self.bench_z is not None
                and abs(toolhead.get_position()[2] - self.bench_z) > POSITION_TOLERANCE):
            raise gcmd.error("Bed position changed since bench arming")
        return status

    def cmd_bench(self, gcmd):
        self.clear_plan()
        fixed = self.fixed_guard()
        mode = "fixed-down AUX bench" if fixed is not None else "raised-dock bench"
        toolhead = self.printer.lookup_object("toolhead")
        if "ARM" in gcmd.get_command_parameters():
            if fixed is not None and self.simulated_tool is not None:
                raise gcmd.error("Place the AUX tool before arming or disarming the fixed-dock test")
            self.disarm_bench()
            if gcmd.get_int("ARM", minval=0, maxval=1):
                if gcmd.get_int("CLEARANCE", 0) != 1:
                    raise gcmd.error(
                        "Verify the fixed fixture, measured machine Y, station X and bed clearance; "
                        "then use ARM=1 CLEARANCE=1" if fixed is not None else
                        "Secure ADock raised and verify clearance for native XY homing "
                        "and the full exchange, then use ARM=1 CLEARANCE=1"
                    )
                self.bench_motion_status(gcmd, toolhead, require_xy=False)
                self.check_bench_state(gcmd, self.reactor.monotonic(), allow_stock_attached=fixed is None)
                self.bench_z = toolhead.get_position()[2]
            gcmd.respond_info("U1X8 " + mode + " " + ("armed" if self.bench_z is not None else "disarmed"))
            return

        if self.bench_z is None:
            raise gcmd.error("The " + mode + " is disarmed")
        action = gcmd.get("ACTION").upper()
        tool = gcmd.get_int("TOOL", minval=0, maxval=7)
        source = gcmd.get_int("FROM", minval=-1, maxval=7)
        if fixed is not None and (tool < 4 or 0 <= source < 4):
            raise gcmd.error("Fixed-down fixture permits AUX T4-T7 only; stock exchanges are blocked")
        status = self.bench_motion_status(gcmd, toolhead, require_xy=False)
        attached = self.check_bench_state(gcmd, self.reactor.monotonic(), allow_stock_attached=fixed is None)
        logical = status["extruder"]
        if logical not in STOCK_TOOLS or (attached is not None and logical != STOCK_TOOLS[attached]):
            raise gcmd.error("Unexpected native tool selection for the raised-dock bench")
        if attached is not None and self.simulated_tool is not None:
            self.disarm_bench()
            raise gcmd.error("A real stock tool appeared during a simulated exchange. Inspect the carriage.")
        current = self.simulated_tool if self.simulated_tool is not None else attached
        if source != (-1 if current is None else current):
            raise gcmd.error("The attached tool changed before the bench exchange")
        if action == "ATTACH" and current != tool:
            target = tool
        elif action == "DETACH" and current == tool:
            target = None
        else:
            raise gcmd.error("Invalid bench action for the currently attached tool")
        if source < 4 and (target is None or target < 4):
            raise gcmd.error("Use native stock pickup or parking for this exchange")

        points = []
        stock_accels = []
        station_ends = set()
        clear_y = self.clear_y if fixed is not None else DEFAULT_CLEAR_Y
        if fixed is not None:
            if self.test_speed_scale is not None:
                try:
                    validate_profile({"schema": 2, "speed_scale": self.test_speed_scale, "clear_y": clear_y,
                                      "accel": self.test_accel, "queued": self.test_queued}, fixed.rear_y)
                except ValueError as exc:
                    raise gcmd.error(str(exc)) from exc
            fixed.validate_y(clear_y)
            if clear_y >= fixed.rear_y:
                raise gcmd.error("Test clearance Y must be in front of pickup Y")
        for station, path in ((source, "PLACE"), (target, "PICK")):
            if station is not None and station >= 4:
                index = station - 4
                stock = self.printer.lookup_object(STOCK_TOOLS[index])
                x, direction = STOCK_STATIONS[index]
                if fixed is not None:
                    x += fixed.x_offset
                stock_accels.append(stock.switch_accel)
                speeds = {"insert": stock.slow_move_speed, "unlatch": stock.slow_move_speed,
                          "latch": stock.grab_speed, "relieve": stock.grab_speed}
                # Simulate lowering at Y1 before the first aux approach.
                # A second aux leg in this exchange shares the lowered dock.
                path_points = make_path(
                    path, x, fixed.rear_y if fixed is not None else DEFAULT_DOCK_Y,
                    clear_y, direction, 5.0, 10.0, 1.5,
                    stage_at_clear_y=not points,
                )
                points.extend(
                    (px, py, (self.test_speed_scale * speeds.get(label, stock.fast_move_speed)
                              if self.test_speed_scale is not None else min(FIXED_TEST_SPEED, speeds.get(label, stock.fast_move_speed)))
                     if fixed is not None else BENCH_SPEED_SCALE * speeds.get(label, stock.fast_move_speed),
                     stock.switch_accel)
                    for label, px, py in path_points
                )
                station_ends.add(len(points) - 1)
        lo, hi = status["axis_minimum"], status["axis_maximum"]
        picking_stock = target is not None and target < len(STOCK_TOOLS)
        stock_clear_y = None
        if attached is not None or picking_stock:
            # Cross no farther back than the nominal idle line or any
            # calibrated stock idle line.
            stock_idle_ys = [
                self.printer.lookup_object(name).y_idle_position for name in STOCK_TOOLS
            ]
            if any(y is None or not max(lo[1], BENCH_TRANSFER_Y) <= y <= hi[1]
                   for y in stock_idle_ys):
                raise gcmd.error("Stock dock idle positions are invalid for the mixed bench route")
            stock_clear_y = min(STOCK_TRANSFER_LIMIT_Y, *stock_idle_ys)
        if picking_stock:
            stock = self.printer.lookup_object(STOCK_TOOLS[target])
            if stock.xy_park_position is None:
                raise gcmd.error("Stock pickup coordinates are unavailable")
            # Hand off at the first alignment point used by native PICK.
            lead_x = -STOCK_ALIGNMENT_LEAD if stock.grab_dir else STOCK_ALIGNMENT_LEAD
            points.append((stock.xy_park_position[0] + lead_x, stock_clear_y,
                           BENCH_SPEED_SCALE * stock.fast_move_speed, stock.switch_accel))
            stock_accels.append(stock.switch_accel)
        needs_xy_home = not set("xy").issubset(status["homed_axes"])
        if not needs_xy_home and not lo[0] <= toolhead.get_position()[0] <= hi[0]:
            raise gcmd.error("Bench staging X exceeds the configured travel limits")
        for x, y, speed, native_accel in points:
            if not all(math.isfinite(v) and v > 0 for v in (speed, native_accel)):
                raise gcmd.error("Native tool speeds and acceleration must be finite and positive")
            if fixed is not None:
                fixed.validate_y(y)
            if not (lo[0] <= x <= hi[0] and lo[1] <= y <= hi[1]):
                raise gcmd.error("Bench path exceeds the configured XY limits")

        try:
            if needs_xy_home:
                if self.printer.lookup_object("homing_xyz_override", None) is None:
                    raise gcmd.error("Native U1 XY homing is unavailable")
                gcmd.respond_info("Homing XY before the raised-dock bench exchange")
                self.gcode.run_script_from_command("G28 X Y")
                self.bench_motion_status(gcmd, toolhead, allow_z_hop=True)
                if self.check_bench_state(gcmd, self.reactor.monotonic(), allow_stock_attached=True) != attached:
                    raise gcmd.error("The stock tool state changed during XY homing")
                # The native XY routine can hop the bed before homing.
                self.bench_z = toolhead.get_position()[2]
            if attached is not None:
                self.gcode.run_script_from_command(f"PARK_{STOCK_TOOLS[attached].upper()}")
            self.bench_motion_status(gcmd, toolhead)
            self.check_bench_state(gcmd, self.reactor.monotonic())
            # After a verified native park, traverse directly from the stock
            # clear line to the Y1 staging point. Otherwise come forward first.
            start_x, start_y = toolhead.get_position()[:2]
            transfer_limit_y = stock_clear_y if attached is not None else points[0][1]
            staging_y = min(start_y, transfer_limit_y) if fixed is not None else max(DEFAULT_CLEAR_Y, min(start_y, transfer_limit_y))
            if staging_y != start_y:
                points.insert(0, (start_x, staging_y, *points[0][2:]))
                station_ends = {i + 1 for i in station_ends}
            _, previous_accel = toolhead.get_max_velocity()
            bench_accel = min(previous_accel, *stock_accels)
            if fixed is not None:
                if self.test_accel != "stock":
                    bench_accel = min(bench_accel, self.test_accel)
            queued_started = False
            try:
                for i, (x, y, speed, native_accel) in enumerate(points):
                    # The OEM routine explicitly sets switch_accel, including
                    # when it exceeds the previously active acceleration.
                    accel = native_accel if fixed is not None and self.test_accel == "stock" else bench_accel
                    if toolhead.get_max_velocity()[1] != accel:
                        toolhead.set_accel(accel)
                    position = toolhead.get_position()
                    toolhead.check_move([x, y, *position[2:]], speed)
                    queued_started = True
                    toolhead.manual_move([x, y], speed)
                    if fixed is None or not self.test_queued or i in station_ends:
                        self.bench_motion_status(gcmd, toolhead)
            except BaseException:
                # A queued sequence can already contain motion. Stop it on an
                # unexpected failure instead of clearing attachment state while
                # previously queued moves continue to execute.
                if fixed is not None and self.test_queued and queued_started and not self.printer.is_shutdown():
                    self.printer.invoke_shutdown("Queued AUX exchange interrupted; inspect the carriage and dock")
                raise
            finally:
                if toolhead.get_max_velocity()[1] != previous_accel:
                    toolhead.set_accel(previous_accel)
            self.simulated_tool = target if target is not None and target >= 4 else None
            if picking_stock:
                self.gcode.run_script_from_command(f"PICK_{STOCK_TOOLS[target].upper()}")
                toolhead.wait_moves()
        except BaseException:
            self.disarm_bench()
            raise
        gcmd.respond_info("U1X8 fixed-down cold mechanical exchange completed"
                          if fixed is not None else "U1X8 raised-dock dry run completed")

    def cmd_step(self, gcmd):
        if gcmd.get_int("CLEARANCE", 0) != 1:
            raise gcmd.error("Visually check clearance for this segment, then use CLEARANCE=1")
        if self.plan is None:
            raise gcmd.error("Run UX_ADOCK_PREVIEW at the clear staging Y first")
        tool, path, expected, points, index = self.plan
        if gcmd.get_int("STEP", minval=1) != index + 1:
            raise gcmd.error(f"Next preview segment is STEP={index + 1}")
        self.clear_plan()
        fixed = self.fixed_guard()
        if fixed is not None:
            fixed.require_ready()
        self.check_bench_state(gcmd, self.reactor.monotonic())

        toolhead = self.printer.lookup_object("toolhead")
        toolhead.wait_moves()
        eventtime = self.reactor.monotonic()
        status = toolhead.get_status(eventtime)
        if not set("xy").issubset(status["homed_axes"]):
            raise gcmd.error("XY must be homed")
        if toolhead.get_kinematics().ignore_check_move_limit:
            raise gcmd.error("Normal U1 travel limit checks must be active")
        self.check_bench_state(gcmd, eventtime)

        position = list(toolhead.get_position())
        if any(abs(a - b) > POSITION_TOLERANCE for a, b in zip(position[:3], expected)):
            raise gcmd.error("Carriage or bed position changed. Preview again from staging.")
        label, x, y = points[index]
        _, previous_accel = toolhead.get_max_velocity()
        step_accel = min(previous_accel, FIXED_TEST_ACCEL) if fixed is not None else previous_accel
        try:
            if step_accel < previous_accel:
                toolhead.set_accel(step_accel)
            toolhead.check_move([x, y, *position[2:]], PREVIEW_SPEED)
            toolhead.manual_move([x, y], PREVIEW_SPEED)
            toolhead.wait_moves()
        finally:
            if step_accel < previous_accel:
                toolhead.set_accel(previous_accel)
        if self.printer.is_shutdown():
            raise gcmd.error("Preview stopped by Klipper shutdown")

        gcmd.respond_info(f"T{tool} {path} step {index + 1}: {label} X{x:.3f} Y{y:.3f}")
        if index + 1 < len(points):
            self.plan = (tool, path, tuple(toolhead.get_position()[:3]), points, index + 1)
        else:
            gcmd.respond_info("Preview complete. Carriage is at the clear staging Y.")


def load_config(config):
    return ADockPreview(config)
