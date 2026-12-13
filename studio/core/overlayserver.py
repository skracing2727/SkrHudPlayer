"""Serves the overlay page to OBS and to the editor, on this PC only
(127.0.0.1). The page only draws: the layout and the race values are pushed
to it, and only the editor (which holds a one-run token) can send anything
back, and then only a new box for an element or which one is selected.

  /            the overlay (OBS browser source, any 16:9 size: the page scales)
  /?edit=TOKEN the same page with handles, used inside Studio
  /logo/NAME   a logo added in the editor
  /events      server-sent events: static (race), layout, tick"""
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
        self.static, self.layout = None, None
        self.static_rev = self.layout_rev = 0
        self.tick = lambda edit: None      # set by the tab: the values to show now
        self.on_edit = lambda msg: None    # set by the tab: called on a server thread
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
        self.static = d
        self.static_rev += 1

    def set_layout(self, d):
        self.layout = d
        self.layout_rev += 1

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
                    return self._events(edit, size)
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
                n = int(self.headers.get('Content-Length') or 0)
                if not self._ok_host() or u.path != '/edit' or n > 65536 or \
                        parse_qs(u.query).get('edit', [''])[0] != srv.token:
                    return self._send(403)
                try:
                    msg = json.loads(self.rfile.read(n))
                except ValueError:
                    return self._send(400)
                srv.on_edit(msg)
                self._send(204)

            def _events(self, edit, size):
                self.send_response(200)
                self.send_header('Content-Type', 'text/event-stream')
                self.send_header('Cache-Control', 'no-store')
                self.end_headers()
                if not edit:
                    with srv.lock:
                        srv.obs_pages += 1
                        if size:
                            srv.obs_sizes[id(self)] = size
                seen, last = {}, None
                try:
                    self.wfile.write(('event: page\ndata: %s\n\n' % json.dumps(page_version())).encode())
                    while True:
                        out = ''
                        for kind, rev, d in (('static', srv.static_rev, srv.static), ('layout', srv.layout_rev, srv.layout)):
                            if d is not None and seen.get(kind) != rev:
                                seen[kind] = rev
                                out += 'event: %s\ndata: %s\n\n' % (kind, json.dumps(d))
                        tick = json.dumps(srv.tick(edit))
                        if tick != last or time.monotonic() - beat > 5:
                            last, beat = tick, time.monotonic()
                            out += 'event: tick\ndata: %s\n\n' % tick
                        if out:
                            self.wfile.write(out.encode())
                            self.wfile.flush()
                        time.sleep(1.0 / HZ)
                except OSError:
                    pass                      # the page was closed
                finally:
                    if not edit:
                        with srv.lock:
                            srv.obs_pages -= 1
                            srv.obs_sizes.pop(id(self), None)
        return H
