"""Native stock pickup/parking and explicitly armed auxiliary dry runs."""
import json
import math
import threading
import time
import uuid
from case_led import ObjectPairs
from motion_home import Home, HomeError, eligibility, ACTIVE, QUERY as HOME_QUERY

PATH = '/api/u1x8/tools'
NAMES = ('extruder', 'extruder1', 'extruder2', 'extruder3')
COMMANDS = {action: tuple(prefix + name.upper() for name in NAMES)
            for action, prefix in (('attach', 'PICK_'), ('detach', 'PARK_'))}
BENCH_ACTIONS = ('prepare', 'disarm')
PREPARE_SCRIPT = 'UX_ADOCK_GUARD_PREPARE FRONT_CLEAR=1\nUX_ADOCK_BENCH ARM=1 CLEARANCE=1'
DISARM_SCRIPT = 'UX_ADOCK_BENCH ARM=0'
FIELDS = 'state,park_pin,active_pin,grab_valid_pin,real_extruder_stats,activating_move'
QUERY = HOME_QUERY + ''.join('&'+name+'='+FIELDS for name in NAMES) + '&u1x8_adock_preview'


def physical_state(status):
    """Require matching native state, raw pins, aggregate state and logical tool."""
    active = []
    for tool_id, name in enumerate(NAMES):
        value = status[name]
        pins = tuple(value[key] for key in ('park_pin','active_pin','grab_valid_pin'))
        if any(type(pin) is not bool for pin in pins) or type(value['activating_move']) is not bool:
            raise HomeError('Tool status unavailable: missing native sensor values')
        if value['activating_move']:
            raise HomeError('Wait for native tool movement to finish', 409)
        if value['state'] == 'ACTIVATE' and pins == (False, True, True):
            active.append(tool_id)
        elif value['state'] != 'PARKED' or pins != (True, False, False):
            raise HomeError('Tool status unknown or inconsistent; inspect the dock and carriage')
    if len(active) > 1:
        raise HomeError('Multiple toolheads report attached; inspect the printer')
    attached = active[0] if active else None
    logical = status['toolhead']['extruder']
    expected = [NAMES[attached], 0] if attached is not None else [logical, 1]
    if logical not in NAMES or (attached is not None and logical != NAMES[attached]):
        raise HomeError('Physical and selected native tool disagree; inspect the printer')
    for name in NAMES:
        summary=status[name]['real_extruder_stats']
        if not isinstance(summary,list) or len(summary)!=2 or type(summary[1]) is not int or summary!=expected:
            raise HomeError('Native tool summaries disagree; wait or inspect the printer')
    return attached


