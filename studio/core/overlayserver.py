"""Serves the overlay page to OBS and to the editor, on this PC only
(127.0.0.1). The page only draws: the layout and the race values are pushed
to it, and only the editor (which holds a one-run token) can send anything
back, and then only a new box for an element or which one is selected.

  /            the overlay (OBS browser source, any 16:9 size: the page scales)
  /?edit=TOKEN the same page with handles, used inside Studio
  /logo/NAME   a logo added in the editor
  /events      server-sent events: static (race), layout, tick
  /error       a page tells that one of its elements could not be drawn (kept in work/overlay_errors.log)"""
import json
import os
import secrets
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlparse

PORT = int(os.environ.get('SKR_OVERLAY_PORT') or 8765)      # fixed, so the address in OBS never changes; the variable is for tests
BASE = getattr(sys, '_MEIPASS', None) or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PAGE = os.path.join(BASE, 'overlay')
TYPES = {'.html': 'text/html; charset=utf-8', '.js': 'text/javascript; charset=utf-8', '.css': 'text/css; charset=utf-8'}
LOGOS = {'.png': 'image/png', '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg', '.gif': 'image/gif',
         '.webp': 'image/webp', '.svg': 'image/svg+xml'}
HZ = 10
HOLD = 1.0                        # s: how long the last good values stay when the new ones cannot be worked out
# where a fault is written down, next to rF2's command log
LOG = os.path.join((os.path.dirname(sys.executable) if getattr(sys, 'frozen', False) else BASE), 'work', 'overlay_errors.log')


