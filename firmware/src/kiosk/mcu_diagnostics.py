"""Read-only MCU connection diagnostics from bounded loopback Moonraker GETs."""
import fcntl
import json
import math
import os
from pathlib import Path
import re
import socket
import struct
import subprocess
import threading
import time
import urllib.parse
import urllib.request
from case_led import NoRedirect

PATH = '/api/u1x8/mcus'
BASE = 'http://127.0.0.1:7125'
NAME = re.compile(r'mcu(?: [A-Za-z0-9_][A-Za-z0-9_.-]{0,63})?\Z')
ERROR_COUNTERS = ('bytes_retransmit', 'bytes_invalid', 'err_crc', 'err_len', 'err_dest', 'err_sync')
USB_DEVICES = Path('/sys/bus/usb/devices')
USB_CONTROLLER = Path('/sys/devices/platform/fed00000.usb')
HUB_BINDINGS = Path('/userdata/u1x12-hardware-v0.1.0/usb-hubs.json')
CAN_DEVICE_IDS = ('UCAN', 'D2RD', 'D2LD', 'D3RD', 'D3LD')
DEVICE_STATES = ('connected', 'warning', 'missing', 'disabled', 'not_configured', 'unknown', 'fault', 'stale')


def count(value):
    return int(value) if type(value) in (int, float) and math.isfinite(value) and value >= 0 and value == int(value) else None


def text(value, maximum=240):
    return value[:maximum] if isinstance(value, str) else ''


def cached_can_devices(dock_motion):
    devices = dock_motion.get('can_devices') if isinstance(dock_motion, dict) else None
    if not isinstance(devices, dict):
        return {}
    rows = {}
    for name in CAN_DEVICE_IDS:
        if name not in devices:
            continue
        item = devices[name]
        state = item.get('state') if isinstance(item, dict) else None
        if state in DEVICE_STATES:
            rows[name] = {'state': state, 'reason': text(item.get('reason'))}
        else:
            rows[name] = {'state': 'unknown', 'reason': 'Invalid CAN device status'}
    return rows


