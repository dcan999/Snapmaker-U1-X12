"""Live print status and explicit native Moonraker print actions."""
import hashlib
import json
import math
from pathlib import PurePosixPath
import re
import threading
import time
import urllib.parse
import urllib.request
import uuid

from case_led import ObjectPairs
import motion_home
from motion_home import Home, HomeError, ACTIVE

PATH = '/api/u1x8/job'
QUERY = ('/printer/objects/query?webhooks=state,state_message&print_stats&virtual_sdcard'
         '&pause_resume=is_paused&display_status&gcode_move=speed_factor'
         '&machine_state_manager=main_state,action_code')
STATES = {'standby', 'printing', 'paused', 'complete', 'cancelled', 'error'}
ACTIONS = {'pause': '/printer/print/pause', 'resume': '/printer/print/resume', 'cancel': '/printer/print/cancel'}


def numeric(value):
    return type(value) in (int, float) and math.isfinite(value)


def count(value):
    return value if type(value) is int and value >= 0 else None


def validated(value):
    if (not isinstance(value, dict) or set(value) != {'action', 'job_token'}
        or value.get('action') not in ACTIONS or not isinstance(value.get('job_token'), str)
        or re.fullmatch('[a-f0-9]{32}', value['job_token']) is None):
        raise HomeError('Expected a print action and the displayed job token', 400)
    return value


def allowed(status):
    p = status['print_stats']; machine = status['machine_state_manager']
    ready = status['webhooks']['state'] == 'ready'
    printing = p['state'] == 'printing' and status['pause_resume']['is_paused'] is False
    paused = p['state'] == 'paused' and status['pause_resume']['is_paused'] is True
    active = ready and machine['main_state'] == 1 and bool(p['filename'])
    return {'pause': active and machine['action_code'] == 0 and printing,
            'resume': active and machine['action_code'] == 0 and paused,
            'cancel': active and p['state'] in ('printing', 'paused')}