class _Http(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False       # on Windows True would let two Studios share the port


def page_version():
    """Changes when the page's files do: a page that was left open, as in OBS,
    then loads itself again."""
    return max(os.stat(os.path.join(PAGE, f)).st_mtime_ns for f in ('overlay.html', 'overlay.js', 'overlay.css')).__str__()


class OverlayServer:
    def __init__(self, port=PORT):
        self.token = secrets.token_urlsafe(16)
        self.static_pair = (0, None)       # (rev, race): set as one, so a page never gets a new race under an old rev
        self.layout = None
        self.layout_rev = 0
        self.tick = lambda edit: None      # set by the tab: the values to show now
        self.on_edit = lambda msg: None    # set by the tab: called on a server thread
        self.on_error = lambda text: None  # may be set by the tab: a new fault, once each; called on a server thread
        self.errors = []                   # the faults of this run, each once
        self._ticks = {}                   # editor or not -> (when, the values as JSON text, when they were last good): worked out once for all pages
        self._tick_locks = {True: threading.Lock(), False: threading.Lock()}
        self.obs_pages = 0
        self.obs_sizes = {}                # open OBS page -> its (width, height)
        self.backdrop = None               # picture behind the canvas, editor only
        self.logo_dir = None               # where the tab keeps the logos
        self.lock = threading.Lock()
        self.httpd = _Http(('127.0.0.1', port), self._handler())
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    @property
    def url(self):
        return 'http://127.0.0.1:%d/' % self.port

    def set_static(self, d):
        self.static_pair = (self.static_pair[0] + 1, d)

    def set_layout(self, d):
        self.layout = d
        self.layout_rev += 1

    def tick_text(self, edit):
        """The values to show now, as JSON text. Worked out once per step for all
        pages of a kind (the editor; OBS and the game), not once for each page.
        If that fails the fault is reported once, and the last good values stay for HOLD
        seconds at most: after that nothing is shown, rather than old values."""
        edit = bool(edit)
        with self._tick_locks[edit]:
            was = self._ticks.get(edit)
            if was and time.monotonic() - was[0] < .9 / HZ:
                return was[1]
            try:
                text = json.dumps(self.tick(edit), allow_nan=False)       # NaN is not JSON: the page could not read it
                good = time.monotonic()
            except Exception as e:
                self.report('values: %s: %s' % (type(e).__name__, e))
                good = was[2] if was else None
                text = was[1] if was and good is not None and time.monotonic() - good < HOLD else 'null'
            self._ticks[edit] = (time.monotonic(), text, good)
            return text

    def report(self, text):
        """A fault in the overlay: kept once each (at most 30 a run), written to
        work/overlay_errors.log and passed to on_error. Never raises."""
        text = ' '.join(str(text).split())[:400]
        with self.lock:
            if not text or text in self.errors or len(self.errors) >= 30:
                return
            self.errors.append(text)
        try:
            os.makedirs(os.path.dirname(LOG), exist_ok=True)
            with open(LOG, 'a', encoding='utf-8') as h:
                h.write('%s  %s\n' % (time.strftime('%Y-%m-%d %H:%M:%S'), text))
        except OSError:
            pass
        try:
            self.on_error(text)
        except Exception:
            pass

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()

    def _handler(srv):
        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _ok_host(self):
                # only this PC's own address: another web site cannot use the page
                return self.headers.get('Host', '') in ('127.0.0.1:%d' % srv.port, 'localhost:%d' % srv.port)

            def _own_page(self):
                # a page of another web site says where it comes from: not ours
                o = self.headers.get('Origin')
                return not o or o in ('http://127.0.0.1:%d' % srv.port, 'http://localhost:%d' % srv.port)

            def _send(self, code, body=b'', kind='text/plain'):
                self.send_response(code)
                self.send_header('Content-Type', kind)
                self.send_header('Content-Length', str(len(body)))
                self.send_header('Cache-Control', 'no-store')
                if kind == LOGOS['.svg']:         # a picture only: nothing in it may run
                    self.send_header('Content-Security-Policy', "default-src 'none'; style-src 'unsafe-inline'; img-src data:; sandbox")
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                if not self._ok_host():
                    return self._send(403)
                u = urlparse(self.path)
                edit = parse_qs(u.query).get('edit', [''])[0] == srv.token
                if u.path == '/events':
                    q = parse_qs(u.query)
                    try:
                        size = int(q['w'][0]), int(q['h'][0])
                    except (KeyError, ValueError):
                        size = None
                    if not self._own_page():
                        return self._send(403)
                    # OBS's own browser says so itself: any other browser tab on this address is not OBS
                    obs = not edit and 'game' not in q and ('obs' in q or 'OBS/' in self.headers.get('User-Agent', ''))
                    return self._events(edit, size, obs)
                if u.path == '/backdrop' and edit and srv.backdrop and os.path.isfile(srv.backdrop):
                    with open(srv.backdrop, 'rb') as h:
                        return self._send(200, h.read(), 'image/png' if srv.backdrop.lower().endswith('.png') else 'image/jpeg')
                if u.path.startswith('/logo/') and srv.logo_dir:
                    name = os.path.basename(unquote(u.path))
                    f = os.path.join(srv.logo_dir, name)
                    kind = LOGOS.get(os.path.splitext(name)[1].lower())
                    if not kind or not os.path.isfile(f):
                        return self._send(404)
                    with open(f, 'rb') as h:
                        return self._send(200, h.read(), kind)
                name = 'overlay.html' if u.path == '/' else os.path.basename(u.path)
                f = os.path.join(PAGE, name)
                if os.path.splitext(name)[1] not in TYPES or not os.path.isfile(f):
                    return self._send(404)
                with open(f, 'rb') as h:
                    self._send(200, h.read(), TYPES[os.path.splitext(name)[1]])

            def do_POST(self):
                u = urlparse(self.path)
                try:
                    n = int(self.headers.get('Content-Length') or 0)
                except ValueError:
                    return self._send(400)
                if u.path == '/error':                # any of our pages: one element could not be drawn
                    if not self._ok_host() or not self._own_page() or not 0 < n <= 2000:
                        return self._send(403)
                    srv.report('page: ' + self.rfile.read(n).decode('utf-8', 'replace'))
                    return self._send(204)
                if not self._ok_host() or u.path != '/edit' or n > 65536 or \
                        parse_qs(u.query).get('edit', [''])[0] != srv.token:
                    return self._send(403)
                try:
                    msg = json.loads(self.rfile.read(n))
                except ValueError:
                    return self._send(400)
                srv.on_edit(msg)
                self._send(204)

            def _events(self, edit, size, obs):
                self.send_response(200)
                self.send_header('Content-Type', 'text/event-stream')
                self.send_header('Cache-Control', 'no-store')
                self.end_headers()
                if obs:                               # not the editor, not the page Studio draws for the game, not a browser tab
                    with srv.lock:
                        srv.obs_pages += 1
                        if size:
                            srv.obs_sizes[id(self)] = size
                seen, last, looked = {}, None, time.monotonic()
                try:
                    # retry: a page that lost the connection asks again after half a second, not three
                    self.wfile.write(('retry: 500\nevent: page\ndata: %s\n\n' % json.dumps(page_version())).encode())
                    while True:
                        out = ''
                        for kind, rev, d in (('static',) + srv.static_pair, ('layout', srv.layout_rev, srv.layout)):
                            if d is not None and seen.get(kind) != rev:
                                seen[kind] = rev
                                out += 'event: %s\ndata: %s\n\n' % (kind, json.dumps(d))
                        tick = srv.tick_text(edit)
                        if tick != last or time.monotonic() - beat > 5:
                            if time.monotonic() - looked > 3:          # new page files: an open page loads itself again
                                looked = time.monotonic()
                                out += 'event: page\ndata: %s\n\n' % json.dumps(page_version())
                            last, beat = tick, time.monotonic()
                            out += 'event: tick\ndata: %s\n\n' % tick
                        if out:
                            self.wfile.write(out.encode())
                            self.wfile.flush()
                        time.sleep(1.0 / HZ)
                except OSError:
                    pass                      # the page was closed
                finally:
                    if obs:
                        with srv.lock:
                            srv.obs_pages -= 1
                            srv.obs_sizes.pop(id(self), None)
        return H
