"""Commands for the Studio that is open, sent from this PC (studioctl.py).

A small server on 127.0.0.1 takes one command at a time and carries it out in
the window, through the same code as a click, so it is seen there at once. The
port and a key for this run only are in work\\remote.json. settings.json
"remote": false switches it off.

Rule sets work as profiles: pick one, or import one from a file. Not possible
from here: agreeing to run an unknown one (a program; event rules too), or changing its text. What deletes or replaces something needs `sure`, also
what the user set on an event: comment, start and end, list of cameras (do_event). rF2 is only
touched while it plays the replay that is open in Studio.

How a command goes: studioctl.py sends POST / with JSON dict(args=[words], flags={}) and the key in a header.
A server thread takes it (handler), gives the work to the window's thread (carry_out, the signal ask) and waits
there for the answer: dict(ok, result) or dict(ok, error), and dialog when Studio asks something.
Each method do_NAME(a, f) is the command NAME: a = its words, f = the --flags. A new one needs a line in the
help text of studioctl.py too (the owner's command line that sends the commands; it is not in this repository). All of them run in the window's thread and may touch any widget.

A trap: no method here may have the name of a method of QObject. One called event() took the place of Qt's own
and no message reached the window any more."""
import hmac
import json
import os
import queue
import re
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from PySide6.QtCore import QMetaObject, QObject, Qt, Signal
from PySide6.QtWidgets import (QAbstractButton, QAbstractSpinBox, QApplication, QComboBox, QDoubleSpinBox, QFormLayout, QGridLayout, QLabel,
                               QLineEdit, QListWidget, QMessageBox, QPlainTextEdit, QSlider, QSpinBox, QWidget)

import directing
import filming
import hotlaps
import replayfiles
import rf2
import recording
import savefile

KINDS = (QAbstractButton, QComboBox, QAbstractSpinBox, QLineEdit, QPlainTextEdit, QSlider, QListWidget)
# The guards go by the words on the screen (see may): a new button or question that deletes something must have one
# of these words in it, and the question about a program must hold PROGRAM (main.py and direction_tab.py write it).
DANGER = re.compile(r'(?i)delet|undone|replace|untick all|drop them|recycle')
PROGRAM = 'It is a program'
RF2_BUTTONS = ('Try',)            # these send something to rF2; and the one play button (Main.go_btn), whatever is written on it
# The play buttons of before, by name: what the one play button is set to for them (None = stop).
OLD_PLAY = {'play video': ('video', 'start'), 'play all': ('list', 'start'), 'play all from selected': ('list', 'here'),
            'play from here': ('video', 'here'), 'play': ('rf2', 'start'), 'pause': None, 'stop': None}
OLD_NAMES = {'pick the reel': 'pick the clips', 'new from the reel': 'new from the ticked clips', 'clear reel': 'untick all\u2026', 'untick all': 'untick all\u2026',
             'record the video': 'play and record', 'record the laps': 'play and record'}      # controls by their old words
OLD_TABS = {'rules': 'clip picking', 'best laps': 'hot laps', 'studio picks': 'auto highlights', 'i pick': 'events', 'script': 'scripted highlights'}     # tabs by their old name, or by the words on them


def w_in(w, x):
    """Is x the widget w, or inside it?"""
    return w is x or w.isAncestorOf(x)


class No(Exception):
    """Why a command was not done. The text goes to the one who sent it."""


def plain(s):
    """Text without HTML tags, on one line."""
    return re.sub(r'\s+', ' ', re.sub(r'<[^>]+>', ' ', s or '')).strip()


def word(s):
    """The text of a button without the sign in front of it."""
    return re.sub(r'^\W+|\s*\u25be$', '', plain(s).replace('&', '')).strip()


def value(s, old):
    """The word typed, as the kind of value that is there now."""
    if isinstance(old, bool):
        if str(s).lower() in ('on', 'yes', 'true', '1'):
            return True
        if str(s).lower() in ('off', 'no', 'false', '0'):
            return False
        raise No('should be on or off, not "%s"' % s)
    if isinstance(old, (int, float)):
        try:
            v = float(s)
        except ValueError:
            raise No('should be a number, not "%s"' % s)
        if v != v or abs(v) > 1e7:
            raise No('should be a normal number')
        return int(v) if v == int(v) else v
    if isinstance(old, str):
        if re.fullmatch('#[0-9a-fA-F]{6}', old) and not re.fullmatch('#[0-9a-fA-F]{6}', s):
            raise No('should be a colour such as #ffcc00, not "%s"' % s)
        return s
    raise No('this cannot be set as one value')


def pairs(args):
    """['a=1', 'b=x'] -> [['a', '1'], ['b', 'x']]."""
    out = []
    for a in args:
        if '=' not in a:
            raise No('"%s" should be name=value' % a)
        out.append([x.strip() for x in a.split('=', 1)])
    return out


def later(b):
    """Press it when this command is done. Nothing in Python holds on to the
    button: it goes with its question, and the next one may get its place.
    For a button of a question: pressed at once, it would end the question while this command still uses it."""
    QMetaObject.invokeMethod(b, 'click', Qt.QueuedConnection)


def seconds(s):
    """'12:31' or '1:02:03' or '75' -> seconds."""
    t = 0.0
    try:
        for p in s.split(':'):
            t = t * 60 + float(p)
    except ValueError:
        raise No('a time such as 12:31')
    return t


