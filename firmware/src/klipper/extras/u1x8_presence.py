# U1X8 dock presence ADC bring-up, using native Klipper MCU commands.
# SPDX-License-Identifier: GPL-3.0-or-later
import math

VERSION = "u1x12-presence-diagnostic-v4"
TOOLS = (4, 5, 6, 7)
GPIO = {4: 26, 5: 27, 6: 28, 7: 29}
SAMPLE_TIME = .001
SAMPLE_COUNT = 8

# Shared bench bands expressed as ADC fractions at the 3.3 V bench reference.
# Ground was measured on T4 only. These labels are diagnostic observations.
BENCH_VREF = 3.3
GROUND_MAX = .025 / BENCH_VREF
DOCKED_MIN, DOCKED_MAX = .035 / BENCH_VREF, .085 / BENCH_VREF
EMPTY_MIN, EMPTY_MAX = 1.45 / BENCH_VREF, 1.85 / BENCH_VREF


def diagnostic_state(adc):
    if adc <= GROUND_MAX:
        return "near_ground"
    if DOCKED_MIN <= adc <= DOCKED_MAX:
        return "docked"
    if EMPTY_MIN <= adc <= EMPTY_MAX:
        return "undocked"
    return "unknown"


class U1X8Presence:
    tools = TOOLS
    gpio = GPIO
    mcu_name = 'ahub'
    command = 'UX_PRESENCE_STATUS'
    firmware_tools = {tool:tool for tool in TOOLS}

    def __init__(self, config):
        self.printer = config.get_printer()
        self.reactor = self.printer.get_reactor()
        self.nominal_vref = config.getfloat("nominal_vref", 3.3, above=0., maxval=3.6)
        self.report_interval = config.getfloat("report_interval", .1, minval=.05, maxval=1.)
        self.stale_timeout = config.getfloat(
            "stale_timeout", max(.5, self.report_interval * 3.),
            minval=self.report_interval * 3., maxval=5.)
        if not all(math.isfinite(value) for value in (
                self.nominal_vref, self.report_interval, self.stale_timeout)):
            raise config.error("U1X8 presence timing and reference values must be finite")
        self.running = False
        self.stop_reason = "not_ready"
        self.poll_skew_count = {t: 0 for t in self.tools}
        self.clock_fault_count = {t: 0 for t in self.tools}
        self.last_clock_event = {t: None for t in self.tools}
        self.samples = {tool: None for tool in self.tools}
        self.rejected = {tool: 0 for tool in self.tools}
        self.invalid = {tool: False for tool in self.tools}
        self.adc = {}
        self.mcu = None
        ppins = self.printer.lookup_object("pins")
        query_adc = self.printer.load_object(config, "query_adc")
        for tool in self.tools:
            expected = "%s:gpio%d" % (self.mcu_name, self.gpio[tool])
            pin = config.get("t%d_pin" % tool, expected)
            if pin != expected:
                raise config.error("U1X8 T%d presence pin must be %s" % (tool, expected))
            adc = ppins.setup_pin("adc", pin)
            if self.mcu is None:
                self.mcu = adc.get_mcu()
            elif adc.get_mcu() is not self.mcu:
                raise config.error("U1X8 presence ADCs must share the AHUB MCU")
            adc.setup_adc_sample(SAMPLE_TIME, SAMPLE_COUNT,
                                 minval=0., maxval=1., range_check_count=0)
            adc.setup_adc_callback(
                self.report_interval,
                lambda read_time, value, tool=tool: self._sample(tool, read_time, value))
            query_adc.register_adc("u1x8_presence_t%d" % tool, adc)
            self.adc[tool] = adc
        self.printer.register_event_handler("klippy:mcu_identify", self._identify)
        self.printer.register_event_handler("klippy:ready", self._ready)
        self.printer.register_event_handler("klippy:shutdown", self._shutdown)
        self.printer.register_event_handler("klippy:disconnect", self._disconnect)
        gcode = self.printer.lookup_object("gcode")
        gcode.register_command(self.command, self.cmd_STATUS,
                               when_not_ready=True,
                               desc="U1X8 dock ADC values and provisional diagnostic state")

    def _identify(self):
        constants = self.mcu.get_constants()
        expected = {"MCU": "rp2040", "ADC_MAX": 4095,
                    "AHUB_BENCH_REV": 1, "AHUB_POWER_GPIO": 2,
                    "AHUB_BOOT1_GPIO": 6, "AHUB_BOOT2_GPIO": 7,
                    "AHUB_BOOT3_GPIO": 0, "AHUB_BOOT4_GPIO": 1,
                    "AHUB_BOOT_DELAY_MS": 200,
                    "AHUB_CONNECT_TIMEOUT_MS": 120000,
                    "AHUB_HOST_TIMEOUT_MS": 5000}
        for name, value in expected.items():
            if constants.get(name) != value:
                raise self.printer.config_error("Unexpected AHUB firmware constant: " + name)
        # V1 already has the native ADC protocol. V2 adds explicit map metadata.
        metadata = ["U1X8_AHUB_REV", "U1X8_PRESENCE_ADC_REV"]
        metadata.extend("U1X8_T%d_ADC_GPIO" % self.firmware_tools[tool] for tool in self.tools)
        if any(name in constants for name in metadata):
            if (constants.get("U1X8_AHUB_REV") != 2
                    or constants.get("U1X8_PRESENCE_ADC_REV") != 1):
                raise self.printer.config_error("Unexpected U1X8 presence firmware revision")
            for tool in self.tools:
                if constants.get("U1X8_T%d_ADC_GPIO" % self.firmware_tools[tool]) != self.gpio[tool]:
                    raise self.printer.config_error("U1X8 presence firmware pin map mismatch")

    def _ready(self):
        self.samples = {tool: None for tool in self.tools}
        self.invalid = {tool: False for tool in self.tools}
        self.stop_reason = None
        self.running = True

    def _shutdown(self):
        self.running = False
        self.stop_reason = "shutdown"

    def _disconnect(self):
        self.running = False
        self.stop_reason = "disconnected"

    def _sample(self, tool, read_time, value):
        if not self.running:
            return
        if (not math.isfinite(read_time) or read_time < 0.
                or not math.isfinite(value) or not 0. <= value <= 1.):
            self.rejected[tool] += 1
            self.invalid[tool] = True
            return
        previous = self.samples[tool]
        if previous is not None and read_time <= previous[1]:
            # Delayed/duplicate packets must not refresh a sample's age.
            self.rejected[tool] += 1
            return
        self.samples[tool] = (float(value), float(read_time), self.reactor.monotonic())
        self.invalid[tool] = False

    def _tool_status(self, tool, eventtime):
        result = {"pin": "%s:gpio%d" % (self.mcu_name, self.gpio[tool]),
                  "pad": "D%d/A%d" % (tool - min(self.tools), tool - min(self.tools)),
                  "adc": None, "adc_counts_equivalent": None,
                  "nominal_voltage": None, "sample_print_time": None,
                  "received_monotonic": None, "age_seconds": None,
                  "sample_fresh": False, "presence": "unknown", "present": None,
                  "reason": "no_sample", "diagnostic_state": "unknown",
                  "rejected_samples": self.rejected[tool]}
        sample = self.samples[tool]
        if sample is not None:
            value, read_time, received = sample
            result.update(adc=value, adc_counts_equivalent=value * 4095.,
                          nominal_voltage=value * self.nominal_vref,
                          sample_print_time=read_time, received_monotonic=received)
            try:
                # Read both clocks after snapshotting the sample.
                now = self.reactor.monotonic()
                if not all(math.isfinite(v) for v in (eventtime, now, received, read_time)):
                    raise ValueError('Nonfinite clock')
                estimated = self.mcu.estimated_print_time(now)
                received_age = now - received
                acquisition_age = estimated - read_time
                age = max(received_age, acquisition_age)
            except Exception:
                result["reason"] = "clock_unavailable"
            else:
                if all(math.isfinite(v) for v in (received_age, acquisition_age)):
                    result.update(receive_ms=round(received_age*1000,3),
                                  acquisition_ms=round(acquisition_age*1000,3))
                if not all(math.isfinite(v) for v in (estimated, age, acquisition_age, received_age)):
                    result["reason"] = "invalid_clock"
                elif received_age < 0. or acquisition_age < -self.report_interval:
                    result["reason"] = "invalid_clock"
                else:
                    result["age_seconds"] = max(0., age)
                    if age >= self.stale_timeout:
                        result["reason"] = "stale"
                    elif self.invalid[tool]:
                        result["reason"] = "invalid_sample"
                    else:
                        result["sample_fresh"] = True
                        result["reason"] = "uncalibrated"
        elif self.invalid[tool]:
            result["reason"] = "invalid_sample"
        if sample is not None:
            bad = result['reason'] in ('invalid_clock','clock_unavailable')
            skew = eventtime < received
            if bad or skew:
                self.poll_skew_count[tool] += int(skew)
                self.clock_fault_count[tool] += int(bad)
                self.last_clock_event[tool] = dict(
                    kind=result['reason'] if bad else 'sample_after_query',
                    receive_ms=result.get('receive_ms'), acquisition_ms=result.get('acquisition_ms'),
                    query_delta_ms=round((eventtime-received)*1000,3) if math.isfinite(eventtime) else None)
        result.update(clock_check='v1', poll_skew_count=self.poll_skew_count[tool],
                      clock_fault_count=self.clock_fault_count[tool],
                      last_clock_event=self.last_clock_event[tool])
        if not self.running or self.mcu.is_shutdown():
            result["sample_fresh"] = False
            result["reason"] = self.stop_reason or "mcu_shutdown"
        if result["sample_fresh"]:
            state = diagnostic_state(result["adc"])
            result["diagnostic_state"] = state
            result["reason"] = "outside_bench_bands" if state == "unknown" else "provisional_bench_band"
        # Existing consumers must continue to see unverified presence.
        return result

    def get_status(self, eventtime):
        return {"version": VERSION, "mode": "provisional_adc_diagnostics",
                "nominal_vref": self.nominal_vref,
                "report_interval": self.report_interval,
                "stale_timeout": self.stale_timeout,
                "tools": {"t%d" % tool: self._tool_status(tool, eventtime) for tool in self.tools}}

    def cmd_STATUS(self, gcmd):
        requested = gcmd.get_int("TOOL", None, minval=min(self.tools), maxval=max(self.tools))
        tools = self.tools if requested is None else (requested,)
        status = self.get_status(self.reactor.monotonic())
        for tool in tools:
            sample = status["tools"]["t%d" % tool]
            if sample["adc"] is None:
                reading = "adc=unavailable"
            else:
                age = sample["age_seconds"]
                reading = "adc=%.6f counts_equivalent=%.1f nominal_voltage=%.4fV age=%s" % (
                    sample["adc"], sample["adc_counts_equivalent"],
                    sample["nominal_voltage"], "unknown" if age is None else "%.3fs" % age)
            gcmd.respond_info("U1X8 T%d %s %s %s sensor=%s reason=%s" % (
                tool, sample["pad"], sample["pin"], reading,
                sample["diagnostic_state"].upper(), sample["reason"]))


def load_config(config):
    return U1X8Presence(config)


class Dock3Presence(U1X8Presence):
    tools = (8,9,10,11)
    gpio = {tool:26+i for i,tool in enumerate(tools)}
    mcu_name = 'AHub2'
    command = 'UX_PRESENCE_STATUS_DOCK3'
    # Both RP2040s run the same four-channel firmware. Its channel constants
    # retain their original T4-T7 names; only the host's second dock uses T8-T11.
    firmware_tools = {tool:4+i for i,tool in enumerate(tools)}


def load_config_prefix(config):
    if config.get_name() != 'u1x8_presence Dock3':
        raise config.error('The only expansion presence bank is [u1x8_presence Dock3]')
    return Dock3Presence(config)
