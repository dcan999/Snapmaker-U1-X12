# U1X8 opt-in PC / PC-GF 0.2 mm test mode.
# SPDX-License-Identifier: GPL-3.0-only
import copy
import logging
import math

VERSION = "0.1.2"


# These are firmware-generated filament-handling paths. Ordinary G0/G1 print
# moves, including wipe/retraction recovery and slicer prime-tower paths, are
# never scoped merely because a print is running.
HANDLING_COMMANDS = (
    "INNER_MANUAL_FEED_STAGE_EXTRUDE", "INNER_MANUAL_FEED_STAGE_FLUSH",
    "INNER_FLUSH_FILAMENT", "INNER_FILAMENT_UNLOAD",
    "MANUAL_FEEDING", "AUTO_FEEDING", "FEED_MANUAL", "FEED_AUTO",
    "SM_PRINT_AUTO_FEED", "SM_PRINT_END_AUTO_UNLOAD_FILAMENT",
    "SM_PRINT_PREEXTRUDE_FILAMENT", "SM_PRINT_FLOW_CALIBRATE",
)
REQUIRED_COMMANDS = ("INNER_MANUAL_FEED_STAGE_EXTRUDE",
                     "INNER_FLUSH_FILAMENT", "INNER_FILAMENT_UNLOAD")


def is_nozzle_02(diameter):
    try:
        diameter = float(diameter)
    except (TypeError, ValueError):
        return False
    return math.isfinite(diameter) and abs(diameter - 0.2) < 0.0001


def is_pc02(main_type, sub_type, diameter):
    main = str(main_type or "").strip().upper()
    sub = str(sub_type or "").strip().upper()
    return (is_nozzle_02(diameter) and main in ("PC", "PC-GF")
            and "CF" not in sub and sub not in ("GLOW", "MARBLE", "WOOD"))


