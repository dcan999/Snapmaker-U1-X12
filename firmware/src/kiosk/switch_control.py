"""Local mode-switch API and private manager/renderer control channel."""
import json
import socket
import threading
import time

STOCK_PATH = '/api/u1x8/stock'
STATUS_PATH = '/api/u1x8/status'
ACTION_HEADER = 'X-U1X8-Action'


class SessionControl:
    def __init__(self, fd=None):
        self.socket = socket.socket(fileno=fd) if fd is not None else None
        if self.socket:
            self.socket.setblocking(False)
        self.buffer = b''
        self.stop = threading.Event()
        self.reason = None
        self.last_manager = time.monotonic()

    @property
    def managed(self):
        return self.socket is not None

    def request_stock(self, reason='react_button'):
        self.reason = reason
        self.stop.set()

    def notify(self, event, **data):
        if self.socket:
            message = (json.dumps(dict(event=event, **data)) + '\n').encode()
            try:
                self.socket.sendall(message)
            except (BrokenPipeError, BlockingIOError, OSError):
                self.request_stock('manager_disconnected')

    def poll(self):
        if self.socket:
            while True:
                try:
                    block = self.socket.recv(4096)
                except BlockingIOError:
                    break
                if not block:
                    self.request_stock('manager_disconnected')
                    break
                self.buffer += block
                if len(self.buffer) > 8192:
                    raise RuntimeError('Unexpected manager control message size')
                while b'\n' in self.buffer:
                    line, self.buffer = self.buffer.split(b'\n', 1)
                    if line == b'PING':
                        self.last_manager = time.monotonic()
                    elif line == b'STOCK':
                        self.request_stock('manager_request')
                    else:
                        raise RuntimeError('Unexpected manager control command')
            if time.monotonic() - self.last_manager > 15:
                self.request_stock('manager_heartbeat_expired')
        return self.stop.is_set()

    def close(self):
        if self.socket:
            self.socket.close()
            self.socket = None


class ModeAPI:
    """Mixin for the loopback app server. Accept only same-origin POSTs."""
    def __init__(self, *args, control=None, **kwargs):
        self.control = control
        super().__init__(*args, **kwargs)

    def json_reply(self, status, value):
        data = (json.dumps(value) + '\n').encode()
        self.send_response(status)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)
        self.wfile.flush()

    def do_GET(self):
        if self.path == STATUS_PATH:
            self.json_reply(200, {'mode': 'react', 'switch_to_stock': STOCK_PATH,
                'demo': True, 'printer_controls_connected': False})
            return
        super().do_GET()

    def do_POST(self):
        if self.path != STOCK_PATH:
            self.json_reply(404, {'error': 'Unknown action'})
            return
        origin = 'http://127.0.0.1:' + str(self.server.server_port)
        if self.headers.get('Origin') != origin or self.headers.get('Host') != origin.split('://', 1)[1] or self.headers.get(ACTION_HEADER) != 'stock':
            self.json_reply(403, {'error': 'Same-origin mode-switch request required'})
            return
        if self.headers.get('Transfer-Encoding'):
            self.json_reply(400, {'error': 'Chunked requests are not supported'})
            return
        try:
            length = int(self.headers.get('Content-Length', '0'))
        except ValueError:
            length = -1
        if not 0 <= length <= 1024:
            self.json_reply(413, {'error': 'Unexpected request body size'})
            return
        if length:
            self.connection.settimeout(1)
            self.rfile.read(length)
        if self.control is None:
            self.json_reply(409, {'error': 'No display session control'})
            return
        self.json_reply(202, {'accepted': True, 'mode': 'stock'})
        self.control.request_stock('react_button')
