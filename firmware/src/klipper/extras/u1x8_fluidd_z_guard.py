# U1X8 Fluidd manual XYZ jog guard. SPDX-License-Identifier: GPL-3.0-only
import logging
import math

VERSION = "0.2.0"
UI_STATE = "_ui_movement"
NATIVE_TOOLS = ("extruder", "extruder1", "extruder2", "extruder3")


class U1X8FluiddZGuard:
    def __init__(self, config):
        self.printer = config.get_printer()
        self.enabled = config.getboolean("enabled", False)
        self.minimum_z = config.getfloat("minimum_z", 1.0, minval=0., maxval=10.)
        if not math.isfinite(self.minimum_z):
            raise config.error("Fluidd Z guard minimum_z must be finite")
        self.installed = False
        self.ui_active = False
        self.floor_reported = False
        self.clamped_moves = 0
        self.rejected_moves = 0
        self.in_ui_move = False
        self.original_toolhead_move = None
        self.original = {}
        self.gcode = self.gcode_move = self.toolhead = None
        self.printer.register_event_handler("klippy:connect", self._connect)
        self.printer.register_event_handler("gcode:command_error", self._command_error)
        self.printer.register_event_handler("klippy:shutdown", self._clear_scope)
        self.printer.register_event_handler("klippy:disconnect", self._clear_scope)

    def _connect(self):
        if not self.enabled or self.installed:
            return
        self.gcode = self.printer.lookup_object("gcode")
        self.gcode_move = self.printer.lookup_object("gcode_move")
        self.toolhead = self.printer.lookup_object("toolhead")
        handlers = getattr(self.gcode, "ready_gcode_handlers", {})
        commands = ("SAVE_GCODE_STATE", "RESTORE_GCODE_STATE", "G0", "G1")
        if (not all(callable(handlers.get(name)) for name in commands)
                or not callable(getattr(self.gcode_move, "_get_gcode_position", None))
                or not isinstance(getattr(self.gcode_move, "saved_states", None), dict)
                or not callable(getattr(self.toolhead, "move", None))
                or not callable(getattr(self.toolhead, "get_position", None))
                or not hasattr(self.toolhead.get_kinematics(), "ignore_check_move_limit")):
            raise self.printer.config_error("Unsupported U1 G-code implementation for Fluidd Z guard")
        try:
            self._manual_bounds(0.)
        except self.gcode.error as exc:
            raise self.printer.config_error(str(exc))
        replacements = {"SAVE_GCODE_STATE": self._save, "RESTORE_GCODE_STATE": self._restore,
                        "G0": self._move_g0, "G1": self._move_g1}
        for name in commands:
            self.original[name] = self.gcode.register_command(name, None)
            self.gcode.register_command(name, replacements[name])
        self.original_toolhead_move = self.toolhead.move
        self.toolhead.move = self._toolhead_move
        self.installed = True
        logging.info("[u1x8_fluidd_z_guard] enabled, XYZ manual bounds and G-code Z floor=%.3f mm, scope=%s",
                     self.minimum_z, UI_STATE)

    def _clear_scope(self, *args):
        self.ui_active = False
        self.in_ui_move = False

    def _save(self, gcmd):
        ours = gcmd.get("NAME", "default") == UI_STATE
        if ours and self.ui_active:
            raise gcmd.error("Nested Fluidd manual-movement transactions are unsupported")
        result = self.original["SAVE_GCODE_STATE"](gcmd)
        if ours:
            self.ui_active = True
        return result

    def _restore(self, gcmd):
        ours = gcmd.get("NAME", "default") == UI_STATE
        try:
            return self.original["RESTORE_GCODE_STATE"](gcmd)
        finally:
            if ours:
                self._clear_scope()

    def _command_error(self, *args):
        if not self.ui_active:
            return
        self._clear_scope()
        # A failed G1 aborts the Fluidd script before its RESTORE. Restore only
        # the saved modes/settings through the native command; MOVE=0 is explicit.
        if self.printer.get_state_message()[1] != "ready":
            return
        try:
            command = self.gcode.create_gcode_command(
                "RESTORE_GCODE_STATE", "RESTORE_GCODE_STATE NAME=%s MOVE=0" % UI_STATE,
                {"NAME": UI_STATE, "MOVE": "0"})
            self.original["RESTORE_GCODE_STATE"](command)
        except Exception:
            logging.exception("[u1x8_fluidd_z_guard] failed to restore UI modes after command error")

    def _move_g0(self, gcmd):
        return self._move("G0", gcmd)

    def _move_g1(self, gcmd):
        return self._move("G1", gcmd)

    def _move(self, command, gcmd):
        original = self.original[command]
        parameters = gcmd.get_command_parameters()
        axes = [axis for axis in "XYZ" if axis in parameters]
        if not self.enabled or not self.ui_active or not axes:
            return original(gcmd)
        kin = self.toolhead.get_kinematics()
        if getattr(kin, "ignore_check_move_limit", None) is not False:
            raise gcmd.error("Fluidd jog refused: native XYZ limit checking is disabled or unavailable")
        now = self.printer.get_reactor().monotonic()
        homed = kin.get_status(now).get("homed_axes", "")
        needed = set("xy") if any(axis in axes for axis in "XY") else set()
        needed.update(axis.lower() for axis in axes)
        if not needed.issubset(set(homed)):
            raise gcmd.error("Fluidd jog refused: home %s first" % "".join(a.upper() for a in "xyz" if a in needed))
        for axis in axes:
            if not math.isfinite(gcmd.get_float(axis)):
                raise gcmd.error("Fluidd jog refused: non-finite %s coordinate" % axis)
        try:
            self.in_ui_move = True
            if "Z" in parameters:
                return self._z_floor(original, gcmd)
            return original(gcmd)
        finally:
            self.in_ui_move = False

    def _z_floor(self, original, gcmd):
        parameters = gcmd.get_command_parameters()
        command = gcmd.get_command()
        start = float(self.gcode_move._get_gcode_position()[2])
        requested = gcmd.get_float("Z")
        absolute = self.gcode_move.absolute_coord
        target = requested if absolute else start + requested
        if not all(math.isfinite(value) for value in (start, requested, target)):
            raise gcmd.error("Fluidd Z jog refused: non-finite Z coordinate")
        # Allow recovery away from the bed even if the starting point is below
        # the floor. Printing, homing and calibration do not use UI_STATE.
        if target >= self.minimum_z or target > start:
            self.floor_reported = False
            return original(gcmd)
        if any(axis in parameters for axis in "XYE"):
            raise gcmd.error("Fluidd Z floor: refusing a mixed-axis move below %.3f mm" % self.minimum_z)
        self.clamped_moves += 1
        if not self.floor_reported:
            gcmd.respond_info("Fluidd Z jog limited: minimum G-code Z is %.3f mm" % self.minimum_z)
            self.floor_reported = True
        if start <= self.minimum_z:
            return
        clamped = self.minimum_z if absolute else self.minimum_z - start
        new_parameters = dict(parameters)
        new_parameters["Z"] = "%.12g" % clamped
        line = command + " " + " ".join(
            key + str(value) for key, value in new_parameters.items() if key not in ("G", "N"))
        bounded = self.gcode.create_gcode_command(command, line, new_parameters)
        return original(bounded)

    def _manual_bounds(self, eventtime):
        status = self.toolhead.get_kinematics().get_status(eventtime)
        low = list(status.get("axis_minimum", ()))[:3]
        high = list(status.get("axis_maximum", ()))[:3]
        if (len(low) != 3 or len(high) != 3
                or not all(isinstance(v, (int, float)) and not isinstance(v, bool)
                           and math.isfinite(v) for v in low + high)):
            raise self.gcode.error("Fluidd jog refused: native axis bounds unavailable")
        low = [max(0., v) for v in low]
        high = [min(270., v) for v in high]
        dock_starts = []
        for name in NATIVE_TOOLS:
            tool = self.printer.lookup_object(name, None)
            idle = getattr(tool, "y_idle_position", None)
            park = getattr(tool, "xy_park_position", None)
            if (not isinstance(idle, (int, float)) or isinstance(idle, bool)
                    or not math.isfinite(idle) or not isinstance(park, (list, tuple)) or len(park) != 2
                    or not isinstance(park[1], (int, float)) or isinstance(park[1], bool)
                    or not math.isfinite(park[1])
                    or not low[1] < idle < park[1] <= status["axis_maximum"][1]):
                raise self.gcode.error("Fluidd jog refused: native dock geometry unavailable for " + name)
            dock_starts.append(float(idle))
        high[1] = min([high[1]] + dock_starts)
        if not all(l < h for l, h in zip(low, high)):
            raise self.gcode.error("Fluidd jog refused: invalid manual travel bounds")
        return low, high

    def _toolhead_move(self, newpos, speed):
        # Called at the final native move boundary, after offset/mesh transforms.
        # Outside a captured UI G0/G1 this is an unchanged pass-through.
        if not self.enabled or not self.in_ui_move:
            return self.original_toolhead_move(newpos, speed)
        now = self.printer.get_reactor().monotonic()
        low, high = self._manual_bounds(now)
        start = self.toolhead.get_position()
        if not all(math.isfinite(v) for v in list(start[:3]) + list(newpos[:3])):
            raise self.gcode.error("Fluidd jog refused: non-finite transformed coordinate")
        reason = None
        if start[1] > high[1] and newpos[0] != start[0]:
            reason = "retreat with Y- before moving X inside the stock dock approach"
        for i, axis in enumerate("XYZ"):
            if newpos[i] < low[i] and newpos[i] < start[i]:
                reason = "%s target crosses the manual lower limit %.3f" % (axis, low[i])
                break
            if newpos[i] > high[i] and newpos[i] > start[i]:
                reason = "%s target crosses the manual upper limit %.3f" % (axis, high[i])
                break
        if reason is not None:
            self.rejected_moves += 1
            raise self.gcode.error("Fluidd jog refused: " + reason)
        return self.original_toolhead_move(newpos, speed)

    def get_status(self, eventtime=None):
        kin = self.toolhead.get_kinematics() if self.toolhead is not None else None
        checking = getattr(kin, "ignore_check_move_limit", None)
        bounds, bounds_error = None, None
        if self.installed:
            try:
                bounds = self._manual_bounds(eventtime or 0.)
            except self.gcode.error as exc:
                bounds_error = str(exc)
        return {"version": VERSION, "enabled": self.enabled, "installed": self.installed,
                "minimum_z": self.minimum_z, "coordinate_frame": "G-code Z",
                "scope": "Fluidd %s G0/G1 XYZ moves" % UI_STATE,
                "ui_transaction_active": self.ui_active, "clamped_moves": self.clamped_moves,
                "rejected_moves": self.rejected_moves,
                "manual_limits_available": bounds is not None,
                "manual_limits_frame": "toolhead.position (after transforms)",
                "manual_axis_minimum": None if bounds is None else bounds[0],
                "manual_axis_maximum": None if bounds is None else bounds[1],
                "manual_limits_error": bounds_error,
                "native_limit_checks_enabled": None if checking is None else not checking,
                "homed_axes": "" if kin is None else kin.get_status(eventtime or 0.).get("homed_axes", "")}


def load_config(config):
    return U1X8FluiddZGuard(config)
