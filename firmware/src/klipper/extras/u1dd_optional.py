# U1-X12 startup recovery and discovery for optional auxiliary tools.
# SPDX-License-Identifier: GPL-3.0-or-later
import errno
import logging
import math
import os
import re
import stat

VERSION = "optional-v1-u1x12-split-hubs1"

# Native tool index -> legacy USB socket index. The workers still discover
# each hub in its own socket order. Pin aliases follow the physical tool.
TOOL_USB_SLOTS = {4: 7, 5: 6, 6: 10, 7: 11, 8: 5, 9: 4, 10: 8, 11: 9}

# X12 commissioning v1. Load the same validated permutation in both processes.
def _x12_setup_slots(default):
    import json
    try:
        with open('/userdata/u1x12-setup-v1/usb.json') as stream:
            slots = json.load(stream)['inventory']['slots']
    except FileNotFoundError:
        return default
    if (set(slots) != {str(i) for i in range(4,12)}
            or any(type(v) is not int for v in slots.values())
            or sorted(slots.values()) != list(range(4,12))):
        raise ValueError('Invalid X12 AUX USB map')
    return {int(k):v for k,v in slots.items()}
TOOL_USB_SLOTS = _x12_setup_slots(TOOL_USB_SLOTS)



def tool_sections(index):
    return (
        "mcu aux%d" % (index - 4),
        "output_pin u1dd_t%d_heat_sw" % index,
        "fan_generic u1dd_t%d_part_fan" % index,
        "heater_fan u1dd_t%d_nozzle_fan" % index,
        "extruder%d" % index,
        "tmc2209 extruder%d" % index,
    )


def select_tools(config, serials, present):
    missing = sorted(set(serials) - set(present))
    removed = {section for index in missing for section in tool_sections(index)}
    removed.update(f"inductance_coil extruder{index}" for index in missing
                   if config.has_section(f"inductance_coil extruder{index}"))
    for section in config.fileconfig.sections():
        if section in removed:
            continue
        for option, value in config.fileconfig.items(section, raw=True):
            for index in missing:
                pattern = r"(?<![A-Za-z0-9_])aux%d:" % (index - 4)
                if re.search(pattern, value):
                    raise config.error("[%s] %s references absent T%d outside its managed sections"
                                       % (section, option, index))
    for section in removed:
        config.fileconfig.remove_section(section)
    for index in present:
        config.fileconfig.set("mcu aux%d" % (index - 4), "serial", serials[index])
    for key in list(config.access_tracking):
        if key[0] in removed:
            del config.access_tracking[key]
    return missing, removed


