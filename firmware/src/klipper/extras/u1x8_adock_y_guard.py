# Fixed-down ADock motion envelope for the Snapmaker U1 Klipper fork.
# SPDX-License-Identifier: GPL-3.0-or-later
"""Temporary fixture mode with reviewed front-corner XY-only preparation."""

import hashlib
import inspect
import math
from pathlib import Path


VERSION = "0.1.2"
STOCK_TOOLS = ("extruder", "extruder1", "extruder2", "extruder3")
CLEAR_Y = 1.0
HOMING_SOURCE_SHA256 = {
    "homing_xyz_override": "65ccb29eb7ad6a88bb9cd276f74de2f1685c67f41b3bc71b75445a827f471aeb",
    "homing_precise_corexy": "f51d04b043be7634905f226f9d2f539552ece1c2449800c33997a953b5f1ae81",
    "corexy": "47a83a9e103b57ee0e5b673b7ec08b28352c24ddcee26503688749e4181b63ac",
}
# The installed U1 file is byte-identical to the pinned precise-homing source
# except for its absent final newline. Accept that exact reviewed variant too.
HOMING_SOURCE_ALTERNATE_SHA256 = {
    "homing_precise_corexy": "23246d33e9781e00409b1eda8874b89dc2fadc1bfa8368c02a2ea64ffeb9e3f3",
}
FRONT_HOMING_GCODES = {
    "homing_xyz_override": """
SET_STEPPER_ENABLE STEPPER=stepper_x ENABLE=1
M204 S1000
G4 P1000
{% set force_calibration = params.FORCE_CALIBRATION|default(0)|int %}
{% set HOME_CUR = 0.650 %}
{% set driver_config_axes_x = printer.configfile.settings['tmc2240 stepper_x'] %}
{% set driver_config_axes_y = printer.configfile.settings['tmc2240 stepper_y'] %}
{% set X_RUN_CUR = driver_config_axes_x.run_current %}
{% set Y_RUN_CUR = driver_config_axes_y.run_current %}
SET_TMC_CURRENT STEPPER=stepper_x CURRENT={HOME_CUR}
SET_TMC_CURRENT STEPPER=stepper_y CURRENT={HOME_CUR}
HOMING_PRECISE_COREXY_ADVANCED FORCE_CALIBRATION={force_calibration}
SET_TMC_CURRENT STEPPER=stepper_x CURRENT={X_RUN_CUR}
SET_TMC_CURRENT STEPPER=stepper_y CURRENT={Y_RUN_CUR}
""",
    "gcode_macro _homing_precise_corexy_advanced": """
{% set force_calibration = params.FORCE_CALIBRATION|default(0)|int %}
SENSORLESS_HOME_Y
SENSORLESS_HOME_X
HOMING_PRECISE_COREXY FORCE_CALIBRATION={force_calibration}
""",
    "gcode_macro sensorless_home_y": "G4 P1500\nG28 Y",
    "gcode_macro sensorless_home_x": "G4 P2000\nG28 X",
}


