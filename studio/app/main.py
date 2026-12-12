"""SKR Studio: the new exe's window (Qt). Early shell: open a replay, see
what the checked records give. Run: python app/main.py [replay.Vcr]"""
import html
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), 'core'))
# Where settings and race data live: next to the exe when built, else the project folder.
DATA = (os.path.dirname(sys.executable) if getattr(sys, 'frozen', False) else os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtCore import Qt, QThread, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPen, QBrush, QPainterPath
from PySide6.QtCore import QPointF
from PySide6.QtWidgets import (QApplication, QSlider, QCheckBox, QLineEdit, QToolButton, QMenu, QDoubleSpinBox, QInputDialog, QComboBox, QFileDialog, QHBoxLayout, QHeaderView,
                               QLabel, QMainWindow, QPlainTextEdit, QPushButton, QTableWidget,
                               QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget, QMessageBox)

import findrf2
import offtrack
import raceread
import rf2
sys.path.insert(0, HERE)
import overlay_tab                     # before QApplication: Qt's web view needs that

VERSION = '2026.12.12.7'
CORNERS = os.path.join(DATA, 'corners.json')
CAMFILE = os.path.join(DATA, 'cameras.json')
SETTINGS = os.path.join(DATA, 'settings.json')
LOOP_BEFORE, LOOP_AFTER = 5.0, 5.0     # s around the event
CHECKS = os.path.join(DATA, 'checks')

STYLE = """
QWidget { background: #1b1e24; color: #e6e8ec; font-family: 'Segoe UI'; font-size: 10pt; }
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

COLS = [('', 40), ('Reel', 44), ('Race time', 72), ('Lap', 38), ('What', 82), ('Event', 400), ('Checked', 74),
        ('Your verdict', 90), ('', 176), ('Raw record', 120), ('ET', 62)]
C = {n: i for i, (n, _) in enumerate(COLS)}
C['Loop'] = 0
C['Pick'] = 1
C['buttons'] = 8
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

KIND_ICON = {'first lap': '\U0001F3C1', 'lights': '\U0001F6A6', 'start': '\U0001F3C1', 'pass': '\u21C5', 'contact': '\U0001F4A5',
             'wall': '\U0001F9F1', 'wheel off': '\u2699', 'wheel back': '\u21BA', 'pit stop': '\U0001F527', 'off track': '\U0001F33F'}

KIND_COLOR = {'off track': '#f6c343', 'contact': '#ff9f43', 'wall': '#ee5253', 'wheel off': '#ff4757', 'wheel back': '#7bed9f',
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
            race = raceread.read(self.path, progress=lambda n: self.note.emit('read %d MB' % (n >> 20)))
            findrf2.find(self.path, self.search.emit)    # here, not in the window: the last resort is slow
            race['tmap'] = raceread.track_map(race)
            race['off'] = offtrack.find(race, race['tmap'])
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
        root = QWidget()
        lay = QVBoxLayout(root)
        top = QHBoxLayout()
        self.open_btn = QPushButton('Open replay…')
        self.open_btn.clicked.connect(self.pick)
        self.title = QLabel('No race open')
        self.title.setFont(QFont('Segoe UI', 13, QFont.Bold))
        self.unproven = QCheckBox('Show not-yet-watched (rear wheels, off track)')
        self.unproven.setChecked(True)
        self.unproven.toggled.connect(self.fill)
        top.addWidget(self.open_btn)
        top.addSpacing(12)
        top.addWidget(self.title, 1)
        top.addWidget(self.unproven)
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
        flt.addWidget(self.count)
        lay.addLayout(flt)
        chips.addStretch(1)
        lay.addLayout(chips)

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
        saved = load_settings().get('columns6') or []
        for i, w in enumerate(widths):
            self.table.setColumnWidth(i, saved[i] if i < len(saved) and saved[i] > 10 else w)
        h.setSectionResizeMode(C['Event'], QHeaderView.Stretch)   # takes the spare width: no sideways scroll
        for col in (C['Loop'], C['Pick'], C['buttons']):
            h.setSectionResizeMode(col, QHeaderView.Fixed)        # buttons: fixed, never cut off
            self.table.setColumnWidth(col, COLS[col][1])
        self.table.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.table.setWordWrap(False)
        h.sectionResized.connect(self.columns_changed)
        self.tabs.addTab(self.table, 'Events')
        self.frame = FocusFrame(self.table.viewport())
        self.table.verticalScrollBar().valueChanged.connect(self.place_frame)
        h.sectionResized.connect(self.place_frame)
        self.tabs.addTab(self.build_cameras_tab(), 'Cameras')
        self.tabs.addTab(self.build_corners_tab(), 'Corners')
        self.tabs.addTab(self.build_rules_tab(), 'Auto highlights')
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.overlay = overlay_tab.OverlayTab(DATA, load_settings, save_settings, self.say)
        self.tabs.addTab(self.overlay, 'Overlay')
        self.tabs.addTab(self.log, 'Log')
        lay.addWidget(self.tabs, 1)
        bar = QHBoxLayout()
        self.rf2 = QLabel('rF2: …')
        self.play_btn = QPushButton('Play')
        self.play_btn.clicked.connect(lambda: self.send(rf2.play))
        self.pause_btn = QPushButton('Pause')
        self.pause_btn.clicked.connect(self.stop_loop)
        self.loop = None                  # dict(a, b, e, shots, stage) while looping
        bar.addWidget(self.rf2, 1)
        for label, mode, tip in (('\u25b6 Play picked', 'picked', 'Play the events ticked in the Reel column, top to bottom'),
                                 ('\u25b6 Play all', 'all', 'Play every event in the list as it is filtered, top to bottom'),
                                 ('\u25b6 Play all from selected', 'from', 'Play the list from the selected event down')):
            b = QPushButton(label)
            b.setToolTip(tip)
            b.clicked.connect(lambda _=False, m=mode: self.play_reel(m))
            bar.addWidget(b)
            if mode != 'picked':
                self.list_play_btns = getattr(self, 'list_play_btns', []) + [b]
        self.tabs.currentChanged.connect(lambda i: [b.setVisible(self.tabs.tabText(i) not in ('Auto highlights', 'Overlay'))
                                                    for b in self.list_play_btns])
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
        self.say('SKR Studio %s. Only checked records are read; see core/raceread.py.' % VERSION)

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        if hasattr(self, 'frame'):
            QTimer.singleShot(0, self.place_frame)

    def say(self, s):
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
        self.events = self.with_copies(ev)
        self.render_auto(self.rules()['minutes'] * 60)
        self.overlay.set_race(race, self.events, self.tmap, lambda e: (self.verdicts.get(_key(e)) or {}).get('verdict'))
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
        self.count.setText('%d of %d events  ·  %d in the reel' % (len(rows), len(self.events), len(self.picks())))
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
        if self.loop:
            self.mark_loop(self.loop['e'])
        QTimer.singleShot(0, self.place_frame)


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
    self.events = self.with_copies(self.base_events)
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
    self.events = self.with_copies(self.base_events)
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


def _clip(self, e):
    v = self.loops().get(_key(e)) or {}
    return dict(before=v.get('before', LOOP_BEFORE), after=v.get('after', e.get('dur', LOOP_AFTER)),
                camera=v.get('camera', 'behind' if e['kind'] == 'contact' else 'outside'))


def _loop_times(self, e):
    c = self.clip(e)
    return c['before'], c['after']


def _shots(self, e, clip):
    """[(from time, car slot, rF2 camera type)] for this event's clip."""
    a = e['t'] - clip['before']
    car = e['car']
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
    if cam in ('behind', 'pass_behind') and e.get('hitter') is not None:
        # a rear-end contact: the car behind is the one that hit (its front
        # on the other's rear, from the contact record itself)
        return [(a, e['hitter'], fwd(e['hitter']))]
    if cam == 'behind' and e['kind'] == 'contact' and car is not None and e['other'] is not None:
        # the two cars in the contact: whichever is further back in rF2's running order
        order = _order_at(self.race, e['t'])
        if car in order and e['other'] in order:
            b = car if order.index(car) > order.index(e['other']) else e['other']
            return [(a, b, fwd(b))]
    if cam in ('behind', 'pass_behind') and car is not None:
        b = raceread.behind(self.race, car, a)
        if b is not None:
            return [(a, b, fwd(b))]
        self.say('no car behind %s at %.1f s: outside camera instead' % (car, a))
    return [(a, car, self.view_for('outside', car))]


def _options_row(self, i, e):
    """The options line under the clicked event: clip in/out and camera."""
    self.table.setSpan(i, 0, 1, self.table.columnCount())
    self.table.setRowHeight(i, 44)
    clip = self.clip(e)
    w = QWidget()
    w.setStyleSheet('QWidget { background: #262b34; } QLabel { color: #9aa3b2; }')
    hl = QHBoxLayout(w)
    hl.setContentsMargins(24, 4, 12, 4)
    hl.setSpacing(8)
    spins = {}
    for n in ('before', 'after'):
        hl.addWidget(QLabel('Start' if n == 'before' else 'End'))
        sp = QDoubleSpinBox()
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
    hl.addStretch(1)

    def save(*_):
        d = self.loops()
        d[_key(e)] = dict(before=spins['before'].value(), after=spins['after'].value(),
                          camera=cb.currentData(), clock=e['clock'], kind=e['kind'], text=e['text'])
        with open(self.lfile(), 'w', encoding='utf-8') as f:
            json.dump(d, f, ensure_ascii=False, indent=1)
        c = self.clip(e)
        if self.loop and self.loop['e'] is e:
            self.loop.update(a=e['t'] - c['before'], b=e['t'] + c['after'], shots=self.shots(e, c), stage=-1)
        self.say('clip %s %s: %.1f s before, %.1f s after, camera %s (saved)' % (
            e['clock'], e['kind'], c['before'], c['after'], c['camera']))
    for sp in spins.values():
        sp.valueChanged.connect(save)
    cb.buttonClicked.connect(save)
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
        d[k] = dict(et=round(e['t'], 2), clock=e['clock'], kind=e['kind'], text=e['text'])
    else:
        d.pop(k, None)
    with open(self.pfile(), 'w', encoding='utf-8') as f:
        json.dump(d, f, ensure_ascii=False, indent=1)
    n = len([r for r in self.row_ev if r is not None])
    self.count.setText('%d of %d events  ·  %d in the reel' % (n, len(self.events), len(d)))


Main.pfile, Main.picks, Main.pick_event = _pfile, _picks, _pick_event


def _columns_changed(self, *_):
    save_settings(columns6=[self.table.columnWidth(i) for i in range(self.table.columnCount())])


Main.columns_changed = _columns_changed
Main.options_row, Main.toggle_options, Main.mark_loop = _options_row, _toggle_options, _mark_loop
Main.clip, Main.shots = _clip, _shots


Main.lfile, Main.loops, Main.loop_times = _lfile, _loops, _loop_times


def _play_reel(self, mode):
    if not self.race:
        return
    listed = [r for r in self.row_ev if r is not None]
    if mode == 'picked':
        p = self.picks()
        reel = [e for e in self.events if _key(e) in p and _key(e) not in self.hidden()]
    elif mode == 'from':
        row = self.table.currentRow()
        e0 = self.row_ev[row] if 0 <= row < len(self.row_ev) else None
        if e0 is None and row > 0:
            e0 = self.row_ev[row - 1]
        if e0 is None:
            self.say('play from selected: click an event first')
            return
        reel = listed[listed.index(e0):]
    else:
        reel = listed
    if not reel:
        self.say('nothing to play (%s)' % mode)
        return
    self.reel = dict(events=reel, i=0, mode=mode)
    self.say('reel %s: %d events, %s to %s' % (mode, len(reel), reel[0]['clock'], reel[-1]['clock']))
    self.reel_start(0, cue=True)


def _reel_start(self, i, cue=False):
    R = self.reel
    R['i'] = i
    e = R['events'][i]
    c = self.clip(e)
    a, b = e['t'] - c['before'], e['t'] + c['after']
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
    self.loop = dict(a=a, b=b, e=e, shots=self.shots(e, c), stage=-1, reel=True)
    if cue:
        self.send(rf2.play)
        self.loop_hold = time.monotonic() + 1.5
    self.mark_loop(e)
    self.reel_lbl.setText('REEL %d/%d' % (i + 1, len(R['events'])))
    self.mark_auto_line(e)
    self.say('reel %d/%d: %s %s %s' % (i + 1, len(R['events']), e['clock'], e['kind'], e['text']))


Main.play_reel, Main.reel_start = _play_reel, _reel_start


def _start_loop(self, e):
    self.reel = None
    self.reel_lbl.setText('')
    c = self.clip(e)
    a, b = e['t'] - c['before'], e['t'] + c['after']
    self.loop = dict(a=a, b=b, e=e, shots=self.shots(e, c), stage=-1)
    self.send(rf2.play)
    self.loop_hold = time.monotonic() + 1.5
    self.mark_loop(e)
    self.say('looping %s %s: %.1f -> %.1f s, camera %s' % (e['clock'], e['kind'], a, b, c['camera']))


def _stop_loop(self):
    if self.loop:
        self.say('loop stopped')
    self.loop = None
    self.reel = None
    self.reel_lbl.setText('')
    self.mark_loop(None)
    self.mark_auto_line(None)
    self.send(rf2.pause)


def _loop_tick(self, st):
    L = self.loop
    if not L or not st.get('live'):
        return
    if time.monotonic() < getattr(self, 'loop_hold', 0):
        return                       # rF2's clock still catching up after a jump
    pos = st['pos']
    if L.get('reel') and pos >= L['b']:
        R = self.reel
        if R and R['i'] + 1 < len(R['events']):
            self.reel_start(R['i'] + 1)
        else:
            self.say('reel finished')
            self.stop_loop()
        return
    if pos >= L['b'] or pos < L['a'] - 2.0:
        self.send(lambda: rf2.seek(L['a']))
        L['stage'] = -1
        self.loop_hold = time.monotonic() + 1.5
        return
    # the camera for this moment of the clip
    stage = max(i for i, sh in enumerate(L['shots']) if i == 0 or pos >= sh[0])
    if stage != L['stage']:
        _, slot, cam = L['shots'][stage]
        def go(slot=slot, cam=cam):
            if slot is not None:
                rf2.focus(slot)
            rf2.view(cam)
        self.send(go)
        L['stage'] = stage
        name = self.race['roster'].get(slot, {}).get('driver', slot)
        self.say('camera: %s on %s' % (cam, name))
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
    self.use_corners.toggled.connect(lambda on: (save_settings(use_corners=on), self.fill()))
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


def _turn_map(self, deg):
    if self.race:
        self.track_view.rot = (self.track_view.rot + deg) % 360
        self.save_map_view()


def _flip_map(self):
    if self.race:
        self.track_view.mirror = not self.track_view.mirror
        self.save_map_view()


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
RULE_KINDS = [('pass', 5), ('contact', 8), ('wall', 4), ('wheel off', 3), ('pit stop', 1), ('off track', 0)]
RULES_DEFAULT = dict(minutes=3.0, first_lap=True, gap=1.0, top=10,
                     weights={k: w for k, w in RULE_KINDS}, nopass=0.0, focus=[], focus_mode='boost', boost=3.0)


def _rules(self):
    r = dict(RULES_DEFAULT)
    r.update(load_settings().get('rules') or {})
    r['weights'] = dict(RULES_DEFAULT['weights'], **(r.get('weights') or {}))
    return r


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
                text='Complete first lap: %s leads, camera on the closest battles at each sector line' % name,
                raw='lights frame 6 at %.2f; %s S/F crossing at %.2f' % (g, name, end), proven=True)


