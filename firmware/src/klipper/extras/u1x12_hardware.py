# U1-X12 optional expansion controllers, selected before native MCU creation.
# SPDX-License-Identifier: GPL-3.0-or-later
import logging
import math
import os
from pathlib import Path
import re


VERSION = "x12-hardware-v0.1.1"
PREFIX = "u1x12_hardware "
DOCKS = {1: (0, 1, 2, 3), 2: (4, 5, 6, 7), 3: (8, 9, 10, 11)}
MANAGED_TYPES = ("output_pin ", "manual_stepper ",
                 "tmc5160 manual_stepper ", "tmc2209 manual_stepper ",
                 "u1x8_presence ", "u1x12_presence ", "gcode_button ")


class ControllerSpec:
    def __init__(self, config):
        self.name = config.get_name()[len(PREFIX):]
        from .u1x8_ahub import valid_controller_name
        if not valid_controller_name(self.name):
            raise config.error("Optional controllers must be ahub, pitb or expansion identifiers ending in 2; stock/tool MCUs are required")
        self.enabled = config.getboolean("enabled", False)
        sections = config.get("sections", "")
        self.sections = [line.strip() for line in sections.replace(",", "\n").splitlines() if line.strip()]
        own = "mcu " + self.name
        if own not in self.sections:
            self.sections.insert(0, own)
        if len(self.sections) != len(set(self.sections)):
            raise config.error("Duplicate managed expansion section for " + self.name)
        if any(section != own and not section.startswith(MANAGED_TYPES)
               and not (self.name == 'ahub' and section == 'u1x8_presence')
               for section in self.sections):
            raise config.error("Expansion controller cannot manage stock tools, macros or motion guards")
        self.mcu_type = config.get("mcu_type", "rp2040")
        if self.mcu_type != "rp2040":
            raise config.error("This expansion profile supports reviewed RP2040 controllers only")
        self.auto_serial_prefix = config.get("auto_serial_prefix", "").strip() or None
        if self.name in ('ahub', 'pitb') and self.auto_serial_prefix is not None:
            raise config.error("Primary controllers require their existing exact USB identities")
        if self.auto_serial_prefix is not None and (
                len(self.auto_serial_prefix) > 100
                or not re.fullmatch(r"usb-Klipper_rp2040-[A-Za-z0-9_-]+_", self.auto_serial_prefix)):
            raise config.error("auto_serial_prefix must name a specific RP2040 Klipper firmware product")

    def get_status(self, eventtime):
        return {"controller": self.name, "enabled": self.enabled,
                "managed_by": "u1x12_hardware"}