class PrintJob(Home):
    request_label = 'print action'

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.data_lock = threading.RLock()
        self.identity = None
        self.metadata_cache = {}
        self.thumbnail_cache = {}

    def native(self):
        value = self.request(QUERY)
        try:
            s = value['status']; p = s['print_stats']; m = s['machine_state_manager']
            if (p['state'] not in STATES or not isinstance(p['filename'], str)
                or not numeric(p['total_duration']) or p['total_duration'] < 0
                or not numeric(p['print_duration']) or p['print_duration'] < 0
                or type(s['pause_resume']['is_paused']) is not bool
                or type(s['virtual_sdcard']['is_active']) is not bool
                or type(m['main_state']) is not int or type(m['action_code']) is not int
                or not isinstance(s['webhooks']['state'], str) or not numeric(value['eventtime'])):
                raise ValueError('Unrecognized print status')
            # The native total_duration is measured from this job's monotonic
            # start, including its pauses. Detect a new run of the same file.
            active = p['state'] in ('printing', 'paused')
            anchor = value['eventtime'] - p['total_duration']
            with self.data_lock:
                prev = self.identity
                if (prev is None or p['filename'] != prev['filename']
                    or (active and (not prev['active'] or abs(anchor-prev['anchor']) > .75))):
                    self.identity = {'filename': p['filename'], 'anchor': anchor,
                                     'active': active, 'token': uuid.uuid4().hex}
                else:
                    self.identity['active'] = active
                token = self.identity['token']
            return s, token
        except (KeyError, TypeError, ValueError) as exc:
            raise HomeError('Live print status is incomplete; no print action was sent') from exc

    def metadata(self, filename):
        if not filename:
            return {}
        with self.data_lock:
            cached = self.metadata_cache.get(filename)
            if cached and time.monotonic()-cached[0] < 30:
                return cached[1]
            try:
                meta = self.request('/server/files/metadata?' + urllib.parse.urlencode({'filename': filename}))
                if not isinstance(meta, dict) or meta.get('filename') != filename:
                    raise HomeError('Unrecognized file metadata')
            except HomeError:
                meta = {}
            self.metadata_cache = {filename: (time.monotonic(), meta)}
            return meta

    def image_url(self, filename, meta):
        options = [v for v in (meta.get('thumbnails') or []) if isinstance(v, dict)
                   and numeric(v.get('width')) and numeric(v.get('height'))
                   and isinstance(v.get('relative_path'), str)]
        if not options:
            return None
        image = max(options, key=lambda v: min(v['width'], 512)*min(v['height'], 512))
        parent = PurePosixPath(filename).parent
        relative = PurePosixPath(image['relative_path'])
        path = parent / relative
        if (path.is_absolute() or '..' in path.parts or '\\' in str(path)
            or not str(path).lower().endswith(('.png', '.jpg', '.jpeg'))):
            return None
        key = hashlib.sha256((str(path)+':'+str(meta.get('modified'))).encode()).hexdigest()
        with self.data_lock:
            old = self.thumbnail_cache.get(key)
            self.thumbnail_cache = {key: old or {'path': str(path), 'bytes': None, 'mime': None}}
        return PATH + '/thumbnail?key=' + key

    def thumbnail(self, key):
        if not re.fullmatch('[a-f0-9]{64}', key or ''):
            raise HomeError('Unknown thumbnail', 404)
        with self.data_lock:
            item = self.thumbnail_cache.get(key)
            if item is None:
                raise HomeError('Thumbnail no longer belongs to the displayed job', 404)
            if item['bytes'] is not None:
                return item['bytes'], item['mime']
            url = motion_home.BASE + '/server/files/gcodes/' + urllib.parse.quote(item['path'], safe='/')
            try:
                with self.http.open(urllib.request.Request(url, method='GET'), timeout=5) as response:
                    data = response.read(2*1024*1024+1)
                mime = 'image/png' if data.startswith(b'\x89PNG\r\n\x1a\n') else 'image/jpeg' if data.startswith(b'\xff\xd8\xff') else None
                if not mime or len(data) > 2*1024*1024:
                    raise ValueError('Invalid thumbnail')
                item.update(bytes=data, mime=mime)
                return data, mime
            except (OSError, ValueError) as exc:
                raise HomeError('File preview unavailable', 404) from exc

    def read(self):
        operation = self.summary()
        busy = operation['phase'] in ACTIVE or bool(self.thread and self.thread.is_alive())
        try:
            s, token = self.native(); p = s['print_stats']; meta = self.metadata(p['filename'])
            connected = s['webhooks']['state'] == 'ready'
            state = p['state']; m = s['machine_state_manager']
            progress = s.get('display_status', {}).get('progress')
            if not numeric(progress):
                progress = s['virtual_sdcard'].get('progress')
            progress = min(1., max(0., progress)) if numeric(progress) and p['filename'] else None
            if state == 'complete' and p['filename']:
                progress = 1.
            info = p.get('info') or {}
            total = count(info.get('total_layer')) or count(meta.get('layer_count'))
            layer = count(info.get('current_layer'))
            factor = s.get('gcode_move', {}).get('speed_factor')
            remaining = None
            estimate = meta.get('estimated_time')
            if numeric(estimate) and estimate > 0 and state in ('printing', 'paused'):
                remaining = max(0., estimate-p['print_duration'])
            elif state == 'complete':
                remaining = 0.
            actions = allowed(s)
            if busy or not self.enabled or self.motion_lock.locked():
                actions = dict.fromkeys(ACTIONS, False)
            labels = {'standby':'Idle', 'printing':'Printing', 'paused':'Paused',
                      'complete':'Complete', 'cancelled':'Cancelled', 'error':'Error'}
            label = labels[state] if connected else 'Offline'
            if connected and m['main_state'] not in (0, 1) and state == 'standby':
                label = 'Busy'
            if busy:
                label = {'pause':'Pausing', 'resume':'Resuming', 'cancel':'Cancelling'}.get(operation.get('action'), label)
            return {'schema':1, 'live':True, 'connected':connected, 'state':state, 'label':label,
                    'job_token':token, 'filename':p['filename'], 'progress':progress,
                    'elapsed':p['total_duration'] if p['filename'] else None,
                    'remaining':remaining, 'remaining_source':'slicer' if remaining is not None else None,
                    'speed_percent':factor*100 if numeric(factor) and factor > 0 else None,
                    'current_layer':layer, 'total_layer':total,
                    'thumbnail':self.image_url(p['filename'], meta) if p['filename'] else None,
                    'message':str(p.get('message') or s.get('display_status', {}).get('message') or '')[:500],
                    'busy':busy, 'actions':actions, 'operation':operation}
        except HomeError as exc:
            return {'schema':1, 'live':False, 'connected':False, 'state':'unavailable',
                    'label':'Unavailable', 'job_token':None, 'filename':'', 'progress':None,
                    'elapsed':None, 'remaining':None, 'remaining_source':None, 'speed_percent':None,
                    'current_layer':None, 'total_layer':None, 'thumbnail':None, 'message':str(exc),
                    'busy':busy, 'actions':dict.fromkeys(ACTIONS, False), 'operation':operation}

    def check_action(self, value):
        s, token = self.native()
        if token != value['job_token']:
            raise HomeError('The displayed print has changed; review the current job', 409)
        if not allowed(s)[value['action']]:
            raise HomeError('Print action is unavailable in the current native printer state', 409)

    def start(self, value):
        validated(value)
        if not self.enabled:
            raise HomeError('Print controls require the managed UI', 409)
        with self.lock:
            if self.job['phase'] in ACTIVE or (self.thread and self.thread.is_alive()):
                raise HomeError('A print action is already running', 409)
            self.reserve_motion()
            try:
                self.check_action(value)
                self.job = {'id':uuid.uuid4().hex, 'phase':'accepted', 'error':None,
                            **value, 'started_monotonic':time.monotonic()}
                self.thread = threading.Thread(target=self.execute, daemon=True, name='u1x8-print-action')
                self.thread.start()
            except BaseException:
                self.release_motion(); raise
            return {'accepted':True, 'id':self.job['id']}

    def execute(self):
        try:
            self.check_action({'action':self.job['action'], 'job_token':self.job['job_token']})
            with self.lock:
                self.job['phase'] = 'running'
            self.record()
            reply = self.request(ACTIONS[self.job['action']], {}, timeout=600)
            # The installed Klipper webhook's default success payload is {};
            # some Moonraker versions normalize it to the string "ok".
            if reply != 'ok' and reply != {}:
                raise HomeError('Native print action was not acknowledged')
            deadline = time.monotonic()+6
            while True:
                s, token = self.native(); state = s['print_stats']['state']
                success = ((self.job['action']=='pause' and state=='paused' and s['pause_resume']['is_paused'])
                           or (self.job['action']=='resume' and state=='printing' and not s['pause_resume']['is_paused'])
                           or (self.job['action']=='cancel' and state in ('cancelled','standby','complete')))
                if token != self.job['job_token'] and state in ('printing','paused'):
                    raise HomeError('A different print is now active; no further command was sent')
                if success:
                    break
                if time.monotonic() >= deadline:
                    raise HomeError('Native request returned without the requested print state; check the printer message')
                time.sleep(.3)
            with self.lock:
                self.job.update(phase='complete', error=None)
        except Exception as exc:
            with self.lock:
                self.job.update(phase='failed', error=str(exc)[:1000])
        finally:
            self.record(); self.release_motion()


