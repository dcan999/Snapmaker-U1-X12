# U1-X12 optional Dock 3 recovery, with explicit guarded bench configuration.
# SPDX-License-Identifier: GPL-3.0-or-later
import json
import logging
import os
from pathlib import Path
import re
import subprocess
import sys

VERSION = 'dock3-heads-mcu-v0.1.0'
TOOLS = (8, 9, 10, 11)
WORKER_TIMEOUT = 40.


def protocol():
    if __package__:
        from . import u1x8_ahub
    else:
        import u1x8_ahub
    return u1x8_ahub


def valid_port(port):
    return (isinstance(port, str) and port.startswith('1.')
            and protocol().valid_hub_port(port))


def serials_for(port):
    # Preserve the original physical TH0..TH3 socket order: USB 3,4,2,1.
    return {i + 4: path for i, path in protocol().head_serials(port, range(4, 8)).items()}


def validate_request(request):
    if (not isinstance(request, dict)
            or set(request) - {'controller_serial', 'hub_port', 'primary_hub_port', 'parent_pid'}
            or not valid_port(request.get('hub_port'))
            or not valid_port(request.get('primary_hub_port'))
            or request['hub_port'] == request['primary_hub_port']
            or not isinstance(request.get('controller_serial'), str)
            or not re.fullmatch(r'/dev/serial/by-id/usb-Klipper_rp2040-U1DD-AHUB-bench1_[0-9A-Fa-f]+-if00',
                                request.get('controller_serial', ''))):
        raise ValueError('Expected distinct, explicitly bound Dock 2/Dock 3 hubs and the selected AH2')


def recover_bank(loop, request, *, present=None, factory=None, find_hub=None):
    validate_request(request)
    helper = protocol()
    present = present or helper.require_character_device
    factory = factory or helper.NativeSession
    find_hub = find_hub or (lambda: helper.find_aux_hub(hub_port=request['hub_port']))
    controller = factory(loop)
    trusted = False
    started = loop.monotonic()
    try:
        controller.connect(request['controller_serial'])
        identity = controller.identity('ahub')
        trusted = True
        cfg = controller.query('get_config', 'config')
        if cfg['is_config'] or cfg['is_shutdown']:
            raise RuntimeError('AH2 must already have been recovered to a fresh state before Dock 3 discovery')
        # AH2 was reset once by u1x12_hardware. Do not reset it again, allocate
        # output OIDs, or send get_clock (which would arm its host deadline).
        controller.send('set_digital_out pin=gpio2 value=1')
        cfg = controller.query('get_config', 'config')
        if cfg['is_config'] or cfg['is_shutdown']:
            raise RuntimeError('AH2 rejected the cold startup power-enable command')
        hub, _, selected = helper.discover(loop, range(4, 8), present, find_hub=find_hub)
        paths = serials_for(request['hub_port'])
        selected = [i + 4 for i in selected]
        reports = {}
        for i in selected:
            if find_hub() != hub:
                raise RuntimeError('Dock 3 hub changed after discovery')
            reports[str(i)] = helper.recover_device(loop, paths[i], 'T%d' % i, present, factory)
        if find_hub() != hub or any(not present(paths[i]) for i in selected):
            raise RuntimeError('Dock 3 hub or selected head disappeared after recovery')
        if not selected:
            controller.send('set_digital_out pin=gpio2 value=0')
            controller.query('get_config', 'config')
        return {'ok': True, 'version': VERSION, 'controller': identity,
                'hub_port': hub[0] if hub is not None else None,
                'serials': {str(i): path for i, path in paths.items()},
                'present_tools': selected, 'missing_tools': sorted(set(TOOLS) - set(selected)),
                'tools': reports, 'power_enabled': bool(selected),
                'elapsed': round(loop.monotonic() - started, 3)}
    except BaseException:
        if trusted:
            try:
                controller.send('emergency_stop')
                loop.pause(loop.monotonic() + .1)
            except Exception:
                logging.exception('Dock 3 startup could not confirm AH2 emergency cutoff')
        raise
    finally:
        controller.close()