class ExpansionHardware:
    def __init__(self, config):
        self.printer = config.get_printer()
        self.reactor = self.printer.get_reactor()
        if self.printer.lookup_objects('mcu'):
            raise config.error('Load the updated u1dd_optional pre-MCU hook before X12 controller configuration')
        if not config.has_section("u1dd_optional"):
            raise config.error("X12 controller staging requires the existing u1dd_optional startup hook")
        self.primary_hub_port = config.get("primary_hub_port", "").strip() or None
        from .u1x8_ahub import valid_hub_port
        if self.primary_hub_port is not None and not valid_hub_port(self.primary_hub_port):
            raise config.error("primary_hub_port must be a valid USB hub port path")
        self.scan_seconds = config.getfloat("startup_scan_seconds", .5, minval=0., maxval=2.)
        if not math.isfinite(self.scan_seconds):
            raise config.error("Expansion startup scan time must be finite")
        self.controllers = {}
        self.removed_sections = set()
        self.prepared = False
        self.legacy_discovery_blocked = False
        self.topology_reason = "not scanned"
        self.printer.register_event_handler("klippy:connect", self._handle_connect)
        self.printer.register_event_handler("klippy:ready", self._handle_ready)
        self.printer.lookup_object("gcode").register_command(
            "UX_HARDWARE_STATUS", self.cmd_STATUS,
            desc="Report optional X12 controllers without moving or heating")

    def _present(self, serial):
        from .u1x8_ahub import require_character_device
        return require_character_device(serial)

    def _candidate_serials(self, prefix):
        return sorted(str(path) for path in Path('/dev/serial/by-id').glob(prefix+'*-if00'))

    def _verify_section_ownership(self, config, spec):
        own = "mcu " + spec.name
        pin = re.compile(r"(?<![A-Za-z0-9_])" + re.escape(spec.name) + r":")
        for section in spec.sections:
            if not config.has_section(section):
                raise config.error("Expansion MCU %s requires [%s]" % (spec.name, section))
            if section == own:
                continue
            values = list(config.fileconfig.items(section, raw=True))
            if not any(pin.search(value) for _, value in values):
                raise config.error("[%s] does not reference its managed MCU %s" % (section, spec.name))
            if section.startswith(("tmc5160 manual_stepper ", "tmc2209 manual_stepper ")):
                stepper = section.split(" ", 1)[1]
                if stepper not in spec.sections:
                    raise config.error("A driver and its manual stepper must share an optional controller group")

    def prepare_config(self, config):
        if self.prepared or self.printer.lookup_objects("mcu"):
            raise config.error("X12 discovery must run once, before MCU objects are created")
        specs = [self.printer.load_object(config, section.get_name())
                 for section in config.get_prefix_sections(PREFIX)]
        if not specs:
            raise config.error("u1x12_hardware needs at least one controller section")
        owners, names, enabled = {}, set(), {}
        for spec in specs:
            if spec.name.lower() in names:
                raise config.error("Expansion MCU names must be unique regardless of case")
            names.add(spec.name.lower())
            self._verify_section_ownership(config, spec)
            for section in spec.sections:
                if section in owners:
                    raise config.error("Expansion section has two owners: " + section)
                owners[section] = spec.name
            serial = config.getsection("mcu " + spec.name).get("serial", note_valid=False)
            if not re.fullmatch(r"/dev/serial/by-id/[A-Za-z0-9_.:+-]+", serial):
                raise config.error("Expansion MCUs require explicit /dev/serial/by-id/ bindings")
            self.controllers[spec.name] = {"serial": serial, "enabled": spec.enabled,
                "present_at_start": False, "state": "disabled" if not spec.enabled else "missing",
                "sections": list(spec.sections), "mcu_type": spec.mcu_type,
                "auto_serial_prefix": spec.auto_serial_prefix}
            if spec.enabled:
                enabled[spec.name] = serial
        if len(set(enabled.values())) != len(enabled):
            raise config.error("Two expansion MCU names use the same USB identity")
        reserved = set()
        for section in config.get_prefix_sections("mcu"):
            if section.get_name() == 'mcu' or section.get_name().startswith('mcu '):
                serial = section.get('serial',None,note_valid=False)
                # Reserve explicit bindings even when that MCU is optional or
                # disabled. AH2 must never select the now-optional AH1 board.
                if serial is not None and not Path(serial).name.startswith('U1X12_UNBOUND_'):
                    reserved.add(os.path.realpath(serial))
        selected_auto = {}
        seen = set()
        deadline = self.reactor.monotonic() + (self.scan_seconds if enabled else 0.)
        while True:
            present = set()
            for name, configured_serial in enabled.items():
                item = self.controllers[name]
                serial = configured_serial
                if item['auto_serial_prefix'] and Path(configured_serial).name.startswith('U1X12_UNBOUND_'):
                    candidates = {os.path.realpath(path):path for path in
                                  self._candidate_serials(item['auto_serial_prefix'])
                                  if os.path.realpath(path) not in reserved and self._present(path)}
                    if len(candidates) > 1:
                        raise config.error('More than one unclaimed controller matches '+name+'; bind its exact USB ID')
                    serial = next(iter(candidates.values())) if candidates else configured_serial
                    if serial != configured_serial:
                        if name in selected_auto and selected_auto[name] != serial:
                            raise config.error('Expansion MCU identity changed during startup: '+name)
                        selected_auto[name] = serial
                        item['serial'] = serial
                if self._present(serial):
                    present.add(name)
            seen.update(present)
            now = self.reactor.monotonic()
            if now >= deadline:
                if seen - present:
                    raise config.error("Expansion MCU disappeared during startup: " + ", ".join(sorted(seen - present)))
                break
            self.reactor.pause(min(deadline, now + .05))
        # Identity aliases are unsafe even if their by-id names differ. Also
        # exclude USB nodes already claimed by an existing required MCU.
        claimed = {}
        for section in config.get_prefix_sections("mcu"):
            name = section.get_name()
            if name != "mcu" and not name.startswith("mcu "):
                continue
            controller = name[4:] if name.startswith("mcu ") else "mcu"
            serial = self.controllers[controller]['serial'] if controller in present else section.get("serial", None, note_valid=False)
            if serial is None:
                continue
            if controller in self.controllers and controller not in present:
                continue
            identity = os.path.realpath(serial)
            if identity in claimed and (controller in present or claimed[identity] in present):
                raise config.error("An expansion MCU shares a USB device with " + claimed[identity])
            claimed[identity] = controller
        removed = set()
        for name, item in self.controllers.items():
            item["present_at_start"] = name in present
            if name in present:
                item["state"] = "pending_native_connect"
            else:
                removed.update(item["sections"])
        for section in config.fileconfig.sections():
            if section in removed:
                continue
            for option, value in config.fileconfig.items(section, raw=True):
                for name, item in self.controllers.items():
                    if item["present_at_start"]:
                        continue
                    if re.search(r"(?<![A-Za-z0-9_])" + re.escape(name) + r":", value):
                        raise config.error("[%s] %s references absent MCU %s outside its managed sections"
                                           % (section, option, name))
        for section in removed:
            config.fileconfig.remove_section(section)
        for name in present:
            config.fileconfig.set('mcu '+name,'serial',self.controllers[name]['serial'])
        for key in list(config.access_tracking):
            if key[0] in removed:
                del config.access_tracking[key]
        self.removed_sections = removed
        from .u1x8_ahub import find_aux_hubs, prepare_controllers
        self.startup_report = prepare_controllers(self.printer,{
            name:{'serial':self.controllers[name]['serial'],
                  'role':'ahub' if self.controllers[name]['auto_serial_prefix'] ==
                      'usb-Klipper_rp2040-U1DD-AHUB-bench1_' else 'rp2040'}
            # The original bank worker recovers AH1 exactly once, together
            # with its head bank. All other present controllers use this worker.
            for name in present if name != 'ahub'})
        hubs = find_aux_hubs(recursive=True)
        if self.primary_hub_port is None:
            if len(hubs) > 1:
                # Keep the stock printer available without choosing a random
                # set of physically identical head sockets for existing tools.
                self.legacy_discovery_blocked = True
                self.topology_reason = "Multiple AUX hubs: bind primary_hub_port before enabling head discovery"
            else:
                self.primary_hub_port = hubs[0][0] if hubs else None
                self.topology_reason = "One AUX hub selected" if hubs else "No AUX USB hub at startup"
        else:
            self.topology_reason = "Primary AUX hub explicitly bound to " + self.primary_hub_port
        self.prepared = True
        logging.info("U1-X12 optional controllers: %s; %s", self.controllers, self.topology_reason)

    def _handle_connect(self):
        pconfig = self.printer.lookup_object("configfile")
        for section in self.removed_sections:
            pconfig.status_settings.pop(section, None)

    def _handle_ready(self):
        for name, item in self.controllers.items():
            if not item["present_at_start"]:
                continue
            mcu = self.printer.lookup_object("mcu " + name)
            if mcu.get_constants().get("MCU") != item["mcu_type"]:
                raise self.printer.config_error("Unexpected MCU type for " + name)
            item["state"] = "native_connected"

    def cmd_STATUS(self, gcmd):
        for name, item in sorted(self.controllers.items()):
            gcmd.respond_info("%s: %s; %s" % (name, item["state"], item["serial"]))
        gcmd.respond_info(self.topology_reason)
        gcmd.respond_info("Dock 1: stock T0-T3; Dock 2: AUX T4-T7; Dock 3: AUX T8-T11")
        gcmd.respond_info("Dock 3 motion remains unqualified. Connect missing controllers, then restart Klipper while idle.")

    def get_status(self, eventtime):
        return {"version": VERSION, "prepared": self.prepared,
                "controllers": {name: dict(item) for name, item in self.controllers.items()},
                "primary_hub_port": self.primary_hub_port,
                "legacy_discovery_blocked": self.legacy_discovery_blocked,
                "topology_reason": self.topology_reason,
                "startup": getattr(self,'startup_report',None),
                "docks": {str(dock): {"tools": list(tools)} for dock, tools in DOCKS.items()},
                "dock3_motion_qualified": False}


def load_config(config):
    return ExpansionHardware(config)


def load_config_prefix(config):
    return ControllerSpec(config)
