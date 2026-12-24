#!/usr/bin/env python3
"""U1X8 persistent display switcher. Stock GUI and lmd remain installed.

Only display ownership is switched. React printer controls remain a demo.
Boot enablement requires a real React -> stock -> gesture -> React round trip.
"""
import argparse
import fcntl
import hashlib
import json
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import re
import select
import signal
import socket
import stat
import subprocess
import sys
import time
import uuid

import kiosk_common as common
from kiosk_hardware import Touch, identity, same_process, stock_gui
from kiosk_recovery import atomic_json
from switch_gesture import ReturnGesture, StockTouchMonitor

ROOT = Path(__file__).resolve().parent
RUN = Path('/run/u1x8-switcher')
INIT = Path('/etc/init.d/S99u1x8ui')
REVISION = 'display-switcher-v0.2.0'
LIFECYCLE_FIX = 'worker-disconnect-v0.2.2'
IDLE_STATES = {'standby', 'complete', 'cancelled', 'error'}
DISPLAY_STATES = IDLE_STATES | {'printing', 'paused'}
PRINTING_DISPLAY = 'managed-printing-display-v0.4.2'
DEFAULTS = {'schema': 1, 'input': '/dev/input/event0', 'corner': 'top-left',
    'corner_size': 24, 'hold_seconds': 8, 'motion_tolerance': 10,
    'swap_xy': False, 'invert_x': False, 'invert_y': False}


def load_config(root):
    path = root / 'switcher-config.json'
    config = dict(DEFAULTS)
    if path.exists():
        data = json.loads(path.read_text())
        if not isinstance(data, dict) or set(data) - set(DEFAULTS) or data.get('schema') != 1:
            raise RuntimeError('Unexpected switcher configuration')
        config.update(data)
    if config['input'] != '/dev/input/event0':
        raise RuntimeError('Only the verified U1 touchscreen is supported')
    ReturnGesture(config['corner'], config['corner_size'], config['hold_seconds'], config['motion_tolerance'])
    return config


def printer_state():
    with common.HTTP.open('http://127.0.0.1:7125/printer/objects/query?print_stats=state', timeout=2) as response:
        return json.load(response)['result']['status']['print_stats']['state']


def config_digest(config):
    return hashlib.sha256(json.dumps(config,sort_keys=True,separators=(',',':')).encode()).hexdigest()


def init_script(root):
    # The installed root is fixed by the installer; reject shell metacharacters.
    text = str(root)
    if any(c not in '/abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-' for c in text):
        raise RuntimeError('Unsupported runtime path for boot service')
    return ('#!/bin/sh\n# U1X8 display switcher v0.2.0; stock startup scripts are unchanged.\n'
        'case "$1" in\n'
        '  start) /usr/bin/python3 ' + text + '/u1x8_switch.py start --boot ;;\n'
        '  stop) /usr/bin/python3 ' + text + '/u1x8_switch.py stop ;;\n'
        '  restart) /usr/bin/python3 ' + text + '/u1x8_switch.py stop && /usr/bin/python3 ' + text + '/u1x8_switch.py start ;;\n'
        '  status) /usr/bin/python3 ' + text + '/u1x8_switch.py status ;;\n'
        '  *) echo "Usage: $0 {start|stop|restart|status}"; exit 1 ;;\n'
        'esac\n').encode()


def boot_supported(etc=Path('/etc')):
    inittab, rcs = etc / 'inittab', etc / 'init.d/rcS'
    if not inittab.is_file() or not rcs.is_file():
        return False
    first = '\n'.join(line for line in inittab.read_text(errors='replace').splitlines() if not line.lstrip().startswith('#'))
    second = '\n'.join(line.split('#',1)[0] for line in rcs.read_text(errors='replace').splitlines())
    return bool(re.search(r'(?m)^[^\n]*:sysinit:/etc/init.d/rcS(?:\s|$)',first)
        and re.search(r'\bfor\b[^\n]*\bin\s+/etc/init\.d/S\?\?\*',second)
        and re.search(r'\bstart\b',second))


