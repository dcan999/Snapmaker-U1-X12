#!/usr/bin/env python3
"""One-shot U1X8 boot bootstrap. All LCD/printing guards remain in the manager."""
import fcntl,hashlib,json,logging,os,re,subprocess,sys,tempfile,time,uuid
from logging.handlers import RotatingFileHandler
from pathlib import Path
from urllib.request import ProxyHandler, build_opener

INFO = {'revision': 'boot-hook-v0.2.7', 'manager_revision': 'display-switcher-v0.2.0', 'runtime_sha256': {'u1x8_switch.py': '9f287a9c83c01b0f4c86b8ddb2548c40a8f7c8b33681afe90d8901ebefbd7c62', 'u1x8_kiosk.py': 'b2789c404e00be2f632b9dfcc5003ae4b5fce60cb4335d272fa7a8a18fcffa43', 'switch_gesture.py': '0de5743d8771496451f1ce767921742148373f781c6e0230cc8c5e88552ac8a6', 'kiosk_recovery.py': '2a083ea610369763ca4100d29802f775a2b2f52c3e3cbca337168ae1bc88bbdf', 'kiosk_metrics.py': '5638b52426c37f4f80d1039c102d80d6210f6746194ffc24266aecc1e072dca5', 'switch_control.py': '00404c54e18214521a9d525d37c614cb6de8f3fea6015e7c72264555595b7a57', 'case_led.py': '769e450a04365d2ccb53106dc904b9ff286067b4f704888a3533191f48d88e6f', 'filament_store.py': '4b10954d0834355562f68035a818579a8f31286c2227ff7a47d72561cdf446e5', 'motion_home.py': 'afd2b6e0c6d2c90cdb7f4ffeb7c5f61cf0919071507c577bd735a209163ce8e5', 'tool_control.py': '2a684cfedbb365a7568e7f671d092a1b802f3718193ae2ef6bc80f640e8c4140', 'manual_control.py': 'c67dc7f2b4e732d217b6677089af95fbfde69f0d5d50c4373a09dc0aa642a30f', 'nozzle_control.py': '89ba077c8defda4a08ecff25549fb0c6802d44145f3e5d848aaca77761649997', 'print_job.py': '10b1c78fda2aef6a618ef9ba7efb27c702e2d1c5b4e09f6b2ab55061a94d5e29', 'mcu_diagnostics.py': '0499fcf8e6b444fff9e9f03234006ed0e65c171380bf8bc988cbd3f3ff8a9163', 'filament_workflow.py': 'df3875fc9faae361cc96ce72025adfa82709cefe109dea4e03681c8862d088e2', 'dock_control.py': '5ad6178a50261111f87961b51f4054c8263793272a8720770cf83d549edf76a2', 'dpm_power.py': '70214571cbca7777589bc757144d1e601533376cf60bc78918141f5e1d711ad3', 'stock_mode.py': '028a5af2f39052c1dfc058576ed30ec9bd8cfb48d7cd26503d7922f6d338c6c7', 'can_dock_motion.py': '90fe17442cd37b72cfa256354fe5b780540287aa6a549403a4d886354c239a0b', 'uirobot_four_drive.py': 'd28d09431d415c9bc99c62ce01f09d70753151bb4da3500db114118df9dc388f', 'dock2_swap.py': 'c4578650ed297622cbdfa4ffe8c9e4cd3649a403d4d31eb7cff84de20bc51b0b', 'manual_toolheads.js': 'ca6a1d7d21b996b28031ec8e050e6a00b0f02e8db908445463690eb229e6400c', 'print_dock_worker.py': 'df284b1a65c4c51adc90a5c6be60117d5c07c529e23689a5c274e6bda16c013a', 'x12_setup.py': '8d9691abbc1e8ffb3a6668cca7d3d4916538af7b61259cc3af5f4a54fd646266', 'x12-setup.js': 'dca38516662ea48c4b5b723eef9ad007ce318829a73ea524b0b67032a4f8c09a'}, 'enable_sha256': '35b7ce1d5af8333d6720345bf6b6403e83f383f41a3a52a16d6a2f433ad45ce3', 'defaults': {'schema': 1, 'input': '/dev/input/event0', 'corner': 'top-left', 'corner_size': 24, 'hold_seconds': 8, 'motion_tolerance': 10, 'swap_xy': False, 'invert_x': False, 'invert_y': False}, 'host_validation': True, 'target_validation': 'Pending exact-hook test and cold-boot verification.', 'feature': 'adock-profile-v0.1.2', 'mcu_diagnostics': '0.1.6', 'dock3_heads': '0.1.0', 'dock3_tools': '0.1.0', 'manual_filament': '0.1.2', 'dock2_motion': '0.1.1'}
ROOT=Path('/userdata/u1x8-kiosk-v0.1.0')
BASE=Path('/oem/u1x8-boot')
ENABLE=Path('/etc/init.d/S99u1x8ui')
LOCK=Path('/run/u1x8-boot.lock')
DISABLED_TEXT='U1X8_BOOT_DISABLED_V0.2.5\n'
HTTP = build_opener(ProxyHandler({}))
KLIPPER_QUERY = 'http://127.0.0.1:7125/printer/objects/query?webhooks=state'


