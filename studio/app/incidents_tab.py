"""The Race director tab: incidents between cars, one after the other, for a race director who looks into them.

Judging is up to the race director, so nothing on this page says who was right: no verdict, no colour
that means guilt, no driver named as the one a rule speaks against. Finding and measuring is core/incidents.py; the two pictures are app/incidentview.py; the limits
are core/stewardrules/Standard.py. Here: the list, the time, the words, the
rules box, and the button that takes rF2 to the moment.

Nothing is searched until the tab is looked at: it needs every record of the replay (fulltrace), 1 to 10 s. That runs in a thread of its own; what
it finds comes back through the signal `back`. ask_n is the number of the search: an answer for another race, or for rules that were changed since, is thrown away.
Nothing here changes the events, the video, the overlay or a file of the race. rF2 is only touched by the button "Watch in rF2"."""
import os
import subprocess
import threading
import time
import traceback

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (QAbstractItemView, QComboBox, QHBoxLayout, QHeaderView, QLabel, QMessageBox, QPushButton, QSizePolicy, QSlider, QSplitter, QTableWidget,
                               QTableWidgetItem, QTextBrowser, QVBoxLayout, QWidget)

import directing
import drivers
import fulltrace
import incidents
import passinfo
import raceread
import rf2
import savefile
from incidentview import Above, Graphs
from room import Cut

COLS = (('Time', 62), ('Lap', 34), ('Cars', 190), ('What', 100), ('Noted', 130))
SHOW = (('look', 'To look at'), ('contact', 'Contacts'), ('pass', 'Overtakes'), ('weave', 'Weaving'), ('all', 'All'))
RATES = ((.25, '1/4 speed'), (.5, '1/2 speed'), (1.0, 'Real speed'))
FRAME = 33            # ms between two pictures while it plays here


class Stopped(Exception):
    """Another race or a new search: this one is of no use any more."""


def fits(i, show, car):
    """Is this incident in the list? show: a word of SHOW. 'look' = every contact, and what else has something to point out."""
    k = set(i['kinds'])
    ok = {'all': True, 'look': bool(i['notes']) or bool(k & {'contact', 'possible'}),
          'contact': bool(k & {'contact', 'possible'}), 'pass': bool(k & {'pass', 'lapping', 'side by side'}), 'weave': 'weave' in k}[show]
    return ok and (car is None or car in i['cars'])


