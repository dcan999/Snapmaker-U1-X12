"""A bounded manual-filament API; the native Klipper service owns the queue."""
import json
import re
import threading
from case_led import ObjectPairs
from motion_home import Home, HomeError

PATH = '/api/u1x12/filament-workflow'
QUERY = '/printer/objects/query?webhooks=state&u1x12_filament'
TOKEN = re.compile(r'^[0-9a-f]{32}$')
BUSY = ('running',)


def validate(value):
    if not isinstance(value, dict) or value.get('action') not in ('load', 'unload', 'reprime', 'retry', 'skip', 'cancel'):
        raise HomeError('Expected a manual filament action', 400)
    action = value['action']
    if action in ('load', 'unload', 'reprime'):
        if (set(value) != {'action', 'tool_ids', 'request_id'} or not isinstance(value['tool_ids'], list)
                or not 1 <= len(value['tool_ids']) <= 12
                or any(type(i) is not int or not 0 <= i < 12 for i in value['tool_ids'])
                or len(set(value['tool_ids'])) != len(value['tool_ids'])
                or not isinstance(value['request_id'], str) or not TOKEN.fullmatch(value['request_id'])):
            raise HomeError('Expected unique physical tool IDs and a request token', 400)
        return 'UX_FILAMENT_QUEUE ACTION=%s TOOLS=%s REQUEST=%s' % (
            action.upper(), ','.join(str(i) for i in sorted(value['tool_ids'])), value['request_id'])
    keys = {'action', 'job_id'} if action == 'cancel' else {'action', 'job_id', 'request_id'}
    if (set(value) != keys or not isinstance(value['job_id'], str) or not TOKEN.fullmatch(value['job_id'])
            or (action != 'cancel' and (not isinstance(value['request_id'], str) or not TOKEN.fullmatch(value['request_id'])))):
        raise HomeError('Expected the current filament job and a request token', 400)
    if action == 'cancel':
        return None
    return 'UX_FILAMENT_CONTROL ACTION=%s JOB=%s REQUEST=%s' % (action.upper(), value['job_id'], value['request_id'])