def run_worker(printer, config, request):
    validate_request(request)
    if printer.lookup_objects('mcu') or printer.get_start_args().get('debugoutput'):
        raise config.error('Dock 3 recovery requires a real pre-MCU startup')
    child = subprocess.Popen([sys.executable, str(Path(__file__).resolve()), '--worker'],
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, text=True)
    try:
        out, errors = child.communicate(json.dumps(dict(request, parent_pid=os.getpid())),
                                         timeout=WORKER_TIMEOUT)
    except BaseException:
        child.kill()
        child.communicate()
        raise
    if errors:
        logging.info('U1-X12 Dock 3 startup: %s', errors[-16000:])
    try:
        report = json.loads(out)
    except (ValueError, TypeError):
        raise config.error('Dock 3 recovery returned no valid inventory')
    if child.returncode or report.get('ok') is not True:
        raise config.error('Dock 3 startup failed: ' + str(report.get('error', 'worker failed')))
    selected = report.get('present_tools')
    expected = {str(i): path for i, path in serials_for(request['hub_port']).items()}
    if (not isinstance(selected, list) or any(type(i) is not int or i not in TOOLS for i in selected)
            or selected != sorted(set(selected))
            or report.get('missing_tools') != sorted(set(TOOLS) - set(selected))
            or report.get('serials') != expected
            or report.get('hub_port') not in (None, request['hub_port'])
            or (selected and report.get('hub_port') != request['hub_port'])
            or report.get('power_enabled') is not bool(selected)
            or set(report.get('tools', {})) != {str(i) for i in selected}
            or any(r.get('reset_verified') is not True for r in report['tools'].values())):
        raise config.error('Dock 3 recovery returned inconsistent inventory; printer remains stopped')
    return report


