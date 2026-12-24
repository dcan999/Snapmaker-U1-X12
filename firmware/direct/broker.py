"""X12 dock service. No CAN ownership until Klipper requests an attended job."""
import fcntl
import logging
import os
from pathlib import Path
import pwd
import select
import socket
import stat
import struct
import sys

KIOSK = '/userdata/u1x8-kiosk-v0.1.0'
ROOT = Path('/run/u1x12-direct')
ENDPOINT = ROOT / 'job.sock'


def handle(conn, uid, api):
    creds = conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
    if struct.unpack('3i', creds)[1] != uid:
        raise PermissionError('Unexpected client')
    conn.settimeout(4.)
    first, residue = api.receive(conn, b'', api.initial_timeout)
    if (not isinstance(first, dict) or set(first) != {'action','session','step'}
            or first['action'] != 'start' or type(first['step']) is not int
            or first['step'] != 1 or not api.valid_id(first['session'])):
        raise ValueError('Invalid start request')
    token = first['session']
    conn.settimeout(api.POLL)
    dock = api.Dock(enabled=True, report_path=api.REPORT.with_name('dock-motion-last.json'),
                    motion_lock=api.threading.Lock())
    with api.bus_session(dock.bench) as bus:
        api.PrintDocks(dock,bus,token).handle(conn,first,residue)


def serve(listener, uid, api, limit=None):
    while limit is None or limit > 0:
        conn,_ = listener.accept()
        if limit is not None:
            limit -= 1
        with conn:
            pid = os.fork()
            if pid == 0:
                listener.close()
                try:
                    handle(conn,uid,api)
                except BaseException:
                    logging.exception('Dock session failed')
                    os._exit(1)
                os._exit(0)
        # Never start a second worker while one owns the bus.
        while True:
            done,status = os.waitpid(pid,os.WNOHANG)
            if done:
                if status:
                    logging.error('Worker stopped with status %s',status)
                break
            if select.select([listener],[],[],.1)[0]:
                other,_ = listener.accept()
                other.close()


def main():
    if os.geteuid()!=0:
        raise PermissionError('Root service required')
    user = pwd.getpwnam('lava')
    ROOT.mkdir(mode=0o750,exist_ok=True)
    st=ROOT.lstat()
    if not stat.S_ISDIR(st.st_mode) or st.st_uid or st.st_mode & 0o022:
        raise PermissionError('Unexpected runtime directory')
    os.chown(ROOT,0,user.pw_gid)
    ROOT.chmod(0o750)
    with (ROOT/'lock').open('a') as lock, socket.socket(socket.AF_UNIX) as listener:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        sys.path.insert(0,KIOSK)
        import print_dock_worker as api
        if ENDPOINT.exists():
            if not stat.S_ISSOCK(ENDPOINT.lstat().st_mode):
                raise RuntimeError('Unexpected endpoint')
            ENDPOINT.unlink()
        listener.bind(str(ENDPOINT))
        try:
            os.chown(ENDPOINT,0,user.pw_gid)
            ENDPOINT.chmod(0o660)
            listener.listen(1)
            serve(listener,user.pw_uid,api)
        finally:
            ENDPOINT.unlink(missing_ok=True)


if __name__=='__main__':
    main()
