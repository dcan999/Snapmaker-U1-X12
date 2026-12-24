#!/usr/bin/env python3
"""Run the verified paired dock controller for one attended X12 print."""

import argparse
import json
import os
from pathlib import Path
import pwd
import signal
import socket
import stat
import struct
import sys
import threading
import time
from uuid import uuid4

from can_dock_motion import (Dock, DockError, NODES, bus_session, check_dock_endpoint,
                             read_parked_pair, valid_id, validate)
from dock2_swap import PoweredDown, coordinates, request, save_json


DIRECTORY = Path('/run/u1x12-print')
ENDPOINT = DIRECTORY / 'docks.sock'
REPORT = Path('/userdata/u1x8-kiosk-v0.1.0/kiosk-results/u1x12-print-docks-last.json')
LIFT_STATUS = '/printer/u1x12_print/lift_status'
POLL = .15
MAX_MESSAGE = 4096
SPEED = 400
ACCEL = 1000


def receive(connection, residue, tick):
    while b'\n' not in residue:
        try:
            data = connection.recv(MAX_MESSAGE)
        except socket.timeout:
            tick()
            continue
        if not data:
            raise EOFError('Klipper closed the dock session.')
        residue += data
        if len(residue) > MAX_MESSAGE:
            raise DockError('The dock message exceeds the session protocol limit.')
    line, residue = residue.split(b'\n', 1)
    return json.loads(line), residue


def send(connection, value):
    connection.sendall(json.dumps(value, allow_nan=False, separators=(',', ':')).encode() + b'\n')