class Dock3Heads:
    def __init__(self, config):
        self.printer = config.get_printer()
        self.hub_port = config.get('hub_port')
        self.bench_tools = config.getboolean('bench_tools', False)
        if not valid_port(self.hub_port):
            raise config.error('Dock 3 requires an explicit AUX USB hub path')
        self.prepared = False
        self.present_tools, self.missing_tools, self.serials = [], list(TOOLS), serials_for(self.hub_port)
        self.removed_sections = set()
        self.startup = None
        self.printer.register_event_handler('klippy:connect', self._handle_connect)

    def prepare_config(self, config, hardware, *, select_config=True):
        if self.prepared or self.printer.lookup_objects('mcu'):
            raise config.error('Dock 3 discovery must run once before native MCU creation')
        if hardware is None or not hardware.prepared:
            raise config.error('Dock 3 requires prepared optional-controller hardware')
        if not valid_port(hardware.primary_hub_port) or self.hub_port == hardware.primary_hub_port:
            raise config.error('Dock 3 must have a distinct hub from Dock 2')
        for i, path in self.serials.items():
            name = 'mcu aux%d' % (i - 4)
            managed = {name}
            if self.bench_tools:
                from .u1dd_optional import tool_sections
                managed = set(tool_sections(i))
                for section_name in managed:
                    if not config.has_section(section_name):
                        raise config.error('Dock 3 bench tool requires [' + section_name + ']')
                if not config.getsection('extruder%d' % i).getboolean('u1dd_bench', False, note_valid=False):
                    raise config.error('Dock 3 extruders must retain the bench guards')
                gate = config.getsection('output_pin u1dd_t%d_heat_sw' % i)
                if (gate.get('pin', note_valid=False) != '!aux%d:PB7' % (i - 4)
                        or gate.getfloat('value', 0., note_valid=False) != 0.
                        or gate.getfloat('shutdown_value', 0., note_valid=False) != 0.):
                    raise config.error('Dock 3 heater gate pin must match; startup/shutdown values must remain zero')
            if not config.has_section(name):
                raise config.error('Missing Dock 3 MCU section [' + name + ']')
            section = config.getsection(name)
            if (section.get('serial', note_valid=False) != path
                    or section.get('restart_method', 'command', note_valid=False) != 'command'):
                raise config.error('Dock 3 MCU must retain its fixed hub socket: ' + name)
            # This phase owns only native MCU connections, with no attached
            # motion/heater/fan objects. Unknown consumers must not be hidden.
            coil = f'inductance_coil extruder{i}'
            if self.bench_tools and config.has_section(coil):
                if config.getsection(coil).get('pin', note_valid=False) != f'aux{i - 4}:PA0':
                    raise config.error('Unexpected Dock 3 calibration coil pin')
                managed.add(coil)
            pin = re.compile(r'(?<![A-Za-z0-9_])aux%d:' % (i - 4))
            for other in config.fileconfig.sections():
                if other in managed:
                    continue
                if any(pin.search(value) for _, value in config.fileconfig.items(other, raw=True)):
                    raise config.error('Dock 3 unmanaged pin consumers in [' + other + ']')
        controller = hardware.controllers.get('AHub2')
        if controller is None:
            raise config.error('Dock 3 requires the optional AHub2 ownership group')
        if controller.get('present_at_start'):
            recovered = hardware.startup_report.get('controllers', {}).get('AHub2', {})
            if recovered.get('reset_verified') is not True:
                raise config.error('AH2 startup recovery was not verified')
            power = 'output_pin ahub2_power_enable'
            if (not config.has_section(power)
                    or config.getsection(power).get('pin', note_valid=False) != 'AHub2:gpio2'
                    or config.getsection(power).getfloat('shutdown_value', 0., note_valid=False) != 0.):
                raise config.error('Dock 3 requires the reviewed AH2 GPIO2 output with shutdown_value 0')
            request = {'controller_serial': controller['serial'], 'hub_port': self.hub_port,
                       'primary_hub_port': hardware.primary_hub_port}
            self.startup = run_worker(self.printer, config, request)
            self.present_tools = self.startup['present_tools']
            config.fileconfig.set(power, 'value', '1' if self.present_tools else '0')
        else:
            self.startup = {'ok': True, 'present_tools': [], 'reason': 'AH2 unavailable at startup'}
        self.missing_tools = sorted(set(TOOLS) - set(self.present_tools))
        self.prepared = True
        if not select_config:
            # Let the caller bind both hubs before pruning any native tools.
            return
        if self.bench_tools:
            from .u1dd_optional import tool_sections
            self.removed_sections = {s for i in self.missing_tools for s in tool_sections(i)}
        else:
            self.removed_sections = {'mcu aux%d' % (i - 4) for i in self.missing_tools}
        for name in self.removed_sections:
            config.fileconfig.remove_section(name)
        for key in list(config.access_tracking):
            if key[0] in self.removed_sections:
                del config.access_tracking[key]

    def _handle_connect(self):
        settings = self.printer.lookup_object('configfile').status_settings
        for name in self.removed_sections:
            settings.pop(name, None)

    def get_status(self, eventtime):
        return {'version': 'dock3-heads-bench-v0.1.0' if self.bench_tools else VERSION,
                'prepared': self.prepared, 'hub_port': self.hub_port,
                'mode': 'bench_tools' if self.bench_tools else 'mcu_connectivity_only', 'configured_tools': list(TOOLS),
                'present_tools': list(self.present_tools), 'missing_tools': list(self.missing_tools),
                'serials': dict(self.serials), 'startup': self.startup,
                'heating_enabled': self.bench_tools, 'heating_requires_arm': self.bench_tools,
                'pickup_enabled': False,
                'dock2_qualification': 'needs_recalibration_validation'}


def load_config(config):
    return Dock3Heads(config)


def worker_main():
    import ctypes
    import signal
    if ctypes.CDLL(None, use_errno=True).prctl(1, signal.SIGKILL, 0, 0, 0):
        raise RuntimeError('Unable to attach Dock 3 worker lifetime to its parent')
    request = json.load(sys.stdin)
    if os.getppid() != request.get('parent_pid'):
        raise RuntimeError('Dock 3 startup parent exited')
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    import reactor
    loop, result = reactor.Reactor(), {}

    def run(eventtime):
        try:
            result.update(recover_bank(loop, request))
        except Exception as error:
            logging.exception('Dock 3 head startup failed')
            result.update(ok=False, error=str(error))
        finally:
            loop.end()

    loop.register_callback(run)
    try:
        loop.run()
    finally:
        loop.finalize()
    print(json.dumps(result, sort_keys=True))
    return 0 if result.get('ok') else 1


if __name__ == '__main__':
    if sys.argv[1:] != ['--worker']:
        raise SystemExit('Internal startup worker; use the Dock 3 head updater')
    logging.basicConfig(level=logging.INFO)
    raise SystemExit(worker_main())