class IncidentsTab(QWidget):
    back = Signal(object)                # work for the window's thread, from the search

    def __init__(self, main, data, load, save):
        super().__init__()
        self.w, self.load, self.save = main, load, save
        self.race, self.full, self.found, self.rows, self.i, self.sc = None, None, None, [], None, None
        self.ask_n, self.running, self.failed = 0, False, ''
        self.keep = None                 # (moment, cars) of the incident that was looked at when a new search began
        self.cued = None                 # (Main.cue_n, incident) of the last "Watch in rF2", see watching()
        self.look_t = QTimer(self)       # the word on that button, while rF2 plays: anything else may stop it
        self.look_t.setInterval(400)
        self.look_t.timeout.connect(self.draw_watch)
        self.back.connect(lambda f: f())
        self.play = QTimer(self)
        self.play.setInterval(FRAME)
        self.play.timeout.connect(self.step)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(6, 8, 6, 4)
        top = QHBoxLayout()
        lay.addLayout(top)
        self.show_box, self.car_box, self.rules_box = QComboBox(), QComboBox(), QComboBox()
        for k, t in SHOW:
            self.show_box.addItem(t, k)
        self.show_box.setToolTip('Which incidents are listed. "To look at": every contact, and what else has something to point out')
        self.car_box.setToolTip('Only the incidents of this driver')
        self.car_box.setMinimumWidth(130)
        self.car_box.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.rules_box.setToolTip('The limits file: every limit, and what is pointed out. It is a Python file that you can change')
        self.show_box.currentIndexChanged.connect(self.fill)
        self.car_box.currentIndexChanged.connect(self.fill)
        self.count = Cut('')
        self.count.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.again = QPushButton('Search again')
        self.again.setToolTip('Reads the limits file again and goes through the whole race once more')
        self.again.clicked.connect(self.reload)
        folder = QPushButton('Limits folder')
        folder.setToolTip('Opens the folder with the limits files. Open one with Notepad to change its limits, save it, then press "Search again"')
        folder.clicked.connect(lambda: subprocess.Popen('explorer "%s"' % os.path.normpath(self.files.path)))
        for x in (QLabel('Show'), self.show_box, self.car_box):
            top.addWidget(x)
        top.addWidget(self.count, 1)
        self.rules_say = Cut('')                    # gives way in a small window; the whole of it is in the pop-up
        self.rules_say.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.rules_say.setStyleSheet('color:#ff6b6b')
        self.rules_say.hide()
        top.addWidget(self.rules_say, 2)
        for x in (QLabel('Limits'), self.rules_box, folder, self.again):
            top.addWidget(x)
        self.halves = QSplitter(Qt.Horizontal)
        lay.addWidget(self.halves, 1)
        t = self.table = QTableWidget(0, len(COLS))
        t.setHorizontalHeaderLabels([c for c, _ in COLS])
        for n, (_, w) in enumerate(COLS):
            t.setColumnWidth(n, w)
        t.horizontalHeader().setSectionResizeMode(2, QHeaderView.Stretch)
        t.verticalHeader().setVisible(False)
        t.verticalHeader().setDefaultSectionSize(26)
        t.setEditTriggers(QAbstractItemView.NoEditTriggers)
        t.setSelectionBehavior(QAbstractItemView.SelectRows)
        t.setSelectionMode(QAbstractItemView.SingleSelection)
        t.setAlternatingRowColors(True)
        t.setWordWrap(False)
        t.setMinimumWidth(260)
        t.setToolTip('The incidents in the order of the race. Click one to see it')
        t.currentCellChanged.connect(lambda r, *_: self.choose(r))
        self.halves.addWidget(t)
        right = QWidget()
        r = QVBoxLayout(right)
        r.setContentsMargins(4, 0, 0, 0)
        r.setSpacing(4)
        self.head = Cut('')
        self.head.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.head.setStyleSheet('font-weight:600')
        r.addWidget(self.head)
        self.halves.addWidget(right)
        self.stack = QSplitter(Qt.Vertical)
        r.addWidget(self.stack, 1)
        self.above, self.graphs = Above(), Graphs()
        self.above.setToolTip('The road from above, the cars go to the right. Beside each line: green = throttle, red = brake, wider = more. Ring with a cross = contact, arrow = the push on that car as rF2 recorded it (its time is after the name when that is another moment), dashed ring = where they were closest. Wheel: closer. Drag: move. Double-click: back')
        self.graphs.setToolTip('Click or drag to another moment')
        up = QWidget()
        u = QVBoxLayout(up)
        u.setContentsMargins(0, 0, 0, 0)
        u.setSpacing(4)
        u.addWidget(self.above, 1)
        u.addLayout(self._controls())
        self.stack.addWidget(up)
        self.words = QTextBrowser()
        self.words.setMinimumSize(220, 120)
        self.words.setStyleSheet('QTextBrowser{background:#15181e;border:none;font-size:9pt}')
        self.words.setToolTip('What was measured. The words can be copied')
        low = QSplitter(Qt.Horizontal)
        low.addWidget(self.graphs)
        low.addWidget(self.words)
        low.setSizes([560, 440])
        self.stack.addWidget(low)
        self.stack.setSizes([420, 300])
        self.halves.setSizes([430, 900])
        for s in (self.halves, self.stack, low):
            s.setChildrenCollapsible(False)
        self.graphs.moved.connect(self.see)
        kept = load()
        self.files = savefile.folder(directing.Folder, getattr(main, 'say_start', print), os.path.join(data, 'stewardrules'), kept.get('stewardrules_installed') or {}, incidents.SHIPPED)
        if self.files.installed != kept.get('stewardrules_installed'):
            save(stewardrules_installed=self.files.installed)
        self.fill_rules(kept.get('steward_rules') or 'Standard')
        self.use_rules(self.rules_box.currentText(), quiet=True)
        self.rules_box.textActivated.connect(lambda n: self.use_rules(n) and self.search())
        self.draw()

    def _controls(self):
        row = QHBoxLayout()
        self.play_btn = QPushButton('\u25B6 Play here')
        self.play_btn.setToolTip('Moves the cars in the picture above. rF2 is not touched')
        self.play_btn.clicked.connect(self.toggle)
        self.rate = QComboBox()
        for v, t in RATES:
            self.rate.addItem(t, v)
        self.rate.setCurrentIndex(1)
        self.rate.setToolTip('How fast the picture above plays')
        self.slide = QSlider(Qt.Horizontal)
        self.slide.setToolTip('The moment that is shown')
        self.slide.valueChanged.connect(lambda v: self.see(self.lo + v / 100, slide=False))
        self.at = QLabel('')
        self.at.setMinimumWidth(58)
        self.at.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.view = QComboBox()
        self.view.addItems(['Follow the cars', 'The whole incident'])
        self.view.setToolTip('What the picture above shows')
        self.view.currentIndexChanged.connect(lambda n: self.above.look(n == 0))
        self.jump = QPushButton('Watch in rF2')
        self.jump.setToolTip('Takes rF2\'s replay to a few seconds before this incident, on the first car, and plays it. rF2 must have this replay open. Press again, or Esc, to stop')
        self.jump.clicked.connect(self.watch)
        for x in (self.play_btn, self.rate):
            row.addWidget(x)
        row.addWidget(self.slide, 1)
        for x in (self.at, self.view, self.jump):
            row.addWidget(x)
        self.lo, self.hi, self.now = 0.0, 1.0, 0.0
        return row

    # ------------------------------------------------------------- the race
    def set_race(self, race):
        """Another race, or None. Called at every opening, also while a search runs."""
        self.ask_n += 1
        self.play.stop()
        self.race, self.full, self.found, self.failed, self.running, self.keep, self.cued = race, None, None, '', False, None, None
        self.car_box.blockSignals(True)
        self.car_box.clear()
        self.car_box.addItem('All drivers', None)
        for c, r in sorted((race or {}).get('roster', {}).items(), key=lambda x: drivers.label(race, x[0]).lower()):
            if not r.get('safetyCar'):
                self.car_box.addItem(drivers.label(race, c), c)
        self.car_box.blockSignals(False)
        self.fill()
        if race and self.isVisible():
            self.search()

    def showEvent(self, ev):
        super().showEvent(ev)
        self.fill_rules(self.rules_box.currentText())        # a copy that was put in the folder meanwhile
        if self.race and self.found is None and not self.running and not self.failed:
            QTimer.singleShot(0, self.search)

    def hideEvent(self, ev):
        super().hideEvent(ev)
        self.play.stop()
        self.draw()

    def reload(self):
        self.fill_rules(self.rules_box.currentText())
        if self.use_rules(self.rules_box.currentText()):
            self.search()

    def search(self):
        """Goes through the race in a thread. The list of events is taken as it is now: the window may change it meanwhile."""
        if not self.race:
            return
        self.ask_n += 1
        n, race, events, crn = self.ask_n, self.race, list(self.w.base_events), list(getattr(self.w, 'corners', None) or passinfo.corners(self.race.get('track')))
        if self.i:
            self.keep = self.i['t'], set(self.i['cars'])
        self.found, self.failed, self.running, full = None, '', True, self.full
        self.fill()

        def say(share, words):
            if n != self.ask_n:
                raise Stopped()
            self.back.emit(lambda: n == self.ask_n and self.count.setText('%s ... %d %%' % (words, 100 * share)))

        def work():
            try:
                f = full or fulltrace.load(race['path'], lambda x: say(x, 'Reading every record of the replay'))
                got = incidents.find(race, events, f, crn, say)
                self.back.emit(lambda: self.done(n, f, got, ''))
            except Stopped:
                pass
            except BaseException as e:             # also a replay that is gone, no room for the file, or exit() in a rules file: done() has to come back
                why, all_ = '%s: %s' % (type(e).__name__, e), traceback.format_exc()
                self.back.emit(lambda: self.done(n, None, [], why, all_))
        threading.Thread(target=work, name='incidents', daemon=True).start()

    def done(self, n, full, got, why, all_=''):
        if n != self.ask_n:
            return
        self.running, self.full, self.found, self.failed = False, full, None if why else got, why
        self.again.setEnabled(True)
        k, self.keep = self.keep, None
        if k and self.found:                        # the incident that was looked at: another limit can join or split it, so the nearest one with a car of it
            near = [i for i in self.found if k[1] & set(i['cars']) and abs(i['t'] - k[0]) < 5]
            self.i, self.sc = min(near, key=lambda i: (len(k[1] ^ set(i['cars'])), abs(i['t'] - k[0])), default=None), None
        self.w.say('race director: ' + ('FAILED\n' + all_.rstrip() if why else '%d incidents, limits %s%s' % (len(got), incidents.NAME, ' ' + incidents.ERROR if incidents.ERROR else '')))
        self.fill()

    # ------------------------------------------------------------- the list
    def name(self, c, t):
        n = self.number(c, t)
        return ('#%s ' % n if n else '') + drivers.at(self.race, c, t)

    def number(self, c, t):
        d = self.w.overlay.data
        return d.number(c, t) if d and self.w.overlay.race is self.race else ''

    def what(self, i):
        return incidents.title(i)

    def fill(self, *_):
        show, car, was, T = self.show_box.currentData(), self.car_box.currentData(), self.i, self.table
        self.rows = [i for i in self.found or () if fits(i, show, car)]
        T.blockSignals(True)
        T.setRowCount(0)
        T.setRowCount(len(self.rows))
        green = raceread.green(self.race['raw']) if self.race else 0
        for r, i in enumerate(self.rows):
            for c, s in enumerate((raceread.clock(i['t'] - green), str(i['lap'] or ''), ', '.join(self.name(x, i['t']) for x in i['cars']), self.what(i), ', '.join(dict.fromkeys(x['words'] for x in i['notes'])))):
                x = QTableWidgetItem(s)
                x.setToolTip(s if c != 4 else '\n'.join(x['text'] for x in i['notes']) or 'Nothing to point out')
                T.setItem(r, c, x)
        T.blockSignals(False)
        if self.found is not None:
            n = len(self.found) - len(self.rows)
            self.count.setText('%d of %d%s' % (len(self.rows), len(self.found), ', the other %d are under "All"' % n if n and show == 'look' else ''))
        elif self.failed:
            self.count.setText('Not searched: ' + self.failed)
        elif not self.running:
            self.count.setText('' if self.race else 'Open a replay first')
        row = next((r for r, i in enumerate(self.rows) if i is was), 0 if self.rows else -1)
        if row >= 0:
            T.setCurrentCell(row, 0)
        self.choose(row)

    def choose(self, r):
        i = self.rows[r] if 0 <= r < len(self.rows) else None
        if i is self.i and self.sc is not None and i is not None:
            return
        self.play.stop()
        self.i, self.sc = i, None
        if i:
            S = incidents.settings()
            self.lo, self.hi = min(i['a'] - S['BEFORE'], i['t'] - .5), max(i['b'] + S['AFTER'], i['t'] + .5)        # also with 0 and 0 in the file
            self.sc = incidents.Scene(self.race, self.full, i['cars'], self.lo, self.hi, incidents.line(self.race))
            self.above.lo, self.above.hi = self.lo, self.hi
            names = {c: self.name(c, i['t']) for c in i['cars']}
            self.slide.blockSignals(True)
            self.slide.setRange(0, round((self.hi - self.lo) * 100))
            self.slide.blockSignals(False)
            self.above.set(self.sc, i, names)
            self.graphs.set(self.sc, i, names, self.lo, self.hi)
            self.see(i['t'])
        else:
            self.above.set(None, None, {})
            self.graphs.set(None, None, {})
        self.draw()

    def draw(self):
        """The words and the buttons."""
        i = self.i
        for x in (self.play_btn, self.slide, self.jump, self.view, self.rate):
            x.setEnabled(bool(i))
        self.again.setEnabled(bool(self.race) and not self.running)
        self.draw_watch()
        self.play_btn.setText('\u23F8 Stop here' if self.play.isActive() else '\u25B6 Play here')
        if not i:
            self.head.setText('')
            self.at.setText('')
            self.words.setHtml('')
            return
        green = raceread.green(self.race['raw'])
        self.head.setText('%s%s%s   %s' % (raceread.clock(i['t'] - green), ', lap %d' % i['lap'] if i['lap'] else '', ', ' + i['corner'] if i['corner'] else '', self.what(i)))
        self.words.setHtml(self.html(i))

    def html(self, i):
        import html as h
        e = h.escape
        name = lambda c: e(drivers.at(self.race, c, i['t']))
        out = ['<p><b>%s</b><br>%s</p>' % (e(x['words']), e(x['text'])) for x in i['notes']]
        for x in i['unsure']:
            out.append('<p style="color:#f6c343">Not known: %s</p>' % e(x))
        if i['first_lap']:
            out.append('<p style="color:#9aa3b2">First lap.</p>')
        for head, rows in incidents.summary(self.race, i):
            out.append('<p><b>%s</b><br>%s</p>' % (e(head), '<br>'.join(e(r) for r in rows)))
        out.append('<p style="color:#9aa3b2">Studio measures, the race director decides. Positions are those the recording PC had: online, each driver saw the others a little differently.</p>')
        return ''.join(out)

    # ------------------------------------------------------------- the moment
    def see(self, t, slide=True):
        self.now = min(max(t, self.lo), self.hi)
        if slide:
            self.slide.blockSignals(True)
            self.slide.setValue(round((self.now - self.lo) * 100))
            self.slide.blockSignals(False)
        self.at.setText('%+.2f s' % (self.now - self.i['t']) if self.i else '')
        self.above.see(self.now)
        self.graphs.see(self.now)

    def toggle(self):
        if self.play.isActive():
            self.play.stop()
        elif self.i:
            if self.now >= self.hi - .05:
                self.see(self.lo)
            self.last = time.monotonic()
            self.play.start()
        self.draw()

    def step(self):
        if self.now >= self.hi - .001:
            self.play.stop()
            return self.draw()
        now = time.monotonic()                      # by the clock: a picture can take longer than FRAME to draw
        self.see(self.now + min(now - self.last, .25) * self.rate.currentData())
        self.last = now

    def watching(self):
        """rF2 plays, or is about to play, what "Watch in rF2" asked for. Everything else that is played, stopped or opened raises cue_n."""
        return self.cued is not None and self.cued[0] == self.w.cue_n

    def draw_watch(self):
        on = self.watching()
        self.jump.setText('Stop rF2' if on and self.cued[1] is self.i else 'Watch in rF2')
        if not on:
            self.look_t.stop()

    def watch(self):
        """rF2's replay to BEFORE s before the incident, on its first car, playing. Only on this click, and never while a video plays or is recorded.
        Looked at after 1.5 s as every play in Studio (main.py, _verify): rF2 says yes to commands it does not carry out."""
        w, i = self.w, self.i
        if self.watching() and self.cued[1] is i:
            w.stop_loop()                           # pauses rF2, also a play that has not begun
            return self.draw()
        if not i:
            return
        wait = rf2.wait()
        if w.loop or w.reel or w.cueing or w.rec.armed or w.rec.on or w.rec.asking:
            return w.tell('Something plays or is recorded: stop it first')
        if wait:
            return w.tell('Not played: %s.' % wait)
        w.cue_n += 1
        n, a = w.cue_n, max(0.0, self.lo)
        why = w.cue(a, i['cars'][0])
        self.cued = None if why else (n, i)
        self.look_t.start()
        self.draw()
        if why:
            return w.tell('Not played: %s.' % why)

        def look():
            if n != w.cue_n:
                return
            st = rf2.status()
            if not st.get('live') or st.get('pos') is None or abs(st['pos'] - a) > 1:
                self.cued = None
                return w.tell('Not played: rF2 did not go to the incident. Press the button again.')
            w.send(rf2.play)
            w.say('race director: rF2 plays from %.1f s, the incident is at %.1f s' % (a, i['t']))
        QTimer.singleShot(1500, look)

    # ------------------------------------------------------------- the rules
    def fill_rules(self, name):
        """Reads the names in the folder again. A name whose file is gone stays: use_rules says so when it is asked for."""
        b, names = self.rules_box, self.files.names()
        b.blockSignals(True)
        b.clear()
        b.addItems(names + ([name] if name and name not in names else []))
        b.setCurrentIndex(max(0, b.findText(name)))
        b.blockSignals(False)

    def rules_state(self, why):
        """why: why the file whose name is in the box is not the one in use, or ''. It has to be seen on the page, else the page looks as if it went by that file."""
        self.rules_box.setStyleSheet('QComboBox{color:#ff6b6b}' if why else '')
        self.rules_say.setText('Studio\'s own limits are in use: %s' % why if why else '')
        self.rules_say.setToolTip(self.rules_say.text())
        self.rules_say.setVisible(bool(why))

    def trusted(self, src):
        m = directing.mark(src)
        return m in (self.load().get('stewardrules_trusted') or []) or m in self.files.installed.values() or m == directing.mark(incidents.standard_source())

    def use_rules(self, name, quiet=False):
        """These rules from now on; False = not used. A rules file is a program, so one that is new or was changed is asked about first, as the event rules
        are (main.py, _rules_may_run). quiet: at the start, when nothing is asked: Studio's own are used then, and the choice stays saved."""
        used = getattr(self, 'rules_used', 'Standard')
        try:
            src = self.files.load(name)
        except OSError as e:
            incidents.use(incidents.standard_source(), 'Standard')
            self.w.say('limits %s could not be read: %s. The Standard that comes with Studio is used' % (name, e))
            self.rules_used = 'Standard'
            self.rules_state('"%s" cannot be read' % name)
            return True                             # searched with the Standard ones: what other limits gave must not stay on the page. The choice stays saved
        if not self.trusted(src):
            if quiet:
                incidents.use(incidents.standard_source(), 'Standard')
                self.rules_used = 'Standard'
                self.rules_state('"%s" is new or was changed: press Search again' % name)
                self.w.say('limits %s are not used: the file is new here or was changed outside Studio. Press "Search again" on the Race director page to use it: Studio then asks you' % name)
                return False
            b = QMessageBox(QMessageBox.Warning, 'Limits', 'Use the limits file "%s"?' % name, QMessageBox.Yes | QMessageBox.No, self)
            b.setInformativeText('It is a program, and it is new here or was changed outside Studio. If you changed it yourself, say yes. A program can do anything on this PC: '
                                 'only use one from somebody you trust.')
            b.setDefaultButton(QMessageBox.No)
            if b.exec() != QMessageBox.Yes:
                self.fill_rules(used)
                self.rules_state('')
                return False
            m = directing.mark(src)
            self.save(stewardrules_trusted=([x for x in self.load().get('stewardrules_trusted') or [] if x != m] + [m])[-200:])
        err = incidents.use(src, name)
        self.rules_used = name
        self.rules_state('"%s" has a mistake' % name if incidents.ERROR else '')
        if err:
            self.w.say('limits: ' + err)
        if not quiet:
            self.save(steward_rules=name)
            if err:
                QMessageBox.warning(self, 'Limits', err)
        return True
