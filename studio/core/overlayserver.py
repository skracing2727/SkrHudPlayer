"""Serves the overlay page to OBS and to the editor, on this PC only
(127.0.0.1). The page only draws: the layout and the race values are pushed
to it, and only the editor (which holds a one-run token) can send anything
back, and then only a new box for an element or which one is selected.

  /edit        POST, with the token: what was moved, picked, hidden or undone on the canvas
  /            what is shown (OBS browser source, any 16:9 size): overlay/show.html with both pages in it, /overlay.html and
               /telemetry.html. Only the one that is chosen in Studio gets something to show, see on_air
  /?edit=TOKEN the overlay with handles, used inside Studio
  /?game=1     as /, for the picture inside the game (core/ingame.py)
  /logo/NAME   a logo added in the editor
  /backdrop    with the token: the picture behind the canvas
  /events      server-sent events: page (a newer page file: load again), static (race), layout, tick
  /error       a page tells that one of its elements could not be drawn (kept in work/overlay_errors.log)

  /telemetry          the same as / : the source that a scene still has from before 31 Dec 2026, when each page had its own
  /telemetry?edit=... the telemetry page with handles: it has its own layout
  /telemetry/events   the same for it
  /shown/events       both in one line, for show.html
  /telemetry/trace    ?car=5&lap=12&ch=Speed,Throttle&rev=3: the readings of one lap of one car, see teltrace.py
                      ?hot=ID&ch=...&rev=3: those of the hot lap of another session

Used by app/overlay_tab.py (makes the server) and app/telemetry_tab.py (shares it).

Threads: each open page has a server thread of its own as long as it is open. Such a thread calls .tick,
.on_edit, .trace, .trace_hot, .on_tel_page and .on_error, which the tabs put in place: these may read, but never touch a
window. The window's thread calls set_static and set_layout; both swap whole values, so no lock is needed there.

Names: edit = the request has the token, so it is the editor in Studio; who = 'edit', 'game' or 'obs' (OBS and any browser tab); feed = what one kind of page gets;
rev = a number that goes up with each new race or layout."""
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
HZ = 10                           # values a second for each page; the page itself glides between two of them (dots, radar, pedal bars)
HOLD = 1.0                        # s: how long the last good values stay when the new ones cannot be worked out
# where a fault is written down, next to rF2's command log
LOG = os.path.join((os.path.dirname(sys.executable) if getattr(sys, 'frozen', False) else BASE), 'work', 'overlay_errors.log')