class U1X8PC02Test:
    def __init__(self, config):
        self.printer = config.get_printer()
        self.enabled = config.getboolean("enabled", False)
        # Explicit experiment option: use a visible PHA preset as the PC proxy.
        self.pc_alias = config.get("pc_alias", "").strip().upper()
        if self.pc_alias not in ("", "PHA"):
            raise config.error("U1X8 PC02 pc_alias must be empty or PHA")
        self.max_flow = config.getfloat("max_volumetric_flow", 2.0, above=0.)
        self.load_temp = config.getfloat("load_temperature", 300., minval=170., maxval=300.)
        self.unload_temp = config.getfloat("unload_temperature", 300., minval=170., maxval=300.)
        self.print_temp = config.getfloat("print_temperature", 280., minval=170., maxval=300.)
        if not all(math.isfinite(v) for v in (self.max_flow, self.load_temp,
                                             self.unload_temp, self.print_temp)):
            raise config.error("U1X8 PC02 settings must be finite numbers")
        self.installed = False
        self.extruders = []
        self.handling_depth = 0
        self.handling_commands = []
        self.printer.register_event_handler("klippy:connect", self._connect)

    def _uses_pc_parameters(self, main_type, sub_type, diameter):
        if self.pc_alias and str(main_type or "").strip().upper() == self.pc_alias:
            main_type = "PC"
        return is_pc02(main_type, sub_type, diameter)

    def _connect(self):
        if not self.enabled or self.installed:
            return
        parameters = self.printer.lookup_object("filament_parameters")
        extruders = list(self.printer.lookup_object("extruder_list"))
        if not extruders:
            raise self.printer.config_error("U1X8 PC02 test requires native extruder objects")
        original_get = parameters.get_filament_parameters
        original_allow = parameters.is_allow_to_print
        if not hasattr(original_get, "__func__") or not hasattr(parameters, "_config_standard_02"):
            raise self.printer.config_error("Unsupported filament_parameters implementation")
        gcode = self.printer.lookup_object("gcode")
        handlers = getattr(gcode, "ready_gcode_handlers", None)
        if (not isinstance(handlers, dict)
                or any(not callable(handlers.get(name)) for name in REQUIRED_COMMANDS)):
            raise self.printer.config_error("Missing native PC02 filament-handling commands")
        scoped = {name: self._scoped(handlers[name]) for name in HANDLING_COMMANDS
                  if callable(handlers.get(name))}
        for extruder in extruders:
            area = float(extruder.filament_area)
            if not math.isfinite(area) or area <= 0. or not callable(extruder.check_move):
                raise self.printer.config_error("Invalid extruder for U1X8 PC02 flow limiting")

        def get_parameters(vendor, main_type, sub_type, nozzle_diameter=0.4,
                           nozzle_volume_type="standard"):
            if not self.enabled or not self._uses_pc_parameters(main_type, sub_type, nozzle_diameter):
                return original_get(vendor, main_type, sub_type,
                                    nozzle_diameter, nozzle_volume_type)
            # Work on a disposable view. Never write the stock material JSON or
            # replace its existing pressure-advance / calibration entries.
            shadow = copy.copy(parameters)
            shadow._config_standard_02 = dict(parameters._config_standard_02)
            vendor = "generic" if vendor in (None, "", "NONE") else vendor
            sub_type = "generic" if sub_type in (None, "", "NONE") else sub_type
            prefix = "%s_%s_%s_" % (vendor, main_type, sub_type)
            shadow._config_standard_02.update({
                prefix + "load_temp": self.load_temp,
                prefix + "unload_temp": self.unload_temp,
                prefix + "print_temp": self.print_temp,
                prefix + "is_soft": False,
                prefix + "vol_speed": self.max_flow,
            })
            # Keep the stock calibration lookup's slow < fast invariant when
            # the experiment uses a cap lower than its normal slow velocity.
            reference_area = 0.1 * (0.22 - 0.1 * (1. - 3.1415926 / 4.))
            shadow._config_standard_02["process_print_slow_v"] = min(
                float(shadow._config_standard_02["process_print_slow_v"]),
                self.max_flow / (2. * reference_area))
            return original_get.__func__(shadow, vendor, main_type, sub_type,
                                         nozzle_diameter, nozzle_volume_type)

        def allow_print(vendor, main_type, sub_type, nozzle_diameter,
                        nozzle_volume_type=None):
            if self.enabled and self._uses_pc_parameters(main_type, sub_type, nozzle_diameter):
                return True
            return original_allow(vendor, main_type, sub_type,
                                  nozzle_diameter, nozzle_volume_type)

        parameters.get_filament_parameters = get_parameters
        parameters.is_allow_to_print = allow_print
        for extruder in extruders:
            original_check = extruder.check_move

            def limited_check(move, _original=original_check, _extruder=extruder):
                # Preserve cold-extrusion, distance and cross-section checks.
                _original(move)
                if (not self.enabled or not self.handling_depth
                        or not is_nozzle_02(_extruder.nozzle_diameter)):
                    return
                e_ratio = float(move.axes_r[3])
                if move.axes_d[3] > 0. and e_ratio > 0.:
                    # axes_r already includes the parsed extrusion/speed
                    # settings. This covers E-only and coordinated XYZ+E moves.
                    limit = self.max_flow / (_extruder.filament_area * e_ratio)
                    move.limit_speed(limit, move.accel)

            extruder.check_move = limited_check
        # Replace each existing dispatch callback without adding another
        # extended-parameter parser or altering the ready-handler dictionary.
        # Macro rendering and all original command behavior stay in place.
        handlers.update(scoped)
        self.handling_commands = sorted(scoped)
        self.extruders = extruders
        self.installed = True
        logging.info("[u1x8_pc02_test] enabled: PC/PC-GF 0.2, flow=%s mm3/s, load=%s C, alias=%s",
                     self.max_flow, self.load_temp, self.pc_alias or "none")

    def _scoped(self, handler):
        def filament_handling(gcmd):
            previous = self.handling_depth
            self.handling_depth = previous + 1
            try:
                return handler(gcmd)
            finally:
                # Nested macro calls and exceptions cannot leak a flow cap
                # into the subsequent sliced print or console commands.
                self.handling_depth = previous
        return filament_handling

    def get_status(self, eventtime=None):
        return {"version": VERSION, "enabled": self.enabled, "installed": self.installed,
                "max_volumetric_flow": self.max_flow,
                "load_temperature": self.load_temp,
                "unload_temperature": self.unload_temp,
                "print_temperature": self.print_temp,
                "pc_alias": self.pc_alias or None,
                "cap_scope": "firmware filament-handling commands on native 0.2 mm heads only",
                "print_flow_control": "slicer",
                "workflow_scoped_flow": True,
                "handling_active": bool(self.handling_depth),
                "handling_commands": list(self.handling_commands),
                "limited_extruders": [e.get_name() for e in self.extruders
                                      if is_nozzle_02(e.nozzle_diameter)]}


def load_config(config):
    return U1X8PC02Test(config)
