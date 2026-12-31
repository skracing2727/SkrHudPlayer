"""OBS recording, through the remote control built into OBS (obs-websocket 5, port 4455, this PC only).

    state()  -> dict(recording, paused)      start()      stop() -> the recorded file
    look(port) -> which of Studio's two overlays are switched on in the scene that is recorded      show(port, want): switches them

Each call opens its own short connection and may wait up to WAIT seconds: call it from a worker thread, not from the
window. It raises Off with a sentence for the user when OBS cannot be reached or says no.
Used by app/recording.py ("Play and record") and app/helper.py (look and show).

"This PC only" is about Studio: it connects to 127.0.0.1. OBS itself listens on every network card.

The WebSocket protocol is written out here, as much of it as these few short messages need. The messages are
JSON, dict(op, d), of these kinds: 0 Hello (OBS), 1 Identify (Studio), 2 Identified (OBS), 6 a request (Studio),
7 its answer (OBS)."""
import base64
import json
import os
import socket
import struct
import time
from urllib.parse import urlsplit

# 4455 is OBS's own standard port. WAIT is in seconds, for a whole connection with all its questions, not for each.
HOST, PORT, WAIT = '127.0.0.1', 4455, 8.0


class Off(Exception):
    """OBS cannot be used now. str() of it is shown to the user as it is, so it must be a plain sentence."""


class _Link:
    """One connection to OBS, for use in a with block. ask() works from the start: __init__ has done the greeting."""

    def __init__(self):
        try:                                     # 1.5 s: on this PC a server that is there answers at once (0.02 s, 21 Dec 2026)
            self.s = socket.create_connection((HOST, PORT), 1.5)
        except OSError:
            raise Off('OBS is not open, or its WebSocket server is off (in OBS: Tools, WebSocket Server Settings).')
        self.end, self.buf = time.monotonic() + WAIT, b''      # when this connection gives up; bytes that came and are not used yet
        try:
            key = base64.b64encode(os.urandom(16)).decode()
            self.s.sendall(('GET / HTTP/1.1\r\nHost: %s:%d\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Key: %s\r\n'
                            'Sec-WebSocket-Version: 13\r\nSec-WebSocket-Protocol: obswebsocket.json\r\n\r\n' % (HOST, PORT, key)).encode())
            while b'\r\n\r\n' not in self.buf:
                self._more()
            head, self.buf = self.buf.split(b'\r\n\r\n', 1)
            if b' 101 ' not in head.split(b'\r\n', 1)[0]:
                raise Off('OBS did not accept the connection.')
            if self._read(0)['d'].get('authentication'):         # Hello has this only when a password is set
                raise Off('OBS asks for a password for its WebSocket server. Studio cannot give one yet. In OBS: Tools, WebSocket Server Settings, switch authentication off.')
            # 0: no events. OBS then sends nothing by itself, only answers.
            self._write(dict(op=1, d=dict(rpcVersion=1, eventSubscriptions=0)))
            self._read(2)
        except BaseException:
            self.s.close()
            raise

    def _more(self):
        """Wait for more bytes, at most until self.end."""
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
        """The next n bytes."""
        while len(self.buf) < n:
            self._more()
        b, self.buf = self.buf[:n], self.buf[n:]
        return b

    def _send(self, kind, data):
        """One WebSocket frame. kind: 1 text, 10 pong. A client must mask its data (the 4 random bytes m).
        data may be 65535 bytes at most: the longer form of the length is not written here."""
        m, n = os.urandom(4), len(data)
        size = struct.pack('!B', 128 | n) if n < 126 else struct.pack('!BH', 128 | 126, n)
        try:
            self.s.sendall(bytes([128 | kind]) + size + m + bytes(c ^ m[i % 4] for i, c in enumerate(data)))
        except OSError:
            raise Off('OBS closed the connection.')

    def _write(self, d):
        self._send(1, json.dumps(d).encode())

    def _read(self, op):
        """The next message with this op code; others are skipped.
        In a frame: bit 128 of the first byte = the last part of a message, its low 4 bits = the kind
        (0 goes on, 1 text, 2 binary, 8 close, 9 ping, 10 pong)."""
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

    def ask(self, what, data=None):
        """A request by its name in the obs-websocket protocol, data: its arguments, if it has any. What OBS answers, as a dict."""
        self._write(dict(op=6, d=dict(requestType=what, requestId=what, **({'requestData': data} if data else {}))))
        d = self._read(7)['d']
        if not d['requestStatus']['result']:
            raise Off('OBS said no to %s: %s' % (what, d['requestStatus'].get('comment') or 'code %s' % d['requestStatus'].get('code')))
        return d.get('responseData') or {}

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.s.close()


def state():
    """dict(recording, paused). Nobody uses paused yet: a recording that is paused in OBS counts as recording."""
    with _Link() as l:
        d = l.ask('GetRecordStatus')
    return dict(recording=bool(d.get('outputActive')), paused=bool(d.get('outputPaused')))


def on_air():
    """dict(recording, streaming): does somebody get to see now what is in OBS. No matter who started it."""
    with _Link() as l:
        return dict(recording=bool(l.ask('GetRecordStatus').get('outputActive')), streaming=bool(l.ask('GetStreamStatus').get('outputActive')))


