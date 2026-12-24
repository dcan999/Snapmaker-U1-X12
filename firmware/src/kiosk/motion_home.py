"""One fixed, manually requested native U1 home action. No jog/tool/heater API."""
import json
import os
from pathlib import Path
import tempfile
import threading
import time
import urllib.error
import urllib.request
import uuid
from case_led import NoRedirect, ObjectPairs

PATH = '/api/u1x8/home'
BASE = 'http://127.0.0.1:7125'
# G28 uses Klipper's traditional parser. KEY=VALUE status parameters are not
# supported here; use plain G28 so Snapmaker's native override selects XYZ.
SCRIPT = 'G28'
QUERY = ('/printer/objects/query?webhooks=state&print_stats=state'
         '&pause_resume=is_paused&virtual_sdcard=is_active'
         '&machine_state_manager=main_state,action_code'
         '&idle_timeout=state&toolhead=extruder,homed_axes')
IDLE = {'standby', 'complete', 'cancelled', 'error'}
ACTIVE = {'accepted', 'running'}


class HomeError(RuntimeError):
    def __init__(self, message, status=503):
        super().__init__(message)
        self.status = status


def eligibility(status):
    """UI readiness checks; shared physical dock interlocks belong in G28."""
    try:
        if status['webhooks']['state'] != 'ready':
            return False, 'Klipper is not ready'
        if status['print_stats']['state'] not in IDLE or status['pause_resume']['is_paused'] is not False or status['virtual_sdcard']['is_active'] is not False:
            return False, 'Home is locked during printing or a paused job'
        state = status['machine_state_manager']
        if type(state['main_state']) is not int or type(state['action_code']) is not int:
            raise ValueError('Unexpected native machine state')
        if state['main_state'] != 0 or state['action_code'] != 0:
            return False, 'Wait for the current printer operation to finish'
        if status['idle_timeout']['state'] not in ('Ready', 'Idle'):
            return False, 'Wait for printer movement to finish'
        if status['toolhead']['extruder'] not in ('extruder', 'extruder1', 'extruder2', 'extruder3'):
            return False, 'Select a stock tool before using native XYZ Home; auxiliary homing is not integrated yet'
        axes = status['toolhead']['homed_axes']
        if not isinstance(axes, str) or set(axes) - set('xyz'):
            raise ValueError('Unexpected homed axes')
        return True, 'Home all axes using the native U1 routine'
    except (KeyError, TypeError, ValueError) as exc:
        raise HomeError('Home unavailable: incomplete or unrecognized printer status') from exc