def inventory(settings, objects, optional, hardware):
    """Include all native MCUs, omitted optional boards, and unmapped future tools."""
    # Moonraker's parsed settings fold section names to lowercase. Prefer the
    # native object spelling, then the established expansion aliases. Never
    # create a second board for the same case-insensitive configuration name.
    preferred = {'mcu ahub2': 'mcu AHub2', 'mcu pitb2': 'mcu PITB2'}
    native = {}
    for name in objects:
        if NAME.fullmatch(name):
            if name.casefold() in native and native[name.casefold()] != name:
                raise ValueError('Ambiguous native MCU names')
            native[name.casefold()] = name
    resolve = lambda name: native.get(name.casefold(), preferred.get(name.casefold(), name))
    settings = {name.casefold(): value for name, value in settings.items()}
    rows = {}
    for name in set(settings) | set(objects):
        if NAME.fullmatch(name):
            name = resolve(name)
            rows[name] = {'id': name, 'object': name, 'name': name[4:] or 'Mainboard',
                'group': 'Other', 'configured': True, 'optional': False, 'tool_id': None, 'order': 90}
    rows.setdefault('mcu', {'id': 'mcu', 'object': 'mcu', 'name': 'Mainboard', 'group': 'Printer',
        'configured': True, 'optional': False, 'tool_id': None, 'order': 0})
    rows['mcu'].update(name='Mainboard', group='Printer', order=0)
    controllers = hardware.get('controllers', {})
    if not isinstance(controllers, dict): controllers = {}
    controllers = {name.casefold(): value for name, value in controllers.items()}
    for name, dock, order in (('ahub', 2, 20), ('pitb', 2, 21), ('AHub2', 3, 40), ('PITB2', 3, 41)):
        key = resolve('mcu ' + name)
        item = controllers.get(name.casefold(), {})
        if not isinstance(item, dict): item = {}
        configured = key in rows or bool(item)
        rows.setdefault(key, {'id': key, 'object': key, 'tool_id': None})
        rows[key].update(name={'ahub': 'AHub', 'pitb': 'PITB'}.get(name, name), group='Dock ' + str(dock),
            configured=configured, optional=name.endswith('2'), order=order, startup=item)
    configured_tools = optional.get('configured_tools', [])
    if not isinstance(configured_tools, list): configured_tools = []
    configured_tools = {i for i in configured_tools if type(i) is int and 4 <= i <= 11}
    for tool in range(12):
        extruder = settings.get('extruder' + (str(tool) if tool else ''), {})
        if not isinstance(extruder, dict): extruder = {}
        pin = text(extruder.get('step_pin', ''))
        prefix = pin.lstrip('!^~').split(':', 1)[0] if ':' in pin else None
        tool_mcu = 'mcu ' + prefix if prefix and NAME.fullmatch('mcu ' + prefix) else None
        if tool_mcu is None and tool < 4: tool_mcu = 'mcu e' + str(tool)
        if tool_mcu is None and 4 <= tool <= 7: tool_mcu = 'mcu aux' + str(tool - 4)
        if tool_mcu is None and 8 <= tool <= 11:
            candidate = resolve('mcu aux' + str(tool - 4))
            if candidate in rows or tool in configured_tools: tool_mcu = candidate
        if tool_mcu is not None: tool_mcu = resolve(tool_mcu)
        configured = tool_mcu in rows or tool in configured_tools or bool(extruder)
        key = tool_mcu or 'future_tool_' + str(tool)
        if key not in rows:
            rows[key] = {'id': key, 'object': tool_mcu, 'configured': configured, 'optional': tool >= 4}
        dock = tool // 4 + 1
        rows[key].update(name='Toolhead T' + str(tool + 1), group='Dock ' + str(dock), tool_id=tool,
            optional=tool >= 4,
            order=10 + tool if tool < 4 else 30 + tool if tool < 8 else 50 + tool)
    for row in rows.values():
        options = settings.get((row['object'] or '').casefold(), {})
        if not isinstance(options, dict): options = {}
        startup = row.get('startup', {})
        row['serial'] = text(options.get('serial') or startup.get('serial'), 300)
        row['transport'] = 'CAN' if options.get('canbus_uuid') else 'USB' if row['serial'].startswith('/dev/serial/') else 'UART' if row['serial'].startswith('/dev/ttyS') else None
    return sorted(rows.values(), key=lambda row: (row['order'], row['id']))


def hub_port(value):
    # A reviewed AUX hub is downstream of the built-in hub at port 1. The
    # built-in hub itself and the separate stock controller are never targets.
    return (isinstance(value, str) and len(value) <= 32
            and re.fullmatch(r'1(?:\.[1-9][0-9]*){1,4}', value) is not None
            and all(int(part) <= 255 for part in value.split('.')))