class _Http(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False       # on Windows True would let two Studios share the port


def page_version(name='overlay'):
    """Changes when the page's files do: a page that was left open, as in OBS,
    then loads itself again. name: 'overlay' or 'telemetry'. The time of the newest of the three files in
    nanoseconds, as text; 'show' is one file: JavaScript would round a number that long. OSError while a file is being replaced;
    the page then loses its connection and asks again."""
    return max(os.stat(os.path.join(PAGE, name + x)).st_mtime_ns for x in (('.html',) if name == 'show' else ('.html', '.js', '.css'))).__str__()


class Feed:
    """What one kind of page gets. The server itself is that of the overlay, .tel that of the telemetry page."""
    def __init__(self, page):
        self.page = page
        self.static_pair = (0, None)       # (rev, race): set as one, so a page never gets a new race under an old rev
        self.layout = None
        self.layout_rev = 0
        self.tick = lambda edit: None      # set by the tab: the values to show now
        self.on_edit = lambda msg: None    # set by the tab: called on a server thread
        self._ticks = {}                   # editor or not -> (when, the values as JSON text, when they were last good): worked out once for all pages
        self._tick_locks = {True: threading.Lock(), False: threading.Lock()}
        self.obs_pages = 0                 # of a source in OBS there is one for each kind, as it has both pages in it
        self.seen = False                  # has a page of this kind ever connected
        self.obs_sizes = {}                # open OBS page -> its (width, height)

    def set_static(self, d):
        """Another race, or the same one with other marks or comments. d: OverlayData.static() with 'comments'."""
        self.static_pair = (self.static_pair[0] + 1, d)

    def set_layout(self, d):
        """d must be a copy: the server threads turn it into text while the window goes on editing its own."""
        self.layout = d
        self.layout_rev += 1


def _in_parts(d):
    """d as JSON text, its channels one by one: one long dumps() would hold up every other thread, the overlay's too."""
    text = lambda x: json.dumps(x, allow_nan=False, separators=(',', ':'))
    ch = ','.join('%s:%s' % (text(n), text(c)) for n, c in d['ch'].items())
    return '%s,"ch":{%s}}' % (text({k: v for k, v in d.items() if k != 'ch'})[:-1], ch)


class OverlayServer(Feed):
    """The server on 127.0.0.1. It listens as soon as it is made; OSError when the port is taken (another Studio is open)."""
    def __init__(self, port=PORT):
        super().__init__('overlay')
        self.token = secrets.token_urlsafe(16)
        self.tel = Feed('telemetry')
        self.trace = lambda rev, car, lap, names: None      # set by the telemetry tab, called on a server thread. None: no such lap
        self.trace_hot = lambda rev, id_, names: None       # the same for the hot lap of another session
        self.on_tel_page = lambda: None    # set by the telemetry tab: such a page has connected
        self.on_error = lambda text: None  # may be set by the tab: a new fault, once each; called on a server thread
        self.errors = []                   # the faults of this run, each once
        self.backdrop = None               # picture behind the canvas, editor only
        self.logo_dir = None               # where the tab keeps the logos
        # set by OverlayTab.set_shown: the page that is shown ('overlay' or 'telemetry'), and where ('obs', 'game' or 'off')
        self.page_on, self.where = 'overlay', 'obs'
        self.lock = threading.Lock()
        self.httpd = _Http(('127.0.0.1', port), self._handler())
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    @property
    def url(self):
        return 'http://127.0.0.1:%d/' % self.port

    def on_air(self, who, feed):
        """May this page show something? The editor always. Else only the chosen page, and only where it is wanted: one overlay, in one place.
        The one place where that is decided: a page that is not chosen gets the tick null, and hides all of it."""
        return who == 'edit' or feed.page == self.page_on and who == self.where

    def tick_text(self, edit, feed=None):
        """The values to show now, as JSON text. Worked out once per step for all
        pages of a kind (the editor; OBS and the game), not once for each page.
        If that fails the fault is reported once, and the last good values stay for HOLD
        seconds at most: after that nothing is shown, rather than old values."""
        edit, feed = bool(edit), feed or self
        with feed._tick_locks[edit]:
            was = feed._ticks.get(edit)
            # .9 of a step: the next round of the same page always works out new values, other pages of
            # its kind that ask in between get the ones already made
            if was and time.monotonic() - was[0] < .9 / HZ:
                return was[1]
            try:
                text = json.dumps(feed.tick(edit), allow_nan=False)       # NaN is not JSON: the page could not read it
                good = time.monotonic()
            except Exception as e:
                self.report('%svalues: %s: %s' % ('' if feed is self else 'telemetry: ', type(e).__name__, e))
                good = was[2] if was else None
                text = was[1] if was and good is not None and time.monotonic() - good < HOLD else 'null'
                # 'null' = nothing to show: the page then hides every element
            feed._ticks[edit] = (time.monotonic(), text, good)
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
        """The class that answers requests. srv is the server: inside H, self is one request."""
        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _ok_host(self):
                # only this PC's own address: another web site cannot use the page, also not through a name of
                # its own that it points at 127.0.0.1
                return self.headers.get('Host', '') in ('127.0.0.1:%d' % srv.port, 'localhost:%d' % srv.port)

            def _own_page(self):
                # a page of another web site says where it comes from: not ours
                o = self.headers.get('Origin')
                return not o or o in ('http://127.0.0.1:%d' % srv.port, 'http://localhost:%d' % srv.port)

            def _send(self, code, body=b'', kind='text/plain'):
                self.send_response(code)
                self.send_header('Content-Type', kind)
                self.send_header('Content-Length', str(len(body)))
                # never kept: a browser source that is refreshed in OBS gets the files as they are now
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
                feeds = {'/events': [srv], '/telemetry/events': [srv.tel], '/shown/events': [srv, srv.tel]}.get(u.path)
                if feeds:
                    q = parse_qs(u.query)
                    try:
                        # how big the page is: the tab warns when it is not the size chosen in Studio
                        size = int(q['w'][0]), int(q['h'][0])
                    except (KeyError, ValueError):
                        size = None
                    if not self._own_page():
                        return self._send(403)
                    # OBS's own browser says so itself: any other browser tab on this address is not OBS
                    who = 'edit' if edit else 'game' if 'game' in q else 'obs'
                    obs = who == 'obs' and ('obs' in q or 'OBS/' in self.headers.get('User-Agent', ''))
                    return self._events(who, size, obs, feeds)
                if u.path == '/telemetry/trace':
                    return self._trace(parse_qs(u.query, keep_blank_values=True)) if self._own_page() else self._send(403)
                if u.path == '/backdrop' and edit and srv.backdrop and os.path.isfile(srv.backdrop):
                    with open(srv.backdrop, 'rb') as h:
                        return self._send(200, h.read(), 'image/png' if srv.backdrop.lower().endswith('.png') else 'image/jpeg')
                if u.path.startswith('/logo/') and srv.logo_dir:
                    # basename, here and below: nothing outside the folder can be asked for
                    name = os.path.basename(unquote(u.path))
                    f = os.path.join(srv.logo_dir, name)
                    kind = LOGOS.get(os.path.splitext(name)[1].lower())
                    if not kind or not os.path.isfile(f):
                        return self._send(404)
                    with open(f, 'rb') as h:
                        return self._send(200, h.read(), kind)
                name = {'/': 'overlay.html', '/telemetry': 'telemetry.html'}.get(u.path) if edit else 'show.html' if u.path in ('/', '/telemetry') else None
                name = name or os.path.basename(u.path)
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
                # all other posts: only from the editor. 64 KB is far more than the boxes of a whole layout need
                if not self._ok_host() or u.path != '/edit' or n > 65536 or \
                        parse_qs(u.query).get('edit', [''])[0] != srv.token:
                    return self._send(403)
                try:
                    msg = json.loads(self.rfile.read(n))
                except ValueError:
                    return self._send(400)
                if not isinstance(msg, dict):
                    return self._send(400)
                (srv.tel if msg.pop('set', None) == 'telemetry' else srv).on_edit(msg)      # each page changes its own layout only
                self._send(204)

            def _trace(self, q):
                """Readings for the telemetry page. 400 = not understood, 404 = no such lap, 409 = not now: the page asks again.
                With `hot`, also an empty one, a car is never looked at: a lap of this race must not come in place of the hot lap."""
                try:
                    rev, names = int(q['rev'][0]), q['ch'][0].split(',')
                    if names == [''] or 'hot' in q and (not q['hot'][0] or 'car' in q or 'lap' in q):
                        raise ValueError
                    ask = (srv.trace_hot, rev, q['hot'][0], names) if 'hot' in q else (srv.trace, rev, int(q['car'][0]), int(q['lap'][0]), names)
                except (KeyError, ValueError):
                    return self._send(400)
                try:
                    got = ask[0](*ask[1:])
                    body = _in_parts(got).encode() if got else b''
                except Exception as e:                # Old: the page asks again once it has the new race
                    if type(e).__name__ == 'Unknown':     # no such channel
                        return self._send(400)
                    if type(e).__name__ != 'Old':
                        srv.report('telemetry: %s: %s' % (type(e).__name__, e))
                    return self._send(409)
                self._send(200 if got else 404, body, 'application/json')

            def _events(self, who, size, obs, feeds):
                """The open line to one page (server-sent events), until the page is closed. Sends "page" (the version of
                the page's files), "static" and "layout" when they are new, "tick" when it changed. obs: count it as OBS.
                feeds: the one of this page; both for show.html, which has one line for its two pages: the names of the events then begin
                with "overlay-" or "telemetry-", and "show" is the version of show.html itself."""
                self.send_response(200)
                self.send_header('Content-Type', 'text/event-stream')
                self.send_header('Cache-Control', 'no-store')
                self.end_headers()
                both = len(feeds) > 1
                if obs:                               # not the editor, not the page Studio draws for the game, not a browser tab
                    with srv.lock:
                        for feed in feeds:
                            feed.obs_pages += 1
                            if size:
                                feed.obs_sizes[id(self)] = size
                for feed in feeds:
                    feed.seen = True                  # it can be here before the tab is: OBS asks again twice a second while Studio starts
                # seen: (page, kind) -> rev this page has; last: page -> the tick it has; looked: when the page's files were last
                # looked at; beat: page -> when its last tick was sent. beat has no value yet in the first round and need
                # not have: last has none then either, so the test below never gets to it
                seen, last, beat, looked = {}, {}, {}, time.monotonic()
                event = lambda feed, kind, text: 'event: %s%s\ndata: %s\n\n' % (feed.page + '-' if both else '', kind, text)

                def versions():
                    return ''.join(event(f, 'page', json.dumps(page_version(f.page))) for f in feeds) + (
                        'event: show\ndata: %s\n\n' % json.dumps(page_version('show')) if both else '')
                try:
                    if srv.tel in feeds and (who == 'edit' or srv.page_on == 'telemetry'):      # reading is a lot of work: not when it is not shown
                        srv.on_tel_page()
                    # retry: a page that lost the connection asks again after half a second, not three
                    self.wfile.write(('retry: 500\n' + versions()).encode())
                    while True:
                        out = ''
                        for feed in feeds:
                            for kind, rev, d in (('static',) + feed.static_pair, ('layout', feed.layout_rev, feed.layout)):
                                if d is not None and seen.get((feed, kind)) != rev:
                                    seen[feed, kind] = rev
                                    out += event(feed, kind, json.dumps(d))
                            tick = srv.tick_text(who == 'edit', feed) if srv.on_air(who, feed) else 'null'
                            # the same tick again after 5 s: writing is the only way to notice that a page was closed
                            # while nothing changes, and a page on a still picture must hear of new page files too
                            if tick != last.get(feed) or time.monotonic() - beat[feed] > 5:
                                if time.monotonic() - looked > 3:          # new page files: an open page loads itself again
                                    looked = time.monotonic()
                                    out += versions()
                                last[feed], beat[feed] = tick, time.monotonic()
                                out += event(feed, 'tick', tick)
                        if out:
                            self.wfile.write(out.encode())
                            self.wfile.flush()
                        time.sleep(1.0 / HZ)
                except OSError:
                    pass                      # the page was closed
                finally:
                    if obs:
                        with srv.lock:
                            for feed in feeds:
                                feed.obs_pages -= 1
                                feed.obs_sizes.pop(id(self), None)
        return H
