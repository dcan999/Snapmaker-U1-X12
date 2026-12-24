"""Switch the X12 fixture guard from the managed touchscreen."""
import fcntl
import hashlib
import json
import os
import stat
import subprocess
import tempfile
import threading
import time
from contextlib import ExitStack
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, ProxyHandler, build_opener

from case_led import ObjectPairs


API = '/api/u1x12/stock-mode'
FIRMWARE = '2.0.0.205_20260914173503'
PRIMARY = Path('/userdata/u1x12-primary-optional-v0.1.0')
FIXED = Path('/userdata/u1x8-fixed-dock-test-v0.1.0')
BACKUPS = Path('/userdata/u1x12-stock-mode-v0.1.0')
SERVICE = Path('/etc/init.d/S60klipper')
LOCKS = (Path('/run/u1x12-hardware-update.lock'), Path('/run/u1x8-boot.lock'))
PREVIEW = 'u1x8_adock_preview'
GUARD = 'u1x8_adock_y_guard'
DOCK = 'u1x12_dock_motion'
STOCK = ('extruder', 'extruder1', 'extruder2', 'extruder3')
MCUS = {'mcu', 'mcu e0', 'mcu e1', 'mcu e2', 'mcu e3'}
MODES = {'stock': 'raised_dry_run', 'aux-test': 'fixed_down'}
STATE_ERRORS = (OSError, ValueError, RuntimeError, KeyError, TypeError, AttributeError)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


# Reviewed file helpers and printer preflight are inserted here by the build.
def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def regular(path):
    if path.is_symlink() or not path.is_file():
        raise RuntimeError('Expected regular file: ' + str(path))
    return path.read_bytes()


def request(path, body=None):
    data = None if body is None else json.dumps(body).encode()
    from urllib.request import Request
    req = Request('http://127.0.0.1:7125' + path, data=data,
                  headers={'Content-Type': 'application/json'} if data is not None else {})
    with build_opener(ProxyHandler({}), NoRedirect()).open(req, timeout=8) as response:
        value = json.load(response)
    if 'error' in value or 'result' not in value:
        raise RuntimeError('Printer request failed: ' + str(value))
    return value['result']


def require_idle():
    info = request('/printer/info')
    if info.get('state') != 'ready' or info.get('software_version') != FIRMWARE:
        raise RuntimeError('Requires ready U1 firmware ' + FIRMWARE)
    if type(info.get('process_id')) is not int or info['process_id'] <= 0:
        raise RuntimeError('Cannot verify the running Klipper process ID')
    fields = {'print_stats': 'state', 'pause_resume': 'is_paused', 'virtual_sdcard': 'is_active',
              'machine_state_manager': 'main_state,action_code', 'idle_timeout': 'state',
              'heaters': 'available_heaters', 'toolhead': 'extruder,position'}
    fields.update({name: 'state,park_pin,active_pin,grab_valid_pin,activating_move' for name in STOCK})
    status = request('/printer/objects/query?' + urlencode(fields))['status']
    if (status['print_stats']['state'] not in ('standby', 'complete', 'cancelled', 'error')
            or status['pause_resume']['is_paused'] is not False
            or status['virtual_sdcard']['is_active'] is not False
            or status['machine_state_manager'].get('main_state') != 0
            or status['machine_state_manager'].get('action_code') != 0
            or status['idle_timeout']['state'] not in ('Ready', 'Idle')):
        raise RuntimeError('Finish/cancel printing and wait for the printer to become idle')
    if status['toolhead']['extruder'] not in STOCK:
        raise RuntimeError('Select a stock tool before switching modes.')
    for name in STOCK:
        value = status[name]
        if (value.get('state') != 'PARKED' or value.get('park_pin') is not True
                or value.get('active_pin') is not False or value.get('grab_valid_pin') is not False
                or value.get('activating_move') is not False):
            raise RuntimeError('Park all stock tools before switching modes. Check ' + name)
    heaters = status['heaters']['available_heaters']
    if not heaters:
        raise RuntimeError('Cannot verify heater targets')
    thermal = request('/printer/objects/query?' + urlencode({name: 'target' for name in heaters}))['status']
    if any(thermal.get(name, {}).get('target') != 0 for name in heaters):
        raise RuntimeError('Set every heater target to zero before switching modes')
    objects = set(request('/printer/objects/list')['objects'])
    if PREVIEW not in objects:
        raise RuntimeError('The existing AUX bench helper must already be loaded')
    bench = request('/printer/objects/query?' + PREVIEW)['status'][PREVIEW]
    if bench.get('armed') is not False or bench.get('simulated_tool') is not None:
        raise RuntimeError('Return any AUX tool and disarm the bench before switching modes')
    return info, status, objects, bench