class OptionalAuxTools:
    def __init__(self, config):
        self.printer = config.get_printer()
        self.reactor = self.printer.get_reactor()
        self.configured_tools = list(config.getintlist("tools", (4, 5, 6, 7)))
        if (not self.configured_tools or len(set(self.configured_tools)) != len(self.configured_tools)
                or any(index not in range(4, 8) for index in self.configured_tools)):
            raise config.error("u1dd_optional tools must be unique indices from 4 through 7")
        self.configured_tools.sort()
        self.scan_seconds = config.getfloat("startup_scan_seconds", 1., minval=0., maxval=2.)
        if not math.isfinite(self.scan_seconds):
            raise config.error("u1dd_optional startup_scan_seconds must be finite")
        self.present_tools = []
        self.missing_tools = []
        self.serials = {}
        self.removed_sections = set()
        self.prepared = False
        self.dock3 = None
        self.tool_usb_slots = None
        gcode = self.printer.lookup_object("gcode")
        gcode.register_command("DD_TOOLS_STATUS", self.cmd_STATUS,
                               desc="Report auxiliary USB devices selected at startup")
        self.printer.register_event_handler("klippy:connect", self._handle_connect)

    def _port_present(self, serial):
        try:
            info = os.stat(serial)
        except OSError as error:
            if error.errno in (errno.ENOENT, errno.ENOTDIR):
                return False
            raise self.printer.config_error("Unable to inspect auxiliary USB path %s: %s" % (serial, error))
        if not stat.S_ISCHR(info.st_mode):
            raise self.printer.config_error("Auxiliary USB path is not a character device: " + serial)
        return True

    def _bind_split_tools(self, config, hardware, primary_present):
        from . import u1x8_ahub
        socket_serials = u1x8_ahub.head_serials(hardware.primary_hub_port, self.configured_tools)
        if any(self.serials[slot] != socket_serials[slot] for slot in primary_present):
            raise config.error("Primary hub recovery disagrees with the split AUX socket binding")
        socket_serials.update(self.dock3.serials)
        if (set(socket_serials) != set(TOOL_USB_SLOTS.values())
                or len(set(socket_serials.values())) != len(socket_serials)):
            raise config.error("Split AUX wiring requires eight distinct hub sockets")
        present_slots = set(primary_present) | set(self.dock3.present_tools)
        serials = {tool: socket_serials[slot] for tool, slot in TOOL_USB_SLOTS.items()}
        present = sorted(tool for tool, slot in TOOL_USB_SLOTS.items() if slot in present_slots)
        missing, self.removed_sections = select_tools(config, serials, present)
        self.serials = {tool: serials[tool] for tool in self.configured_tools}
        self.present_tools = [tool for tool in present if tool in self.serials]
        self.missing_tools = [tool for tool in missing if tool in self.serials]
        self.dock3.serials = {tool: serials[tool] for tool in range(8, 12)}
        self.dock3.present_tools = [tool for tool in present if tool in self.dock3.serials]
        self.dock3.missing_tools = [tool for tool in missing if tool in self.dock3.serials]
        self.tool_usb_slots = dict(TOOL_USB_SLOTS)

    def prepare_config(self, config):
        # Called by Printer._read_config BEFORE pins and MCU objects exist.
        # Never rewrite the files: each restart parses all configured tools again.
        if self.prepared:
            raise config.error("Auxiliary startup discovery was called twice")
        if not config.has_section("u1dd_bench"):
            raise config.error("u1dd_optional requires u1dd_bench")
        if (self.configured_tools != list(range(4, 8))
                or not config.has_section('u1x12_hardware')
                or not config.has_section('u1x12_dock3_heads')
                or not config.getsection('u1x12_dock3_heads').getboolean(
                    'bench_tools', False, note_valid=False)):
            raise config.error("The split AUX socket map requires the eight X12 bench tool definitions")
        for index in self.configured_tools:
            for section in tool_sections(index):
                if not config.has_section(section):
                    raise config.error("Optional T%d requires section [%s]" % (index, section))
            extruder = config.getsection("extruder%d" % index)
            if not extruder.getboolean("u1dd_bench", False, note_valid=False):
                raise config.error("Optional T%d must be a U1X8 bench tool" % index)
            serial = config.getsection("mcu aux%d" % (index - 4)).get("serial", note_valid=False)
            if not serial.startswith("/dev/serial/by-path/"):
                raise config.error("Optional auxiliary MCUs require /dev/serial/by-path/ socket assignments")
            if serial in self.serials.values():
                raise config.error("Two optional auxiliary tools use the same USB path: " + serial)
            self.serials[index] = serial

        hardware = self.printer.load_object(config, "u1x12_hardware")
        hardware.prepare_config(config)

        # Reset AHUB and detected head MCUs before selecting tools.
        # This runs on cold start, RESTART and FIRMWARE_RESTART alike.
        from . import u1x8_ahub
        primary = hardware.controllers.get('ahub')
        if primary is not None and not primary['present_at_start']:
            # This bank depends on AH1 for its 24 V enable and startup recovery.
            # Do not probe head ports or contact an absent controller. Prune only
            # the established optional AUX head sections below, never stock heads.
            self.startup_report = {
                'ok': True, 'version': u1x8_ahub.VERSION, 'ahub': None,
                'present_tools': [], 'missing_tools': list(self.configured_tools),
                'serials': dict(self.serials), 'hub_port': hardware.primary_hub_port,
                'reason': 'AH1 unavailable at startup; first AUX tool bank omitted'}
        else:
            self.startup_report = u1x8_ahub.prepare(
                self.printer, config, self.serials, hub_port=hardware.primary_hub_port,
                skip_tools=hardware.legacy_discovery_blocked)
        if primary is not None and primary['present_at_start']:
            hardware.startup_report['controllers']['ahub'] = self.startup_report['ahub']
        present = self.startup_report['present_tools']
        self.serials.update((int(index), path) for index, path in self.startup_report['serials'].items())

        self.dock3 = self.printer.load_object(config, 'u1x12_dock3_heads')
        self.dock3.prepare_config(config, hardware, select_config=False)
        self._bind_split_tools(config, hardware, present)
        self.prepared = True
        inventory = self.get_status(self.reactor.monotonic())
        logging.info("U1-X12 optional startup: USB present=%s missing=%s",
                     inventory['present_tools'], inventory['missing_tools'])
        for index in inventory['missing_tools']:
            logging.info("U1-X12 T%d omitted at startup: %s", index, inventory['serials'][index])

    def _handle_connect(self):
        # The native config validator also copies SAVE_CONFIG keys into its
        # settings status. Hide omitted tools there without editing autosave:
        # their persisted calibrations must survive startup and future saves.
        pconfig = self.printer.lookup_object("configfile")
        for section in self.removed_sections:
            pconfig.status_settings.pop(section, None)

    def cmd_STATUS(self, gcmd):
        value = self.get_status(self.reactor.monotonic())
        for index in value['configured_tools']:
            state = "USB present at startup" if index in value['present_tools'] else "unavailable at startup"
            gcmd.respond_info("T%d: %s; %s" % (index, state, value['serials'].get(index, "not scanned")))
        if value['missing_tools']:
            gcmd.respond_info("Connect missing heads, then FIRMWARE_RESTART to discover them")

    def get_status(self, eventtime):
        value = {"version": VERSION, "configured_tools": list(self.configured_tools),
                "present_tools": list(self.present_tools), "missing_tools": list(self.missing_tools),
                "serials": dict(self.serials), "prepared": self.prepared,
                "startup": getattr(self, "startup_report", None)}
        dock3 = getattr(self, 'dock3', None)
        if dock3 is not None:
            extra = dock3.get_status(eventtime)
            for key in ('configured_tools', 'present_tools', 'missing_tools'):
                value[key] = sorted(value[key] + extra[key])
            value['serials'].update(extra['serials'])
            value['dock3'] = extra
        if self.tool_usb_slots is not None:
            value['tool_usb_slots'] = dict(self.tool_usb_slots)
        return value


def load_config(config):
    return OptionalAuxTools(config)
