#!/usr/bin/env python3
"""U1-X12 normal-Chromium Wayland app-window trial, wake transition fix v0.2.4.
Default: 60 seconds, then stock GUI.

check only runs the target loader's dependency listing. run uses the installed
offline mock app, normal Chromium, Cage/pixman and DRM. No frame capture loop.
Touch is temporarily grabbed and forwarded over CDP to isolate the stock GUI.
"""
import argparse,collections,fcntl,functools,http.server,json,os,platform,pwd
import shutil,signal,stat,subprocess,sys,tempfile,threading,time
from pathlib import Path
from html import escape
import kiosk_common as common
import kiosk_app as appcheck
from kiosk_hardware import Framebuffer,Touch,identity,same_process,stock_gui,pause_gui,resume_gui
from kiosk_drm import DRM
from kiosk_recovery import Guard,atomic_json,gated_exec,restore,watchdog
from kiosk_metrics import Monitor
from switch_control import ModeAPI,SessionControl
from case_led import CaseLightAPI,CaseLight
from filament_store import FilamentAPI,Filaments
from filament_workflow import FilamentWorkflowAPI,FilamentWorkflow
from motion_home import HomeAPI,Home
from tool_control import ToolAPI,Tools
from manual_control import ManualAPI,Manual
from nozzle_control import NozzleAPI,Nozzles
from print_job import PrintAPI,PrintJob
from mcu_diagnostics import McuAPI,McuDiagnostics
from dock_control import DockAPI,Dock

ROOT=Path(__file__).resolve().parent
WIDTH,HEIGHT=480,320
LCD_SYSFS=Path('/sys/class/drm/card0-DPI-1')
LCD_POWER=Path('/sys/class/backlight/backlight/bl_power')


class Handler(DockAPI,FilamentWorkflowAPI,McuAPI,PrintAPI,NozzleAPI,ManualAPI,ToolAPI,HomeAPI,FilamentAPI,CaseLightAPI,ModeAPI,http.server.SimpleHTTPRequestHandler):
    def log_message(self,*_):pass
    def end_headers(self):
        self.send_header('Content-Security-Policy',"default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; font-src 'self'; img-src 'self' data:; connect-src 'self'; object-src 'none'; base-uri 'none'; form-action 'none'; frame-src 'none'")
        self.send_header('Cache-Control','no-store')
        super().end_headers()


def environment(work,uid,gid):
    child=work/'session';child.mkdir(mode=0o700);os.chown(child,uid,gid)
    for name in ('run','home','cache','config','tmp','cache/fonts'):
        directory=child/name;directory.mkdir(mode=0o700,parents=True,exist_ok=True);os.chown(directory,uid,gid)
    fontconfig=child/'fonts.conf'
    fontconfig.write_text('<?xml version="1.0"?><!DOCTYPE fontconfig SYSTEM "fonts.dtd"><fontconfig><dir>'+escape(str(ROOT/'fonts'))+'</dir><cachedir>'+escape(str(child/'cache/fonts'))+'</cachedir></fontconfig>')
    os.chown(fontconfig,uid,gid)
    return {'PATH':'/usr/bin:/bin','LANG':'C.UTF-8','HOME':str(child/'home'),
        'XDG_RUNTIME_DIR':str(child/'run'),'XDG_CACHE_HOME':str(child/'cache'),
        'XDG_CONFIG_HOME':str(child/'config'),'TMPDIR':str(child/'tmp'),
        'LD_LIBRARY_PATH':str(ROOT/'lib')+':'+str(ROOT/'browser'),
        'FONTCONFIG_FILE':str(fontconfig),'FONTCONFIG_PATH':str(child),
        'GIO_USE_VFS':'local','NO_AT_BRIDGE':'1','GTK_USE_PORTAL':'0',
        'GIO_MODULE_DIR':str(ROOT/'share/gio-modules'),
        'GSETTINGS_SCHEMA_DIR':str(ROOT/'share/glib-2.0/schemas'),'GSETTINGS_BACKEND':'memory',
        'XDG_DATA_DIRS':str(ROOT/'share'),'XCURSOR_THEME':'DMZ-White',
        'XKB_CONFIG_ROOT':str(ROOT/'share/xkb'),'XCURSOR_PATH':str(ROOT/'share/icons'),
        'WLR_BACKENDS':'drm','WLR_DRM_DEVICES':'/dev/dri/card0','WLR_RENDERER':'pixman',
        'WLR_DRM_NO_MODIFIERS':'1','WLR_NO_HARDWARE_CURSORS':'1',
        'LIBSEAT_BACKEND':'seatd','SEATD_SOCK':'/run/seatd.sock','SEATD_VTBOUND':'0'}


