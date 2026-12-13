"""SKR Studio: the new exe's window (Qt). Early shell: open a replay, see
what the checked records give. Run: python app/main.py [replay.Vcr]"""
import html
import ctypes
import json
import os
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), 'core'))
# Where settings and race data live: next to the exe when built, else the project folder.
DATA = (os.path.dirname(sys.executable) if getattr(sys, 'frozen', False) else os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtCore import QEvent, Qt, QThread, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPen, QBrush, QPainterPath, QIcon
from PySide6.QtCore import QPointF
from PySide6.QtWidgets import (QApplication, QSlider, QCheckBox, QLineEdit, QToolButton, QMenu, QDoubleSpinBox, QInputDialog, QComboBox, QFileDialog, QHBoxLayout, QHeaderView,
                               QLabel, QMainWindow, QPlainTextEdit, QPushButton, QSpinBox, QTableWidget,
                               QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget, QMessageBox)

import comments
import directing
import findrf2
import offtrack
import racecache
import radar
import raceread
import reel
import rf2
import filming
sys.path.insert(0, HERE)
import direction_tab
import filming_tab
import script_tab
import tips
import overlay_tab                     # before QApplication: Qt's web view needs that

VERSION = '2026.12.13.1'
CORNERS = os.path.join(DATA, 'corners.json')
CAMFILE = os.path.join(DATA, 'cameras.json')
SETTINGS = os.path.join(DATA, 'settings.json')
CHECKS = os.path.join(DATA, 'checks')

STYLE = """
QWidget { background: #1b1e24; color: #e6e8ec; font-family: 'Segoe UI'; font-size: 10pt; }
QToolTip { background: #f4f6fa; color: #14171d; border: 1px solid #6cb6ff; padding: 7px; font-size: 11pt; }
QPushButton { background: #2c313a; border: 1px solid #3b414c; border-radius: 6px; padding: 7px 16px; }
QPushButton:hover { background: #363c47; }
QPushButton:disabled { color: #6b7280; }
QTabWidget::pane { border: 1px solid #2c313a; border-radius: 6px; }
QTabBar::tab { background: #23272e; padding: 8px 18px; border-top-left-radius: 6px; border-top-right-radius: 6px; margin-right: 2px; }
QTabBar::tab:selected { background: #2f6fed; color: white; }
QTableWidget { background: #20242b; alternate-background-color: #252a32; gridline-color: #2c313a; border: none; }
QHeaderView::section { background: #2c313a; padding: 5px; border: none; font-weight: 600; }
QPlainTextEdit { background: #15171c; font-family: Consolas; font-size: 9pt; border: none; }
QCheckBox::indicator { width: 16px; height: 16px; }
QSplitter::handle { background: #2c313a; }
"""

COLS = [('', 40), ('Reel', 44), ('Race time', 72), ('Lap', 38), ('What', 82), ('Event', 400), ('Card', 420), ('Checked', 74),
        ('Your verdict', 90), ('', 176), ('Raw record', 120), ('ET', 62)]
C = {n: i for i, (n, _) in enumerate(COLS)}
SEEN_FROM_BEHIND = 80       # m: further ahead, a car is too small in the view from the car behind
C['Loop'] = 0
C['Pick'] = 1
C['buttons'] = 9
# Camera choices per event (saved with its clip).
CAMS = [('outside', 'Outside (TV cameras)'),
        ('onboard', 'On board the car, looking forward'),
        ('swing', 'Swing arm (chase camera on the car)'),
        ('behind', 'From the car behind, looking forward'),
        ('pass_behind', 'Always the car behind (switches at the pass)')]
CAM_ICON = {'outside': '\U0001F4FA  Outside', 'onboard': '\U0001F3CE  On board', 'swing': '\U0001F3A5  Swing arm',
            'behind': '\u2B06  Car behind', 'pass_behind': '\u21C5  Always car behind'}
KINDS = ['lights', 'start', 'first lap', 'pass', 'contact', 'wall', 'wheel off', 'wheel back', 'pit stop', 'off track']

PLAY_OFF = 'QPushButton { padding: 0; font-size: 10pt; color: #2ed573; }'
PLAY_ON = 'QPushButton { padding: 0; font-size: 10pt; color: #111; background: #f6c343; border-color: #f6c343; }'

KIND_ICON = {'moment': '\U0001F3AC', 'first lap': '\U0001F3C1', 'lights': '\U0001F6A6', 'start': '\U0001F3C1', 'pass': '\u21C5', 'contact': '\U0001F4A5',
             'wall': '\U0001F9F1', 'wheel off': '\u2699', 'wheel back': '\u21BA', 'pit stop': '\U0001F527', 'off track': '\U0001F33F'}

KIND_COLOR = {'moment': '#ffffff', 'off track': '#f6c343', 'contact': '#ff9f43', 'wall': '#ee5253', 'wheel off': '#ff4757', 'wheel back': '#7bed9f',
              'pit stop': '#48dbfb', 'pass': '#a29bfe', 'start': '#2ed573', 'lights': '#ff6b6b'}


def load_settings():
    try:
        with open(SETTINGS, encoding='utf-8') as f:
            return json.load(f)
    except Exception:
        return {}


def save_settings(**kw):
    d = load_settings()
    d.update(kw)
    with open(SETTINGS, 'w', encoding='utf-8') as f:
        json.dump(d, f, indent=1)


LENGTHS = os.path.join(DATA, 'replay_lengths.json')


def replay_lengths():
    """{replay name: length in s} of every replay opened here. rF2 tells only
    the length of the replay it has loaded, not its name."""
    try:
        with open(LENGTHS, encoding='utf-8') as f:
            return json.load(f)
    except Exception:
        return {}


def remember_length(name, length):
    d = replay_lengths()
    if d.get(name) != round(length, 3):
        d[name] = round(length, 3)
        with open(LENGTHS, 'w', encoding='utf-8') as f:
            json.dump(d, f, ensure_ascii=False, indent=1)


def replay_by_length(length):
    """The one remembered replay of this length, or None."""
    hit = [n for n, v in replay_lengths().items() if abs(v - length) < 0.05]
    return hit[0] if len(hit) == 1 else None


class Loader(QThread):
    done = Signal(object, object, float)
    failed = Signal(str)
    note = Signal(str)
    search = Signal(str)

    def __init__(self, path):
        super().__init__()
        self.path = path

    def run(self):
        try:
            t = time.time()
            race = racecache.load(self.path, progress=lambda n: self.note.emit('read %d %%' % round(100 * n)),
                                  ready=lambda: findrf2.find(self.path, self.search.emit))    # here, not in the window: the last resort is slow
            ev = raceread.events(race)
            self.done.emit(race, ev, time.time() - t)
        except Exception as e:
            self.failed.emit('%s: %s' % (type(e).__name__, e))


class Main(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle('SKR Studio %s' % VERSION)
        self.resize(1250, 780)
        self.race, self.events, self.loader, self.verdicts = None, [], None, {}
        self.open_styles()
        root = QWidget()
        lay = QVBoxLayout(root)
        top = QHBoxLayout()
        self.open_btn = QPushButton('Open replay…')
        self.open_btn.clicked.connect(self.pick)
        self.title = QLabel('No race open')
        self.title.setFont(QFont('Segoe UI', 13, QFont.Bold))
        self.unproven = QCheckBox('Show not-yet-watched (rear wheels)')
        self.unproven.setChecked(True)
        self.unproven.toggled.connect(self.fill)
        top.addWidget(self.open_btn)
        top.addSpacing(12)
        top.addWidget(self.title, 1)
        lay.addLayout(top)
        self.banner = QLabel('')             # over every tab: Studio and rF2 have different replays
        self.banner.setTextFormat(Qt.RichText)
        self.banner.setAlignment(Qt.AlignCenter)
        self.banner.setWordWrap(True)
        self.banner.setStyleSheet('background:#d62839; color:#fff; padding:12px; border-radius:6px;')
        self.banner.hide()
        lay.addWidget(self.banner)
        flt = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText('Filter: driver or text…')
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self.fill)
        # Event type chips: none lit = every type; light one or more to
        # show only those (a positive filter).
        sel = load_settings().get('kinds_only') or []
        self.kind_btns = {}
        chips = QHBoxLayout()
        chips.setSpacing(4)
        for k in KINDS:
            b = QPushButton(KIND_ICON.get(k, '') + ' ' + k)
            b.setCheckable(True)
            b.setChecked(k in sel)
            col = KIND_COLOR.get(k, '#e6e8ec')
            b.setStyleSheet('QPushButton { padding: 3px 9px; color: %s; border-radius: 11px; } '
                            'QPushButton:checked { background: %s; color: #111; font-weight: 600; border-color: %s; }'
                            % (col, col, col))
            b.setToolTip('Show only %s (with any other lit types). None lit = everything.' % k)
            b.toggled.connect(self.kinds_changed)
            self.kind_btns[k] = b
            chips.addWidget(b)
        self.show_hidden = QCheckBox('Show hidden events')
        self.show_hidden.toggled.connect(self.fill)
        self.count = QLabel('')
        flt.addWidget(self.search, 1)
        flt.addWidget(self.show_hidden)
        flt.addWidget(self.unproven)
        self.clear_btn = QPushButton('Clear reel')
        self.clear_btn.setToolTip('Untick every event in the Reel column (asks first)')
        self.clear_btn.clicked.connect(self.clear_picks)
        top.addWidget(self.count)
        top.addWidget(self.clear_btn)
        chips.addStretch(1)

        self.tabs = QTabWidget()
        # Column order. Loop marks the looping row; Before/After are the
        # event's own clip (saved per event, later the highlights' in/out).
        self.table = QTableWidget(0, len(COLS))
        self.table.setHorizontalHeaderLabels([c[0] for c in COLS])
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        h = self.table.horizontalHeader()
        h.setSectionResizeMode(QHeaderView.Interactive)     # every column: drag the edge
        h.setStretchLastSection(False)
        widths = [c[1] for c in COLS]
        saved = load_settings().get('columns7') or []
        if not saved and load_settings().get('columns6'):       # from before there was a Card column
            saved = load_settings()['columns6'][:C['Card']] + [COLS[C['Card']][1]] + load_settings()['columns6'][C['Card']:]
        for i, w in enumerate(widths):
            self.table.setColumnWidth(i, saved[i] if i < len(saved) and saved[i] > 10 else w)
        h.setSectionResizeMode(C['Event'], QHeaderView.Stretch)   # takes the spare width: no sideways scroll
        for col in (C['Loop'], C['Pick'], C['buttons']):
            h.setSectionResizeMode(col, QHeaderView.Fixed)        # buttons: fixed, never cut off
            self.table.setColumnWidth(col, COLS[col][1])
        self.table.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.table.setWordWrap(False)
        h.sectionResized.connect(self.columns_changed)
        self.events_page = QWidget()            # the filter is part of the list: under the tab bar, with it
        ep = QVBoxLayout(self.events_page)
        ep.setContentsMargins(6, 8, 6, 0)
        ep.addLayout(flt)
        ep.addLayout(chips)
        ep.addWidget(self.table, 1)
        self.tabs.addTab(self.events_page, 'Events')
        self.tabs.currentChanged.connect(lambda i: self.show_cards() if self.tabs.widget(i) is self.events_page else None)
        self.frame = FocusFrame(self.table.viewport())
        self.table.verticalScrollBar().valueChanged.connect(self.place_frame)
        h.sectionResized.connect(self.place_frame)
        self.tabs.addTab(self.build_cameras_tab(), 'Cameras')
        self.tabs.addTab(self.build_corners_tab(), 'Corners')
        self.tabs.addTab(self.build_rules_tab(), 'Auto highlights')
        self.dir_tab = direction_tab.DirectionTab(self)
        self.script_tab = script_tab.ScriptTab(self, DATA)
        self.tabs.addTab(self.script_tab, 'Scripted highlights')
        self.tabs.addTab(self.dir_tab, 'Rules')
        self.film_tab = filming_tab.FilmingTab(self)
        self.tabs.addTab(self.film_tab, 'Filming style')
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.overlay = overlay_tab.OverlayTab(DATA, load_settings, save_settings, self.say)
        self.overlay.turned = self.map_turned
        self.overlay.clip = lambda: (self.loop or {}).get('play')
        self.tabs.addTab(self.overlay, 'Overlay')
        self.build_video_row()
        self.tabs.addTab(self.log, 'Log')
        self.arrange_tabs()
        self.listed = ''
        self.tabs.currentChanged.connect(lambda *_: self.show_filter())
        self.show_filter()
        lay.addWidget(self.tabs, 1)
        bar = QHBoxLayout()
        self.rf2 = QLabel('rF2: …')
        self.play_btn = QPushButton('Play')
        self.play_btn.clicked.connect(lambda: self.send(rf2.play))
        self.pause_btn = QPushButton('Pause')
        self.pause_btn.clicked.connect(self.stop_loop)
        self.loop = None                  # dict(a, b, e, shots, stage) while looping
        bar.addWidget(self.rf2, 1)
        for label, mode, tip in (('\u25b6 Play video', 'picked', 'Play the events ticked in the Reel column, top to bottom, and show the Overlay tab'),
                                 ('\u25b6 Play all', 'all', 'Play every event in the list as it is filtered, top to bottom'),
                                 ('\u25b6 Play all from selected', 'from', 'Play the list from the selected event down')):
            b = QPushButton(label)
            b.setToolTip(tip)
            b.clicked.connect((lambda *_: self.play_picked()) if mode == 'picked' else (lambda _=False, m=mode: self.play_reel(m)))
            bar.addWidget(b)
            if mode != 'picked':
                self.list_play_btns = getattr(self, 'list_play_btns', []) + [b]
        self.tabs.currentChanged.connect(lambda i: [b.setVisible(self.tabs.tabText(i) not in ('Auto highlights', 'Scripted highlights', 'Overlay'))
                                                    for b in self.list_play_btns])
        self.merge_box = QCheckBox('Merge overlapping, cars within')
        self.merge_box.setChecked(self.film['highlights', 'merge overlapping'])
        self.merge_m = QSpinBox()
        self.merge_m.setRange(5, 2000)
        self.merge_m.setSuffix(' m')
        self.merge_m.setValue(round(self.film['highlights', 'merge distance']))
        self.merge_m.setEnabled(self.merge_box.isChecked())
        for x in (self.merge_box, self.merge_m):
            x.setToolTip('Events whose clips overlap in time, with the same car or cars this close on track,\n'
                         'play as one clip instead of going back for each. The camera moves from one to the next.\n'
                         'Each event gets its own turn on screen; where they are too close in time, the replay goes back for the next one.\n'
                         'The first lap and copies always stay on their own.')
            bar.addWidget(x)
        self.merge_box.toggled.connect(self.merge_changed)
        self.merge_m.valueChanged.connect(self.merge_changed)
        self.reel_lbl = QLabel('')
        self.reel_lbl.setStyleSheet('color:#f6c343; font-weight:600;')
        bar.addWidget(self.reel_lbl)
        bar.addWidget(self.play_btn)
        bar.addWidget(self.pause_btn)
        lay.addLayout(bar)
        self.table.cellDoubleClicked.connect(lambda r, c: self.play_clicked(self.row_ev[r]) if r < len(self.row_ev) and self.row_ev[r] is not None else None)
        self.table.cellClicked.connect(self.toggle_options)
        self.rows, self.row_ev, self.open_key, self.reel = [], [], None, None
        rf2.metrics()
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick)
        self.timer.start(250)
        self.setCentralWidget(root)
        self.explain()
        self.show_rules()
        self.film_tab.refresh()
        self.say('SKR Studio %s. Only checked records are read; see core/raceread.py.' % VERSION)

    def arrange_tabs(self):
        """Tabs can be dragged to another place; the order is kept."""
        bar = self.tabs.tabBar()
        names = lambda: [self.tabs.tabText(i) for i in range(self.tabs.count())]
        usual = names()

        def order(want):
            for n in reversed([x for x in want if x in usual]):     # a tab that is new since then stays after these
                bar.moveTab(names().index(n), 0)
        order(load_settings().get('tabs') or [])
        self.tabs.setCurrentIndex(0)
        self.tabs.setMovable(True)
        bar.tabMoved.connect(lambda *_: save_settings(tabs=names()))
        bar.setContextMenuPolicy(Qt.CustomContextMenu)

        def menu(pos):
            m = QMenu(self)
            m.addAction('Tabs in the usual order', lambda: order(usual))
            m.exec(bar.mapToGlobal(pos))
        bar.customContextMenuRequested.connect(menu)

    def show_filter(self):
        """The count on the top line: of the list too, on the Events tab."""
        on = self.tabs.currentWidget() is self.events_page
        self.count.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.count.setText((self.listed if on else '') + '%d in the reel' % len(self.picks()) if self.race else '')
        if self.tabs.currentWidget() is self.overlay:       # also when the reel changes while this tab is open
            self.show_video()

    def build_video_row(self):
        """Over the overlay: the video that is ready, and the buttons to play it."""
        box = QWidget()
        box.setObjectName('video')
        box.setStyleSheet('#video { background:#20303a; border:1px solid #2f6f86; border-radius:6px; }')
        h = QHBoxLayout(box)
        h.setContentsMargins(10, 6, 10, 6)
        self.video_lbl = QLabel('')
        self.video_lbl.setTextFormat(Qt.PlainText)
        self.video_lbl.setStyleSheet('background:transparent; font-size:11pt')
        h.addWidget(self.video_lbl, 1)
        self.video_btn = QPushButton('\u25b6 Play video')
        self.video_btn.setToolTip('Plays every clip of your video in rF2, from the first to the last, with this overlay in OBS. Start recording in OBS first if you want to keep it.')
        self.video_btn.setStyleSheet('QPushButton { font-weight:bold; padding:7px 22px; background:#2ed573; color:#10141a; } QPushButton:disabled { background:#2c313a; color:#6b7280; }')
        self.video_btn.clicked.connect(lambda *_: self.play_picked())
        self.video_stop = QPushButton('\u25a0 Stop')
        self.video_stop.setToolTip('Stops the video and pauses rF2.')
        self.video_stop.clicked.connect(lambda *_: self.stop_loop())
        h.addWidget(self.video_btn)
        h.addWidget(self.video_stop)
        self.overlay.layout().insertWidget(0, box)
        self.tabs.currentChanged.connect(lambda i: self.show_video() if self.tabs.widget(i) is self.overlay else None)

    def show_video(self):
        n = [e for e in self.events if _key(e) in self.picks() and _key(e) not in self.hidden()] if self.race else []
        if n:
            s = sum(b - a for a, b, _ in self.plan([(e, self.picks()[_key(e)]) for e in n], False))
            self.video_lbl.setText('Your video: %d events, %d:%02d minutes. Check the layout below, then play it.' % (len(n), s // 60, s % 60))
        else:
            self.video_lbl.setText('No video yet: use a script, pick a reel in Auto highlights, or tick events.' if self.race else 'Open a replay first.')
        self.video_btn.setEnabled(bool(n))

    def explain(self):
        """A pop-up that says what it does, on everything (app/tips.py has the texts)."""
        for i in range(self.tabs.count()):
            self.tabs.setTabToolTip(i, '<qt><b>%s</b><br>%s<br><i>Drag to move this tab. Right-click: the usual order.</i></qt>' % (self.tabs.tabText(i), tips.TABS.get(self.tabs.tabText(i), '')))
        for n, c in C.items():
            if n in tips.COLUMNS:
                self.table.horizontalHeaderItem(c).setToolTip('<qt>%s</qt>' % tips.COLUMNS[n])
        for x, t in ((self.search, 'Type a driver\'s name or a word: the list shows only events with it.'),
                     (self.log, tips.TABS['Log']), (self.cam_car, 'The car that the "Try" buttons show.'),
                     (self.corner_text, 'The corners of this track, one per line. You can change the names.'),
                     (self.r_min, 'How long the video should be. The rules stop choosing when it is full.'),
                     (self.r_lap, 'How much of the first lap is shown, in seconds from the green light.'),
                     (self.r_p1s, 'How long the camera stays on the leader before it goes to the closest battle.'),
                     (self.r_gap, 'Two cars count as a battle when they are this close at a sector line.'),
                     (self.r_top, 'Only battles among these places are looked at.'),
                     (self.r_nopass, 'In the first seconds everybody passes everybody. Passes before this time are not chosen.'),
                     (self.r_mode, 'What the ticked drivers below get: more chance to be chosen, or only their events.'),
                     (self.r_boost, 'How much more the events of the ticked drivers count.')):
            tips.put(x, t)
        for k, s in self.r_w.items():
            tips.put(s, 'How much a "%s" counts. 0 = never in the video, 10 = chosen first.' % k)
        for k, s in self.r_c.items():
            tips.put(s, 'How often this camera is used, compared with the others. 0 = never. All at 0 = the usual camera of each event.')
        tips.sweep(self)

    def play_picked(self):
        self.play_reel('picked')
        if self.reel:                        # it started: watch it there
            self.tabs.setCurrentWidget(self.overlay)

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        if hasattr(self, 'frame'):
            QTimer.singleShot(0, self.place_frame)

    def say(self, s):
        if threading.current_thread() is not threading.main_thread():
            return                           # a rule set asking for a plan: not news
        self.log.appendPlainText('%s  %s' % (time.strftime('%H:%M:%S'), s))

    def pick(self):
        p, _ = QFileDialog.getOpenFileName(self, 'Open replay', os.path.join(findrf2.find(deep=False) or '', 'UserData', 'Replays'), 'rF2 replays (*.Vcr)')
        if p:
            self.open(p)

    def open(self, path):
        self.open_btn.setEnabled(False)
        self.title.setText('Reading %s…' % os.path.basename(path))
        self.say('reading %s' % path)
        self.loader = Loader(path)
        self.loader.done.connect(self.loaded)
        self.loader.search.connect(self.say)
        self.loader.failed.connect(self.failed)
        self.loader.start()

    def failed(self, msg):
        self.open_btn.setEnabled(True)
        self.title.setText('Could not read the replay')
        self.say('FAILED ' + msg)

    def loaded(self, race, ev, secs):
        self.open_btn.setEnabled(True)
        self.race, self.base_events = race, ev
        self.events = ev
        self.verdicts = self.load_verdicts()
        self.fill_cameras()
        self.tmap = race['tmap']
        self.say(race.get('map_note', ''))
        for e in ev:
            e['dist'] = raceread.lap_dist(race, self.tmap, e['car'], e['t']) if e['car'] is not None else None
        self.fill_corners()
        fl = self.make_first_lap(race, ev)
        if fl:
            ev.insert(next((n for n, e in enumerate(ev) if e['t'] > fl['t']), len(ev)), fl)
        self.fill_rule_cars()
        self.script_tab.race_opened()
        self.place_moments()
        self.render_auto(self.rules()['minutes'] * 60)
        self.overlay.set_race(race, self.events, self.tmap, lambda e: (self.verdicts.get(_key(e)) or {}).get('verdict'),
                              words=self.all_words, corner=lambda e: self.corner_at(e.get('dist')) if self.use_corners.isChecked() else '', key=_key)
        name = os.path.splitext(os.path.basename(race['path']))[0]
        remember_length(name, race['length'])
        self.title.setText('%s  ·  %s  ·  %d cars' % (name, race['track'], len(race['roster'])))
        from collections import Counter
        c = Counter(e['kind'] for e in ev)
        self.say('read in %.1f s: %s' % (secs, ', '.join('%d %s' % (n, k) for k, n in c.most_common())))
        self.fill()

    def fill(self):
        show = self.unproven.isChecked()
        q = self.search.text().strip().lower()
        kinds = {k for k, b in self.kind_btns.items() if b.isChecked()} or set(KINDS)
        hidden = self.hidden()
        rows = [e for e in self.events if (show or e['proven'])
                and (e['kind'] in kinds or e['kind'] not in KINDS)
                and (not q or q in e['text'].lower() or q in e['kind'])
                and (self.show_hidden.isChecked() or _key(e) not in hidden)]
        self.listed = '%d of %d events  ·  ' % (len(rows), len(self.events))
        self.show_filter()
        self.rows = rows
        self.row_ev = []
        for e in rows:
            self.row_ev.append(e)
            if _key(e) == self.open_key:
                self.row_ev.append(None)          # its options row
        self.table.clearSpans()
        self.table.setRowCount(0)          # drop every old row widget, none left floating
        self.table.setRowCount(len(self.row_ev))
        for i, e in enumerate(self.row_ev):
            if e is None:
                self.options_row(i, self.row_ev[i - 1])
                continue
            for j in range(self.table.columnCount()):
                self.table.removeCellWidget(i, j)
            self.table.setRowHeight(i, 30)
            vals = {'Race time': e['clock'], 'Lap': '' if e['lap'] is None else str(e['lap']), 'What': e['kind'],
                    'Event': self.event_text(e), 'Checked': 'yes' if e['proven'] else 'not watched', 'Raw record': e['raw'],
                    'ET': '%.2f' % e['t']}
            for n, v in vals.items():
                it = QTableWidgetItem(v)
                if n == 'What':
                    it.setForeground(QColor(KIND_COLOR.get(e['kind'], '#e6e8ec')))
                if n == 'Checked' and not e['proven']:
                    it.setForeground(QColor('#f6c343'))
                if n in ('Raw record', 'Event'):
                    it.setToolTip(v)
                self.table.setItem(i, C[n], it)
            self.show_verdict(i, e)
            pb = QPushButton('\u25b6')
            pb.setToolTip('Loop this event in rF2 (click again to stop)')
            pb.setFixedSize(32, 24)
            pb.setStyleSheet(PLAY_OFF)
            pb.clicked.connect(lambda _=False, e=e: self.play_clicked(e))
            self.table.setCellWidget(i, C['Loop'], pb)
            # Not selectable: the row's blue selection does not paint behind
            # the play button or the pick box.
            for col in (C['Loop'], C['Pick']):
                blank = QTableWidgetItem('')
                blank.setFlags(Qt.ItemIsEnabled)
                self.table.setItem(i, col, blank)
            ck = QCheckBox()
            ck.setToolTip('Play this event when the reel plays from the top')
            ck.setChecked(_key(e) in self.picks())
            ck.toggled.connect(lambda on, e=e: self.pick_event(e, on))
            box = QWidget()
            bl = QHBoxLayout(box)
            bl.setContentsMargins(0, 0, 0, 0)
            bl.addStretch(1)
            bl.addWidget(ck)
            bl.addStretch(1)
            self.table.setCellWidget(i, C['Pick'], box)
            cell = QWidget()
            hl = QHBoxLayout(cell)
            hl.setContentsMargins(2, 0, 2, 0)
            hl.setSpacing(4)
            for mark, tip, ok in (('\u2713', 'Played right', True), ('\u2717', 'Wrong: add a note', False)):
                b = QPushButton(mark)
                b.setToolTip(tip)
                b.setFixedSize(30, 22)
                b.setStyleSheet('padding:0; font-size:11pt; color:%s' % ('#2ed573' if ok else '#ff4757'))
                b.clicked.connect(lambda _=False, e=e, ok=ok: self.verdict(e, ok))
                hl.addWidget(b)
            hb = QPushButton('show' if _key(e) in hidden else 'hide')
            hb.setToolTip('Hide this event from the list (and later from the highlights). Saved.')
            hb.setFixedSize(44, 22)
            hb.setStyleSheet('padding:0; font-size:8pt; color:#9aa3b2')
            hb.clicked.connect(lambda _=False, e=e: self.toggle_hidden(e))
            hl.addWidget(hb)
            if e.get('copy'):
                db = QPushButton('\u2715')
                db.setToolTip('Delete this copy')
                db.clicked.connect(lambda _=False, e=e: self.delete_copy(e))
            else:
                db = QPushButton('\u29C9')
                db.setToolTip('Duplicate: a copy right under this one, with its own length, camera and Reel tick')
                db.clicked.connect(lambda _=False, e=e: self.duplicate(e))
            db.setFixedSize(30, 22)
            db.setStyleSheet('padding:0; font-size:10pt; color:#9aa3b2')
            hl.addWidget(db)
            if _key(e) in hidden:
                for j in range(self.table.columnCount()):
                    it = self.table.item(i, j)
                    if it:
                        it.setForeground(QColor('#5c6370'))
            self.table.setCellWidget(i, C['buttons'], cell)
        self.show_cards()
        tips.sweep(self.table)
        if self.loop:
            self.mark_loop(self.loop['e'])
        QTimer.singleShot(0, self.place_frame)


def _card(self, e, by, o):
    """(text, whose) of the comment card at this event, as overlay.js chooses it."""
    x = by.get((round(e['t'], 2), e['kind'], e['car'], e.get('other')))
    if not x:
        return '', 'No card at this event. Open the event (double-click) to write one.'
    if x['own']:
        base = _key({k: v for k, v in e.items() if k != 'copy'})
        return x['own'] + ('  /  ' + x['alt'] if x['alt'] else ''), 'Your own comment' if base in self.words() else 'Written by the script or the rules'
    if o.get('only') or not (o.get('kinds') or {}).get(e['kind'], True):
        return '', 'The overlay shows no card for this kind of event (Overlay tab, comment bar)'
    if o.get('jokes') and x['joke'] and x['roll'] < o.get('share', 0):
        j = x['joke']
        langs = [c for c in j if c != 'en']
        code = '' if o.get('lang') == 'none' else (langs[x['pick'] % len(langs)] if langs else '') if o.get('lang') == 'random' else o.get('lang')
        return j['en'] + ('  /  ' + j[code] if j.get(code) else ''), 'A joke'
    return x['say'], 'Studio\'s own line'


CARD_COLOR = {'Your own comment': '#2ed573', 'Written by the script or the rules': '#6cb6ff', 'A joke': '#f6c343'}


def _show_cards(self):
    """The Card column: what the comment card says at each event in the list."""
    el = getattr(self.overlay, 'layout_d', dict(elements={}))['elements'].get('comment') or {}
    on = bool(el.get('on'))
    self.table.horizontalHeaderItem(C['Card']).setText('Card' if on else 'Card (switched off in the overlay)')
    by = {}
    for x in getattr(self.overlay, 'cards', None) or ():
        if not x['told']:
            by[x['t'], x['kind'], x['car'], x['other']] = x
    for i, e in enumerate(getattr(self, 'row_ev', ())):
        if e is None:
            continue
        text, whose = self.card(e, by, el.get('opts') or {})
        it = QTableWidgetItem(text or '\u2014')
        it.setToolTip(html.escape(text) + ('<br>' if text else '') + '<i>' + html.escape(whose) + '</i>')
        it.setForeground(QColor(CARD_COLOR.get(whose, '#9aa3b2') if text and on else '#5c6370'))
        self.table.setItem(i, C['Card'], it)


Main.card, Main.show_cards = _card, _show_cards


def _key(e):
    k = '%.2f|%s|%s|%s' % (e['t'], e['kind'], e['car'], e['other'])
    return k + ('|copy%d' % e['copy'] if e.get('copy') else '')


def _dfile(self):
    return self.vfile()[:-5] + '.copies.json'


def _copies(self):
    try:
        with open(self.dfile(), encoding='utf-8') as f:
            return json.load(f)
    except Exception:
        return []


def _with_copies(self, ev):
    """The events with their saved copies placed right under each original."""
    by = {}
    for c in self.copies():
        by.setdefault(c['of'], []).append(c['n'])
    out = []
    for e in ev:
        out.append(e)
        for n in sorted(by.get(_key(e), [])):
            out.append(dict(e, copy=n))
    return out


def _duplicate(self, e):
    base = dict(e)
    base.pop('copy', None)
    of = _key(base)
    lst = self.copies()
    n = 1 + max([c['n'] for c in lst if c['of'] == of] or [0])
    lst.append(dict(of=of, n=n, clock=e['clock'], kind=e['kind'], text=e['text']))
    with open(self.dfile(), 'w', encoding='utf-8') as f:
        json.dump(lst, f, ensure_ascii=False, indent=1)
    self.place_moments()
    self.say('copy %d of %s %s made' % (n, e['clock'], e['kind']))
    bar = self.table.verticalScrollBar().value()
    self.fill()
    self.table.verticalScrollBar().setValue(bar)


def _delete_copy(self, e):
    base = dict(e)
    base.pop('copy', None)
    of = _key(base)
    lst = [c for c in self.copies() if not (c['of'] == of and c['n'] == e['copy'])]
    with open(self.dfile(), 'w', encoding='utf-8') as f:
        json.dump(lst, f, ensure_ascii=False, indent=1)
    if self.loop and self.loop['e'] is e:
        self.stop_loop()
    self.place_moments()
    self.say('copy %d of %s %s deleted' % (e['copy'], e['clock'], e['kind']))
    bar = self.table.verticalScrollBar().value()
    self.fill()
    self.table.verticalScrollBar().setValue(bar)


Main.dfile, Main.copies, Main.with_copies, Main.duplicate, Main.delete_copy = _dfile, _copies, _with_copies, _duplicate, _delete_copy


def _vfile(self):
    os.makedirs(CHECKS, exist_ok=True)
    return os.path.join(CHECKS, os.path.splitext(os.path.basename(self.race['path']))[0] + '.json')


def _load_verdicts(self):
    try:
        with open(self.vfile(), encoding='utf-8') as f:
            return {x['key']: x for x in json.load(f)}
    except Exception:
        return {}


def _verdict(self, e, ok):
    note = ''
    if not ok:
        note, go = QInputDialog.getText(self, 'What was wrong?', '%s  %s\n%s\n\nWhat did you see?' % (e['clock'], e['kind'], e['text']))
        if not go:
            return
    st = rf2.status()
    x = dict(key=_key(e), verdict='right' if ok else 'wrong', note=note, et=round(e['t'], 2), clock=e['clock'],
             lap=e['lap'], kind=e['kind'], car=e['car'], other=e['other'], text=e['text'], raw=e['raw'],
             rf2_at=round(st['pos'], 2) if st.get('live') else None,
             when=time.strftime('%Y-%m-%d %H:%M:%S'), version=VERSION)
    self.verdicts[x['key']] = x
    self.overlay.marked()
    with open(self.vfile(), 'w', encoding='utf-8') as f:
        json.dump(sorted(self.verdicts.values(), key=lambda v: v['et']), f, ensure_ascii=False, indent=1)
    self.say('verdict %s %s %s: %s%s' % (e['clock'], e['kind'], e['text'], x['verdict'].upper(),
                                         ('  note: ' + note) if note else ''))
    i = next((n for n, r in enumerate(self.row_ev) if r is e), None)
    if i is not None:
        self.show_verdict(i, e)


def _show_verdict(self, i, e):
    v = self.verdicts.get(_key(e))
    it = QTableWidgetItem('' if not v else ('right' if v['verdict'] == 'right' else 'WRONG') + ('  ' + v['note'] if v['note'] else ''))
    if v:
        it.setForeground(QColor('#2ed573' if v['verdict'] == 'right' else '#ff4757'))
        it.setToolTip('%s  (%s)' % (v['note'] or v['verdict'], v['when']))
    self.table.setItem(i, C['Your verdict'], it)


Main.vfile, Main.load_verdicts, Main.verdict, Main.show_verdict = _vfile, _load_verdicts, _verdict, _show_verdict


def _warn_replay(self, st):
    """The red banner while rF2 plays another replay than the one open here."""
    n = st.get('length') or 0
    off = bool(self.race and st.get('live') and n and abs(n - self.race['length']) >= 1.0)
    if off:
        here = os.path.splitext(os.path.basename(self.race['path']))[0]
        there = replay_by_length(n)
        text = ('<span style="font-size:18pt;font-weight:700">NOT THE SAME REPLAY AS IN rF2</span><br>'
                '<span style="font-size:12pt">Studio has <b>%s</b> &nbsp;·&nbsp; rF2 has %s<br>'
                'Studio will not control rF2%s until both have the same one.</span>'
                % (html.escape(here), '<b>%s</b>' % html.escape(there) if there
                   else 'another replay, %d:%02d long' % divmod(round(n), 60),
                   '' if self.overlay.obs_preview else ', and the overlay in OBS is empty,'))
        if self.banner.text() != text:
            self.banner.setText(text)
    if self.banner.isHidden() == off:
        self.banner.setVisible(off)


Main.warn_replay = _warn_replay


def _rf2_tick(self):
    self.style_tick()
    st = rf2.status()
    self.warn_replay(st)
    if not st.get('live'):
        self.rf2.setText('rF2: no replay playing (nothing will be sent)')
        self.play_btn.setEnabled(False)
        self.pause_btn.setEnabled(False)
        return
    ok = self.race and abs((st['length'] or 0) - self.race['length']) < 1.0
    if ok:
        self.loop_tick(st)
    elif self.loop:
        self.loop = None
        self.mark_loop(None)
    self.play_btn.setEnabled(bool(ok))
    self.pause_btn.setEnabled(bool(ok))
    green = next((t for t, fr in self.race['raw']['lights'] if fr == 6), 0.0) if self.race else 0.0
    self.rf2.setText('rF2: %s  ·  %s  ·  %s  ·  lap %s  ·  %s' % (
        raceread.clock(st['pos'] - green) if st['pos'] >= green else '-' + raceread.clock(green - st['pos']),
        'playing' if st['rate'] > 0.05 else 'paused', st['driver'], st['lap'],
        'same replay as this race' if ok else 'ANOTHER replay is loaded in rF2: cueing is off'))


def _cue_row(self, row, col):
    e = self.row_ev[row] if row < len(self.row_ev) else None
    if e is None:
        return
    self.loop = None
    self.mark_loop(None)
    clip = self.clip(e)
    shots = self.shots(e, clip)
    why = rf2.cue(e['t'] - clip['before'], shots[0][1], self.race['length'])
    if why:
        self.say('cue refused: ' + why)
        return
    QTimer.singleShot(1500, lambda: self._verify(e))


def _lfile(self):
    return self.vfile()[:-5] + '.loops.json'


def _loops(self):
    if getattr(self, '_loops_for', None) != self.race['path']:
        try:
            with open(self.lfile(), encoding='utf-8') as f:
                self._loops_d = json.load(f)
        except Exception:
            self._loops_d = {}
        self._loops_for = self.race['path']
    return self._loops_d


def _wfile(self):
    return self.vfile()[:-5] + '.comments.json'


def _words(self):
    """{event key: dict(text, alt)}: your own comments for this race."""
    if getattr(self, '_words_for', None) != self.race['path']:
        try:
            with open(self.wfile(), encoding='utf-8') as f:
                self._words_d = json.load(f)
        except Exception:
            self._words_d = {}
        self._words_for = self.race['path']
    return self._words_d


def _own_camera(self, e):
    """The camera you chose on this event, or None. Clips saved before the
    'cam_set' mark count as chosen only if theirs is not the usual camera."""
    v = self.loops().get(_key(e)) or {}
    usual = 'behind' if e['kind'] == 'contact' else 'outside'
    return v.get('camera') if v.get('cam_set', v.get('camera') != usual) else None


def _clip(self, e, pick=None):
    """dict(before, after, camera, film): your own choice on the event, else the
    direction's (pick, or the one saved with the Reel tick), else the style's."""
    v = self.loops().get(_key(e)) or {}
    p = (self.picks().get(_key(e)) or {}) if pick is None else pick
    f = lambda k: self.film[e['kind'] if (e['kind'], k) in filming.KNOWN else 'other events', k]
    if e['kind'] == 'first lap':
        after = min(e['dur'], f('length') or e['dur'])
    else:
        after = e.get('dur', f('after'))
    cam = self.own_camera(e) or p.get('cam') or f('camera')
    before, after = v.get('before', p.get('before', f('before'))), v.get('after', p.get('after', after))
    return dict(before=before, after=max(after, reel.LEAST - before), camera=cam, film=p.get('film'))


def _loop_times(self, e):
    c = self.clip(e)
    return c['before'], c['after']


def _shots(self, e, clip, start=None, end=None):
    """The cameras of this event's clip, or of its turn from start to end. On
    board, a car alongside is out of view: while the two cars of a pass are
    side by side the TV camera shows them, unless you chose the camera on this
    event yourself. No view is shorter than reel.LEAST."""
    if e.get('part'):
        return [(start,) + tuple(x[1:]) for x in self.plain_shots(e, dict(before=e['t'] - start, after=0, camera=e['part_cam']))[:1]]
    out = self.plain_shots(e, clip)
    start = out[0][0] if start is None else start
    end = e['t'] + clip['after'] if end is None else end
    car = e['car'] if clip.get('film') is None else clip['film']
    tv = self.view_for('outside', car)
    if e['kind'] == 'pass' and self.film['pass', 'tv while side by side'] and e['other'] is not None and not self.own_camera(e) and any(x[2] != tv for x in out):
        span = radar.beside(self.race, e['car'], e['other'], start, end)
        if span:
            out = radar.tv_while_beside(out, span, car, tv, start, end, reel.LEAST)
    return reel.steady(out, end)


def _plain_shots(self, e, clip):
    """[(from time, car slot, rF2 camera type)] for this event's clip."""
    a = e['t'] - clip['before']
    film = clip.get('film')
    car = e['car'] if film is None else film
    cam = clip['camera']
    fwd = lambda s: self.view_for('forward', s)
    if e['kind'] == 'first lap':
        return self.first_lap_shots(e, a, cam)
    if cam == 'swing' and car is not None:
        return [(a, car, 'swing')]
    if cam == 'onboard' and car is not None:
        return [(a, car, fwd(car))]
    if cam == 'pass_behind' and e['kind'] == 'pass' and e['other'] is not None:
        # before the pass the passer is the car behind; from the pass on, the passed car
        return [(a, car, fwd(car)), (e['t'], e['other'], fwd(e['other']))]
    if cam in ('behind', 'pass_behind') and e.get('hitter') is not None and film is None:
        # a rear-end contact: the car behind is the one that hit (its front
        # on the other's rear, from the contact record itself)
        return [(a, e['hitter'], fwd(e['hitter']))]
    if cam == 'behind' and e['kind'] == 'contact' and film is None and car is not None and e['other'] is not None:
        # the two cars in the contact: whichever is further back in rF2's running order
        order = _order_at(self.race, e['t'])
        if car in order and e['other'] in order:
            b = car if order.index(car) > order.index(e['other']) else e['other']
            return [(a, b, fwd(b))]
    if cam in ('behind', 'pass_behind') and car is not None:
        b = raceread.behind(self.race, car, a)
        # the next car in the order can be half a lap back, or parked: then
        # the car this is about is not in its view (yours is kept as you set it)
        far = None if b is None or self.own_camera(e) else radar.apart(self.race, car, b, max(a, e['t']))
        if b is not None and (far is None or far <= SEEN_FROM_BEHIND):
            return [(a, b, fwd(b))]
    return [(a, car, self.view_for('outside', car))]


def _options_row(self, i, e):
    """The options line under the clicked event: clip in/out and camera."""
    self.table.setSpan(i, 0, 1, self.table.columnCount())
    self.table.setRowHeight(i, 84)
    clip = self.clip(e)
    w = QWidget()
    w.setStyleSheet('QWidget { background: #262b34; } QLabel { color: #9aa3b2; }')
    two = QVBoxLayout(w)
    two.setContentsMargins(24, 4, 12, 4)
    two.setSpacing(4)
    hl = QHBoxLayout()
    two.addLayout(hl)
    hl.setSpacing(8)
    spins = {}
    for n in ('before', 'after'):
        hl.addWidget(QLabel('Start' if n == 'before' else 'End'))
        sp = QDoubleSpinBox()
        sp.setToolTip('How many seconds before the event the clip starts' if n == 'before' else 'How many seconds after the event the clip ends')
        sp.setRange(0.0, 120.0)
        sp.setSingleStep(1.0)
        sp.setDecimals(1)
        sp.setSuffix(' s %s' % n)
        sp.setValue(clip[n])
        sp.setMinimumWidth(110)
        spins[n] = sp
        hl.addWidget(sp)
    hl.addSpacing(16)
    hl.addWidget(QLabel('Camera'))
    from PySide6.QtWidgets import QButtonGroup
    cb = QButtonGroup(w)
    cb.setExclusive(True)
    for k, label in CAMS:
        if k == 'pass_behind' and e['kind'] != 'pass':
            continue
        b = QPushButton(CAM_ICON[k])
        b.setCheckable(True)
        b.setToolTip(label)
        b.setProperty('cam', k)
        b.setChecked(k == clip['camera'])
        b.setStyleSheet('QPushButton { padding: 3px 10px; color: #c8ccd4; background: #1d2128; border: 1px solid #3a404c; border-radius: 6px; }'
                        'QPushButton:checked { color: #111; background: #f6c343; border-color: #f6c343; }')
        cb.addButton(b)
        hl.addWidget(b)
    if cb.checkedButton() is None and cb.buttons():
        cb.buttons()[0].setChecked(True)
    cb.currentData = lambda: cb.checkedButton().property('cam')
    if self.shots(e, clip) != self.plain_shots(e, clip):
        tv = QLabel('TV while the cars are side by side. Click a camera to use only that one.')
        tv.setStyleSheet('color: #f6c343')
        hl.addWidget(tv)
        cb.buttonClicked.connect(lambda *_: tv.hide())
    hl.addStretch(1)

    def save(*_, cam=False):
        d = self.loops()
        cam = cam or self.own_camera(e) is not None
        d[_key(e)] = dict(before=spins['before'].value(), after=spins['after'].value(),
                          camera=cb.currentData(), cam_set=cam, clock=e['clock'], kind=e['kind'], text=e['text'])
        with open(self.lfile(), 'w', encoding='utf-8') as f:
            json.dump(d, f, ensure_ascii=False, indent=1)
        c = self.clip(e)
        if self.loop and self.loop['e'] is e:
            self.loop.update(a=e['t'] - c['before'], b=e['t'] + c['after'], shots=self.shots(e, c), stage=-1)
        self.say('clip %s %s: %.1f s before, %.1f s after, camera %s (saved)' % (
            e['clock'], e['kind'], c['before'], c['after'], c['camera']))
    for sp in spins.values():
        sp.valueChanged.connect(save)
    cb.buttonClicked.connect(lambda *_: save(cam=True))
    # your own words for the overlay's comment bar
    row = QHBoxLayout()
    row.setSpacing(8)
    two.addLayout(row)
    row.addWidget(QLabel('Comment'))
    mine = self.words().get(_key(e)) or {}
    told = self.picks().get(_key(e)) or {}          # the script's words, when it has some
    boxes = {}
    for k, hint, tip, wide in (('text', told.get('say') or comments.plain(e, self.corner_at(e.get('dist')) if self.use_corners.isChecked() else '') or 'Your own comment',
                                'Shown in the overlay\'s comment bar at this event, instead of the usual line or a joke', 3),
                               ('alt', told.get('say2') or 'Second line, for example in another language (optional)', 'Shown smaller, under the comment', 2)):
        t = boxes[k] = QLineEdit(mine.get(k, ''))
        t.setPlaceholderText(hint)
        t.setToolTip(tip)
        row.addWidget(t, wide)

    def save_words():
        d, new = self.words(), {k: t.text().strip() for k, t in boxes.items()}
        if new == {k: (d.get(_key(e)) or {}).get(k, '') for k in new}:
            return
        if new['text']:
            d[_key(e)] = dict(new, clock=e['clock'], kind=e['kind'])
        else:
            d.pop(_key(e), None)
        with open(self.wfile(), 'w', encoding='utf-8') as f:
            json.dump(d, f, ensure_ascii=False, indent=1)
        self.overlay.marked()
        self.show_cards()
        self.say('comment %s %s: %s' % (e['clock'], e['kind'], new['text'] or 'removed'))
    for t in boxes.values():
        t.editingFinished.connect(save_words)
    self.table.setCellWidget(i, 0, w)


def _toggle_options(self, row, col):
    e = self.row_ev[row] if row < len(self.row_ev) else None
    if e is None:
        return
    k = _key(e)
    self.open_key = None if self.open_key == k else k
    bar = self.table.verticalScrollBar().value()
    self.fill()
    self.table.verticalScrollBar().setValue(bar)





def _mark_loop(self, e):
    for n, r in enumerate(self.row_ev):
        if r is None:
            continue
        pb = self.table.cellWidget(n, C['Loop'])
        if pb is None:
            continue
        on = e is not None and r is e
        pb.setText('\u25a0' if on else '\u25b6')
        pb.setStyleSheet(PLAY_ON if on else PLAY_OFF)
        pb.setToolTip('Looping: click to stop' if on else 'Loop this event in rF2 (click again to stop)')


def _play_clicked(self, e):
    if self.loop and self.loop['e'] is e:
        self.stop_loop()
        return
    if self.open_key != _key(e):
        # open its options line too
        self.open_key = _key(e)
        bar = self.table.verticalScrollBar().value()
        self.fill()
        self.table.verticalScrollBar().setValue(bar)
    row = next((n for n, r in enumerate(self.row_ev) if r is e), None)
    if row is not None:
        self.cue_row(row, 0)


Main.play_clicked = _play_clicked


def _hfile(self):
    return self.vfile()[:-5] + '.hidden.json'


def _hidden(self):
    if not self.race:
        return {}
    if getattr(self, '_hidden_for', None) != self.race['path']:
        try:
            with open(self.hfile(), encoding='utf-8') as f:
                self._hidden_d = json.load(f)
        except Exception:
            self._hidden_d = {}
        self._hidden_for = self.race['path']
    return self._hidden_d


def _toggle_hidden(self, e):
    d, k = self.hidden(), _key(e)
    if k in d:
        del d[k]
        self.say('shown again: %s %s %s' % (e['clock'], e['kind'], e['text']))
    else:
        d[k] = dict(clock=e['clock'], kind=e['kind'], text=e['text'], when=time.strftime('%Y-%m-%d %H:%M:%S'))
        self.say('hidden: %s %s %s' % (e['clock'], e['kind'], e['text']))
    with open(self.hfile(), 'w', encoding='utf-8') as f:
        json.dump(d, f, ensure_ascii=False, indent=1)
    bar = self.table.verticalScrollBar().value()
    self.fill()
    self.table.verticalScrollBar().setValue(bar)


def _kinds_changed(self, *_):
    save_settings(kinds_only=[k for k, b in self.kind_btns.items() if b.isChecked()])
    self.fill()


Main.hfile, Main.hidden, Main.toggle_hidden, Main.kinds_changed = _hfile, _hidden, _toggle_hidden, _kinds_changed


def _pfile(self):
    return self.vfile()[:-5] + '.picks.json'


def _picks(self):
    if not self.race:
        return {}
    if getattr(self, '_picks_for', None) != self.race['path']:
        try:
            with open(self.pfile(), encoding='utf-8') as f:
                self._picks_d = json.load(f)
        except Exception:
            self._picks_d = {}
        self._picks_for = self.race['path']
    return self._picks_d


def _pick_event(self, e, on):
    d, k = self.picks(), _key(e)
    if on:
        d[k] = dict(et=round(e['t'], 2), clock=e['clock'], kind=e['kind'], text=e['text'], **(dict(moment=e) if e['kind'] == 'moment' else {}))
    else:
        d.pop(k, None)
    with open(self.pfile(), 'w', encoding='utf-8') as f:
        json.dump(d, f, ensure_ascii=False, indent=1)
    n = len([r for r in self.row_ev if r is not None])
    self.listed = '%d of %d events  ·  ' % (n, len(self.events))
    self.show_filter()


def _clear_picks(self):
    """Untick the whole Reel column, also events the filter does not show.
    Your clips, cameras, comments and verdicts stay."""
    n = len(self.picks())
    if not n or QMessageBox.question(self, 'Clear reel', 'Untick all %d events in the Reel column?\n\n'
                                     'Clip times, cameras, comments and verdicts stay.' % n) != QMessageBox.Yes:
        return
    self._picks_d = {}
    with open(self.pfile(), 'w', encoding='utf-8') as f:
        json.dump({}, f)
    self.auto_at = None
    self.place_moments()
    self.render_auto()
    self.fill()
    self.say('reel cleared: %d events unticked' % n)


Main.pfile, Main.picks, Main.pick_event, Main.clear_picks = _pfile, _picks, _pick_event, _clear_picks


def _columns_changed(self, *_):
    save_settings(columns7=[self.table.columnWidth(i) for i in range(self.table.columnCount())])


Main.columns_changed = _columns_changed
Main.options_row, Main.toggle_options, Main.mark_loop = _options_row, _toggle_options, _mark_loop
Main.wfile, Main.words = _wfile, _words
Main.own_camera, Main.clip, Main.shots, Main.plain_shots = _own_camera, _clip, _shots, _plain_shots


Main.lfile, Main.loops, Main.loop_times = _lfile, _loops, _loop_times


def _parts(self, e, pick=None):
    """[(event, from, to)]: the reel clips of an event. One, but a pit stop
    has two (user, 12 Dec 2026): until the car stops, then as it rejoins the
    track. Times and cameras: the filming style. Not if you set its clip or camera."""
    s = e.get('stop')
    p = (self.picks().get(_key(e)) or {}) if pick is None else pick
    f = lambda k: self.film['pit stop', k]
    if e['kind'] == 'pit stop' and s and f('two clips') and not self.loops().get(_key(e)) and not {'before', 'after', 'film'} & set(p):
        out = [(dict(e, part='in', part_cam=f('stop camera')), s['box'] - max(f('stop before'), reel.LEAST), s['box'])]
        back = s['out'] or s['go']
        if back is not None:
            out.append((dict(e, part='out', part_cam=f('rejoin camera'), at=back), back - f('rejoin before'), back + max(f('rejoin after'), reel.LEAST - f('rejoin before'))))
        return [x for x in out if x[0]['part'] == p.get('part')] or out
    c = self.clip(e, p)
    return [(e, e['t'] - c['before'], e['t'] + c['after'])]


Main.parts = _parts


def _reel_groups(self, events):
    items = []
    for e in events:
        items += self.parts(e)
    return reel.groups(self.race, items, self.film_merge(), self.comment_time())


def _comment_time(self):
    """How long the overlay's comment bar keeps each comment, in seconds."""
    return getattr(self.overlay, 'layout_d', dict(elements={}))['elements'].get('comment', {}).get('opts', {}).get('hold', 5)


Main.comment_time = _comment_time


def _merge_changed(self, *_):
    self.merge_m.setEnabled(self.merge_box.isChecked())
    self.save_rules()
    if self.race and not self.style_loading:
        self.render_auto()


Main.reel_groups, Main.merge_changed = _reel_groups, _merge_changed


def _play_reel(self, mode, start=None):
    if not self.race:
        return
    listed = [r for r in self.row_ev if r is not None]
    if mode == 'picked':
        p = self.picks()
        evs = [e for e in self.events if _key(e) in p and _key(e) not in self.hidden()]
    elif mode == 'from':
        row = self.table.currentRow()
        e0 = self.row_ev[row] if 0 <= row < len(self.row_ev) else None
        if e0 is None and row > 0:
            e0 = self.row_ev[row - 1]
        if e0 is None:
            self.say('play from selected: click an event first')
            return
        evs = listed[listed.index(e0):]
    else:
        evs = listed
    if not evs:
        self.say('nothing to play (%s)' % mode)
        return
    clips = self.reel_groups(evs)
    self.reel = dict(clips=clips, i=0, mode=mode)
    self.say('reel %s: %d events in %d clips, %s to %s' % (mode, len(evs), len(clips), evs[0]['clock'], evs[-1]['clock']))
    i = next((i for i, g in enumerate(clips) if any(_key(e) == start for e in g['ev'])), 0)
    self.auto_at = None
    self.reel_start(i, cue=True)


def _on_show(marks):
    """The clip for the overlay, [(from, event)]: its comment bar speaks of the
    event on screen only. None for the first lap: there it goes by the time."""
    if marks[0][1]['kind'] == 'first lap':
        return None
    return [[round(t, 2), [round(e['t'], 2), e['kind'], e['car'], e['other'], e.get('part')]] for t, e in marks]


def _reel_start(self, i, cue=False):
    R = self.reel
    R['i'] = i
    g = R['clips'][i]
    e, a, b = g['ev'][0], g['a'], g['b']
    st = rf2.status()
    if cue:
        why = rf2.cue(a, None, self.race['length'])
        if why:
            self.say('reel refused: ' + why)
            self.reel = None
            return
    elif not (a - 0.5 <= st.get('pos', -1) <= a + 3.0):
        self.send(lambda: rf2.seek(a))       # next clip is not right after this one: jump
        self.loop_hold = time.monotonic() + 1.5
    shots, marks = reel.shots(g, self.comment_time(), lambda x, a, b: self.shots(x, self.clip(x), a, b))
    self.loop = dict(a=a, b=b, e=e, shots=shots, marks=marks, stage=-1, reel=True, play=_on_show(marks))
    self.show_shot(self.loop, 0)             # with the jump, not after it: the overlay speaks of this clip already
    if cue:
        self.send(rf2.play)
        self.loop_hold = time.monotonic() + 1.5
    self.mark_loop(e)
    self.reel_lbl.setText('REEL %d/%d' % (i + 1, len(R['clips'])))
    self.mark_auto_line(e)
    self.say('reel %d/%d: %s' % (i + 1, len(R['clips']), '  +  '.join('%s %s %s' % (x['clock'], x['kind'], x['text']) for x in g['ev'])))


Main.play_reel, Main.reel_start = _play_reel, _reel_start


def _start_loop(self, e):
    self.reel = None
    self.reel_lbl.setText('')
    c = self.clip(e)
    a, b = e['t'] - c['before'], e['t'] + c['after']
    self.loop = dict(a=a, b=b, e=e, shots=self.shots(e, c), stage=-1, play=_on_show([(a, e)]))
    self.show_shot(self.loop, 0)             # before it plays, not a moment into the clip
    self.send(rf2.play)
    self.loop_hold = time.monotonic() + 1.5
    self.mark_loop(e)
    self.say('looping %s %s: %.1f -> %.1f s, camera %s' % (e['clock'], e['kind'], a, b, c['camera']))


def _stop_loop(self):
    if self.loop and self.loop.get('reel'):
        self.auto_at = _key(self.loop['e'])       # where to continue from
    if self.loop:
        self.say('loop stopped')
    self.loop = None
    self.reel = None
    self.reel_lbl.setText('')
    self.mark_loop(None)
    self.mark_auto_line(None)
    self.send(rf2.pause)


def _show_shot(self, L, stage):
    _, slot, cam = L['shots'][stage]

    def go():
        if slot is not None:
            rf2.focus(slot)
        rf2.view(cam)
    self.send(go)
    L['stage'] = stage
    self.say('camera: %s on %s' % (cam, self.race['roster'].get(slot, {}).get('driver', slot)))


Main.show_shot = _show_shot


def _loop_tick(self, st):
    L = self.loop
    if not L or not st.get('live'):
        return
    if time.monotonic() < getattr(self, 'loop_hold', 0):
        return                       # rF2's clock still catching up after a jump
    pos = st['pos']
    if L.get('reel') and pos >= L['b']:
        R = self.reel
        if R and R['i'] + 1 < len(R['clips']):
            self.reel_start(R['i'] + 1)
        else:
            self.say('reel finished')
            self.stop_loop()
        return
    if pos >= L['b'] or pos < L['a'] - 2.0:
        self.send(lambda: rf2.seek(L['a']))
        self.show_shot(L, 0)         # with the jump; nothing is sent if rF2 is on that car and camera already
        self.loop_hold = time.monotonic() + 1.5
        return
    on = [e for t, e in L.get('marks', ()) if t <= pos]
    if on and on[-1] is not L['e']:          # a merged clip: the next of its events is on
        L['e'] = on[-1]
        self.mark_loop(L['e'])
        self.mark_auto_line(L['e'])
    # the camera for this moment of the clip
    stage = max(i for i, sh in enumerate(L['shots']) if i == 0 or pos >= sh[0])
    if stage != L['stage']:
        self.show_shot(L, stage)
    if st['rate'] < 0.05:
        self.send(rf2.play)          # paused in rF2 itself: keep the loop going


Main.start_loop, Main.stop_loop, Main.loop_tick = _start_loop, _stop_loop, _loop_tick


def _verify(self, e):
    st = rf2.status()
    first = self.shots(e, self.clip(e))[0][1]
    want = self.race['roster'].get(first, {}).get('driver') if first is not None else None
    good = abs(st['pos'] - (e['t'] - self.loop_times(e)[0])) < 1.0 and st['rate'] < 0.05 and (want is None or st['driver'] == want)
    self.say('cue %s %s: rF2 at %.2f s, %s, %s -> %s' % (
        e['clock'], e['kind'], st['pos'], 'paused' if st['rate'] < 0.05 else 'PLAYING', st['driver'],
        'OK' if good else 'NOT WHERE ASKED'))
    if good:
        self.start_loop(e)


def _send(self, fn):
    try:
        fn()
    except Exception as x:
        self.say('rF2 command failed: %s' % x)


Main.tick, Main.cue_row, Main._verify, Main.send = _rf2_tick, _cue_row, _verify, _send


USES = [('', 'not tested'), ('forward', 'works: on car, looking forward'), ('back', 'works: on car, looking back'),
        ('outside', 'works: outside / TV'), ('no', "doesn't work / don't use")]
DEFAULT_VIEW = {'forward': 'cockpit', 'outside': 'trackside1', 'back': None}


class UseButtons(QWidget):
    """A row of buttons, one lit at a time; click the lit one again to clear
    it (back to not tested)."""
    changed = Signal()
    CHOICES = [('forward', '\u25b2  forward', 'Works: on the car, looking forward', '#2ed573'),
               ('back', '\u25bc  back', 'Works: on the car, looking back', '#48dbfb'),
               ('outside', '\U0001F4FA  outside', 'Works: outside / TV camera', '#f6c343'),
               ('no', '\u2717  no', "Doesn't work / don't use", '#ff4757')]

    def __init__(self):
        super().__init__()
        hl = QHBoxLayout(self)
        hl.setContentsMargins(4, 2, 4, 2)
        hl.setSpacing(6)
        self._v, self.btns = '', {}
        for k, label, tip, col in self.CHOICES:
            b = QPushButton(label)
            b.setCheckable(True)
            b.setToolTip(tip)
            b.setFixedHeight(26)
            b.setStyleSheet('QPushButton { padding: 2px 12px; color: #8b93a1; } '
                            'QPushButton:checked { background: %s; color: #111; font-weight: 600; border-color: %s; }' % (col, col))
            b.clicked.connect(lambda on, k=k: self._pick(k, on))
            self.btns[k] = b
            hl.addWidget(b)
        hl.addStretch(1)

    def _pick(self, k, on):
        self.setValue(k if on else '')
        self.changed.emit()

    def value(self):
        return self._v

    def setValue(self, v):
        self._v = v or ''
        for k, b in self.btns.items():
            b.setChecked(k == self._v)


def _build_cameras_tab(self):
    w = QWidget()
    v = QVBoxLayout(w)
    top = QHBoxLayout()
    top.addWidget(QLabel('Try each view on'))
    self.cam_car = QComboBox()
    self.cam_car.setMinimumWidth(240)
    top.addWidget(self.cam_car)
    self.cam_car.currentIndexChanged.connect(self.load_cam_marks)
    self.cam_where = QLabel('')
    top.addWidget(self.cam_where)
    top.addStretch(1)
    v.addLayout(top)
    self.cam_table = QTableWidget(len(rf2.VIEWS), 4)
    self.cam_table.setHorizontalHeaderLabels(['View', 'rF2 command', '', 'What it is'])
    self.cam_table.verticalHeader().setVisible(False)
    self.cam_table.setEditTriggers(QTableWidget.NoEditTriggers)
    self.cam_table.setColumnWidth(0, 110)
    self.cam_table.setColumnWidth(1, 330)
    self.cam_table.setColumnWidth(2, 70)
    self.cam_table.horizontalHeader().setStretchLastSection(True)
    self.cam_use = {}
    for i, name in enumerate(rf2.VIEWS):
        kind, group, steps = rf2.VIEWS[name]
        self.cam_table.setItem(i, 0, QTableWidgetItem(name))
        self.cam_table.setItem(i, 1, QTableWidgetItem('%s group %d%s' % (kind, group, ', advance x%d' % steps if steps else '')))
        b = QPushButton('Try')
        b.setStyleSheet('padding:2px 8px')
        b.clicked.connect(lambda _=False, n=name: self.try_view(n))
        self.cam_table.setCellWidget(i, 2, b)
        cb = UseButtons()
        cb.changed.connect(lambda n=name: self.cam_use_changed(n))
        self.cam_use[name] = cb
        self.cam_table.setCellWidget(i, 3, cb)
        self.cam_table.setRowHeight(i, 34)
    v.addWidget(self.cam_table, 1)
    v.addWidget(QLabel('On-car views (cockpit, nose, swing, onboard) are saved per car; trackside per track. Only cameras rF2 selects directly. '
                       'Events use the first view marked for each job, for the car being shown.'))
    return w


def _is_track_view(name):
    return name.startswith('trackside')


def _cams(self):
    """cameras.json beside the app: {'cars': {car: {view: use}}, 'tracks': {track: {view: use}}}."""
    if not hasattr(self, '_cams_d'):
        try:
            with open(CAMFILE, encoding='utf-8') as f:
                self._cams_d = json.load(f)
        except Exception:
            self._cams_d = {}
        self._cams_d.setdefault('cars', {})
        self._cams_d.setdefault('tracks', {})
    return self._cams_d


def _car_of(self, slot):
    """The car (model) a slot drives: its vehicle class from the replay header."""
    r = self.race['roster'].get(slot) or {}
    return r.get('carClass') or r.get('vehicle') or '?'


def _marks_for(self, name, slot):
    d = self.cams()
    if _is_track_view(name):
        return d['tracks'].get(self.race['track'], {}).get(name, '')
    return d['cars'].get(self.car_of(slot), {}).get(name, '')


def _fill_cameras(self):
    self.cam_car.blockSignals(True)
    self.cam_car.clear()
    for slot, r in sorted(self.race['roster'].items(), key=lambda kv: kv[1]['driver']):
        self.cam_car.addItem('%s  (%s)' % (r['driver'], self.car_of(slot)), slot)
    self.cam_car.blockSignals(False)
    self.load_cam_marks()


def _load_cam_marks(self, *_):
    if not self.race:
        return
    slot = self.cam_car.currentData()
    self.cam_where.setText('   car: %s   ·   track: %s' % (self.car_of(slot), self.race['track']))
    self._cam_loading = True
    for name, cb in self.cam_use.items():
        cb.setValue(self.marks_for(name, slot))
    self._cam_loading = False


def _cam_use_changed(self, name):
    if getattr(self, '_cam_loading', False) or not self.race:
        return
    d = self.cams()
    use = self.cam_use[name].value()
    if _is_track_view(name):
        where, key = 'tracks', self.race['track']
    else:
        where, key = 'cars', self.car_of(self.cam_car.currentData())
    d[where].setdefault(key, {})[name] = use
    with open(CAMFILE, 'w', encoding='utf-8') as f:
        json.dump(d, f, ensure_ascii=False, indent=1)
    self.say('camera %s for %s %s: %s (saved)' % (name, where[:-1], key, dict(USES)[use]))


def _try_view(self, name):
    if not self.race:
        return
    st = rf2.status()
    if not (st.get('live') and abs((st['length'] or 0) - self.race['length']) < 1.0):
        self.say('camera try refused: rF2 does not have this replay loaded')
        return
    slot = self.cam_car.currentData()
    def go():
        if slot is not None:
            rf2.focus(slot)
        rf2.view(name)
    self.send(go)
    self.say('trying %s on %s' % (name, self.cam_car.currentText()))


def _view_for(self, job, slot):
    """The first view marked for this job for this car (on-car views) or
    this track (trackside), in the list order; else the default."""
    for name in rf2.VIEWS:
        if self.marks_for(name, slot) == job:
            return name
    return DEFAULT_VIEW.get(job) or 'cockpit'


Main.build_cameras_tab, Main.cams, Main.fill_cameras, Main.load_cam_marks = _build_cameras_tab, _cams, _fill_cameras, _load_cam_marks
Main.car_of, Main.marks_for = _car_of, _marks_for
Main.cam_use_changed, Main.try_view, Main.view_for = _cam_use_changed, _try_view, _view_for


class TrackMapView(QWidget):
    """The track from its AI path; corners as numbered dots. Click the
    track to add a corner there (number and name asked)."""
    picked = Signal(float)

    def __init__(self):
        super().__init__()
        self.m, self.corners, self.hover = None, [], None
        self.rot, self.mirror = 0.0, False     # degrees, and left-right flip
        self.setMinimumSize(420, 420)
        self.setMouseTracking(True)

    def set(self, m, corners):
        self.m, self.corners = m, corners
        self.update()

    def _view_pts(self):
        import math
        a = math.radians(self.rot)
        ca, sa = math.cos(a), math.sin(a)
        out = []
        for x, y in self.m['points']:
            if self.mirror:
                x = -x
            out.append((x * ca - y * sa, x * sa + y * ca))
        return out

    def _xf(self):
        pts = self._view_pts()
        xs, ys = [p[0] for p in pts], [p[1] for p in pts]
        x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
        k = min((self.width() - 40) / max(1.0, x1 - x0), (self.height() - 40) / max(1.0, y1 - y0))
        ox = (self.width() - (x1 - x0) * k) / 2
        oy = (self.height() - (y1 - y0) * k) / 2
        return lambda p: QPointF(ox + (p[0] - x0) * k, oy + (y1 - p[1]) * k)

    def _screen(self):
        f = self._xf()
        return [f(p) for p in self._view_pts()]

    def _nearest(self, pos):
        best, bd = None, 1e18
        for i, q in enumerate(self._screen()):
            d = (q.x() - pos.x()) ** 2 + (q.y() - pos.y()) ** 2
            if d < bd:
                bd, best = d, i
        return best if bd < 400 else None

    def paintEvent(self, ev):
        qp = QPainter(self)
        qp.setRenderHint(QPainter.Antialiasing)
        qp.fillRect(self.rect(), QColor('#15171c'))
        if not self.m:
            qp.setPen(QColor('#9aa3b2'))
            qp.drawText(self.rect(), Qt.AlignCenter, 'No AI path for this track')
            return
        path = QPainterPath()
        pts = self._screen()
        path.moveTo(pts[0])
        for q in pts[1:]:
            path.lineTo(q)
        path.closeSubpath()
        qp.setPen(QPen(QColor('#4b5563'), 7, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        qp.drawPath(path)
        qp.setPen(QPen(QColor('#9aa3b2'), 2))
        qp.drawPath(path)
        qp.setPen(QPen(QColor('#2ed573'), 3))          # start/finish
        qp.drawEllipse(pts[0], 5, 5)
        dist = self.m['dist']
        for n, (d, name) in enumerate(self.corners, 1):
            i = min(range(len(dist)), key=lambda k: abs(dist[k] - d))
            q = pts[i]
            qp.setPen(Qt.NoPen)
            qp.setBrush(QBrush(QColor('#f6c343')))
            qp.drawEllipse(q, 5, 5)
            qp.setPen(QColor('#e6e8ec'))
            qp.drawText(q + QPointF(8, -6), name)
        if self.hover is not None:
            q = pts[self.hover]
            qp.setPen(QPen(QColor('#2f6fed'), 2))
            qp.setBrush(Qt.NoBrush)
            qp.drawEllipse(q, 8, 8)
            qp.setPen(QColor('#ffffff'))
            qp.drawText(q + QPointF(10, 16), '%.0f m' % dist[self.hover])

    def mouseMoveEvent(self, ev):
        if self.m:
            self.hover = self._nearest(ev.position())
            self.update()

    def mousePressEvent(self, ev):
        if self.m:
            i = self._nearest(ev.position())
            if i is not None:
                self.picked.emit(self.m['dist'][i])


class FocusFrame(QWidget):
    """A rounded border drawn over the table round the event being worked
    on and its options line. Clicks pass straight through."""
    def __init__(self, parent):
        super().__init__(parent)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WA_NoSystemBackground)
        self.hide()

    def paintEvent(self, ev):
        qp = QPainter(self)
        qp.setRenderHint(QPainter.Antialiasing)
        qp.setPen(QPen(QColor('#f6c343'), 2.5))
        qp.setBrush(Qt.NoBrush)
        qp.drawRoundedRect(self.rect().adjusted(2, 2, -2, -2), 8, 8)


def _place_frame(self, *_):
    f = self.frame
    if not self.open_key:
        f.hide()
        return
    i = next((n for n, r in enumerate(self.row_ev) if r is not None and _key(r) == self.open_key), None)
    if i is None:
        f.hide()
        return
    last = i + 1 if i + 1 < len(self.row_ev) and self.row_ev[i + 1] is None else i
    top = self.table.rowViewportPosition(i)
    bottom = self.table.rowViewportPosition(last) + self.table.rowHeight(last)
    vp = self.table.viewport()
    f.setGeometry(1, top - 2, vp.width() - 2, bottom - top + 4)
    f.show()
    f.raise_()


Main.place_frame = _place_frame


def _parse_corners(text):
    """Lines of 'distance name' or 'name distance' (tab, comma or spaces):
    [(metres, name)] sorted. Lines without a number are skipped."""
    import re
    out = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith('#'):
            continue
        m = re.match(r'^\s*(\d+(?:[.,]\d+)?)\s*[,;\t ]\s*(.+)$', line) or None
        if m:
            out.append((float(m.group(1).replace(',', '.')), m.group(2).strip(' ,;\t')))
            continue
        m = re.match(r'^(.+?)\s*[,;\t ]\s*(\d+(?:[.,]\d+)?)\s*m?\s*$', line)
        if m:
            out.append((float(m.group(2).replace(',', '.')), m.group(1).strip(' ,;\t')))
    return sorted(out)


def _build_corners_tab(self):
    w = QWidget()
    v = QVBoxLayout(w)
    self.corner_lbl = QLabel('')
    v.addWidget(self.corner_lbl)
    v.addWidget(QLabel('Paste one corner per line: the distance along the lap in metres where the corner STARTS, '
                       'then its name (e.g. "1450 The Cutting"). Order does not matter. Saved per track.'))
    self.corner_text = QPlainTextEdit()
    self.corner_text.setPlaceholderText('0 Pit Straight\n170 Hell Corner\n...')
    self.corner_text.setStyleSheet('font-family: Consolas; font-size: 10pt;')
    mid = QHBoxLayout()
    self.track_view = TrackMapView()
    self.track_view.picked.connect(self.add_corner_at)
    left = QVBoxLayout()
    tb = QHBoxLayout()
    tb.addWidget(QLabel('Rotate'))
    self.rot_slider = QSlider(Qt.Horizontal)
    self.rot_slider.setRange(0, 719)          # half degrees
    self.rot_slider.setToolTip('Rotate the map (saved for this track)')
    self.rot_slider.valueChanged.connect(self.rotate_to)
    self.rot_val = QLabel('0.0\u00b0')
    self.rot_val.setMinimumWidth(52)
    tb.addWidget(self.rot_slider, 1)
    tb.addWidget(self.rot_val)
    mb = QPushButton('\u21C4 Mirror')
    mb.setToolTip('Flip left-right (saved for this track)')
    mb.clicked.connect(self.flip_map)
    tb.addWidget(mb)
    left.addLayout(tb)
    left.addWidget(self.track_view, 1)
    mid.addLayout(left, 3)
    mid.addWidget(self.corner_text, 2)
    v.addLayout(mid, 1)
    v.addWidget(QLabel('Click the track on the map to add a corner there (you type its number and name), or paste lines on the right and press Save.'))
    row = QHBoxLayout()
    self.use_corners = QCheckBox('Use corner names in events')
    self.use_corners.setChecked(bool(load_settings().get('use_corners', True)))
    self.use_corners.toggled.connect(lambda on: (save_settings(use_corners=on), self.fill(), self.overlay.marked()))
    ab = QPushButton('Copy AI prompt')
    ab.setToolTip('Copies a request for this track\'s corner list to paste into any AI; paste its answer on the right and Save')
    ab.clicked.connect(self.copy_ai_prompt)
    row.addWidget(ab)
    sb = QPushButton('Save corners')
    sb.clicked.connect(self.save_corners)
    self.corner_info = QLabel('')
    row.addWidget(self.use_corners)
    row.addStretch(1)
    row.addWidget(self.corner_info)
    row.addWidget(sb)
    v.addLayout(row)
    return w


def _corner_db(self):
    try:
        with open(CORNERS, encoding='utf-8') as f:
            return json.load(f)
    except Exception:
        return {}


def _fill_corners(self):
    db = self.corner_db()
    lst = db.get(self.race['track'], [])
    m = self.tmap
    self.corner_lbl.setText('Track: %s   ·   lap %s m (from the AI path)%s' % (
        self.race['track'], '%.0f' % m['length'] if m else '?',
        '' if m else '   ·   NO AI PATH FOUND: lap distances cannot be worked out'))
    self.corner_text.setPlainText('\n'.join('%g %s' % (d, n) for d, n in lst))
    self.corners = lst
    self.corner_info.setText('%d corners' % len(lst))
    mv = (load_settings().get('map_view') or {}).get(self.race['track'], {})
    self.track_view.rot, self.track_view.mirror = mv.get('rot', 0.0), mv.get('mirror', False)
    self.rot_slider.blockSignals(True)
    self.rot_slider.setValue(int(round(self.track_view.rot * 2)) % 720)
    self.rot_slider.blockSignals(False)
    self.rot_val.setText('%.1f\u00b0' % (self.track_view.rot % 360))
    self.track_view.set(m, lst)


def _save_corners(self):
    lst = _parse_corners(self.corner_text.toPlainText())
    db = self.corner_db()
    db[self.race['track']] = lst
    with open(CORNERS, 'w', encoding='utf-8') as f:
        json.dump(db, f, ensure_ascii=False, indent=1)
    self.corners = lst
    self.corner_info.setText('%d corners saved' % len(lst))
    self.say('corners for %s: %d saved' % (self.race['track'], len(lst)))
    self.corner_text.setPlainText('\n'.join('%g %s' % (d, n) for d, n in lst))
    self.track_view.set(self.tmap, lst)
    self.fill()
    self.overlay.marked()


def _save_map_view(self):
    d = load_settings().get('map_view') or {}
    d[self.race['track']] = dict(rot=self.track_view.rot, mirror=self.track_view.mirror)
    save_settings(map_view=d)
    self.overlay.push()
    self.track_view.update()


def _rotate_to(self, v):
    deg = v / 2.0
    self.rot_val.setText('%.1f\u00b0' % deg)
    if self.race:
        self.track_view.rot = deg
        self.save_map_view()


def _map_turned(self, rot, mirror):
    """From the map's settings on the Overlay tab."""
    if self.race:
        self.track_view.rot, self.track_view.mirror = rot, mirror
        self.rot_slider.blockSignals(True)
        self.rot_slider.setValue(int(rot * 2) % 720)
        self.rot_slider.blockSignals(False)
        self.rot_val.setText('%.1f\u00b0' % rot)
        self.save_map_view()


def _turn_map(self, deg):
    if self.race:
        self.track_view.rot = (self.track_view.rot + deg) % 360
        self.save_map_view()


def _flip_map(self):
    if self.race:
        self.track_view.mirror = not self.track_view.mirror
        self.save_map_view()


Main.map_turned = _map_turned
Main.save_map_view, Main.turn_map, Main.flip_map, Main.rotate_to = _save_map_view, _turn_map, _flip_map, _rotate_to


def _copy_ai_prompt(self):
    m = self.tmap
    L = '%.0f' % m['length'] if m else 'unknown'
    sec = ', '.join('%.0f m' % x for x in (m or {}).get('sectors', []))
    text = ('List the corners of the race track "%s" as used in rFactor 2 (lap length %s m, '
            'measured from the start/finish line%s). '
            'For each corner give the distance along the lap in metres where the corner starts, '
            'then its number and name, one per line, in exactly this format and nothing else:\n'
            '170 1 Hell Corner\n'
            '1450 2 Griffins Bend\n'
            'Use the official corner numbers and names. Distances in whole metres, in lap order.'
            % (self.race['track'], L, (', sector lines at ' + sec) if sec else ''))
    QApplication.clipboard().setText(text)
    self.say('AI prompt for %s copied to the clipboard' % self.race['track'])
    self.corner_info.setText('prompt copied: paste the answer on the right, then Save')


def _add_corner_at(self, d):
    n = len(_parse_corners(self.corner_text.toPlainText())) + 1
    name, ok = QInputDialog.getText(self, 'Corner at %.0f m' % d, 'Number and name (e.g. "2 Hell Corner"):', text='%d ' % n)
    if not ok or not name.strip():
        return
    self.corner_text.appendPlainText('%.0f %s' % (d, name.strip()))
    self.save_corners()


def _corner_at(self, d):
    if d is None or not getattr(self, 'corners', None):
        return None
    name = self.corners[-1][1]          # before the first: still the last corner of the lap
    for cd, n in self.corners:
        if cd <= d:
            name = n
    return name


def _event_text(self, e):
    t = e['text']
    if e.get('copy'):
        t = '\u29C9 COPY %d \u00b7 %s' % (e['copy'], t)
    if self.use_corners.isChecked() and e['kind'] in ('pass', 'contact', 'wall', 'wheel off'):
        c = self.corner_at(e.get('dist'))
        if c:
            import re
            t = re.sub(r', sector \d+$', '', t) + ', ' + c
    return t


Main.build_corners_tab, Main.corner_db, Main.fill_corners, Main.save_corners = _build_corners_tab, _corner_db, _fill_corners, _save_corners
Main.corner_at, Main.event_text, Main.add_corner_at, Main.copy_ai_prompt = _corner_at, _event_text, _add_corner_at, _copy_ai_prompt


# ---------------------------------------------------------------- highlights rules
RULE_KINDS = [(k, filming.KNOWN[k, 'weight'][1]) for k in ('pass', 'contact', 'wall', 'wheel off', 'pit stop', 'off track')]
CAM_WORD = {v: k for k, v in filming.CAMERAS.items()}
STYLES = os.path.join(DATA, 'filming')


def _rules(self):
    """The filming style's rules for the reel, with the focus drivers (those
    belong to the race, not to the style)."""
    f = self.film
    return dict(minutes=f['highlights', 'length'], focus_mode=f['highlights', 'focus drivers'], boost=f['highlights', 'focus boost'],
                first_lap=f['first lap', 'show'], lap_len=f['first lap', 'length'], p1=f['first lap', 'start on p1'],
                p1_s=f['first lap', 'time on p1'], gap=f['first lap', 'battle gap'], top=f['first lap', 'battle top'],
                nopass=f['pass', 'not in the first'], weights={k: f[k, 'weight'] for k, _ in RULE_KINDS},
                cams={k: f['camera mix', CAM_WORD[k]] for k, _ in CAMS},
                focus=(load_settings().get('rules') or {}).get('focus') or [])


def _open_styles(self):
    """The filming folder and the style used last. Rules set before there were
    styles become a style of your own, once."""
    self.styles, self.film, self.style_loading = filming.Folder(STYLES), filming.defaults(), False
    st = load_settings()
    name = st.get('filming')
    if not name:
        name, r = filming.STANDARD, st.get('rules')
        if r or 'reel_merge' in st or 'reel_merge_m' in st:
            name = self.styles.free('My style')
            self.styles.save(name, filming.write(_old_rules(r or {}, st), name))
        save_settings(filming=name)
    if name not in self.styles.names():
        name = filming.STANDARD
    self.style_name, self.style_seen, self.style_bad, self.style_notes = name, None, [], []
    self.read_style()


def _old_rules(r, st):
    """The rules of settings.json (before 2026.12.12.24) as style values."""
    v = {}
    for k, old in {('highlights', 'length'): 'minutes', ('highlights', 'focus drivers'): 'focus_mode', ('highlights', 'focus boost'): 'boost',
                   ('first lap', 'show'): 'first_lap', ('first lap', 'length'): 'lap_len', ('first lap', 'start on p1'): 'p1',
                   ('first lap', 'time on p1'): 'p1_s', ('first lap', 'battle gap'): 'gap', ('first lap', 'battle top'): 'top',
                   ('pass', 'not in the first'): 'nopass'}.items():
        if old in r:
            v[k] = r[old]
    v.update({(k, 'weight'): x for k, x in (r.get('weights') or {}).items() if (k, 'weight') in filming.KNOWN})
    v.update({('camera mix', CAM_WORD[k]): x for k, x in (r.get('cams') or {}).items() if k in CAM_WORD})
    if 'reel_merge' in st:
        v['highlights', 'merge overlapping'] = bool(st['reel_merge'])
    if 'reel_merge_m' in st:
        v['highlights', 'merge distance'] = st['reel_merge_m']
    return v


def _read_style(self):
    """Read the style's file if it changed. True if its rules are new. With a
    mistake in it, the last rules that worked stay."""
    seen = self.style_name, self.styles.stamp(self.style_name)
    if seen == self.style_seen:
        return False
    self.style_seen = seen
    try:
        self.style_text = self.styles.load(self.style_name)
        v, bad, self.style_notes = filming.read(self.style_text)
    except OSError as e:
        self.style_bad, self.style_notes = ['The file cannot be read: %s' % e], []
        return True
    self.style_bad = bad
    if not bad:
        self.film = v
        reel.LEAST, reel.LEAD, reel.TAIL = v['highlights', 'shortest view'], v['highlights', 'time before event'], v['highlights', 'time after event']
        radar.ALONG, radar.ACROSS = v['pass', 'side by side along'], v['pass', 'side by side across']
    return True


def _style_tick(self):
    """Pick up a style file that was saved, here or in another program."""
    if not self.read_style():
        return
    self.show_rules()
    self.film_tab.refresh()
    if self.style_bad:
        self.say('filming style "%s" has a mistake, the last good rules stay: %s' % (self.style_name, self.style_bad[0]))
    else:
        self.say('filming style "%s" in use' % self.style_name)
        if self.race:
            self.render_auto()
            self.fill()


def _pick_style(self, name):
    if name != self.style_name:
        self.style_name = name
        save_settings(filming=name)
        self.style_seen = None
    self.style_tick()


Main.open_styles, Main.read_style, Main.style_tick, Main.pick_style = _open_styles, _read_style, _style_tick, _pick_style


def _order_at(race, t):
    last = None
    for tt, order in race['raw']['order']:
        if tt > t:
            break
        last = order
    return last or (race['raw']['order'][0][1] if race['raw']['order'] else [])


def _make_first_lap(self, race, ev):
    """Green light (lights record frame 6) to the leader's first S/F crossing
    (crossing record, line 0). Leader = first car in rF2's running order."""
    st = next((e for e in ev if e['kind'] == 'start'), None)
    if not st:
        return None
    g = st['t']
    lead = (_order_at(race, g) or [None])[0]
    if lead is None:
        return None
    cr = sorted(c for c in race['raw']['cross'].get(lead, []) if c[0] > g + 5)
    end = next((c[0] for c in cr if c[2] == 0), None)
    if end is None:
        return None
    name = race['roster'].get(lead, {}).get('driver', 'slot %s' % lead)
    return dict(t=g, kind='first lap', car=lead, other=None, lap=1, clock=st['clock'], dur=end - g,
                text='First lap: %s leads' % name,
                raw='lights frame 6 at %.2f; %s S/F crossing at %.2f' % (g, name, end), proven=True)


def _first_lap_shots(self, e, a, cam):
    """The leader (P1) first, if that is switched on, until the set time or
    the first sector line. Then the closest battle: the chasing car of the
    smallest gap among the top N (gap = difference of the two cars' crossing
    times at a sector line, from the crossing records). Each sector line the
    leader crosses gives a new one; before the first line, that first line's."""
    r = self.rules()
    race, lead = self.race, e['car']
    view = (lambda s: self.view_for('forward', s)) if cam == 'onboard' else \
           (lambda s: 'swing') if cam == 'swing' else (lambda s: self.view_for('outside', s))
    end = e['t'] + e['dur']
    lines = []                                  # (time, [(gap, chasing car), ...] smallest first)
    for c in sorted(race['raw']['cross'].get(lead, [])):
        et, line = c[0], c[2]
        if not (e['t'] + 5 < et < end - 1) or line not in (1, 2):
            continue
        order = _order_at(race, et)[:int(r['top'])]
        times = {}
        for cid in order:
            x = [k[0] for k in race['raw']['cross'].get(cid, []) if k[2] == line and e['t'] < k[0] < end + 60]
            if x:
                times[cid] = min(x)
        gaps = [(times[q] - times[p], q) for p, q in zip(order, order[1:]) if p in times and q in times and times[q] >= times[p]]
        lines.append((et, sorted(gaps)))
    if r['p1']:
        shots = [(a, lead, view(lead))]
        start = e['t'] + r['p1_s'] if r['p1_s'] else (lines[0][0] if lines else end)
    else:
        shots, start = [], a
    for et in [start] + [x[0] for x in lines if x[0] > start]:
        past = [x for x in lines if x[0] <= et] or lines[:1]
        gaps = past[-1][1] if past else []
        if gaps and gaps[0][0] <= r['gap']:
            slot = gaps[0][1]
        elif r['p1']:
            slot = lead                         # no battle close enough: back to P1
        else:
            slot = shots[-1][1] if shots else gaps[0][1] if gaps else lead
        if not shots or slot != shots[-1][1]:
            shots.append((et, slot, view(slot)))
    return shots


def _build_rules_tab(self):
    r = self.rules()
    w = QWidget()
    outer = QHBoxLayout(w)
    left = QVBoxLayout()
    outer.addLayout(left, 2)

    def spin(lo, hi, step, val, suffix, dec=1):
        sp = QDoubleSpinBox()
        sp.setRange(lo, hi)
        sp.setSingleStep(step)
        sp.setDecimals(dec)
        sp.setValue(val)
        sp.setSuffix(suffix)
        sp.valueChanged.connect(self.save_rules)
        return sp

    row = QHBoxLayout()
    row.addWidget(QLabel('<b>Rules</b>'))
    self.r_rules = QComboBox()
    self.r_rules.setMinimumWidth(200)
    self.r_rules.setToolTip('Who chooses the clips. Standard: by the event weights below. Everyone: the same time on screen for each driver')
    self.r_rules.activated.connect(lambda *_: self.dir_tab.choose(self.r_rules.currentText()))
    row.addWidget(self.r_rules)
    for label, tip, do in (('Load rules\u2026', 'Rules from a file. They stay in this list, for every race', lambda: self.dir_tab.load_rules()),
                           ('See or change them', 'Opens the Rules tab', lambda: self.tabs.setCurrentWidget(self.dir_tab))):
        b = QPushButton(label)
        b.setToolTip(tip)
        b.clicked.connect(lambda _=False, do=do: do())
        row.addWidget(b)
    self.r_msg = QLabel('')
    self.r_msg.setTextFormat(Qt.PlainText)
    row.addWidget(self.r_msg, 1)
    left.addLayout(row)
    left.addSpacing(8)
    row = QHBoxLayout()
    row.addWidget(QLabel('<b>Length of the highlights</b>'))
    self.r_min = spin(0.5, 60, 0.5, r['minutes'], ' min')
    row.addWidget(self.r_min)
    row.addStretch(1)
    left.addLayout(row)

    left.addSpacing(8)
    self.r_first = QCheckBox('Show the first lap, from the green light')
    self.r_first.setChecked(r['first_lap'])
    self.r_first.toggled.connect(self.save_rules)
    left.addWidget(self.r_first)
    row = QHBoxLayout()
    row.addSpacing(24)
    row.addWidget(QLabel('Length after the start'))
    self.r_lap = spin(0, 900, 5, r['lap_len'], ' s', 0)
    self.r_lap.setSpecialValueText('whole lap')
    row.addWidget(self.r_lap)
    row.addSpacing(16)
    self.r_p1 = QCheckBox('Start on P1, for')
    self.r_p1.setToolTip('Off: the camera goes straight to the closest battle')
    self.r_p1.setChecked(r['p1'])
    self.r_p1.toggled.connect(self.save_rules)
    row.addWidget(self.r_p1)
    self.r_p1s = spin(0, 300, 5, r['p1_s'], ' s', 0)
    self.r_p1s.setSpecialValueText('until sector 1')
    self.r_p1s.setEnabled(r['p1'])
    self.r_p1.toggled.connect(self.r_p1s.setEnabled)
    row.addWidget(self.r_p1s)
    row.addStretch(1)
    left.addLayout(row)
    row = QHBoxLayout()
    row.addSpacing(24)
    row.addWidget(QLabel('Then the closest battle, new at each sector line, within'))
    self.r_gap = spin(0.1, 5, 0.1, r['gap'], ' s')
    row.addWidget(self.r_gap)
    row.addWidget(QLabel('among the top'))
    self.r_top = spin(2, 40, 1, r['top'], '', 0)
    row.addWidget(self.r_top)
    row.addStretch(1)
    left.addLayout(row)
    note = QLabel('Gap = the difference between two cars\' crossing times at that sector line (crossing records in the replay).')
    note.setStyleSheet('color:#9aa3b2; margin-left:24px')
    left.addWidget(note)

    left.addSpacing(8)
    row = QHBoxLayout()
    row.addWidget(QLabel('No passes in the first'))
    self.r_nopass = spin(0, 1800, 10, r['nopass'], ' s', 0)
    self.r_nopass.setSpecialValueText('0 s (off)')
    row.addWidget(self.r_nopass)
    row.addWidget(QLabel('after the green light'))
    row.addStretch(1)
    left.addLayout(row)

    left.addSpacing(8)
    both = QHBoxLayout()
    left.addLayout(both)

    def sliders(title, tip, items, weights):
        col = QVBoxLayout()
        both.addLayout(col, 1)
        head = QLabel(title)
        head.setToolTip(tip)
        col.addWidget(head)
        got = {}
        for k, label in items:
            row = QHBoxLayout()
            lb = QLabel(label)
            lb.setMinimumWidth(130)
            row.addWidget(lb)
            sl = QSlider(Qt.Horizontal)
            sl.setRange(0, 10)
            sl.setValue(int(weights.get(k, 0)))
            val = QLabel(str(sl.value()))
            val.setMinimumWidth(24)
            sl.valueChanged.connect(lambda v, val=val: (val.setText(str(v)), self.save_rules()))
            row.addWidget(sl, 1)
            row.addWidget(val)
            got[k] = sl
            col.addLayout(row)
        col.addStretch(1)
        return got
    self.r_w = sliders('<b>Event weights</b> (0 = never, higher = picked first)', 'Which events go in the reel',
                       [(k, '%s  %s' % (KIND_ICON.get(k, ''), k)) for k, _ in RULE_KINDS], r['weights'])
    self.r_whead = both.itemAt(both.count() - 1).layout().itemAt(0).widget()
    both.addSpacing(24)
    self.r_c = sliders('<b>Camera weights</b> (all 0 = the usual cameras)',
                       'How often each camera is used in the reel: 6 and 2 give three times as many of the first. '
                       'A camera you set on an event yourself is kept.',
                       [(k, CAM_ICON[k]) for k, _ in CAMS], r['cams'])

    left.addSpacing(8)
    row = QHBoxLayout()
    pb = QPushButton('\u2728 Pick the reel')
    pb.setToolTip('Ticks Reel on the events that the rules choose (replaces the current ticks)')
    pb.setStyleSheet('font-weight:bold; padding:6px 16px')
    pb.clicked.connect(self.auto_pick)
    row.addWidget(pb)
    self.r_from = QPushButton('\u25b6 Play from here')
    self.r_from.setToolTip('Click a line below, then this: the picked events play from that one on.\nOr double-click the line. Also works while it plays.')
    self.r_from.setEnabled(False)
    self.r_from.clicked.connect(lambda: self.play_reel('picked', self.auto_at))
    row.addWidget(self.r_from)
    row.addStretch(1)
    left.addLayout(row)
    self.r_out = QPlainTextEdit()
    self.r_out.setReadOnly(True)
    self.r_out.setToolTip('Click a line to choose where to continue, double-click to play from it')
    self.r_out.viewport().setCursor(Qt.PointingHandCursor)
    self.r_out.viewport().installEventFilter(self)
    self.auto_at = None                  # key of the line chosen in the list
    self.r_out.setStyleSheet('font-family: Consolas; font-size: 9pt;')
    left.addWidget(self.r_out, 1)

    right = QVBoxLayout()
    outer.addLayout(right, 1)
    self.r_fhead = QLabel('<b>Focus cars</b> (tick drivers to favour)')
    right.addWidget(self.r_fhead)
    row = QHBoxLayout()
    self.r_mode = QComboBox()
    self.r_mode.addItem('Boost their events \u00d7', 'boost')
    self.r_mode.addItem('Only their events', 'only')
    self.r_mode.setCurrentIndex(max(0, self.r_mode.findData(r['focus_mode'])))
    self.r_mode.currentIndexChanged.connect(self.save_rules)
    row.addWidget(self.r_mode)
    self.r_boost = spin(1, 10, 0.5, r['boost'], '')
    row.addWidget(self.r_boost)
    right.addLayout(row)
    self.r_cars_box = QVBoxLayout()
    holder = QWidget()
    holder.setLayout(self.r_cars_box)
    from PySide6.QtWidgets import QScrollArea
    sa = QScrollArea()
    sa.setWidgetResizable(True)
    sa.setWidget(holder)
    right.addWidget(sa, 1)
    self.r_focus_box = sa
    self.r_cars = {}
    return w


def _fill_rule_cars(self):
    while self.r_cars_box.count():
        it = self.r_cars_box.takeAt(0)
        if it.widget():
            it.widget().deleteLater()
    focus = set(self.rules()['focus'])
    self.r_cars = {}
    ros = self.race['roster']
    for cid in sorted(ros, key=lambda c: ros[c].get('driver', '')):
        nm = ros[cid].get('driver', 'slot %s' % cid)
        cb = QCheckBox(nm)
        cb.setChecked(nm in focus)
        cb.toggled.connect(self.save_rules)
        cb.setToolTip('Tick to favour the events of this driver.')
        self.r_cars[cid] = cb
        self.r_cars_box.addWidget(cb)
    self.r_cars_box.addStretch(1)


def _save_rules(self, *_):
    if not hasattr(self, 'rules_shown') or self.style_loading:
        return
    old = self.rules()
    focus = set(old['focus'])
    if old['lap_len'] != self.r_lap.value() and self.race:
        # the length set here wins over one saved on the event before
        fl = next((e for e in self.events if e['kind'] == 'first lap' and not e.get('copy')), None)
        if fl and (self.loops().get(_key(fl)) or {}).pop('after', None) is not None:
            with open(self.lfile(), 'w', encoding='utf-8') as f:
                json.dump(self.loops(), f, ensure_ascii=False, indent=1)
    for cid, cb in self.r_cars.items():
        (focus.add if cb.isChecked() else focus.discard)(cb.text())
    if focus != set(old['focus']):
        save_settings(rules=dict(load_settings().get('rules') or {}, focus=sorted(focus)))
    now = self.rule_values()
    new = {k: v for k, v in now.items() if v != self.rules_shown.get(k)}
    if not new:
        return
    self.rules_shown = now
    self.change_style(new)


def _rule_values(self):
    """What the controls show, as style values."""
    v = {('highlights', 'length'): self.r_min.value(), ('highlights', 'focus drivers'): self.r_mode.currentData(),
         ('highlights', 'focus boost'): self.r_boost.value(), ('highlights', 'merge overlapping'): self.merge_box.isChecked(),
         ('highlights', 'merge distance'): self.merge_m.value(), ('first lap', 'show'): self.r_first.isChecked(),
         ('first lap', 'length'): self.r_lap.value(), ('first lap', 'start on p1'): self.r_p1.isChecked(),
         ('first lap', 'time on p1'): self.r_p1s.value(), ('first lap', 'battle gap'): self.r_gap.value(),
         ('first lap', 'battle top'): self.r_top.value(), ('pass', 'not in the first'): self.r_nopass.value()}
    v.update({(k, 'weight'): sl.value() for k, sl in self.r_w.items()})
    v.update({('camera mix', CAM_WORD[k]): sl.value() for k, sl in self.r_c.items()})
    return v


def _show_rules(self):
    """Set the controls to the style. What they show is remembered: only a
    control you move yourself is written to the file."""
    r = self.rules()
    self.style_loading = True
    try:
        for c, v in ((self.r_min, r['minutes']), (self.r_lap, r['lap_len']), (self.r_p1s, r['p1_s']), (self.r_gap, r['gap']), (self.r_top, r['top']),
                     (self.r_nopass, r['nopass']), (self.r_boost, r['boost']), (self.merge_m, round(self.film['highlights', 'merge distance']))):
            c.setValue(v)
        for c, v in ((self.r_first, r['first_lap']), (self.r_p1, r['p1']), (self.merge_box, self.film['highlights', 'merge overlapping'])):
            c.setChecked(v)
        self.r_mode.setCurrentIndex(self.r_mode.findData(r['focus_mode']))
        for sl, w in ((self.r_w, r['weights']), (self.r_c, r['cams'])):
            for k, x in sl.items():
                x.setValue(round(w[k]))
        self.rules_shown = self.rule_values()
    finally:
        self.style_loading = False


def _change_style(self, new):
    """Write these settings to the style's file. Standard stays as it is: a
    change to it makes a style of your own."""
    if self.style_bad:
        self.say('not saved: the filming style "%s" has a mistake in it, see the Filming style tab' % self.style_name)
        self.show_rules()
        return
    if self.style_name == filming.STANDARD:
        name = self.styles.free('My style')
        self.styles.save(name, filming.put(filming.write(self.film, name), new))
        self.style_name = name
        save_settings(filming=name)
        self.say('Standard stays as it is: your change is in the new filming style "%s"' % name)
    else:
        self.styles.save(self.style_name, filming.put(self.style_text, new))
    self.film_tab.typed(new)
    self.read_style()
    self.film_tab.refresh()


Main.rule_values, Main.show_rules, Main.change_style = _rule_values, _show_rules, _change_style


def _race_view(self):
    """The race as a rule set or an AI's direction sees it."""
    focus = {cid for cid, cb in self.r_cars.items() if cb.isChecked()}
    hidden = set(self.hidden())
    wrong = {k for k, v in self.verdicts.items() if (v or {}).get('verdict') == 'wrong'}
    out = lambda e: bool({_key(e), _key(dict(e, copy=0))} & (hidden | wrong))       # you hid it or marked it wrong
    return directing.Race(self.race, self.events, self.film, focus, plan=self.plan, clip=self.clip, own_camera=self.own_camera, hidden=out)


def _plan(self, picks, with_shots=True):
    """[(from, to, shots)] of the reel these picks make, as it will play."""
    by = {_key(e): p for e, p in picks}
    items = [x for e, p in picks for x in self.parts(e, p)]
    out = []
    for g in reel.groups(self.race, items, self.film_merge(), self.comment_time()):
        shots = reel.shots(g, self.comment_time(), lambda x, a, b: self.shots(x, self.clip(x, by[_key(x)]), a, b))[0] if with_shots else []
        out.append((g['a'], g['b'], shots))
    return out


def _film_merge(self):
    return self.film['highlights', 'merge distance'] if self.film['highlights', 'merge overlapping'] else None


def _rules_use(self, name, text):
    """Only the settings the chosen rules look at can be changed; the others
    are grey, and say why."""
    no = ' \u2014 not used by the rules "%s"' % name
    w, f = "'weight'" in text or '"weight"' in text, 'r.focus' in text
    for sl in self.r_w.values():
        sl.setEnabled(w)
    self.r_whead.setText('<b>Event weights</b>' + (' (0 = never, higher = picked first)' if w else html.escape(no)))
    for x in (self.r_mode, self.r_boost, self.r_focus_box):
        x.setEnabled(f)
    self.r_fhead.setText('<b>Focus cars</b>' + (' (tick drivers to favour)' if f else html.escape(no)))
    self.r_nopass.setEnabled('not in the first' in text)
    self.r_nopass.setToolTip('' if 'not in the first' in text else 'Not used by the rules "%s"' % name)


Main.rules_use = _rules_use


def _auto_msg(self, s, bad=False):
    """What the rules say, next to their name in Auto highlights."""
    self.r_msg.setText('  '.join(s.split('\n')[:2] if bad else s.split('\n')[:1])[:160])
    self.r_msg.setStyleSheet('color: %s; padding-left: 8px' % ('#ff8f8f' if bad else '#9aa3b2'))


def _shares(self, cuts):
    """How long the reel of these cuts is, and how long each driver is filmed."""
    r, show, total, n = self.race_view(), {}, 0.0, 0
    for a, b, shots in self.plan(cuts):
        total, n = total + b - a, n + 1
        for (t, car, _), end in zip(shots, [x[0] for x in shots[1:]] + [b]):
            show[car] = show.get(car, 0) + end - max(a, t)
    return ['%d clips, %.1f minutes. On screen:' % (n, total / 60)] + [
        '%4.0f s  %s' % (show.get(c, 0), r.name(c)) for c in sorted(r.cars, key=lambda c: -show.get(c, 0))]


def _reel_cuts(self):
    """The reel as a script's cuts, in play order: what it shows now, written out."""
    r, p, out = self.race_view(), self.picks(), []
    ids, words = {_key(e): i for i, e in r._all.items()}, self.all_words()
    for e in self.events:
        k = _key(e)
        if k not in p or k in self.hidden():
            continue
        c, own, cut = self.clip(e), self.loops().get(k), {}
        if e['kind'] == 'moment':
            cut.update(at=e['clock'], title=e['text'])
        else:
            cut.update(event=ids[k], at=e['clock'])
        car = e['car'] if c['film'] is None else c['film']
        if car in r.cars:
            cut['film'] = r.name(car)
        if len(self.parts(e)) > 1 or p[k].get('part'):      # a pit stop in two clips: those follow the filming style
            if p[k].get('part'):
                cut['part'] = p[k]['part']
        else:
            cut.update(camera=directing.CAM_WORD[c['camera']], before=round(c['before'], 1), after=round(c['after'], 1))
        if e.get('late'):
            cut['late'] = True
        w = words.get(k) or {}
        for a, b in (('comment', 'text'), ('comment2', 'alt')):
            if w.get(b):
                cut[a] = w[b]
        out.append(cut)
    return out


Main.auto_msg, Main.shares, Main.reel_cuts = _auto_msg, _shares, _reel_cuts


def _auto_pick(self):
    """Pick the reel: run the rules chosen above."""
    self.dir_tab.run()


def _set_reel(self, cuts, what):
    """The checked cuts become the Reel ticks. Asks before it replaces any."""
    if self.picks() and QMessageBox.question(self, 'Pick the reel',
            'Replace the %d events now ticked for the reel?' % len(self.picks())) != QMessageBox.Yes:
        return False
    d = {}
    for e, p in cuts:
        d[_key(e)] = dict(et=round(e['t'], 2), clock=e['clock'], kind=e['kind'], text=e['text'], **p)
    if os.path.exists(self.pfile()):
        os.replace(self.pfile(), self.pfile()[:-5] + '.before.json')         # the ticks of before, just in case
    with open(self.pfile(), 'w', encoding='utf-8') as f:
        json.dump(d, f, ensure_ascii=False, indent=1)
    self._picks_d = d
    self.auto_at = None
    self.place_moments()
    self.render_auto(self.film['highlights', 'length'] * 60)
    self.fill()
    clips = self.plan(cuts, False)
    self.say('reel by %s: %d events in %d clips, %.0f s' % (what, len(cuts), len(clips), sum(b - a for a, b, _ in clips)))
    return True


def _place_moments(self):
    """The events list with the moments of the direction in use (they are
    saved with the ticks), and the overlay's comments with its lines."""
    more = [p['moment'] for p in self.picks().values() if p.get('moment')]
    self.events = self.with_copies(sorted(self.base_events + more, key=lambda e: e['t']) if more else self.base_events)
    self.overlay.events = self.events
    if self.overlay.race is self.race:
        self.overlay.marked()


def _all_words(self):
    """The overlay's own lines per event: the direction's, yours first."""
    said = {k: dict(text=p['say'], alt=p.get('say2', '')) for k, p in self.picks().items() if p.get('say')}
    return dict(said, **self.words())


Main.race_view, Main.plan, Main.film_merge, Main.set_reel, Main.place_moments, Main.all_words = _race_view, _plan, _film_merge, _set_reel, _place_moments, _all_words


def _render_auto(self, limit=None):
    """The reel (Reel ticks) as a list, one line per clip, in play order."""
    p = self.picks()
    rows = []
    clips = self.reel_groups([e for e in self.events if _key(e) in p])
    for g in clips:
        for k, e in enumerate(g['ev']):
            rows.append((e, 0 if k else g['b'] - g['a'], p[_key(e)].get('auto')))
    used = sum(r[1] for r in rows)
    out = ['%d clips%s, %.0f s%s' % (len(clips), ' with %d events' % len(rows) if len(rows) > len(clips) else '', used, (' of %.0f s' % limit) if limit else ''),
           '%-8s %7s  %-10s %-6s %-18s %s' % ('Time', 'Length', 'Type', 'Score', 'Camera', 'Event   (score = type weight, x boost for focus cars; first lap always goes in first; * = camera you set)')]
    self.r_lines = {}
    green = next((e['t'] for e in self.events if e['kind'] == 'start'), 0.0)
    for e, ln, score in rows:
        self.r_lines.setdefault(_key(e), len(out))
        mine = self.own_camera(e)
        out.append('%-8s %s  %-10s %-6s %-18s %s' % (raceread.clock(e['at'] - green) if 'at' in e else e['clock'], '%5.1f s' % ln if ln else ' merged', e['kind'],
                   'always' if e['kind'] == 'first lap' else ('' if score is None else '%g' % score),
                   CAM_ICON[e.get('part_cam') or self.clip(e)['camera']].split('  ')[1] + (' *' if mine else ''),
                   ('rejoins: ' if e.get('part') == 'out' else '') + self.event_text(e)))
    self.r_out.setPlainText('\n'.join(out))
    self.r_out.setLineWrapMode(QPlainTextEdit.NoWrap)
    self.mark_auto_line(self.loop['e'] if self.loop and self.loop.get('reel') else None)


Main.render_auto = _render_auto


def _mark_auto_line(self, e):
    """In the Auto highlights list: the clip that plays in yellow, the line
    chosen to continue from in blue."""
    from PySide6.QtGui import QTextCursor, QTextFormat
    from PySide6.QtWidgets import QTextEdit
    lines, out = getattr(self, 'r_lines', None) or {}, []
    for key, back, text in ((self.auto_at, '#2f6fed', '#ffffff'), (_key(e) if e else None, '#f6c343', '#111111')):
        if key not in lines:
            continue
        sel = QTextEdit.ExtraSelection()
        sel.format.setBackground(QColor(back))
        sel.format.setForeground(QColor(text))
        sel.format.setProperty(QTextFormat.FullWidthSelection, True)
        sel.cursor = QTextCursor(self.r_out.document().findBlockByNumber(lines[key]))
        out.append(sel)
    self.r_out.setExtraSelections(out)
    self.r_from.setEnabled(self.auto_at in lines)
    if e and _key(e) in lines:
        self.r_out.setTextCursor(out[-1].cursor)
        self.r_out.centerCursor()


def _auto_click(self, pos, play):
    """A click on a line of the Auto highlights list."""
    n = self.r_out.cursorForPosition(pos).blockNumber()
    key = next((k for k, v in (getattr(self, 'r_lines', None) or {}).items() if v == n), None)
    if key is None:
        return
    if play:
        self.play_reel('picked', key)
        return
    self.auto_at = key
    L = self.loop
    bar = self.r_out.verticalScrollBar().value()
    self.mark_auto_line(L['e'] if L and L.get('reel') else None)
    self.r_out.verticalScrollBar().setValue(bar)


def _event_filter(self, obj, ev):
    r = getattr(self, 'r_out', None)
    if r is not None and obj is r.viewport() and ev.type() in (QEvent.MouseButtonRelease, QEvent.MouseButtonDblClick) and ev.button() == Qt.LeftButton:
        double = ev.type() == QEvent.MouseButtonDblClick
        now = time.monotonic()
        if double or now - getattr(self, '_dbl', 0) > 0.6:       # not the release that ends a double click
            pos = ev.position().toPoint()
            QTimer.singleShot(0, lambda: self.auto_click(pos, double))
        if double:
            self._dbl = now
    return QMainWindow.eventFilter(self, obj, ev)


Main.auto_click, Main.eventFilter = _auto_click, _event_filter
Main.mark_auto_line = _mark_auto_line
Main.rules, Main.make_first_lap, Main.first_lap_shots = _rules, _make_first_lap, _first_lap_shots
Main.build_rules_tab, Main.fill_rule_cars, Main.save_rules, Main.auto_pick = _build_rules_tab, _fill_rule_cars, _save_rules, _auto_pick


def main():
    try:                                     # its own taskbar button, not Python's
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID('SKR.Studio')
    except (AttributeError, OSError):
        pass
    app = QApplication(sys.argv)
    app.setWindowIcon(QIcon(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'skr.ico')))
    app.setStyle(tips.Quick(app.style().objectName()))
    app.setStyleSheet(STYLE)
    w = Main()
    w.show()
    if len(sys.argv) > 1:
        w.open(sys.argv[1])
    sys.exit(app.exec())


if __name__ == '__main__':
    main()