class FilamentWorkflow(Home):
    request_label = 'manual filament operation'

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.pending_id = None
        self.last_error = None

    def native(self):
        try:
            status = self.request(QUERY)['status']
            data = status['u1x12_filament']
            if (status['webhooks']['state'] != 'ready' or data.get('version') != '0.1.2'
                    or data.get('schema') != 1 or data.get('live') is not True
                    or not isinstance(data.get('tools'), list) or len(data['tools']) != 12
                    or any(row.get('tool_id') != i or type(row.get('load_allowed')) is not bool
                           or type(row.get('unload_allowed')) is not bool
                           or row.get('load_state') not in ('loaded','unloaded','unknown') for i, row in enumerate(data['tools']))
                    or data.get('job', {}).get('phase') not in ('idle', 'running', 'failed', 'complete', 'cancelled')):
                raise ValueError('Invalid filament service snapshot')
            return data
        except (KeyError, TypeError, ValueError, AttributeError) as exc:
            raise HomeError('Manual filament service unavailable; no command was sent') from exc

    def read(self):
        try:
            data = self.native()
        except HomeError as exc:
            return {'schema': 1, 'live': False, 'busy': self.pending_id is not None,
                    'error': str(exc), 'tools': [], 'job': {'id': self.pending_id, 'phase': 'unavailable'}}
        data = dict(data)
        data['error'] = self.last_error
        running = bool(self.thread and self.thread.is_alive())
        if data['job']['phase'] in BUSY and not self.owns_motion:
            try:
                self.reserve_motion()  # Also adopt queues surviving a UI restart.
            except HomeError:
                pass
        elif data['job']['phase'] not in BUSY and not running:
            self.release_motion()
        data['busy'] = data['job']['phase'] in BUSY or running
        if not self.enabled or (self.motion_lock.locked() and not self.owns_motion):
            data['tools'] = [dict(row, load_allowed=False, unload_allowed=False, reprime_allowed=False,
                                  reason='Wait for the current printer operation',
                                  load_reason='Wait for the current printer operation',
                                  unload_reason='Wait for the current printer operation') for row in data['tools']]
        if running and data['job']['id'] != self.pending_id:
            data['job'] = {'id': self.pending_id, 'phase': 'starting', 'items': [], 'index': 0}
        return data

    def busy(self):
        return self.pending_id is not None or self.native()['job']['phase'] in BUSY + ('failed',)

    def start(self, value):
        script = validate(value)
        if not self.enabled:
            raise HomeError('Filament handling requires the persistent managed UI', 409)
        data = self.native()
        if value['action'] == 'cancel':
            if value['job_id'] != data['job']['id']:
                raise HomeError('The displayed filament job changed', 409)
            return self.request('/printer/u1x12_filament/cancel', {'job_id': value['job_id']}, timeout=5)
        with self.lock:
            if self.thread and self.thread.is_alive():
                raise HomeError('The current native filament stage is still running', 409)
            if value['action'] in ('load', 'unload', 'reprime'):
                if data['job']['id'] == value['request_id']:
                    return {'accepted': True, 'id': value['request_id']}
                if data['job']['phase'] in BUSY + ('failed',):
                    raise HomeError('Finish or cancel the existing filament queue', 409)
                for tool in value['tool_ids']:
                    row = data['tools'][tool]
                    if row.get(value['action'] + '_allowed') is not True:
                        raise HomeError('T%d: %s' % (tool + 1, row['reason']), 409)
                job_id = value['request_id']
            else:
                if value['job_id'] != data['job']['id'] or data['job']['phase'] != 'failed':
                    raise HomeError('Retry/skip is available only for the stopped head', 409)
                job_id = value['job_id']
            if not self.owns_motion:
                self.reserve_motion()
            self.pending_id, self.last_error = job_id, None
            self.thread = threading.Thread(target=self.execute, args=(script,), daemon=True, name='u1x12-manual-filament')
            try:
                self.thread.start()
            except RuntimeError:
                self.pending_id = None
                self.release_motion()
                raise HomeError('Filament worker could not start; no command was sent') from None
            return {'accepted': True, 'id': job_id}

    def execute(self, script):
        try:
            if self.request('/printer/gcode/script', {'script': script}, timeout=1800) != 'ok':
                raise HomeError('Native filament command did not return a successful response')
        except Exception as exc:
            self.last_error = str(exc)[:1000]
            # An uncertain response is never resubmitted. Native get_status is
            # authoritative after reconnect or a UI-worker restart.
        finally:
            self.pending_id = None
            self.release_motion()


class FilamentWorkflowAPI:
    def __init__(self, *args, filament_workflow=None, **kwargs):
        self.filament_workflow = filament_workflow
        super().__init__(*args, **kwargs)

    def do_GET(self):
        if self.path != PATH:
            return super().do_GET()
        if self.headers.get_all('Host') != ['127.0.0.1:' + str(self.server.server_port)]:
            self.json_reply(403, {'error': 'Local app request required'}); return
        if self.filament_workflow is None:
            self.json_reply(503, {'error': 'Filament service unavailable'}); return
        self.json_reply(200, self.filament_workflow.read())

    def do_POST(self):
        if self.path != PATH:
            return super().do_POST()
        origin = 'http://127.0.0.1:' + str(self.server.server_port)
        if (self.headers.get_all('Origin') != [origin] or self.headers.get_all('Host') != [origin.split('://')[1]]
                or self.headers.get_all('X-U1X8-Action') != ['manual-filament']):
            self.json_reply(403, {'error': 'Same-origin manual-filament request required'}); return
        try:
            lengths = self.headers.get_all('Content-Length')
            size = int(lengths[0]) if lengths and len(lengths) == 1 else -1
            if self.headers.get('Transfer-Encoding') or self.headers.get_content_type() != 'application/json' or not 1 <= size <= 2048:
                raise ValueError('Invalid request')
            self.connection.settimeout(2)
            raw = self.rfile.read(size)
            pairs = json.loads(raw, object_pairs_hook=ObjectPairs)
            if len(raw) != size or not isinstance(pairs, ObjectPairs) or len(dict(pairs)) != len(pairs):
                raise ValueError('Duplicate request fields')
            value = dict(pairs)
            validate(value)
            if self.filament_workflow is None:
                raise HomeError('Manual filament service unavailable')
            self.json_reply(202, self.filament_workflow.start(value))
        except HomeError as exc:
            self.json_reply(exc.status, {'error': str(exc)})
        except (OSError, ValueError, TypeError):
            self.json_reply(400, {'error': 'Expected a fixed manual filament action and tool IDs'})
