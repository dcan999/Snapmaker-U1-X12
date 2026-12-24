"""Same-origin, preset-only manual-motion API sharing the Home/tool lock."""
import json
import threading
import time
import uuid
from case_led import ObjectPairs
from motion_home import Home, HomeError, ACTIVE
from can_dock_motion import DOCK_BED_Z, verify_docks_up

PATH = '/api/u1x8/motion'
VERSION = 'u1x8-manual-motion-v0.8.0'
QUERY = '/printer/objects/query?u1x8_ui_motion'
DISTANCES = (0.1, 1, 10, 100)
E_DISTANCES = (1, 10, 50)
E_SPEEDS = (1, 5, 10)
DIRECTIONS = ('X-', 'X+', 'Y-', 'Y+', 'Z-', 'Z+')


def validate(value):
    if not isinstance(value, dict):
        raise HomeError('Expected a manual-movement action', 400)
    action = value.get('action')
    if action == 'jog' and set(value) == {'action', 'direction', 'distance'}:
        distance = value['distance']
        if (value['direction'] not in DIRECTIONS or type(distance) not in (int, float)
            or distance not in DISTANCES):
            raise HomeError('Unsupported jog preset', 400)
        return 'UX_UI_JOG DIRECTION=%s DISTANCE=%s' % (value['direction'], distance)
    if action in ('extrude', 'retract') and set(value) == {'action', 'tool_id', 'distance', 'speed'}:
        tool_id, distance, speed = value['tool_id'], value['distance'], value['speed']
        if (type(tool_id) is not int or not 0 <= tool_id < 4
            or type(distance) not in (int, float) or distance not in E_DISTANCES
            or type(speed) not in (int, float) or speed not in E_SPEEDS):
            raise HomeError('Only verified attached stock tools and extrusion presets are supported', 400)
        return 'UX_UI_EXTRUDE TOOL=%d DISTANCE=%s SPEED=%s' % (
            tool_id, distance if action == 'extrude' else -distance, speed)
    raise HomeError('Only fixed jog/extrude/retract actions are accepted', 400)


class Manual(Home):
    request_label = 'manual movement'
    dock_motion = None

    def native(self):
        try:
            value = self.request(QUERY)['status']['u1x8_ui_motion']
            if value['version'] != VERSION or type(value['busy']) is not bool:
                raise ValueError('Wrong helper version')
            if value['attached_id'] is not None and (type(value['attached_id']) is not int or not 0 <= value['attached_id'] < 4):
                raise ValueError('Unexpected attached tool')
            if len(value['extrude_allowed']) != 8 or any(type(v) is not bool for v in value['extrude_allowed']):
                raise ValueError('Unexpected extrusion flags')
            for d in DISTANCES:
                row = value['jog_allowed'][str(float(d))]
                if set(row) != set(DIRECTIONS) or any(type(v) is not bool for v in row.values()):
                    raise ValueError('Unexpected jog flags')
            if type(value['z_homed']) is not bool:
                raise ValueError('Missing Z reference state')
            if any(not isinstance(value[k], str) for k in ('jog_reason', 'z_jog_reason', 'extrude_reason')):
                raise ValueError('Missing action reasons')
            return value
        except (KeyError, TypeError, ValueError, AttributeError, IndexError) as exc:
            raise HomeError('Manual-motion helper unavailable; reload Klipper after installing v0.8.0') from exc

    def read(self):
        job = self.summary()
        busy = job['phase'] in ACTIVE or bool(self.thread and self.thread.is_alive())
        try:
            value = self.native()
        except HomeError as exc:
            value = {'jog_allowed': {str(float(d)): {k: False for k in DIRECTIONS} for d in DISTANCES},
                'extrude_allowed': [False]*8, 'attached_id': None, 'position': None, 'jog_limits': None,
                'z_homed': False, 'z_jog_reason': str(exc),
                'jog_reason': str(exc), 'extrude_reason': str(exc), 'busy': False}
        reason = None
        if not self.enabled:
            reason = 'Manual movement requires the persistent managed UI'
        elif busy or value['busy']:
            reason = 'Wait for the manual move to finish'
        elif self.motion_lock.locked():
            reason = 'Wait for the current UI motion action to finish'
        if reason:
            value = {**value, 'jog_allowed': {str(float(d)): {k: False for k in DIRECTIONS} for d in DISTANCES},
                'extrude_allowed': [False]*8, 'jog_reason': reason, 'z_jog_reason': reason,
                'extrude_reason': reason}
        return {**value, 'schema': 1, 'live': True, 'busy': busy or value['busy'], 'job': job}

    def check_action(self, value):
        native = self.native()
        if native['busy']:
            raise HomeError('Wait for the current movement to finish', 409)
        if value['action'] == 'jog':
            if not native['jog_allowed'][str(float(value['distance']))][value['direction']]:
                if value['direction'].startswith('Z'):
                    raise HomeError(native['z_jog_reason'], 409)
                raise HomeError(native['jog_reason'] + '; selected step may cross a travel/dock limit', 409)
        elif not native['extrude_allowed'][value['tool_id']]:
            raise HomeError(native['extrude_reason'], 409)
        return native

    def start(self, value):
        script = validate(value)
        if not self.enabled:
            raise HomeError('Manual movement requires the persistent managed UI', 409)
        with self.lock:
            if self.job['phase'] in ACTIVE or (self.thread and self.thread.is_alive()):
                raise HomeError('A manual move is already running', 409)
            self.reserve_motion()
            try:
                self.check_action(value)
                self.job = {'id': uuid.uuid4().hex, 'phase': 'accepted', 'error': None,
                    'action': dict(value), 'script': script,
                    'started_utc': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
                    'started_monotonic': time.monotonic()}
                self.thread = threading.Thread(target=self.execute, daemon=True, name='u1x8-manual')
                try:
                    self.thread.start()
                except RuntimeError as exc:
                    self.job.update(phase='failed', error='Manual movement worker could not start')
                    raise HomeError('Worker could not start; no command was sent') from exc
            except BaseException:
                self.release_motion()
                raise
            return {'accepted': True, 'id': self.job['id']}

    def execute(self):
        try:
            action = self.job['action']
            native = self.check_action(action)
            if (action.get('direction') == 'Z-'
                    and native['position'][2] - action['distance'] < DOCK_BED_Z - 1e-6):
                if self.dock_motion is None:
                    raise HomeError('Verify both docks at UP PARK before raising the bed past Z6.', 409)
                verify_docks_up(self.dock_motion)
            with self.lock:
                self.job['phase'] = 'running'
            self.record()
            if self.request('/printer/gcode/script', {'script': self.job['script']}, timeout=90) != 'ok':
                raise HomeError('Native manual move did not acknowledge completion')
            with self.lock:
                self.job.update(phase='complete', error=None)
        except Exception as exc:
            with self.lock:
                self.job.update(phase='failed', error=str(exc)[:1200])
        finally:
            with self.lock:
                self.job['elapsed_seconds'] = round(time.monotonic() - self.job['started_monotonic'], 3)
            self.record()
            self.release_motion()


