"""Shared stdlib helpers. No display capture or image transport."""
import base64,hashlib,json,os,platform,socket,struct,urllib.parse,urllib.request
from pathlib import Path
HTTP=urllib.request.build_opener(urllib.request.ProxyHandler({}))

def memory_kib():
    values = {}
    for line in Path('/proc/meminfo').read_text().splitlines():
        key, value = line.split(':', 1)
        values[key] = int(value.split()[0])
    return values



def filesystem_type(path):
    path = str(path.resolve())
    mounts = [line.split() for line in Path('/proc/mounts').read_text().splitlines()]
    matches = [m for m in mounts if path == m[1] or path.startswith(m[1].rstrip('/')+'/')]
    return max(matches,key=lambda m:len(m[1]))[2]



def interpreter(binary):
    with binary.open('rb') as stream:
        header = stream.read(64)
        if header[:6] != b'\x7fELF\x02\x01':
            raise RuntimeError('Expected a 64-bit little-endian ELF binary')
        phoff = struct.unpack_from('<Q', header, 32)[0]
        entsize, count = struct.unpack_from('<HH', header, 54)
        for index in range(count):
            stream.seek(phoff + index * entsize)
            ph = stream.read(entsize)
            if struct.unpack_from('<I', ph, 0)[0] == 3:
                offset, length = struct.unpack_from('<Q', ph, 8)[0], struct.unpack_from('<Q', ph, 32)[0]
                stream.seek(offset)
                return Path(stream.read(length).rstrip(b'\0').decode())
    raise RuntimeError('No ELF interpreter')



class WebSocket:
    """Minimal loopback-only RFC6455 client for the Chromium DevTools protocol."""
    def __init__(self, url):
        parsed = urllib.parse.urlsplit(url)
        if parsed.scheme != 'ws' or parsed.hostname not in ('127.0.0.1','localhost'):
            raise RuntimeError('Refusing a non-loopback DevTools endpoint')
        self.sock = socket.create_connection((parsed.hostname,parsed.port),timeout=10)
        self.buffer = b''
        key = base64.b64encode(os.urandom(16)).decode()
        path = parsed.path + (('?' + parsed.query) if parsed.query else '')
        request = ('GET '+path+' HTTP/1.1\r\nHost: '+parsed.netloc+'\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Key: '+key+'\r\nSec-WebSocket-Version: 13\r\n\r\n').encode()
        self.sock.sendall(request)
        while b'\r\n\r\n' not in self.buffer:
            self.buffer += self.sock.recv(4096)
        header,self.buffer = self.buffer.split(b'\r\n\r\n',1)
        accept = base64.b64encode(hashlib.sha1((key+'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest()).decode()
        if not header.startswith(b'HTTP/1.1 101') or accept.encode() not in header:
            raise RuntimeError('DevTools WebSocket handshake failed')
        self.sequence = 0
        self.events = []

    def read(self, count):
        while len(self.buffer) < count:
            block = self.sock.recv(max(4096,count-len(self.buffer)))
            if not block:
                raise RuntimeError('DevTools connection closed')
            self.buffer += block
        result,self.buffer = self.buffer[:count],self.buffer[count:]
        return result

    def send(self, data, opcode=1):
        mask = os.urandom(4)
        length = len(data)
        header = bytes([0x80|opcode])
        if length < 126:
            header += bytes([0x80|length])
        elif length < 65536:
            header += bytes([0xfe])+struct.pack('!H',length)
        else:
            header += bytes([0xff])+struct.pack('!Q',length)
        self.sock.sendall(header+mask+bytes(value^mask[i%4] for i,value in enumerate(data)))

    def receive(self):
        message = bytearray()
        while True:
            first,second = self.read(2)
            opcode = first&0x0f
            length = second&0x7f
            if length == 126:
                length = struct.unpack('!H',self.read(2))[0]
            elif length == 127:
                length = struct.unpack('!Q',self.read(8))[0]
            if length > 16*1024*1024:
                raise RuntimeError('Unexpected DevTools frame size')
            mask = self.read(4) if second&0x80 else None
            payload = self.read(length)
            if mask:
                payload = bytes(v^mask[i%4] for i,v in enumerate(payload))
            if opcode == 8:
                raise RuntimeError('DevTools WebSocket closed')
            if opcode == 9:
                self.send(payload,10)
                continue
            if opcode == 10:
                continue
            message.extend(payload)
            if first&0x80:
                return json.loads(message)

    def call(self, method, params=None):
        self.sequence += 1
        ident = self.sequence
        self.send(json.dumps({'id':ident,'method':method,'params':params or {}}).encode())
        while True:
            result = self.receive()
            if result.get('id') == ident:
                if 'error' in result:
                    raise RuntimeError(method+': '+str(result['error']))
                return result.get('result',{})
            if 'method' in result:
                self.events.append(result)

    def evaluate(self, expression):
        result = self.call('Runtime.evaluate',{'expression':expression,'awaitPromise':True,'returnByValue':True})
        if 'exceptionDetails' in result:
            raise RuntimeError('Page JavaScript: '+str(result['exceptionDetails']))
        return result.get('result',{}).get('value')

    def close(self):
        self.sock.close()



def printer_idle():
    try:
        with HTTP.open('http://127.0.0.1:7125/printer/objects/query?print_stats',timeout=3) as response:
            state = json.load(response)['result']['status']['print_stats']['state']
        if state not in ('standby','complete','cancelled','error'):
            raise RuntimeError('Refusing render while print_stats state is '+repr(state))
        print('Printer print_stats:',state)
    except (OSError,ValueError,KeyError) as exc:
        raise RuntimeError('Cannot verify the printer is idle: '+str(exc))