def atomic_write(path, raw, mode=0o644, owner=None):
    fd, temporary = tempfile.mkstemp(prefix='.adock-', dir=str(path.parent))
    try:
        with os.fdopen(fd, 'wb') as stream:
            if owner is not None:
                os.fchown(stream.fileno(), *owner)
            os.fchmod(stream.fileno(), mode)
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.lexists(temporary):
            os.unlink(temporary)


def ready_info():
    info = request('/printer/info')
    if info.get('software_version') != FIRMWARE or info.get('state') != 'ready':
        raise RuntimeError('Wait for the U1 to become ready.')
    if type(info.get('process_id')) is not int or info['process_id'] <= 0:
        raise RuntimeError('Cannot verify the Klipper process.')
    return info


def read_config(info):
    """Read the exact mode markers and their owning primary update receipt."""
    receipt_path = PRIMARY / 'install.json'
    receipt_raw = regular(receipt_path)
    receipt = json.loads(receipt_raw)
    if receipt.get('version') != '0.1.0' or receipt.get('phase') != 'installed':
        raise RuntimeError('The primary-controller update receipt needs inspection.')
    main = Path(info['config_file']).resolve(strict=True)
    source = Path(info['klipper_path']) / 'klippy'
    if str(main) != receipt['main'] or source.resolve() != Path(receipt['source']).resolve():
        raise RuntimeError('The active Klipper configuration differs from the primary update.')

    primary_cfg = PRIMARY / 'primary.cfg'
    records = [r for r in receipt['records'] if r['path'] == str(primary_cfg)]
    if len(records) != 1 or records[0]['installed_sha256'] != sha(regular(primary_cfg)):
        raise RuntimeError('The primary-controller include needs inspection.')

    main_raw = regular(main)
    fixed_include = ('[include ' + str(FIXED / 'fixed-dock.cfg') + ']\n\n').encode()
    fixed_block = b'# U1X8 fixed-down ADock cold test\n' + fixed_include
    stock_block = fixed_block.replace(b'[include ', b'# U1-X12 stock mode: [include ', 1)
    primary_include = ('# U1-X12 optional primary AUX controllers\n'
                       '[include ' + str(primary_cfg) + ']\n\n').encode()
    if (b'\r' in main_raw or main_raw.count(fixed_include.splitlines()[0]) != 1
            or main_raw.count(primary_include) != 1):
        raise RuntimeError('The configured AUX include needs inspection.')
    blocks = {'stock': stock_block, 'aux-test': fixed_block}
    configured = [name for name, block in blocks.items() if main_raw.count(block) == 1]
    if len(configured) != 1 or receipt.get('mode') != configured[0]:
        raise RuntimeError('The fixture mode marker and saved mode disagree.')
    return main, main_raw, receipt_path, receipt_raw, receipt, blocks


def mode_status(info, objects=None, bench=None, restarted=False):
    _, _, _, _, receipt, _ = read_config(info)
    mode = receipt['mode']
    if objects is None:
        objects = set(request('/printer/objects/list')['objects'])
    if not MCUS.issubset(objects) or not {PREVIEW, DOCK}.issubset(objects):
        raise RuntimeError('Waiting for the four stock toolheads and dock controller.')
    fields = {DOCK: 'armed,busy'}
    if bench is None:
        fields[PREVIEW] = 'fixture_mode,armed,simulated_tool'
    if GUARD in objects:
        fields[GUARD] = 'active,ready,preparing_xy'
    status = request('/printer/objects/query?' + urlencode(fields))['status']
    if bench is None:
        bench = status[PREVIEW]
    if (bench.get('fixture_mode') != MODES[mode]
            or (GUARD in objects) != (mode == 'aux-test')
            or (mode == 'aux-test' and status[GUARD].get('active') is not True)):
        raise RuntimeError('Configured mode is awaiting a full Klipper restart.')

    dock = status[DOCK]
    problem = None
    if dock.get('busy') is not False:
        problem = 'Wait for the dock move to finish.'
    elif dock.get('armed') is not False:
        problem = 'Secure the dock and disable its motors in Dock Controls.'
    elif mode == 'aux-test' and status[GUARD].get('preparing_xy') is not False:
        problem = 'Wait for the AUX guard to finish preparing XY.'
    elif bench.get('armed') is not False or bench.get('simulated_tool') is not None:
        problem = 'Return the AUX tool and disarm the toolhead test.'
    if restarted and (problem or (mode == 'aux-test'
            and (status[GUARD].get('ready') is not False or status[GUARD].get('preparing_xy') is not False))):
        raise RuntimeError('Klipper returned with an unexpected dock or guard state.')
    return mode, problem