class Remote(QObject):
    """w: the window (Main). key: Main's _key(event), the name of an event in the saved files. folder: Studio's
    work folder. version: Main's VERSION."""
    ask = Signal(object)                # from the server's thread to the window's

    def __init__(self, w, key, folder, version):
        super().__init__(w)
        self.w, self.key, self.version = w, key, version
        self.folder, self.file = folder, os.path.join(folder, 'remote.json')
        self.token, self.one = secrets.token_urlsafe(24), threading.Lock()      # the key for this run; one command at a time
        self.ask.connect(self.run, Qt.QueuedConnection)
        self.httpd = ThreadingHTTPServer(('127.0.0.1', 0), self.handler())      # 0: any free port
        self.httpd.daemon_threads = True
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        os.makedirs(folder, exist_ok=True)
        with open(self.file, 'w', encoding='utf-8') as f:
            json.dump(dict(port=self.httpd.server_address[1], token=self.token, pid=os.getpid(), version=version), f)
        QApplication.instance().aboutToQuit.connect(self.close)

    def run(self, job):
        job()

    def close(self):
        """Studio closes: remote.json goes, unless another Studio has written its own over it."""
        try:
            with open(self.file, encoding='utf-8') as f:
                mine = json.load(f).get('token') == self.token
            if mine:
                os.remove(self.file)
        except (OSError, ValueError):
            pass
        threading.Thread(target=self.httpd.shutdown, daemon=True).start()

    # -------------------------------------------------------------- the server
    def handler(me):
        """The class that answers requests, in a thread of its own for each. me = this Remote; self = the request."""
        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                # A web page in a browser on this PC must not get in: it cannot know the key, a browser adds Origin,
                # and a wrong Host means that somebody's own address was pointed at 127.0.0.1.
                n = int(self.headers.get('Content-Length') or 0)
                if self.headers.get('Host') != '127.0.0.1:%d' % me.httpd.server_address[1] or self.headers.get('Origin') or n > 2 ** 20 \
                        or not hmac.compare_digest(self.headers.get('X-Studio-Key', '').encode(), me.token.encode()):
                    self.send_response(403)
                    self.send_header('Content-Length', '0')
                    self.end_headers()
                    return
                try:
                    d = json.loads(self.rfile.read(n))
                    args, flags = [str(x) for x in d['args']], dict(d.get('flags') or {})
                except (ValueError, KeyError, TypeError, AttributeError):
                    ans = dict(ok=False, error='not a command')
                else:
                    with me.one:
                        ans = me.carry_out(args, flags)
                b = json.dumps(ans, ensure_ascii=False, default=str).encode()
                self.send_response(200)
                self.send_header('Content-Type', 'application/json; charset=utf-8')
                self.send_header('Content-Length', str(len(b)))
                self.end_headers()
                self.wfile.write(b)
        return H

    def carry_out(self, args, flags):
        """Server thread: have the window do it. If that opens a question
        there, the answer says which one and does not wait for it.

        A question (QMessageBox.exec) holds the job until it is answered, but the window still takes other work:
        so every .4 s a second small job looks for an open question.
        After 60 s the sender is told that Studio is busy. The job itself is not taken back: it is still done when
        the window is free again. studioctl.py waits 70 s, so that this answer comes first: keep it longer than 60."""
        done = queue.Queue()

        def job():
            try:
                done.put(dict(ok=True, result=self.do(args, flags)))
            except No as e:
                done.put(dict(ok=False, error=str(e)))
            except Exception as e:
                done.put(dict(ok=False, error='%s: %s' % (type(e).__name__, e)))
        self.ask.emit(job)
        end = time.monotonic() + 60
        while time.monotonic() < end:
            try:
                return done.get(timeout=.4)
            except queue.Empty:
                peek = queue.Queue()
                self.ask.emit(lambda peek=peek: peek.put(self.dialog()))
                try:
                    d = peek.get(timeout=.4)
                except queue.Empty:
                    continue                    # the window is busy
                if d:
                    return dict(ok=True, result='Studio asks something', dialog=d)
        return dict(ok=False, error='Studio is still busy with it')

    # ------------------------------------------------------- what is on screen
    def dialog(self):
        """The question that is open: dict(title, text, buttons), or None."""
        d = QApplication.activeModalWidget()
        if d is None:
            return None
        text = [d.text(), d.informativeText()] if isinstance(d, QMessageBox) else [x.text() for x in d.findChildren(QLabel)]
        return dict(title=d.windowTitle(), text=[plain(t) for t in text if t][:30],
                    buttons=[b.text().replace('&', '') for b in d.findChildren(QAbstractButton) if b.isVisible() and b.isEnabled() and b.text()])

    def tab_page(self, x):
        """The tab (its widget) that x is on, or None."""
        t = self.w.tabs
        return next((t.widget(i) for i in range(t.count()) if t.widget(i) is x or t.widget(i).isAncestorOf(x)), None)

    def tab_of(self, x):
        p = self.tab_page(x)
        return self.w.tabs.tabText(self.w.tabs.indexOf(p)) if p else ''

    @staticmethod
    def label(x):
        """What is written on a control, or in front of it: the QLabel before it in the same layout or row."""
        if isinstance(x, QAbstractButton) and x.text():
            return x.text().replace('&', '')

        def words(it):
            return it.widget().text() if it and isinstance(it.widget(), QLabel) else ''

        def seek(lay):
            """None: x is not in this layout. '': it is, but no text stands in front of it."""
            for i in range(lay.count()):
                it = lay.itemAt(i)
                if it.widget() is x or it.layout():
                    got = '' if it.widget() is x else seek(it.layout())
                    if got is None:
                        continue
                    if got:
                        return got
                    if isinstance(lay, QFormLayout):
                        q = lay.labelForField(it.widget() or it.layout())
                        return q.text() if isinstance(q, QLabel) else ''
                    if isinstance(lay, QGridLayout):
                        r, c = lay.getItemPosition(i)[:2]
                        return next((t for t in (words(lay.itemAtPosition(r, k)) for k in range(c - 1, -1, -1)) if t), '')
                    if it.widget() is x:
                        return next((t for t in (words(lay.itemAt(k)) for k in range(i - 1, -1, -1)) if t), '')
                    return ''
            return None
        lay = x.parentWidget().layout() if x.parentWidget() else None
        return plain(seek(lay) or '') if lay else ''

    @staticmethod
    def shows(x):
        """What a control is set to now, or None for a plain button."""
        if isinstance(x, QAbstractButton):
            return x.isChecked() if x.isCheckable() else None
        if isinstance(x, QComboBox):
            return x.currentText()
        if isinstance(x, (QSpinBox, QDoubleSpinBox, QSlider)):
            return x.value()
        if isinstance(x, QLineEdit):
            return x.text()
        if isinstance(x, QPlainTextEdit):
            t = x.toPlainText()
            return t if len(t) < 300 else t[:300] + '… (%d characters)' % len(t)
        if isinstance(x, QListWidget):
            return [x.item(i).text() for i in range(x.count())][:60]
        return None

    def controls(self):
        """[(id, widget)]: an id is the name in the program, or tab/kind/number.
        While a question is open: only the controls of that question.
        A number counts the controls that are there at this moment. It changes when another overlay element is
        selected, so a number of before can be another button: use the name or the label."""
        w = self.w
        root, named, n, out = QApplication.activeModalWidget() or w, {}, {}, []
        if root is w:
            for where, o in (('', w), ('replays.', w.replays), ('overlay.', w.overlay), ('telemetry.', w.tele), ('hotlaps.', w.hot_tab), ('helper.', w.helper), ('script.', w.script_tab), ('rules.', w.dir_tab), ('style.', w.film_tab), ('shown.', w.shown)):
                for k, v in vars(o).items():
                    if isinstance(v, QWidget):
                        named.setdefault(id(v), where + k)
                    elif isinstance(v, dict):
                        for q, x in v.items():
                            if isinstance(x, QWidget):
                                named.setdefault(id(x), '%s%s.%s' % (where, k, q))
        for x in root.findChildren(QWidget):
            if not isinstance(x, KINDS) or x.objectName().startswith(('qt_', 'Scroll')) or isinstance(x.parentWidget(), (QAbstractSpinBox, QComboBox)):
                continue
            if root is w and w.table.isAncestorOf(x):
                continue                        # the events have commands of their own
            k = named.get(id(x))
            if not k:
                base = '%s/%s' % ((self.tab_of(x) or 'window') if root is w else 'dialog', type(x).__name__.lstrip('Q'))
                n[base] = n.get(base, 0) + 1
                k = '%s/%d' % (base, n[base])
            out.append((k, x))
        return out

    def find(self, name):
        """The control with this id, else the one with this text on or before it. No: none, or more than one."""
        all_ = self.controls()
        hit = [x for k, x in all_ if k == name]
        name = OLD_NAMES.get(word(name).lower(), name)
        if not hit:
            hit = [x for k, x in all_ if word(self.label(x)).lower() == word(name).lower()]
            hit = [x for x in hit if x.isVisible()] or hit
            old = [x for x in hit if not w_in(self.w.tele, x)]
            hit = old if len(old) == 1 else hit        # the Telemetry tab has buttons of the same name: a name alone means the one there was before
        # the helper's line repeats the words of a button elsewhere, and "Play and record" stands on the Hot laps page too: the one in the bar is meant
        out = [x for x in hit if not w_in(self.w.helper, x)]
        hit = out if len(out) == 1 else [self.w.rec_btn] if any(x is self.w.rec_btn for x in hit) else hit
        if not hit and word(name).lower() in ('show in the game', 'overlay.game_box'):
            raise No('"Show in the game" is "Show in" now: click shown.where_btns.obs or shown.where_btns.off')
        if not hit:
            raise No('no control "%s": see `controls`' % name)
        if len(hit) > 1:
            raise No('%d controls are called "%s", use an id: %s' % (len(hit), name, ', '.join(k for k, x in all_ if any(x is h for h in hit))))
        return hit[0]

    # ------------------------------------------------------------------ guards
    def race(self):
        if not self.w.race:
            raise No('no race is open in Studio')
        return self.w.race

    def rf2_ok(self):
        """Never a command to rF2 while somebody drives: it must play the replay that is open here."""
        if not self.w.overlay.rf2_now():
            raise No('rF2 does not play the replay that is open in Studio: nothing was sent to it')

    def go(self, page, flags):
        """Bring a tab to the front, so that the change is seen. Not while a video plays."""
        if page and not flags.get('stay') and not self.w.loop and self.w.tabs.currentWidget() is not page:
            self.w.tabs.setCurrentWidget(page)

    def may(self, x, flags):
        """Stops what a command must not do, or not without `sure`. x: the button to press.
        A button that ends in … only opens a question, and that question is looked at when it is answered."""
        t, d = word(self.label(x)), self.dialog()
        said = ' '.join([d['title'], *d['text'], t]) if d else t
        if t.lower() in ('no', 'cancel', 'close'):
            return
        if d and PROGRAM in said:
            raise No('only the user can agree to run an unknown program: it needs a click in Studio')
        if DANGER.search(said) and not flags.get('sure') and (d or not t.endswith('…')):
            raise No('this deletes or replaces something: ask the user, then add --sure. ' + said[:500])
        if (t == 'Fix and record' if d else self.w.helper.changes(x)) and not flags.get('sure'):
            raise No('this changes what OBS shows: ask the user, then add --sure')
        if not d and (t in RF2_BUTTONS or x in (self.w.go_btn, self.w.rec_btn) or self.w.helper.plays(x)):
            self.rf2_ok()

    # ---------------------------------------------------------------- commands
    def do(self, args, flags):
        """One command, in the window's thread. Every one that changes something is written in the Log tab."""
        if not args:
            raise No('no command')
        f = getattr(self, 'do_' + args[0], None)
        if not f:
            raise No('no command "%s". There are: %s' % (args[0], ', '.join(k[3:] for k in dir(self) if k.startswith('do_'))))
        if self.dialog() and args[0] not in ('state', 'dialog', 'answer', 'shot', 'controls', 'set', 'click', 'log'):
            raise No('a question is open in Studio: see `dialog`')
        try:
            out = f(args[1:], flags)
        except IndexError:
            raise No('"%s" needs more words' % args[0])
        if args[0] not in ('state', 'dialog', 'shot', 'controls', 'log', 'events', 'replays') and args[:2] != ['hotlaps', 'others']:
            self.w.say('command: ' + ' '.join(args)[:200])
        return out

    def do_state(self, a, f):
        w, st = self.w, rf2.status()
        r = w.race
        return dict(version=self.version, tab=w.tabs.tabText(w.tabs.currentIndex()), tabs=[w.tabs.tabText(i) for i in range(w.tabs.count())],
                    loading=w.load_bar.text() if not w.load_bar.isHidden() else None,
                    race=dict(name=os.path.splitext(os.path.basename(r['path']))[0], track=r['track'], cars=len(r['roster']), events=len(w.events), in_reel=len(w.picks())) if r else None,
                    style=w.style_name, layout=w.overlay.name, obs_pages=w.overlay.srv.obs_pages if w.overlay.srv else None,
                    playing=w.playing() or None, play=self.play_button(), helper=w.helper.says(),
                    rf2=dict(replay=bool(st.get('live')), same_race=bool(r and w.overlay.rf2_now()), pos=st.get('pos'), rate=st.get('rate'), driver=st.get('driver')),
                    hotlap=w.hot_tab.hot_lbl.text() if r else None, laps_ticked=len(w.hot_tab.ticks), dialog=self.dialog())

    def do_tab(self, a, f):
        t, name = self.w.tabs, ' '.join(a).lower()
        name = OLD_TABS.get(name, name)
        hit = [i for i in range(t.count()) if t.tabText(i).lower() == name] or [i for i in range(t.count()) if name and t.tabText(i).lower().startswith(name)]
        if len(hit) != 1:
            raise No('no tab "%s"' % name)
        t.setCurrentIndex(hit[0])
        return t.tabText(hit[0])

    def do_replays(self, a, f):
        d, q = replayfiles.folder(), ' '.join(a).lower()
        names = [n for n in os.listdir(d) if n.lower().endswith('.vcr') and q in n.lower()]
        return [n[:-4] for n in sorted(names, key=lambda n: -os.path.getmtime(os.path.join(d, n)))]

    def do_open(self, a, f):
        if not self.w.load_bar.isHidden():
            raise No('a replay is being opened already')
        q, all_ = ' '.join(a), self.do_replays([], f)
        hit = all_[:1] if q == 'newest' else [n for n in all_ if n.lower() == q.lower()] or [n for n in all_ if q and q.lower() in n.lower()]
        if len(hit) != 1:
            raise No('%d replays fit "%s": %s' % (len(hit), q, '; '.join(hit[:10])))
        self.w.open(os.path.join(replayfiles.folder(), hit[0] + '.Vcr'))
        return 'opening %s: `state` tells when it is ready' % hit[0]

    def do_log(self, a, f):
        return self.w.log.toPlainText().split('\n')[-int(a[0] if a else 20):]

    def brief(self, i):
        """One event for a list: i is its place in Main.events, the number the commands use."""
        w, e = self.w, self.w.events[i]
        k = self.key(e)
        return dict(i=i, time=e['clock'], kind=e['kind'], text=w.event_text(e), reel=k in w.picks(), **({'hidden': True} if k in w.hidden() else {}))

    def do_events(self, a, f):
        self.race()
        q = ' '.join(a).lower()
        hit = [b for b in map(self.brief, range(len(self.w.events))) if (not q or q in b['text'].lower() or q == b['kind'])
               and (not f.get('kind') or f['kind'] == b['kind']) and (not f.get('reel') or b['reel'])]
        return dict(found=len(hit), events=hit[:int(f.get('max') or 60)])

    def one_event(self, s):
        """The word s as an event: (number, event)."""
        self.race()
        if not s.isdigit() or int(s) >= len(self.w.events):
            raise No('no event %s: see `events`' % s)
        return int(s), self.w.events[int(s)]

    def do_event(self, a, f):
        w = self.w
        # 1. what is asked for: everything is checked before anything is changed
        # todo: the name=value words. k: the event's name in the saved files. t: what goes to Main.save_clip
        i, e = self.one_event(a[0])
        todo, k, c = dict(pairs(a[1:])), self.key(e), w.clip(e)
        bad = set(todo) - {'reel', 'hidden', 'before', 'after', 'camera', 'shots', 'auto', 'comment', 'comment2'}
        if bad:
            raise No('an event has no "%s"' % ', '.join(bad))
        cams = ['outside', 'onboard', 'swing', 'behind'] + (['pass_behind'] if e['kind'] == 'pass' else [])
        if todo.get('camera', 'outside') not in cams:
            raise No('camera should be one of: ' + ', '.join(cams))
        t = {n: float(value(todo[n], 0.0)) for n in ('before', 'after') if n in todo}
        if any(not 0 <= v <= 900 for v in t.values()):
            raise No('before and after go from 0 to 900 seconds')
        if 'camera' in todo:
            t['camera'] = todo['camera']
        if 'shots' in todo:                     # the event's own list of cameras: JSON, or "auto" for none
            how = 'shots is a list like [{"cam":"onboard","secs":6},{"cam":"outside","car":"other"}], or auto. '
            try:
                t['shots'] = None if todo['shots'].lower() in ('auto', 'automatic', 'off', 'none', '') else json.loads(todo['shots'])
                if t['shots'] is not None and not w.clean_shots(e, t['shots'], strict=True):
                    raise ValueError('the list is empty')
            except ValueError as x:
                raise No(how + str(x))
        back = 'auto' in todo and value(todo['auto'], True)
        # what the user set himself on this event and would be gone. The same value again takes nothing away. A single
        # camera that takes the place of another one is not asked about: it is one click to put back
        had, said, gone = w.loops().get(k) or {}, w.words().get(k) or {}, []
        gone += ['%s %g s' % (n, had[n]) for n in ('before', 'after') if n in had and (back or n in t and t[n] != had[n])]
        mine = w.own_shots(e)
        if mine and (back or 'camera' in t or 'shots' in t and w.clean_shots(e, t['shots']) != mine):
            gone.append('the list of %d cameras' % len(mine))
        if back and not mine and w.own_camera(e):
            gone.append('the camera %s' % w.own_camera(e))
        gone += ['%s "%s"' % (m, said[n]) for n, m in (('text', 'comment'), ('alt', 'comment2'))
                 if said.get(n) and (todo.get(m, said[n]) != said[n] or n == 'alt' and todo.get('comment') == '')]
        if gone and not f.get('sure'):
            raise No('this replaces or deletes what the user set on this event: %s. Nothing was changed. Ask the user, then add --sure' % ', '.join(gone))
        on = {n: value(todo[n], True) for n in ('reel', 'hidden') if n in todo}
        # everything is checked: now do it, as the options line of the event does
        if back:
            w.reset_clip(e)                     # auto=on: what was set on the event is forgotten
        if t:
            w.save_clip(e, **t)
        if 'comment' in todo or 'comment2' in todo:
            d = w.words()
            new = dict(d.get(k) or {}, clock=e['clock'], kind=e['kind'])
            new.update({n: todo[m] for n, m in (('text', 'comment'), ('alt', 'comment2')) if m in todo})
            if new.get('text'):
                d[k] = dict(dict(alt=''), **new)
            else:
                d.pop(k, None)
            savefile.write_json(w.wfile(), d, ensure_ascii=False, indent=1)
            w.overlay.marked()
        if 'reel' in on and on['reel'] != (k in w.picks()):
            w.pick_event(e, on['reel'])
        if 'hidden' in on and on['hidden'] != (k in w.hidden()):
            w.toggle_hidden(e)
        if todo:
            w.render_auto()
        # 2. show it in the window
        if not f.get('stay') and not w.loop:
            self.go(w.events_page, f)
            w.open_key = k                      # its options line open, so that the change is seen
            w.set_here(k)                       # and "From: the open event" starts here
            w.fill()
            row = next((n for n, r in enumerate(w.row_ev) if r is e), None)
            if row is not None:
                w.table.selectRow(row)
                w.table.scrollToItem(w.table.item(row, 3))
        elif todo:
            w.fill()
        # 3. the answer: how it plays now, in s before and after the event
        x, y, shots = w.solo(e)
        mine = w.words().get(k) or {}
        c = w.clip(e)
        return dict(self.brief(i), plays=[round(x - e['t'], 1), round(y - e['t'], 1)], camera=c['camera'], shots=c['shots'], own=k in w.loops(),
                    views=[[round(s[0] - e['t'], 1), s[2]] for s in shots], comment=mine.get('text'), comment2=mine.get('alt'))

    def do_style(self, a, f):
        """The filming style (core/filming.py): show it, pick another, or change settings of the one in use."""
        w = self.w
        if a and a[0] == 'use':
            name = ' '.join(a[1:])
            if name not in w.styles.names():
                raise No('no style "%s". There are: %s' % (name, ', '.join(w.styles.names())))
            self.go(w.film_tab, f)
            w.film_tab.choose(name)
            return w.style_name
        new = {}
        for n, v in pairs(a):
            s, _, k = n.lower().partition('.')
            if (s, k) not in filming.KNOWN:
                raise No('no setting "%s": write section.setting, see `style`' % n)
            try:
                new[s, k] = filming.KNOWN[s, k][0].read(v.lower())
            except ValueError as e:
                raise No('%s %s' % (n, e))
        if new:
            if w.film_tab.dirty():
                raise No('the Filming style tab has changes that are not saved')
            if w.style_bad:
                raise No('the style in use has a mistake in it')
            w.change_style(new)
            w.show_rules()
            if w.race:
                w.render_auto()
                w.fill()
            self.go(w.film_tab, f)
        return dict(name=w.style_name, styles=w.styles.names(),
                    settings={'%s.%s' % k: t.show(w.film[k]) for k, (t, _, _) in filming.KNOWN.items() if not new or k in new})

    def do_rules(self, a, f):
        """The rule set in use, as a profile: pick, import, run."""
        w, t = self.w, self.w.dir_tab
        page, what = self.tab_page(w.r_rules), a[0] if a else ''
        if what not in ('', 'use', 'import', 'pick'):
            raise No('rules [use NAME | import FILE | pick]')
        if what and t.busy:
            raise No('the rules are reading the race: wait')
        if what and t.dirty():
            raise No('the Clip picking tab has changes that are not saved')
        if what == 'use':
            name = ' '.join(a[1:])
            hit = [n for n in t.folder.names() if n.lower() == name.lower()]
            if not hit:
                raise No('no rules "%s". There are: %s' % (name, ', '.join(t.folder.names())))
            self.go(page, f)
            t.choose(hit[0])
        elif what == 'import':
            path = ' '.join(a[1:])
            base = filming.good_name(os.path.splitext(os.path.basename(path))[0])
            try:
                text = t.folder._read(path)
            except (OSError, ValueError) as e:
                raise No('the file cannot be read: %s' % e)
            try:                                # it may be a rule set, or a filming style in the same kind of file
                try:
                    kind, prog = directing.from_answer(text[:directing.MAX])
                except directing.Bad:
                    style = filming.from_answer(text[:directing.MAX])
                    if not style:
                        raise
                    if w.film_tab.dirty():
                        raise No('the Filming style tab has changes that are not saved')
                    t.take_style(style, base)
                    self.go(w.film_tab, f)
                    return 'filming style "%s" is imported and in use' % w.style_name
                if kind != 'rules':
                    raise No('this is a script for one race, not rules')
                compile(prog, base, 'exec')
            except (directing.Bad, SyntaxError, ValueError) as e:
                raise No('it cannot be used: %s' % e)
            name = t.folder.free(base or 'Imported rules')
            t.folder.save(name, prog)           # not trusted: Studio asks the user before it first runs
            t.use(name)
            self.go(page, f)
        elif what == 'pick':
            self.race()
            self.go(page, f)
            t.run()
            return t.info.toPlainText()
        return dict(name=t.name, rules=t.folder.names(), asks_before_first_run=not t.trusted(t.saved))

    def do_layout(self, a, f):
        """The overlay's layouts. use: OBS shows the other one at once."""
        o = self.w.overlay
        if a and a[0] == 'use':
            name = ' '.join(a[1:])
            if name not in o.layouts():
                raise No('no layout "%s". There are: %s' % (name, ', '.join(o.layouts())))
            o.open_layout(name)
            self.go(o, f)
        return dict(name=o.name, layouts=o.layouts(),
                    elements={k: dict(name=e['name'], on=e['on'], x=e['x'], y=e['y'], w=e['w'], h=e['h']) for k, e in o.layout_d['elements'].items()})

    def do_el(self, a, f):
        """One element of the overlay. A name may be a path: cols.gap.on = in the list cols, the one with id gap, its
        on. The type of the value there now says what is allowed (see value)."""
        o = self.w.overlay
        els = o.layout_d['elements']
        hit = [k for k in els if k == a[0]] or [k for k, e in els.items() if e['name'].lower() == a[0].lower()]
        if len(hit) != 1:
            raise No('no element "%s". There are: %s' % (a[0], ', '.join(els)))
        id_, e = hit[0], els[hit[0]]
        box, jobs = {}, []
        for n, s in pairs(a[1:]):
            path = n.split('.')
            if path[0] == 'opts':
                path = path[1:]
            if path[-1:] in (['type'], ['id'], ['file'], []):
                raise No('%s cannot be set' % n)
            if n in ('x', 'y', 'w', 'h'):
                box[n] = float(value(s, 0))
                if abs(box[n]) > 4000:
                    raise No('%s is outside the picture' % n)
                continue
            # d: the dict that holds the value. A name of the element itself comes before one of its options.
            d = e if path[0] in e and path[0] != 'opts' else e['opts']
            for p in path[:-1]:
                d = d.get(p) if isinstance(d, dict) else next((c for c in d if c.get('id') == p), None) if isinstance(d, list) else None
            k = path[-1]
            if not isinstance(d, dict) or k not in d and not (k == 'turn' and 'id' in d):      # a tower column says "turn" only when it is
                raise No('%s has no "%s": see `el %s`' % (id_, n, id_))
            v = value(s, d.get(k, False))
            if k in ('op', 'bga') and not 0 <= v <= 100 or k == 'fs' and not 6 <= v <= 200:
                raise No('%s is out of range' % n)
            jobs.append((d, k, v))
        if jobs or box:
            o.select(id_)

            def go():
                for d, k, v in jobs:
                    d[k] = v
                if box:
                    o.set_box(e, **box)
            o.change('command%f' % time.monotonic(), go, form=True)       # each command is one undo
            o.fill_list()
            self.go(o, f)
        return e

    def do_undo(self, a, f):
        if not self.w.overlay.undo_stack:
            raise No('nothing to undo in the overlay')
        self.w.overlay.undo()
        return 'undone'

    def do_preview(self, a, f):
        o = self.w.overlay
        self.race()
        o.scrub.setValue(int((seconds(a[0]) + (o.data.green if o.data else 0)) * 4))      # the slider has 4 steps a second, from the start of the replay
        self.go(o, f)
        return o.t_lbl.text()

    def do_controls(self, a, f):
        q, tab, out = ' '.join(a).lower(), str(f.get('tab') or '').lower(), []
        tab = OLD_TABS.get(tab, tab)
        for k, x in self.controls():
            lb = self.label(x)
            if (not q or q in k.lower() or q in lb.lower()) and (not tab or self.tab_of(x).lower() == tab):
                d = dict(id=k, label=lb, value=self.shows(x))
                if isinstance(x, QComboBox):
                    d['choices'] = [x.itemText(i) for i in range(x.count())][:40]
                if not x.isEnabled():
                    d['off'] = True
                out.append(d)
        return out

    def play_button(self):
        """The one play button: what is on it, what it is set to play, and why it cannot."""
        w, t = self.w, self.w.transport()
        return dict(button=word(t['text']), what=w.what_box.currentText(), start=w.from_box.currentText() if w.what_box.currentData() in recording.WHAT else None,
                    cannot=t['why'], says=w.now_lbl.text() or None)

    def old_play(self, name):
        """A play button of before the one play button, pressed by its old name."""
        w, to = self.w, OLD_PLAY[name]
        self.race()
        self.rf2_ok()
        if to is None:
            w.stop_loop()
            return 'stopped'
        if name == 'play':                      # let rF2 run: nothing when it runs already, never a stop
            if (rf2.status().get('rate') or 0) <= 0.05:
                w.send(rf2.play)
            return 'plays'
        if w.busy():
            w.stop_loop()
        w.pick_what(to[0])
        w.pick_from(to[1])
        t = w.transport()
        if t['why']:
            raise No('cannot play: ' + t['why'])
        w.transport_go()
        return 'pressed "%s"%s' % (word(t['text']), '' if w.busy() or to[0] == 'rf2' else ', not started: ' + (w.now_lbl.text() or 'see `log`'))

    def do_click(self, a, f):
        try:
            x = self.find(' '.join(a))
        except No:
            if self.dialog() or word(' '.join(a)).lower() not in OLD_PLAY:
                raise
            return self.old_play(word(' '.join(a)).lower())
        if not isinstance(x, QAbstractButton):
            raise No('not a button: use `set`')
        if not x.isEnabled():
            raise No('"%s" cannot be pressed now' % self.label(x))
        self.may(x, f)
        if self.dialog():
            later(x)                            # a button of a question
        else:
            self.go(self.tab_page(x), f)
            said = self.label(x)
            x.click()
            return 'pressed "%s"' % said
        return 'pressed "%s"' % self.label(x)

    def do_set(self, a, f):
        """Give a control a value. Qt sends activated, textEdited and editingFinished only when a person does it, and
        Studio listens to those: so they are sent here by hand."""
        x, s = self.find(a[0]), ' '.join(a[1:])
        if not x.isEnabled():
            raise No('"%s" cannot be changed now' % a[0])
        if x is self.w.dir_tab.text:
            raise No('a rule set is a program: its text is only changed in Studio. `rules use` and `rules import` pick another')
        lb = self.label(x)
        if not self.dialog():
            self.go(self.tab_page(x), f)
        if isinstance(x, QAbstractButton):
            if not x.isCheckable():
                raise No('a button: use `click`')
            self.may(x, f)
            v = value(s, True)
            if x.isChecked() != v:
                x.click()
            return dict(label=lb, value=v)
        if isinstance(x, QComboBox):
            i = next((i for i in range(x.count()) if x.itemText(i).lower() == s.lower()), -1)
            if i < 0:
                raise No('choices: ' + ', '.join(x.itemText(i) for i in range(x.count())))
            s = x.itemText(i)
            if x is self.w.rules_box and not self.w.rules_known(s):
                raise No('the event rules "%s" are a program that is new here or was changed outside Studio: only the user can agree to run it, by picking it in Studio' % s)
            x.setCurrentIndex(i)
            x.activated.emit(i)
            x.textActivated.emit(s)
            return dict(label=lb, value=s)
        if isinstance(x, (QSpinBox, QDoubleSpinBox, QSlider)):
            v = value(s, 0)
            if not x.minimum() <= v <= x.maximum():
                raise No('goes from %g to %g' % (x.minimum(), x.maximum()))
            x.setValue(v if isinstance(x, QDoubleSpinBox) else int(v))
            return dict(label=lb, value=v)
        if isinstance(x, QLineEdit):
            x.setText(s)
            x.textEdited.emit(s)
            x.editingFinished.emit()
            return dict(label=lb, value=s)
        if isinstance(x, QPlainTextEdit) and not x.isReadOnly():
            x.setPlainText(s)
            return dict(label=lb, value='%d characters' % len(s))
        raise No('this cannot be set here')

    def do_dialog(self, a, f):
        return self.dialog() or 'no question is open'

    def do_answer(self, a, f):
        d = QApplication.activeModalWidget()
        if not d:
            raise No('no question is open')
        b = [x for x in d.findChildren(QAbstractButton) if x.isVisible() and x.text().replace('&', '').lower() == ' '.join(a).lower()]
        if len(b) != 1:
            raise No('the buttons are: ' + ', '.join(self.dialog()['buttons']))
        self.may(b[0], f)
        later(b[0])
        return 'pressed "%s"' % b[0].text().replace('&', '')

    def do_play(self, a, f):
        """play = the video, play I = loop event I, play on = let rF2 run."""
        self.race()
        e = self.one_event(a[0])[1] if a and a[0] != 'on' else None
        self.rf2_ok()
        if a and e is None:
            self.w.send(rf2.play)
            return 'plays'
        if e is not None:
            w = self.w
            self.go(w.events_page, f)
            if w.search_wait.isActive():
                w.fill()
            if not any(r is e for r in w.row_ev):
                raise No('this event is not in the list as it is filtered: clear the filter first')
            if not ((w.loop and w.loop['e'] is e) or w.cueing is e):       # it plays already: a second press would stop it
                w.play_clicked(e)
                if not w.busy():
                    raise No('not started: ' + (w.now_lbl.text() or 'see `log`'))
            return 'loops %s %s' % (e['clock'], e['kind'])
        was = self.w.reel
        self.w.play_picked()
        if not self.w.reel or self.w.reel is was:       # as in do_hotlaps
            raise No('not started: ' + (self.w.note[0] or self.w.now_lbl.text() or 'see `log`'))
        return self.w.playing()

    def lap(self, i):
        """One lap for a list: i is its place in HotLapsTab.laps, the number the commands use. It does not move with the sorting or the filter."""
        t = self.w.hot_tab
        x = t.laps[i]
        return dict(i=i, driver=x.driver, car=x.car, lap=x.lap, time=x.time, s1=x.s1, s2=x.s2, s3=x.s3, note=hotlaps.note(x), ticked=t.key(x) in t.ticks, **({'hot': True} if t.is_hot(x) else {}))

    def one_lap(self, s):
        if not s.isdigit() or int(s) >= len(self.w.hot_tab.laps):
            raise No('no lap %s: see `hotlaps`' % s)
        return self.w.hot_tab.laps[int(s)]

    def do_hotlaps(self, a, f):
        """The Hot laps tab: list, tick, play, the lap to compare with, laps of other sessions, and a replay of the ticked laps."""
        self.race()
        w, t = self.w, self.w.hot_tab
        what = a[0] if a and a[0] in ('tick', 'untick', 'order', 'undo', 'play', 'hot', 'others', 'look', 'add', 'set', 'make') else 'list'
        rest = a if what == 'list' else a[1:]
        if what == 'list':
            q, most = ' '.join(rest).lower(), int(f.get('max') or 60)
            best = {t.key(x) for x in hotlaps.best(t.laps)}
            hit = [x for i, x in ((i, self.lap(i)) for i in range(len(t.laps))) if (not q or q in x['driver'].lower() or q in x['note'].lower()) and (not f.get('ticked') or x['ticked'])
                   and (not f.get('best') or t.key(t.laps[i]) in best)]
            return dict(found=len(hit), laps=hit[:most], compare=t.hot_lbl.text())
        self.go(t, f)
        if what in ('tick', 'untick'):
            if not rest:
                raise No('hotlaps %s I... | best | all' % what)
            some = hotlaps.best(t.laps) if rest == ['best'] else t.laps if rest == ['all'] else [self.one_lap(s) for s in rest]
            keys = {t.key(x) for x in some}
            t.set_ticks(t.ticks | keys if what == 'tick' else t.ticks - keys)
        elif what == 'undo':
            t.undo()
        elif what == 'order':
            if rest in (['slow'], ['fast'], ['own']):
                t.set_order(rest[0])
            else:
                keys = [t.key(self.one_lap(s)) for s in rest]
                if set(keys) != t.ticks or len(keys) != len(t.ticks):
                    raise No('hotlaps order slow | fast | own | the numbers of all ticked laps, in the order they shall play')
                t.set_order('own', keys)
        elif what == 'play':
            x = [self.one_lap(rest[0])] if rest else None
            self.rf2_ok()
            was = w.reel
            w.play_laps(x)
            if not w.reel or w.reel is was:     # refused: what played before plays on, and the text beside the button is about that
                raise No('not started: ' + (w.note[0] or w.now_lbl.text() or 'see `log`'))
            return w.playing()
        elif what == 'hot':
            if rest == ['none']:
                t.choose(None)
            elif rest and rest[0].isdigit() and len(rest[0]) < 12:         # the id of a lap of another session has 12 characters
                t.choose(self.one_lap(rest[0]))
            else:
                g = next((g for x in t.found for g in x.laps or () if rest and g.id == rest[0]), None)
                if not g:
                    raise No('no such lap: hotlaps hot I | ID | none. The ids are in `hotlaps others`')
                t.choose(g)
            return t.hot_lbl.text()
        elif what == 'others':
            q, most = ' '.join(rest).lower(), int(f.get('max') or 60)
            rows = [dict(file=x.path, kind=x.kind, date=x.date, track=x.track, **(
                dict(cannot_be_used=x.why) if x.why is not None else dict(not_read_yet=True) if x.laps is None else
                dict(laps=[dict(id=g.id, driver=g.driver, lap=g.lap, time=g.time, note=g.note) for g in x.laps]))) for x in t.found]
            rows = [r for r in rows if not q or q in str(r).lower()]
            return dict(looking=t.looking, says=t.look_lbl.text(), found=len(rows), files=rows[:most])
        elif what == 'look':
            if not t.looking:
                t.look()
            return 'looking: `hotlaps others` tells what was found'
        elif what == 'add':
            path = ' '.join(rest)
            if not os.path.isfile(path):
                raise No('there is no file %s' % path)
            t.add_files([path])
            return 'reading: `hotlaps others` tells what is in it'
        elif what == 'set':
            for n, v in pairs(rest):
                if n in ('before', 'after'):
                    v = value(v, 0.0)
                    if not 0 <= v <= 60:
                        raise No('%s goes from 0 to 60 seconds' % n)
                    getattr(t, n).setValue(v)
                elif n == 'camera' and t.camera.findData(v) >= 0:
                    t.camera.setCurrentIndex(t.camera.findData(v))
                else:
                    raise No('before=S, after=S or camera=%s' % ' | '.join(t.camera.itemData(i) for i in range(t.camera.count())))
            return dict(before=t.before.value(), after=t.after.value(), camera=t.camera.currentData())
        elif what == 'make':
            why = t.cannot_make()
            if why:
                raise No(why)
            t.make()
            return t.done.text()
        at = {t.key(x): i for i, x in enumerate(t.laps)}
        return dict(ticked=[at[t.key(x)] for x in t.ticked_laps()], order=t.order, plays=t.long_lbl.text())

    def do_stop(self, a, f):
        self.rf2_ok()
        self.w.stop_loop()
        return 'stopped'

    def do_seek(self, a, f):
        self.race()
        s = seconds(a[0])
        self.rf2_ok()
        if rf2.wait():                          # a jump right after a load can crash rF2 (core/rf2.py, LOADED)
            raise No(rf2.wait() or 'rF2 has just loaded this replay: try again')
        rf2.seek(s + next((e['t'] for e in self.w.events if e['kind'] == 'start'), 0.0))
        return 'rF2 to %s' % a[0]

    def do_shot(self, a, f):
        """A picture of Studio's window only (or of its question), not of the screen."""
        p = os.path.join(self.folder, 'remote_shot.png')
        (QApplication.activeModalWidget() or self.w).grab().save(p)
        return p