class Tools(Home):
    request_label = 'tool change'

    @staticmethod
    def fixed_slow_test(bench):
        if bench.get('fixture_mode') != 'fixed_down':
            return False
        if bench.get('motion_mode') == 'slow_test':
            return bench.get('test_speed_mm_s') == 5.0 and bench.get('test_accel_mm_s2') == 100.0
        values = [bench.get(key) for key in ('test_speed_scale','test_clear_y','test_dock_y')]
        if not (bench.get('motion_mode') == 'stock_scaled'
                and all(type(value) in (int,float) and math.isfinite(value) for value in values)
                and 0 < values[0] <= 1 and 0 <= values[1] < values[2]):
            return False
        if bench.get('test_profile_version') == 1:
            return bench.get('test_accel_mm_s2') == 100.0
        accel = bench.get('test_accel_mm_s2')
        return (bench.get('test_profile_version') == 2 and type(bench.get('test_queued')) is bool
                and ((bench.get('test_accel_mode') == 'stock' and accel is None)
                     or (bench.get('test_accel_mode') == 'capped' and type(accel) in (int,float)
                         and math.isfinite(accel) and accel > 0)))

    def native(self):
        try:
            status = self.request(QUERY)['status']
            eligibility(status)
            return status
        except (KeyError, TypeError, ValueError) as exc:
            raise HomeError('Tool status unavailable: incomplete printer response') from exc

    def inspect(self, status):
        try:
            attached = physical_state(status)
            bench = status.get('u1x8_adock_preview', {})
            if not isinstance(bench, dict):
                raise ValueError('Unexpected bench status')
            armed = bench.get('bench_version') == 2 and bench.get('armed') is True
            simulated = bench.get('simulated_tool') if armed else None
            if simulated is not None and (type(simulated) is not int or not 4 <= simulated < 8 or attached is not None):
                raise HomeError('Real and simulated tool states disagree; disarm the raised-dock bench')
            return attached, simulated, armed
        except (KeyError, TypeError, ValueError) as exc:
            raise HomeError('Tool status unavailable: incomplete native sensor data') from exc

    def read(self):
        job = self.summary()
        attached = None
        simulated = None
        armed = False
        fixed = False
        bench = {}
        verified = False
        try:
            status = self.native()
            attached, simulated, armed = self.inspect(status)
            fixed = status.get('u1x8_adock_preview', {}).get('fixture_mode') == 'fixed_down'
            bench = status.get('u1x8_adock_preview', {})
            verified = True
            allowed, reason = eligibility(status)
        except HomeError as exc:
            allowed, reason = False, str(exc)
        busy = job['phase'] in ACTIVE or bool(self.thread and self.thread.is_alive())
        if not self.enabled:
            allowed, reason = False, 'Tool changes require the persistent managed UI'
        if busy:
            allowed, reason = False, 'Changing toolhead; wait for the native routine to finish'
        elif self.motion_lock.locked() and not self.owns_motion:
            allowed, reason = False, 'Wait for the current UI motion action to finish'
        if fixed and not self.fixed_slow_test(bench):
            allowed, reason = False, 'Load the matching fixed-dock test profile helper (legacy cap 5 mm/s)'
        current = simulated if simulated is not None else attached
        return {'schema':1, 'live':True, 'verified':verified, 'attached_id':attached,
            'simulated_id':simulated, 'bench_armed':armed,
            'fixture_mode': bench.get('fixture_mode'),
            'test_speed_mm_s': bench.get('test_speed_mm_s'),
            'test_speed_scale': bench.get('test_speed_scale'), 'test_clear_y': bench.get('test_clear_y'),
            'test_accel_mode': bench.get('test_accel_mode'), 'test_accel_mm_s2': bench.get('test_accel_mm_s2'),
            'test_queued': bench.get('test_queued'),
            'prepare_allowed': bool(allowed and fixed and not armed and current is None),
            'disarm_allowed': bool(allowed and fixed and armed and current is None),
            'busy':busy, 'reason':reason, 'job':job,
            'attach_allowed':[bool(allowed and (not fixed or i>=4) and i!=current
                                   and (armed or (i<4 and simulated is None))) for i in range(8)],
            'detach_allowed':[bool(allowed and (not fixed or i>=4) and i==current and (i<4 or armed)) for i in range(8)]}

    def check_action(self, action, tool_id):
        status = self.native()
        allowed, reason = eligibility(status)
        if not allowed:raise HomeError(reason,409)
        attached, simulated, armed = self.inspect(status)
        bench = status.get('u1x8_adock_preview', {})
        fixed = bench.get('fixture_mode') == 'fixed_down'
        if fixed and not self.fixed_slow_test(bench):
            raise HomeError('Load the matching fixed-dock test profile helper (legacy cap 5 mm/s)',409)
        if action in BENCH_ACTIONS:
            if not fixed or attached is not None or simulated is not None:
                raise HomeError('Bench preparation/disarm requires an empty carriage and parked stock tools',409)
            if action == 'prepare' and not armed:return PREPARE_SCRIPT
            if action == 'disarm' and armed:return DISARM_SCRIPT
            raise HomeError('The bench arm state changed; refresh before retrying',409)
        if tool_id < 4 and fixed:
            raise HomeError('Stock exchanges are blocked while the fixed-down fixture is configured',409)
        current = simulated if simulated is not None else attached
        if action=='attach' and current==tool_id:
            raise HomeError('That toolhead is already attached',409)
        if action=='detach' and current!=tool_id:
            raise HomeError('Detach is available only for the currently attached toolhead',409)
        if tool_id >= 4 or simulated is not None:
            if not armed:
                raise HomeError('Arm the bench before requesting an auxiliary exchange',409)
            source = current if current is not None else -1
            return f'UX_ADOCK_BENCH ACTION={action.upper()} TOOL={tool_id} FROM={source}'
        return COMMANDS[action][tool_id]

    def start(self, action, tool_id):
        if (type(tool_id) is not int or not ((action in COMMANDS and 0<=tool_id<8)
                                           or (action in BENCH_ACTIONS and tool_id == -1))):
            raise HomeError('Expected attach/detach and a physical tool_id 0-7',400)
        if not self.enabled:raise HomeError('Tool changes require the persistent managed UI',409)
        with self.lock:
            if self.job['phase'] in ACTIVE or (self.thread and self.thread.is_alive()):
                raise HomeError('A tool change is already running',409)
            self.reserve_motion()
            try:
                script = self.check_action(action,tool_id)
                self.job={'id':uuid.uuid4().hex,'phase':'accepted','error':None,
                    'action':action,'tool_id':tool_id,'script':script,
                    'started_utc':time.strftime('%Y-%m-%dT%H:%M:%SZ',time.gmtime()),
                    'started_monotonic':time.monotonic()}
                self.thread=threading.Thread(target=self.execute,daemon=True,name='u1x8-tool-change')
                try:self.thread.start()
                except RuntimeError as exc:
                    self.job.update(phase='failed',error='Tool worker could not start')
                    raise HomeError('Tool worker could not start; no command was sent') from exc
            except BaseException:
                self.release_motion()
                raise
            return {'accepted':True,'id':self.job['id']}

    def execute(self):
        try:
            action,tool_id=self.job['action'],self.job['tool_id']
            script = self.check_action(action,tool_id)
            if script != self.job['script']:
                raise HomeError('Tool state changed before the exchange started')
            with self.lock:self.job['phase']='running'
            self.record()
            if self.request('/printer/gcode/script',{'script':script},timeout=300)!='ok':
                raise HomeError('Native tool change did not return successful completion')
            deadline=time.monotonic()+3
            expected=tool_id if action=='attach' else None
            expected_pair = (None, expected) if expected is not None and expected >= 4 else (expected, None)
            last='Native tool change returned, but physical completion was not confirmed'
            while True:
                try:
                    status=self.native()
                    attached, simulated, armed = self.inspect(status)
                    state_ok = (attached, simulated)==expected_pair
                    if action in BENCH_ACTIONS:state_ok = state_ok and armed == (action == 'prepare')
                    if status['webhooks']['state']=='ready' and state_ok:break
                except HomeError as exc:last=str(exc)
                if time.monotonic()>=deadline:raise HomeError(last)
                time.sleep(0.1)
            with self.lock:self.job.update(phase='complete',error=None,attached_id=attached,simulated_id=simulated)
        except Exception as exc:
            with self.lock:self.job.update(phase='failed',error=str(exc)[:1200])
        finally:
            with self.lock:self.job['elapsed_seconds']=round(time.monotonic()-self.job['started_monotonic'],3)
            self.record()
            self.release_motion()

    def stop_test(self):
        # Independent of motion_lock and the G-code worker: emergency stop must
        # remain available while a long, slow segment is executing.
        if not self.enabled:raise HomeError('Tool service is unavailable')
        if self.request('/printer/emergency_stop', {}, timeout=5) != 'ok':
            raise HomeError('Emergency stop was not confirmed')
        return {'stopped': True}