def lock_mode_update(stack):
    for path in LOCKS:
        fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        stack.callback(os.close, fd)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError('Wait for the current U1 update or startup to finish.') from None


def replace(path, raw):
    metadata = path.stat()
    atomic_write(path, raw, stat.S_IMODE(metadata.st_mode), (metadata.st_uid, metadata.st_gid))


def save_mode(info, source_mode, target_mode):
    main, raw, receipt_path, receipt_raw, receipt, blocks = read_config(info)
    if receipt['mode'] != source_mode:
        raise RuntimeError('The mode changed. Reopen Stock Mode and check the active setting.')
    BACKUPS.mkdir(mode=0o700, exist_ok=True)
    if BACKUPS.is_symlink() or BACKUPS.stat().st_uid != os.geteuid() or BACKUPS.stat().st_mode & 0o077:
        raise RuntimeError('The stock mode backup directory needs inspection.')
    backup = Path(tempfile.mkdtemp(prefix='before-', dir=BACKUPS))
    atomic_write(backup / 'printer.cfg', raw, 0o600)
    atomic_write(backup / 'primary-install.json', receipt_raw, 0o600)
    next_raw = raw.replace(blocks[source_mode], blocks[target_mode], 1)
    receipt['mode'] = target_mode
    next_receipt = (json.dumps(receipt, indent=2) + '\n').encode()

    with ExitStack() as undo:
        if regular(main) != raw or regular(receipt_path) != receipt_raw:
            raise RuntimeError('The printer configuration changed during preparation.')
        replace(main, next_raw)
        undo.callback(replace, main, raw)
        replace(receipt_path, next_receipt)
        undo.callback(replace, receipt_path, receipt_raw)
        if read_config(info)[4]['mode'] != target_mode:
            raise RuntimeError('Mode write failed validation.')
        os.sync()
        fresh, _, _, _ = require_idle()
        dock = request('/printer/objects/query?' + urlencode({DOCK: 'armed,busy'}))['status'][DOCK]
        if fresh['process_id'] != info['process_id'] or any(dock.get(k) is not False for k in ('armed', 'busy')):
            raise RuntimeError('The printer or dock state changed during preparation.')
        undo.pop_all()
    return backup


def change_mode(source_mode, target_mode):
    with ExitStack() as locks:
        lock_mode_update(locks)
        info, _, objects, bench = require_idle()
        mode, problem = mode_status(info, objects, bench)
        if mode != source_mode:
            raise RuntimeError('The active mode changed. Review the new status before retrying.')
        if problem:
            raise RuntimeError(problem)
        st = SERVICE.lstat()
        if (not stat.S_ISREG(st.st_mode) or st.st_uid != 0 or st.st_mode & 0o022):
            raise RuntimeError('The Klipper service script needs inspection.')
        backup = save_mode(info, source_mode, target_mode)
        try:
            result = subprocess.run(
                ['/bin/sh', str(SERVICE), 'restart'],
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, errors='replace', timeout=45, start_new_session=True,
            )
            if result.returncode:
                print(result.stdout[-2000:], flush=True)
                raise RuntimeError('Klipper service restart failed.')
            deadline = time.monotonic() + 60
            last = 'Waiting for a fresh Klipper process.'
            while time.monotonic() < deadline:
                try:
                    fresh = ready_info()
                    if fresh['process_id'] != info['process_id']:
                        active, _ = mode_status(fresh, restarted=True)
                        if active == target_mode:
                            return
                        last = 'Klipper returned in the previous mode.'
                except STATE_ERRORS as error:
                    last = str(error)
                time.sleep(1)
            raise RuntimeError(last)
        except (OSError, RuntimeError, subprocess.SubprocessError) as error:
            print(f'Stock Mode restart was not verified. Backup: {backup}. {error}', flush=True)
            raise RuntimeError(
                'Mode change unverified after restart. Check Fluidd or /oem/klippylogs/klippy.log.'
            ) from error