class ManualAPI:
    def __init__(self, *args, manual=None, **kwargs):
        self.manual = manual
        if manual is not None:
            manual.dock_motion = getattr(self, 'can_dock', None)
        super().__init__(*args, **kwargs)

    def do_GET(self):
        if self.path == '/api/u1x8/status':
            self.json_reply(200, {'mode': 'react', 'switch_to_stock': '/api/u1x8/stock',
                'demo': True, 'printer_controls_connected': True,
                'connected_controls': ['case_light', 'filament_metadata', 'temperatures', 'home',
                    'stock_tool_change', 'xy_jog', 'z_jog', 'stock_extrude_retract'],
                'other_printer_controls': 'demo'})
            return
        if self.path != PATH:
            return super().do_GET()
        if self.headers.get_all('Host') != ['127.0.0.1:' + str(self.server.server_port)]:
            self.json_reply(403, {'error': 'Local app request required'});return
        if self.manual is None:
            self.json_reply(503, {'error': 'Manual movement service unavailable'});return
        self.json_reply(200, self.manual.read())

    def do_POST(self):
        if self.path != PATH:
            return super().do_POST()
        origin = 'http://127.0.0.1:' + str(self.server.server_port)
        if (self.headers.get_all('Origin') != [origin]
            or self.headers.get_all('Host') != [origin.split('://', 1)[1]]
            or self.headers.get_all('X-U1X8-Action') != ['motion']):
            self.json_reply(403, {'error': 'Same-origin motion request required'});return
        try:
            lengths = self.headers.get_all('Content-Length')
            length = int(lengths[0]) if lengths and len(lengths) == 1 else -1
            if (self.headers.get('Transfer-Encoding') or self.headers.get_content_type() != 'application/json'
                or not 1 <= length <= 256):
                raise ValueError('Invalid JSON request')
            self.connection.settimeout(2)
            raw = self.rfile.read(length)
            pairs = json.loads(raw, object_pairs_hook=ObjectPairs)
            if len(raw) != length or not isinstance(pairs, ObjectPairs) or len({k for k, _ in pairs}) != len(pairs):
                raise ValueError('Duplicate or invalid JSON keys')
            value = dict(pairs)
            validate(value)
            if self.manual is None:
                raise HomeError('Manual movement service unavailable')
            self.json_reply(202, self.manual.start(value))
        except HomeError as exc:
            self.json_reply(exc.status, {'error': str(exc)})
        except (OSError, ValueError, TypeError):
            self.json_reply(400, {'error': 'Expected one preset jog/extrude/retract action; no custom commands'})