class PrintAPI:
    def __init__(self, *args, print_job=None, **kwargs):
        self.print_job = print_job
        super().__init__(*args, **kwargs)

    def do_GET(self):
        if self.path == '/api/u1x8/status':
            self.json_reply(200, {'mode':'react', 'demo':True, 'printer_controls_connected':True,
                'connected_controls':['case_light','filament_metadata','temperatures','home','stock_tool_change',
                    'xy_jog','stock_extrude_retract','nozzle_targets','print_status','print_pause_resume_cancel'],
                'other_printer_controls':'demo', 'switch_to_stock':'/api/u1x8/stock'})
            return
        parsed = urllib.parse.urlsplit(self.path)
        if parsed.path not in (PATH, PATH+'/thumbnail'):
            return super().do_GET()
        if self.headers.get_all('Host') != ['127.0.0.1:'+str(self.server.server_port)]:
            self.json_reply(403, {'error':'Local app request required'}); return
        if self.print_job is None:
            self.json_reply(503, {'error':'Print service unavailable'}); return
        if parsed.path == PATH:
            self.json_reply(200, self.print_job.read()); return
        try:
            args = urllib.parse.parse_qs(parsed.query)
            if set(args) != {'key'} or len(args['key']) != 1:
                raise HomeError('Unknown thumbnail', 404)
            data, mime = self.print_job.thumbnail(args['key'][0])
            self.send_response(200); self.send_header('Content-Type', mime)
            self.send_header('Content-Length', str(len(data)))
            self.send_header('Cache-Control', 'private, max-age=30')
            self.end_headers(); self.wfile.write(data)
        except HomeError as exc:
            self.json_reply(exc.status, {'error':str(exc)})

    def do_POST(self):
        if self.path != PATH:
            return super().do_POST()
        origin = 'http://127.0.0.1:'+str(self.server.server_port)
        if (self.headers.get_all('Origin') != [origin]
            or self.headers.get_all('Host') != [origin.split('://', 1)[1]]
            or self.headers.get_all('X-U1X8-Action') != ['print-action']):
            self.json_reply(403, {'error':'Same-origin print action required'}); return
        try:
            lengths = self.headers.get_all('Content-Length')
            length = int(lengths[0]) if lengths and len(lengths)==1 else -1
            if self.headers.get('Transfer-Encoding') or self.headers.get_content_type()!='application/json' or not 1<=length<=150:
                raise ValueError('Invalid JSON request')
            self.connection.settimeout(2)
            raw = self.rfile.read(length); pairs = json.loads(raw, object_pairs_hook=ObjectPairs)
            if len(raw)!=length or not isinstance(pairs, ObjectPairs) or len({k for k,v in pairs})!=len(pairs):
                raise ValueError('Duplicate/invalid fields')
            value = dict(pairs); validated(value)
            if self.print_job is None:
                raise HomeError('Print service unavailable')
            self.json_reply(202, self.print_job.start(value))
        except HomeError as exc:
            self.json_reply(exc.status, {'error':str(exc)})
        except (OSError, ValueError, TypeError):
            self.json_reply(400, {'error':'Expected exactly a print action and current job token'})