def atomic_bytes(path, content, mode=0o644):
    import tempfile
    fd, temporary = tempfile.mkstemp(prefix='.' + path.name, dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(content); stream.flush(); os.fchmod(stream.fileno(), mode); os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.lexists(temporary):
            os.unlink(temporary)


def enable_boot(root, proof, init=INIT, etc=Path('/etc')):
    required = ('react_ready', 'stock_restored', 'gesture_returned')
    if proof.get('host_validation') is not False or not all(proof.get(k) for k in required):
        raise RuntimeError('A target React -> stock -> gesture -> React test must pass before boot enablement')
    if proof.get('revision') != REVISION:
        raise RuntimeError('Boot qualification belongs to another switcher revision')
    if proof.get('config_sha256') != config_digest(load_config(root)):
        raise RuntimeError('Gesture configuration changed after qualification; restart and test the round trip again')
    if not boot_supported(etc):
        raise RuntimeError('Unrecognized boot sequence; manual switching remains available')
    expected = init_script(root)
    if os.path.lexists(init):
        if init.is_symlink() or init.read_bytes() != expected:
            raise RuntimeError('Boot service path contains another file; no boot changes made')
    state_dir = root / 'switcher-state'; state_dir.mkdir(mode=0o700,exist_ok=True)
    atomic_json(state_dir / 'boot-qualification.json',proof)
    if not init.exists(): atomic_bytes(init, expected, 0o755)
    return True


def disable_boot(root, init=INIT):
    if os.path.lexists(init):
        if init.is_symlink() or init.read_bytes() != init_script(root):
            raise RuntimeError('Unrecognized boot service; leaving it unchanged')
        init.unlink()


def exchange(run, command):
    client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    client.settimeout(5)
    try:
        client.connect(str(run / 'control.sock'))
        client.sendall((json.dumps({'command': command}) + '\n').encode())
        data = b''
        while b'\n' not in data:
            block = client.recv(4096)
            if not block:
                raise RuntimeError('Display manager closed the control connection')
            data += block
            if len(data) > 16384:
                raise RuntimeError('Unexpected display-manager reply')
        result = json.loads(data.split(b'\n', 1)[0])
        if not result.get('ok'):
            raise RuntimeError(result.get('error', 'Display request failed'))
        return result
    finally:
        client.close()


class DisplayManager:
    def __init__(self, root=ROOT, run=RUN, boot=False, qualify=False,
                 state_reader=printer_state, monitor_factory=None, worker_factory=None,
                 boot_enabler=enable_boot, host_validation=False):
        self.root, self.run = Path(root).resolve(), Path(run)
        self.config = load_config(self.root)
        self.state_reader, self.monitor_factory = state_reader, monitor_factory
        self.worker_factory, self.boot_enabler = worker_factory, boot_enabler
        self.host_validation = host_validation
        self.state_dir = self.root / 'switcher-state'
        self.state_dir.mkdir(mode=0o700, exist_ok=True)
        self.logger = logging.getLogger('u1x8-switcher-' + str(id(self)))
        self.logger.setLevel(logging.INFO); self.logger.propagate = False
        handler = RotatingFileHandler(self.state_dir / 'switcher.log', maxBytes=262144, backupCount=2)
        handler.setFormatter(logging.Formatter('%(asctime)s %(levelname)s %(message)s'))
        self.logger.addHandler(handler)
        self.mode = 'stock'; self.error = None; self.stop_requested = False
        self.worker = self.channel = self.worker_log = self.monitor = None
        self.worker_buffer = b''; self.worker_eof = False
        self.finished = None; self.session_id = None
        self.recovery_path = None
        self.request_source = None; self.start_source = None
        self.started = self.last_ping = self.last_heartbeat = 0
        self.next_touch = self.next_print = 0
        self.qualify = qualify
        self.initial_request = not boot
        self.boot_pending = boot
        self.boot_deadline = time.monotonic() + 120 if boot else None
        self.gui_stable = None
        self.proof = {'revision': REVISION, 'host_validation': host_validation,
            'config_sha256': config_digest(self.config),
            'react_ready': False, 'stock_restored': False, 'gesture_returned': False,
            'autostart_enabled': False}
        if boot:
            try:
                saved = json.loads((self.state_dir / 'boot-qualification.json').read_text())
                if saved.get('revision') != REVISION or saved.get('config_sha256') != config_digest(self.config) or saved.get('host_validation') is not False or not all(saved.get(k) for k in ('react_ready','stock_restored','gesture_returned')):
                    raise RuntimeError('Boot qualification does not match the current gesture configuration')
            except (OSError,ValueError,RuntimeError) as exc:
                self.boot_pending = False; self.error = 'Stock retained: '+str(exc)
                self.logger.warning(self.error)
        self.server = self.lock = None

    def status(self):
        gesture = ReturnGesture(self.config['corner'], self.config['corner_size'],
            self.config['hold_seconds'], self.config['motion_tolerance'])
        return {'revision': REVISION, 'lifecycle_fix': LIFECYCLE_FIX, 'mode': self.mode,
            'worker_pid': self.worker.pid if self.worker else None,
            'last_error': self.error, 'boot_enabled': INIT.exists(),
            'printing_display': PRINTING_DISPLAY, 'printing_performance_validated': False,
            'gesture': {'corner': self.config['corner'], 'seconds': self.config['hold_seconds'],
                'release_to_activate': gesture.release_to_activate,
                'size_pixels': self.config['corner_size'],
                'bounds_xyxy_exclusive': gesture.bounds(),
                'motion_tolerance_pixels': self.config['motion_tolerance']},
            'qualification': dict(self.proof), 'demo': True}

    def publish(self):
        atomic_json(self.state_dir / 'status.json', self.status())
        atomic_json(self.state_dir / 'qualification.json', self.proof)

    def setup(self):
        self.run.mkdir(mode=0o700, parents=True, exist_ok=True)
        if self.run.is_symlink() or stat.S_IMODE(self.run.stat().st_mode) & 0o077:
            raise RuntimeError('Display control directory must be private')
        self.lock = (self.run / 'manager.lock').open('a+')
        fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        endpoint = self.run / 'control.sock'
        if os.path.lexists(endpoint):
            if not stat.S_ISSOCK(endpoint.lstat().st_mode):
                raise RuntimeError('Control socket path contains another file')
            endpoint.unlink()
        self.server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.server.bind(str(endpoint)); endpoint.chmod(0o600)
        self.socket_identity = (endpoint.stat().st_dev, endpoint.stat().st_ino)
        self.server.listen(4); self.server.setblocking(False)
        atomic_json(self.run / 'manager.json', {'identity': identity(os.getpid()), 'root': str(self.root)})
        self.publish(); self.logger.info('Display manager started; stock supervision unchanged')

    def make_monitor(self):
        if self.monitor_factory:
            return self.monitor_factory()
        options = argparse.Namespace(swap_xy=self.config['swap_xy'], invert_x=self.config['invert_x'], invert_y=self.config['invert_y'])
        touch = Touch(self.config['input'], options)
        gesture = ReturnGesture(self.config['corner'], self.config['corner_size'],
            self.config['hold_seconds'], self.config['motion_tolerance'])
        return StockTouchMonitor(touch, gesture)

    def close_monitor(self):
        if self.monitor:
            self.monitor.close(); self.monitor = None

    def send(self, command):
        if self.channel and not self.worker_eof:
            try:
                self.channel.sendall(command.encode() + b'\n')
            except (BrokenPipeError, BlockingIOError, OSError):
                pass  # Worker EOF/death recovery is independently supervised.

    def request_react(self, source='cli'):
        if self.worker:
            return
        if self.mode == 'recovery-error':
            raise RuntimeError('Resolve the recorded stock-screen recovery error first')
        state = self.state_reader()
        if state not in DISPLAY_STATES:
            raise RuntimeError('Stock UI retained while printer state is ' + repr(state))
        self.close_monitor()
        parent, child = socket.socketpair()
        self.session_id = uuid.uuid4().hex
        self.finished = None; self.worker_buffer = b''; self.worker_eof = False
        self.request_source = None
        self.recovery_path = None
        self.start_source = source
        try:
            if self.worker_factory:
                self.worker = self.worker_factory(child, self.session_id)
            else:
                self.worker_log = (self.root / 'kiosk-results/managed-session.log').open('wb')
                command = [sys.executable, str(self.root / 'u1x8_kiosk.py'), 'run',
                    '--managed-fd', str(child.fileno()), '--session-id', self.session_id]
                for option, enabled in (('--swap-xy', self.config['swap_xy']), ('--invert-x', self.config['invert_x']), ('--invert-y', self.config['invert_y'])):
                    if enabled: command.append(option)
                self.worker = subprocess.Popen(command, pass_fds=(child.fileno(),), stdin=subprocess.DEVNULL,
                    stdout=self.worker_log, stderr=subprocess.STDOUT, start_new_session=True, close_fds=True)
            self.channel = parent; self.channel.setblocking(False)
            self.started = self.last_ping = self.last_heartbeat = time.monotonic()
            self.mode = 'starting-react'; self.error = None
            self.send('PING'); self.publish()
            self.logger.info('Starting React; source=%s', source)
        except BaseException:
            parent.close()
            if self.worker_log: self.worker_log.close(); self.worker_log = None
            raise
        finally:
            child.close()

    def request_stock(self, source='cli'):
        self.boot_pending = False
        if self.worker:
            self.request_source = source; self.mode = 'restoring-stock'
            self.send('STOCK'); self.publish()

    def received(self, event):
        kind = event.get('event')
        if kind == 'ready':
            metrics = event.get('metrics', {})
            if metrics.get('viewport') != [480, 320] or metrics.get('screen') != [480, 320] or metrics.get('dpr') != 1:
                raise RuntimeError('Managed worker reported an unexpected display')
            self.mode = 'react'; self.last_heartbeat = time.monotonic()
            self.proof['react_ready'] = True
            if self.start_source == 'gesture' and self.proof['stock_restored']:
                self.proof['gesture_returned'] = True
                self.logger.info('Target round trip passed; boot enable command is now available')
            self.publish(); self.logger.info('React ready on native 480x320 display')
        elif kind == 'heartbeat':
            self.last_heartbeat = time.monotonic()
        elif kind == 'finished':
            self.finished = event
        elif kind == 'recovery_armed':
            path = Path(event['path']).resolve()
            if path.parent.parent != self.root or not path.parent.name.startswith('.trial-') or path.name != 'recovery.json':
                raise RuntimeError('Unexpected worker recovery path')
            self.recovery_path = path
        else:
            raise RuntimeError('Unexpected managed worker notification')

    def read_worker(self):
        if not self.channel or self.worker_eof:
            return
        while True:
            try: block = self.channel.recv(4096)
            except BlockingIOError: break
            except (ConnectionResetError, BrokenPipeError):
                # A worker can close with unread manager PINGs after sending
                # its final report. Reap it and verify recovery separately.
                self.worker_eof = True
                break
            if not block:
                self.worker_eof = True
                break
            self.worker_buffer += block
            if len(self.worker_buffer) > 32768:
                raise RuntimeError('Managed worker notification overflow')
            while b'\n' in self.worker_buffer:
                line, self.worker_buffer = self.worker_buffer.split(b'\n', 1)
                self.received(json.loads(line))

    def reap_worker(self):
        if not self.worker or self.worker.poll() is None:
            return
        self.read_worker()
        result = self.finished
        if result is None:
            try:
                report = json.loads((self.root / 'kiosk-results/report.json').read_text())
                if report.get('manager_session') == self.session_id:
                    result = {'result': report['result'], 'reason': report.get('reason'),
                        'stock_restore_ok': report.get('stock_restore_ok')}
            except (OSError, ValueError, KeyError): pass
        restored = bool(result and result.get('stock_restore_ok'))
        expected = bool(result and result.get('result') in ('STOCK', 'STOPPED') and restored)
        if expected:
            self.mode = 'stock'
            if self.proof['react_ready'] and result.get('result') == 'STOCK' and (self.request_source == 'cli' or result.get('reason') == 'react_button'):
                self.proof['stock_restored'] = True
            self.logger.info('Stock screen restored; reason=%s', result.get('reason'))
        else:
            # A dead worker's independent guard may still be restoring stock.
            # Do not launch another display session while recovery is uncertain.
            self.mode = 'stock' if restored or self.recovery_path is None else 'recovery-error'
            self.error = 'React session ended unexpectedly; inspect kiosk-results/report.json and switcher-state/switcher.log'
            self.logger.error(self.error)
        self.worker.wait()
        self.channel.close(); self.channel = self.worker = None
        if self.worker_log: self.worker_log.close(); self.worker_log = None
        self.publish()

    def handle_client(self):
        connection, _ = self.server.accept()
        connection.settimeout(.3)
        try:
            request = b''
            while b'\n' not in request:
                block = connection.recv(1024)
                if not block or len(request) + len(block) > 4096:
                    raise RuntimeError('Invalid display control request')
                request += block
            action = json.loads(request.split(b'\n', 1)[0]).get('command')
            if action == 'react': self.request_react('cli')
            elif action == 'stock': self.request_stock('cli')
            elif action == 'stop':
                self.stop_requested = True; self.request_stock('service_stop')
            elif action == 'enable':
                self.boot_enabler(self.root, self.proof); self.proof['autostart_enabled'] = True; self.publish()
            elif action == 'disable':
                disable_boot(self.root); self.proof['autostart_enabled'] = False; self.publish()
            elif action != 'status': raise RuntimeError('Unknown display control command')
            result = {'ok': True, **self.status()}
        except (RuntimeError, OSError, ValueError, AttributeError) as exc:
            result = {'ok': False, 'error': str(exc)}
        try: connection.sendall((json.dumps(result) + '\n').encode())
        except OSError: pass
        finally: connection.close()

    def tick(self):
        now = time.monotonic()
        self.reap_worker()
        if self.mode == 'recovery-error' and self.recovery_path:
            try:
                recovered = json.loads((self.recovery_path.parent / 'watchdog-result.json').read_text())
                if recovered.get('recovered'):
                    self.mode = 'stock'
                    self.error = 'Worker failed; independent watchdog restored stock. Boot qualification was not advanced.'
                    self.logger.warning(self.error); self.publish()
            except (OSError, ValueError): pass
        if self.worker:
            if now - self.last_ping >= 1:
                self.send('PING'); self.last_ping = now
            limit = 65 if self.mode == 'starting-react' else 20
            if now - self.last_heartbeat > limit:
                self.error = 'Display worker heartbeat expired'; self.request_stock('worker_timeout')
                if now - self.last_heartbeat > limit + 5:
                    self.worker.terminate()
            if self.mode == 'react' and now >= self.next_print:
                self.next_print = now + 5
                try:
                    state = self.state_reader()
                    if state not in DISPLAY_STATES:
                        self.error = 'Stock UI selected because printer state is unsupported: ' + repr(state)
                        self.request_stock('printer_guard')
                except (OSError, ValueError, KeyError) as exc:
                    self.error = 'Printer state unavailable: ' + str(exc)
                    self.request_stock('printer_guard')
        elif self.mode == 'stock' and now >= self.next_touch and not self.stop_requested:
            if self.monitor is None:
                try: self.monitor = self.make_monitor()
                except (OSError, RuntimeError) as exc:
                    self.next_touch = now + 5; self.logger.warning('Return gesture unavailable: %s', exc)
            if self.monitor:
                try:
                    if self.monitor.poll(): self.request_react('gesture')
                except (OSError, RuntimeError, ValueError, KeyError) as exc:
                    self.close_monitor(); self.next_touch = now + 5
                    self.error = str(exc); self.logger.warning('Gesture/start request: %s', exc); self.publish()
        if self.boot_pending and not self.worker:
            if now > self.boot_deadline:
                self.boot_pending = False; self.logger.warning('Boot readiness timed out; stock remains selected')
            elif now >= self.next_print:
                self.next_print = now + 2
                try:
                    gui = stock_gui()
                    ready = bool(gui) and all(p['state'] not in ('T', 't') for p in gui)
                    if ready and self.state_reader() in IDLE_STATES:
                        if self.gui_stable is None: self.gui_stable = now
                        elif now - self.gui_stable >= 3:
                            self.boot_pending = False; self.request_react('boot')
                    else: self.gui_stable = None
                except (OSError, RuntimeError, ValueError, KeyError): self.gui_stable = None

    def shutdown(self):
        self.stop_requested = True; self.boot_pending = False
        self.close_monitor()
        if self.worker:
            self.send('STOCK')
            try: self.worker.wait(timeout=12)
            except subprocess.TimeoutExpired:
                self.worker.terminate()
                try: self.worker.wait(timeout=7)
                except subprocess.TimeoutExpired: self.worker.kill(); self.worker.wait(timeout=3)
            self.reap_worker()
        recovery_deadline = time.monotonic()+10
        while self.mode == 'recovery-error' and self.recovery_path and time.monotonic()<recovery_deadline:
            self.tick();time.sleep(.1)
        if self.server:
            self.server.close()
            endpoint = self.run / 'control.sock'
            if endpoint.is_socket() and (endpoint.stat().st_dev, endpoint.stat().st_ino) == self.socket_identity:
                endpoint.unlink()
        if self.mode != 'recovery-error': self.mode = 'stopped'
        self.publish()
        if self.lock: self.lock.close()
        for handler in list(self.logger.handlers): handler.close(); self.logger.removeHandler(handler)

    def serve(self):
        self.setup()
        if self.initial_request:
            try: self.request_react('qualification' if self.qualify else 'start')
            except (OSError, RuntimeError, ValueError, KeyError) as exc:
                self.error = str(exc); self.logger.warning('Stock retained: %s', exc); self.publish()
        try:
            while not self.stop_requested:
                descriptors = [self.server]
                if self.channel and not self.worker_eof: descriptors.append(self.channel)
                if self.monitor: descriptors.append(self.monitor.touch.fd)
                ready, _, _ = select.select(descriptors, [], [], .2)
                if self.server in ready: self.handle_client()
                if self.channel and not self.worker_eof and self.channel in ready: self.read_worker()
                self.tick()
        except BaseException as exc:
            self.error = 'Display manager error: ' + str(exc)
            self.logger.exception('Display manager is stopping after an error')
            raise
        finally:
            self.shutdown()


def start_service(root=ROOT, run=RUN, boot=False, qualify=False):
    load_config(root)
    try:
        current = exchange(run, 'status')
        if qualify:
            raise RuntimeError('Display manager is already running; stop it before starting qualification')
        print(json.dumps(current, indent=2)); return
    except (FileNotFoundError, ConnectionRefusedError): pass
    if not boot:
        gui = stock_gui()
        if not gui or any(p['state'] in ('T','t') for p in gui) or os.path.lexists('/run/seatd.sock'):
            raise RuntimeError('Wait for a running stock GUI and completed display-session recovery before starting the manager')
    command = [sys.executable, str(root / 'u1x8_switch.py'), 'serve']
    if boot: command.append('--boot')
    if qualify: command.append('--qualify')
    state_dir = root / 'switcher-state'; state_dir.mkdir(mode=0o700, exist_ok=True)
    with (state_dir / 'manager-start.log').open('wb') as error_log:
        process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=error_log,
            stderr=error_log, start_new_session=True, close_fds=True)
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError('Display manager exited during startup (exit ' + str(process.returncode)
                + '); inspect switcher-state/manager-start.log')
        try:
            current = exchange(run, 'status'); print(json.dumps(current, indent=2)); return
        except (OSError, RuntimeError): time.sleep(.1)
    raise RuntimeError('Display manager did not start; inspect switcher-state/manager-start.log and switcher.log')


