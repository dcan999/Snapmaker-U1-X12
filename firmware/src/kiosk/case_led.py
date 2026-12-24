"""Same-origin API for the verified U1 white cavity LED only."""
import json
import math
import threading
import time
import urllib.error
import urllib.request

PATH = '/api/u1x8/case-light'
OBJECT = 'led cavity_led'
QUERY = '/printer/objects/query?led%20cavity_led=color_data&webhooks=state'
BASE = 'http://127.0.0.1:7125'


class LightError(RuntimeError):
    pass


class ObjectPairs(list):
    pass


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class CaseLight:
    def __init__(self):
        self.lock = threading.Lock()
        self.http = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())

    def request(self, path, body=None):
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(BASE + path, data=data,
            headers={'Content-Type': 'application/json'} if data is not None else {})
        try:
            with self.http.open(request, timeout=2) as response:
                raw = response.read(65537)
            if len(raw) > 65536:
                raise ValueError('oversized response')
            value = json.loads(raw)
            if not isinstance(value, dict) or 'result' not in value or 'error' in value:
                raise ValueError('unsuccessful response')
            return value['result']
        except (OSError, ValueError, urllib.error.URLError) as exc:
            raise LightError('Case light unavailable: Moonraker request failed') from exc

    def read_unlocked(self):
        try:
            status = self.request(QUERY)['status']
            if status['webhooks']['state'] != 'ready':
                raise LightError('Case light unavailable: Klipper is not ready')
            colors = status[OBJECT]['color_data']
            if not isinstance(colors, list) or len(colors) != 1 or len(colors[0]) != 4:
                raise ValueError('unexpected LED data')
            values = colors[0]
            if any(type(v) not in (int, float) or not 0 <= v <= 1 or not math.isfinite(v) for v in values):
                raise ValueError('invalid LED values')
            brightness = float(values[3])
            return {'live': True, 'object': OBJECT, 'on': brightness > 0, 'brightness': brightness}
        except (KeyError, TypeError, ValueError) as exc:
            raise LightError('Case light unavailable: unexpected cavity_led status') from exc

    def read(self):
        with self.lock:
            return self.read_unlocked()

    def set(self, on):
        if type(on) is not bool:
            raise ValueError('on must be a boolean')
        with self.lock:
            self.read_unlocked()  # Require a real, ready LED before issuing a command.
            result = self.request('/printer/gcode/script',
                {'script': 'SET_LED LED=cavity_led WHITE=' + ('1' if on else '0') + ' SYNC=0'})
            if result != 'ok':
                raise LightError('Case light command was not accepted')
            for attempt in range(3):
                state = self.read_unlocked()
                if abs(state['brightness'] - int(on)) < 0.000001:
                    return state
                if attempt < 2:
                    time.sleep(0.1)
            raise LightError('Case light state did not confirm the requested change')


class CaseLightAPI:
    def __init__(self, *args, case_light=None, **kwargs):
        self.case_light = case_light
        super().__init__(*args, **kwargs)

    def do_GET(self):
        if self.path == PATH:
            if self.headers.get('Host') != '127.0.0.1:' + str(self.server.server_port):
                self.json_reply(403, {'error': 'Local app request required'})
                return
            self.light_reply()
            return
        if self.path == '/api/u1x8/status':
            self.json_reply(200, {'mode': 'react', 'switch_to_stock': '/api/u1x8/stock',
                'demo': True, 'printer_controls_connected': True,
                'connected_controls': ['case_light'], 'other_printer_controls': 'demo'})
            return
        super().do_GET()

    def light_reply(self, on=None):
        if self.case_light is None:
            self.json_reply(503, {'error': 'Case light service unavailable'})
            return
        try:
            value = self.case_light.read() if on is None else self.case_light.set(on)
            self.json_reply(200, value)
        except LightError as exc:
            self.json_reply(503, {'error': str(exc)})

    def do_POST(self):
        if self.path != PATH:
            super().do_POST()
            return
        origin = 'http://127.0.0.1:' + str(self.server.server_port)
        if (self.headers.get_all('Origin') != [origin]
            or self.headers.get_all('Host') != [origin.split('://', 1)[1]]
            or self.headers.get_all('X-U1X8-Action') != ['case-light']):
            self.json_reply(403, {'error': 'Same-origin case-light request required'})
            return
        if self.headers.get('Transfer-Encoding') or self.headers.get_content_type() != 'application/json':
            self.json_reply(400, {'error': 'A JSON request body is required'})
            return
        try:
            lengths = self.headers.get_all('Content-Length')
            length = int(lengths[0]) if lengths and len(lengths) == 1 else -1
        except ValueError:
            length = -1
        if not 1 <= length <= 256:
            self.json_reply(413, {'error': 'Unexpected request body size'})
            return
        try:
            self.connection.settimeout(2)
            raw = self.rfile.read(length)
            if len(raw) != length:
                raise ValueError('incomplete body')
            # Preserve pairs to reject duplicate fields, not just unknown keys.
            pairs = json.loads(raw, object_pairs_hook=ObjectPairs)
            if not isinstance(pairs, ObjectPairs) or len(pairs) != 1 or pairs[0][0] != 'on' or type(pairs[0][1]) is not bool:
                raise ValueError('expected one boolean')
            on = pairs[0][1]
        except (OSError, ValueError, IndexError, TypeError):
            self.json_reply(400, {'error': 'Expected exactly {"on": true} or {"on": false}'})
            return
        self.light_reply(on)