def check():
    print('U1X8 NATIVE KIOSK DEPENDENCY CHECK — no GUI takeover or browser startup',flush=True)
    print('Machine:',platform.machine(),'glibc:',os.confstr('CS_GNU_LIBC_VERSION'))
    print('MemAvailable:',common.memory_kib().get('MemAvailable',0)//1024,'MiB')
    print('Bundle free storage:',shutil.disk_usage(ROOT).free//1048576,'MiB')
    if platform.machine().lower() not in ('aarch64','arm64'):
        raise RuntimeError('This bundle targets ARM64 Linux')
    loader=common.interpreter(ROOT/'browser/chrome')
    libraries=str(ROOT/'lib')+':'+str(ROOT/'browser')
    for relative in ('browser/chrome','bin/cage','bin/seatd','lib/libwlroots.so.10',
            'lib/libseat.so.1','browser/libEGL.so','browser/libGLESv2.so','lib/libfontconfig.so.1'):
        binary=ROOT/relative
        result=subprocess.run([str(loader),'--library-path',libraries,'--list',str(binary)],
            stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True,timeout=15)
        print('\n['+relative+']\n'+result.stdout.rstrip(),flush=True)
        if result.returncode or 'not found' in result.stdout:
            raise RuntimeError('Target loader did not resolve '+relative)
    try:
        user=pwd.getpwnam('lava')
        if user.pw_uid==0:raise RuntimeError('lava account unexpectedly has UID 0')
        print('\nKiosk account:',user.pw_name,'uid:',user.pw_uid,'gid:',user.pw_gid)
    except KeyError:raise RuntimeError('Existing lava user account was not found')
    for name in ('/dev/fb0','/dev/input/event0','/dev/dri/card0'):
        if not Path(name).exists():raise RuntimeError('Required device missing: '+name)
    for connector in sorted(Path('/sys/class/drm').glob('card0-*')):
        if (connector/'status').exists():
            print('DRM:',connector.name,(connector/'status').read_text().strip(),(connector/'modes').read_text().splitlines())
    print('seatd socket:', 'already exists; run will refuse takeover' if os.path.lexists('/run/seatd.sock') else 'available')
    print('\nPASS: target loader resolved normal Chromium, Cage, seatd and selected libraries.')
    print('Still pending: real Wayland/DRM startup, LCD presentation, touch and performance.')
    return 0


def chrome_command(profile,url):
    # Use the real local HTTP URL from startup. --app=about:blank is rejected
    # by Chromium's shortcut-app URL policy and can fall back to a tabbed window.
    # The in-process network service avoids the target's observed child-process
    # FD-ownership crash loop; this is a runtime workaround, not a root-cause fix.
    # CfT reserves test-type=gpu to omit its banner for visual tests. This
    # does not enable GPU rendering; --disable-gpu remains explicit below.
    return [str(ROOT/'browser/chrome'),'--enable-features=NetworkServiceInProcess2',
        '--ozone-platform=wayland','--test-type=gpu',
        '--no-sandbox','--disable-gpu','--disable-dev-shm-usage','--disable-background-networking',
        '--disable-component-update','--disable-sync','--disable-extensions',
        '--disable-domain-reliability','--metrics-recording-only','--no-first-run',
        '--no-default-browser-check','--no-pings','--no-proxy-server','--password-store=basic',
        '--disable-breakpad','--disable-crash-reporter','--disable-crashpad-for-testing',
        '--disable-features=MediaRouter,OptimizationHints,Translate',
        '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE localhost, EXCLUDE 127.0.0.1',
        '--renderer-process-limit=1','--force-device-scale-factor=1','--window-size=480,320',
        '--lang=en-US','--remote-debugging-address=127.0.0.1','--remote-debugging-port=0',
        '--user-data-dir='+str(profile),'--app='+url]


def lcd_state():
    return {'status':(LCD_SYSFS/'status').read_text().strip(),
        'enabled':(LCD_SYSFS/'enabled').read_text().strip(),
        'modes':(LCD_SYSFS/'modes').read_text().splitlines(),
        'bl_power':LCD_POWER.read_text().strip()}


def lcd_awake(state):
    return (state['status']=='connected' and state['enabled']=='enabled'
        and '480x320' in state['modes'] and state['bl_power']=='0')


def lcd_asleep(state):
    return (state['status']=='disconnected' and state['enabled']=='disabled'
        and not state['modes'] and state['bl_power']=='4')


def lcd_wakeable(state):
    # These sysfs fields are separate reads. Stock sleep/wake can expose a
    # mixture of the known DPI-1 states, including an active mode with power 4.
    # A wake request is allowed only for the verified display's known values;
    # full awake state AND a real DRM snapshot are still required to proceed.
    return (state['status'] in ('connected','disconnected')
        and state['enabled'] in ('enabled','disabled')
        and state['modes'] in ([],['480x320'])
        and state['bl_power'] in ('0','4') and not lcd_awake(state))


def prepare_display(fb_fd,record):
    """Wake known stock sleep/transition states, then save an active DRM mode.

    Called under the trial lock, before the stock GUI is paused. An already
    awake display receives no control writes. There is at most one wake
    attempt and a five-second readiness deadline. The kernel sequence was
    verified on the U1; handling mixed states needs its own target trial.
    """
    record.update(before=lcd_state(),wake_attempted=False)
    try:
        for attempt in range(2):
            current=lcd_state()
            record['observed']=current
            if not lcd_awake(current):
                if not lcd_wakeable(current):
                    raise RuntimeError('Unexpected LCD state before takeover: '+str(current))
                if record['wake_attempted']:
                    raise RuntimeError('LCD returned to sleep during startup')
                record.update(wake_attempted=True,wake_from=current)
                print('LCD not fully awake; requesting software wake.',flush=True)
                # Preserve the exact order of the successful U1 wake probe.
                LCD_POWER.write_text('0\n')
                (LCD_SYSFS/'status').write_text('on\n')
                fcntl.ioctl(fb_fd,0x4611,0)  # FBIOBLANK: unblank.
                deadline=time.monotonic()+5
                while True:
                    current=lcd_state();record['after_wake']=current
                    if lcd_awake(current):break
                    if time.monotonic()>=deadline:
                        raise RuntimeError('LCD did not become active after software wake: '+str(current))
                    time.sleep(.1)
            try:
                with DRM(ROOT) as drm:drm_state=drm.snapshot()
            except (RuntimeError,OSError):
                # Handle the stock idle timer expiring between our first read
                # and the DRM query, without retrying unrelated failures.
                if attempt==0 and not record['wake_attempted'] and lcd_wakeable(lcd_state()):
                    continue
                raise
            record['ready']=lcd_state()
            if not lcd_awake(record['ready']):
                if attempt==0 and not record['wake_attempted'] and lcd_wakeable(record['ready']):
                    continue
                raise RuntimeError('LCD changed state before takeover: '+str(record['ready']))
            record['result']='READY'
            return drm_state
        raise RuntimeError('Could not save an active stock display mode')
    except BaseException:
        record['result']='FAILED'
        if record['wake_attempted']:
            # The original GUI remains running here. Return a failed wake to
            # the verified sleep controls so its ordinary touch wake can work.
            record['rollback_errors']=[]
            for path,value in ((LCD_SYSFS/'status','off\n'),(LCD_POWER,'4\n')):
                try:path.write_text(value)
                except OSError as exc:record['rollback_errors'].append(str(path)+': '+str(exc))
            try:record['after_rollback']=lcd_state()
            except OSError as exc:record['rollback_errors'].append('Readback: '+str(exc))
        raise


def stop_signal(signum,frame):raise KeyboardInterrupt('Signal '+str(signum))


def printer_display_ready():
    """Read-only readiness check for the persistent display, including prints."""
    url = 'http://127.0.0.1:7125/printer/objects/query?print_stats=state&webhooks=state'
    with common.HTTP.open(url, timeout=2) as response:
        status = json.load(response)['result']['status']
    if status['webhooks']['state'] != 'ready':
        raise RuntimeError('Klipper is not ready for the React display')
    state = status['print_stats']['state']
    allowed = {'standby', 'complete', 'cancelled', 'error', 'printing', 'paused'}
    if state not in allowed:
        raise RuntimeError('Unsupported printer state for the React display: ' + repr(state))
    print('Printer print_stats:', state, '(managed display permitted)', flush=True)
    return state


def run(args):
    if os.geteuid()!=0 or platform.machine().lower() not in ('aarch64','arm64'):
        raise RuntimeError('Run as root on the ARM64 U1')
    if args.managed_fd is None:
        common.printer_idle()
    else:
        printer_display_ready()
    if common.memory_kib().get('MemAvailable',0)<512*1024:
        raise RuntimeError('Less than 512 MiB MemAvailable before startup')
    if shutil.disk_usage(ROOT).free<512*1048576:
        raise RuntimeError('Use /userdata with at least 512 MiB free after extraction')
    if common.filesystem_type(ROOT) in ('tmpfs','ramfs','devtmpfs'):
        raise RuntimeError('Stage this runtime on disk, preferably /userdata')
    if os.path.lexists('/run/seatd.sock'):
        raise RuntimeError('/run/seatd.sock already exists; leaving that display session alone')
    user=pwd.getpwnam('lava')
    if user.pw_uid==0:raise RuntimeError('Cage needs a regular user account')
    groups=os.getgrouplist(user.pw_name,user.pw_gid)
    app=appcheck.select_app(args.app)
    app_contract=appcheck.load_contract(app)
    gui=stock_gui()
    if not gui or any(x['state'] in ('T','t') for x in gui):
        raise RuntimeError('Expected a running stock gui process before takeover')
    output=ROOT/'kiosk-results';output.mkdir(exist_ok=True)
    lock=(output/'run.lock').open('a+');fcntl.flock(lock.fileno(),fcntl.LOCK_EX|fcntl.LOCK_NB)
    work=Path(tempfile.mkdtemp(prefix='.trial-',dir=ROOT));work.chmod(0o755)
    report={'result':'FAIL','host_validation':False,'machine':platform.machine(),
        'launcher_revision':'native-stock-tools-v0.6.0',
        'printing_performance_validated':False,
        'live_printer_controls':['case_light','filament_metadata','home'],
        'managed_session':args.managed_fd is not None,
        'manager_session':args.session_id,
        'app_contract':app_contract,
        'display_path':'normal Chromium -> Wayland -> Cage/pixman -> DRM DPI-1',
        'touch_path':'exclusive evdev grab -> CDP mouse events (temporary test adapter)',
        'gpu_acceleration':False,'seconds_requested':None if args.managed_fd is not None else args.seconds,'touch_events':0,
        'app_path':str(app),'started_utc':time.strftime('%Y-%m-%dT%H:%M:%SZ',time.gmtime())}
    control=SessionControl(args.managed_fd)
    fb=touch=guard=server=ws=monitor=None
    procs=[];logs=[];restore_errors=[];state=None;started=time.monotonic();visible_started=None
    try:
        os.nice(10)  # Inherited by all trial processes, including Python helpers.
        env=environment(work,user.pw_uid,user.pw_gid)
        # Check access as lava before disturbing the stock display.
        access=subprocess.run([sys.executable,'-c',
            'import os,sys; assert all(os.access(p,os.R_OK|os.X_OK) for p in sys.argv[1:])',
            str(ROOT/'bin/cage'),str(ROOT/'browser/chrome')],
            user=user.pw_uid,group=user.pw_gid,extra_groups=groups,capture_output=True,text=True,timeout=5)
        if access.returncode:raise RuntimeError('lava cannot access the portable runtime: '+access.stderr.strip())
        fb=Framebuffer('/dev/fb0')
        touch=Touch(args.input,args)
        report['display_startup']={}
        drm_state=prepare_display(fb.fd,report['display_startup'])
        backup=work/'stock-framebuffer.bin';backup.write_bytes(fb.read());backup.chmod(0o600)
        parent=identity(os.getpid())
        if not parent:raise RuntimeError('Cannot record launcher identity')
        state={'root':str(ROOT),'parent':parent,'gui':gui,'jobs':[],'takeover':False,
            'framebuffer':'/dev/fb0','backup':str(backup),'drm':drm_state,
            'host_validation':False,'watchdog_seconds':90 if control.managed else args.seconds+75}
        if control.managed:state['heartbeat_timeout']=15
        guard=Guard(Path(__file__).resolve(),state,work/'recovery.json',touch_fd=touch.fd)
        control.notify('recovery_armed',path=str(guard.path))
        if control.poll():raise KeyboardInterrupt('Stock requested before display takeover')
        monitor=Monitor(guard,max_samples=180 if control.managed else None,interval=5 if control.managed else 1)
        motion_lock=threading.Lock()
        filament_workflow=FilamentWorkflow(enabled=control.managed,motion_lock=motion_lock)
        server=http.server.ThreadingHTTPServer(('127.0.0.1',0),functools.partial(Handler,directory=str(app),control=control,dock_motion=Dock(enabled=control.managed,report_path=output/'dock-motion-last.json',motion_lock=motion_lock),mcu_diagnostics=McuDiagnostics(),case_light=CaseLight(),filaments=Filaments(operation_busy=filament_workflow.busy),filament_workflow=filament_workflow,home=Home(enabled=control.managed,report_path=output/'home-last.json',motion_lock=motion_lock),nozzles=Nozzles(enabled=control.managed,report_path=output/'nozzle-last.json',motion_lock=motion_lock),manual=Manual(enabled=control.managed,report_path=output/'manual-last.json',motion_lock=motion_lock),tools=Tools(enabled=control.managed,report_path=output/'toolchange-last.json',motion_lock=motion_lock),print_job=PrintJob(enabled=control.managed,report_path=output/'print-last.json',motion_lock=motion_lock)))
        server.daemon_threads=True
        threading.Thread(target=server.serve_forever,daemon=True).start()
        origin='http://127.0.0.1:'+str(server.server_port)
        touch.grab()
        state['takeover']=True;guard.update()
        pause_gui(gui)
        report['gui_pids']=[x['pid'] for x in gui]
        print('Starting normal Chromium through Cage/Wayland. Stock GUI is paused.',flush=True)
        seat_log=(output/'seatd.log').open('wb');logs.append(seat_log)
        # seatd 0.7 uses a fixed /run socket. -z refuses an existing socket
        # instead of unlinking one; only our recorded socket is ever cleaned up.
        seat=guard.launch('seatd',[str(ROOT/'bin/seatd'),'-z','-l','info'],env,work,seat_log)
        procs.append(seat)
        deadline=time.monotonic()+5
        while not os.path.lexists('/run/seatd.sock'):
            if control.poll():raise KeyboardInterrupt('Stock requested during display startup')
            if seat.poll() is not None:raise RuntimeError('seatd exited; inspect kiosk-results/seatd.log')
            if time.monotonic()>deadline:raise RuntimeError('seatd socket startup deadline')
            time.sleep(.05)
        socket_stat=os.lstat('/run/seatd.sock')
        if not stat.S_ISSOCK(socket_stat.st_mode):raise RuntimeError('seatd path is not a socket')
        state['seatd_socket']={'path':'/run/seatd.sock','inode':socket_stat.st_ino,'device':socket_stat.st_dev}
        guard.update()
        os.chown('/run/seatd.sock',user.pw_uid,user.pw_gid);os.chmod('/run/seatd.sock',0o600)
        profile=work/'session/home/profile'
        command=[str(ROOT/'bin/cage'),'-d','--']+chrome_command(profile,origin+'/')
        browser_log=(output/'cage-chromium.log').open('wb');logs.append(browser_log)
        cage=guard.launch('cage',command,env,work/'session',browser_log,uid=user.pw_uid,gid=user.pw_gid,groups=groups)
        procs.append(cage)
        deadline=time.monotonic()+35
        while True:
            if control.poll():raise KeyboardInterrupt('Stock requested during browser startup')
            if cage.poll() is not None:raise RuntimeError('Cage/Chromium exited; inspect kiosk-results/cage-chromium.log')
            if time.monotonic()>deadline:raise RuntimeError('Chromium startup exceeded 35 seconds')
            if guard.proc.poll() is not None:raise RuntimeError('Recovery watchdog exited')
            try:port=int((profile/'DevToolsActivePort').read_text().splitlines()[0]);break
            except (OSError,ValueError,IndexError):time.sleep(.1)
        report['devtools_startup_seconds']=round(time.monotonic()-started,3)
        with common.HTTP.open('http://127.0.0.1:'+str(port)+'/json/version',timeout=5) as response:
            report['browser_version']=json.load(response)
            report['browser_version'].pop('webSocketDebuggerUrl',None)
        with common.HTTP.open('http://127.0.0.1:'+str(port)+'/json/list',timeout=5) as response:
            page=next(x for x in json.load(response) if x['type']=='page')
        ws=common.WebSocket(page['webSocketDebuggerUrl']);ws.sock.settimeout(3)
        ws.events=collections.deque(maxlen=512)
        ws.call('Runtime.enable')
        ws.call('Page.enable')
        # Keep request auditing on a small response buffer for long touchscreen jobs.
        ws.call('Network.enable', {'maxTotalBufferSize': 256 * 1024, 'maxResourceBufferSize': 32 * 1024})
        ws.call('Page.navigate',{'url':origin+'/'})
        metrics=appcheck.validate_page(ws,app_contract,WIDTH,HEIGHT)
        report['metrics']=metrics
        visible_started=time.monotonic();deadline=None if control.managed else visible_started+args.seconds
        monitor.phase='visible';next_health=0
        control.notify('ready',metrics=metrics)
        print('MANAGED NATIVE DEMO: use stock action or the switcher CLI to return.' if control.managed else 'NATIVE KIOSK DEMO: '+str(args.seconds)+' seconds; Ctrl+C restores stock GUI.',flush=True)
        print('Normal Chromium is presenting through Wayland/DRM; case LIGHT, filament assignments, XYZ Home, stock tool changes and managed manual controls are live; other printer controls are simulated.',flush=True)
        while deadline is None or time.monotonic()<deadline:
            if control.poll():
                report.update(result='STOCK',reason=control.reason)
                break
            for event in touch.poll():
                ws.call('Input.dispatchMouseEvent',event);report['touch_events']+=1
            now=time.monotonic()
            if now>=next_health:
                if cage.poll() is not None or seat.poll() is not None:raise RuntimeError('A display process exited')
                if guard.proc.poll() is not None:raise RuntimeError('Recovery watchdog exited')
                current=stock_gui()
                if {x['pid'] for x in current}!={x['pid'] for x in gui} or not all(same_process(x) and identity(x['pid'])['state']=='T' for x in gui):
                    raise RuntimeError('Stock GUI changed or resumed during the trial')
                if common.memory_kib().get('MemAvailable',0)<256*1024:
                    raise RuntimeError('Available memory fell below 256 MiB trial reserve')
                # This lightweight round trip also collects JavaScript errors.
                ws.evaluate('true')
                if any(x['method']=='Runtime.exceptionThrown' for x in ws.events):
                    raise RuntimeError('React JavaScript exception; inspect report')
                if control.managed:
                    if any(p.stat().st_size>4*1048576 for p in (output/'cage-chromium.log',output/'seatd.log') if p.exists()):
                        raise RuntimeError('Display log exceeded the managed-session size limit')
                    guard.pulse();control.notify('heartbeat')
                next_health=now+1
            time.sleep(.01)
        else:
            report['result']='PASS'
            print('PASS: timed normal-Chromium Wayland trial completed.',flush=True)
    except KeyboardInterrupt:
        report.update(result='STOCK' if control.stop.is_set() else 'STOPPED',reason=control.reason if control.stop.is_set() else 'Interrupted; restore requested')
        print('Stopping native kiosk trial.',flush=True)
    except Exception as exc:
        report['error']=str(exc);print('FAIL:',exc,flush=True)
    finally:
        for signum in (signal.SIGTERM,signal.SIGHUP,signal.SIGINT):signal.signal(signum,signal.SIG_IGN)
        if visible_started is not None:report['visible_seconds']=round(time.monotonic()-visible_started,3)
        if ws:
            report['js_exceptions']=[x for x in ws.events if x['method']=='Runtime.exceptionThrown']
            requests=[x['params']['request']['url'] for x in ws.events if x['method']=='Network.requestWillBeSent']
            report['unexpected_page_requests']=[url for url in requests if not url.startswith((origin+'/','data:','blob:'))]
            if report['unexpected_page_requests'] or report['js_exceptions']:
                report['result']='FAIL';report['error']='Unexpected page request or JavaScript exception'
            ws.close()
        if guard:
            try:restore_errors=restore(guard.path)
            except Exception as exc:
                restore_errors=['Recovery helper: '+str(exc)]+resume_gui(gui)
        if touch:touch.close()
        if monitor:report['sampled_resources']=monitor.finish()
        if guard and not restore_errors:
            guard.done()
        for proc in procs:
            try:proc.wait(timeout=3)
            except subprocess.TimeoutExpired:pass
        if fb:fb.close()
        for log in logs:log.close()
        if server:server.shutdown();server.server_close()
        report['elapsed_seconds']=round(time.monotonic()-started,3)
        if restore_errors:
            report['display_trial_result']=report['result'];report['result']='FAIL'
            report['restore_errors']=restore_errors;report['recovery_state']=str(work/'recovery.json')
            print('Recovery needs attention:',restore_errors,flush=True)
            print('Retry: python3 '+str(ROOT/'u1x8_kiosk.py')+' restore '+str(work/'recovery.json'),flush=True)
        elif guard:print('Stock DRM framebuffer restored; stock GUI resumed.',flush=True)
        report['stock_restore_ok']=bool(state and not restore_errors)
        atomic_json(output/'report.json',report)
        if monitor:atomic_json(output/'resource-samples.json',list(monitor.samples))
        if guard and (work/'watchdog.log').exists():shutil.copy2(work/'watchdog.log',output/'watchdog.log')
        if not restore_errors:shutil.rmtree(work,ignore_errors=True)
        control.notify('finished',result=report['result'],reason=report.get('reason'),stock_restore_ok=report['stock_restore_ok'])
        control.close()
        lock.close();print('Report:',output/'report.json',flush=True)
        if guard and restore_errors:
            # Leave a failed recovery armed for one independent retry. The
            # report and recovery files are complete before EOF is delivered.
            guard.proc.stdin.close()
    return 0 if report['result'] in ('PASS','STOPPED','STOCK') and not restore_errors else 1


def main():
    if len(sys.argv)==3 and sys.argv[1]=='--gate':return gated_exec(sys.argv[2])
    if len(sys.argv)==3 and sys.argv[1]=='--watchdog':return watchdog(sys.argv[2])
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command',choices=['check','run','restore'])
    parser.add_argument('state',nargs='?')
    parser.add_argument('--seconds',type=int,default=60)
    parser.add_argument('--managed-fd',type=int,default=None,help=argparse.SUPPRESS)
    parser.add_argument('--session-id',default=None,help=argparse.SUPPRESS)
    parser.add_argument('--app',default=None,help='Offline app directory (default: /userdata/u1x8-apps/current, then original demo)')
    parser.add_argument('--input',default='/dev/input/event0')
    parser.add_argument('--swap-xy',action='store_true')
    parser.add_argument('--invert-x',action='store_true')
    parser.add_argument('--invert-y',action='store_true')
    args=parser.parse_args()
    if not 5<=args.seconds<=300:parser.error('--seconds must be 5..300')
    if args.command=='check':return check()
    if args.command=='restore':
        if not args.state:parser.error('restore requires a recovery.json path')
        errors=restore(args.state);print('RESTORED' if not errors else '\n'.join(errors));return 1 if errors else 0
    for signum in (signal.SIGTERM,signal.SIGHUP):signal.signal(signum,stop_signal)
    return run(args)


if __name__=='__main__':
    try:raise SystemExit(main())
    except (RuntimeError,OSError,KeyError,ValueError) as exc:
        print('FAIL:',exc,flush=True);raise SystemExit(1)
