"""Verified U1 geometry, touch parsing and stock-GUI process helpers.
Framebuffer access is only for the original-screen backup and restoration.
Live display goes through Chromium/Wayland/Cage/DRM.
"""
import fcntl,os,select,signal,struct,sys,time
from pathlib import Path
WIDTH,HEIGHT,SIZE=480,320,480*320*4

class Framebuffer:
    def __init__(self, path, fake=False):
        self.path, self.fd = str(path), os.open(str(path), os.O_RDWR)
        try:
            if fake:
                if not os.path.isfile(path) or os.fstat(self.fd).st_size != SIZE:
                    raise RuntimeError('Fake framebuffer must be a regular 614400-byte file')
            else:
                if struct.calcsize('P') != 8 or sys.byteorder != 'little':
                    raise RuntimeError('This bridge targets little-endian 64-bit Linux')
                v, f = bytearray(160), bytearray(80)
                fcntl.ioctl(self.fd, 0x4600, v, True)
                fcntl.ioctl(self.fd, 0x4602, f, True)
                dimensions = struct.unpack_from('<8I', v)
                rgb = [struct.unpack_from('<3I', v, p) for p in (32,44,56)]
                stride, length = struct.unpack_from('<I', f,48)[0], struct.unpack_from('<I',f,24)[0]
                if dimensions != (480,320,480,320,0,0,32,0) or stride != 1920 or length != SIZE:
                    raise RuntimeError('Framebuffer geometry changed; refusing write: '+str([dimensions,stride,length]))
                if rgb != [(16,8,0),(8,8,0),(0,8,0)]:
                    raise RuntimeError('Framebuffer is not the verified BGRX layout')
        except BaseException:
            self.close()
            raise

    def read(self):
        result = bytearray()
        while len(result) < SIZE:
            part = os.pread(self.fd,SIZE-len(result),len(result))
            if not part:
                raise RuntimeError('Short framebuffer read')
            result.extend(part)
        return bytes(result)

    def write(self, pixels):
        if len(pixels) != SIZE:
            raise RuntimeError('Unexpected framebuffer byte count')
        offset = 0
        while offset < SIZE:
            count = os.pwrite(self.fd,memoryview(pixels)[offset:],offset)
            if count <= 0:
                raise RuntimeError('Short framebuffer write')
            offset += count

    def close(self):
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None



class TouchParser:
    def __init__(self, xcode, ycode, xrange, yrange, tracking, swap=False, flipx=False, flipy=False):
        self.xcode,self.ycode = xcode,ycode
        self.xrange,self.yrange = xrange,yrange
        self.tracking,self.swap,self.flipx,self.flipy = tracking,swap,flipx,flipy
        self.x,self.y = xrange[0],yrange[0]
        self.slot,self.down = 0,False
        self.sent = (False,0,0)

    def feed(self, kind, code, value):
        if kind==0 and code==3:
            raise RuntimeError('Touch input queue overran (SYN_DROPPED); ending test')
        if kind==3:
            if code==0x2f:
                self.slot=value
            elif self.slot==0:
                if code==self.xcode:
                    self.x=value
                elif code==self.ycode:
                    self.y=value
                elif code==0x39 and self.tracking:
                    self.down=value>=0
        elif kind==1 and code==0x14a and not self.tracking:
            self.down=bool(value)
        if kind!=0 or code!=0:
            return None
        x=(self.x-self.xrange[0])/(self.xrange[1]-self.xrange[0])
        y=(self.y-self.yrange[0])/(self.yrange[1]-self.yrange[0])
        if self.swap:
            x,y=y,x
        if self.flipx:
            x=1-x
        if self.flipy:
            y=1-y
        x,y=round(max(0,min(1,x))*(WIDTH-1)),round(max(0,min(1,y))*(HEIGHT-1))
        previous=self.sent
        current=(self.down,x,y)
        self.sent=current
        event = 'mousePressed' if self.down and not previous[0] else 'mouseReleased' if previous[0] and not self.down else 'mouseMoved' if self.down and current!=previous else None
        if event:
            return {'type':event,'x':x,'y':y,'button':'left' if event!='mouseMoved' else 'none',
                    'buttons':1 if self.down else 0,'clickCount':1 if event!='mouseMoved' else 0}
        return None



