# U1-DD manual auxiliary-head bench support.
# SPDX-License-Identifier: GPL-3.0-or-later
import math

VERSION = "bench-x12-v1.2"


class U1DDBench:
    def __init__(self, config):
        self.printer = config.get_printer()
        self.reactor = self.printer.get_reactor()
        self.gcode = self.printer.lookup_object("gcode")
        self.heat_limit = config.getfloat("heat_limit", 250., above=0., maxval=300.)
        self.require_arm = config.getboolean("require_arm", True)
        self.tools = {}
        self.armed_limits = {}
        self.fan_tests = {}
        self._original_set_temperature = None
        for name, handler in (
            ("DD_BENCH_SELECT", self.cmd_SELECT),
            ("DD_BENCH_ARM", self.cmd_ARM),
            ("DD_BENCH_DISARM", self.cmd_DISARM),
            ("DD_BENCH_STATUS", self.cmd_STATUS),
            ("DD_BENCH_FAN_TEST", self.cmd_FAN_TEST),
        ):
            self.gcode.register_command(name, handler)
        self.printer.register_event_handler("klippy:shutdown", self._handle_shutdown)

    def _idle(self):
        state = self.printer.lookup_object("print_stats").get_status(
            self.reactor.monotonic())["state"]
        if state not in ("standby", "complete", "cancelled", "error"):
            raise self.printer.command_error("U1DD bench controls require an idle printer")

    def attach_extruder(self, extruder):
        index = extruder.extruder_index
        if index not in range(4, 12) or index in self.tools:
            raise self.printer.config_error("U1DD bench tools must be unique physical indices 4 to 11")
        if (extruder.park_detector is not None or extruder.xy_park_position is not None
                or extruder.binding_probe is not None or extruder.base_position is not None):
            raise self.printer.config_error("U1DD bench tools cannot have dock, probe or offset configuration")
        if extruder.park_check_enable or extruder.fan_speed_check_enable:
            raise self.printer.config_error("U1DD bench tools cannot use OEM dock or fan monitors")
        if extruder.vref_sw is not None:
            raise self.printer.config_error("U1DD bench tools cannot use the OEM VREF switch")
        gate_name = "output_pin u1dd_t%d_heat_sw" % index
        gate = self.printer.lookup_object(gate_name, None)
        if gate is None:
            raise self.printer.config_error("U1DD bench requires " + gate_name)
        manual_arm = self.require_arm or index >= 8
        if not manual_arm and gate.get_status(self.reactor.monotonic())["value"] != 1.:
            raise self.printer.config_error("Automatic heating requires " + gate_name + " value: 1")
        if index >= 8 and gate.get_status(self.reactor.monotonic())["value"] != 0.:
            raise self.printer.config_error("Unqualified Dock 3 heater gates must start off")
        self.tools[index] = extruder
        self.armed_limits[index] = 0. if manual_arm else min(self.heat_limit, extruder.heater.max_temp)
        original_set_temp = extruder.heater.set_temp

        def guarded_set_temp(degrees):
            self._guard_temperature(index, degrees)
            original_set_temp(degrees)
            if not degrees and manual_arm:
                self.armed_limits[index] = 0.
                self._gate(index, 0.)

        extruder.heater.set_temp = guarded_set_temp
        heaters = self.printer.lookup_object("heaters")
        if self._original_set_temperature is None:
            self._original_set_temperature = heaters.set_temperature

            def guarded_set_temperature(heater, degrees, wait=False):
                for tool_index, tool in self.tools.items():
                    if tool.heater is heater:
                        self._guard_temperature(tool_index, degrees)
                        break
                return self._original_set_temperature(heater, degrees, wait)

            heaters.set_temperature = guarded_set_temperature

    def _guard_temperature(self, index, degrees):
        if not math.isfinite(degrees) or degrees < 0.:
            raise self.printer.command_error("U1DD requires a finite, nonnegative temperature")
        if degrees == 0.:
            return
        self._idle()
        limit = self.armed_limits[index]
        if limit <= 0.:
            raise self.printer.command_error(
                "T%d heating is locked. Complete the fan/power checks before DD_BENCH_ARM." % index)
        if degrees > limit:
            raise self.printer.command_error("T%d bench heating limit is %.1f C" % (index, limit))

    def _gate(self, index, value):
        gate = self.printer.lookup_object("output_pin u1dd_t%d_heat_sw" % index)
        now = self.reactor.monotonic()
        if gate.get_status(now)["value"] != value:
            print_time = self.printer.lookup_object("toolhead").get_last_move_time()
            gate._set_pin(print_time, value)

    def is_bench(self, extruder):
        return any(extruder is tool for tool in self.tools.values())

    def route_activation(self, extruder, gcmd):
        toolhead = self.printer.lookup_object("toolhead")
        if not (self.is_bench(extruder) or self.is_bench(toolhead.get_extruder())):
            return False
        self._idle()
        toolhead.flush_step_generation()
        extruder.only_enable_current_extruder_vref_sw()
        toolhead.set_extruder(extruder, extruder.last_position)
        # Reset the E coordinate using the native implementation, without
        # advertising a physical dock change to OEM four-tool event handlers.
        self.printer.lookup_object("gcode_move")._handle_activate_extruder()
        extruder.active_binding_probe()
        extruder.active_binding_fan()
        extruder.active_gcode_offset()
        gcmd.respond_info("Bench selection: %s; no physical toolchange" % extruder.name)
        return True

    def check_move(self, toolhead, newpos):
        if self.is_bench(toolhead.get_extruder()):
            owner = self.printer.lookup_object('u1x12_dock2_test', None)
            calibration = getattr(owner, 'calibration', None)
            if calibration is not None and calibration.scope_move(toolhead, newpos):
                return
            self._idle()
            old = toolhead.get_position()
            if any(abs(newpos[i] - old[i]) > 1.e-9 for i in range(3)):
                raise self.printer.command_error(
                    "XYZ movement is blocked while a U1DD bench tool is selected. "
                    "Select a stock extruder in Fluidd first.")

    def check_stock_toolchange(self):
        if self.is_bench(self.printer.lookup_object("toolhead").get_extruder()):
            raise self.printer.command_error(
                "Return to a stock extruder using the Fluidd dropdown before a physical toolchange")

    def set_physical_temperature(self, index, degrees, wait=False):
        tool = self.tools.get(index)
        if tool is None:
            if degrees == 0.:
                return
            raise self.printer.command_error("Physical T%d is not configured" % index)
        return self.printer.lookup_object("heaters").set_temperature(tool.heater, degrees, wait)

    def check_filament_profile(self, index):
        if index in range(4, 12):
            raise self.printer.command_error(
                "OEM filament profiles are unavailable for bench T%d; set an explicit temperature" % index)

    def _tool_index(self, gcmd):
        index = gcmd.get_int("TOOL", 4, minval=4, maxval=11)
        if index not in self.tools:
            raise gcmd.error("Physical T%d is not configured" % index)
        return index

    def cmd_SELECT(self, gcmd):
        index = self._tool_index(gcmd)
        self.route_activation(self.tools[index], gcmd)

    def cmd_ARM(self, gcmd):
        self._idle()
        index = self._tool_index(gcmd)
        tool = self.tools[index]
        limit = gcmd.get_float("LIMIT", 60., above=0.,
                              maxval=min(self.heat_limit, tool.heater.max_temp))
        now = self.reactor.monotonic()
        sensor_mcu = tool.heater.sensor.mcu_adc.get_mcu()
        age = sensor_mcu.estimated_print_time(now) - tool.heater.last_temp_time
        if tool.heater.last_temp_time <= 0. or age < -1. or age > 2.:
            raise gcmd.error("T%d temperature sample is stale" % index)
        fan = self.printer.lookup_object("heater_fan u1dd_t%d_nozzle_fan" % index)
        rpm = fan.get_status(now).get("rpm", 0.) or 0.
        if rpm <= 0.:
            raise gcmd.error("T%d heatsink fan has no positive tachometer reading" % index)
        self.printer.lookup_object("heaters").set_temperature(tool.heater, 0.)
        self.armed_limits[index] = limit
        try:
            self._gate(index, 1.)
        except Exception:
            self.armed_limits[index] = 0.
            raise
        gcmd.respond_info("T%d armed to %.1f C; target remains zero" % (index, limit))

    def cmd_DISARM(self, gcmd):
        index = self._tool_index(gcmd)
        self.printer.lookup_object("heaters").set_temperature(self.tools[index].heater, 0.)
        self.armed_limits[index] = 0.
        self._gate(index, 0.)
        self._fan_test(index, False)
        gcmd.respond_info("T%d heating disarmed" % index)

    def _fan_test(self, index, enabled):
        fan = self.printer.lookup_object("heater_fan u1dd_t%d_nozzle_fan" % index)
        if enabled:
            self.fan_tests.setdefault(index, fan.min_speed)
            fan.min_speed = 1.
        elif index in self.fan_tests:
            fan.min_speed = self.fan_tests.pop(index)
        else:
            return
        fan.last_speed = -1.
        if fan.fan_timer is not None:
            self.reactor.update_timer(fan.fan_timer, self.reactor.NOW)

    def cmd_FAN_TEST(self, gcmd):
        self._idle()
        index = self._tool_index(gcmd)
        if index < 8:
            raise gcmd.error("This bring-up fan test is for Dock 3 tools T8-T11")
        enabled = gcmd.get_int("ENABLE", 1, minval=0, maxval=1)
        self._fan_test(index, bool(enabled))
        gcmd.respond_info("T%d heatsink fan test %s; no heater target changed" %
                          (index, "on" if enabled else "off"))

    def cmd_STATUS(self, gcmd):
        now = self.reactor.monotonic()
        for index in sorted(self.tools):
            tool = self.tools[index]
            status = tool.heater.get_status(now)
            fan = self.printer.lookup_object("heater_fan u1dd_t%d_nozzle_fan" % index)
            gcmd.respond_info("T%d temp=%.1f target=%.1f limit=%.1f fan_rpm=%s" % (
                index, status["temperature"], status["target"],
                self.armed_limits[index], fan.get_status(now).get("rpm")))

    def _handle_shutdown(self):
        for index in self.armed_limits:
            self.armed_limits[index] = 0.

    def get_status(self, eventtime):
        return {"version": VERSION, "tools": sorted(self.tools),
                "armed_limits": dict(self.armed_limits), "require_arm": self.require_arm,
                "dock3_requires_arm": True, "fan_test_tools": sorted(self.fan_tests),
                "bench_only": True}


def load_config(config):
    return U1DDBench(config)