class ADockYGuard:
    def __init__(self, config):
        self.printer = config.get_printer()
        self.reactor = self.printer.get_reactor()
        self.gcode = self.printer.lookup_object("gcode")
        # Intentionally required: no CAD coordinate or runtime widening command.
        self.rear_y = config.getfloat("rear_y", above=CLEAR_Y)
        self.x_offset = config.getfloat("x_offset", 0.0)
        if not all(map(math.isfinite, (self.rear_y, self.x_offset))):
            raise config.error("ADock rear_y and x_offset must be finite")
        self.prepared = False
        self._preparing = False
        self._position_entry = False
        self.installed = False
        self.toolhead = None
        self.kin = None
        self.printer.register_event_handler("klippy:connect", self._connect)
        self.printer.register_event_handler("klippy:shutdown", self._lock)
        self.printer.register_event_handler("klippy:disconnect", self._lock)
        self.printer.register_event_handler("stepper_enable:motor_off", self._lock)
        self.gcode.register_command("UX_ADOCK_GUARD_PREPARE", self.cmd_prepare,
                                    desc="Home XY at the clear front corner with an empty carriage")
        self.gcode.register_command("UX_ADOCK_GUARD_STATUS", self.cmd_status)

    def _lock(self, *args):
        self.prepared = False
        preview = self.printer.lookup_object("u1x8_adock_preview", None)
        if preview is not None:
            preview.clear_plan()
            preview.disarm_bench()

    def _error(self, message):
        return self.printer.command_error("Fixed ADock: " + message)

    def _wrap(self, obj, name, factory):
        original = getattr(obj, name, None)
        if not callable(original):
            raise self.printer.config_error("Fixed ADock requires reviewed U1 API: " + name)
        setattr(obj, name, factory(original))

    def _blocked(self, original):
        def guarded(*args, **kwargs):
            raise self._error("stock exchanges, probing and raw stepper commands are blocked in fixture mode")
        return guarded

    def _during_prepare(self, original):
        def guarded(*args, **kwargs):
            if not self._preparing:
                raise self._error("native homing is blocked outside reviewed XY preparation")
            return original(*args, **kwargs)
        return guarded

    def _g28_wrapper(self, original):
        def guarded(gcmd):
            if not self._preparing:
                raise self._error("G28 is blocked outside reviewed XY preparation")
            params = gcmd.get_command_parameters()
            if "Z" in params or not ({"X", "Y"} & params.keys()):
                raise self._error("G28 is blocked; preparation permits explicit XY axes only")
            return original(gcmd)
        return guarded

    def _enable_wrapper(self, original):
        def guarded(gcmd):
            if (not self._preparing or gcmd.get("STEPPER") not in ("stepper_x", "stepper_y")
                    or gcmd.get_int("ENABLE", 1) != 1):
                raise self._error("manual stepper enabling/disabling is blocked")
            return original(gcmd)
        return guarded

    def _xy_home_wrapper(self, original):
        def guarded(homing_state):
            axes = set(homing_state.get_axes())
            if not self._preparing or not axes or not axes.issubset({0, 1}):
                raise self._error("kinematic homing is blocked except XY during preparation")
            return original(homing_state)
        return guarded

    def _block_command(self, name, factory=None):
        original = self.gcode.register_command(name, None)
        if original is not None:
            self.gcode.register_command(name, (factory or self._blocked)(original))

    def _connect(self):
        self.toolhead = self.printer.lookup_object("toolhead")
        self.kin = self.toolhead.get_kinematics()
        status = self.kin.get_status(self.reactor.monotonic())
        if not (status["axis_minimum"][1] <= 0.0 < self.rear_y
                <= status["axis_maximum"][1]):
            raise self.printer.config_error("Fixed ADock Y0..rear_y exceeds native Y travel")
        if getattr(self.kin, "ignore_check_move_limit", None) is not False:
            raise self.printer.config_error("Fixed ADock requires normal U1 limit checking")
        self._wrap(self.toolhead, "move", self._move_wrapper)
        self._wrap(self.toolhead, "check_move", self._check_move_wrapper)
        self._wrap(self.toolhead, "set_position", self._position_wrapper)
        self._wrap(self.toolhead, "drip_move", self._during_prepare)
        # Also guard the kinematics entry. G-code transforms and other modules
        # can retain a bound ToolHead.move obtained before our connect handler.
        self._wrap(self.kin, "check_move", self._kin_move_wrapper)
        self._wrap(self.kin, "set_position", self._kin_position_wrapper)
        self._wrap(self.kin, "home", self._xy_home_wrapper)
        self._wrap(self.kin, "set_ignore_check_move_limit", self._ignore_wrapper)
        required = {
            "force_move": ("manual_move",),
            "homing": ("cmd_G28", "manual_home", "probing_move", "probing_coil_move"),
            "homing_xyz_override": ("cmd_G28", "cmd_G28_BASE"),
            "homing_precise_corexy": ("cmd_HOMING_PRECISE_COREXY", "cmd_HOMING_PRECISE_COREXY_ADVANCED"),
        }
        for object_name, methods in required.items():
            obj = self.printer.lookup_object(object_name, None)
            if obj is None:
                raise self.printer.config_error("Fixed ADock requires " + object_name)
            for method in methods:
                factory = (self._g28_wrapper if method.startswith("cmd_G28") else
                           self._during_prepare if object_name == "homing_precise_corexy" else self._blocked)
                self._wrap(obj, method, factory)
        for name in STOCK_TOOLS:
            obj = self.printer.lookup_object(name)
            for method in ("cmd_SWITCH_EXTRUDER", "cmd_SWITCH_EXTRUDER_ADVANCED",
                           "_cmd_SWITCH_EXTRUDER", "cmd_PICK_EXTRUDER", "cmd_PARK_EXTRUDER",
                           "cmd_MOVE_TO_XY_IDLE_POSITION"):
                self._wrap(obj, method, self._blocked)
        # Registration tables may hold the original bound methods. Reject these
        # whole commands before their first staging move or side effect.
        names = ["G28", "FORCE_MOVE", "STEPPER_BUZZ", "SET_KINEMATIC_POSITION",
                 "SET_STEPPER_ENABLE", "SWITCH_OF_EXTENDED_EXTRUDER",
                 "ENTER_PARK_POINT_MANUAL_CALIBRATION", "MOVE_TO_PARK_CALIBRATION_POINT",
                 "VERIFY_PARK_POSITION"]
        names += ["T%d" % i for i in range(8)]
        names += [prefix + name.upper() for name in STOCK_TOOLS
                  for prefix in ("PICK_", "PARK_", "MOVE_TO_XY_IDLE_POSITION_")]
        for name in names:
            factory = self._g28_wrapper if name == "G28" else self._enable_wrapper if name == "SET_STEPPER_ENABLE" else None
            self._block_command(name, factory)
        for name in ("HOMING_PRECISE_COREXY", "HOMING_PRECISE_COREXY_ADVANCED",
                     "_HOMING_PRECISE_COREXY_ADVANCED", "SENSORLESS_HOME_X", "SENSORLESS_HOME_Y"):
            self._block_command(name, self._during_prepare)
        for name in ("ENTER_HOMING_ORIGIN_CALIBRATION", "EXIT_HOMING_ORIGIN_CALIBRATION"):
            self._block_command(name)
        self.installed = True

    def validate_y(self, y):
        if not math.isfinite(y) or not 0.0 <= y <= self.rear_y:
            raise self._error("requested machine Y%s is outside Y0..Y%.3f; move rejected"
                              % (y, self.rear_y))

    def require_ready(self):
        if not self.installed or not self.prepared or self.printer.is_shutdown():
            raise self._error("motion locked; clear the front homing path and empty the carriage, then run "
                              "UX_ADOCK_GUARD_PREPARE FRONT_CLEAR=1")
        homed = self.kin.get_status(self.reactor.monotonic())["homed_axes"]
        if not set("xy").issubset(homed):
            self._lock()
            raise self._error("XY homing was lost; motion locked until preparation")
        if self.kin.ignore_check_move_limit is not False:
            raise self._error("normal U1 limit checks must remain enabled")
        self.validate_y(self.toolhead.get_position()[1])

    def check_segment(self, start, end):
        if self._preparing:
            return
        self.require_ready()
        if not all(math.isfinite(v) for v in (*start[:3], *end[:3])):
            raise self._error("non-finite machine position")
        self.validate_y(start[1])
        self.validate_y(end[1])

    def _move_wrapper(self, original):
        def guarded(newpos, speed, *args, **kwargs):
            self.check_segment(self.toolhead.get_position(), newpos)
            return original(newpos, speed, *args, **kwargs)
        return guarded

    def _check_move_wrapper(self, original):
        def guarded(newpos, speed, *args, **kwargs):
            # U1 signature: check_move(newpos, speed, line=None, last_position=None).
            start = kwargs.get("last_position")
            if start is None and len(args) > 1:
                start = args[1]
            self.check_segment(self.toolhead.get_position() if start is None else start, newpos)
            return original(newpos, speed, *args, **kwargs)
        return guarded

    def _kin_move_wrapper(self, original):
        def guarded(move):
            self.check_segment(move.start_pos, move.end_pos)
            return original(move)
        return guarded

    def _position_wrapper(self, original):
        def guarded(newpos, homing_axes=()):
            current = self.toolhead.get_position()
            if not self._preparing and (homing_axes or tuple(newpos[:3]) != tuple(current[:3])):
                raise self._error("machine position resets are blocked while the fixture is installed")
            try:
                self._position_entry = True
                return original(newpos, homing_axes=homing_axes)
            finally:
                self._position_entry = False
        return guarded

    def _kin_position_wrapper(self, original):
        def guarded(newpos, homing_axes):
            if not self._preparing and not self._position_entry:
                # A previously captured ToolHead.set_position can reach here
                # after changing commanded_pos. Lock all further motion too.
                self._lock()
                raise self._error("untracked kinematic position reset; motion locked")
            return original(newpos, homing_axes)
        return guarded

    def _ignore_wrapper(self, original):
        def guarded(enable):
            if enable and not self._preparing:
                raise self._error("disabling native travel checks is blocked")
            return original(enable)
        return guarded

    def _idle_and_cold(self):
        now = self.reactor.monotonic()
        state = self.printer.lookup_object("print_stats").get_status(now)["state"]
        sd = self.printer.lookup_object("virtual_sdcard", None)
        pause = self.printer.lookup_object("pause_resume", None)
        if (state not in ("standby", "complete", "cancelled")
                or (sd is not None and sd.is_active())
                or (pause is not None and pause.get_status(now)["is_paused"])):
            raise self._error("preparation requires an idle printer, with no paused job")
        heaters = self.printer.lookup_object("heaters")
        for name in heaters.get_all_heaters():
            if heaters.lookup_heater(name.split()[-1]).get_status(now)["target"] != 0:
                raise self._error("set every heater target to zero before preparation")

    def _stock_state(self):
        attached = None
        for name in STOCK_TOOLS:
            state = self.printer.lookup_object(name).get_park_detector_status()
            pins = tuple(state.get(key) for key in ("park_pin", "active_pin", "grab_valid_pin"))
            if any(type(pin) is not bool for pin in pins):
                raise self._error("missing stock sensor values: " + name)
            if state.get("activating_move"):
                raise self._error("wait for stock tool motion to finish")
            if state.get("state") == "PARKED" and pins == (True, False, False):
                continue
            if (attached is None and state.get("state") == "ACTIVATE"
                    and pins == (False, True, True)):
                attached = name
                continue
            raise self._error("unknown or inconsistent stock tool state: " + name)
        logical = self.toolhead.get_status(self.reactor.monotonic())["extruder"]
        if logical not in STOCK_TOOLS or (attached is not None and attached != logical):
            raise self._error("select the matching stock extruder before preparation")
        return attached

    def _homing_source_hashes(self):
        result = {}
        for name in HOMING_SOURCE_SHA256:
            obj = self.kin if name == "corexy" else self.printer.lookup_object(name)
            result[name] = hashlib.sha256(Path(inspect.getsourcefile(type(obj))).read_bytes()).hexdigest()
        return result

    def _verify_front_homing(self):
        actual = self._homing_source_hashes()
        if (set(actual) != set(HOMING_SOURCE_SHA256)
                or any(actual[name] not in (expected, HOMING_SOURCE_ALTERNATE_SHA256.get(name, expected))
                       for name, expected in HOMING_SOURCE_SHA256.items())):
            raise self._error("homing source differs from reviewed U1 source; review required before motion")
        cfg = self.printer.lookup_object("configfile").get_status(self.reactor.monotonic())["settings"]
        cfg = {name.lower(): values for name, values in cfg.items()}
        for section, expected in FRONT_HOMING_GCODES.items():
            actual = cfg.get(section, {}).get("gcode", "")
            if " ".join(actual.split()) != " ".join(expected.split()):
                raise self._error("unreviewed front homing macro: " + section)
        for axis in ("x", "y"):
            values = cfg.get("stepper_" + axis, {})
            if (values.get("position_endstop") != 0 or values.get("position_min") != 0
                    or values.get("rotation_distance") != 40
                    or values.get("homing_positive_dir") not in (None, False)
                    or values.get("full_steps_per_rotation", 200) not in (200, 400)
                    or values.get("gear_ratio")
                    or not 0 <= values.get("homing_retract_dist", -1) <= 10
                    or not 0 <= values.get("homing_backoff_dist", -1) <= 5):
                raise self._error("unreviewed front homing geometry for " + axis)
        precise = cfg.get("homing_precise_corexy", {})
        override = cfg.get("homing_xyz_override", {})
        if (precise.get("xy_back_offset") != 5 or precise.get("enable_home_validation") is not False
                or override.get("z_hop") != 5 or override.get("z_safe") != 10
                or override.get("z_hop_homing_begin_gcode", "").strip()
                or override.get("z_hop_homing_end_gcode", "").strip() or self.rear_y < 20):
            raise self._error("front homing geometry/clearance differs from reviewed setup")

    def cmd_prepare(self, gcmd):
        preview = self.printer.lookup_object("u1x8_adock_preview", None)
        if preview is not None and preview.simulated_tool is not None:
            raise self._error("place the attached AUX tool before preparation; tracked tool state retained")
        self._lock()
        if gcmd.get_int("FRONT_CLEAR", 0) != 1:
            raise gcmd.error("Empty the carriage and put it in front of the dock with the front-left "
                             "homing path and bed-clearance motion clear; then use FRONT_CLEAR=1")
        if not self.installed or self.printer.is_shutdown():
            raise self._error("guard is not connected and ready for preparation")
        self._idle_and_cold()
        self.toolhead.wait_moves()
        if self._stock_state() is not None:
            raise self._error("all stock tools must already be parked; no stock exchange is permitted")
        try:
            self._verify_front_homing()
        except (OSError, TypeError, AttributeError, KeyError, ValueError) as exc:
            raise self._error("cannot verify front homing source/configuration; motion remains locked") from exc
        try:
            # The reviewed native home assigns temporary coordinates while
            # seeking the front corner. Only this XY-only operation may do so.
            self._preparing = True
            self.gcode.run_script_from_command("G28 X Y")
            self.toolhead.wait_moves()
            if self._stock_state() is not None:
                raise self._error("stock tool state changed during XY homing")
            status = self.kin.get_status(self.reactor.monotonic())
            if not set("xy").issubset(status["homed_axes"]):
                raise self._error("native homing did not establish XY")
            if self.kin.ignore_check_move_limit is not False:
                raise self._error("native homing left limit checking disabled")
            self.validate_y(self.toolhead.get_position()[1])
            self._preparing = False
            self.prepared = True
            self.toolhead.manual_move([None, CLEAR_Y], 5.0)
            self.toolhead.wait_moves()
            self._idle_and_cold()
            self.validate_y(self.toolhead.get_position()[1])
        except BaseException:
            self._lock()
            raise
        finally:
            self._preparing = False
        self.prepared = True
        self.require_ready()
        gcmd.respond_info("Fixed ADock guard prepared: machine Y0..Y%.3f. Stock tools parked; "
                          "carriage staged at Y1. Fixture clearance is not sensor verified." % self.rear_y)

    def get_status(self, eventtime):
        ready = self.installed and self.prepared and not self.printer.is_shutdown()
        if ready:
            status = self.kin.get_status(eventtime)
            y = self.toolhead.get_position()[1]
            ready = (set("xy").issubset(status["homed_axes"])
                     and self.kin.ignore_check_move_limit is False
                     and math.isfinite(y) and 0.0 <= y <= self.rear_y)
        return {"version": VERSION, "active": True, "ready": bool(ready),
                "preparing_xy": self._preparing, "minimum_y": 0.0,
                "rear_y": self.rear_y, "x_offset": self.x_offset}

    def cmd_status(self, gcmd):
        gcmd.respond_info(str(self.get_status(self.reactor.monotonic())))


def load_config(config):
    return ADockYGuard(config)
