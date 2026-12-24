"""Loopback kiosk bridge for the optional Klipper dock-power monitor."""
import json
from urllib.request import ProxyHandler, Request, build_opener

from case_led import NoRedirect
from switch_control import ACTION_HEADER

PATH = '/api/u1x12/power'
RESET_PATH = PATH + '/reset-peaks'
QUERY = '/printer/objects/query?webhooks=state&u1x12_dpm'
RESET_COMMAND = '/printer/gcode/script'
MOONRAKER = 'http://127.0.0.1:7125'
HTTP = build_opener(ProxyHandler({}), NoRedirect())


def request(path, body=None):
    data = json.dumps(body).encode() if body is not None else None
    headers = {'Content-Type': 'application/json'} if data is not None else {}
    req = Request(MOONRAKER + path, data=data, headers=headers)
    with HTTP.open(req, timeout=.65 if data is None else 2.) as response:
        raw = response.read(8193)
    if len(raw) > 8192:
        raise ValueError('Oversized power response')
    result = json.loads(raw)
    if not isinstance(result, dict) or 'error' in result:
        raise ValueError('Power request failed')
    return result['result']


def read_power():
    try:
        status = request(QUERY)['status']
        if status['webhooks']['state'] != 'ready':
            return {'revision': 1, 'state': 'unavailable', 'reason': 'Klipper is not ready'}
        snapshot = status.get('u1x12_dpm')
        if not snapshot:
            return {'revision': 1, 'state': 'disabled', 'reason': 'DPM is not configured'}
        if snapshot.get('revision') == 1 and snapshot.get('state') in ('live', 'partial', 'unavailable', 'disabled'):
            return snapshot
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        pass
    return {'revision': 1, 'state': 'unavailable', 'reason': 'Power status unavailable'}


class DpmPowerAPI:
    def power_authorized(self):
        host = '127.0.0.1:' + str(self.server.server_port)
        return (self.headers.get_all('Host') == [host]
                and self.headers.get_all(ACTION_HEADER) == ['dock-power']
                and self.control is not None and self.control.managed)

    def do_GET(self):
        if self.path != PATH:
            return super().do_GET()
        if not self.power_authorized():
            return self.json_reply(403, {'error': 'Open the managed touchscreen.'})
        return self.json_reply(200, read_power())

    def do_POST(self):
        if self.path != RESET_PATH:
            return super().do_POST()
        origin = 'http://127.0.0.1:' + str(self.server.server_port)
        if not self.power_authorized() or self.headers.get_all('Origin') != [origin]:
            return self.json_reply(403, {'error': 'Same-origin touchscreen request required.'})
        if self.headers.get('Transfer-Encoding') or self.headers.get_all('Content-Length') not in (None, ['0']):
            return self.json_reply(400, {'error': 'Unexpected request body.'})
        if read_power()['state'] not in ('live', 'partial'):
            return self.json_reply(409, {'error': 'Power acquisition is unavailable.'})
        try:
            if request(RESET_COMMAND, {'script': 'DPM_RESET_PEAKS'}) != 'ok':
                raise ValueError('Unexpected command response')
        except (OSError, ValueError, KeyError):
            return self.json_reply(503, {'error': 'Peak reset not confirmed.'})
        return self.json_reply(200, {'reset': True})