def _until(l, on):
    """Wait until OBS records (on) or does not (not on). False when that took too long. The .3 s leave time for
    the last question, so that it mostly ends here and not with Off in the middle of an answer."""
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


# --------------------------------------------------------------- is the overlay on in OBS
PATHS = {'': 'overlay', '/': 'overlay', '/telemetry': 'telemetry'}        # Studio's sources, by the path of their address. Both show the same since 2026.12.31.5


def _page(url, port):
    """'overlay' or 'telemetry' when this is the address of one of Studio's pages, else None."""
    try:
        u = urlsplit(url)
        return PATHS.get(u.path) if u.scheme == 'http' and u.hostname in ('127.0.0.1', 'localhost') and (u.port or 80) == port else None
    except (ValueError, TypeError, AttributeError):
        return None


def _asked(l, what, data):
    """l.ask, but {} when OBS refuses this one question: one odd source must not hide the others."""
    try:
        return l.ask(what, data)
    except Off as x:
        if str(x).startswith('OBS said no'):
            return {}
        raise


def _walk(l, scene, port, group=False, up=True, path=()):
    """Studio's pages in this scene, the scenes in it and its groups, as look() gives them. up: is all that it stands in switched on.
    path: the scenes it stands in, so that one inside itself ends. A scene that is in it twice is walked twice: each place has its own switch above it."""
    out, path = [], path + (scene,)
    for it in _asked(l, 'GetGroupSceneItemList' if group else 'GetSceneItemList', dict(sceneName=scene)).get('sceneItems') or []:
        name, own, kind = it.get('sourceName'), bool(it.get('sceneItemEnabled')), it.get('isGroup')
        if kind is not None:                         # None: a plain source. True: a group. False: another scene
            if name not in path and len(path) < 8:
                out += _walk(l, name, port, kind, up and own, path)
        elif it.get('inputKind') == 'browser_source':
            d = _asked(l, 'GetInputSettings', dict(inputName=name)).get('inputSettings') or {}
            page = None if d.get('is_local_file') else _page(d.get('url'), port)
            if page:
                out.append(dict(page=page, on=up and own, own=own, up=up, holder=scene, id=it.get('sceneItemId')))
    return out


def _look(l, port):
    scene = l.ask('GetCurrentProgramScene')
    scene = scene.get('sceneName') or scene.get('currentProgramSceneName') or ''
    return dict(recording=bool(l.ask('GetRecordStatus').get('outputActive')), streaming=bool(l.ask('GetStreamStatus').get('outputActive')),
                studio=bool(l.ask('GetStudioModeEnabled').get('studioModeEnabled')), scene=scene, items=_walk(l, scene, port))


def look(port):
    """What OBS would record, as far as Studio's own pages go. port: that of Studio's overlay server.
    dict(recording, streaming, studio (OBS's Studio Mode), scene (the name), items [dict(page 'overlay' or 'telemetry', on = it and all it
    stands in are switched on, own, up, holder, id)]). Only switches: not the place, the size or what lies on top.
    Of the user's other sources nothing is given back, and nothing of them is written anywhere."""
    with _Link() as l:
        return _look(l, port)


def sources(look):
    """The switches of Studio's sources that are on: {(holder, id): item}. A scene that is in the scene twice gives two items with one switch."""
    return {(i['holder'], i['id']): i for i in look['items'] if i['on']}


def show(port):
    """Makes it exactly one: of Studio's sources in the scene that is on one is switched on, or all but one off, and look() afterwards. It does
    not matter which: each has the overlay and the telemetry in it, and Studio chooses. That with the address "/" is taken first; the other
    one is from before 31 Dec 2026. Off, before anything is changed, when it is not safe or cannot be done: OBS records, streams or is in
    Studio Mode, there is none in the scene, or what it stands in is switched off. That one may hold other things of the user: it is never
    switched on here."""
    with _Link() as l:
        now = _look(l, port)
        for k, text in (('recording', 'OBS is recording'), ('streaming', 'OBS is streaming'), ('studio', 'OBS is in Studio Mode')):
            if now[k]:
                raise Off('Nothing was changed in OBS: %s.' % text)
        first = lambda its: next((i for i in reversed(its) if i['page'] == 'overlay'), its[-1])      # OBS gives the lowest first: the one on top
        on, todo = sources(now), []
        if on:
            stays = first(list(on.values()))
            todo = [(0, holder, id_) for holder, id_ in on if (holder, id_) != (stays['holder'], stays['id'])]
        else:
            can = [i for i in now['items'] if i['up']]
            if not can:
                raise Off('Nothing was changed in OBS: %s.' % ('the group with the overlay is switched off' if now['items'] else 'the scene has no source with the overlay'))
            i = first(can)
            todo = [(1, i['holder'], i['id'])]
        for on, holder, id_ in todo:
            l.ask('SetSceneItemEnabled', dict(sceneName=holder, sceneItemId=id_, sceneItemEnabled=bool(on)))
        return _look(l, port)