def sha(data):return hashlib.sha256(data).hexdigest()


def atomic_json(path,value):
    fd,name=tempfile.mkstemp(prefix='.boot-',dir=path.parent)
    try:
        with os.fdopen(fd,'w') as stream:
            os.fchmod(stream.fileno(),0o600);json.dump(value,stream,indent=2);stream.write('\n');stream.flush();os.fsync(stream.fileno())
        os.replace(name,path)
    finally:
        if os.path.exists(name):os.unlink(name)


def checked_bytes(path):
    if path.is_symlink() or not path.is_file():raise RuntimeError('Expected regular file: '+str(path))
    return path.read_bytes()


def verify(root,enabled):
    if sha(checked_bytes(enabled))!=INFO['enable_sha256']:raise RuntimeError('UI enable file differs from the known manager service')
    for name,digest in INFO['runtime_sha256'].items():
        if sha(checked_bytes(root/name))!=digest:raise RuntimeError('Unrecognized UI component: '+name)
    proof=json.loads(checked_bytes(root/'switcher-state/boot-qualification.json'))
    config=dict(INFO['defaults']);path=root/'switcher-config.json'
    if path.exists():
        value=json.loads(checked_bytes(path))
        if not isinstance(value,dict) or set(value)-set(config) or value.get('schema')!=1:
            raise RuntimeError('Unexpected UI configuration')
        config.update(value)
    digest=sha(json.dumps(config,sort_keys=True,separators=(',',':')).encode())
    if (proof.get('revision')!=INFO['manager_revision'] or proof.get('host_validation') is not False
        or not all(proof.get(k) is True for k in ('react_ready','stock_restored','gesture_returned'))
        or proof.get('config_sha256')!=digest):raise RuntimeError('Saved target qualification does not match current UI configuration')


def command(root,args,runner):
    result=runner([sys.executable,str(root/'u1x8_switch.py'),*args],stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True,timeout=15,check=False)
    output=result.stdout or ''
    try:value=json.loads(output)
    except ValueError:value=None
    return value if isinstance(value,dict) and value.get('ok') is True else None,output,result.returncode


def klipper_state():
    with HTTP.open(KLIPPER_QUERY, timeout=2) as response:
        return json.load(response)['result']['status']['webhooks']['state']


def wait_for_klipper(read_state, clock, disabled, emit, timeout):
    deadline = clock.monotonic() + timeout
    ready_since = None
    detail = 'Moonraker has not returned Klipper status'
    while clock.monotonic() < deadline:
        if disabled():
            return
        try:
            state = read_state()
        except (OSError, ValueError, KeyError, TypeError):
            state = None
        now = clock.monotonic()
        if state == 'ready':
            if ready_since is None:
                ready_since = now
            if now - ready_since >= 3 and now < deadline:
                return
            detail = 'Waiting for 3 seconds of stable Klipper ready status'
        else:
            ready_since = None
            detail = 'Waiting for Klipper webhooks.state=ready; last state: ' + repr(state)
        emit('WAIT_KLIPPER', detail)
        clock.sleep(1)
    raise RuntimeError('Timed out waiting for Klipper readiness. ' + detail)


