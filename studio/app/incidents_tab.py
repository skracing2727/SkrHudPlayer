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

from PySide6.QtCore import QMimeData, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QKeySequence, QPainter, QPixmap, QShortcut, QTextDocument
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QComboBox, QHBoxLayout, QHeaderView, QLabel, QMenu, QMessageBox, QProgressBar, QPushButton, QSizePolicy, QSlider, QSplitter,
                               QStackedWidget, QTableWidget, QTableWidgetItem, QTextBrowser, QVBoxLayout, QWidget)

import directing
import drivers
import fulltrace
import incidents
import passinfo
import raceread
import rf2
import savefile
from incidentview import Above, Graphs
from room import Cut, Flow, Still, box

COLS = (('Time', 56), ('Lap', 34), ('Cars', 154), ('What', 118), ('Noted', 110), ('Seen', 44))        # Seen stands first on the screen
SEEN = 5
SHOW = (('look', 'To look at'), ('contact', 'Contacts'), ('pass', 'Overtakes'), ('weave', 'Changes of direction'), ('offline', 'Off the racing line'), ('all', 'All'))
RATES = ((.25, '1/4 speed'), (.5, '1/2 speed'), (1.0, 'Real speed'))


class Stopped(Exception):
    """Another race or a new search: this one is of no use any more."""


def fits(i, show, car):
    """Is this incident in the list? show: a word of SHOW. 'look' = every contact, and what else has something to point out. Only off the racing line is not enough:
    that is most of what is found, and the contacts were lost among it; how many there are always stands above the list."""
    k = set(i['kinds'])
    other = [n for n in i['notes'] if n['words'] not in ('Off the racing line', 'Lift behind')]
    ok = {'all': True, 'look': bool(other) or bool(k & {'contact', 'possible'}),
          'contact': bool(k & {'contact', 'possible'}), 'pass': bool(k & {'pass', 'lapping', 'side by side'}), 'weave': 'weave' in k, 'offline': 'offline' in k}[show]
    return ok and (car is None or car in i['cars'])


def repeats(i, words):
    """Do these words of a note only say what the title of the incident says already?"""
    return words.lower() in incidents.title(i).lower().split(' + ')


