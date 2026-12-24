"""Explicit physical M104 nozzle targets; native staging/aux bench path retained."""
import json
import math
import threading
import time
import urllib.request
import uuid
from case_led import ObjectPairs
import motion_home
from motion_home import Home, HomeError, ACTIVE

PATH = '/api/u1x8/nozzles'
NAMES = ('extruder',) + tuple('extruder'+str(i) for i in range(1,12))
QUERY = ('/printer/objects/query?webhooks=state&machine_state_manager=main_state,action_code&'
         + '&'.join(n+'=temperature,target' for n in NAMES) + '&u1dd_bench=armed_limits,version')


def number(value):
    return type(value) in (int,float) and math.isfinite(value)


def validate(value):
    if (not isinstance(value,dict) or set(value)!={'tool_id','target'}
        or type(value['tool_id']) is not int or not 0<=value['tool_id']<12
        or type(value['target']) is not int or not 0<=value['target']<=999):
        raise HomeError('Expected one physical tool_id 0-11 and a whole-degree target; zero turns that heater off',400)
    # Traditional G-code uses T/S/A with no equals sign. A0 explicitly disables
    # print-task tool remapping. For aux 4-11 the installed native extruder
    # implementation delegates to u1dd_bench.set_physical_temperature.
    return 'M104 T%d S%d A0' % (value['tool_id'],value['target'])


class Nozzles(Home):
    request_label = 'nozzle temperature'

    def __init__(self,*args,**kwargs):
        super().__init__(*args,**kwargs)
        self.config_lock=threading.Lock()
        self.config_cache=None
        self.config_time=0.

    def configuration(self,fresh=False):
        with self.config_lock:
            if not fresh and self.config_cache is not None and time.monotonic()-self.config_time<30:
                return self.config_cache
            try:
                # Config responses can be larger than the small status objects
                # handled by Home.request. Return only heater limits to the UI.
                req=urllib.request.Request(motion_home.BASE+'/printer/objects/query?configfile=settings')
                with self.http.open(req,timeout=5) as response:raw=response.read(2097153)
                if len(raw)>2097152:raise ValueError('Oversized configuration')
                data=json.loads(raw)['result']['status']['configfile']['settings']
                limits=[]
                for name in NAMES:
                    item=data.get(name,{})
                    low,high=item.get('min_temp'),item.get('max_temp')
                    if not number(low) or not number(high) or not -273.15<=low<high<=1000:
                        limits.append(None)
                    else:limits.append((float(low),float(high)))
                self.config_cache=limits;self.config_time=time.monotonic()
                return limits
            except (OSError,ValueError,KeyError,TypeError) as exc:
                raise HomeError('Nozzle limits unavailable; no temperature command was sent') from exc

    def native(self,fresh_limits=False):
        try:
            status=self.request(QUERY)['status']
            ready=status['webhooks']['state']=='ready'
            state=status['machine_state_manager']
            if any(type(state[k]) is not int for k in ('main_state','action_code')):
                raise ValueError('Unexpected native state')
            limits=self.configuration(fresh=fresh_limits)
            tools=[]
            for tool_id,name in enumerate(NAMES):
                value=status.get(name,{})
                current,target=value.get('temperature'),value.get('target')
                valid=limits[tool_id] is not None and number(current) and number(target)
                off=bool(ready and valid)
                allowed=bool(off and state['main_state'] in (0,1)
                    and (state['main_state']==1 or state['action_code']==0))
                reason=('Klipper is not ready' if not ready else 'Heater/limits unavailable' if not valid
                    else 'Wait for the current native operation to finish' if not allowed
                    else 'Set a nozzle target; zero turns this heater off')
                maximum = limits[tool_id][1] if limits[tool_id] else None
                if tool_id >= 8 and valid:
                    bench = status.get('u1dd_bench', {})
                    armed = bench.get('armed_limits', {})
                    armed = armed.get(str(tool_id), armed.get(tool_id, 0.)) if isinstance(armed, dict) else 0.
                    if bench.get('version') != 'bench-x12-v1.2' or not number(armed) or armed <= 0:
                        allowed = False
                        reason = 'Dock 3 heating locked; complete fan/power checks and DD_BENCH_ARM'
                    else:
                        maximum = min(maximum, armed)
                        allowed = bool(allowed and state['main_state'] == 0 and state['action_code'] == 0)
                        if not allowed: reason = 'Dock 3 bench heating requires an idle printer'
                tools.append({'tool_id':tool_id,'object':name,
                    'temperature':current if number(current) else None,'target':target if number(target) else None,
                    'min_target':limits[tool_id][0] if limits[tool_id] else None,
                    'max_target':maximum,
                    'set_allowed':allowed,'off_allowed':off,'reason':reason})
            return tools
        except (KeyError,TypeError,ValueError,AttributeError) as exc:
            raise HomeError('Nozzle status unavailable; no temperature command was sent') from exc

    def read(self):
        job=self.summary()
        busy=job['phase'] in ACTIVE or bool(self.thread and self.thread.is_alive())
        try:tools=self.native()
        except HomeError as exc:
            tools=[{'tool_id':i,'object':name,'temperature':None,'target':None,'min_target':None,
                'max_target':None,'set_allowed':False,'off_allowed':False,'reason':str(exc)} for i,name in enumerate(NAMES)]
        reason=None
        if not self.enabled:reason='Heater control requires the persistent managed UI'
        elif busy:reason='Waiting for native temperature command acknowledgement'
        elif self.motion_lock.locked():reason='Wait for the current UI operation to finish'
        if reason:tools=[{**t,'set_allowed':False,'off_allowed':False,'reason':reason} for t in tools]
        return {'schema':1,'live':True,'unit':'celsius','tools':tools,'busy':busy,'job':job}

    def check_action(self,value):
        tools=self.native(fresh_limits=True)
        tool=tools[value['tool_id']];target=value['target']
        if not tool['off_allowed' if target==0 else 'set_allowed']:
            raise HomeError(tool['reason'],409)
        if target and not tool['min_target']<=target<=tool['max_target']:
            raise HomeError('T%d target must be zero (off) or within %.1f-%.1f C' %
                (value['tool_id']+1,tool['min_target'],tool['max_target']),400)
        commands=self.request('/printer/objects/query?gcode=commands')['status']['gcode']['commands']
        if 'M104' not in commands:raise HomeError('Native M104 is not registered')

    def start(self,value):
        script=validate(value)
        if not self.enabled:raise HomeError('Heater control requires the persistent managed UI',409)
        with self.lock:
            if self.job['phase'] in ACTIVE or (self.thread and self.thread.is_alive()):
                raise HomeError('A nozzle temperature request is already running',409)
            self.reserve_motion()
            try:
                self.check_action(value)
                self.job={'id':uuid.uuid4().hex,'phase':'accepted','error':None,
                    'tool_id':value['tool_id'],'target':value['target'],'script':script,
                    'started_utc':time.strftime('%Y-%m-%dT%H:%M:%SZ',time.gmtime()),
                    'started_monotonic':time.monotonic()}
                self.thread=threading.Thread(target=self.execute,daemon=True,name='u1x8-nozzle-target')
                try:self.thread.start()
                except RuntimeError as exc:
                    self.job.update(phase='failed',error='Heater worker could not start')
                    raise HomeError('Heater worker could not start; no command was sent') from exc
            except BaseException:
                self.release_motion();raise
            return {'accepted':True,'id':self.job['id']}

    def execute(self):
        try:
            self.check_action({'tool_id':self.job['tool_id'],'target':self.job['target']})
            with self.lock:self.job['phase']='running'
            self.record()
            if self.request('/printer/gcode/script',{'script':self.job['script']},timeout=90)!='ok':
                raise HomeError('Native temperature command did not acknowledge success')
            # M104 is non-blocking and may be staged by Snapmaker. An ACK means
            # accepted; it does not prove the heater target changed immediately
            # or that the nozzle has reached temperature. Keep readings native.
            with self.lock:self.job.update(phase='complete',error=None,
                note='Native request acknowledged; heating may be staged. Live target/temperature are reported separately.')
        except Exception as exc:
            with self.lock:self.job.update(phase='failed',error=str(exc)[:1200])
        finally:
            with self.lock:self.job['elapsed_seconds']=round(time.monotonic()-self.job['started_monotonic'],3)
            self.record();self.release_motion()


