"""Filament assignments plus read-only temperatures for physical tools T0-T11."""
import fcntl
import json
import math
import os
import re
import tempfile
import threading
import time
import urllib.request
from pathlib import Path
from case_led import NoRedirect

PATH = '/api/u1x8/filaments'
BASE = 'http://127.0.0.1:7125'
MATERIALS = ('PLA', 'PETG', 'ABS', 'TPU', 'ASA', 'PA-CF', 'PVA', 'PC')
FIELDS = ('filament_vendor', 'filament_type', 'filament_sub_type', 'filament_color_rgba', 'filament_official')
QUERY = '/printer/objects/query?print_task_config=' + ','.join(FIELDS) + '&print_stats=state&webhooks=state'
TEMPERATURE_PATH = '/api/u1x8/temperatures'
EXTRUDERS = ('extruder',) + tuple('extruder' + str(n) for n in range(1, 12))
TEMPERATURE_QUERY = '/printer/objects/query?webhooks=state&' + '&'.join(name + '=temperature' for name in EXTRUDERS)


class FilamentError(RuntimeError):
    def __init__(self, message, status=503):
        super().__init__(message)
        self.status = status


def object_only(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError('Duplicate field')
        value[key] = item
    return value


def rgba(value):
    if not isinstance(value, str) or not re.fullmatch(r'[0-9a-fA-F]{8}', value):
        raise FilamentError('Unexpected native filament color')
    return value.upper()


class Filaments:
    def __init__(self, config_dir=None, operation_busy=None):
        self.directory = Path(config_dir) if config_dir is not None else None
        self.lock = threading.Lock()
        self.http = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
        self.operation_busy = operation_busy

    def workflow_busy(self):
        if self.operation_busy is None:
            return False
        try:
            return self.operation_busy()
        except RuntimeError as exc:
            raise FilamentError('Filament operation status unavailable; assignment retained') from exc

    def request(self, path, body=None):
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(BASE + path, data=data,
            headers={'Content-Type': 'application/json'} if data is not None else {})
        try:
            with self.http.open(request, timeout=3) as response:
                raw = response.read(2 * 1048576 + 1)
            if len(raw) > 2 * 1048576:
                raise ValueError('Oversized response')
            value = json.loads(raw)
            if not isinstance(value, dict) or 'result' not in value or 'error' in value:
                raise ValueError('Unsuccessful response')
            return value['result']
        except (OSError, ValueError) as exc:
            raise FilamentError('Filament settings unavailable: Moonraker request failed') from exc

    def paths(self):
        if self.directory is None:
            try:
                config = Path(self.request('/printer/info')['config_file'])
                if not config.is_absolute():
                    raise ValueError('Expected absolute config path')
                self.directory = config.parent / 'snapmaker'
            except (KeyError, TypeError, ValueError) as exc:
                raise FilamentError('Cannot locate the stock Snapmaker settings directory') from exc
        if not self.directory.is_dir():
            raise FilamentError('Stock Snapmaker settings directory is unavailable')
        return self.directory / 'print_task.json', self.directory / 'u1x8_filament_aux.json'

    def temperatures(self):
        # One fixed GET for all twelve tools. No G-code, heater targets or file writes.
        try:
            status = self.request(TEMPERATURE_QUERY)['status']
            if status['webhooks']['state'] != 'ready':
                raise FilamentError('Temperatures unavailable: Klipper is not ready')
            tools = []
            for tool_id, name in enumerate(EXTRUDERS):
                item = status.get(name)
                value = item.get('temperature') if isinstance(item, dict) else None
                if type(value) not in (int, float) or not math.isfinite(value):
                    value = None
                tools.append({'tool_id': tool_id, 'object': name, 'temperature': value})
            return {'schema': 1, 'live': True, 'read_only': True, 'unit': 'celsius', 'tools': tools}
        except (KeyError, TypeError, ValueError) as exc:
            raise FilamentError('Temperatures unavailable: unexpected Klipper response') from exc

    def native(self):
        try:
            status = self.request(QUERY)['status']
            if status['webhooks']['state'] != 'ready':
                raise FilamentError('Filament settings unavailable: Klipper is not ready')
            config = status['print_task_config']
            if any(not isinstance(config[k], list) or len(config[k]) != 4 for k in FIELDS):
                raise FilamentError('Native filament slot count changed; integration update required')
            for n in range(4):
                rgba(config['filament_color_rgba'][n])
                if any(not isinstance(config[k][n], str) for k in FIELDS[:3]):
                    raise ValueError('Invalid native profile')
                if type(config['filament_official'][n]) is not bool:
                    raise ValueError('Invalid official flag')
            return config, status['print_stats']['state']
        except (KeyError, TypeError, ValueError) as exc:
            raise FilamentError('Unexpected stock filament settings') from exc

    def auxiliary_path(self, tool=4):
        _, path = self.paths()
        return path if tool < 8 else path.with_name('u1x12_filament_dock3.json')

    def auxiliary(self, tool=4):
        path = self.auxiliary_path(tool)
        keys = {str(i) for i in (range(4, 8) if tool < 8 else range(8, 12))}
        if not os.path.lexists(path):
            return {'schema': 1, 'tools': {}}
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 65536:
            raise FilamentError('Unexpected U1X8 filament extension file')
        try:
            value = json.loads(path.read_text(), object_pairs_hook=object_only)
            if (not isinstance(value, dict) or set(value) != {'schema', 'tools'} or value['schema'] != 1
                or not isinstance(value['tools'], dict) or set(value['tools']) - keys):
                raise ValueError('Unknown schema')
            for item in value['tools'].values():
                if not isinstance(item, dict) or set(item) != {'vendor', 'material', 'subtype', 'rgba'}:
                    raise ValueError('Unknown assignment fields')
                if item['vendor'] != 'generic' or item['subtype'] != 'generic' or item['material'] not in (*MATERIALS, 'NONE'):
                    raise ValueError('Unknown assignment profile')
                rgba(item['rgba'])
            return value
        except (OSError, ValueError, TypeError, KeyError) as exc:
            raise FilamentError('U1X8 filament file is invalid; existing data retained') from exc

    def snapshot_unlocked(self):
        config, state = self.native()
        operation_busy = self.workflow_busy()
        aux = self.auxiliary()
        dock3 = self.auxiliary(8)
        tools = []
        for tool in range(12):
            if tool < 4:
                material = config['filament_type'][tool]
                vendor = config['filament_vendor'][tool]
                subtype = config['filament_sub_type'][tool]
                color = rgba(config['filament_color_rgba'][tool])
                official = config['filament_official'][tool]
            else:
                bank = aux if tool < 8 else dock3
                item = bank['tools'].get(str(tool), {'vendor': 'generic', 'material': 'NONE', 'subtype': 'generic', 'rgba': 'FFFFFFFF'})
                material, vendor, subtype, color = (item[k] for k in ('material', 'vendor', 'subtype', 'rgba'))
                official = False
            tools.append({'tool_id': tool, 'material': material, 'vendor': vendor, 'subtype': subtype,
                'color': '#' + color[:6], 'rgba': color, 'official': official,
                'assigned': material != 'NONE', 'editable': not operation_busy and not official and state in ('standby', 'complete', 'cancelled', 'error'),
                'source': 'stock' if tool < 4 else 'u1x8_extension'})
        return {'schema': 1, 'live': True, 'scope': 'filament_metadata_only', 'stock_slots': 4,
            'materials': list(MATERIALS), 'tools': tools}

    def read(self):
        with self.lock:
            return self.snapshot_unlocked()

    def stock_confirmed(self, current, tool, field, expected, profile):
        stock, _ = self.paths()
        try:
            if stock.is_symlink() or stock.stat().st_size > 2 * 1048576:
                return False
            disk = json.loads(stock.read_text())
            if field == 'color':
                return rgba(current['filament_color_rgba'][tool]) == expected and rgba(disk['filament_color_rgba'][tool]) == expected
            return (current['filament_type'][tool] == expected and disk['filament_type'][tool] == expected
                and (current['filament_vendor'][tool], current['filament_sub_type'][tool]) == profile
                and (disk['filament_vendor'][tool], disk['filament_sub_type'][tool]) == profile)
        except (OSError, ValueError, KeyError, IndexError, TypeError, FilamentError):
            return False

    def save_auxiliary(self, tool, field, value):
        path = self.auxiliary_path(tool)
        lock_path = path.with_suffix('.lock')
        if lock_path.is_symlink():
            raise FilamentError('Unexpected filament file lock')
        with lock_path.open('a+') as stream:
            fcntl.flock(stream, fcntl.LOCK_EX)
            data = self.auxiliary(tool)
            item = dict(data['tools'].get(str(tool), {'vendor': 'generic', 'material': 'NONE', 'subtype': 'generic', 'rgba': 'FFFFFFFF'}))
            if field == 'material':
                item['material'] = value
            else:
                item['rgba'] = value[1:].upper() + item['rgba'][6:8]
            data['tools'][str(tool)] = item
            fd, temporary = tempfile.mkstemp(prefix='.u1x8-filament-', dir=path.parent)
            try:
                with os.fdopen(fd, 'w') as out:
                    os.fchmod(out.fileno(), 0o644)
                    json.dump(data, out, indent=2);out.write('\n');out.flush();os.fsync(out.fileno())
                os.replace(temporary, path)
                directory_fd = os.open(path.parent, os.O_RDONLY | getattr(os, 'O_DIRECTORY', 0))
                try:os.fsync(directory_fd)
                finally:os.close(directory_fd)
            finally:
                if os.path.exists(temporary):os.unlink(temporary)

    def set(self, tool, change):
        if type(tool) is not int or not 0 <= tool <= 11 or not isinstance(change, dict) or len(change) != 1:
            raise FilamentError('Expected a physical tool_id from 0 to 11 and one assignment field', 400)
        field, value = next(iter(change.items()))
        if field == 'material':
            if value not in MATERIALS:
                raise FilamentError('Unsupported filament material', 400)
        elif field == 'color':
            if not isinstance(value, str) or not re.fullmatch(r'#[0-9a-fA-F]{6}', value):
                raise FilamentError('Expected a six-digit RGB color', 400)
            value = value.upper()
        else:
            raise FilamentError('Only material or color assignments may be changed', 400)
        with self.lock:
            if self.workflow_busy():
                raise FilamentError('Finish or cancel the filament queue before changing assignments', 409)
            config, state = self.native()
            self.auxiliary()  # Reject unreadable shared snapshots before making any edit.
            self.auxiliary(8)
            if state not in ('standby', 'complete', 'cancelled', 'error'):
                raise FilamentError('Filament assignments can be edited while idle', 409)
            if tool < 4:
                if config['filament_official'][tool]:
                    raise FilamentError('This stock RFID filament assignment is locked', 409)
                old = config['filament_type'][tool] if field == 'material' else '#' + rgba(config['filament_color_rgba'][tool])[:6]
                expected = value if field == 'material' else value[1:] + rgba(config['filament_color_rgba'][tool])[6:8]
                profile = (config['filament_vendor'][tool], config['filament_sub_type'][tool]) if old == value else ('generic', 'generic')
                if old == value and self.stock_confirmed(config, tool, field, expected, profile):
                    return self.snapshot_unlocked()
                parameter = ('VENDOR=generic FILAMENT_TYPE=' + value + ' FILAMENT_SUBTYPE=generic') if field == 'material' else 'FILAMENT_COLOR_RGBA=' + expected
                script = 'SAVE_CURRENT_PRINT_TASK_CONFIG' if old == value else 'SET_PRINT_FILAMENT_CONFIG CONFIG_EXTRUDER=' + str(tool) + ' ' + parameter
                result = self.request('/printer/gcode/script', {'script': script})
                if result != 'ok':
                    raise FilamentError('Stock filament update was not accepted')
                deadline = time.monotonic() + 3
                while True:
                    # Confirm runtime AND the stock owner's asynchronously written file.
                    current, _ = self.native()
                    if self.stock_confirmed(current, tool, field, expected, profile):break
                    if time.monotonic() >= deadline:
                        raise FilamentError('Stock assignment persistence was not confirmed; refresh before retrying')
                    time.sleep(0.1)
            else:
                self.save_auxiliary(tool, field, value)
            return self.snapshot_unlocked()


class FilamentAPI:
    def __init__(self, *args, filaments=None, **kwargs):
        self.filaments = filaments
        super().__init__(*args, **kwargs)

    def filament_reply(self, tool=None, change=None, writing=False):
        if self.filaments is None:
            self.json_reply(503, {'error': 'Filament assignment service unavailable'});return
        try:
            value = self.filaments.set(tool, change) if writing else self.filaments.read()
            self.json_reply(200, value)
        except FilamentError as exc:
            self.json_reply(exc.status, {'error': str(exc)})
        except (OSError, ValueError, TypeError) as exc:
            self.json_reply(503, {'error': 'Filament assignment could not be saved; refresh before retrying'})

    def do_GET(self):
        if self.path == TEMPERATURE_PATH:
            if self.headers.get_all('Host') != ['127.0.0.1:' + str(self.server.server_port)]:
                self.json_reply(403, {'error': 'Local app request required'});return
            try:
                if self.filaments is None:
                    raise FilamentError('Temperature service unavailable')
                self.json_reply(200, self.filaments.temperatures())
            except FilamentError as exc:
                self.json_reply(exc.status, {'error': 'Live tool temperatures unavailable'})
            return
        if self.path == PATH:
            if self.headers.get('Host') != '127.0.0.1:' + str(self.server.server_port):
                self.json_reply(403, {'error': 'Local app request required'});return
            self.filament_reply();return
        if self.path == '/api/u1x8/status':
            self.json_reply(200, {'mode': 'react', 'switch_to_stock': '/api/u1x8/stock', 'demo': True,
                'printer_controls_connected': True, 'connected_controls': ['case_light', 'filament_metadata'],
                'connected_readings': ['tool_temperatures'],
                'other_printer_controls': 'demo'});return
        super().do_GET()

    def do_POST(self):
        if self.path == TEMPERATURE_PATH:
            self.json_reply(405, {'error': 'Temperatures are read-only'});return
        if self.path != PATH:
            super().do_POST();return
        origin = 'http://127.0.0.1:' + str(self.server.server_port)
        if (self.headers.get_all('Origin') != [origin] or self.headers.get_all('Host') != [origin.split('://', 1)[1]]
            or self.headers.get_all('X-U1X8-Action') != ['filament-metadata']):
            self.json_reply(403, {'error': 'Same-origin filament assignment request required'});return
        try:
            lengths = self.headers.get_all('Content-Length')
            length = int(lengths[0]) if lengths and len(lengths) == 1 else -1
        except ValueError:length = -1
        if self.headers.get('Transfer-Encoding') or self.headers.get_content_type() != 'application/json' or not 1 <= length <= 256:
            self.json_reply(400, {'error': 'Expected a small JSON assignment request'});return
        try:
            self.connection.settimeout(2)
            raw = self.rfile.read(length)
            value = json.loads(raw, object_pairs_hook=object_only)
            if len(raw) != length or not isinstance(value, dict) or set(value) != {'tool_id', 'change'}:
                raise ValueError('Unexpected fields')
        except (OSError, ValueError, TypeError):
            self.json_reply(400, {'error': 'Expected tool_id and one material/color change'});return
        self.filament_reply(value['tool_id'], value['change'], writing=True)