class ToolAPI:
    def __init__(self,*args,tools=None,**kwargs):
        self.tools=tools
        super().__init__(*args,**kwargs)

    def do_GET(self):
        if self.path!=PATH:return super().do_GET()
        if self.headers.get_all('Host')!=['127.0.0.1:'+str(self.server.server_port)]:
            self.json_reply(403,{'error':'Same-origin tool status required'});return
        if self.tools is None:self.json_reply(503,{'error':'Tool service unavailable'});return
        self.json_reply(200,self.tools.read())

    def do_POST(self):
        if self.path!=PATH:return super().do_POST()
        origin='http://127.0.0.1:'+str(self.server.server_port)
        if (self.headers.get_all('Origin')!=[origin]
            or self.headers.get_all('Host')!=[origin.split('://',1)[1]]
            or self.headers.get_all('X-U1X8-Action')!=['toolchange']):
            self.json_reply(403,{'error':'Same-origin tool action required'});return
        try:
            lengths=self.headers.get_all('Content-Length')
            length=int(lengths[0]) if lengths and len(lengths)==1 else -1
            if self.headers.get('Transfer-Encoding') or self.headers.get_content_type()!='application/json' or not 1<=length<=128:
                raise ValueError('Invalid JSON action')
            self.connection.settimeout(2)
            raw=self.rfile.read(length);pairs=json.loads(raw,object_pairs_hook=ObjectPairs)
            if len(raw)!=length or not isinstance(pairs,ObjectPairs) or len(pairs)!=2 or {k for k,v in pairs}!={'action','tool_id'}:
                raise ValueError('Expected fixed action and physical tool ID')
            value=dict(pairs)
            if self.tools is None:raise HomeError('Tool service unavailable')
            if value['action']=='stop' and type(value['tool_id']) is int and value['tool_id']==-1:
                self.json_reply(200,self.tools.stop_test())
            else:self.json_reply(202,self.tools.start(value['action'],value['tool_id']))
        except HomeError as exc:self.json_reply(exc.status,{'error':str(exc)})
        except (OSError,ValueError,TypeError):
            self.json_reply(400,{'error':'Expected a fixed tool or bench action'})
