"""OBS recording, through the remote control built into OBS (obs-websocket 5, port 4455, this PC only).

    state()  -> dict(recording, paused)      start()      stop() -> the recorded file

Each call opens its own short connection and may wait up to WAIT seconds: call it from a worker thread, not from the
window. It raises Off with a sentence for the user when OBS cannot be reached or says no."""
import base64
import json
import os
import socket
import struct
import time

HOST, PORT, WAIT = '127.0.0.1', 4455, 8.0


class Off(Exception):
    pass


class _Link:
    def __init__(self):
        try:
            self.s = socket.create_connection((HOST, PORT), 1.5)
        except OSError:
            raise Off('OBS is not open, or its WebSocket server is off (in OBS: Tools, WebSocket Server Settings).')
        self.end, self.buf = time.monotonic() + WAIT, b''
        try:
            key = base64.b64encode(os.urandom(16)).decode()
            self.s.sendall(('GET / HTTP/1.1\r\nHost: %s:%d\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Key: %s\r\n'
                            'Sec-WebSocket-Version: 13\r\nSec-WebSocket-Protocol: obswebsocket.json\r\n\r\n' % (HOST, PORT, key)).encode())
            while b'\r\n\r\n' not in self.buf:
                self._more()
            head, self.buf = self.buf.split(b'\r\n\r\n', 1)
            if b' 101 ' not in head.split(b'\r\n', 1)[0]:
                raise Off('OBS did not accept the connection.')
            if self._read(0)['d'].get('authentication'):
                raise Off('OBS asks for a password for its WebSocket server. Studio cannot give one yet.')
            self._write(dict(op=1, d=dict(rpcVersion=1, eventSubscriptions=0)))
            self._read(2)
        except BaseException:
            self.s.close()
            raise

    def _more(self):
        left = self.end - time.monotonic()
        try:
            if left <= 0:
                raise socket.timeout()
            self.s.settimeout(left)
            b = self.s.recv(65536)
        except OSError:
            raise Off('OBS did not answer.')
        if not b:
            raise Off('OBS closed the connection.')
        self.buf += b

    def _take(self, n):
        while len(self.buf) < n:
            self._more()
        b, self.buf = self.buf[:n], self.buf[n:]
        return b

    def _send(self, kind, data):
        m, n = os.urandom(4), len(data)
        size = struct.pack('!B', 128 | n) if n < 126 else struct.pack('!BH', 128 | 126, n)
        try:
            self.s.sendall(bytes([128 | kind]) + size + m + bytes(c ^ m[i % 4] for i, c in enumerate(data)))
        except OSError:
            raise Off('OBS closed the connection.')

    def _write(self, d):
        self._send(1, json.dumps(d).encode())

    def _read(self, op):
        """The next message with this op code; others are skipped."""
        whole = b''
        while True:
            a, n = self._take(2)
            n &= 127
            if n == 126:
                n, = struct.unpack('!H', self._take(2))
            elif n == 127:
                n, = struct.unpack('!Q', self._take(8))
            data, kind = self._take(n), a & 15
            if kind == 8:
                raise Off('OBS closed the connection.')
            if kind == 9:
                self._send(10, data)
            if kind > 2:
                continue
            whole += data
            if a & 128:
                d, whole = json.loads(whole.decode('utf-8')), b''
                if d.get('op') == op:
                    return d

    def ask(self, what):
        self._write(dict(op=6, d=dict(requestType=what, requestId=what)))
        d = self._read(7)['d']
        if not d['requestStatus']['result']:
            raise Off('OBS said no to %s: %s' % (what, d['requestStatus'].get('comment') or 'code %s' % d['requestStatus'].get('code')))
        return d.get('responseData') or {}

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.s.close()


def state():
    with _Link() as l:
        d = l.ask('GetRecordStatus')
    return dict(recording=bool(d.get('outputActive')), paused=bool(d.get('outputPaused')))


def _until(l, on):
    while bool(l.ask('GetRecordStatus').get('outputActive')) != on:
        if time.monotonic() > l.end - .3:
            return False
        time.sleep(.1)
    return True


def _stop_late():
    """After a start that went wrong: StopRecord on a new connection (the old one may be dead), in case OBS
    starts late. Asked again for a moment while OBS says no (nothing records yet). False = OBS did not answer."""
    for _ in range(3):
        try:
            with _Link() as l:
                l.ask('StopRecord')
            return True
        except Off as x:
            if not str(x).startswith('OBS said no'):
                return False
        except Exception:
            return False
        time.sleep(.5)
    return True


def start():
    """Start recording. Off when one is running already: that one is not ours. When something goes wrong after
    StartRecord was sent, OBS is asked to stop again: it may still start late, not without anybody knowing."""
    with _Link() as l:
        if l.ask('GetRecordStatus').get('outputActive'):
            raise Off('OBS is recording already. Stop that recording first.')
        try:
            l.ask('StartRecord')
            ok, why = _until(l, True), 'OBS did not start recording. Look in OBS for the reason.'
        except Off as x:
            if str(x).startswith('OBS said no to StartRecord'):
                raise                            # it said no: nothing was started
            ok, why = False, '%s (while it was asked to record)' % str(x).rstrip('.')
        except OSError:
            ok, why = False, 'OBS did not answer (while it was asked to record)'
        except Exception:
            ok, why = False, 'OBS gave an answer Studio cannot read (while it was asked to record)'
    if not ok:
        if not _stop_late():
            why = why.rstrip('.') + '. Studio could not reach OBS to stop it again: look in OBS whether it records, and stop it there.'
        raise Off(why)


def stop():
    """Stop recording; the file it made ('' when OBS gave no name), or None when nothing was recording."""
    with _Link() as l:
        if not l.ask('GetRecordStatus').get('outputActive'):
            return None
        return l.ask('StopRecord').get('outputPath') or ''