class NozzleAPI:
    def __init__(self,*args,nozzles=None,**kwargs):
        self.nozzles=nozzles;super().__init__(*args,**kwargs)

    def do_GET(self):
        if self.path=='/api/u1x8/status':
            self.json_reply(200,{'mode':'react','switch_to_stock':'/api/u1x8/stock','demo':True,
                'printer_controls_connected':True,'connected_controls':['case_light','filament_metadata',
                    'temperatures','home','stock_tool_change','xy_jog','stock_extrude_retract','nozzle_targets'],
                'other_printer_controls':'demo'});return
        if self.path!=PATH:return super().do_GET()
        if self.headers.get_all('Host')!=['127.0.0.1:'+str(self.server.server_port)]:
            self.json_reply(403,{'error':'Local app request required'});return
        if self.nozzles is None:self.json_reply(503,{'error':'Nozzle service unavailable'});return
        self.json_reply(200,self.nozzles.read())

    def do_POST(self):
        if self.path!=PATH:return super().do_POST()
        origin='http://127.0.0.1:'+str(self.server.server_port)
        if (self.headers.get_all('Origin')!=[origin] or self.headers.get_all('Host')!=[origin.split('://',1)[1]]
            or self.headers.get_all('X-U1X8-Action')!=['nozzle-target']):
            self.json_reply(403,{'error':'Same-origin nozzle request required'});return
        try:
            lengths=self.headers.get_all('Content-Length')
            length=int(lengths[0]) if lengths and len(lengths)==1 else -1
            if self.headers.get('Transfer-Encoding') or self.headers.get_content_type()!='application/json' or not 1<=length<=128:
                raise ValueError('Invalid JSON request')
            self.connection.settimeout(2)
            raw=self.rfile.read(length);pairs=json.loads(raw,object_pairs_hook=ObjectPairs)
            if len(raw)!=length or not isinstance(pairs,ObjectPairs) or len({k for k,v in pairs})!=len(pairs):
                raise ValueError('Duplicate/invalid fields')
            value=dict(pairs);validate(value)
            if self.nozzles is None:raise HomeError('Nozzle service unavailable')
            self.json_reply(202,self.nozzles.start(value))
        except HomeError as exc:self.json_reply(exc.status,{'error':str(exc)})
        except (OSError,ValueError,TypeError):
            self.json_reply(400,{'error':'Expected exactly a physical tool_id and integer nozzle target'})