class PrintDocks:
    def __init__(self, dock, session, token):
        self.dock = dock
        self.iface, self.bus = session
        self.token = token
        self.hold = None
        self.results = []

    def ready(self, message):
        proof = request(LIFT_STATUS, timeout=.65)
        if (proof.get('ready') is not True or proof.get('session') != self.token
                or proof.get('step') != message['step'] or proof.get('action') != message['action']
                or proof.get('dock') != message.get('dock')):
            raise DockError(proof.get('reason') or 'Klipper lost the attended dock interlock.')

    def check_held(self):
        if self.hold is not None:
            self.hold.verify()

    def verify_up(self):
        if self.hold is not None:
            raise DockError('Finish raising the powered dock before checking both racks UP.')
        for bank, refs in self.dock.refs.items():
            if set(refs) != {'left', 'right'}:
                raise DockError(f'Run Home/Level on Dock {bank} in the touchscreen before printing.')
            drives, positions = read_parked_pair(self.dock, self.bus, bank, refs)
            if any(self.dock.settings_need_restore(drive) for drive in drives):
                raise DockError(f'Dock {bank} has pending drive settings recovery.')
            check_dock_endpoint(bank, drives, positions, {drive.node: refs[drive.side]['up'] for drive in drives})

    def lift(self, message):
        bank, action = message.get('dock'), message['action']
        if type(bank) is not int or bank not in NODES:
            raise DockError('Unknown dock for the lift request.')
        if action == 'DOWN':
            self.verify_up()
            self.hold = PoweredDown(self.dock, bank, self.bus)
        elif self.hold is None or self.hold.bank != bank:
            raise DockError('The UP request does not match the powered DOWN dock.')
        elif len(self.hold.drives) != 2:
            raise DockError('The dock has no verified powered pair.')
        cw = {side: self.dock.refs[bank][side].get('cw') for side in ('left', 'right')}
        if any(type(value) is not bool for value in cw.values()) or cw['left'] == cw['right']:
            raise DockError(f'Run Home/Level on Dock {bank} before the attended test.')
        command = {'dock': bank, 'action': 'go_' + action.lower(), 'side': 'both',
                   'client': self.token, 'id': uuid4().hex, 'speed': SPEED, 'accel': ACCEL, 'clear': True,
                   'down_cw': 'left' if cw['left'] else 'right'}
        validate(command)
        self.dock.pending = {'action': 'dock2_swap', 'dock': bank}
        self.dock.lease = time.monotonic() + 18.
        result = {'dock': bank, 'action': command['action'], 'step': message['step']}
        self.results.append(result)
        del self.results[:-160]
        self.ready(message)
        try:
            self.dock.operate(self.iface, self.bus, command, result,
                              check_ready=lambda: self.ready(message), down_hold=self.hold)
            expected = 'held' if action == 'DOWN' else 'parked'
            if result.get(expected) is not True or result.get('outcome') != 'in position':
                raise DockError(f'Dock {bank} did not verify {action}.')
            if action == 'UP':
                self.hold = None
        except (RuntimeError, OSError) as exc:
            result['error'] = str(exc)
            raise

    def handle(self, connection, first, residue):
        message, next_step = first, 1
        try:
            while True:
                if (not isinstance(message, dict) or not {'action', 'session', 'step'} <= set(message)
                        or set(message) - {'action', 'session', 'step', 'dock'}
                        or message['session'] != self.token or type(message['step']) is not int
                        or message['step'] != next_step):
                    raise DockError('The attended dock request is out of sequence.')
                action = message['action']
                self.ready(message)
                output = {}
                if action == 'start' and next_step == 1:
                    self.verify_up()
                    geometry = self.dock.swap_test.dock_settings()
                    output = {'geometry': geometry, 'x': coordinates(geometry)}
                elif action in ('UP', 'DOWN'):
                    self.lift(message)
                elif action in ('verify_up', 'finish'):
                    self.verify_up()
                else:
                    raise DockError('Unrecognized attended dock request.')
                send(connection, {'step': next_step, 'ok': True, **output})
                if action == 'finish':
                    save_json(REPORT, {'outcome': 'complete', 'lifts': self.results})
                    return
                next_step += 1
                message, residue = receive(connection, residue, self.check_held)
        except (RuntimeError, OSError, ValueError, TypeError, KeyError, EOFError) as exc:
            details = {'outcome': 'stopped', 'step': next_step, 'error': str(exc), 'lifts': self.results}
            if self.hold is not None:
                try:
                    details['fault_park'] = self.hold.recover()
                except (RuntimeError, OSError) as brake_error:
                    details['brake_error'] = str(brake_error)
            save_json(REPORT, details)
            try:
                send(connection, {'step': next_step, 'ok': False, 'error': str(exc)})
            except OSError:
                pass
            raise
        finally:
            if self.hold is not None and self.hold.drives:
                self.hold.recover()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--attended', action='store_true', required=True,
                        help='Start after verifying all heads are seated and both racks are parked UP.')
    parser.parse_args()
    if os.geteuid() != 0:
        raise DockError('Run the attended CAN worker as root on the U1.')
    user = pwd.getpwnam('lava')
    DIRECTORY.mkdir(mode=0o750, exist_ok=True)
    metadata = DIRECTORY.lstat()
    if not stat.S_ISDIR(metadata.st_mode) or metadata.st_uid != 0 or metadata.st_mode & 0o022:
        raise DockError('Expected a root-owned print worker directory.')
    os.chown(DIRECTORY, 0, user.pw_gid)
    DIRECTORY.chmod(0o750)
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
        listener.bind(str(ENDPOINT))
        try:
            os.chown(ENDPOINT, 0, user.pw_gid)
            ENDPOINT.chmod(0o660)
            listener.listen(1)
            print('Attended X12 CAN worker awaiting one print.', flush=True)
            connection, _ = listener.accept()
            with connection:
                credentials = connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
                if struct.unpack('3i', credentials)[1] != user.pw_uid:
                    raise DockError('Expected the local Klipper account.')
                connection.settimeout(4.)
                first, residue = receive(connection, b'', initial_timeout)
                token = first.get('session') if isinstance(first, dict) else None
                if not valid_id(token) or first.get('action') != 'start':
                    raise DockError('Expected the X12 print start handshake.')
                connection.settimeout(POLL)
                dock = Dock(enabled=True, report_path=REPORT.with_name('dock-motion-last.json'),
                            motion_lock=threading.Lock())
                with bus_session(dock.bench) as session:
                    PrintDocks(dock, session, token).handle(connection, first, residue)
        finally:
            ENDPOINT.unlink()


def initial_timeout():
    raise DockError('Klipper did not send the print start handshake.')


if __name__ == '__main__':
    def stop(_number, _frame):
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGHUP, stop)
    try:
        main()
    except (RuntimeError, OSError, ValueError, TypeError, KeyError, EOFError, KeyboardInterrupt) as exc:
        sys.exit(f'X12 print dock worker stopped. {exc}')
