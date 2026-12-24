"""Independent timed recovery, process gates and identity-checked cleanup."""
import fcntl,json,os,select,signal,stat,subprocess,sys,tempfile,time
from pathlib import Path
from kiosk_hardware import Framebuffer,identity,same_process,resume_gui
from kiosk_drm import DRM


def atomic_json(path, value):
    path=Path(path)
    fd,temporary=tempfile.mkstemp(prefix='.json-',dir=path.parent)
    try:
        with os.fdopen(fd,'w') as stream:
            json.dump(value,stream,indent=2);stream.write('\n');stream.flush();os.fsync(stream.fileno())
        os.replace(temporary,path)
    finally:
        if os.path.exists(temporary):os.unlink(temporary)


def group_members(record):
    if not record:return []
    leader=identity(record['pid'])
    if leader and leader['start']!=record['start']:
        return []  # PID has been reused.
    found=[]
    if leader and leader['state']!='Z':
        try:
            if os.getpgid(record['pid'])==record['pid'] and os.getsid(record['pid'])==record['pid']:
                found.append(record['pid'])
        except ProcessLookupError:pass
    for directory in Path('/proc').glob('[0-9]*'):
        try:
            fields=(directory/'stat').read_text().rsplit(')',1)[1].split()
            if fields[0]!='Z' and int(fields[2])==record['pid'] and int(fields[3])==record['pid'] and int(fields[19])>=int(record['start']):
                if int(directory.name) not in found:found.append(int(directory.name))
        except (OSError,ValueError,IndexError):pass
    return found


def stop_group(record):
    members=group_members(record)
    if not members:return
    try:os.killpg(record['pid'],signal.SIGTERM)
    except ProcessLookupError:return
    deadline=time.monotonic()+2
    while group_members(record) and time.monotonic()<deadline:
        try:os.waitpid(record['pid'],os.WNOHANG)
        except ChildProcessError:pass
        time.sleep(.05)
    if group_members(record):
        try:os.killpg(record['pid'],signal.SIGKILL)
        except ProcessLookupError:pass
        deadline=time.monotonic()+2
        while group_members(record) and time.monotonic()<deadline:
            try:os.waitpid(record['pid'],os.WNOHANG)
            except ChildProcessError:pass
            time.sleep(.05)
    if group_members(record):raise RuntimeError('Trial process group did not exit: '+str(record['pid']))


def restore(path):
    path=Path(path)
    with (path.parent/'recovery.lock').open('a+') as lock:
        fcntl.flock(lock.fileno(),fcntl.LOCK_EX)
        state=json.loads(path.read_text())
        if state.get('restored'):return []
        errors=[]
        # Chromium and Cage share the first group. seatd is stopped last.
        for job in reversed(state.get('jobs',[])):
            try:stop_group(job['identity'])
            except Exception as exc:errors.append(job['name']+': '+str(exc))
        socket=state.get('seatd_socket')
        if socket:
            try:
                current=os.lstat(socket['path'])
                if stat.S_ISSOCK(current.st_mode) and current.st_ino==socket['inode'] and current.st_dev==socket['device']:
                    os.unlink(socket['path'])
            except FileNotFoundError:pass
            except OSError as exc:errors.append('Remove trial seatd socket: '+str(exc))
        if state.get('takeover'):
            if not state.get('host_validation'):
                try:
                    with DRM(state['root'],state['drm']['device']) as drm:drm.restore(state['drm'])
                except Exception as exc:errors.append('DRM restore: '+str(exc))
            try:
                fb=Framebuffer(state['framebuffer'],fake=state.get('host_validation',False))
                try:fb.write(Path(state['backup']).read_bytes())
                finally:fb.close()
            except Exception as exc:errors.append('Framebuffer restore: '+str(exc))
            errors.extend(resume_gui(state.get('gui',[])))
        state['restore_errors']=errors
        state['restored']=not errors
        atomic_json(path,state)
        return errors


def gated_exec(spec_path):
    spec=json.loads(Path(spec_path).read_text())
    if sys.stdin.buffer.readline()!=b'GO\n':return 130
    guardian=spec.get('guardian')
    if not guardian or not same_process(guardian):return 130
    uid=spec.get('uid')
    if uid is not None:
        os.setgroups(spec.get('groups',[]));os.setgid(spec['gid']);os.setuid(uid)
    os.chdir(spec['cwd'])
    os.execvpe(spec['command'][0],spec['command'],spec['environment'])