def _first_lap_shots(self, e, a, cam):
    """Leader first; at each sector line the leader crosses, the chasing car
    of the smallest gap among the top N (gap = difference of the two cars'
    crossing times at that line, from the crossing records), if within the
    gap limit. Otherwise the leader."""
    r = self.rules()
    race, lead = self.race, e['car']
    view = (lambda s: self.view_for('forward', s)) if cam == 'onboard' else \
           (lambda s: 'swing') if cam == 'swing' else (lambda s: self.view_for('outside', s))
    shots = [(a, lead, view(lead))]
    end = e['t'] + e['dur']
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
        best = None
        for i in range(1, len(order)):
            p, q = order[i - 1], order[i]
            if p in times and q in times:
                gap = times[q] - times[p]
                if 0 <= gap <= r['gap'] and (best is None or gap < best[0]):
                    best = (gap, q)
        slot = best[1] if best else lead
        if slot != shots[-1][1]:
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
    row.addWidget(QLabel('<b>Length of the highlights</b>'))
    self.r_min = spin(0.5, 60, 0.5, r['minutes'], ' min')
    row.addWidget(self.r_min)
    row.addStretch(1)
    left.addLayout(row)

    left.addSpacing(8)
    self.r_first = QCheckBox('Show the complete first lap (green light to the leader crossing the line)')
    self.r_first.setChecked(r['first_lap'])
    self.r_first.toggled.connect(self.save_rules)
    left.addWidget(self.r_first)
    row = QHBoxLayout()
    row.addSpacing(24)
    row.addWidget(QLabel('Camera on the leader; at each sector line switch to the closest battle within'))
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
    left.addWidget(QLabel('<b>Weights</b> (0 = never use this type; higher = picked first)'))
    self.r_w = {}
    for k, _ in RULE_KINDS:
        row = QHBoxLayout()
        lb = QLabel('%s  %s' % (KIND_ICON.get(k, ''), k))
        lb.setMinimumWidth(130)
        row.addWidget(lb)
        sl = QSlider(Qt.Horizontal)
        sl.setRange(0, 10)
        sl.setValue(int(r['weights'].get(k, 0)))
        val = QLabel(str(sl.value()))
        val.setMinimumWidth(24)
        sl.valueChanged.connect(lambda v, val=val: (val.setText(str(v)), self.save_rules()))
        row.addWidget(sl, 1)
        row.addWidget(val)
        self.r_w[k] = sl
        left.addLayout(row)

    left.addSpacing(8)
    row = QHBoxLayout()
    pb = QPushButton('\u2728 Pick the reel')
    pb.setToolTip('Ticks Reel on the events the rules choose (replaces the current ticks)')
    pb.setStyleSheet('font-weight:bold; padding:6px 16px')
    pb.clicked.connect(self.auto_pick)
    row.addWidget(pb)
    row.addStretch(1)
    left.addLayout(row)
    self.r_out = QPlainTextEdit()
    self.r_out.setReadOnly(True)
    self.r_out.setStyleSheet('font-family: Consolas; font-size: 9pt;')
    left.addWidget(self.r_out, 1)

    right = QVBoxLayout()
    outer.addLayout(right, 1)
    right.addWidget(QLabel('<b>Focus cars</b> (tick drivers to favour)'))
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
        self.r_cars[cid] = cb
        self.r_cars_box.addWidget(cb)
    self.r_cars_box.addStretch(1)