class Home:
    request_label = 'Home'

    def __init__(self, enabled=True, report_path=None, motion_lock=None):
        self.enabled = enabled
        self.report_path = Path(report_path) if report_path is not None else None
        self.http = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
        self.lock = threading.Lock()
        self.job = {'id': None, 'phase': 'idle', 'error': None}
        self.thread = None
        self.motion_lock = motion_lock if motion_lock is not None else threading.Lock()
        self.owns_motion = False

    def reserve_motion(self):
        if not self.motion_lock.acquire(blocking=False):
            raise HomeError('Another UI motion action is running; wait for it to finish', 409)
        self.owns_motion = True

    def release_motion(self):
        if self.owns_motion:
            self.owns_motion = False
            self.motion_lock.release()

    def request(self, path, body=None, timeout=3):
        raw = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(BASE + path, data=raw,
            headers={'Content-Type': 'application/json'} if raw is not None else {})
        try:
            with self.http.open(request, timeout=timeout) as response:
                data = response.read(262145)
            if len(data) > 262144:
                raise ValueError('Oversized response')
            value = json.loads(data)
            if not isinstance(value, dict) or 'result' not in value or 'error' in value:
                raise ValueError('Unsuccessful response')
            return value['result']
        except urllib.error.HTTPError as exc:
            try:
                value = json.loads(exc.read(16384))
                detail = value.get('error', {}).get('message', '')
            except (ValueError, AttributeError):
                detail = ''
            raise HomeError(('Native '+self.request_label+' rejected: ' + detail[:1000]) if detail else 'Native '+self.request_label+' request was rejected') from exc
        except (OSError, ValueError, urllib.error.URLError) as exc:
            raise HomeError(self.request_label+' response unavailable; no command is retried automatically') from exc

    def native(self):
        value = self.request(QUERY)
        try:
            status = value['status']
            if not isinstance(status, dict):
                raise ValueError('Expected status')
            eligibility(status)  # Validate before exposing a ready action.
            return status
        except (KeyError, TypeError, ValueError) as exc:
            raise HomeError('Home unavailable: unexpected printer response') from exc

    def summary(self):
        with self.lock:
            return dict(self.job)

    def read(self):
        with self.lock:
            job = dict(self.job)
        try:
            status = self.native()
            allowed, reason = eligibility(status)
            axes = status['toolhead']['homed_axes']
            ready = status['webhooks']['state'] == 'ready'
        except HomeError as exc:
            allowed, reason, axes, ready = False, str(exc), None, False
        busy = job['phase'] in ACTIVE or bool(self.thread and self.thread.is_alive())
        if not self.enabled:
            allowed, reason = False, 'Home is available only in the persistent managed UI'
        if busy:
            allowed, reason = False, 'Homing XYZ; wait for the native routine to finish'
        elif self.motion_lock.locked() and not self.owns_motion:
            allowed, reason = False, 'Wait for the current UI motion action to finish'
        return {'schema': 1, 'live': True, 'allowed': allowed, 'busy': busy,
            'reason': reason, 'homed_axes': axes, 'printer_ready': ready, 'job': job}

    def record(self):
        if self.report_path is None:
            return
        value = self.summary()
        path = self.report_path
        temporary = None
        try:
            path.parent.mkdir(exist_ok=True)
            fd, temporary = tempfile.mkstemp(prefix='.home-', dir=path.parent)
            with os.fdopen(fd, 'w') as stream:
                os.fchmod(stream.fileno(), 0o600)
                json.dump(value, stream, indent=2)
                stream.write('\n')
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, path)
        except OSError:
            pass  # Diagnostics must not submit/repeat/alter a motion command.
        finally:
            if temporary and os.path.exists(temporary):
                os.unlink(temporary)

    def start(self):
        if not self.enabled:
            raise HomeError('Home requires the persistent managed UI', 409)
        with self.lock:
            if self.job['phase'] in ACTIVE or (self.thread and self.thread.is_alive()):
                raise HomeError('Home is already running', 409)
            self.reserve_motion()
            try:
                allowed, reason = eligibility(self.native())
                if not allowed:
                    raise HomeError(reason, 409)
                self.job = {'id': uuid.uuid4().hex, 'phase': 'accepted', 'error': None,
                    'script': SCRIPT, 'started_utc': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
                    'started_monotonic': time.monotonic()}
                self.thread = threading.Thread(target=self.execute, daemon=True, name='u1x8-home')
                try:self.thread.start()
                except RuntimeError as exc:
                    self.job.update(phase='failed', error='Home worker could not start')
                    raise HomeError('Home worker could not start; no command was sent') from exc
            except BaseException:
                self.release_motion()
                raise
            return {'accepted': True, 'id': self.job['id']}

    def execute(self):
        try:
            # Recheck immediately before dispatch in case printing started
            # between the user's click and this worker being scheduled.
            allowed, reason = eligibility(self.native())
            if not allowed:
                raise HomeError(reason, 409)
            with self.lock:
                self.job['phase'] = 'running'
            self.record()
            result = self.request('/printer/gcode/script', {'script': SCRIPT}, timeout=300)
            if result != 'ok':
                raise HomeError('Native Home did not return successful completion')
            status = self.native()
            if status['webhooks']['state'] != 'ready' or set(status['toolhead']['homed_axes']) != set('xyz'):
                raise HomeError('Native Home returned, but XYZ homing was not confirmed')
            with self.lock:
                self.job.update(phase='complete', error=None, homed_axes=status['toolhead']['homed_axes'])
        except Exception as exc:
            with self.lock:
                self.job.update(phase='failed', error=str(exc)[:1200])
        finally:
            with self.lock:
                self.job['elapsed_seconds'] = round(time.monotonic() - self.job['started_monotonic'], 3)
            self.record()
            self.release_motion()


class HomeAPI:
    def __init__(self, *args, home=None, **kwargs):
        self.home = home
        super().__init__(*args, **kwargs)

    def do_GET(self):
        if self.path == '/api/u1x8/status':
            self.json_reply(200, {'mode': 'react', 'switch_to_stock': '/api/u1x8/stock',
                'demo': True, 'printer_controls_connected': True,
                'connected_controls': ['case_light', 'filament_metadata', 'temperatures', 'home', 'stock_tool_change'],
                'other_printer_controls': 'demo'})
            return
        if self.path != PATH:
            return super().do_GET()
        expected = '127.0.0.1:' + str(self.server.server_port)
        if self.headers.get_all('Host') != [expected]:
            self.json_reply(403, {'error': 'Local app request required'})
            return
        try:
            if self.home is None:
                raise HomeError('Home service unavailable')
            self.json_reply(200, self.home.read())
        except HomeError as exc:
            self.json_reply(exc.status, {'error': str(exc)})

    def do_POST(self):
        if self.path != PATH:
            return super().do_POST()
        origin = 'http://127.0.0.1:' + str(self.server.server_port)
        if (self.headers.get_all('Origin') != [origin]
            or self.headers.get_all('Host') != [origin.split('://', 1)[1]]
            or self.headers.get_all('X-U1X8-Action') != ['home']):
            self.json_reply(403, {'error': 'Same-origin Home request required'})
            return
        if self.headers.get('Transfer-Encoding') or self.headers.get_content_type() != 'application/json':
            self.json_reply(400, {'error': 'A JSON Home request is required'})
            return
        try:
            lengths = self.headers.get_all('Content-Length')
            length = int(lengths[0]) if lengths and len(lengths) == 1 else -1
            if not 1 <= length <= 128:
                raise ValueError('Unexpected body size')
            self.connection.settimeout(2)
            raw = self.rfile.read(length)
            pairs = json.loads(raw, object_pairs_hook=ObjectPairs)
            if len(raw) != length or not isinstance(pairs, ObjectPairs) or pairs != [('action', 'home')]:
                raise ValueError('Expected only the fixed Home action')
        except (OSError, ValueError, TypeError):
            self.json_reply(400, {'error': 'Expected exactly {"action":"home"}; custom commands and parameters are not accepted'})
            return
        try:
            if self.home is None:
                raise HomeError('Home service unavailable')
            self.json_reply(202, self.home.start())
        except HomeError as exc:
            self.json_reply(exc.status, {'error': str(exc)})