def bootstrap(root=ROOT,base=BASE,enabled=ENABLE,lock=LOCK,proc=Path('/proc'),
              runner=subprocess.run,clock=time,files_timeout=180,ready_timeout=135,token=None,
              state_reader=klipper_state,klipper_timeout=120):
    root,base,enabled,lock=map(Path,(root,base,enabled,lock));base.mkdir(mode=0o700,parents=True,exist_ok=True)
    token=token or os.environ.get('U1X8_BOOT_TEST_TOKEN','')
    manual=bool(re.fullmatch('[0-9a-f]{32}',token))
    if not manual:token=uuid.uuid4().hex
    source='manual-hook-test' if manual else 'S90lmd'
    boot_id=(proc/'sys/kernel/random/boot_id').read_text().strip()
    logger=logging.getLogger('u1x8-boot-'+token);logger.setLevel(logging.INFO);logger.propagate=False
    handler=RotatingFileHandler(base/'boot.log',maxBytes=131072,backupCount=2)
    handler.setFormatter(logging.Formatter('%(asctime)s %(message)s'));logger.addHandler(handler)
    previous=None
    def emit(stage,detail='',manager=None):
        nonlocal previous
        key=(stage,detail,json.dumps(manager,sort_keys=True))
        if key==previous:return
        previous=key
        value={'revision':INFO['revision'],'boot_id':boot_id,'source':source,'token':token,
            'pid':os.getpid(),'uptime':(proc/'uptime').read_text().strip(),'stage':stage,'detail':detail,'manager':manager}
        atomic_json(base/'boot-status.json',value)
        logger.info('boot_id=%s source=%s stage=%s %s',boot_id,source,stage,detail)
    def disabled():return (base/'disabled').exists() or not enabled.exists()
    fd=None
    try:
        fd=os.open(lock,os.O_CREAT|os.O_RDWR|getattr(os,'O_NOFOLLOW',0),0o600)
        os.fchmod(fd,0o600)
        try:fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            logger.info('boot_id=%s source=%s another bootstrap already holds the lock',boot_id,source);return 0
        emit('ENTERED','Existing S90lmd bootstrap path entered')
        deadline=clock.monotonic()+files_timeout
        needed=list(INFO['runtime_sha256'])+['switcher-state/boot-qualification.json']
        while True:
            if disabled():emit('DISABLED','UI startup flag absent or bootstrap disabled');return 0
            missing=[name for name in needed if not (root/name).is_file()]
            if not missing:break
            if clock.monotonic()>=deadline:raise RuntimeError('Timed out waiting for /userdata UI files: '+', '.join(missing))
            emit('WAIT_FILES',', '.join(missing));clock.sleep(1)
        verify(root,enabled)
        current,_,_=command(root,['status'],runner)
        if current is not None:
            emit('ALREADY_RUNNING','Existing manager preserved; mode='+str(current.get('mode')),current);return 0
        wait_for_klipper(state_reader, clock, disabled, emit, klipper_timeout)
        if disabled():emit('DISABLED','UI startup disabled before manager start');return 0
        emit('STARTING_MANAGER','Requesting the existing start --boot path')
        current,output,returncode=command(root,['start','--boot'],runner)
        if current is None:
            # Another startup caller may have won the native manager flock.
            current,_,_=command(root,['status'],runner)
            if current is None:raise RuntimeError('Manager start failed (exit '+str(returncode)+'): '+output[-2000:])
        deadline=clock.monotonic()+ready_timeout
        while True:
            if disabled():emit('DISABLED','Startup disabled; running manager left unchanged',current);return 0
            if current is not None:
                mode=current.get('mode');error=current.get('last_error')
                if mode=='react':emit('REACT_READY','Manager reports React ready; physical LCD check remains external',current);return 0
                if mode=='recovery-error' or (mode=='stock' and error):
                    emit('STOCK_RETAINED',str(error),current);return 1
            if clock.monotonic()>=deadline:raise RuntimeError('Manager did not reach React within boot readiness deadline; inspect native switcher logs')
            emit('WAIT_READY','Waiting for the existing GUI/printer readiness guards',current)
            clock.sleep(2);current,_,_=command(root,['status'],runner)
    except (OSError,RuntimeError,ValueError,KeyError,subprocess.SubprocessError) as exc:
        emit('FAILED',str(exc));return 1
    finally:
        if fd is not None:os.close(fd)
        logger.removeHandler(handler);handler.close()


if __name__=='__main__':
    if os.geteuid()!=0:raise SystemExit('Run as root')
    raise SystemExit(bootstrap())