class IncidentsTab(QWidget):
    back = Signal(object)                # work for the window's thread, from the search

    def __init__(self, main, data, load, save):
        super().__init__()
        self.w, self.load, self.save = main, load, save
        self.race, self.full, self.found, self.rows, self.i, self.sc = None, None, None, [], None, None
        self.ask_n, self.running, self.failed, self.off = 0, False, '', None
        self.keep = None                 # (moment, cars) of the incident that was looked at when a new search began
        self.cued = None                 # (Main.cue_n, incident) of the last "Watch in rF2", see watching()
        self.look_t = QTimer(self)       # the word on that button, while rF2 plays: anything else may stop it
        self.look_t.setInterval(400)
        self.look_t.timeout.connect(self.draw_watch)
        self.back.connect(lambda f: f())
        self.play = QTimer(self)
        self.play.setTimerType(Qt.PreciseTimer)
        self.play.timeout.connect(self.step)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(6, 8, 6, 4)
        top = Flow(6)
        lay.addLayout(top)
        self.show_box, self.car_box, self.rules_box = QComboBox(), QComboBox(), QComboBox()
        for k, t in SHOW:
            self.show_box.addItem(t, k)
        self.show_box.setToolTip('Which incidents are listed. "To look at": every contact, and what else has something to point out. What is only off the racing line has a choice of its own')
        self.car_box.setToolTip('Only the incidents of this driver')
        self.car_box.setMinimumWidth(130)
        self.car_box.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.rules_box.setToolTip('The limits file: every limit, and what is pointed out. It is a Python file that you can change')
        self.show_box.currentIndexChanged.connect(self.fill)
        self.car_box.currentIndexChanged.connect(self.fill)
        self.line_bar, self.line_say = QSlider(Qt.Horizontal), Still('', 46)
        self.line_bar.setRange(10, 100)             # tenths of a metre
        self.line_bar.setFixedWidth(110)
        self.line_bar.setPageStep(5)
        self.line_bar.setToolTip('How far from the racing line a car has to be, with another one close behind it, before it is listed and said beside the car. '
                                 'The racing line is where the cars of this race drive when they have room')
        self.line_t = QTimer(self)                  # searched when the bar rests, not at every step
        self.line_t.setSingleShot(True)
        self.line_t.setInterval(250)
        self.line_t.timeout.connect(self.line_again)
        self.count = QLabel('')                     # above the list: how many of them, and how many were off the line
        self.count.setWordWrap(True)
        self.count.setTextFormat(Qt.RichText)
        self.count.linkActivated.connect(lambda k: self.show_box.setCurrentIndex(self.show_box.findData(k)))
        self.again = QPushButton('Search again')
        self.again.setToolTip('Reads the limits file again and goes through the whole race once more')
        self.again.clicked.connect(self.reload)
        folder = QPushButton('Limits folder')
        folder.setToolTip('Opens the folder with the limits files. Open one with Notepad to change its limits, save it, then press "Search again"')
        folder.clicked.connect(lambda: subprocess.Popen('explorer "%s"' % os.path.normpath(self.files.path)))
        for x in (box(QLabel('Show'), self.show_box, right=12), box(QLabel('Driver'), self.car_box, right=12), box(QLabel('Off the line from'), self.line_bar, self.line_say, right=12), box(QLabel('Limits'), self.rules_box, folder, self.again)):
            top.addWidget(x)
        self.rules_say = Cut('')                    # gives way in a small window; the whole of it is in the pop-up
        self.rules_say.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.rules_say.setStyleSheet('color:#ff6b6b')
        self.rules_say.hide()
        lay.addWidget(self.rules_say)
        self.halves = QSplitter(Qt.Horizontal)
        lay.addWidget(self.halves, 1)
        t = self.table = QTableWidget(0, len(COLS))
        t.setHorizontalHeaderLabels([c for c, _ in COLS])
        for n, (_, w) in enumerate(COLS):
            t.setColumnWidth(n, w)
        t.horizontalHeader().setSectionResizeMode(4, QHeaderView.Stretch)          # the cars keep their room
        t.verticalHeader().setVisible(False)
        t.verticalHeader().setDefaultSectionSize(26)
        t.setEditTriggers(QAbstractItemView.NoEditTriggers)
        t.setSelectionBehavior(QAbstractItemView.SelectRows)
        t.setSelectionMode(QAbstractItemView.SingleSelection)
        t.setAlternatingRowColors(True)
        t.setWordWrap(False)
        t.setMinimumWidth(260)
        t.setToolTip('Click an incident to see it. Click the title of a column to sort by it, once more to turn the order round. Enter ticks "Seen"')
        t.horizontalHeader().setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)        # as the words under them
        t.horizontalHeader().moveSection(SEEN, 0)
        t.itemChanged.connect(self.ticked)
        for k in (Qt.Key_Return, Qt.Key_Enter):
            x = QShortcut(QKeySequence(k), t)
            x.setContext(Qt.WidgetShortcut)
            x.activated.connect(self.tick)
        self.by = 0, False               # the column the list is sorted by, and whether the last comes first
        t.horizontalHeader().setSortIndicatorShown(True)
        t.horizontalHeader().setSortIndicator(0, Qt.AscendingOrder)
        t.horizontalHeader().sectionClicked.connect(self.sort)
        t.currentCellChanged.connect(lambda r, *_: self.choose(r))
        side = QWidget()
        s = QVBoxLayout(side)
        s.setContentsMargins(0, 0, 0, 0)
        s.setSpacing(4)
        s.addWidget(self.count)
        s.addWidget(t, 1)
        self.halves.addWidget(side)
        right = QWidget()
        r = QVBoxLayout(right)
        r.setContentsMargins(4, 0, 0, 0)
        r.setSpacing(4)
        self.head = Cut('')
        self.head.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.head.setStyleSheet('font-weight:600')
        self.copy_btn = QPushButton('Copy')
        self.copy_btn.setToolTip('The facts, with or without the picture, to paste in a chat or a mail')
        m = QMenu(self.copy_btn)
        m.addAction('The picture, the graphs and the facts, as one picture', lambda: self.copy(True))
        m.addAction('Only the facts, as text', lambda: self.copy(False))
        self.copy_btn.setMenu(m)
        x = QHBoxLayout()
        x.addWidget(self.head, 1)
        x.addWidget(self.copy_btn)
        r.addLayout(x)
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
        self.face = QStackedWidget()                # the picture, or in its place why there is none
        self.face.addWidget(self.above)
        self.face.addWidget(self._instead())
        u.addWidget(self.face, 1)
        u.addLayout(self._controls())
        self.answer = Cut('')                       # what rF2 said to "Watch in rF2": under that button and until the next click, not for 8 s at the bottom of the window
        self.answer.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.answer.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.answer.setStyleSheet('color:#f6c343')
        self.answer.hide()
        u.addWidget(self.answer)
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
        self.halves.setSizes([540, 790])
        for s in (self.halves, self.stack, low):
            s.setChildrenCollapsible(False)
        self.graphs.moved.connect(self.see)
        kept = load()
        self.files = savefile.folder(directing.Folder, getattr(main, 'say_start', print), os.path.join(data, 'stewardrules'), kept.get('stewardrules_installed') or {}, incidents.SHIPPED)
        if self.files.installed != kept.get('stewardrules_installed'):
            save(stewardrules_installed=self.files.installed)
        self.fill_rules(kept.get('steward_rules') or 'Standard')
        self.use_rules(self.rules_box.currentText(), quiet=True)
        own = kept.get('steward_line')
        self.line_moved(round(10 * (incidents.settings()['LINE_OFF'] if own is None else own)), quiet=True)
        self.line_bar.valueChanged.connect(self.line_moved)
        self.rules_box.textActivated.connect(lambda n: self.use_rules(n) and self.search())
        self.draw()

    def _instead(self):
        """What stands in the place of the picture while there is nothing to show: a sentence, how far the search is, and what can be done."""
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.addStretch(1)
        self.said, self.said_bar, self.said_btn, self.said_more = QLabel(''), QProgressBar(), QPushButton(''), QPushButton('Copy details')
        self.said.setAlignment(Qt.AlignCenter)
        self.said.setWordWrap(True)
        self.said_bar.setRange(0, 100)
        self.said_bar.setFixedWidth(260)
        self.said_btn.clicked.connect(lambda *_: self.said_do())
        self.said_more.setToolTip('The technical part of this error, to paste in a message')
        self.said_more.clicked.connect(lambda *_: QApplication.clipboard().setText(self.failed))
        lay.addWidget(self.said)
        lay.addWidget(self.said_bar, 0, Qt.AlignHCenter)
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(self.said_btn)
        row.addWidget(self.said_more)
        row.addStretch(1)
        lay.addLayout(row)
        lay.addStretch(1)
        self.said_do = lambda: None
        return w

    def instead(self, text='', button='', do=None, share=None):
        """text in the place of the picture, '' = the picture. share: how full the bar is, 0 to 1."""
        self.said.setText(text)
        self.said_bar.setVisible(share is not None)
        self.said_bar.setValue(round(100 * (share or 0)))
        self.said_btn.setVisible(bool(button))
        self.said_btn.setText(button)
        self.said_do = do or (lambda: None)
        self.said_more.setVisible(bool(self.failed) and not self.running)
        self.face.setCurrentIndex(1 if text else 0)

    def show_all(self):
        self.car_box.setCurrentIndex(0)
        self.show_box.setCurrentIndex(self.show_box.findData('all'))

    def no_picture(self):
        """Why there is no picture, if there is none."""
        if self.rows:
            self.instead()
        elif not self.race:
            self.instead('Open a replay first', 'Go to the replays', lambda: self.w.helper.go('Replays'))
        elif self.running:
            self.instead('Looking for incidents \u2026', share=0)
        elif self.failed:
            self.instead('The incidents could not be searched. ' + self.w.plain(self.failed), 'Search again', self.reload)
        elif self.found is None:
            self.instead('Looking for incidents \u2026')
        elif self.found:
            self.instead('None of the %d incidents fits what is chosen above.' % len(self.found), 'Show all', self.show_all)
        else:
            self.instead('No incidents were found in this race.')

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
        self.at = Still('', 58)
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

    def stands(self):
        """How the search stands, in the few words of the step Incidents at the top."""
        if self.running:
            return 'Searching \u2026'
        if self.failed:
            return 'Could not be searched'
        if self.found is None:
            return 'Look at them'
        return '%d, %d to look at' % (len(self.found), sum(fits(i, 'look', None) for i in self.found))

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

    def line_moved(self, v, quiet=False):
        """The bar: the picture goes by it at once, the list when it rests."""
        if quiet:
            self.line_bar.setValue(v)
        self.line_say.setText('%.1f m' % (self.line_bar.value() / 10))
        self.above.limit = self.graphs.limit = self.line_bar.value() / 10
        self.above.again()
        self.graphs.still = None
        self.graphs.update()
        if not quiet:
            self.line_t.start()

    def line_again(self):
        """The incidents with the metres of the bar. Only those off the line are searched again, in a thread."""
        off = self.line_bar.value() / 10
        if self.load().get('steward_line') != off:
            self.save(steward_line=off)
        if self.running or not self.found or off == self.off:            # a search that runs looks at the bar when it is done
            return
        self.ask_n += 1
        n, was, full = self.ask_n, self.found, self.full

        def say(share, words):
            if n != self.ask_n:
                raise Stopped()

        def work():
            try:
                got = was.lines(off, say)
                self.back.emit(lambda: self.done(n, full, got, '', off=off))
            except Stopped:
                pass
            except BaseException as e:
                why, all_ = '%s: %s' % (type(e).__name__, e), traceback.format_exc()
                self.back.emit(lambda: self.done(n, full, [], why, all_))
        if self.i:
            self.keep = self.i['t'], set(self.i['cars'])
        threading.Thread(target=work, name='racing line', daemon=True).start()

    def search(self):
        """Goes through the race in a thread. The list of events is taken as it is now: the window may change it meanwhile."""
        if not self.race:
            return
        self.ask_n += 1
        off = self.line_bar.value() / 10
        n, race, events, crn = self.ask_n, self.race, list(self.w.base_events), list(getattr(self.w, 'corners', None) or passinfo.corners(self.race.get('track')))
        if self.i:
            self.keep = self.i['t'], set(self.i['cars'])
        self.found, self.failed, self.running, full = None, '', True, self.full
        self.fill()

        def say(share, words):
            if n != self.ask_n:
                raise Stopped()
            self.back.emit(lambda: n == self.ask_n and self.running and self.instead(words + ' \u2026', share=share))

        def work():
            try:
                f = full or fulltrace.load(race['path'], lambda x: say(x, 'Reading every record of the replay'))
                got = incidents.find(race, events, f, crn, say, off)
                self.back.emit(lambda: self.done(n, f, got, '', off=off))
            except Stopped:
                pass
            except BaseException as e:             # also a replay that is gone, no room for the file, or exit() in a rules file: done() has to come back
                why, all_ = '%s: %s' % (type(e).__name__, e), traceback.format_exc()
                self.back.emit(lambda: self.done(n, None, [], why, all_))
        threading.Thread(target=work, name='incidents', daemon=True).start()

    def done(self, n, full, got, why, all_='', off=None):
        if n != self.ask_n:
            return
        self.running, self.full, self.found, self.failed = False, full, None if why else got, why
        self.again.setEnabled(True)
        self.off = off                              # the metres of the bar that `found` goes by
        self.line_bar.setEnabled(bool(why) or got.guide is not None)
        k, self.keep = self.keep, None
        if k and self.found and not any(i is self.i for i in self.found):                        # the incident that was looked at: another limit can join or split it, so the nearest one with a car of it
            near = [i for i in self.found if k[1] & set(i['cars']) and abs(i['t'] - k[0]) < 5]
            self.i, self.sc = min(near, key=lambda i: (len(k[1] ^ set(i['cars'])), abs(i['t'] - k[0])), default=None), None
        self.w.say('race director: ' + ('FAILED\n' + all_.rstrip() if why else '%d incidents, limits %s%s' % (len(got), incidents.NAME, ' ' + incidents.ERROR if incidents.ERROR else '')))
        self.fill()
        if off is not None and off != self.line_bar.value() / 10:
            self.line_t.start()

    # ------------------------------------------------------------- the list
    def name(self, c, t):
        n = self.number(c, t)
        return ('#%s ' % n if n else '') + drivers.at(self.race, c, t)

    def number(self, c, t):
        d = self.w.overlay.data
        return d.number(c, t) if d and self.w.overlay.race is self.race else ''

    def what(self, i):
        return incidents.title(i)

    def short(self, c, t):
        """Number and last name, so that both cars of an incident can be read in the list; the whole name where two drivers of the race share the last one."""
        n, name = self.number(c, t), drivers.at(self.race, c, t)
        last = name.split()[-1] if name.split() else name
        if sum((r.get('driver') or '').split()[-1:] == [last] for r in self.race['roster'].values()) > 1:
            last = name
        return ('#%s ' % n if n else '') + last

    def seen(self):
        """{moment and cars, as text: dict}: what was ticked as looked at, kept beside the replay."""
        return self.w.race_file('seen', self.w.vfile()[:-5] + '.seen.json') if self.race and self.w.race is self.race else {}

    def seen_key(self, i):
        """The key of this incident in seen(), or None. Another limit moves an incident a little: the same cars within a second are the same one."""
        cars = ','.join(str(c) for c in sorted(i['cars']))
        near = [(abs(d['et'] - i['t']), k) for k, d in self.seen().items() if d.get('cars') == cars and isinstance(d.get('et'), (int, float)) and abs(d['et'] - i['t']) < 1]
        return min(near)[1] if near else None

    def ticked(self, x):
        """The box "Seen" of a row was clicked."""
        if x.column() != SEEN or not 0 <= x.row() < len(self.rows):
            return
        i, d = self.rows[x.row()], self.seen()
        k, on = self.seen_key(i), x.checkState() == Qt.Checked
        if on == (k is not None):
            return
        if on:
            cars = ','.join(str(c) for c in sorted(i['cars']))
            d['%.2f %s' % (i['t'], cars)] = dict(et=round(i['t'], 2), cars=cars, when=time.strftime('%Y-%m-%d %H:%M:%S'))
        else:
            del d[k]
        savefile.write_json(self.w.vfile()[:-5] + '.seen.json', d, ensure_ascii=False, indent=1)
        self.counted()

    def tick(self):
        x = self.table.item(self.table.currentRow(), SEEN)
        if x is not None:
            x.setCheckState(Qt.Unchecked if x.checkState() == Qt.Checked else Qt.Checked)

    def cells(self, i):
        """What the columns say about an incident. Noted leaves out what What says already."""
        green = raceread.green(self.race['raw'])
        return (raceread.clock(i['t'] - green), str(i['lap'] or ''), ' / '.join(self.short(x, i['t']) for x in i['cars']), self.what(i), ', '.join(dict.fromkeys(x['words'] for x in i['notes'] if not repeats(i, x['words']))),
                'seen' if self.seen_key(i) else '')

    def sort(self, c):
        """The title of column c was clicked."""
        self.by = c, self.by == (c, False)
        self.table.horizontalHeader().setSortIndicator(c, Qt.DescendingOrder if self.by[1] else Qt.AscendingOrder)
        self.fill()
        self.table.scrollToItem(self.table.item(max(self.table.currentRow(), 0), 0))

    def sorted(self, rows):
        """[(incident, its cells)] as the titles ask for. Equal ones stay in the order of the race, and those without a lap or a note come last both ways."""
        (c, last), got = self.by, [(i, self.cells(i)) for i in rows]
        key = (lambda x: x[0]['t']) if c == 0 else (lambda x: x[0]['lap'] or 0) if c == 1 else lambda x: x[1][c].lower()
        got.sort(key=lambda x: x[0]['t'])
        full = sorted((x for x in got if x[1][c]), key=key, reverse=last)
        return full + [x for x in got if not x[1][c]]

    def fill(self, *_):
        show, car, was, T = self.show_box.currentData(), self.car_box.currentData(), self.i, self.table
        rows = self.sorted([i for i in self.found or () if fits(i, show, car)])
        self.rows = [i for i, _ in rows]
        T.blockSignals(True)
        T.setRowCount(0)
        T.setRowCount(len(self.rows))
        for r, (i, words) in enumerate(rows):
            for c, s in enumerate(words):
                x = QTableWidgetItem(s if c != SEEN else '')
                x.setToolTip(', '.join(self.name(y, i['t']) for y in i['cars']) if c == 2 else s if c < 4 else '\n'.join(x['text'] for x in i['notes']) or 'Nothing to point out')
                if c == SEEN:
                    x.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable | Qt.ItemIsUserCheckable)
                    x.setCheckState(Qt.Checked if s else Qt.Unchecked)
                    x.setToolTip('Tick it when you have looked at it. It says nothing about the incident, and it is kept')
                T.setItem(r, c, x)
        T.blockSignals(False)
        self.counted()
        self.no_picture()
        row = next((r for r, i in enumerate(self.rows) if i is was), 0 if self.rows else -1)
        if row >= 0:
            T.setCurrentCell(row, 0)
        self.choose(row)

    def counted(self):
        """The line above the list: how many, how many of them were seen, and always how many were off the racing line, which are not under "To look at"."""
        if self.found is None:
            return self.count.setText('')
        n, off, show = sum(self.seen_key(i) is not None for i in self.rows), sum('offline' in i['kinds'] for i in self.found), self.show_box.currentData()
        text = ['<b>%d</b> of %d' % (len(self.rows), len(self.found))] + (['%d seen' % n] if n else [])
        if show == 'look' and len(self.rows) < len(self.found):
            text.append('<a style="color:#6cb6ff" href="all">show all</a>')
        if off and show != 'offline':
            text.append('<a style="color:#6cb6ff" href="offline">off the racing line: %d</a>' % off)
        self.count.setText(' \u00b7 '.join(text))

    def choose(self, r):
        i = self.rows[r] if 0 <= r < len(self.rows) else None
        if i is self.i and self.sc is not None and i is not None:
            return
        self.play.stop()
        self.reply('')
        self.i, self.sc = i, None
        if i:
            S = incidents.settings()
            self.lo, self.hi = min(i['a'] - S['BEFORE'], i['t'] - .5), max(i['b'] + S['AFTER'], i['t'] + .5)        # also with 0 and 0 in the file
            self.sc = incidents.Scene(self.race, self.full, i['cars'], self.lo, self.hi, incidents.line(self.race, i.get('guide')))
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
        for x in (self.play_btn, self.slide, self.jump, self.view, self.rate, self.copy_btn):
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
        out = ['<p><b>%s</b><br>%s</p>' % (e(x['words']), e(x['text'])) for x in i['notes'] if not repeats(i, x['words'])]        # those that only repeat the title have their sentence under it below
        for x in i['unsure']:
            out.append('<p style="color:#f6c343">Not known: %s</p>' % e(x))
        if i['first_lap']:
            out.append('<p style="color:#9aa3b2">First lap.</p>')
        for head, rows in incidents.summary(self.race, i):
            out.append('<p><b>%s</b><br>%s</p>' % (e(head), '<br>'.join(e(r) for r in rows)))
        out.append('<p style="color:#9aa3b2">Studio measures, the race director decides. Positions are those the recording PC had: online, each driver saw the others a little differently.</p>')
        return ''.join(out)

    def facts(self):
        """The facts of this incident as text, with the replay they are from."""
        return '%s\n%s\n\n%s' % (os.path.splitext(os.path.basename(self.race['path']))[0], self.head.text(), self.words.toPlainText())

    def sheet(self):
        """The picture at the moment that is shown, the graphs and the facts under each other, as one picture of twice the points."""
        W, pad = max(self.above.width(), self.graphs.width(), 700), 14
        doc = QTextDocument()
        doc.setDefaultFont(self.words.font())
        doc.setDefaultStyleSheet('body{color:#e6e9ef}')
        doc.setHtml('<body>%s</body>' % self.html(self.i))
        doc.setTextWidth(W - 2 * pad)
        a, g = self.above.height(), self.graphs.height()
        pic = QPixmap(2 * W, 2 * round(34 + a + g + doc.size().height() + 2 * pad))
        pic.setDevicePixelRatio(2)
        pic.fill(QColor('#15181e'))
        p = QPainter(pic)
        p.setPen(QColor('#e6e9ef'))
        p.drawText(QRectF(pad, 0, W - 2 * pad, 34), Qt.AlignLeft | Qt.AlignVCenter, self.facts().split('\n')[0] + '    ' + self.head.text())
        p.save()
        p.translate(0, 34)
        p.setClipRect(self.above.rect())
        self.above.draw(p)
        p.restore()
        p.drawPixmap(0, 34 + a, self.graphs.grab())
        p.translate(pad, 34 + a + g + pad)
        doc.drawContents(p)
        p.end()
        return pic

    def copy(self, picture):
        """To the clipboard: one thing at a time, because a chat takes either the text or the picture of what it gets."""
        if not self.i:
            return
        m = QMimeData()
        if picture:
            m.setImageData(self.sheet().toImage())
        else:
            m.setText(self.facts())
        QApplication.clipboard().setMimeData(m)
        self.w.tell('Copied. Paste it where you want it', 4, 'good')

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
            self.play.start(max(4, int(1000 / max(self.screen().refreshRate(), 30))))          # ms: a picture for each of the screen
        self.draw()

    def step(self):
        if self.now >= self.hi - .001:
            self.play.stop()
            return self.draw()
        now = time.monotonic()                      # by the clock: a picture can take longer to draw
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

    def reply(self, text):
        self.answer.setText(text)
        self.answer.setToolTip(text)
        self.answer.setVisible(bool(text))

    def watch(self):
        """rF2's replay to BEFORE s before the incident, on its first car, playing. Only on this click, and never while a video plays or is recorded.
        Looked at after 1.5 s as every play in Studio (main.py, _verify): rF2 says yes to commands it does not carry out."""
        w, i = self.w, self.i
        self.reply('')
        if self.watching() and self.cued[1] is i:
            w.stop_loop()                           # pauses rF2, also a play that has not begun
            return self.draw()
        if not i:
            return
        wait = rf2.wait()
        if w.loop or w.reel or w.cueing or w.rec.armed or w.rec.on or w.rec.asking:
            return self.reply('Something plays or is recorded: stop it first')
        if wait:
            return self.reply('Not played: %s.' % wait)
        w.cue_n += 1
        n, a = w.cue_n, max(0.0, self.lo)
        why = w.cue(a, i['cars'][0])
        self.cued = None if why else (n, i)
        self.look_t.start()
        self.draw()
        if why:
            return self.reply('Not played: %s.' % why)

        def look():
            if n != w.cue_n:
                return
            st = rf2.status()
            if not st.get('live') or st.get('pos') is None or abs(st['pos'] - a) > 1:
                self.cued = None
                return self.reply('Not played: rF2 did not go to the incident. Press the button again.')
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