class Touch:
    EVENT=struct.Struct('<qqHHi')
    def __init__(self,path,args):
        self.fd=os.open(str(path),os.O_RDONLY|os.O_NONBLOCK)
        self.grabbed=False
        try:
            name=bytearray(256)
            fcntl.ioctl(self.fd,0x81004506,name,True)
            self.name=name.split(b'\0',1)[0].decode(errors='replace')
            if 'touch' not in self.name.lower() and 'tlsc6x' not in self.name.lower():
                raise RuntimeError('Refusing unexpected input device: '+self.name)
            caps=bytearray(8)
            fcntl.ioctl(self.fd,0x80084523,caps,True)
            bits=int.from_bytes(caps,'little')
            codes=(0x35,0x36) if bits&(1<<0x35) and bits&(1<<0x36) else (0,1)
            ranges=[]
            positions=[]
            for code in codes:
                info=bytearray(24)
                fcntl.ioctl(self.fd,0x80184540+code,info,True)
                position,minimum,maximum,_,_,_=struct.unpack('<6i',info)
                if maximum<=minimum:
                    raise RuntimeError('Invalid touch axis limits')
                ranges.append((minimum,maximum))
                positions.append(position)
            self.parser=TouchParser(*codes,*ranges,tracking=bool(bits&(1<<0x39)),swap=args.swap_xy,flipx=args.invert_x,flipy=args.invert_y)
            self.parser.x,self.parser.y=positions
            print('Touch:',self.name,'axes:',codes,'ranges:',ranges,flush=True)
        except BaseException:
            self.close()
            raise

    def grab(self):
        fcntl.ioctl(self.fd,0x40044590,1)
        self.grabbed=True
        # Drop stale events from before takeover.
        while select.select([self.fd],[],[],0)[0]:
            os.read(self.fd,self.EVENT.size*64)
        for code,attribute in [(self.parser.xcode,'x'),(self.parser.ycode,'y')]:
            info=bytearray(24)
            fcntl.ioctl(self.fd,0x80184540+code,info,True)
            setattr(self.parser,attribute,struct.unpack_from('<i',info)[0])

    def poll(self):
        events=[]
        while select.select([self.fd],[],[],0)[0]:
            data=os.read(self.fd,self.EVENT.size*64)
            if not data:
                raise RuntimeError('Touch input device closed')
            for _,_,kind,code,value in self.EVENT.iter_unpack(data):
                event=self.parser.feed(kind,code,value)
                if event:
                    events.append(event)
        return events

    def close(self):
        if self.fd is not None:
            if self.grabbed:
                try:
                    fcntl.ioctl(self.fd,0x40044590,0)
                except OSError:
                    pass
            os.close(self.fd)
            self.fd=None



def identity(pid):
    try:
        fields=(Path('/proc')/str(pid)/'stat').read_text().rsplit(')',1)[1].split()
        return {'pid':int(pid),'start':fields[19],'state':fields[0]}
    except (OSError,IndexError):
        return None



def same_process(record):
    if not record:
        return False
    current=identity(record['pid'])
    return current is not None and current['start']==record['start']



def stock_gui():
    found=[]
    for directory in Path('/proc').glob('[0-9]*'):
        try:
            exe=os.readlink(str(directory/'exe')).removesuffix(' (deleted)')
            if Path(exe).name=='gui':
                record=identity(int(directory.name))
                if record:
                    record['exe']=exe
                    found.append(record)
        except OSError:
            pass
    return found



def resume_gui(records):
    errors=[]
    for record in records:
        if same_process(record):
            try:
                os.kill(record['pid'],signal.SIGCONT)
            except OSError as exc:
                errors.append('Resume GUI '+str(record['pid'])+': '+str(exc))
    return errors



def pause_gui(records):
    for record in records:
        if record['state'] in ('T','t') or not same_process(record):
            raise RuntimeError('Stock GUI was already paused or changed before takeover')
    for record in records:
        os.kill(record['pid'],signal.SIGSTOP)
    deadline=time.monotonic()+2
    while True:
        current=[identity(record['pid']) for record in records]
        if all(x and x['state']=='T' for x in current):
            return
        if time.monotonic()>deadline:
            raise RuntimeError('Stock GUI did not pause')
        time.sleep(0.02)