class UsbHubs:
    """Read cached Linux USB descriptors only; no USB requests or resets."""
    def __init__(self, devices=USB_DEVICES, controller=USB_CONTROLLER, bindings=HUB_BINDINGS):
        self.devices, self.controller, self.bindings = Path(devices), Path(controller), Path(bindings)

    @staticmethod
    def empty():
        return [{'id': 'usb_hub_' + str(i), 'name': 'HUB' + str(i), 'group': 'USB hub',
            'state': 'not_configured', 'connected': None, 'configured': False,
            'reason': 'Bind this physical AHUB USB port before checking it',
            'port': None, 'device': None, 'speed_mbps': None, 'ports': None,
            'populated_ports': None} for i in (1, 2)]

    def read(self, primary=None, live=True):
        rows = self.empty()
        try:
            ports = [primary if hub_port(primary) else None, None]
            if self.bindings.is_symlink(): raise ValueError('Bindings must be a regular file')
            try:
                with self.bindings.open('rb') as stream: raw = stream.read(4097)
            except FileNotFoundError:
                pass
            else:
                if len(raw) > 4096: raise ValueError('Oversized hub bindings')
                bindings = json.loads(raw)
                if (not isinstance(bindings, dict) or type(bindings.get('schema')) is not int
                        or bindings['schema'] != 1
                        or set(bindings) - {'schema', 'hub1_port', 'hub2_port'}):
                    raise ValueError('Invalid hub bindings')
                for i in range(2):
                    key = 'hub%d_port' % (i + 1)
                    if key not in bindings: continue
                    value = bindings[key]
                    if value is not None and not hub_port(value): raise ValueError('Invalid hub port')
                    ports[i] = value
            if ports[0] is not None and ports[0] == ports[1]: raise ValueError('Two hubs share a port binding')
            for row, port in zip(rows, ports):
                row.update(port=port, configured=port is not None)
                if port is not None: row.update(state='unknown', reason='USB status unavailable')
            if not live:
                for row in rows:
                    if row['configured']: row['reason'] = 'Printer status unavailable; USB check deferred'
                return rows
            controller = self.controller.resolve(strict=True)
            devices = {}
            for entry in self.devices.glob('*-*'):
                if ':' in entry.name: continue
                try:
                    device = entry.resolve(strict=True)
                    if controller not in device.parents: continue
                    port = self.attribute(device, 'devpath')
                    if port in ports:
                        if port in devices: raise ValueError('Ambiguous USB port identity')
                        devices[port] = device
                except FileNotFoundError:
                    continue
            for row in rows:
                if row['port'] is None: continue
                device = devices.get(row['port'])
                if device is None:
                    row.update(state='missing', connected=False, reason='Bound AHUB USB device is absent')
                    continue
                self.device_status(row, device)
        except (OSError, ValueError, TypeError, OverflowError):
            for row in rows:
                row.update(state='unknown', connected=None, reason='USB inventory or hub bindings unavailable')
        return rows

    @staticmethod
    def attribute(device, name):
        with (device / name).open('r') as stream: value = stream.read(129)
        if len(value) > 128: raise ValueError('Unexpected USB attribute')
        return value.strip()

    def device_status(self, row, device):
        try:
            attr = lambda name: self.attribute(device, name)
            identity = attr('busnum'), attr('devnum')
            row['device'] = device.name
            if (attr('bDeviceClass').lower(), attr('idVendor').lower(), attr('idProduct').lower()) != ('09', '1a86', '8091'):
                row.update(state='fault', connected=False, reason='Different USB hardware at the bound AHUB port')
                return
            if attr('authorized') != '1':
                row.update(state='disabled', connected=False, reason='Linux has not authorized this USB hub')
                return
            configuration, speed, ports = int(attr('bConfigurationValue')), float(attr('speed')), int(attr('maxchild'))
            if configuration <= 0 or not math.isfinite(speed) or speed <= 0 or not 1 <= ports <= 255:
                raise ValueError('Hub configuration is not ready')
            interface = device / ('%s:%d.0' % (device.name, configuration))
            if (interface / 'driver').resolve(strict=True).name != 'hub':
                raise ValueError('USB hub driver is not bound')
            children = sum(bool(re.fullmatch(re.escape(device.name) + r'\.[1-9][0-9]*', child.name))
                           and (child / 'idVendor').is_file() for child in device.iterdir())
            if identity != (attr('busnum'), attr('devnum')): raise ValueError('USB device changed during reading')
            row.update(state='connected', connected=True, speed_mbps=speed, ports=ports,
                populated_ports=children,
                reason='AHUB USB hub enumerated and configured with the Linux hub driver; port function is unqualified')
        except (OSError, ValueError, OverflowError):
            row.update(state='unknown', connected=None, reason='Bound USB hub is not configured or changed during reading')