def watchdog(path):
    path=Path(path)
    initial=json.loads(path.read_text())
    if len(Path(initial['backup']).read_bytes())!=480*320*4:
        raise RuntimeError('Incomplete stock-screen backup')
    # The inherited evdev FD shares the parent's grab and keeps it alive even
    # if the parent is killed. It is not read here; close only after recovery.
    print('READY',flush=True)
    deadline=time.monotonic()+initial['watchdog_seconds']
    heartbeat_timeout=initial.get('heartbeat_timeout')
    if heartbeat_timeout is not None and not 0<heartbeat_timeout<=60:
        raise RuntimeError('Invalid recovery heartbeat timeout')
    buffer=b''
    while time.monotonic()<deadline:
        ready=select.select([sys.stdin.fileno()],[],[],min(.2,max(0,deadline-time.monotonic())))[0]
        if ready:
            block=os.read(sys.stdin.fileno(),128)
            if not block:break
            buffer+=block
            if len(buffer)>4096:break
            complete=False
            while b'\n' in buffer:
                line,buffer=buffer.split(b'\n',1)
                if line==b'DONE':return 0
                if line==b'ALIVE' and heartbeat_timeout is not None:
                    deadline=time.monotonic()+heartbeat_timeout
                elif line!=b'ALIVE':
                    complete=True
                    break
            if complete:break
    parent=json.loads(path.read_text()).get('parent')
    if same_process(parent):
        try:os.kill(parent['pid'],signal.SIGTERM)
        except ProcessLookupError:pass
        until=time.monotonic()+2
        while same_process(parent) and time.monotonic()<until:time.sleep(.05)
        if same_process(parent):
            try:os.kill(parent['pid'],signal.SIGKILL)
            except ProcessLookupError:pass
    errors=restore(path)
    atomic_json(path.parent/'watchdog-result.json',{'recovered':not errors,'errors':errors})
    try:print('RECOVERED' if not errors else '\n'.join(errors),flush=True)
    except BrokenPipeError:sys.stdout=open(os.devnull,'w')
    return 0 if not errors else 1


class Guard:
    def __init__(self,launcher,state,path,touch_fd=None):
        self.path=Path(path);self.state=state;self.launcher=Path(launcher)
        atomic_json(self.path,self.state)
        self.log_path=self.path.parent/'watchdog.log'
        self.proc=subprocess.Popen([sys.executable,str(launcher),'--watchdog',str(path)],
            stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,
            start_new_session=True,close_fds=True,pass_fds=() if touch_fd is None else (touch_fd,))
        if not select.select([self.proc.stdout],[],[],5)[0] or self.proc.stdout.readline().strip()!=b'READY':
            raise RuntimeError('Recovery watchdog did not initialize')
        self.record=identity(self.proc.pid)
        if not self.record:raise RuntimeError('Cannot record recovery-watchdog identity')

    def update(self):atomic_json(self.path,self.state)

    def pulse(self):
        if self.state.get('heartbeat_timeout') is not None:
            self.proc.stdin.write(b'ALIVE\n');self.proc.stdin.flush()

    def launch(self,name,command,env,cwd,log,uid=None,gid=None,groups=None):
        if self.proc.poll() is not None:raise RuntimeError('Recovery watchdog is no longer running')
        spec=self.path.parent/(name+'-exec.json')
        atomic_json(spec,{'command':command,'environment':env,'cwd':str(cwd),'uid':uid,'gid':gid,'groups':groups or [],'guardian':self.record})
        proc=subprocess.Popen([sys.executable,str(self.launcher),'--gate',str(spec)],
            stdin=subprocess.PIPE,stdout=log,stderr=subprocess.STDOUT,start_new_session=True,close_fds=True)
        record=identity(proc.pid)
        if not record:
            proc.stdin.close();proc.wait(timeout=3)
            raise RuntimeError('Cannot record trial-process identity: '+name)
        # Persist before release. A crash before GO closes the pipe and exits
        # the child; a crash after GO leaves a fully registered process group.
        self.state['jobs'].append({'name':name,'identity':record})
        self.update()
        proc.stdin.write(b'GO\n');proc.stdin.flush();proc.stdin.close()
        return proc

    def done(self):
        if self.proc.poll() is None:
            try:self.proc.stdin.write(b'DONE\n');self.proc.stdin.flush()
            except (BrokenPipeError,OSError):pass
        self.proc.stdin.close()
        try:self.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            # The guard is only disarmed after restoration was verified.
            self.proc.terminate();self.proc.wait(timeout=3)
        self.log_path.write_bytes(self.proc.stdout.read())
        self.proc.stdout.close()