def _save_rules(self, *_):
    if not hasattr(self, 'r_cars'):
        return
    old = self.rules()
    focus = set(old['focus'])
    for cid, cb in self.r_cars.items():
        (focus.add if cb.isChecked() else focus.discard)(cb.text())
    save_settings(rules=dict(minutes=self.r_min.value(), first_lap=self.r_first.isChecked(),
                             gap=self.r_gap.value(), top=int(self.r_top.value()),
                             weights={k: sl.value() for k, sl in self.r_w.items()},
                             nopass=self.r_nopass.value(),
                             focus=sorted(focus), focus_mode=self.r_mode.currentData(),
                             boost=self.r_boost.value()))


def _auto_pick(self):
    if not self.race:
        return
    r = self.rules()
    focus = {cid for cid, cb in self.r_cars.items() if cb.isChecked()}
    hidden = self.hidden()
    limit = r['minutes'] * 60
    chosen, used, lines = [], 0.0, []
    fl = next((e for e in self.events if e['kind'] == 'first lap' and not e.get('copy')), None)
    span = None
    if r['first_lap'] and fl:
        c = self.clip(fl)
        span = (fl['t'] - c['before'], fl['t'] + c['after'])
        chosen.append((fl, span, None))
        used += span[1] - span[0]
    green = next((e['t'] for e in self.events if e['kind'] == 'start'), None)
    cands = []
    for e in self.events:
        w = r['weights'].get(e['kind'], 0)
        base = _key(dict(e, copy=0))
        if w <= 0 or _key(e) in hidden or base in hidden:
            continue
        if any((self.verdicts.get(k) or {}).get('verdict') == 'wrong' for k in (_key(e), base)):
            continue                       # you marked it wrong (or the original of this copy)
        if e['kind'] == 'pass' and r['nopass'] and green is not None and e['t'] < green + r['nopass']:
            continue                       # passes switched off for this long after the green
        mine = bool(focus & {e['car'], e['other']})
        if focus and r['focus_mode'] == 'only' and not mine:
            continue
        score = w * (r['boost'] if (focus and mine and r['focus_mode'] == 'boost') else 1)
        c = self.clip(e)
        iv = (e['t'] - c['before'], e['t'] + c['after'])
        if span and iv[0] < span[1] and iv[1] > span[0]:
            continue                       # inside the first lap clip already
        cands.append((-score, e['t'] + 0.001 * e.get('copy', 0), e, iv, score))
    cands.sort(key=lambda x: (x[0], x[1]))
    for _, _, e, iv, score in cands:
        ln = iv[1] - iv[0]
        if used + ln > limit:
            continue
        base = _key(dict(e, copy=0))
        if any(iv[0] < b - min(ln, b - a) / 2 and iv[1] > a + min(ln, b - a) / 2
               for x, (a, b), _ in chosen if _key(dict(x, copy=0)) != base):
            # overlaps another chosen clip by more than half (a copy may repeat its own original)
            continue                       # overlaps a chosen clip by more than half
        chosen.append((e, iv, score))
        used += ln
    if self.picks() and QMessageBox.question(self, 'Pick the reel',
            'Replace the %d events now ticked for the reel?' % len(self.picks())) != QMessageBox.Yes:
        return
    d = {}
    for e, iv, score in chosen:
        d[_key(e)] = dict(et=round(e['t'], 2), clock=e['clock'], kind=e['kind'], text=e['text'], auto=score)
    with open(self.pfile(), 'w', encoding='utf-8') as f:
        json.dump(d, f, ensure_ascii=False, indent=1)
    self._picks_d = d
    self.render_auto(limit)
    self.say('reel picked by the rules: %d clips, %.0f s' % (len(chosen), used))
    self.fill()