class BenchCanDiagnostics:
    """Check both physical pairs using the installed motion controller bindings."""

    @property
    def BINDINGS(self):
        from can_dock_motion import NODES, SERIALS
        return {f'D{dock}{side}D':(node,SERIALS[node]) for dock in (2,3)
                for side,node in zip(('L','R'),NODES[dock],strict=True)}
    LOCK = Path('/tmp/u1x12-uirobot-swap-bench.lock')
    FRAME = struct.Struct('=IB3x8s')
    REPLY_MASK = 0xDF0300FF
    REFRESH_SECONDS = 3.0
    FRESH_SECONDS = 6.0
    TIMEOUT_SECONDS = 0.12

    def __init__(self, clock, interfaces=Path('/sys/class/net')):
        self.clock = clock
        self.interfaces = interfaces
        self.adapter_key = None
        self.checked_at = -math.inf
        self.cached = {}

    @staticmethod
    def idle(status, motion):
        printing = status.get('print_stats')
        pause = status.get('pause_resume')
        storage = status.get('virtual_sdcard')
        return (isinstance(motion, dict) and motion.get('busy') is False
                and isinstance(printing, dict) and printing.get('state') in ('standby', 'complete', 'cancelled', 'error')
                and isinstance(pause, dict) and pause.get('is_paused') is False
                and isinstance(storage, dict) and storage.get('is_active') is False)

    @staticmethod
    def row(state, reason):
        return {'state': state, 'reason': reason}

    def adapter(self):
        matches = []
        for entry in self.interfaces.iterdir():
            if not re.fullmatch(r'can[0-9]+', entry.name):
                continue
            try:
                device = (entry / 'device').resolve(strict=True)
                if UsbHubs.attribute(device.parent, 'product') != 'canable gs_usb':
                    continue
                identity = (UsbHubs.attribute(device.parent, 'idVendor'),
                            UsbHubs.attribute(device.parent, 'idProduct'),
                            (device / 'driver').resolve(strict=True).name)
                if identity != ('1d50', '606f', 'gs_usb'):
                    continue
                index = int(UsbHubs.attribute(entry, 'ifindex'))
                flags = int(UsbHubs.attribute(entry, 'flags'), 16)
                matches.append(((entry.name, index, device), bool(flags & 1)))
            except FileNotFoundError:
                continue
        if len(matches) > 1:
            raise ValueError('Multiple matching UCAN adapters')
        return matches[0] if matches else (None, False)

    def drive_serial(self, bus, node):
        reply = 0x8000000C | (node << 24)
        bus.setsockopt(socket.SOL_CAN_RAW, socket.CAN_RAW_FILTER,
                       struct.pack('=II', reply, self.REPLY_MASK))
        bus.settimeout(self.TIMEOUT_SECONDS)
        bus.send(self.FRAME.pack(0x8400008C | (node << 19), 0, b''))
        deadline = self.clock() + self.TIMEOUT_SECONDS
        while True:
            remaining = deadline - self.clock()
            if remaining <= 0:
                return None
            bus.settimeout(remaining)
            try:
                packet = bus.recv(self.FRAME.size)
            except socket.timeout:
                return None
            if len(packet) != self.FRAME.size:
                continue
            can_id, dlc, data = self.FRAME.unpack(packet)
            if (can_id & self.REPLY_MASK) == reply and dlc == 4:
                return int.from_bytes(data[:4], 'little')

    def probe(self, iface):
        # The paired bench tools use this same lock for the whole operation.
        fd = os.open(self.LOCK, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return None
            link = subprocess.run(['ip', '-details', 'link', 'show', 'dev', iface],
                                  text=True, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                  timeout=0.25, check=True).stdout
            state = re.search(r'\bcan state (\S+)', link)
            if not state or state.group(1) != 'ERROR-ACTIVE' or not re.search(r'\bbitrate\s+500000\b', link):
                reason = f'{iface} is not error-active at 500 kbit/s'
                return {'UCAN': self.row('warning', reason),
                        **{tile: self.row('unknown', reason) for tile in self.BINDINGS}}

            rows = {'UCAN': self.row('connected', f'FYSETC UCAN on {iface} at 500 kbit/s')}
            with socket.socket(socket.AF_CAN, socket.SOCK_RAW, socket.CAN_RAW) as bus:
                bus.bind((iface,))
                for tile, (node, expected) in self.BINDINGS.items():
                    received = self.drive_serial(bus, node)
                    if received is None:
                        rows[tile] = self.row('missing', f'No serial reply from CAN node {node} on {iface}')
                    elif received != expected:
                        rows[tile] = self.row('fault', f'Node {node} serial {received}; expected {expected}')
                    else:
                        rows[tile] = self.row('connected', f'Node {node}, UIROBOT serial {received} on {iface}')
            return rows
        finally:
            os.close(fd)

    def read(self, idle):
        rows = {}
        rows.update({tile: self.row('unknown', 'Waiting for a UCAN link') for tile in self.BINDINGS})
        try:
            key, up = self.adapter()
        except (OSError, ValueError) as exc:
            key, up = None, False
            rows['UCAN'] = self.row('unknown', text(str(exc)))
        if key is None or not up or key != self.adapter_key:
            self.adapter_key, self.checked_at, self.cached = key, -math.inf, {}
        if key is None:
            rows.setdefault('UCAN', self.row('missing', 'FYSETC UCAN SocketCAN adapter is absent'))
            return rows
        iface = key[0]
        if not up:
            self.cached = {}
            self.checked_at = -math.inf
            rows['UCAN'] = self.row('warning', f'FYSETC UCAN present; {iface} is down')
            return rows

        rows['UCAN'] = self.row('connected', f'FYSETC UCAN present; {iface} is up')
        paused = 'Drive checks paused while the printer or dock is busy'
        if idle and self.clock() - self.checked_at >= self.REFRESH_SECONDS:
            try:
                fresh = self.probe(iface)
            except (OSError, ValueError, subprocess.SubprocessError) as exc:
                detail = f'{iface} diagnostics unavailable: {text(str(exc), 180)}'
                fresh = {tile: self.row('unknown', detail) for tile in self.BINDINGS}
            if fresh is not None:
                self.checked_at, self.cached = self.clock(), fresh
            else:
                paused = 'Drive checks paused during a CAN bench operation'
        if self.clock() - self.checked_at <= self.FRESH_SECONDS:
            rows.update(self.cached)
        else:
            for tile in self.BINDINGS:
                rows[tile] = self.row('stale' if tile in self.cached else 'unknown', paused)
        return rows



class McuDiagnostics:
    def __init__(self, clock=time.monotonic, hubs=None):
        self.lock = threading.Lock()
        self.http = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
        self.clock = clock
        self.pid = None
        self.settings = {}
        self.history = {}
        self.rows = inventory({}, [], {}, {})
        self.can_devices = {}
        self.bench_can = BenchCanDiagnostics(clock)
        self.cached = None
        self.cached_at = -math.inf
        self.hubs = hubs if hubs is not None else UsbHubs()

    def request(self, path):
        # No arbitrary URL, request body, G-code, USB session or file mutation.
        with self.http.open(BASE + path, timeout=1.5) as response:
            raw = response.read(1048577)
        if len(raw) > 1048576: raise ValueError('Oversized Moonraker response')
        result = json.loads(raw)
        if not isinstance(result, dict) or 'error' in result or not isinstance(result.get('result'), dict):
            raise ValueError('Unsuccessful Moonraker response')
        return result['result']

    def unavailable(self, state, message):
        fault = re.search(r"\bMCU\s+['\"]?([A-Za-z0-9_.-]+)", message, re.I)
        fault_name = ('mcu' if fault.group(1).casefold() == 'mcu' else 'mcu ' + fault.group(1)) if fault else None
        rows = []
        for definition in self.rows:
            item = dict(definition, state='unknown', connected=None, reason='Current MCU status unavailable',
                        firmware=None, chip=None, stats={}, recent_errors=None)
            if not item['configured']:
                item.update(state='not_configured', reason='Not configured in the running Klipper instance')
            elif fault_name and item['object'] and item['object'].casefold() == fault_name.casefold():
                item.update(state='fault', connected=False, reason=message)
            else:
                item['reason'] = 'Klipper is ' + state + '; connection cannot be confirmed'
            rows.append(item)
        return self.snapshot(rows, state, message, False)

    @staticmethod
    def snapshot(rows, state, message, live):
        return {'schema': 1, 'read_only': True, 'live': live, 'printer_state': state, 'message': message,
            'rows': rows, 'connected_count': sum(row['connected'] is True for row in rows),
            'listed_count': len(rows), 'missing_count': sum(row['state'] == 'missing' for row in rows)}

    def read(self, dock=None):
        with self.lock:
            now = self.clock()
            if self.cached is not None and now - self.cached_at < .75: return self.cached
            info = None
            primary_hub = None
            try:
                info = self.request('/printer/info')
                state, message = text(info.get('state'), 32), text(info.get('state_message'))
                if state != 'ready':
                    result = self.unavailable(state or 'unavailable', message or 'Klipper is not ready')
                else:
                    if type(info.get('process_id')) is not int or info['process_id'] <= 0:
                        raise ValueError('Invalid Klipper process identity')
                    names = self.request('/printer/objects/list').get('objects')
                    if not isinstance(names, list) or len(names) > 2048 or any(not isinstance(n, str) for n in names):
                        raise ValueError('Invalid printer object inventory')
                    native = [n for n in names if NAME.fullmatch(n)]
                    if len(native) > 64: raise ValueError('Unexpected MCU count')
                    if self.pid != info.get('process_id') or not self.settings:
                        config = self.request('/printer/objects/query?configfile=settings')['status']['configfile']['settings']
                        if not isinstance(config, dict): raise ValueError('Invalid configuration inventory')
                        self.settings = config
                        self.history = {}
                        self.pid = info.get('process_id')
                    fields = {name: 'mcu_version,mcu_constants,last_stats' for name in native}
                    fields['webhooks'] = 'state,state_message'
                    for name in ('u1dd_optional', 'u1x12_hardware'):
                        if name in names: fields[name] = None
                    if 'u1x12_dock_motion' in names:
                        fields['u1x12_dock_motion'] = 'can_devices,busy'
                        for name, field in (('print_stats', 'state'), ('pause_resume', 'is_paused'),
                                            ('virtual_sdcard', 'is_active')):
                            if name in names:
                                fields[name] = field
                    query = '&'.join(urllib.parse.quote(k, safe='') + ('=' + v if v else '') for k, v in fields.items())
                    status = self.request('/printer/objects/query?' + query)['status']
                    if not isinstance(status, dict): raise ValueError('Invalid MCU status')
                    webhooks = status.get('webhooks', {})
                    optional, hardware = status.get('u1dd_optional', {}), status.get('u1x12_hardware', {})
                    if not all(isinstance(v, dict) for v in (status, webhooks, optional, hardware)): raise ValueError('Invalid MCU status')
                    self.rows = inventory(self.settings, native, optional, hardware)
                    primary_hub = hardware.get('primary_hub_port')
                    if webhooks.get('state') != 'ready':
                        result = self.unavailable(text(webhooks.get('state'), 32) or 'unavailable', text(webhooks.get('state_message')))
                    else:
                        missing = optional.get('missing_tools', [])
                        if not isinstance(missing, list): missing = []
                        folded_status = {name.casefold(): value for name, value in status.items()}
                        rows = [self.connection(row, folded_status.get((row['object'] or '').casefold()), missing, now) for row in self.rows]
                        motion = status.get('u1x12_dock_motion')
                        self.can_devices = cached_can_devices(motion)
                        if not self.can_devices:
                            self.can_devices = self.bench_can.read(
                                dock is not None and not dock.motion_lock.locked()
                                and self.bench_can.idle(status, motion))
                        result = self.snapshot(rows, 'ready', 'MCU communication status', True)
            except (OSError, ValueError, KeyError, TypeError):
                result = self.unavailable('unavailable', 'Live MCU diagnostics unavailable')
            result['usb_hubs'] = self.hubs.read(primary_hub, live=result['live'])
            if self.can_devices:
                result['can_devices'] = self.can_devices if result['live'] else {
                    name: row if row['state'] == 'not_configured' else {
                        'state': 'unknown', 'reason': 'Live CAN status unavailable'
                    } for name, row in self.can_devices.items()
                }
            self.cached, self.cached_at = result, self.clock()
            return result

    def connection(self, definition, value, missing_tools, now):
        row = dict(definition, state='unknown', connected=None, reason='Waiting for native connection status',
                   firmware=None, chip=None, stats={}, recent_errors=None)
        startup = row.get('startup', {})
        if not row['configured']:
            row.update(state='not_configured', reason='Not configured in the running Klipper instance')
        elif startup.get('enabled') is False:
            row.update(state='disabled', connected=False, reason='Disabled in the optional controller configuration')
        elif not isinstance(value, dict):
            omitted = row.get('tool_id') in missing_tools or startup.get('present_at_start') is False
            row.update(state='missing' if omitted else 'unknown', connected=False if omitted else None,
                reason='Missing at Klipper startup; restart while idle to rediscover' if omitted else 'Configured MCU has no native status')
        else:
            constants, stats = value.get('mcu_constants', {}), value.get('last_stats', {})
            if not isinstance(constants, dict) or not isinstance(stats, dict): return row
            row.update(firmware=text(value.get('mcu_version'), 160) or None, chip=text(constants.get('MCU'), 64) or None)
            counters = {key: count(stats.get(key)) for key in ('bytes_read', 'bytes_write', *ERROR_COUNTERS)}
            row['stats'] = counters
            if not row['firmware'] or not row['chip'] or not counters['bytes_read']:
                row['reason'] = 'Native MCU registered; waiting for communication statistics'
                return row
            old = self.history.get(row['id'])
            reset = old is None or any(counters[k] is not None and old['counters'].get(k) is not None
                                      and counters[k] < old['counters'][k] for k in counters)
            if reset:
                old = {'counters': counters, 'progress': now, 'warning_until': 0.}
            progress = now if counters['bytes_read'] != old['counters']['bytes_read'] else old['progress']
            recent = sum(max(0, counters[k] - old['counters'][k]) for k in ERROR_COUNTERS
                         if counters[k] is not None and old['counters'].get(k) is not None)
            warning_until = now + 8 if recent else old['warning_until']
            self.history[row['id']] = {'counters': counters, 'progress': progress, 'warning_until': warning_until}
            row.update(state='connected', connected=True, reason='Klipper ready; native MCU connection active', recent_errors=recent)
            if now - progress > 8:
                row.update(state='stale', connected=None, reason='No receive-counter progress for over 8 seconds')
            elif now < warning_until:
                row.update(state='warning', reason='Communication error counters increased recently')
        return row


class McuAPI:
    def __init__(self, *args, mcu_diagnostics=None, **kwargs):
        self.mcu_diagnostics = mcu_diagnostics
        super().__init__(*args, **kwargs)

    def do_GET(self):
        if self.path != PATH:
            return super().do_GET()
        if self.headers.get_all('Host') != ['127.0.0.1:' + str(self.server.server_port)]:
            return self.json_reply(403, {'error': 'Local app request required'})
        if self.mcu_diagnostics is None:
            return self.json_reply(503, {'error': 'MCU diagnostics unavailable'})
        return self.json_reply(200, self.mcu_diagnostics.read(getattr(self,'can_dock',None)))

    def do_POST(self):
        if self.path == PATH:
            return self.json_reply(405, {'error': 'MCU diagnostics are read only'})
        return super().do_POST()