def main():
    import platform
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=('start', 'serve', 'stop', 'status', 'stock', 'react', 'enable', 'disable'))
    parser.add_argument('--boot', action='store_true')
    parser.add_argument('--qualify', action='store_true')
    args = parser.parse_args()
    if os.geteuid() != 0 or platform.machine().lower() not in ('aarch64', 'arm64'):
        raise RuntimeError('Run as root on the ARM64 U1')
    if args.command == 'start':
        start_service(boot=args.boot, qualify=args.qualify); return 0
    if args.command == 'serve':
        manager = DisplayManager(boot=args.boot, qualify=args.qualify)
        for signum in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
            signal.signal(signum, lambda *_: setattr(manager, 'stop_requested', True))
        manager.serve(); return 0
    if args.command == 'disable':
        try: exchange(RUN,'disable')
        except (FileNotFoundError,ConnectionRefusedError): disable_boot(ROOT)
        print('Boot startup disabled. Use stock or stop to leave the current React session.')
        return 0
    try: result = exchange(RUN, args.command)
    except (FileNotFoundError, ConnectionRefusedError):
        if args.command in ('stop', 'status'):
            print('Display manager is not running.'); return 0
        raise RuntimeError('Start the display manager first')
    print(json.dumps(result, indent=2))
    if args.command == 'stop':
        deadline = time.monotonic() + 35
        while time.monotonic() < deadline:
            active=(RUN/'control.sock').exists()
            with (RUN/'manager.lock').open('a+') as lock:
                try: fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
                except BlockingIOError: active=True
            if not active:break
            time.sleep(.1)
        else: raise RuntimeError('Display manager has not finished stock restoration')
        final=json.loads((ROOT/'switcher-state/status.json').read_text())
        if final.get('mode')=='recovery-error':raise RuntimeError('Stock restoration needs attention; inspect kiosk-results/report.json')
    return 0


if __name__ == '__main__':
    try: raise SystemExit(main())
    except (OSError, RuntimeError, ValueError, KeyError) as exc:
        print('FAIL:', exc, flush=True); raise SystemExit(1)