class StockMode:
    def __init__(self):
        self.lock = threading.Lock()
        self.job = {'busy': False, 'target': None, 'error': None}

    def status(self):
        with self.lock:
            job = dict(self.job)
        if job['busy']:
            return {'mode': job['source'], 'blocked': None, **job}
        try:
            mode, blocked = mode_status(ready_info())
        except STATE_ERRORS as error:
            mode, blocked = None, str(error)
        return {'mode': mode, 'blocked': blocked, **job}

    def start(self, motion_lock, source, target):
        if not motion_lock.acquire(blocking=False):
            return 'Finish the current printer or dock action.'
        with self.lock:
            self.job = {'busy': True, 'source': source, 'target': target, 'error': None}
            try:
                threading.Thread(
                    target=self.run, args=(motion_lock, source, target), name='u1x12-stock-mode',
                    daemon=False,
                ).start()
            except RuntimeError:
                self.job = {'busy': False, 'target': None, 'error': None}
                motion_lock.release()
                return 'Could not start the mode switch. Try again.'
        return None

    def run(self, motion_lock, source, target):
        error = None
        try:
            change_mode(source, target)
        except STATE_ERRORS as exc:
            error = str(exc)
        finally:
            with self.lock:
                self.job = {'busy': False, 'target': target, 'error': error}
                motion_lock.release()


stock_mode = StockMode()


class StockModeAPI:
    def do_GET(self):
        if self.path != API:
            return super().do_GET()
        origin_host = '127.0.0.1:' + str(self.server.server_port)
        if self.headers.get_all('Host') != [origin_host]:
            self.json_reply(403, {'error': 'Local touchscreen request required.'})
        elif not self.control or not self.control.managed:
            self.json_reply(409, {'error': 'Open the managed touchscreen.'})
        else:
            self.json_reply(200, stock_mode.status())

    def do_POST(self):
        if self.path != API:
            return super().do_POST()
        origin_host = '127.0.0.1:' + str(self.server.server_port)
        if (self.headers.get_all('Host') != [origin_host]
                or self.headers.get_all('Origin') != ['http://' + origin_host]
                or self.headers.get_all('X-U1X8-Action') != ['stock-mode']):
            self.json_reply(403, {'error': 'Same-origin touchscreen request required.'})
            return
        if not self.control or not self.control.managed or self.stock_mode_motion is None:
            self.json_reply(409, {'error': 'Open the managed touchscreen.'})
            return
        try:
            lengths = self.headers.get_all('Content-Length')
            length = int(lengths[0]) if lengths and len(lengths) == 1 else 0
            if (self.headers.get_all('Transfer-Encoding')
                    or self.headers.get_content_type() != 'application/json'
                    or not 1 <= length <= 160):
                raise ValueError('Invalid body headers')
            self.connection.settimeout(2)
            raw = self.rfile.read(length)
            pairs = json.loads(raw, object_pairs_hook=ObjectPairs)
            if len(raw) != length or not isinstance(pairs, ObjectPairs) or len(pairs) != 3:
                raise ValueError('Invalid body')
            value = dict(pairs)
            if set(value) != {'mode', 'from_mode', 'confirmed'} or value['confirmed'] is not True:
                raise ValueError('Confirmation required')
            source, target = value['from_mode'], value['mode']
            if source not in MODES or target not in MODES or target == source:
                raise ValueError('Unknown or identical mode')
        except (OSError, ValueError, TypeError):
            self.json_reply(400, {'error': 'Confirm a valid fixture mode change.'})
            return
        blocked = stock_mode.start(self.stock_mode_motion, source, target)
        self.json_reply(409 if blocked else 202, {'error': blocked} if blocked else {'accepted': True})