def _render_auto(self, limit=None):
    """The reel (Reel ticks) as a list, one line per clip, in play order."""
    p = self.picks()
    rows = []
    for e in self.events:
        if _key(e) in p:
            c = self.clip(e)
            rows.append((e, c['before'] + c['after'], p[_key(e)].get('auto')))
    used = sum(r[1] for r in rows)
    out = ['%d clips, %.0f s%s' % (len(rows), used, (' of %.0f s' % limit) if limit else ''),
           '%-8s %7s  %-10s %-6s %s' % ('Time', 'Length', 'Type', 'Score', 'Event   (score = type weight, x boost for focus cars; first lap always goes in first)')]
    self.r_lines = {}
    for e, ln, score in rows:
        self.r_lines[_key(e)] = len(out)
        out.append('%-8s %5.1f s  %-10s %-6s %s' % (e['clock'], ln, e['kind'],
                   'always' if e['kind'] == 'first lap' else ('' if score is None else '%g' % score), self.event_text(e)))
    self.r_out.setPlainText('\n'.join(out))
    self.r_out.setLineWrapMode(QPlainTextEdit.NoWrap)


Main.render_auto = _render_auto


def _mark_auto_line(self, e):
    """Highlight the playing clip's line in the Auto highlights list."""
    from PySide6.QtGui import QTextCursor, QTextFormat
    from PySide6.QtWidgets import QTextEdit
    n = (getattr(self, 'r_lines', None) or {}).get(_key(e)) if e else None
    if n is None:
        self.r_out.setExtraSelections([])
        return
    cur = QTextCursor(self.r_out.document().findBlockByNumber(n))
    sel = QTextEdit.ExtraSelection()
    sel.format.setBackground(QColor('#f6c343'))
    sel.format.setForeground(QColor('#111111'))
    sel.format.setProperty(QTextFormat.FullWidthSelection, True)
    sel.cursor = cur
    self.r_out.setExtraSelections([sel])
    self.r_out.setTextCursor(cur)
    self.r_out.centerCursor()


Main.mark_auto_line = _mark_auto_line
Main.rules, Main.make_first_lap, Main.first_lap_shots = _rules, _make_first_lap, _first_lap_shots
Main.build_rules_tab, Main.fill_rule_cars, Main.save_rules, Main.auto_pick = _build_rules_tab, _fill_rule_cars, _save_rules, _auto_pick


def main():
    app = QApplication(sys.argv)
    app.setStyleSheet(STYLE)
    w = Main()
    w.show()
    if len(sys.argv) > 1:
        w.open(sys.argv[1])
    sys.exit(app.exec())


if __name__ == '__main__':
    main()
