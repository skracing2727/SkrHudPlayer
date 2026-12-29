"""SKR Studio: the new exe's window (Qt). Early shell: open a replay, see
what the checked records give. Run: python app/main.py [replay.Vcr]"""
import html
import ctypes
import json
import os
import re
import shutil
import sys
import threading
import time
import urllib.error

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), 'core'))
# Where settings and race data live: next to the exe when built, else the project folder.
DATA = (os.path.dirname(sys.executable) if getattr(sys, 'frozen', False) else os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

try:
    import psutil
except ImportError:              # then the title bar only has the name
    psutil = None
from PySide6.QtCore import QEvent, QSize, Qt, QThread, QTimer, Signal
from PySide6.QtGui import QColor, QCursor, QFont, QPainter, QPen, QBrush, QPainterPath, QIcon, QKeyEvent, QKeySequence, QShortcut, QTextCursor
from PySide6.QtCore import QPointF
from PySide6.QtWidgets import (QApplication, QProgressBar, QSlider, QSplitter, QCheckBox, QLineEdit, QToolButton, QMenu, QDoubleSpinBox, QInputDialog, QComboBox, QHBoxLayout, QHeaderView,
                               QLabel, QMainWindow, QPlainTextEdit, QPushButton, QSpinBox, QTableWidget,
                               QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget, QMessageBox, QStyle, QStyledItemDelegate, QStyleOptionViewItem, QAbstractSpinBox, QSizePolicy, QTextEdit,
                               QAbstractButton, QAbstractItemView)

import comments
import crewchief
import replayfiles
import directing
import drivers
import findrf2
import offtrack
import racecache
import radar
import raceread
import reel
import rf2
import filming
import tvcuts
import update
sys.path.insert(0, HERE)
import direction_tab
import filming_tab
import script_tab
import skr2
import recinfo
import tips
import remote
import replays_tab
import quali_tab
import recording
import passinfo
import eventrules
import overlay_tab                     # before QApplication: Qt's web view needs that
import telemetry_tab

VERSION = '2026.12.29.3'
DISCORD = 'https://discord.gg/Q69mSPDjBm'      # never expires; do not delete this invite in Discord: it is in every exe
CORNERS = os.path.join(DATA, 'corners.json')
CAMFILE = os.path.join(DATA, 'cameras.json')
SETTINGS = os.path.join(DATA, 'settings.json')
CHECKS = os.path.join(DATA, 'checks')

STYLE = """
QWidget { background: #1b1e24; color: #e6e8ec; font-family: 'Segoe UI'; font-size: 10pt; }
QProgressBar { background: #16181d; border: 1px solid #2f6f86; border-radius: 6px; color: #ffffff; text-align: center; font-size: 11pt; font-weight: 600; }
QProgressBar::chunk { background: #2868d8; border-radius: 5px; }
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

# The events table has no buttons in it: a play mark, a tick and four small marks are plain cells,
# and a click is sorted out by its column (cell_clicked). 736 lines of real buttons took 3 s to build.
COLS = [('Loop', 36), ('Reel', 44), ('Race time', 72), ('Lap', 38), ('What', 82), ('Event', 400), ('Card', 420), ('Checked', 74),
        ('Your verdict', 90), ('Right', 30), ('Wrong', 30), ('Hide', 44), ('Copy', 30), ('Raw record', 120), ('ET', 62)]
NO_CLICK = (None, 0.0, None, False)
MARKS = ('Loop', 'Right', 'Wrong', 'Hide', 'Copy')       # narrow columns of one mark: no title, fixed width
C = {n: i for i, (n, _) in enumerate(COLS)}
SEEN_FROM_BEHIND = 80       # m: further ahead, a car is too small in the view from the car behind
C['Pick'] = C['Reel']
C['buttons'] = C['Right']
# Camera choices per event (saved with its clip).
CAMS = [('outside', 'Outside (TV cameras)'),
        ('onboard', 'On board the car, looking forward'),
        ('swing', 'Swing arm (chase camera on the car)'),
        ('behind', 'From the car behind, looking forward'),
        ('pass_behind', 'Always the car behind (switches at the pass)')]
CAM_ICON = {'outside': '\U0001F4FA  Outside', 'onboard': '\U0001F3CE  On board', 'swing': '\U0001F3A5  Swing arm',
            'behind': '\u2B06  Car behind', 'pass_behind': '\u21C5  Always car behind'}
ROW_H, SHOT_H = 84, 30      # px: the options line of an event, and each camera of its own list
KINDS = ['lights', 'start', 'first lap', 'pass', 'side by side', 'contact', 'wall', 'wheel off', 'wheel back', 'wing off', 'pit stop', 'close rejoin', 'pit swap', 'driver change', 'off track', 'spin', 'slide', 'slow down', 'retired', 'rejoined', 'finish']

PLAY_TIP = ('Play this event in rF2, again and again. Its options open too.', 'Playing: click to stop', 'Going there in rF2: click to cancel')
GREY = '#5c6370'

KIND_ICON = {'moment': '\U0001F3AC', 'first lap': '\U0001F3C1', 'lights': '\U0001F6A6', 'start': '\U0001F3C1', 'pass': '\u21C5', 'side by side': '\u21C9', 'contact': '\U0001F4A5',
             'wall': '\U0001F9F1', 'wheel off': '\u2699', 'wheel back': '\u21BA', 'wing off': '\u2708', 'pit stop': '\U0001F527', 'driver change': '\U0001F501', 'off track': '\U0001F33F', 'spin': '\U0001F300', 'slide': '\u3030', 'close rejoin': '\u2934', 'pit swap': '\u21C4', 'retired': '\u26D4', 'rejoined': '\u267B', 'finish': '\U0001F3C1'}

KIND_COLOR = {'moment': '#ffffff', 'slow down': '#a29bfe', 'retired': '#ff4757', 'rejoined': '#7bed9f', 'spin': '#ff8c42', 'slide': '#e0b050', 'close rejoin': '#48dbfb', 'pit swap': '#48dbfb', 'off track': '#f6c343', 'contact': '#ff9f43', 'wall': '#ee5253', 'wheel off': '#ff4757', 'wheel back': '#7bed9f', 'wing off': '#ff4757',
              'pit stop': '#48dbfb', 'driver change': '#ffd166', 'pass': '#a29bfe', 'side by side': '#c3b8ff', 'start': '#2ed573', 'lights': '#ff6b6b', 'finish': '#ffffff'}


SPOILED, _SPOILED = [], set()       # saved files that could not be read: said once, in the window


def read_json(path, empty):
    """What a saved file holds, or empty when there is none. A file that is there but cannot
    be read is kept beside it as '.corrupt', so the next save does not wipe it for good."""
    try:
        with open(path, encoding='utf-8') as f:
            return json.load(f)
    except OSError:
        return empty
    except Exception:
        keep_spoiled(path)
        return empty


def keep_spoiled(path):
    """A saved file that cannot be used, or not all of it: a copy stays beside it, and the user is told once."""
    if path not in _SPOILED:
        _SPOILED.add(path)
        try:
            shutil.copyfile(path, path + '.corrupt')
            SPOILED.append(path)
        except OSError:
            pass


def write_json(path, d, **kw):
    """Saves to a file beside it and then puts that in its place: a crash or a power cut in
    the middle of a save leaves the old file whole, not half a file that reads as empty."""
    tmp = path + '.tmp'
    try:
        try:
            f = open(tmp, 'w', encoding='utf-8')
        except PermissionError:
            f = None                 # no file can be made beside it
        if f:
            with f:
                json.dump(d, f, **kw)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, path)
    except PermissionError:          # it cannot be put in place (the file is in use)
        f = None
    except BaseException:            # not written whole (disk full, a value that cannot be saved): the old file stays as it is
        _drop(tmp)
        raise
    if f is None:                    # straight into the file, as before
        _drop(tmp)
        with open(path, 'w', encoding='utf-8') as f:
            json.dump(d, f, **kw)
    _SPOILED.discard(path)


def _drop(path):
    try:
        os.remove(path)
    except OSError:
        pass


def load_settings():
    d = read_json(SETTINGS, {})
    return d if isinstance(d, dict) else {}


def save_settings(**kw):
    d = load_settings()
    d.update(kw)
    write_json(SETTINGS, d, indent=1)


LENGTHS = os.path.join(DATA, 'replay_lengths.json')


def replay_lengths():
    """{replay name: length in s} of every replay opened here. rF2 tells only
    the length of the replay it has loaded, not its name."""
    d = read_json(LENGTHS, {})
    return d if isinstance(d, dict) else {}


def remember_length(name, length):
    d = replay_lengths()
    if d.get(name) != round(length, 3):
        d[name] = round(length, 3)
        write_json(LENGTHS, d, ensure_ascii=False, indent=1)


def replay_by_length(length):
    """The one remembered replay of this length, or None."""
    hit = [n for n, v in replay_lengths().items() if abs(v - length) < 0.05]
    return hit[0] if len(hit) == 1 else None


class Loader(QThread):
    done = Signal(object, object, float)
    failed = Signal(str)
    step = Signal(float, str)        # how full the bar is (0 to 1), and what is being done
    search = Signal(str)

    def __init__(self, path):
        super().__init__()
        self.path = path

    def run(self):
        try:
            t = time.time()
            at = dict(cache=(.01, 'Looking if this race was read before'), map=(.58, 'Making the track map'), off=(.60, 'Looking for cars off the track'),
                      results=(.88, 'Looking for rF2\'s results file: numbers and classes'), save=(.89, 'Keeping what was read, so next time is faster'))

            def found():                     # here, not in the window: the last resort is slow
                self.step.emit(.57, 'Finding rFactor 2')
                findrf2.find(self.path, self.search.emit)
            race = racecache.load(self.path, ready=found, step=lambda k: self.step.emit(*at[k]),
                                  progress=lambda n: self.step.emit(.02 + .55 * n, 'Reading the replay: positions, laps, passes, contacts, pit stops'),
                                  map_progress=lambda n, m: self.step.emit(.58 + .02 * n / m, 'Looking through your installed tracks, only this once: %d of %d' % (n + 1, m)),
                                  off_progress=lambda n: self.step.emit(.60 + .28 * n, 'Looking for cars off the track'))
            self.step.emit(.90, 'Marking the changes of TV camera')
            tvcuts.mark(race, 1, lambda n: self.step.emit(.90 + .07 * n, 'Marking the changes of TV camera, for every car'))
            self.step.emit(.97, 'Making the list of events')
            ev = eventrules.events(race)
            # only if it has something the others do not: such a file can be gigabytes
            if raceread.drs(race) or not recinfo.recording(self.path):
                try:
                    race['rec2'] = skr2.read(race, lambda n: self.step.emit(.97 + .02 * n, 'Reading the recorder\'s file, only this once'))
                except Exception as e:
                    self.search.emit('the recorder\'s file could not be read: %s: %s' % (type(e).__name__, e))
                if race.get('rec2'):
                    self.search.emit('recorder: %s' % os.path.basename(race['rec2']['file']))
            self.done.emit(race, ev, time.time() - t)
        except Exception as e:
            self.failed.emit('%s: %s' % (type(e).__name__, e))


def usage(tell):
    """Every 2 s, in its own thread: the processor and memory Studio uses (with the
    built-in browser of the overlay preview), and the whole PC. As the Task
    Manager counts: 100 % = every core busy."""
    me, kids, n = psutil.Process(), {}, 0
    psutil.cpu_percent()
    while True:
        try:
            if n % 5 == 0:
                now = [me] + me.children(recursive=True)
                kids = {p.pid: kids.get(p.pid, p) for p in now}
            n, cpu, ram = n + 1, 0.0, 0
            for p in kids.values():
                try:
                    cpu += p.cpu_percent()
                    ram += p.memory_full_info().uss
                except psutil.Error:
                    pass                     # it has just closed
            tell('Studio: CPU %.0f %%, RAM %.0f MB   |   PC: CPU %.0f %%, RAM %.0f %%' % (
                cpu / (psutil.cpu_count() or 1), ram / 1048576, psutil.cpu_percent(), psutil.virtual_memory().percent))
        except (RuntimeError, psutil.Error):
            return                           # the window is gone
        time.sleep(2)


class Main(QMainWindow):
    used = Signal(str)
    update_told = Signal(object, str)     # (version, page) of a newer Studio or None, and what the log says
    said = ('', 0)                   # the last line of the Log, and how often in a row

    def __init__(self):
        super().__init__()
        self.setWindowTitle('SKR Studio %s' % VERSION)
        if psutil:
            self.used.connect(lambda s: self.setWindowTitle('SKR Studio %s   |   %s' % (VERSION, s)))
            threading.Thread(target=usage, args=(self.used.emit,), daemon=True).start()
        self.resize(1250, 780)
        self.race, self.events, self.loader, self.verdicts = None, [], None, {}
        self.race_title, self.unticked = '', {}
        self.open_styles()
        root = QWidget()
        lay = QVBoxLayout(root)
        top = QHBoxLayout()
        self.title = QLabel('No race open')
        self.title.setFont(QFont('Segoe UI', 13, QFont.Bold))
        self.unproven = QCheckBox('Also show unverified event types')
        self.unproven.setChecked(True)
        self.unproven.toggled.connect(self.fill)
        top.addWidget(self.title, 1)
        self.load_bar = QProgressBar()
        self.load_bar.setRange(0, 1000)
        self.load_bar.setMinimumHeight(30)
        self.load_bar.hide()
        top.addWidget(self.load_bar, 1)
        lay.addLayout(top)
        self.banner = QLabel('')             # over every tab: Studio and rF2 have different replays
        self.banner.setTextFormat(Qt.RichText)
        self.banner.setAlignment(Qt.AlignCenter)
        self.banner.setWordWrap(True)
        self.banner.setStyleSheet('background:#d62839; color:#fff; padding:12px; border-radius:6px;')
        self.banner.hide()
        lay.addWidget(self.banner)
        self.update_bar = QWidget()          # a newer Studio is out
        self.update_bar.setObjectName('newer')
        self.update_bar.setStyleSheet('#newer { background:#1f3a5f; border-radius:6px; } #newer QLabel { background:transparent; }')
        ub = QHBoxLayout(self.update_bar)
        ub.setContentsMargins(12, 6, 6, 6)
        self.update_lbl = QLabel('')
        self.update_lbl.setTextFormat(Qt.RichText)
        self.update_lbl.setOpenExternalLinks(True)
        ub.addWidget(self.update_lbl, 1)
        ux = QPushButton('Not now')
        ux.setToolTip('Hides this line until Studio is started again')
        ux.clicked.connect(self.update_bar.hide)
        ub.addWidget(ux)
        self.update_bar.hide()
        lay.addWidget(self.update_bar)
        self.update_told.connect(self.show_update)
        flt = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText('Filter: driver or text…')
        self.search.setClearButtonEnabled(True)
        self.search_wait = QTimer(self)           # the list is filled when the typing pauses, not at every letter
        self.search_wait.setSingleShot(True)
        self.search_wait.setInterval(250)
        self.search_wait.timeout.connect(self.fill)
        self.search.textChanged.connect(lambda *_: self.search_wait.start())
        self.search.returnPressed.connect(self.fill)
        self.search.editingFinished.connect(self.fill_now)
        # Event type chips: none lit = every type; light one or more to
        # show only those (a positive filter).
        sel = load_settings().get('kinds_only') or []
        if sel:                       # a type that is newer than the saved choice is lit: else its events would be hidden
            known = load_settings().get('kinds_known') or [k for k in KINDS if k not in ('retired', 'rejoined')]
            sel = sel + [k for k in KINDS if k not in known]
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
        top.addSpacing(16)                    # the event rules: which file reads the races (user 2026-12-18)
        top.addWidget(QLabel('Event rules'))
        self.rules_box = QComboBox()
        self.rules_box.setMinimumWidth(150)
        self.rules_box.setToolTip('The Python file that decides what is an event and how it is told. Drag a .py file onto Studio to add one. '
                                  'A race opened after a change is read with the new rules.')
        top.addWidget(self.rules_box)
        self.rules_note = QLabel('Open the replay again to use these rules')       # this race was read with other rules
        self.rules_note.setStyleSheet('color:#f6c343; font-weight:600;')
        self.rules_note.hide()
        top.addWidget(self.rules_note)
        rb = QPushButton('Folder')
        rb.setToolTip('Open the folder of the event rules files: copy Standard.py, change it, and pick it here')
        rb.clicked.connect(lambda: os.startfile(self.erules.path))
        top.addWidget(rb)
        hb = QPushButton('Help / Discord')
        hb.setToolTip('Questions, bugs and new versions: opens the SKR Discord in your browser')
        hb.clicked.connect(lambda: os.startfile(DISCORD))
        top.addWidget(hb)
        self.setAcceptDrops(True)
        self.setup_rules()
        chips.addStretch(1)

        self.tabs = QTabWidget()
        self.replays = replays_tab.ReplaysTab(self, load_settings, save_settings)
        self.tabs.addTab(self.replays, 'Replays')
        # Column order. Loop marks the looping row; Before/After are the
        # event's own clip (saved per event, later the highlights' in/out).
        self.table = QTableWidget(0, len(COLS))
        self.table.setHorizontalHeaderLabels(['' if c[0] in MARKS else c[0] for c in COLS])
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        h = self.table.horizontalHeader()
        h.setSectionResizeMode(QHeaderView.Interactive)     # every column: drag the edge
        h.setStretchLastSection(False)
        widths = [c[1] for c in COLS]
        kept = load_settings()
        saved = kept.get('columns8') or []
        if not saved:                     # widths from before the buttons became narrow columns of their own
            old = kept.get('columns7') or []
            if not old and kept.get('columns6'):       # from before there was a Card column
                old = kept['columns6'][:C['Card']] + [COLS[C['Card']][1]] + kept['columns6'][C['Card']:]
            if old:
                saved = old[:C['Right']] + widths[C['Right']:C['Copy'] + 1] + old[C['Right'] + 1:]
        for i, w in enumerate(widths):
            self.table.setColumnWidth(i, saved[i] if i < len(saved) and saved[i] > 10 else w)
        h.setSectionResizeMode(C['Event'], QHeaderView.Stretch)   # takes the spare width: no sideways scroll
        for col in [C[n] for n in MARKS + ('Reel',)]:
            h.setSectionResizeMode(col, QHeaderView.Fixed)        # marks: fixed, never cut off
            self.table.setColumnWidth(col, COLS[col][1])
        self.tick_cell = Tick(self.table)
        self.table.setItemDelegateForColumn(C['Reel'], self.tick_cell)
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
        self.tabs.addTab(self.dir_tab, 'Clip picking')      # was 'Rules': not to be mixed up with the Event rules
        self.film_tab = filming_tab.FilmingTab(self)
        self.tabs.addTab(self.film_tab, 'Filming style')
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        for s in getattr(self, 'rules_said', ()):          # what the event rules had to say before the Log was there
            self.say(s)
        self.rules_said = []
        self.overlay = overlay_tab.OverlayTab(DATA, load_settings, save_settings, self.say)
        self.overlay.turned = self.map_turned
        self.overlay.clip = lambda: (self.loop or {}).get('play')
        self.overlay.cut_scene = lambda: (self.loop or {}).get('scene')      # a script's cut may set the overlay's scene
        self.overlay.clip_running = lambda: bool(self.loop)       # also a clip without comment cards (the first lap)
        self.tabs.addTab(self.overlay, 'Overlay')
        self.tele = telemetry_tab.TelemetryTab(self.overlay, DATA, load_settings, save_settings, self.say)
        if self.tele.T:
            QApplication.instance().aboutToQuit.connect(self.tele.T.stop)
        self.tele.corners = lambda: getattr(self, 'corners', None) or []
        self.overlay.cars_changed = self.tele.cars_changed
        self.tabs.addTab(self.tele, 'Telemetry')
        self.build_video_row()
        self.quali_tab = quali_tab.QualiTab(self)
        self.tabs.addTab(self.quali_tab, 'Best laps')
        self.tabs.addTab(self.log, 'Log')
        self.arrange_tabs()
        self.listed = ''
        self.tabs.currentChanged.connect(lambda *_: self.show_filter(True))
        self.show_filter()
        lay.addWidget(self.tabs, 1)
        bar = QHBoxLayout()
        self.rf2 = QLabel('rF2: …')
        self.loop = None                  # dict(a, b, e, shots, stage) while looping
        self.build_transport(bar)         # the one play control, under every tab
        lay.addLayout(bar)
        self.table.cellDoubleClicked.connect(self.row_double)
        self.table.cellClicked.connect(self.cell_clicked)
        self.table.cellPressed.connect(self.cell_pressed)
        self.rows, self.row_ev, self.open_key, self.reel, self.lit = [], [], None, None, None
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
        kept = ['Clip picking' if x == 'Rules' else x for x in load_settings().get('tabs') or []]      # its old name
        order(kept if 'Replays' in kept else ['Replays'] + kept)      # saved before there was a Replays tab: it goes first
        self.tabs.setCurrentWidget(self.replays)      # nothing is open yet
        self.tabs.setMovable(True)
        bar.tabMoved.connect(lambda *_: save_settings(tabs=names()))
        bar.setContextMenuPolicy(Qt.CustomContextMenu)

        def menu(pos):
            m = QMenu(self)
            m.addAction('Tabs in the usual order', lambda: order(usual))
            m.exec(bar.mapToGlobal(pos))
        bar.customContextMenuRequested.connect(menu)

    def show_filter(self, tab=False):
        """The count on the top line: of the list too, on the Events tab."""
        if not tab:
            self.video_stale(True)       # called when the ticks or the list changed
        on = self.tabs.currentWidget() is self.events_page
        self.count.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.count.setText((self.listed if on else '') + '%d in the reel' % len(self.reel_events()) if self.race else '')
        if self.tabs.currentWidget() is self.overlay:       # also when the reel changes while this tab is open
            self.show_video()

    def build_video_row(self):
        """Over the overlay: the video that is ready. It is played with the play button at the bottom."""
        box = QWidget()
        box.setObjectName('video')
        box.setStyleSheet('#video { background:#20303a; border:1px solid #2f6f86; border-radius:6px; }')
        h = QHBoxLayout(box)
        h.setContentsMargins(10, 6, 10, 6)
        self.video_lbl = QLabel('')
        self.video_lbl.setTextFormat(Qt.PlainText)
        self.video_lbl.setStyleSheet('background:transparent; font-size:11pt')
        h.addWidget(self.video_lbl, 1)
        self.overlay.layout().insertWidget(0, box)
        self.tabs.currentChanged.connect(lambda i: self.show_video() if self.tabs.widget(i) is self.overlay else None)

    def show_video(self):
        if not self.race:
            return self.video_lbl.setText('Open a replay first.')
        v = self.video_info() if self.tabs.currentWidget() is self.overlay else getattr(self, '_video', None)
        if v is None:
            return
        if v[0]:
            self.video_lbl.setText('Your video: %d events, %d:%02d minutes. Check the layout below, then press Play at the bottom.' % (v[0], v[2] // 60, v[2] % 60))
        else:
            self.video_lbl.setText('No video yet: use a script, pick a reel in Auto highlights, or tick events.')

    def explain(self):
        """A pop-up that says what it does, on everything (app/tips.py has the texts)."""
        for i in range(self.tabs.count()):
            self.tabs.setTabToolTip(i, '<qt><b>%s</b><br>%s<br><i>Drag to move this tab. Right-click: the usual order.</i></qt>' % (self.tabs.tabText(i), tips.TABS.get(self.tabs.tabText(i), '')))
        for n, c in C.items():
            if n in tips.COLUMNS:
                self.table.horizontalHeaderItem(c).setToolTip('<qt>%s</qt>' % tips.COLUMNS[n])
        for x, t in ((self.search, 'Type a driver\'s name or a word: the list shows only events with it.'),
                     (self.unproven, 'Also list the kinds of event that nobody has compared with the replay yet, such as a lost rear wheel. They may be wrong.'),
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

    def play_picked(self, start=None):
        self.play_reel('picked', start)
        if self.reel:                        # it started: watch it there
            self.tabs.setCurrentWidget(self.overlay)

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        if hasattr(self, 'frame'):
            QTimer.singleShot(0, self.place_frame)

    def ask_update(self):
        """Once, from a thread: see core/update.py. "check_updates": false in settings.json switches it off."""
        def ask():
            try:
                got = update.newer(VERSION)
                self.update_told.emit(got, 'SKR Studio %s is out: %s' % got if got else 'this is the newest version')
            except Exception as e:                       # no internet, GitHub busy: never in the way
                try:
                    self.update_told.emit(None, 'could not ask GitHub for a newer version (%s)' % e)
                except RuntimeError:                     # the window is already closed
                    pass
        if load_settings().get('check_updates', True):
            threading.Thread(target=ask, daemon=True).start()

    def show_update(self, got, said):
        self.say(said)
        if got:
            self.update_lbl.setText('<b>SKR Studio %s is out.</b> You have %s. &nbsp; <a style="color:#8ec5ff" href="%s">See what is new and download it</a> &nbsp; <a style="color:#8ec5ff" href="%s">Ask on Discord</a>' % (got[0], VERSION, got[1], DISCORD))
            self.update_bar.show()

    def say(self, s):
        if threading.current_thread() is not threading.main_thread():
            return                           # a rule set asking for a plan: not news
        n = self.said[1] + 1 if s and s == self.said[0] and '\n' not in s else 1
        self.said = (s, n)
        line = '%s  %s%s' % (time.strftime('%H:%M:%S'), s, '  (x%d)' % n if n > 1 else '')
        if n > 1:                            # the same line again: counted on the line that is there
            c = QTextCursor(self.log.document().lastBlock())
            c.movePosition(QTextCursor.EndOfBlock, QTextCursor.KeepAnchor)
            c.insertText(line)
        else:
            self.log.appendPlainText(line)

    def open(self, path):
        self.replays.loading(True)
        self.load_name = os.path.splitext(os.path.basename(path))[0]
        self.load_bar.setValue(0)
        self.loading(0, 'Opening')
        self.say('reading %s' % path)
        self.loader = Loader(path)
        self.loader.step.connect(self.loading)
        self.loader.done.connect(self.loaded)
        self.loader.search.connect(self.say)
        self.loader.failed.connect(self.failed)
        self.loader.start()

    def loading(self, share, what):
        """The bar in place of the race's name while a replay opens. It never goes back."""
        v = max(self.load_bar.value(), round(1000 * share))
        self.load_bar.setFormat('%s   \u00b7   %s \u2026   %d %%' % (self.load_name.replace('%', '%%'), what, v // 10))
        self.load_bar.setValue(v)
        self.title.hide()
        self.load_bar.show()
        self.load_bar.repaint()              # also between the steps done in the window itself

    def failed(self, msg):
        self.load_bar.hide()
        self.title.show()
        self.replays.loading(False)
        name = getattr(self, 'load_name', 'the replay')
        self.title.setText(self.race_title if self.race else 'Could not open %s' % name)       # the lists are still of the race open before
        self.say('FAILED ' + msg)
        self.fail_box = QMessageBox(QMessageBox.Warning, 'Replay not opened', 'Studio could not open this replay:\n%s\n\nWhy: %s\n\n%s' % (
            name, msg, 'The race that was open before is still open.' if self.race else 'No race is open.'), QMessageBox.Ok, self)
        self.fail_box.show()                 # shown, not waited for: nothing stops until it is clicked

    def loaded(self, race, ev, secs):
        self.load_name = os.path.splitext(os.path.basename(race['path']))[0]
        self.loading(.91, 'Distances and corner names')
        self.say('event rules: %s%s' % (eventrules.NAME, ('  ' + eventrules.ERROR) if eventrules.ERROR else ''))
        for x in eventrules.LOG:
            self.say('event rules: ' + x)
        eventrules.LOG.clear()
        x = QApplication.focusWidget()
        if x is not None and self.table.isAncestorOf(x):
            x.clearFocus()                   # typed and not entered yet: saved now, with the race it is for
        self.loop = self.reel = self.cueing = None       # what played was of the race before: over, nothing is sent to rF2
        self.cue_n += 1
        self.lit = self.open_key = None
        self.last_click = NO_CLICK
        self.mark_auto_line(None)
        self.race, self.base_events = race, ev
        self.forget_place()
        self.events = ev
        self.verdicts = self.load_verdicts()
        self.fill_cameras()
        self.tmap = race['tmap']
        self.say(race.get('map_note', ''))
        for e in ev:
            e['dist'] = raceread.lap_dist(race, self.tmap, e['car'], e['t']) if e['car'] is not None else None
        self.fill_corners()
        self.ask_map_check()
        try:                                     # how each pass happened, for the cards (user 2026-12-18)
            for n, i in passinfo.how(race, ev).items():
                ev[n]['how'] = passinfo.card(i)
        except Exception as x:
            self.say('pass sides not worked out: %s' % x)
        fl = self.make_first_lap(race, ev)
        if fl:
            ev.insert(next((n for n, e in enumerate(ev) if e['t'] > fl['t']), len(ev)), fl)
        fin = directing.Race(race, ev, self.film).finish_events()
        for e in fin:
            e['dist'] = 0.0                      # at the line
        ev[:] = after_flag(ev, fin)
        ev[:] = sorted(ev + fin, key=lambda e: e['t'])
        self.loading(.93, 'Your rules and scripts')
        self.fill_rule_cars()
        self.quali_tab.set_race(race, directing.Race(race, ev, self.film))
        self.place_moments()
        self.render_auto(self.rules()['minutes'] * 60)
        self.loading(.95, 'Getting the overlay ready: timing, comments, pit stops')
        self.overlay.set_race(race, self.events, self.tmap, lambda e: (self.verdicts.get(_key(e)) or {}).get('verdict'),
                              words=self.all_words, corner=lambda e: self.corner_at(e.get('dist')) if self.use_corners.isChecked() else '', key=_key)
        self.tele.set_race(race, self.events)
        self.script_tab.race_opened()        # after the overlay has this race: a script is checked with its car numbers
        name = os.path.splitext(os.path.basename(race['path']))[0]
        remember_length(name, race['length'])
        sc = sum(1 for x in race['roster'].values() if x.get('safetyCar'))     # racing cars only, e.g. '12 cars + safety car'
        self.race_title = '%s  ·  %s  ·  %d cars%s' % (name, race['track'], len(race['roster']) - sc, ' + safety car' if sc == 1 else ' + %d safety cars' % sc if sc else '')
        self.title.setText(self.race_title)
        self.read_rules = eventrules.NAME
        self.rules_note.hide()
        from collections import Counter
        c = Counter(e['kind'] for e in ev)
        self.say('read in %.1f s: %s' % (secs, ', '.join('%d %s' % (n, k) for k, n in c.most_common())))
        self.loading(.98, 'Filling the list of events')
        self.fill()
        self.loading(1, 'Ready')
        self.load_bar.hide()
        self.title.show()
        self.replays.loading(False)
        if self.tabs.currentWidget() is self.replays:
            self.tabs.setCurrentWidget(self.events_page)

    def fill_now(self):
        """The list as the Filter box says it now, without waiting for the typing to pause."""
        if self.search_wait.isActive():
            self.fill()

    def fill(self, *_):
        self.search_wait.stop()
        fits = self.fits()
        rows = [e for e in self.events if fits(e)]
        self.listed = '%d of %d events  ·  ' % (len(rows), len(self.events))
        self.show_filter()
        self.rows = rows
        self.row_ev = []
        for e in rows:
            self.row_ev.append(e)
            if _key(e) == self.open_key:
                self.row_ev.append(None)          # its options row
        self.table.clearSpans()
        self.table.setRowCount(0)          # drop every old row, and the options line's widget with it
        self.table.setRowCount(len(self.row_ev))
        self.lit = self.loop['e'] if self.loop else getattr(self, 'cueing', None)
        for i, e in enumerate(self.row_ev):
            if e is None:
                self.options_row(i, self.row_ev[i - 1])
            else:
                self.fill_row(i, e)
        self.show_cards()
        QTimer.singleShot(0, self.place_frame)


def _fits(self):
    """The test an event passes to be in the list: the filter box, the type chips and the two tick boxes."""
    show, q, all_ = self.unproven.isChecked(), self.search.text().strip().lower(), self.show_hidden.isChecked()
    kinds = {k for k, b in self.kind_btns.items() if b.isChecked()} or set(KINDS)
    hidden = self.hidden()
    return lambda e: ((show or e['proven']) and (e['kind'] in kinds or e['kind'] not in KINDS)
                      and (not q or q in e['text'].lower() or q in e['kind']) and (all_ or _key(e) not in hidden))


_FONTS = {}


def _mark(text, colour, tip, size=None):
    """A cell that is clicked like a button. Not selectable: the row's blue selection does not paint behind it."""
    it = QTableWidgetItem(text)
    it.setFlags(Qt.ItemIsEnabled)
    it.setTextAlignment(Qt.AlignCenter)
    it.setForeground(QColor(colour))
    it.setToolTip(tip)
    if size:
        if size not in _FONTS:
            _FONTS[size] = QFont('Segoe UI', size)
        it.setFont(_FONTS[size])
    return it


def _fill_row(self, i, e):
    """One event's line, without its Card (show_cards)."""
    T, k = self.table, _key(e)
    gone = k in self.hidden()
    T.setRowHeight(i, 30)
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
        T.setItem(i, C[n], it)
    self.show_verdict(i, e)
    if gone:
        for n in list(vals) + ['Your verdict']:
            T.item(i, C[n]).setForeground(QColor(GREY))
    on = self.lit is not None and (self.lit is e or _key(self.lit) == k)
    wait = on and _same(getattr(self, 'cueing', None), e)
    T.setItem(i, C['Loop'], _mark('\u2026' if wait else '\u25a0' if on else '\u25b6', '#111111' if on else '#2ed573', PLAY_TIP[2 if wait else on]))
    if on:
        T.item(i, C['Loop']).setBackground(QColor('#f6c343'))
    ck = _mark('', '#e6e8ec', 'Ticked = this event is in your video')
    ck.setCheckState(Qt.Checked if k in self.picks() else Qt.Unchecked)
    T.setItem(i, C['Reel'], ck)
    T.setItem(i, C['Right'], _mark('\u2713', '#2ed573', 'Played right', 11))
    T.setItem(i, C['Wrong'], _mark('\u2717', '#ff4757', 'Wrong: add a note', 11))
    T.setItem(i, C['Hide'], _mark('show' if gone else 'hide', '#9aa3b2', 'Show this event in the list again' if gone
                                  else 'Hide this event from the list and from the video. Saved.', 8))
    T.setItem(i, C['Copy'], _mark('\u2715', '#9aa3b2', 'Delete this copy') if e.get('copy')
              else _mark('\u29C9', '#9aa3b2', 'Make a copy right under this one, with its own length, camera and Reel tick'))


def _sync(self, e=None):
    """After one event came, went or changed (hide, copy): only its line is touched.
    Anything more than that: the whole list again."""
    fits = self.fits()
    rows = [x for x in self.events if fits(x)]
    old, new = [_key(r) for r in self.rows], [_key(r) for r in rows]
    d = next((n for n, (a, b) in enumerate(zip(old, new)) if a != b), min(len(old), len(new)))
    came, went = len(new) == len(old) + 1 and new[d + 1:] == old[d:], len(new) == len(old) - 1 and new[d:] == old[d + 1:]
    if not (came or went or new == old):
        return self.fill()
    T = self.table
    self.mark_loop(None)
    if went:
        i = next(n for n, r in enumerate(self.row_ev) if r is self.rows[d])
        for _ in range(2 if i + 1 < len(self.row_ev) and self.row_ev[i + 1] is None else 1):
            T.removeRow(i)
    was = next((self.row_ev[n - 1] for n, r in enumerate(self.row_ev) if r is None), None)
    self.rows, self.row_ev = rows, []          # the copies are new objects after place_moments: take those
    for x in rows:
        self.row_ev.append(x)
        if _key(x) == self.open_key:
            self.row_ev.append(None)
    made = False
    if came:
        i = next(n for n, r in enumerate(self.row_ev) if r is rows[d])
        T.insertRow(i)
        self.fill_row(i, rows[d])
        self.show_cards(i)
        if i + 1 < len(self.row_ev) and self.row_ev[i + 1] is None:       # it is the open event: its options line too
            T.insertRow(i + 1)
            self.options_row(i + 1, rows[d])
            made = True
    elif not went and e is not None:
        i = next((n for n, r in enumerate(self.row_ev) if r is not None and _key(r) == _key(e)), None)
        if i is not None:
            self.fill_row(i, self.row_ev[i])
            self.show_cards(i)
    j = next((n for n, r in enumerate(self.row_ev) if r is None), None)
    if j is not None and not made and self.row_ev[j - 1] is not was:       # the open event is a copy: its options line with the new object
        self.options_row(j, self.row_ev[j - 1])
    x = self.loop['e'] if self.loop else self.cueing
    if x is not None:
        self.mark_loop(x)
    self.listed = '%d of %d events  ·  ' % (len(rows), len(self.events))
    self.show_filter()
    self.place_frame()


Main.fits, Main.fill_row, Main.sync = _fits, _fill_row, _sync


def _card(self, e, by, o):
    """(text, whose) of the comment card at this event, as overlay.js chooses it."""
    x = by.get((round(e['t'], 2), e['kind'], e['car'], e.get('other')))
    if not x:
        return '', 'No card at this event. Click the event to write one.'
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


def _show_cards(self, row=None):
    """The Card column: what the comment card says at each event in the list, or at the one in this row."""
    el = getattr(self.overlay, 'layout_d', dict(elements={}))['elements'].get('comment') or {}
    on = bool(el.get('on'))
    self.table.horizontalHeaderItem(C['Card']).setText('Card' if on else 'Card (switched off in the overlay)')
    by = {}
    for x in getattr(self.overlay, 'cards', None) or ():
        if not x['told']:
            by[x['t'], x['kind'], x['car'], x['other']] = x
    hidden = self.hidden()
    for i, e in enumerate(getattr(self, 'row_ev', ())):
        if e is None or row not in (None, i):
            continue
        text, whose = self.card(e, by, el.get('opts') or {})
        it = QTableWidgetItem(text or '\u2014')
        it.setToolTip(html.escape(text) + ('<br>' if text else '') + '<i>' + html.escape(whose) + '</i>')
        it.setForeground(QColor(CARD_COLOR.get(whose, '#9aa3b2') if text and on else GREY))
        self.table.setItem(i, C['Card'], it)


def _cards_soon(self):
    """The Card column again, a moment after a tick or a verdict: the card of the events next to it can
    change too, and making the cards anew at every click would make the clicks slow."""
    self.card_wait.start()


def _cards_late(self):
    self.show_cards()


Main.card, Main.show_cards, Main.cards_soon, Main.cards_late = _card, _show_cards, _cards_soon, _cards_late


def after_flag(ev, fin):
    """The events without what happens after the chequered flag (user: "what happens after the flag is not
    relevant"): nothing of a car once it took the flag; nothing of a car that never took it once the last car did.
    For two cars (pass, contact): out once either of them took the flag."""
    if not fin:
        return ev
    flag = {e['car']: e['t'] for e in fin}
    last = max(flag.values())
    gone = lambda c, t: c is not None and t > flag.get(c, last)
    return [e for e in ev if not (gone(e['car'], e['t']) or gone(e.get('other'), e['t']))]


def _same(a, b):
    """The same event, also when one is a newer object of it (the copies are made again after
    every change) or one clip of a pit stop shown in two."""
    return a is b or (a is not None and b is not None and _key(a) == _key(b))


def _key(e):
    k = '%.2f|%s|%s|%s' % (e['t'], e['kind'], e['car'], e['other'])
    return k + ('|copy%d' % e['copy'] if e.get('copy') else '')


def _dfile(self):
    return self.vfile()[:-5] + '.copies.json'


def _copies(self):
    d = read_json(self.dfile(), [])
    return d if isinstance(d, list) else []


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
    write_json(self.dfile(), lst, ensure_ascii=False, indent=1)
    self.place_moments()
    self.say('copy %d of %s %s made' % (n, e['clock'], e['kind']))
    self.sync()


def _delete_copy(self, e):
    base = dict(e)
    base.pop('copy', None)
    of = _key(base)
    lst = [c for c in self.copies() if not (c['of'] == of and c['n'] == e['copy'])]
    write_json(self.dfile(), lst, ensure_ascii=False, indent=1)
    if self.loop and _same(self.loop['e'], e):
        self.stop_loop()
    k = _key(e)                            # what was set on it goes with it: the next copy with this number starts clean
    for d, f in ((self.picks(), self.pfile), (self.loops(), self.lfile), (self.words(), self.wfile), (self.hidden(), self.hfile)):
        if d.pop(k, None) is not None:
            write_json(f(), d, ensure_ascii=False, indent=1)
    if self.verdicts.pop(k, None) is not None:
        write_json(self.vfile(), sorted(self.verdicts.values(), key=lambda v: v['et']), ensure_ascii=False, indent=1)
    self.unticked.pop(k, None)
    self.place_moments()
    self.say('copy %d of %s %s deleted' % (e['copy'], e['clock'], e['kind']))
    self.sync()
    self.auto_stale()


Main.dfile, Main.copies, Main.with_copies, Main.duplicate, Main.delete_copy = _dfile, _copies, _with_copies, _duplicate, _delete_copy


def _vfile(self):
    os.makedirs(CHECKS, exist_ok=True)
    return os.path.join(CHECKS, os.path.splitext(os.path.basename(self.race['path']))[0] + '.json')


def _load_verdicts(self):
    path = self.vfile()
    d = read_json(path, [])
    good = [x for x in d if isinstance(x, dict) and isinstance(x.get('key'), str) and isinstance(x.get('et'), (int, float))
            and all(isinstance(x.get(k), str) for k in ('verdict', 'note', 'when'))] if isinstance(d, list) else []
    if not isinstance(d, list) or len(good) < len(d):
        keep_spoiled(path)                 # the next verdict writes the file again, without what cannot be used
    return {x['key']: x for x in good}


def _verdict(self, e, ok):
    note = ''
    if not ok:
        note, go = QInputDialog.getText(self, 'What was wrong?', '%s  %s\n%s\n\nWhat did you see?' % (e['clock'], e['kind'], e['text']))
        if not go:
            return
    st = rf2.status()
    x = dict(key=_key(e), verdict='right' if ok else 'wrong', note=note, et=round(e['t'], 2), clock=e['clock'],
             lap=e['lap'], kind=e['kind'], car=e['car'], other=e['other'], text=e['text'], raw=e['raw'],
             rf2_at=round(st['pos'], 2) if st.get('live') and st.get('pos') is not None else None,       # rF2's clock can be silent for a moment
             when=time.strftime('%Y-%m-%d %H:%M:%S'), version=VERSION)
    self.verdicts[x['key']] = x
    self.overlay.marked()
    write_json(self.vfile(), sorted(self.verdicts.values(), key=lambda v: v['et']), ensure_ascii=False, indent=1)
    self.say('verdict %s %s %s: %s%s' % (e['clock'], e['kind'], e['text'], x['verdict'].upper(),
                                         ('  note: ' + note) if note else ''))
    i = next((n for n, r in enumerate(self.row_ev) if r is not None and _key(r) == x['key']), None)
    if i is not None:
        self.show_verdict(i, e)
        self.cards_soon()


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
    while SPOILED:                         # a saved file that could not be read: said where it is seen
        p = SPOILED.pop(0)
        self.say('could not read all of %s: kept as %s.corrupt, Studio goes on with what it could read' % (p, os.path.basename(p)))
        self.tell('A saved file could not be read, or not all of it: %s. It is kept beside it as %s.corrupt.' % (os.path.basename(p), os.path.basename(p)), 60)
    st = rf2.status()
    self.warn_replay(st)
    if not st.get('live'):
        self.rf2.setText('rF2: no replay playing (nothing will be sent)')
        return self.show_transport()
    if st.get('pos') is None:              # rF2's clock is silent for a moment (a jump, a hitch): wait for it
        return self.show_transport()
    ok = self.race and abs((st['length'] or 0) - self.race['length']) < 1.0
    if ok:
        self.loop_tick(st)
    elif self.busy():
        self.rec.cut = 'rF2 has another replay loaded now'
        self.loop = self.reel = self.cueing = None
        self.cue_n += 1
        self.mark_loop(None)
        self.mark_auto_line(None)
        self.tell('Stopped: rF2 has another replay loaded now.')
    green = raceread.green(self.race['raw']) if self.race else 0.0
    self.rf2.setText('rF2: %s  ·  %s  ·  %s  ·  lap %s%s' % (
        raceread.clock(st['pos'] - green) if st['pos'] >= green else '-' + raceread.clock(green - st['pos']),
        'playing' if st['rate'] > 0.05 else 'paused', st['driver'], st['lap'],
        '' if ok else '  ·  ANOTHER replay is loaded in rF2'))
    self.show_transport()


def _cue(self, a, slot):
    """rf2.cue that cannot fail with an error: why rF2 did not go there, or None."""
    try:
        return rf2.cue(a, slot, self.race['length'])
    except Exception as x:
        self.say('rF2 command failed: %s' % x)
        return 'rF2 did not answer'


def _cue_row(self, row, col):
    e = self.row_ev[row] if row < len(self.row_ev) else None
    if e is None:
        return
    wait = rf2.wait()
    if wait:                               # asked first: what plays now plays on
        self.say('cue refused: ' + wait)
        return self.tell('Not played: %s.' % wait)
    self.loop = self.reel = None           # a video that was playing is over: no mark of it stays
    self.mark_auto_line(None)
    self.cue_n += 1
    n, self.cueing = self.cue_n, e
    self.mark_loop(e)                      # at once: the click is seen before rF2 answers
    self.pick_what('event')
    self.show_transport()
    for x in (self.table.viewport(), self.go_btn, self.now_lbl):
        x.repaint()
    a, _, shots = self.solo(e)
    why = self.cue(a, shots[0][1])
    if why:
        self.say('cue refused: ' + why)
        self.cueing = None
        self.mark_loop(None)
        self.tell('Not played: %s.' % why)
        return
    QTimer.singleShot(1500, lambda: self._verify(e, n))


def _lfile(self):
    return self.vfile()[:-5] + '.loops.json'


def _loops(self):
    if getattr(self, '_loops_for', None) != self.race['path']:
        self._loops_d = read_json(self.lfile(), {})
        if not isinstance(self._loops_d, dict):
            self._loops_d = {}
        self._loops_for = self.race['path']
    return self._loops_d


def _wfile(self):
    return self.vfile()[:-5] + '.comments.json'


def _words(self):
    """{event key: dict(text, alt)}: your own comments for this race."""
    if getattr(self, '_words_for', None) != self.race['path']:
        self._words_d = read_json(self.wfile(), {})
        if not isinstance(self._words_d, dict):
            self._words_d = {}
        self._words_for = self.race['path']
    return self._words_d


def _clean_shots(self, e, items, strict=False):
    """A list of cameras for an event's clip as Studio uses it: [dict(cam, secs, car)], or None.
    cam: one of CAMS. secs: how long it is on, reel.HAND or more; the last has none and stays to
    the end. car: left out = the event's car, 'other' = its other car, or a car's slot. What
    cannot be used is left out, so a file changed by hand never stops a clip (strict: ValueError
    that says what is wrong). Not for the first lap: it follows the battles by itself."""
    def no(why):
        if strict:
            raise ValueError(why)
    if not items:
        return None
    if not isinstance(items, list) or len(items) > directing.SHOTS:
        no('the cameras should be a list of at most %d' % directing.SHOTS)
        items = items[:directing.SHOTS] if isinstance(items, list) else []
    if e['kind'] == 'first lap' or e.get('part'):
        no('the first lap follows the battles by itself: it has no list of cameras')
        return None
    cams, out = [k for k, _ in CAMS if k != 'pass_behind' or e['kind'] == 'pass'], []
    for n, x in enumerate(items):
        if not isinstance(x, dict) or x.get('cam') not in cams:
            no('each camera needs "cam": one of ' + ', '.join(cams))
            continue
        s, v, car = dict(cam=x['cam']), x.get('secs'), x.get('car')
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not reel.HAND <= v <= 900:
            if n < len(items) - 1:
                no('"secs" should be %g to 900 seconds (only the last camera goes without)' % reel.HAND)
            v = max(reel.HAND, min(900.0, v)) if isinstance(v, (int, float)) and not isinstance(v, bool) and v == v else reel.LEAST
        s['secs'] = float(v)
        if car == 'other' and e.get('other') is not None or isinstance(car, int) and not isinstance(car, bool) and car in self.race['roster']:
            s['car'] = car
        elif car is not None:
            no('"car" should be "other" (only when the event has another car) or the slot of a car in this race')
        out.append(s)
    if out:
        del out[-1]['secs']
    return out or None


def _own_shots(self, e):
    """Your own list of cameras on this event (clean_shots), or None."""
    return self.clean_shots(e, (self.loops().get(_key(e)) or {}).get('shots'))


def _own_camera(self, e):
    """The camera you chose on this event, or None: the first of your own list, else the one
    you clicked. Clips saved before the 'cam_set' mark count as chosen only if theirs is not
    the usual camera."""
    v = self.loops().get(_key(e)) or {}
    own = self.own_shots(e)
    if own:
        return own[0]['cam']
    usual = 'behind' if e['kind'] == 'contact' else 'outside'
    return v.get('camera') if v.get('cam_set', v.get('camera') != usual) else None


def _clip(self, e, pick=None):
    """dict(before, after, camera, film, shots): your own choice on the event, else the
    direction's (pick, or the one saved with the Reel tick), else the style's. shots: a list
    of cameras with a time for each (clean_shots) or None; yours, else the direction's. It
    comes before any single camera; camera is then its first."""
    v = self.loops().get(_key(e)) or {}
    p = (self.picks().get(_key(e)) or {}) if pick is None else pick
    f = lambda k: self.film[e['kind'] if (e['kind'], k) in filming.KNOWN else 'other events', k]
    if e['kind'] == 'first lap':
        after = min(e['dur'], f('length') or e['dur'])
    else:
        after = e.get('dur', f('after'))
    shots = self.own_shots(e) or self.clean_shots(e, p.get('shots'))
    cam = shots[0]['cam'] if shots else self.own_camera(e) or p.get('cam') or f('camera')
    before, after = v.get('before', p.get('before', f('before'))), v.get('after', p.get('after', after))
    return dict(before=before, after=max(after, reel.LEAST - before), camera=cam, film=p.get('film'), shots=shots)


def _clip_changed(self, e):
    """The clip of this event was changed: what plays now follows at once."""
    L, R = self.loop, self.reel
    self.video_stale()
    self.auto_stale()
    if not L:
        return
    if not L.get('reel'):
        if _same(L['e'], e):
            a, b, shots = self.solo(e)
            L.update(a=a, b=b, shots=shots, stage=-1, said=set())
    elif R and any(_same(x, e) for x in R['clips'][R['i']]['ev']):
        shots, marks = self.clip_shots(R['clips'][R['i']], self.clip)
        L.update(shots=shots, marks=marks, stage=-1, said=set())


def _save_clip(self, e, **new):
    """Keeps your own choice on an event, in the race's loops file: before, after (s), camera,
    shots (a list of cameras, see clean_shots; None = no list any more). Only what is named
    changes: what you never set goes on following the script and the filming style. A single
    camera takes the place of a list, yours or the script's. Returns the clip as it is now."""
    d, k = self.loops(), _key(e)
    v = dict(d.get(k) or {})
    for n in ('before', 'after'):
        if n in new:
            v[n] = float(new[n])
    if 'camera' in new:
        v.update(camera=new['camera'], cam_set=True)
        if 'shots' not in new:           # the script's list would win from one camera: a list of that one camera does not
            new = dict(new, shots=[dict(cam=new['camera'])] if self.clean_shots(e, (self.picks().get(k) or {}).get('shots')) else None)
    if 'shots' in new:
        v.pop('shots', None)
        own = self.clean_shots(e, new['shots'])
        if own:
            v['shots'] = own
    if set(v) - {'clock', 'kind', 'text'}:
        d[k] = dict(v, clock=e['clock'], kind=e['kind'], text=e['text'])
    else:
        d.pop(k, None)
    write_json(self.lfile(), d, ensure_ascii=False, indent=1)
    self.clip_changed(e)
    c = self.clip(e)
    self.say('clip %s %s: %.1f s before, %.1f s after, %s (saved)' % (
        e['clock'], e['kind'], c['before'], c['after'], 'cameras %s' % ', '.join(x['cam'] for x in c['shots']) if c['shots'] else 'camera %s' % c['camera']))
    return c


def _reset_clip(self, e):
    """Back to automatic: forgets the start, end and cameras you set on this event."""
    d = self.loops()
    if d.pop(_key(e), None) is None:
        return
    write_json(self.lfile(), d, ensure_ascii=False, indent=1)
    self.clip_changed(e)
    self.say('clip %s %s: back to automatic' % (e['clock'], e['kind']))


Main.clip_changed, Main.save_clip, Main.reset_clip = _clip_changed, _save_clip, _reset_clip


def _loop_times(self, e):
    a, b, _ = self.solo(e)
    return e['t'] - a, b - e['t']


def _shots(self, e, clip, start=None, end=None):
    """The cameras of this event's clip, or of its turn from start to end. On
    board, a car alongside is out of view: while the two cars of a pass are
    side by side the TV camera shows them, unless you chose the camera on this
    event yourself. No view is shorter than reel.LEAST, or reel.HAND in a list of cameras."""
    if e.get('part'):
        return [(start,) + tuple(x[1:]) for x in self.plain_shots(e, dict(before=e['t'] - start, after=0, camera=e['part_cam']))[:1]]
    if clip.get('shots'):
        return self.list_shots(e, clip, end)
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


def _list_shots(self, e, clip, end=None):
    """The views of a clip whose cameras are a list (clip['shots']): each is on for its own
    seconds, counted from the clip's start (Start), the last one to the end. They play as
    written: no TV camera is put in while cars are side by side. What the clip has no room
    for is left out, and so is one of under reel.HAND."""
    t, out = e['t'] - clip['before'], []
    end = e['t'] + clip['after'] if end is None else end
    for s in clip['shots']:
        if t >= end - .02:
            break
        car, nxt = s.get('car'), t + s['secs'] if 'secs' in s else max(end, t)
        got = self.plain_shots(e, dict(clip, before=e['t'] - t, camera=s['cam'], film=e['other'] if car == 'other' else clip.get('film') if car is None else car))
        first = [x for x in got if x[0] <= t] or got[:1]
        out += [(t,) + tuple(first[-1][1:])] + [x for x in got if t < x[0] < nxt]      # "always behind" changes car at the pass
        t = nxt
    return reel.steady([x for i, x in enumerate(out) if not i or x[1:] != out[i - 1][1:]], end, reel.HAND)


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
    """The options line under the clicked event: clip in/out, its cameras and its comment."""
    T, key = self.table, _key(e)
    T.setSpan(i, 0, 1, T.columnCount())
    clip = self.clip(e)
    can_list = e['kind'] != 'first lap'              # the first lap follows the battles by itself
    cams = [c for c, _ in CAMS if c != 'pass_behind' or e['kind'] == 'pass']
    items = [dict(s) for s in self.own_shots(e) or []]         # your own list, as its rows show it
    sec = lambda v: ('%.1f' % v).rstrip('0').rstrip('.')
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
        sp.setRange(0.0, max(120.0, 900.0 if e['kind'] == 'first lap' else 0.0, clip[n]))      # a long first lap fits too: it is never cut to fit the box
        sp.setSingleStep(1.0)
        sp.setDecimals(1)
        sp.setSuffix(' s %s' % n)
        sp.setValue(clip[n])
        sp.setKeyboardTracking(False)        # typed: saved once, at Enter or when you leave the box
        sp.setMinimumWidth(110)
        spins[n] = sp
        hl.addWidget(sp)
    hl.addSpacing(16)
    hl.addWidget(QLabel('Cameras' if can_list else 'Camera'))
    mode = QComboBox()
    mode.addItems(['Automatic', 'My own list'])
    mode.setCurrentIndex(1 if items else 0)
    mode.setToolTip('Automatic: Studio picks the camera, or you click one for the whole clip.\n'
                    'My own list: you say which cameras, in which order and for how long. The seconds count from the start of the clip, so changing Start moves them all.')
    mode.setFocusPolicy(Qt.StrongFocus)
    mode.setProperty('no_wheel', True)
    mode.installEventFilter(self)
    hl.addWidget(mode)
    if not can_list:
        mode.hide()
    auto = QWidget()
    al = QHBoxLayout(auto)
    al.setContentsMargins(0, 0, 0, 0)
    al.setSpacing(8)
    hl.addWidget(auto)
    from PySide6.QtWidgets import QButtonGroup
    cb = QButtonGroup(w)
    cb.setExclusive(True)
    for c, label in CAMS:
        if c not in cams:
            continue
        b = QPushButton(CAM_ICON[c])
        b.setCheckable(True)
        b.setToolTip(label)
        b.setProperty('cam', c)
        b.setChecked(c == clip['camera'] and not clip['shots'])
        b.setStyleSheet('QPushButton { padding: 3px 10px; color: #c8ccd4; background: #1d2128; border: 1px solid #3a404c; border-radius: 6px; }'
                        'QPushButton:checked { color: #111; background: #f6c343; border-color: #f6c343; }')
        cb.addButton(b)
        al.addWidget(b)
    # what plays now, when it is not simply the camera that is lit
    note = QLabel('')
    note.setStyleSheet('color: #f6c343')
    al.addWidget(note)

    def tell_note():
        c = self.clip(e)
        if c['shots'] and not self.own_shots(e):
            note.setText('The script\'s list of %d cameras is used. Click a camera to use only that one.' % len(c['shots']))
        elif cb.checkedButton() is None:
            note.setText('Now: %s' % CAM_ICON.get(c['camera'], c['camera']).split('  ')[-1])
        elif self.shots(e, c) != self.plain_shots(e, c):
            note.setText('TV while the cars are side by side. Click a camera to use only that one.')
        else:
            note.setText('')
    hl.addStretch(1)
    back = QPushButton('Back to automatic')
    back.setToolTip('Forgets the start, the end and the cameras you set on this event: Studio picks them again. Your comment stays.')
    back.setStyleSheet('QPushButton { padding: 3px 10px; color: #c8ccd4; background: #1d2128; border: 1px solid #3a404c; border-radius: 6px; } QPushButton:disabled { color: #5c6370; }')
    back.setEnabled(key in self.loops())
    hl.addWidget(back)
    # your own list: one line per camera
    lw = QWidget()
    ll = QVBoxLayout(lw)
    ll.setContentsMargins(0, 0, 0, 0)
    ll.setSpacing(2)
    two.addWidget(lw)
    total = QLabel()
    short = [False]                          # '+ Add camera' was pressed and there is no room for one
    # the changes of TV camera round this event, for who sets the times by hand
    tvl = QLabel()
    tvl.setToolTip('When rF2 changes from one TV camera to the next while it follows this car, in seconds from the event. '
                   'Clips keep clear of these moments, unless you set the start or end here')

    def tell():
        a, b, shots = self.solo(e)
        view = next((x for x in shots if x[1] is not None and x[2].startswith('trackside')), None)
        near = tvcuts.cuts(self.race, view[1], int(view[2][9:]), a - 5, b + 5) if view else []
        tvl.setText('Plays %+.1f to %+.1f s%s' % (a - e['t'], b - e['t'], '.  TV camera changes at ' + ', '.join('%+.1f' % (x - e['t']) for x in near[:9]) + ' s' if near else ''))
        c = self.clip(e)
        whole, used = c['before'] + c['after'], sum(x.get('secs', 0) for x in items[:-1])
        left, warn = whole - used, True
        if len(items) < 2:
            s, warn = 'One camera for the whole clip of %s s' % sec(whole), False
        elif left >= reel.HAND - .02:
            s, warn = 'Total %s s of a %s s clip. The last camera has the other %s s' % (sec(used), sec(whole), sec(left)), False
        elif left > 0:
            s = 'Total %s s of a %s s clip. Under %g s are left for the last camera, so it is not shown' % (sec(used), sec(whole), reel.HAND)
        else:
            s = 'Total %s s of a %s s clip. The clip ends first, so not every camera is shown' % (sec(used), sec(whole))
        if short[0]:
            s, warn, short[0] = 'The clip is too short for another camera: make End longer first', True, False
        total.setText(s)
        total.setStyleSheet('color: %s' % ('#f6c343' if warn else '#9aa3b2'))

    def saved(**new):
        self.save_clip(e, **new)
        back.setEnabled(key in self.loops())
        tell_note()
        tell()

    def store():
        saved(shots=[dict(x) for x in items])

    def change(s, **new):
        s.update(new)
        if s.get('car') is None:
            s.pop('car', None)
        store()

    def remove(n):
        del items[n]
        items[-1].pop('secs', None)
        draw()
        store()

    def add():
        if len(items) >= directing.SHOTS:
            return
        c = self.clip(e)
        left = c['before'] + c['after'] - sum(x.get('secs', 0) for x in items[:-1])
        if left < 2 * reel.HAND:            # two cameras do not fit in what the last one has
            short[0] = True
            return tell()
        items[-1]['secs'] = max(reel.HAND, float(int(left / 2)))         # half of what the last one had
        items.append(dict(cam=next(x for x in ('outside', 'onboard') if x != items[-1]['cam'])))
        draw()
        store()

    def draw(first=False):
        """The lines of the list, made again: after a camera was added or taken out."""
        total.setParent(w)                   # it outlives the line it stands in
        total.hide()
        while ll.count():
            old = ll.takeAt(0).widget()
            old.hide()
            old.deleteLater()
        on = can_list and mode.currentIndex() == 1
        auto.setVisible(not on)
        lw.setVisible(on)
        for n, s in enumerate(items if on else ()):
            rw = QWidget()
            rl = QHBoxLayout(rw)
            rl.setContentsMargins(0, 0, 0, 0)
            rl.setSpacing(8)
            no = QLabel('%d.' % (n + 1))
            no.setFixedWidth(22)
            rl.addWidget(no)
            cam = QComboBox()
            for c in cams:
                cam.addItem(CAM_ICON[c], c)
            cam.setCurrentIndex(cams.index(s['cam']))
            cam.setToolTip('The camera of this part of the clip')
            cam.setMinimumWidth(170)
            cam.activated.connect(lambda _, s=s, cam=cam: change(s, cam=cam.currentData()))
            rl.addWidget(cam)
            if e.get('other') is not None or s.get('car') is not None:
                car = QComboBox()
                car.addItem('this car', None)
                if e.get('other') is not None:
                    car.addItem('other car', 'other')
                if isinstance(s.get('car'), int):
                    car.addItem(drivers.at(self.race, s['car'], e['t']), s['car'])
                car.setCurrentIndex(max(0, car.findData(s.get('car'))))
                car.setToolTip('The car this camera is on: the car of the event (%s)%s' % (
                    drivers.at(self.race, clip['film'] if clip.get('film') is not None else e['car'], e['t']) if e['car'] is not None or clip.get('film') is not None else 'none',
                    ', or the other car in it (%s)' % drivers.at(self.race, e['other'], e['t']) if e.get('other') is not None else ''))
                car.setMinimumWidth(110)
                car.activated.connect(lambda _, s=s, car=car: change(s, car=car.currentData()))
                rl.addWidget(car)
            else:
                car = None
            if n < len(items) - 1:
                sp = QDoubleSpinBox()
                sp.setRange(reel.HAND, 900.0)
                sp.setSingleStep(1.0)
                sp.setDecimals(1)
                sp.setSuffix(' s')
                sp.setValue(s.get('secs', reel.LEAST))
                sp.setKeyboardTracking(False)
                sp.setMinimumWidth(90)
                sp.setToolTip('How long this camera is on, from %g second. It plays as you set it:\nthe shortest time of the filming style is only for cameras chosen by itself' % reel.HAND)
                sp.valueChanged.connect(lambda v, s=s: change(s, secs=v))
                rl.addWidget(sp)
            else:
                sp = QLabel('to the end')
                sp.setMinimumWidth(90)
                rl.addWidget(sp)
            rm = QPushButton('\u2715')
            rm.setToolTip('Takes this camera out of the list')
            rm.setFixedWidth(30)
            rm.setEnabled(len(items) > 1)
            rm.setStyleSheet('QPushButton { padding: 2px; color: #ff8f8f; background: #1d2128; border: 1px solid #3a404c; border-radius: 6px; } QPushButton:disabled { color: #5c6370; }')
            rm.clicked.connect(lambda *_, n=n: remove(n))
            rl.addWidget(rm)
            rl.addStretch(1)
            for x in (cam, car, sp):                 # the mouse wheel over them scrolls the list, it does not change them
                if isinstance(x, (QComboBox, QDoubleSpinBox)):
                    x.setFocusPolicy(Qt.StrongFocus)
                    x.setProperty('no_wheel', True)
                    x.installEventFilter(self)
            ll.addWidget(rw)
        if on:
            rw = QWidget()
            rl = QHBoxLayout(rw)
            rl.setContentsMargins(0, 0, 0, 0)
            rl.setSpacing(8)
            more = QPushButton('+ Add camera')
            more.setToolTip('One more camera at the end of the list (%d at most)' % directing.SHOTS)
            more.setEnabled(len(items) < directing.SHOTS)
            more.setStyleSheet('QPushButton { padding: 3px 10px; color: #c8ccd4; background: #1d2128; border: 1px solid #3a404c; border-radius: 6px; } QPushButton:disabled { color: #5c6370; }')
            more.clicked.connect(lambda *_: add())
            rl.addWidget(more)
            rl.addWidget(total)
            rl.addStretch(1)
            ll.addWidget(rw)
            total.show()
        row = i if first else next((n for n, r in enumerate(self.row_ev) if r is None), None)
        if row is not None:
            T.setRowHeight(row, ROW_H + (SHOT_H * (len(items) + 1) if on else 0))
        tell_note()
        tell()
        if not first:
            tips.sweep(w)
            self.place_frame()

    def switch(n):
        if n and not items:                  # starts as what it is now: a script's list, else the one camera
            c = self.clip(e)
            items.extend(dict(x) for x in (c.get('shots') or [dict(cam=c['camera'] if c['camera'] in cams else 'outside')]))
        draw()
        saved(shots=[dict(x) for x in items] if n else None)

    def one(b):
        saved(camera=b.property('cam'))
        own = self.own_shots(e)
        if own:                              # in place of the script's list: a list of this one camera
            items[:] = [dict(x) for x in own]
            mode.setCurrentIndex(1)
            draw()

    def reset():
        self.reset_clip(e)
        QTimer.singleShot(0, again)          # not while this button is still busy with its click

    def again():
        n = next((n for n, r in enumerate(self.row_ev) if r is None), None)
        if n and self.open_key == key:
            self.options_row(n, self.row_ev[n - 1])
            self.place_frame()
    draw(True)
    spins['before'].valueChanged.connect(lambda v: saved(before=v))
    spins['after'].valueChanged.connect(lambda v: saved(after=v))
    cb.buttonClicked.connect(one)
    mode.activated.connect(switch)
    back.clicked.connect(lambda *_: reset())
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
        write_json(self.wfile(), d, ensure_ascii=False, indent=1)
        self.overlay.marked()
        self.show_cards()
        self.say('comment %s %s: %s' % (e['clock'], e['kind'], new['text'] or 'removed'))
    for t in boxes.values():
        t.editingFinished.connect(save_words)
    row.addWidget(tvl)
    self.table.setCellWidget(i, 0, w)
    tips.sweep(w)


def _set_open(self, key):
    """Opens the options line of this event (None: of none). Only that one line is put in or taken
    out: the rest of the list stays as it is, so a click is quick in a long race."""
    T, bar = self.table, self.table.verticalScrollBar()
    old = next((n for n, r in enumerate(self.row_ev) if r is None), None)
    if old is not None:
        above = 0 <= old < T.rowAt(0) and T.verticalScrollMode() == QTableWidget.ScrollPerItem
        T.removeRow(old)
        del self.row_ev[old]
        if above:                          # it was above the window: the lines stay where they are
            bar.setValue(bar.value() - 1)
    self.open_key = key
    if key:                                # the play button follows: it is about this event now
        self.set_here(key)
        self.pick_what('event')
    elif not self.here_line:
        self.here = None
    row = next((n for n, r in enumerate(self.row_ev) if r is not None and _key(r) == key), None) if key else None
    if row is not None:
        T.insertRow(row + 1)
        self.row_ev.insert(row + 1, None)
        self.options_row(row + 1, self.row_ev[row])
        x = T.cellWidget(row + 1, 0)
        if old is not None and old <= row and not above and x is not None and self.last_click[0] == key:
            # the list moved up under the mouse: the second click of a double click must not press
            # a button of this new line, it is for the event (double_of)
            self.last_click = self.last_click[:3] + (True,)
            x.setAttribute(Qt.WA_TransparentForMouseEvents, True)

            def back():
                try:
                    x.setAttribute(Qt.WA_TransparentForMouseEvents, False)
                except RuntimeError:       # the line is gone already
                    pass
            QTimer.singleShot(QApplication.doubleClickInterval() + 100, back)
    self.place_frame()
    self.show_transport()


def _toggle_options(self, row, col):
    e = self.row_ev[row] if row < len(self.row_ev) else None
    if e is None:
        return
    self.set_open(None if self.open_key == _key(e) else _key(e))


def _cell_clicked(self, row, col):
    """A click in the list: the marks act like buttons, anywhere else opens or closes the options."""
    e = self.row_ev[row] if 0 <= row < len(self.row_ev) else None
    k, at = self.last_click[:2]
    self.last_click = NO_CLICK
    if e is None or (k is None and time.monotonic() - at < 1.0):       # the mouse let go after a double click (cell_pressed)
        return
    if col not in [C[n] for n in MARKS + ('Reel',)]:
        self.last_click = (_key(e), time.monotonic(), QCursor.pos(), False)      # a double click may follow
    if col == C['Loop']:
        self.play_clicked(e)
    elif col == C['Reel']:
        self.pick_event(e, _key(e) not in self.picks())
    elif col in (C['Right'], C['Wrong']):
        self.verdict(e, col == C['Right'])
    elif col == C['Hide']:
        self.toggle_hidden(e)
    elif col == C['Copy']:
        self.delete_copy(e) if e.get('copy') else self.duplicate(e)
    else:
        self.toggle_options(row, col)


def _cell_pressed(self, row, col):
    """The second click of a double click that came down on another line, because the list had moved
    (double_of): it plays the event of the first click."""
    first = self.double_of(self.row_ev[row] if 0 <= row < len(self.row_ev) else None)
    if first is not None:
        self.row_double(next(n for n, r in enumerate(self.row_ev) if r is first), -1)
        self.last_click = (None, time.monotonic(), None, False)       # letting go of the mouse is no click of its own


Main.cell_pressed = _cell_pressed


def _row_double(self, row, col):
    """A double click on an event plays it again, with its options open. Its first click was a
    click already (cell_clicked), so on a mark there is nothing more to do, but the tick turns back."""
    e = self.row_ev[row] if 0 <= row < len(self.row_ev) else None
    first = self.double_of(e)
    self.last_click = NO_CLICK
    if first is not None:
        e, col = first, -1
    if e is None or col in [C[n] for n in MARKS]:
        return
    if col == C['Reel']:
        return self.cell_clicked(row, col)
    if self.open_key != _key(e):
        self.set_open(_key(e))
    row = next((n for n, r in enumerate(self.row_ev) if r is e), None)
    if row is not None:
        self.cue_row(row, 0)


def _double_of(self, e):
    """The event a double click is meant for, when its second click came down on another line (e, or
    None for an options line), else None. The first click of a double click opens the event; that closes
    the options of an event above it, the list moves up under the mouse and the second click, on the same
    spot, is on the line below. The event meant is the one of the first click."""
    k, at, where, moved = self.last_click
    if not (k and moved) or (e is not None and _key(e) == k) or time.monotonic() - at > QApplication.doubleClickInterval() / 1000 + 0.1:
        return None
    if (QCursor.pos() - where).manhattanLength() > 8:        # the mouse went elsewhere: a click of its own
        return None
    return next((r for r in self.row_ev if r is not None and _key(r) == k), None)


Main.double_of = _double_of


def _mark_loop(self, e):
    """The play mark of the event that plays. Only the line that was lit and the new one change."""
    was, self.lit = self.lit, e
    for x in ((was,) if _same(was, e) else (was, e)):
        n = None if x is None else next((n for n, r in enumerate(self.row_ev) if r is x), None)
        if n is None and x is not None:      # a newer object of the same event, or one clip of a pit stop in two
            n = next((n for n, r in enumerate(self.row_ev) if r is not None and _key(r) == _key(x)), None)
        it = None if n is None else self.table.item(n, C['Loop'])
        if it is None:
            continue
        on = _same(x, e)
        wait = on and _same(self.cueing, e)       # asked for, rF2 is not there yet
        it.setText('\u2026' if wait else '\u25a0' if on else '\u25b6')
        it.setForeground(QColor('#111111' if on else '#2ed573'))
        it.setBackground(QBrush(QColor('#f6c343')) if on else QBrush())
        it.setToolTip(PLAY_TIP[2 if wait else on])


def _play_clicked(self, e):
    if (self.loop and _same(self.loop['e'], e)) or _same(self.cueing, e):
        self.stop_loop()
        return
    if self.open_key != _key(e):
        self.set_open(_key(e))             # open its options line too
    row = next((n for n, r in enumerate(self.row_ev) if r is e), None)
    if row is not None:
        self.cue_row(row, 0)


Main.play_clicked, Main.set_open, Main.cell_clicked, Main.row_double = _play_clicked, _set_open, _cell_clicked, _row_double


def _hfile(self):
    return self.vfile()[:-5] + '.hidden.json'


def _hidden(self):
    if not self.race:
        return {}
    if getattr(self, '_hidden_for', None) != self.race['path']:
        self._hidden_d = read_json(self.hfile(), {})
        if not isinstance(self._hidden_d, dict):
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
    write_json(self.hfile(), d, ensure_ascii=False, indent=1)
    self.sync(e)
    self.auto_stale()


def _kinds_changed(self, *_):
    save_settings(kinds_only=[k for k, b in self.kind_btns.items() if b.isChecked()], kinds_known=KINDS)
    self.fill()


Main.hfile, Main.hidden, Main.toggle_hidden, Main.kinds_changed = _hfile, _hidden, _toggle_hidden, _kinds_changed


def _pfile(self):
    return self.vfile()[:-5] + '.picks.json'


def _picks(self):
    if not self.race:
        return {}
    if getattr(self, '_picks_for', None) != self.race['path']:
        self._picks_d = read_json(self.pfile(), {})
        if not isinstance(self._picks_d, dict):
            self._picks_d = {}
        self._picks_for = self.race['path']
    return self._picks_d


def _pick_event(self, e, on):
    d, k = self.picks(), _key(e)
    if on:                                 # ticked again: with what the script or the rules had set on it (camera, length, comment)
        d[k] = self.unticked.pop(k, None) or dict(et=round(e['t'], 2), clock=e['clock'], kind=e['kind'], text=e['text'], **(dict(moment=e) if e['kind'] == 'moment' else {}))
    elif k in d:
        self.unticked[k] = d.pop(k)
    write_json(self.pfile(), d, ensure_ascii=False, indent=1)
    it = next((self.table.item(n, C['Reel']) for n, r in enumerate(self.row_ev) if r is not None and _key(r) == k), None)
    if it is not None:
        it.setCheckState(Qt.Checked if on else Qt.Unchecked)
        self.overlay.marked()              # its card can come or go with the tick (a script's comment)
        self.cards_soon()
    n = len([r for r in self.row_ev if r is not None])
    self.listed = '%d of %d events  ·  ' % (n, len(self.events))
    self.show_filter()
    self.auto_stale()


def _clear_picks(self):
    """Untick the whole Reel column, also events the filter does not show.
    Your clips, cameras, comments and verdicts stay."""
    n = len(self.picks())
    if not n or QMessageBox.question(self, 'Clear reel', 'Untick all %d events in the Reel column?\n\n'
                                     'Clip times, cameras, comments and verdicts stay.' % n) != QMessageBox.Yes:
        return
    self._picks_d = {}
    write_json(self.pfile(), {})
    self.forget_place()
    self.place_moments()
    self.render_auto()
    self.fill()
    self.say('reel cleared: %d events unticked' % n)


Main.pfile, Main.picks, Main.pick_event, Main.clear_picks = _pfile, _picks, _pick_event, _clear_picks


def _columns_changed(self, *_):
    """Saved half a second after the last step of a drag, not at every step of it."""
    if self.col_wait is None:
        self.col_wait = QTimer(self)
        self.col_wait.setSingleShot(True)
        self.col_wait.timeout.connect(lambda: save_settings(columns8=[self.table.columnWidth(i) for i in range(self.table.columnCount())]))
    self.col_wait.start(500)


Main.columns_changed, Main.col_wait = _columns_changed, None
Main.options_row, Main.toggle_options, Main.mark_loop = _options_row, _toggle_options, _mark_loop
Main.wfile, Main.words = _wfile, _words
Main.own_camera, Main.clip, Main.shots, Main.plain_shots = _own_camera, _clip, _shots, _plain_shots
Main.clean_shots, Main.own_shots, Main.list_shots = _clean_shots, _own_shots, _list_shots


Main.lfile, Main.loops, Main.loop_times = _lfile, _loops, _loop_times


def _parts(self, e, pick=None):
    """[(event, from, to)]: the reel clips of an event. One, but a pit stop
    has two (user, 12 Dec 2026): until the car stops, then as it rejoins the
    track. Times and cameras: the filming style. Not if you set its clip or camera."""
    s = e.get('stop')
    p = (self.picks().get(_key(e)) or {}) if pick is None else pick
    f = lambda k: self.film['pit stop', k]
    if e['kind'] == 'pit stop' and s and f('two clips') and not self.loops().get(_key(e)) and not {'before', 'after', 'film', 'shots'} & set(p):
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
    groups = self.clear_cuts(reel.groups(self.race, items, self.film_merge(), self.comment_time()), self.clip)
    if self.race:                                # rF2 plays no further than 0.3 s before the end: a clip that ends later never ends
        end = self.race['length'] - 0.3
        for g in groups:
            g['b'] = max(g['a'], min(g['b'], end))
    return groups


def _clear_cuts(self, groups, clip):
    """The clips, kept clear of the changes from one TV camera to the next
    (tvcuts). A start or end you set by hand on an event stays, and so do both of an
    event with a list of cameras: their times count from its start."""
    keep, each = self.film['highlights', 'clear of tv cuts'], self.comment_time()
    if not keep or not tvcuts.cameras(self.race):
        return groups

    def mine(e, k):
        if not e.get('part') and clip(e).get('shots'):
            return True
        v = self.loops().get(_key(e)) or {}
        sec = e['kind'] if (e['kind'], k) in filming.KNOWN else 'other events'
        return k in v and abs(v[k] - (e['dur'] if k == 'after' and 'dur' in e else self.film[sec, k])) > .05
    listed = lambda e: not e.get('part') and bool(clip(e).get('shots'))
    for g in groups:
        ev = g['ev']
        shots = reel.shots(g, each, lambda x, a, b: self.shots(x, clip(x), a, b), listed)[0]
        g['a'], g['b'] = tvcuts.clear(
            self.race, g['a'], g['b'], shots, keep, reel.when(ev[0]) - reel.LEAD, reel.when(ev[-1]) + reel.TAIL, reel.LEAST,
            lambda a, b: len(ev) == 1 or bool(reel.turns(ev, a, b, each)), (any(mine(e, 'before') for e in ev), any(mine(e, 'after') for e in ev)))
    return groups


def _comment_time(self):
    """How long the overlay's comment bar keeps each comment, in seconds."""
    return getattr(self.overlay, 'layout_d', dict(elements={}))['elements'].get('comment', {}).get('opts', {}).get('hold', 5)


Main.comment_time = _comment_time


def _merge_changed(self, *_):
    self.merge_m.setEnabled(self.merge_box.isChecked())
    self.save_rules()
    if self.race and not self.style_loading:
        self.render_auto()


def _clip_shots(self, g, clip):
    """(views, what each event's turn is) of a clip: reel.shots, with the views
    inside it kept clear of the TV cameras' own changes as well. The views of an
    event's list of cameras stay where they were written."""
    each = self.comment_time()
    shots, marks = reel.shots(g, each, lambda x, a, b: self.shots(x, clip(x), a, b), lambda e: not e.get('part') and bool(clip(e).get('shots')))
    ends = [t for t, _ in marks[1:]] + [g['b']]
    fixed = {x[0] for (a, e), b in zip(marks, ends) if not e.get('part') and clip(e).get('shots') for x in shots if a < x[0] < b}
    return tvcuts.inside(self.race, shots, marks, g['b'], self.film['highlights', 'clear of tv cuts'], reel.LEAST, reel.when, reel.LEAD, reel.TAIL, fixed)


def _solo(self, e):
    """(from, to, views) of one event played by itself."""
    c = self.clip(e)
    g = self.clear_cuts([dict(a=e['t'] - c['before'], b=e['t'] + c['after'], ev=[e])], self.clip)[0]
    return g['a'], g['b'], self.clip_shots(g, self.clip)[0]


Main.clip_shots, Main.solo = _clip_shots, _solo
Main.reel_groups, Main.clear_cuts, Main.merge_changed = _reel_groups, _clear_cuts, _merge_changed


def _play_reel(self, mode, start=None):
    """mode: 'picked' = the video (the ticked events), 'all' = the list, 'from' = the list from
    an event down. start: the key of the event to begin at ('from' without it: the selected line)."""
    if not self.race:
        return
    self.pick_what('video' if mode == 'picked' else 'list')
    why = self.rf2_why() or rf2.wait()
    if why:                                  # said where the user looks, not only in the log
        self.say('reel refused: ' + why)
        self.tell('Not played: %s.' % why)
        return
    listed = [r for r in self.row_ev if r is not None]
    if mode == 'picked':
        p, evs = self.picks(), self.reel_events()
    elif mode == 'from':
        row = self.table.currentRow()
        e0 = next((r for r in listed if _key(r) == start), None) if start else None
        if e0 is None:
            e0 = self.row_ev[row] if 0 <= row < len(self.row_ev) else None
        if e0 is None and row > 0:
            e0 = self.row_ev[row - 1]
        if e0 is None:                       # no line is selected: from the open event, the one in the yellow frame
            e0 = next((r for r in listed if _key(r) == self.open_key), None)
        if e0 is None:
            self.say('play from selected: click an event first')
            self.tell('Not played: click an event in the list first.')
            return
        evs = listed[listed.index(e0):]
    else:
        evs = listed
    if not evs:
        self.say('nothing to play (%s)' % mode)
        self.tell('Not played: %s.' % ('no events are ticked for the video' if mode == 'picked' else 'no events in the list'))
        return
    clips = self.reel_groups(evs)
    self.reel = dict(clips=clips, i=0, mode=mode)
    self.say('reel %s: %d events in %d clips, %s to %s' % (mode, len(evs), len(clips), evs[0]['clock'], evs[-1]['clock']))
    i = next((i for i, g in enumerate(clips) if any(_key(e) == start for e in g['ev'])), 0)
    self.reel['i'] = i
    if mode == 'picked':                     # the button's numbers, now that they are known
        self._video = (len(evs), [{_key(e) for e in g['ev']} for g in clips], sum(g['b'] - g['a'] for g in clips), set(p) - set(self.hidden()))
    self.loop = self.cueing = None
    self.cue_n += 1
    self.mark_loop(None)
    self.show_transport()
    for x in (self.go_btn, self.now_lbl):
        x.repaint()                          # "going to the clip" is seen before rF2 answers
    self.reel_start(i, cue=True)
    self.show_transport()


def _on_show(marks, cards=False):
    """The clip for the overlay, [(from, event)]: its comment bar speaks of the
    event on screen only. None for the first lap: there it goes by the time,
    unless it has cards of its own (a script)."""
    if marks[0][1]['kind'] == 'first lap' and not cards:
        return None
    return [[round(t, 2), [round(e['t'], 2), e['kind'], e['car'], e['other'], e.get('part')]] for t, e in marks]


def _has_cards(self, e):
    return bool((self.all_words().get(_key(e)) or {}).get('cards'))


def _cut_scene(self, evs):
    """The overlay scene a script's cut asks for ("scene": start, race or finish), or
    None: the overlay goes by the time. A rolling start has nothing before the green,
    so a grid shot needs it (user 2026-12-22)."""
    p = self.picks()
    return next((p[_key(x)]['scene'] for x in evs if (p.get(_key(x)) or {}).get('scene')), None)


Main.has_cards, Main.cut_scene = _has_cards, _cut_scene


def _reel_start(self, i, cue=False):
    R = self.reel
    R['i'] = i
    g = R['clips'][i]
    e, a, b = g['ev'][0], g['a'], g['b']
    st = rf2.status()
    pos, jump = st.get('pos') if st.get('live') else None, cue
    if cue:
        why = self.cue(a, None)
        if why:
            self.say('reel refused: ' + why)
            self.reel = self.loop = None
            self.mark_loop(None)
            self.mark_auto_line(None)
            self.tell('Not played: %s.' % why)
            return
    elif pos is None or not (a - 0.5 <= pos <= a + 0.5):
        self.send(lambda: rf2.seek(a))       # next clip is not right after this one: jump, also a little back, so its start is not lost
        self.loop_hold = time.monotonic() + 1.5
        jump = True
    shots, marks = self.clip_shots(g, self.clip)
    self.loop = dict(a=a, b=b, e=e, shots=shots, marks=marks, stage=-1, reel=True, play=_on_show(marks, self.has_cards(e)),
                     scene=self.cut_scene(g['ev']), wait=time.monotonic() + 5.0 if jump else None, sought=jump)
    self.show_shot(self.loop, 0)             # with the jump, not after it: the overlay speaks of this clip already
    if cue and self.rec.armed:
        self.rec.wait_for(R)                 # it plays once OBS records
    elif cue:
        self.send(rf2.play)
        self.loop_hold = time.monotonic() + 1.5
    self.mark_loop(e)
    self.mark_auto_line(e)
    self.show_transport()
    self.say('reel %d/%d: %s' % (i + 1, len(R['clips']), '  +  '.join('%s %s %s' % (x['clock'], x['kind'], x['text']) for x in g['ev'])))


Main.play_reel, Main.reel_start = _play_reel, _reel_start


def _start_loop(self, e):
    self.reel = self.cueing = None
    c = self.clip(e)
    a, b, shots = self.solo(e)
    self.loop = dict(a=a, b=b, e=e, shots=shots, stage=-1, play=_on_show([(a, e)], self.has_cards(e)), scene=self.cut_scene([e]))
    self.show_shot(self.loop, 0)             # before it plays, not a moment into the clip
    self.send(rf2.play)
    self.loop_hold = time.monotonic() + 1.5
    self.mark_loop(e)
    self.say('looping %s %s: %.1f -> %.1f s, camera %s' % (e['clock'], e['kind'], a, b, c['camera']))
    self.show_transport()


def _stop_loop(self):
    """Ends the video or the loop. rF2 is paused only while it has this replay loaded: a command
    before a session is loaded can crash rF2."""
    L = self.loop
    if L and L.get('reel'):
        self.set_stopped(_key(L['e']))            # where "From: where it stopped" goes on
    if L:
        self.say('loop stopped')
    self.loop = self.reel = self.cueing = None
    self.cue_n += 1                               # a check that still waits is not for anything now
    self.mark_loop(None)
    self.mark_auto_line(None)
    if self.race and rf2.matches(self.race['length']):
        self.send(rf2.pause)
    self.show_transport()


def _show_shot(self, L, stage):
    _, slot, cam = L['shots'][stage]

    def go():
        if slot is not None:
            rf2.focus(slot)
        rf2.view(cam)
    self.send(go)
    L['stage'] = stage
    if stage not in L.setdefault('said', set()):       # once for each view: a loop does not fill the Log
        L['said'].add(stage)
        self.say('camera: %s on %s' % (cam, drivers.at(self.race, slot, rf2.status().get('pos') or 0)))


Main.show_shot = _show_shot


def _loop_tick(self, st):
    L = self.loop
    if not L or not st.get('live') or st.get('pos') is None:
        return
    if time.monotonic() < getattr(self, 'loop_hold', 0):
        return                       # rF2's clock still catching up after a jump
    if getattr(self, 'rf2_fails', 0) >= 3:
        return self.halt('rF2 does not answer')     # three rF2 commands in a row failed
    pos = st['pos']
    # the clip ends at its end, or 0.3 s before the end of the replay: rF2 goes no further
    rl = min(self.race['length'], st.get('length') or self.race['length'])
    end = min(L['b'], rl - 0.3)
    # a clip that runs to the end of the replay also ends when rF2 has stopped there by itself
    # (where exactly rF2 stops is not measured: anywhere in the last 3 s counts)
    at_end = L['b'] >= rl - 0.3 and st['rate'] < 0.05 and pos >= rl - 3.0
    if L.get('wait'):                # after a jump: not on to the next clip before rF2 is seen in this one
        if not (L['a'] - 1.0 <= pos < end) and time.monotonic() < L['wait']:
            return
        L['wait'] = None
    lost = L.get('sought') and not (L['a'] - 2.0 <= pos <= max(end, L['a'] + 3.0))      # rF2 did not make the jump
    if L.get('reel') and (pos >= end or at_end) and not lost:
        R = self.reel
        if R and R['i'] + 1 < len(R['clips']):
            self.reel_start(R['i'] + 1)
        else:
            self.say('reel finished')
            self.rec.finished = True         # played to its end: the recording is not cut short
            self.stop_loop()
            self.set_stopped(None)           # it played to the end: nothing to go on from
        return
    if pos >= end or pos < L['a'] - 2.0:
        L['ignored'] = L.get('ignored', 0) + 1 if lost else 0
        if L['ignored'] >= 3:
            return self.halt('rF2 does not answer')     # three jumps in a row that rF2 did not make
        self.send(lambda: rf2.seek(L['a']))
        self.show_shot(L, 0)         # with the jump; nothing is sent if rF2 is on that car and camera already
        self.loop_hold = time.monotonic() + 1.5
        L['sought'] = True
        return
    L['sought'], L['ignored'] = False, 0
    on = [e for t, e in L.get('marks', ()) if t <= pos]
    if on and on[-1] is not L['e']:          # a merged clip: the next of its events is on
        L['e'] = on[-1]
        self.mark_loop(L['e'])
        self.mark_auto_line(L['e'])
    # the camera for this moment of the clip
    stage = max(i for i, sh in enumerate(L['shots']) if i == 0 or pos >= sh[0])
    if stage != L['stage']:
        self.show_shot(L, stage)
    if st['rate'] < 0.05:            # paused in rF2 itself: keep the loop going, but not for ever
        if L.get('plays', 0) >= 3:
            return self.halt('rF2 does not play')       # three PLAYs did not get rF2 moving
        L['plays'] = L.get('plays', 0) + 1
        # No driver name: rF2 is not playing a replay normally (seen 12 and 20 Dec 2026, frozen while
        # PLAY was sent 4 times a second). Nothing is sent then, but it counts as a try.
        if (st.get('driver') or '').strip():
            self.send(rf2.play)
        self.loop_hold = time.monotonic() + 1.5
    else:
        L['plays'] = 0


def _halt(self, why):
    """rF2 does not do what it is asked: the video or loop is stopped, and the user is told why."""
    self.rf2_fails = 0
    self.say('%s: the loop is stopped' % why)
    self.rec.cut = why
    self.stop_loop()
    self.tell('%s: stopped.' % why, 60)


Main.halt = _halt


Main.start_loop, Main.stop_loop, Main.loop_tick = _start_loop, _stop_loop, _loop_tick


def _verify(self, e, n=None):
    if n is not None and (n != self.cue_n or self.cueing is not e):
        return                       # stopped, or another event was asked for since
    st = rf2.status()
    if not st.get('live') or st.get('pos') is None:
        self.say('cue %s %s: rF2 does not answer any more' % (e['clock'], e['kind']))
        self.cueing = None
        self.mark_loop(None)
        return self.tell('Not played: rF2 stopped answering.')
    first = self.solo(e)[2][0][1]
    want = drivers.names(self.race, first) if first is not None else None
    good = abs(st['pos'] - (e['t'] - self.loop_times(e)[0])) < 1.0 and st['rate'] < 0.05 and (want is None or (st['driver'] or '').strip() in want)
    self.say('cue %s %s: rF2 at %.2f s, %s, %s -> %s' % (
        e['clock'], e['kind'], st['pos'], 'paused' if st['rate'] < 0.05 else 'PLAYING', st['driver'],
        'OK' if good else 'NOT WHERE ASKED'))
    if good:
        self.start_loop(e)
    else:
        self.cueing = None
        self.mark_loop(None)
        self.tell('Not played: rF2 did not go to the event. Press play again.')


def _send(self, fn):
    try:
        fn()
        self.rf2_fails = 0
    except Exception as x:
        if isinstance(x, OSError) and not isinstance(x, urllib.error.HTTPError):    # rF2 did not answer (not a wrong camera name): three in a row stop a playing video (loop_tick)
            self.rf2_fails = getattr(self, 'rf2_fails', 0) + 1
        self.say('rF2 command failed: %s' % x)


Main.tick, Main.cue_row, Main._verify, Main.send, Main.cue = _rf2_tick, _cue_row, _verify, _send, _cue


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
    for slot, r in sorted(self.race['roster'].items(), key=lambda kv: drivers.label(self.race, kv[0])):
        self.cam_car.addItem('%s  (%s)' % (drivers.label(self.race, slot), self.car_of(slot)), slot)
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
    write_json(CAMFILE, d, ensure_ascii=False, indent=1)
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
    this track (trackside), in the list order; else the default. A default marked
    "don't use" is replaced by the first view of its kind that has no mark, if there is one."""
    for name in rf2.VIEWS:
        if self.marks_for(name, slot) == job:
            return name
    usual = DEFAULT_VIEW.get(job) or 'cockpit'
    if self.marks_for(usual, slot) != 'no':
        return usual
    track = _is_track_view(usual)
    use = next((n for n in rf2.VIEWS if _is_track_view(n) == track and not self.marks_for(n, slot)), usual)
    said, what = self.__dict__.setdefault('_view_said', set()), (job, self.race['track'] if track else self.car_of(slot), use)
    if what not in said and threading.current_thread() is threading.main_thread():      # once in the Log, not at every shot
        said.add(what)
        self.say('camera %s is marked "do not use" for %s and no view is marked "%s" there: %s' % (
            usual, what[1], job, '%s is used' % use if use != usual else 'it is used all the same, there is no other view without a mark'))
    return use


Main.build_cameras_tab, Main.cams, Main.fill_cameras, Main.load_cam_marks = _build_cameras_tab, _cams, _fill_cameras, _load_cam_marks
Main.car_of, Main.marks_for = _car_of, _marks_for
Main.cam_use_changed, Main.try_view, Main.view_for = _cam_use_changed, _try_view, _view_for


class TrackMapView(QWidget):
    """The track from its AI path; corners as numbered dots. Click the
    track to add a corner there (number and name asked); drag a dot along the
    track to move it, e.g. onto the apex (user 2026-12-18); right-click it to rename or remove it."""
    picked = Signal(float)
    moved = Signal(int, float)          # corner index, its new distance
    changed = Signal(int, str)          # corner index, 'rename' or 'remove'

    def __init__(self):
        super().__init__()
        self.m, self.corners, self.hover, self.drag, self.over = None, [], None, None, None
        self.rot, self.mirror = 0.0, False     # degrees, and left-right flip
        self.setMinimumSize(420, 420)
        self.setMouseTracking(True)

    def set(self, m, corners):
        self.m, self.corners = m, corners
        self.update()

    def _view_pts(self, of=None):
        import math
        a = math.radians(self.rot)
        ca, sa = math.cos(a), math.sin(a)
        out = []
        for x, y in self.m['points'] if of is None else of:
            if self.mirror:
                x = -x
            out.append((x * ca - y * sa, x * sa + y * ca))
        return out

    def _lane(self):
        return (self.m.get('pit') or {}).get('points') or []

    def _xf(self):
        pts = self._view_pts() + self._view_pts(self._lane())
        xs, ys = [p[0] for p in pts], [p[1] for p in pts]
        x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
        pad = 70                                 # room round the track for the corner names
        k = min((self.width() - 2 * pad - 90) / max(1.0, x1 - x0), (self.height() - 2 * pad) / max(1.0, y1 - y0))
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

    def _nearest_any(self, pos):
        """The track point nearest to pos, however far."""
        sc = self._screen()
        return min(range(len(sc)), key=lambda i: (sc[i].x() - pos.x()) ** 2 + (sc[i].y() - pos.y()) ** 2) if sc else None

    def _corner_hit(self, pos):
        """The index of the corner dot under pos, or None."""
        if not self.corners:
            return None
        sc, dist = self._screen(), self.m['dist']
        best, bd = None, 1e18
        for n, (d, _) in enumerate(self.corners):
            q = sc[min(range(len(dist)), key=lambda k: abs(dist[k] - d))]
            e = (q.x() - pos.x()) ** 2 + (q.y() - pos.y()) ** 2
            if e < bd:
                bd, best = e, n
        return best if bd <= 100 else None

    def paintEvent(self, ev):
        qp = QPainter(self)
        qp.setRenderHint(QPainter.Antialiasing)
        qp.fillRect(self.rect(), QColor('#15171c'))
        if not self.m:
            qp.setPen(QColor('#9aa3b2'))
            qp.drawText(self.rect(), Qt.AlignCenter, 'No AI path for this track')
            return
        pts, f = self._screen(), self._xf()
        lane = [f(p) for p in self._view_pts(self._lane())]      # the pit lane, under the track
        if lane:
            path = QPainterPath(lane[0])
            at = self._lane()
            for a, b, q in zip(at, at[1:], lane[1:]):           # in more than one piece in some track files
                (path.lineTo if abs(a[0] - b[0]) + abs(a[1] - b[1]) < 50 else path.moveTo)(q)
            qp.setPen(QPen(QColor('#6b7280'), 2, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            qp.drawPath(path)
        path = QPainterPath()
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
            big = 8 if n - 1 in (self.over, self.drag) else 5          # the one under the mouse
            qp.drawEllipse(q, big, big)
            qp.setPen(QColor('#e6e8ec'))
            qp.drawText(q + QPointF(8, -6), name)
        if self.hover is not None:
            q = pts[self.hover]
            qp.setPen(QPen(QColor('#2f6fed'), 2))
            qp.setBrush(Qt.NoBrush)
            qp.drawEllipse(q, 8, 8)
            qp.setPen(QColor('#ffffff'))
            qp.drawText(q + QPointF(10, 16), '%.0f m' % dist[self.hover])
        self._legend(qp)

    def _legend(self, qp):
        """What the dots are and what can be done with them, on the map itself."""
        qp.setPen(Qt.NoPen)
        qp.setBrush(QBrush(QColor('#f6c343')))
        qp.drawEllipse(QPointF(18, 20), 5, 5)
        for i, (text, colour) in enumerate((('= the apex of a corner', '#ffffff'), ('Move: drag the dot along the track', '#c3c9d4'), ('Add: click the track', '#c3c9d4'),
                                            ('Rename or remove: right-click the dot', '#c3c9d4'))):
            qp.setPen(QColor(colour))
            qp.drawText(QPointF(30 if i == 0 else 13, 25 + 19 * i), text)

    def mouseMoveEvent(self, ev):
        if not self.m:
            return
        if self.drag is not None:
            i = self._nearest_any(ev.position())
            d, name = self.corners[self.drag]
            self.corners[self.drag] = (round(self.m['dist'][i]), name)
            self.hover = i
        else:
            self.hover = self._nearest(ev.position())
            self.over = self._corner_hit(ev.position())
            self.setCursor(Qt.OpenHandCursor if self.over is not None else Qt.PointingHandCursor if self.hover is not None else Qt.ArrowCursor)
            self.setToolTip('Drag to move it, right-click to rename or remove it' if self.over is not None else 'Click to add a corner here' if self.hover is not None else '')
        self.update()

    def contextMenuEvent(self, ev):
        hit = self._corner_hit(QPointF(ev.pos())) if self.m else None
        if hit is None or self.drag is not None:
            return
        menu = QMenu(self)
        menu.addSection(self.corners[hit][1])
        what = {menu.addAction('Rename…'): 'rename', menu.addAction('Remove'): 'remove'}
        got = menu.exec(ev.globalPos())
        if got in what:
            self.changed.emit(hit, what[got])

    def mousePressEvent(self, ev):
        if not self.m or ev.button() != Qt.LeftButton:
            return
        hit = self._corner_hit(ev.position())
        if hit is not None:                     # a dot: drag it
            self.drag = hit
            self.corners = list(self.corners)
            self.setCursor(Qt.ClosedHandCursor)
            return
        i = self._nearest(ev.position())
        if i is not None:
            self.picked.emit(self.m['dist'][i])

    def mouseReleaseEvent(self, ev):
        if self.drag is not None:
            n, self.drag = self.drag, None
            self.setCursor(Qt.OpenHandCursor)
            self.moved.emit(n, float(self.corners[n][0]))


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


class Tick(QStyledItemDelegate):
    """The Reel tick of an event, drawn in the middle of its cell."""

    def paint(self, qp, opt, idx):
        v = idx.data(Qt.CheckStateRole)
        if v is None:
            return super().paint(qp, opt, idx)
        o = QStyleOptionViewItem(opt)
        self.initStyleOption(o, idx)
        st = o.widget.style() if o.widget else QApplication.style()
        o.features &= ~QStyleOptionViewItem.HasCheckIndicator
        st.drawControl(QStyle.CE_ItemViewItem, o, qp, o.widget)       # the cell's background
        w, h = st.pixelMetric(QStyle.PM_IndicatorWidth, o, o.widget), st.pixelMetric(QStyle.PM_IndicatorHeight, o, o.widget)
        o.rect = QStyle.alignedRect(Qt.LeftToRight, Qt.AlignCenter, QSize(w, h), opt.rect)
        o.state &= ~(QStyle.State_On | QStyle.State_Off | QStyle.State_HasFocus)
        o.state |= QStyle.State_On if Qt.CheckState(v) == Qt.Checked else QStyle.State_Off
        st.drawPrimitive(QStyle.PE_IndicatorItemViewItemCheck, o, qp, o.widget)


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
    self.corners_page = w
    self.map_check = QWidget()                 # shown when a track's map is not checked yet (user 2026-12-18)
    mc = QHBoxLayout(self.map_check)
    mc.setContentsMargins(10, 8, 10, 8)
    self.map_check.setStyleSheet('background:#2f6fed; border-radius:6px;')
    self.map_check_text = QLabel('')
    self.map_check_text.setWordWrap(True)
    self.map_check_text.setStyleSheet('color:#fff; background:transparent;')
    mc.addWidget(self.map_check_text, 1)
    ok = QPushButton('Map and corners are right')
    ok.setStyleSheet('background:#fff; color:#111; padding:6px 14px; font-weight:600;')
    ok.setToolTip('Do not show this again for this track')
    ok.clicked.connect(self.map_checked)
    mc.addWidget(ok)
    self.map_check.hide()
    v.addWidget(self.map_check)
    v.addWidget(QLabel('Each corner is one yellow dot on the map and one line in the list: how many metres from the start line its apex is, then its name '
                       '(e.g. "1450 The Cutting").'))
    self.corner_text = QPlainTextEdit()
    self.corner_text.setPlaceholderText('0 Pit Straight\n170 Hell Corner\n...')
    self.corner_text.setStyleSheet('font-family: Consolas; font-size: 10pt;')
    mid = QHBoxLayout()
    self.track_view = TrackMapView()
    self.track_view.picked.connect(self.add_corner_at)
    self.track_view.moved.connect(self.move_corner)
    self.track_view.changed.connect(self.change_corner)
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
    lw = QWidget()                              # map | list: drag the bar between them (user 2026-12-18)
    lw.setLayout(left)
    left.setContentsMargins(0, 0, 0, 0)
    sp = QSplitter(Qt.Horizontal)
    sp.addWidget(lw)
    sp.addWidget(self.corner_text)
    sp.setChildrenCollapsible(False)
    sizes = load_settings().get('corner_split')
    sp.setSizes(sizes if sizes else [600, 400])
    sp.splitterMoved.connect(lambda *_: save_settings(corner_split=sp.sizes()))
    mid.addWidget(sp)
    v.addLayout(mid, 1)
    v.addWidget(QLabel('Changes on the map are saved at once. After changing or pasting lines in the list, press Save corners. An event gets the name of the nearest corner.'))
    row = QHBoxLayout()
    self.use_corners = QCheckBox('Use corner names in events')
    self.use_corners.setChecked(bool(load_settings().get('use_corners', True)))
    self.use_corners.toggled.connect(lambda on: (save_settings(use_corners=on), self.fill(), self.overlay.marked()))
    ab = QPushButton('Copy AI prompt')
    ab.setToolTip('Copies a request for this track\'s corner list to paste into any AI; paste its answer on the right and Save')
    ab.clicked.connect(self.copy_ai_prompt)
    row.addWidget(ab)
    cb = QPushButton('From CrewChief')
    cb.setToolTip('Takes the corner names of this track from CrewChief, when it is installed on this PC. Asks before it replaces yours.')
    cb.clicked.connect(self.from_crewchief)
    row.addWidget(cb)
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
    d = read_json(CORNERS, {})
    return d if isinstance(d, dict) else {}


def _crewchief(self):
    """CrewChief's corners for the open track, checked against its bends (core/crewchief.py)."""
    name = os.path.splitext(os.path.basename(self.race['path']))[0]
    cut = replayfiles.SESSION_IN_NAME.search(name)
    return crewchief.find([self.race['track'], name[:cut.start()] if cut else name], self.tmap)


def _from_crewchief(self):
    """The button: CrewChief's corners in place of the ones there now."""
    if not self.race:
        return self.corner_info.setText('Open a replay first.')
    got = self.crewchief()
    if got.get('why'):
        return self.corner_info.setText(got['why'][:1].upper() + got['why'][1:] + '.')
    if self.corner_text.toPlainText().strip() and QMessageBox.question(
            self, 'Corners from CrewChief', 'Replace the %d corners of this track with the %d from CrewChief?' % (len(self.corners), len(got['corners']))) != QMessageBox.Yes:
        return
    self.corner_text.setPlainText('\n'.join('%g %s' % c for c in got['corners']))
    self.save_corners()
    self.corner_info.setText('%d corners from CrewChief (%s): check them on the map' % (len(got['corners']), got['source']))


def _fill_corners(self):
    db = self.corner_db()
    self.corners_from = ''
    if self.race['track'] not in db and self.tmap:             # never had any (a list you emptied stays empty)
        got = self.crewchief()
        if got.get('corners'):
            db[self.race['track']] = [list(c) for c in got['corners']]
            write_json(CORNERS, db, ensure_ascii=False, indent=1)
            self.corners_from = got['source']
            self.say('corners for %s: %d from CrewChief (its "%s"%s)' % (self.race['track'], len(got['corners']), got['source'], '' if got['exact'] else ', a version of the same track'))
        else:
            self.say('corners for %s: none yet. %s' % (self.race['track'], got['why'][:1].upper() + got['why'][1:]))
    lst = db.get(self.race['track'], [])
    m = self.tmap
    self.corner_lbl.setText('Track: %s   ·   lap %s m (from the AI path)%s' % (
        self.race['track'], '%.0f' % m['length'] if m else '?',
        '' if m else '   ·   NO AI PATH FOUND: lap distances cannot be worked out'))
    self.corner_text.setPlainText('\n'.join('%g %s' % (d, n) for d, n in lst))
    self.corners = lst
    self.corner_info.setText('%d corners%s' % (len(lst), ' from CrewChief: check them on the map' if self.corners_from else ''))
    mv = (load_settings().get('map_view') or {}).get(self.race['track'], {})
    self.track_view.rot, self.track_view.mirror = mv.get('rot', 0.0), mv.get('mirror', False)
    self.rot_slider.blockSignals(True)
    self.rot_slider.setValue(int(round(self.track_view.rot * 2)) % 720)
    self.rot_slider.blockSignals(False)
    self.rot_val.setText('%.1f\u00b0' % (self.track_view.rot % 360))
    self.track_view.set(m, lst)


def _corner_rest(text):
    """The lines of the corners box that are not a corner: no distance in them, or a # note."""
    return [x.strip() for x in text.splitlines() if x.strip() and not _parse_corners(x)]


def _save_corners(self):
    if not self.race:
        return self.corner_info.setText('Open a replay first: the corners are saved for its track.')
    lst, rest = _parse_corners(self.corner_text.toPlainText()), _corner_rest(self.corner_text.toPlainText())
    bad = len([x for x in rest if not x.startswith('#')])
    db = self.corner_db()
    db[self.race['track']] = lst
    write_json(CORNERS, db, ensure_ascii=False, indent=1)
    self.corners = lst
    self.corner_info.setText('%d corners saved' % len(lst) + ('. %d line%s without a distance not saved: see the end of the list.' % (bad, '' if bad == 1 else 's') if bad else ''))
    self.say('corners for %s: %d saved' % (self.race['track'], len(lst)))
    self.corner_text.setPlainText('\n'.join(['%g %s' % (d, n) for d, n in lst] + rest))       # what could not be read stays, to be put right
    self.track_view.set(self.tmap, lst)
    self.fill()
    self.overlay.marked()
    self.tele.look()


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
    if not self.race:
        return self.corner_info.setText('Open a replay first: the prompt names its track.')
    m = self.tmap
    L = '%.0f' % m['length'] if m else 'unknown'
    sec = ', '.join('%.0f m' % x for x in (m or {}).get('sectors', []))
    text = ('List the corners of the race track "%s" as used in rFactor 2 (lap length %s m, '
            'measured from the start/finish line%s). '
            'For each corner give the distance along the lap in metres of its apex, '
            'then its number and name, one per line, in exactly this format and nothing else:\n'
            '170 1 Hell Corner\n'
            '1450 2 Griffins Bend\n'
            'Use the official corner numbers and names. Distances in whole metres, in lap order.'
            % (self.race['track'], L, (', sector lines at ' + sec) if sec else ''))
    QApplication.clipboard().setText(text)
    self.say('AI prompt for %s copied to the clipboard' % self.race['track'])
    self.corner_info.setText('prompt copied: paste the answer on the right, then Save')


Main.crewchief, Main.from_crewchief = _crewchief, _from_crewchief


def _add_corner_at(self, d):
    n = len(_parse_corners(self.corner_text.toPlainText())) + 1
    name, ok = QInputDialog.getText(self, 'Corner at %.0f m' % d, 'Number and name (e.g. "2 Hell Corner"):', text='%d ' % n)
    if not ok or not name.strip():
        return
    self.corner_text.appendPlainText('%.0f %s' % (d, name.strip()))
    self.save_corners()


def _move_corner(self, n, d):
    """A dot was dragged on the map: its corner is now at d metres."""
    text = self.corner_text.toPlainText()
    lst, old = _parse_corners(text), getattr(self, 'corners', None) or []
    if not 0 <= n < len(old):
        return
    # the dot is the n-th of the saved corners; the list on the right may have been changed since: find it there
    i = next((i for i, x in enumerate(lst) if abs(x[0] - old[n][0]) < .01 and x[1] == old[n][1]), None)
    if i is None:
        self.track_view.set(self.tmap, old)      # the dot goes back
        return self.corner_info.setText('Not moved: this corner was changed in the list. Press Save corners first.')
    lst[i] = (d, lst[i][1])
    self.corner_text.setPlainText('\n'.join(['%g %s' % x for x in sorted(lst)] + _corner_rest(text)))
    self.save_corners()


def _change_corner(self, n, what):
    """Right-click on a dot: another name for its corner, or away with it."""
    text = self.corner_text.toPlainText()
    lst, old = _parse_corners(text), getattr(self, 'corners', None) or []
    i = next((i for i, x in enumerate(lst) if abs(x[0] - old[n][0]) < .01 and x[1] == old[n][1]), None) if 0 <= n < len(old) else None
    if i is None:
        return self.corner_info.setText('Not changed: this corner was changed in the list. Press Save corners first.')
    if what == 'rename':
        name, ok = QInputDialog.getText(self, 'Corner at %.0f m' % lst[i][0], 'Number and name (e.g. "2 Hell Corner"):', text=lst[i][1])
        if not ok or not name.strip():
            return
        lst[i] = (lst[i][0], name.strip())
    else:
        gone = lst.pop(i)
    self.corner_text.setPlainText('\n'.join(['%g %s' % x for x in lst] + _corner_rest(text)))
    self.save_corners()
    if what == 'remove':
        self.corner_info.setText('removed: %g %s' % gone)


Main.change_corner = _change_corner


def _corner_at(self, d):
    """The name of the corner nearest to d along the lap (corners sit on their apexes), round the line too."""
    if d is None or not getattr(self, 'corners', None):
        return None
    L = (self.tmap or {}).get('length') or 0
    gap = lambda cd: min(abs(cd - d), L - abs(cd - d)) if L else abs(cd - d)
    return min(self.corners, key=lambda c: gap(c[0]))[1]


def _event_text(self, e):
    t = e['text']
    if e.get('copy'):
        t = '\u29C9 COPY %d \u00b7 %s' % (e['copy'], t)
    if self.use_corners.isChecked() and e['kind'] in ('pass', 'contact', 'wall', 'wheel off', 'wing off'):
        c = self.corner_at(e.get('dist'))
        if c:
            import re
            t = re.sub(r', sector \d+$', '', t) + ', ' + c
    return t


Main.build_corners_tab, Main.corner_db, Main.fill_corners, Main.save_corners = _build_corners_tab, _corner_db, _fill_corners, _save_corners
Main.corner_at, Main.event_text, Main.add_corner_at, Main.copy_ai_prompt = _corner_at, _event_text, _add_corner_at, _copy_ai_prompt
Main.move_corner = _move_corner


# ---------------------------------------------------------------- highlights rules
RULE_KINDS = [(k, filming.KNOWN[k, 'weight'][1]) for k in ('pass', 'side by side', 'contact', 'wall', 'wheel off', 'wing off', 'pit stop', 'close rejoin', 'pit swap', 'driver change', 'off track', 'spin', 'slide', 'retired', 'rejoined')]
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
    name = drivers.at(race, lead, g)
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
    row.addWidget(QLabel('<b>Clip picking</b>'))
    self.r_rules = QComboBox()
    self.r_rules.setMinimumWidth(200)
    self.r_rules.setToolTip('Who chooses the clips. Standard: by the event weights below. Everyone: the same time on screen for each driver')
    self.r_rules.activated.connect(lambda *_: self.dir_tab.choose(self.r_rules.currentText()))
    row.addWidget(self.r_rules)
    for label, tip, do in (('Load clip picking\u2026', 'Clip picking rules from a file. They stay in this list, for every race', lambda: self.dir_tab.load_rules()),
                           ('See or change them', 'Opens the Clip picking tab', lambda: self.tabs.setCurrentWidget(self.dir_tab))):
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
    self.r_p1s.ensurePolished()               # its font as it is shown
    self.r_p1s.setMinimumWidth(max(180, self.r_p1s.fontMetrics().horizontalAdvance('until sector 1') + 90))       # room for "until sector 1", at any screen size
    self.r_p1s.setEnabled(r['p1'])
    self.r_p1.toggled.connect(self.r_p1s.setEnabled)
    row.addWidget(self.r_p1s)
    row.addStretch(1)
    left.addLayout(row)
    row = QHBoxLayout()
    row.addSpacing(24)
    row.addWidget(QLabel('Then the camera follows the closest battle. It looks again at each sector line.'))
    row.addStretch(1)
    left.addLayout(row)
    row = QHBoxLayout()
    row.addSpacing(24)
    row.addWidget(QLabel('A battle: two cars within'))
    self.r_gap = spin(0.1, 5, 0.1, r['gap'], ' s')
    row.addWidget(self.r_gap)
    row.addSpacing(16)
    row.addWidget(QLabel('Only among the first'))
    self.r_top = spin(2, 40, 1, r['top'], '', 0)
    row.addWidget(self.r_top)
    row.addWidget(QLabel('places'))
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
    self.merge_box = QCheckBox('Merge overlapping, cars within')
    self.merge_box.setChecked(self.film['highlights', 'merge overlapping'])
    self.merge_m = QSpinBox()
    self.merge_m.setRange(5, 2000)
    self.merge_m.setSuffix(' m')
    self.merge_m.setValue(round(self.film['highlights', 'merge distance']))
    self.merge_m.setEnabled(self.merge_box.isChecked())
    row.addSpacing(16)
    for x in (self.merge_box, self.merge_m):
        x.setToolTip('Events whose clips overlap in time, with the same car or cars this close on track,\n'
                     'play as one clip instead of going back for each. The camera moves from one to the next.\n'
                     'Each event gets its own turn on screen; where they are too close in time, the replay goes back for the next one.\n'
                     'The first lap and copies always stay on their own.')
        row.addWidget(x)
    self.merge_box.toggled.connect(self.merge_changed)
    self.merge_m.valueChanged.connect(self.merge_changed)
    row.addStretch(1)
    left.addLayout(row)
    self.r_out = QPlainTextEdit()
    self.r_out.setReadOnly(True)
    self.r_out.setToolTip('Click a line: the play button at the bottom starts the video from it.\nDouble-click a line: plays from it at once.\n\n'
                          'Score = type weight, x boost for focus cars; the first lap always goes in first.\n'
                          'Camera: * = a camera you set; list = more cameras, own list = yours.')
    self.r_out.viewport().setCursor(Qt.PointingHandCursor)
    self.r_out.viewport().installEventFilter(self)
    self.auto_at = None                  # key of the line chosen in the list
    self.r_out.setStyleSheet('font-family: Consolas; font-size: 9pt;')
    self.r_out.ensurePolished()
    self.r_out.setMinimumHeight(self.r_out.fontMetrics().lineSpacing() * 12)        # about 8 clips can be seen at once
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
        if ros[cid].get('safetyCar'):                # the safety car is no racing car: not offered as a driver
            continue
        nm = ros[cid].get('driver', 'slot %s' % cid)
        who = drivers.names(self.race, cid)
        num = (re.match(r'\d{1,3}(?=[_\W])', ros[cid].get('vehicle') or '') or [''])[0]
        cb = QCheckBox(nm if len(who) < 2 else '%s%s +%d' % ('#%s  ' % num if num else '', who[0], len(who) - 1))
        cb.setProperty('key', nm)
        cb.setChecked(nm in focus)
        cb.toggled.connect(self.save_rules)
        cb.setToolTip('Tick to favour the events of this driver.' if len(who) < 2 else 'Tick to favour the events of this car. Its drivers: ' + ', '.join(who))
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
            write_json(self.lfile(), self.loops(), ensure_ascii=False, indent=1)
    for cid, cb in self.r_cars.items():
        (focus.add if cb.isChecked() else focus.discard)(cb.property('key'))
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
        self.tell('Your change is saved as a new filming style, "%s". Standard stays as it is.' % name, 12)
    else:
        self.styles.save(self.style_name, filming.put(self.style_text, new))
    self.film_tab.typed(new)
    self.read_style()
    self.film_tab.refresh()
    if self.race:                            # read_style has taken the change in: the lists follow here
        self.auto_stale(True)


Main.rule_values, Main.show_rules, Main.change_style = _rule_values, _show_rules, _change_style


def _race_view(self):
    """The race as a rule set or an AI's direction sees it."""
    focus = {cid for cid, cb in self.r_cars.items() if cb.isChecked()}
    hidden = set(self.hidden())
    wrong = {k for k, v in self.verdicts.items() if (v or {}).get('verdict') == 'wrong'}
    out = lambda e: bool({_key(e), _key(dict(e, copy=0))} & (hidden | wrong))       # you hid it or marked it wrong
    return directing.Race(self.race, self.events, self.film, focus, plan=self.plan, clip=self.clip, own_camera=self.own_camera, hidden=out,
                          numbers=self.overlay.numbers(), stop_words=self.overlay.stop_words)


def _plan(self, picks, with_shots=True):
    """[(from, to, shots)] of the reel these picks make, as it will play."""
    by = {_key(e): p for e, p in picks}
    items = [x for e, p in picks for x in self.parts(e, p)]
    out = []
    for g in self.clear_cuts(reel.groups(self.race, items, self.film_merge(), self.comment_time()), lambda x: self.clip(x, by[_key(x)])):
        shots = self.clip_shots(g, lambda x: self.clip(x, by[_key(x)]))[0] if with_shots else []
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
        '%4.0f s  %s' % (show.get(c, 0), r.label(c)) for c in sorted(r.cars, key=lambda c: -show.get(c, 0))]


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
            if c['shots']:                                  # a list of cameras in place of the one
                del cut['camera']
                cut['shots'] = []
                for x in c['shots']:
                    s, to = {'camera': directing.CAM_WORD[x['cam']]}, e['other'] if x.get('car') == 'other' else x.get('car')
                    if 'secs' in x:
                        s['seconds'] = round(x['secs'], 1)
                    if to in r.cars and to != car:
                        s['film'] = 'car %s' % r.code(to)
                    cut['shots'].append(s)
        if e.get('late'):
            cut['late'] = True
        if p[k].get('scene'):
            cut['scene'] = p[k]['scene']
        w = words.get(k) or {}
        for a, b in (('comment', 'text'), ('comment2', 'alt')):
            if w.get(b):
                cut[a] = w[b]
        if w.get('cards'):
            cut['cards'] = [dict({'at': ('-' if t < r.green else '') + raceread.clock(abs(t - r.green)), 'comment': x}, **({'comment2': y} if y else {})) for t, x, y in w['cards']]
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
    write_json(self.pfile(), d, ensure_ascii=False, indent=1)
    self._picks_d = d
    self.forget_place()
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
    said = {k: dict(text=p['say'], alt=p.get('say2', ''), cards=p.get('cards') or []) for k, p in self.picks().items() if p.get('say')}
    return dict(said, **self.words())


Main.race_view, Main.plan, Main.film_merge, Main.set_reel, Main.place_moments, Main.all_words = _race_view, _plan, _film_merge, _set_reel, _place_moments, _all_words


def _render_auto(self, limit=None):
    """The reel (Reel ticks) as a list, one line per clip, in play order."""
    p = self.picks()
    rows = []
    self.video_stale()               # the style, the merging or the ticks changed
    self.auto_old = False
    clips = self.reel_groups(self.reel_events())       # as the video plays: without the hidden events
    for g in clips:
        for k, e in enumerate(g['ev']):
            rows.append((e, 0 if k else g['b'] - g['a'], p[_key(e)].get('auto')))
    used = sum(r[1] for r in rows)
    out = ['%d clips%s, %.0f s%s' % (len(clips), ' with %d events' % len(rows) if len(rows) > len(clips) else '', used, (' of %.0f s' % limit) if limit else ''),
           '%-8s %7s  %-10s %-6s %-18s %s' % ('Time', 'Length', 'Type', 'Score', 'Camera', 'Event   (point at the list for what the columns mean)')]
    self.r_lines = {}
    green = next((e['t'] for e in self.events if e['kind'] == 'start'), 0.0)
    for e, ln, score in rows:
        self.r_lines.setdefault(_key(e), len(out))
        mine, c = self.own_camera(e), None if e.get('part_cam') else self.clip(e)
        cam = CAM_ICON[e.get('part_cam') or c['camera']].split('  ')[1] + (' *' if mine else '')
        if c and c['shots']:
            cam = ('own list (%d)' if self.own_shots(e) else 'list (%d)') % len(c['shots'])
        out.append('%-8s %s  %-10s %-6s %-18s %s' % (raceread.clock(e['at'] - green) if 'at' in e else e['clock'], '%5.1f s' % ln if ln else ' merged', e['kind'],
                   'always' if e['kind'] == 'first lap' else ('' if score is None else '%g' % score),
                   cam,
                   ('rejoins: ' if e.get('part') == 'out' else '') + self.event_text(e)))
    self.r_out.setPlainText('\n'.join(out))
    self.r_out.setLineWrapMode(QPlainTextEdit.NoWrap)
    self.mark_auto_line(self.loop['e'] if self.loop and self.loop.get('reel') else None)


def _reel_events(self):
    """The events of the video, in play order: ticked in the Reel column and not hidden."""
    p, h = self.picks(), self.hidden()
    return [e for e in self.events if _key(e) in p and _key(e) not in h]


def _auto_stale(self, rows=False):
    """The Auto highlights list is of before (a tick, a clip, a hidden event, the style). It is
    written again a moment later if that tab is in front, else when it is next shown: a tick in
    a long race stays quick. rows: the open event's options line is of before too."""
    self.auto_old, self.opts_old = True, self.opts_old or rows
    if self.auto_wait is None:
        self.auto_wait = QTimer(self)
        self.auto_wait.setSingleShot(True)
        self.auto_wait.timeout.connect(self.auto_fresh)
    self.auto_wait.start(500)


def _auto_fresh(self):
    if not self.race:
        return
    if self.opts_old:
        self.opts_old = False
        j = next((n for n, r in enumerate(self.row_ev) if r is None), None)
        if j:
            self.options_row(j, self.row_ev[j - 1])
    if self.auto_old and self.tabs.tabText(self.tabs.currentIndex()) == 'Auto highlights':
        self.render_auto()


Main.render_auto, Main.reel_events, Main.auto_stale, Main.auto_fresh = _render_auto, _reel_events, _auto_stale, _auto_fresh
Main.auto_old, Main.opts_old, Main.auto_wait = False, False, None


def _mark_auto_line(self, e):
    """In the Auto highlights list: the clip that plays in yellow, the line
    chosen to continue from in blue."""
    from PySide6.QtGui import QTextCursor, QTextFormat
    from PySide6.QtWidgets import QTextEdit
    lines, out = getattr(self, 'r_lines', None) or {}, []
    at = self.stopped_at if self.from_box.currentData() == 'stopped' else self.auto_at       # where Play would start
    for key, back, text in ((at, '#2f6fed', '#ffffff'), (_key(e) if e else None, '#f6c343', '#111111')):
        if key not in lines:
            continue
        sel = QTextEdit.ExtraSelection()
        sel.format.setBackground(QColor(back))
        sel.format.setForeground(QColor(text))
        sel.format.setProperty(QTextFormat.FullWidthSelection, True)
        sel.cursor = QTextCursor(self.r_out.document().findBlockByNumber(lines[key]))
        out.append(sel)
    self.r_out.setExtraSelections(out)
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
    self.set_here(key, True)             # the play button at the bottom starts from this line now
    self.pick_what('video')
    self.pick_from('here')
    L = self.loop
    bar = self.r_out.verticalScrollBar().value()
    self.mark_auto_line(L['e'] if L and L.get('reel') else None)
    self.r_out.verticalScrollBar().setValue(bar)


def _event_filter(self, obj, ev):
    if ev.type() == QEvent.Wheel and obj.property('no_wheel') and not obj.hasFocus():
        ev.ignore()                  # a box of an event's camera list: the wheel is for the list of events
        return True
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


# One play control for the whole program (user, 21 Dec 2026: "difficult to follow with several
# play buttons"). The button says what it will play and stops what plays; "Play:" is what,
# "From:" is where it starts; the text beside them says what plays, or why it cannot.
WHAT = (('video', 'Video (ticked events)', 'The events ticked in the Reel column, as one video, from the first to the last.'),
        ('list', 'Listed events', 'Every event in the Events list as it is filtered, top to bottom.'),
        ('event', 'Open event, looped', 'The event that is open in the Events list, again and again.'),
        ('rf2', 'rF2 only (no cameras)', 'Lets the replay in rF2 run on from where it is. Studio chooses no cameras and no clips.'))
FROM = (('start', 'the start'), ('here', 'the open event'), ('stopped', 'where it stopped'))
VIDEO_TABS = ('Auto highlights', 'Scripted highlights', 'Overlay', 'Telemetry')      # on these, Play means the video
GO_STYLE = {False: 'QPushButton { font-weight:bold; padding:7px 22px; background:#2ed573; color:#10141a; } QPushButton:disabled { background:#2c313a; color:#6b7280; }',
            True: 'QPushButton { font-weight:bold; padding:7px 22px; background:#ff6b6b; color:#10141a; }'}
NOW_STYLE = {'play': 'color:#f6c343; font-weight:600;', 'no': 'color:#ffa94d;', 'hint': 'color:#9aa3b2;', 'good': 'color:#4bd07a; font-weight:600;'}
REC_STYLE = ('QPushButton{background:#5c1f26; color:#ffd9dc; font-weight:600; padding:6px 12px; border-radius:5px;}'
             'QPushButton:hover{background:#7a2932;} QPushButton:disabled{background:#2a2d35; color:#6b7280;}')


def _name(e, n=48):
    s = '%s %s %s' % (e['clock'], e['kind'], e['text'])
    return s if len(s) <= n else s[:n - 1].rstrip() + '\u2026'


def _build_transport(self, bar):
    self.cueing, self.cue_n = None, 0          # the event rF2 is asked to go to, and which asking it was
    self.last_click = NO_CLICK                 # the event a click in the list opened, when, where the mouse was, did the list move
    self.card_wait = QTimer(self)              # the Card column is shown again a moment after a tick or a verdict
    self.card_wait.setSingleShot(True)
    self.card_wait.setInterval(260)            # after the overlay's own wait: the cards are made once, not at every click
    self.card_wait.timeout.connect(self.cards_late)
    self.stopped_at, self.here, self.here_line = None, None, False
    self.note, self._video, self._go, self.reel = ('', 0.0), None, None, None
    self.note_kind, self.loop_hold, self.rf2_fails = 'no', 0.0, 0
    self.go_btn = QPushButton('\u25b6 Play')
    self.go_btn.setMinimumWidth(240)
    self.go_btn.setToolTip('Plays in rF2 what "Play:" beside it says. While it plays, this button stops it and pauses rF2.\n'
                           'To keep the video, press "Play and record" beside it.\n'
                           'Keys: Space = play or stop, Esc = stop.')
    self.go_btn.clicked.connect(lambda *_: self.transport_go())
    self.rec = recording.Recorder(self)
    self.rec_btn = QPushButton('\u25cf Play and record')
    self.rec_btn.setStyleSheet(REC_STYLE)
    self.rec_btn.setToolTip('Records the video with OBS while it plays. OBS has to be open, with the right scene chosen.\n'
                            'The recording starts just before the first clip and stops after the last one, or when you press Stop.')
    self.rec_btn.clicked.connect(lambda *_: self.rec.go())
    QApplication.instance().aboutToQuit.connect(self.rec.quit)
    self.what_box, self.from_box, self.from_lbl = QComboBox(), QComboBox(), QLabel('From:')
    for k, text, tip in WHAT:
        self.what_box.addItem(text, k)
        self.what_box.setItemData(self.what_box.count() - 1, tip, Qt.ToolTipRole)
    for k, text in FROM:
        self.from_box.addItem(text, k)
    self.what_box.setToolTip('What the play button plays. It follows what you do: the Overlay, Auto highlights and\n'
                             'Scripted highlights tabs choose the video, opening or playing an event chooses that event.')
    self.from_box.setToolTip('Where it starts: at the start, at the event that is open (or the line you clicked\n'
                             'in Auto highlights), or where the last video was stopped.')
    self.now_lbl = QLabel('')
    self.now_lbl.setTextFormat(Qt.PlainText)
    self.now_lbl.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)      # a long text is cut off, it does not widen the window
    self.now_lbl.setMinimumWidth(80)
    bar.addWidget(self.go_btn)
    bar.addWidget(self.rec_btn)
    bar.addWidget(QLabel('Play:'))
    bar.addWidget(self.what_box)
    bar.addWidget(self.from_lbl)
    bar.addWidget(self.from_box)
    bar.addWidget(self.now_lbl, 1)
    bar.addWidget(self.rf2)
    for x in (self.what_box, self.from_box):
        x.setProperty('no_wheel', True)       # the wheel over them changes nothing
        x.setFocusPolicy(Qt.StrongFocus)
        x.installEventFilter(self)
    self.what_box.currentIndexChanged.connect(lambda *_: self.show_transport())
    self.from_box.currentIndexChanged.connect(self.from_changed)
    self.tabs.currentChanged.connect(self.tab_shown)
    self.video_wait = QTimer(self)
    self.video_wait.setSingleShot(True)
    self.video_wait.timeout.connect(self.video_info)
    self.keys = [QShortcut(QKeySequence(k), self) for k in (Qt.Key_Space, Qt.Key_Escape)]
    self.keys[0].activated.connect(self.key_go)
    self.keys[1].activated.connect(self.key_stop)
    self.set_stopped(None)
    self.show_transport()


def _pick_what(self, key):
    i = self.what_box.findData(key)
    if i >= 0 and i != self.what_box.currentIndex():
        self.what_box.setCurrentIndex(i)


def _pick_from(self, key):
    i = self.from_box.findData(key)
    if i < 0 or (key == 'stopped' and self.stopped_at is None):
        i = 0
    if i != self.from_box.currentIndex():
        self.from_box.setCurrentIndex(i)


def _from_changed(self, *_):
    L = self.loop
    self.mark_auto_line(L['e'] if L and L.get('reel') else None)      # the blue line is where it would start
    self.show_transport()


def _set_here(self, key, line=False):
    """The place "From" can start at: the event that was opened, or the line that was clicked in
    Auto highlights, whichever was last."""
    self.here, self.here_line = key, line
    self.from_box.setItemText(1, 'the clicked line' if line else 'the open event')
    if not line and self.auto_at is not None:
        self.auto_at = None
        self.from_changed()


def _set_stopped(self, key):
    self.stopped_at = key
    self.from_box.model().item(2).setEnabled(key is not None)
    if key is None and self.from_box.currentData() == 'stopped':
        self.from_box.setCurrentIndex(0)


def _forget_place(self):
    """Another race, or other ticks: the places to start from are of before."""
    self.auto_at = None
    self.unticked = {}                   # ticks taken off before: not of this reel any more
    if hasattr(self, 'from_box'):
        self.here = None
        self.set_stopped(None)
        self.video_stale()


def _tab_shown(self, i):
    if self.tabs.tabText(i) == 'Auto highlights' and self.auto_old and self.race:
        self.render_auto()               # ticks or clips were changed since it was written
    if self.tabs.tabText(i) in VIDEO_TABS:
        self.pick_what('video')
        if self._video is None and self.race:
            self.video_wait.start(300)
    self.show_transport()


def _video_stale(self, soft=False):
    """The video's clips and length are worked out again, a moment later (it takes a while in a
    long race). soft: only if other events are ticked now, not when just the list was filtered."""
    if soft and getattr(self, '_video', None) and self.race and self._video[3] == set(self.picks()) - set(self.hidden()):
        return
    self._video = None
    if getattr(self, 'video_wait', None) is not None and self.race and self.tabs.tabText(self.tabs.currentIndex()) in VIDEO_TABS:
        self.video_wait.start(400)       # on the other tabs a tick in the list stays quick: the button then says the number of events


def _video_info(self):
    """(events, the events of each clip, seconds) of the video as it would play now."""
    if not self.race:
        return None
    if self._video is None:
        self.video_wait.stop()
        p, evs = self.picks(), self.reel_events()
        clips = self.reel_groups(evs) if evs else []
        self._video = (len(evs), [{_key(e) for e in g['ev']} for g in clips], sum(g['b'] - g['a'] for g in clips), set(p) - set(self.hidden()))
        self.show_video()
        self.show_transport()
    return self._video


def _busy(self):
    return bool(self.loop or self.reel or self.cueing)


def _rf2_why(self):
    """Why nothing can be played in rF2 now, in plain words, or None."""
    return rf2.why(self.race['length']) if self.race else 'open a replay first'


def _transport(self):
    """What the play button does now: dict(text, why, hint, run, stop). why = it cannot, and the reason."""
    if self.busy():
        return dict(text='\u25a0 Stop', why=None, hint='', run=self.stop_loop, stop=True)
    what, why, own, hint = self.what_box.currentData(), self.rf2_why(), None, ''
    if what == 'rf2':
        if not why and (rf2.status().get('rate') or 0) > 0.05:
            return dict(text='\u25a0 Stop', why=None, hint='', run=self.stop_loop, stop=True)
        return dict(text='\u25b6 Run rF2 (no cameras)', why=why, hint='', run=lambda: self.send(rf2.play), stop=False)
    why = why or rf2.wait()                  # what follows begins with a jump: not right after the replay was loaded
    far = self.from_box.currentData() != 'start'
    key = (self.stopped_at if self.from_box.currentData() == 'stopped' else (self.here or self.open_key)) if far else None
    if what == 'video':
        v, text = self._video, 'Play video'
        n = (v[0] if v else len(set(self.picks()) - set(self.hidden()))) if self.race else 0
        i = next((i for i, ks in enumerate(v[1]) if key in ks), None) if v and far else None
        if self.race and not n:
            own = 'no events are ticked for the video'
        elif i:
            text = 'Play video from clip %d/%d' % (i + 1, len(v[1]))
        elif v:
            text = 'Play video (%d clip%s, %d:%02d)' % (len(v[1]), '' if len(v[1]) == 1 else 's', v[2] // 60, v[2] % 60)
            if far and i is None:
                hint = 'The place chosen in "From" is not in the video: it plays from the start.'
        elif n:
            text = 'Play video (%d events)' % n + (', from %s' % self.from_box.currentText() if far else '')
        run = lambda: self.play_video(key)
    elif what == 'list':
        listed = [r for r in self.row_ev if r is not None]
        i = next((i for i, r in enumerate(listed) if _key(r) == key), None) if far else None
        text = 'Play listed events from %s (%d)' % (listed[i]['clock'], len(listed) - i) if i else 'Play listed events (%d)' % len(listed)
        if self.race and not listed:
            own = 'no events in the list'
        elif far and i is None:
            hint = 'The place chosen in "From" is not in the list: it plays from the top.'
        run = lambda: self.play_reel('from' if i else 'all', key if i else None)
    else:
        row = self.table.currentRow()
        e = next((r for r in self.row_ev if r is not None and _key(r) == self.open_key), None) if self.open_key else None
        if e is None and 0 <= row < len(self.row_ev):
            e = self.row_ev[row]
        text = 'Loop ' + _name(e, 40) if e else 'Loop the open event'
        if self.race and e is None:
            own = 'click an event in the Events list first'
        run = lambda: self.play_clicked(e)
    return dict(text='\u25b6 ' + text, why=own or why, hint=hint, run=run, stop=False)


def _playing(self):
    """What plays now, in words; '' when nothing does."""
    L, R = self.loop, self.reel
    if self.cueing is not None:
        return 'Going to %s \u2026' % _name(self.cueing, 70)
    if R:
        return '%s  \u00b7  clip %d/%d  \u00b7  %s' % ('Video' if R.get('mode') == 'picked' else 'Listed events', R['i'] + 1, len(R['clips']),
                                               _name(L['e'], 70) if L else 'going to the clip \u2026')
    return 'Loop  \u00b7  ' + _name(L['e'], 70) if L else ''


def _show_transport(self, *_):
    """The play button, the two choices and the text beside them, as things are now."""
    if not hasattr(self, 'go_btn'):
        return
    self.rec.watch()
    t, now = self.transport(), self.playing()
    if now and self.rec.reel is not None:
        now = ('\u25cf REC  \u00b7  ' if self.rec.on else 'OBS starts to record \u2026  \u00b7  ' if self.loop_hold == float('inf') else 'NOT RECORDED  \u00b7  ') + now
    kind = 'play'
    if not now:
        now, kind = (self.note[0], self.note_kind) if time.monotonic() < self.note[1] else ('Cannot play: %s.' % t['why'], 'no') if t['why'] else (t['hint'], 'hint')
    listing = self.what_box.currentData() in ('video', 'list')
    state = (t['text'], not t['why'], t['stop'], now, kind, listing, self.rec.active())
    if state == self._go:
        return
    self._go = state
    self.go_btn.setText(t['text'])
    self.go_btn.setEnabled(not t['why'])
    if self.go_btn.property('stop') != t['stop']:
        self.go_btn.setProperty('stop', t['stop'])
        self.go_btn.setStyleSheet(GO_STYLE[t['stop']])
    self.now_lbl.setText(now)
    self.now_lbl.setToolTip(now)
    self.now_lbl.setStyleSheet(NOW_STYLE[kind])
    for x in (self.from_lbl, self.from_box):
        x.setVisible(listing)
    self.rec_btn.setVisible(listing and not t['stop'])
    self.rec_btn.setEnabled(not t['why'] and not self.rec.active())


def _tell(self, text, secs=8, kind='no'):
    """Says beside the play button why something was not played (kind 'good': good news); it stays for a few seconds."""
    self.note_kind = kind
    self.note = (text[:1].upper() + text[1:], time.monotonic() + secs)
    self.show_transport()


def _transport_go(self):
    t = self.transport()
    self.note = ('', 0.0)
    if t['why']:
        return self.show_transport()     # the reason is beside the button already
    t['run']()
    self.show_transport()


def _play_video(self, start=None):
    self.play_reel('picked', start)
    if self.reel and self.tabs.tabText(self.tabs.currentIndex()) not in ('Auto highlights', 'Telemetry'):      # there the list shows the clip that plays; the telemetry shows the race too
        self.tabs.setCurrentWidget(self.overlay)


def _typing(self):
    """Is the keyboard in a box where Space and Esc are for the text."""
    x = p = QApplication.focusWidget()
    while p is not None and p is not self:
        if isinstance(p, overlay_tab.QWebEngineView):              # the previews of the Overlay and Telemetry tabs have keys of their own
            return True
        p = p.parentWidget()
    return (isinstance(x, (QLineEdit, QAbstractSpinBox)) or (isinstance(x, (QPlainTextEdit, QTextEdit)) and not x.isReadOnly())
            or (isinstance(x, QComboBox) and x.isEditable()))


def _key_go(self):
    """Space. With the keyboard on a tick box, a button, a drop-down or a list of another kind it
    keeps its usual meaning there (tick, press, open): it plays only from the events list or from nothing."""
    if self.typing():
        return
    x = QApplication.focusWidget()
    if x is not None and x is not self.go_btn and x is not self.table and isinstance(x, (QAbstractButton, QComboBox, QSlider, QAbstractItemView)):
        self.keys[0].setEnabled(False)       # the key itself, to that box: the shortcut had taken it
        try:
            for kind in (QEvent.KeyPress, QEvent.KeyRelease):
                QApplication.sendEvent(x, QKeyEvent(kind, Qt.Key_Space, Qt.NoModifier, ' '))
        finally:
            self.keys[0].setEnabled(True)
        return
    self.transport_go()


def _key_stop(self):
    """Esc ends what Studio plays. A replay that just runs in rF2 is left alone, unless Play is on 'rF2 only'."""
    x = p = QApplication.focusWidget()
    while p is not None and not isinstance(p, overlay_tab.QWebEngineView):
        p = p.parentWidget()
    if p is not None:                        # in a preview: Esc lets go of the elements picked there
        self.keys[1].setEnabled(False)
        try:
            for kind in (QEvent.KeyPress, QEvent.KeyRelease):
                QApplication.sendEvent(x, QKeyEvent(kind, Qt.Key_Escape, Qt.NoModifier))
        finally:
            self.keys[1].setEnabled(True)
    elif not self.typing() and (self.busy() or self.what_box.currentData() == 'rf2'):
        self.stop_loop()


Main.build_transport, Main.pick_what, Main.pick_from, Main.from_changed, Main.set_here, Main.set_stopped = _build_transport, _pick_what, _pick_from, _from_changed, _set_here, _set_stopped
Main.forget_place, Main.tab_shown, Main.video_stale, Main.video_info, Main.busy, Main.rf2_why = _forget_place, _tab_shown, _video_stale, _video_info, _busy, _rf2_why
Main.transport, Main.playing, Main.show_transport, Main.tell, Main.transport_go, Main.play_video = _transport, _playing, _show_transport, _tell, _transport_go, _play_video
Main.typing, Main.key_go, Main.key_stop = _typing, _key_go, _key_stop
Main.mark_auto_line = _mark_auto_line
Main.rules, Main.make_first_lap, Main.first_lap_shots = _rules, _make_first_lap, _first_lap_shots
Main.build_rules_tab, Main.fill_rule_cars, Main.save_rules, Main.auto_pick = _build_rules_tab, _fill_rule_cars, _save_rules, _auto_pick




def _ask_map_check(self):
    """A track whose map and corners you have not checked: show the Corners tab and ask (user 2026-12-18)."""
    track = self.race['track']
    if (load_settings().get('map_checked') or {}).get(track) or not self.tmap:
        self.map_check.hide()
        return
    n = len(getattr(self, 'corners', []) or [])
    self.map_check_text.setText(
        '<b>Please check the map of %s before you go on</b> (Studio uses it for corner names, passes on the inside or outside, braking zones):<br>'
        '1. Is the map the right way round? Rotate it and use Mirror until it looks like the real track.<br>'
        '2. %s<br>'
        '3. Then press the button: Studio does not ask again for this track.' % (
            track, ('The corner names come from CrewChief. ' if getattr(self, 'corners_from', '') else '') + 'Each yellow dot is the apex of a corner: drag it to the right place, click the track to add a missing one, right-click a dot to rename or remove it.' if n else
            'There are no corners yet: click the track at each apex to add it (number and name), press From CrewChief if you have that program, or press Copy AI prompt and paste the answer on the right.'))
    self.map_check.show()
    self.tabs.setCurrentWidget(self.corners_page)


def _map_checked(self):
    m = dict(load_settings().get('map_checked') or {})
    m[self.race['track']] = time.strftime('%Y-%m-%d %H:%M')
    save_settings(map_checked=m)
    self.map_check.hide()
    self.say('map and corners of %s checked' % self.race['track'])


Main.ask_map_check, Main.map_checked = _ask_map_check, _map_checked

# ------------------------------------------------------------- event rules (user 2026-12-18)
def _setup_rules(self):
    st = load_settings()
    self.erules = directing.Folder(os.path.join(DATA, 'eventrules'), st.get('eventrules_installed') or {}, eventrules.SHIPPED)
    if self.erules.installed != st.get('eventrules_installed'):
        save_settings(eventrules_installed=self.erules.installed)
    self.fill_rules(st.get('event_rules') or 'Standard')
    self.rules_box.textActivated.connect(self.pick_rules)       # also when the one that is shown is picked again
    self.pick_rules(self.rules_box.currentText(), quiet=True)


def _fill_rules(self, name):
    self.rules_box.blockSignals(True)
    self.rules_box.clear()
    self.rules_box.addItems(self.erules.names())
    i = self.rules_box.findText(name)
    self.rules_box.setCurrentIndex(max(0, i))
    self.rules_box.blockSignals(False)


def _rules_trusted(self, src):
    """Event rules are a program, as clip picking rules are: may these run without a question?"""
    m = directing.mark(src)
    return m in (load_settings().get('eventrules_trusted') or []) or m in self.erules.installed.values() or m == directing.mark(eventrules.standard_source())


def _rules_known(self, name):
    try:
        return self.rules_trusted(self.erules.load(name))
    except OSError:
        return True                                  # it cannot be read, so it cannot run: pick_rules says so


def _rules_may_run(self, src, name):
    if self.rules_trusted(src):
        return True
    b = QMessageBox(QMessageBox.Warning, 'Event rules', 'Use the event rules "%s"?' % name, QMessageBox.Yes | QMessageBox.No, self)
    b.setInformativeText('It is a program, and it is new here or was changed outside Studio. A program can do anything on this PC. '
                         'Only use one from somebody you trust.')
    b.setDefaultButton(QMessageBox.No)
    if b.exec() != QMessageBox.Yes:
        return False
    m = directing.mark(src)
    save_settings(eventrules_trusted=([x for x in load_settings().get('eventrules_trusted') or [] if x != m] + [m])[-200:])
    return True


def _pick_rules(self, name, quiet=False):
    """quiet: at the start. Then nothing is asked: rules that need a question are not used, and the Log says so."""
    if not name:
        return
    keep = True
    try:
        src = self.erules.load(name)
        if quiet and not self.rules_trusted(src):
            self.rules_said = getattr(self, 'rules_said', []) + [
                'event rules %s are not used: the file is new here or was changed outside Studio. The Standard that comes with Studio is used. '
                'To use the file, pick %s in "Event rules" at the top: Studio then asks you' % (name, name)]
            src, name, keep = eventrules.standard_source(), 'Standard', False      # your choice stays saved
            self.fill_rules('Standard')
        elif not quiet and not self.rules_may_run(src, name):
            self.fill_rules(getattr(self, 'rules_used', 'Standard'))
            return self.say('event rules %s: not used' % name)
    except OSError as e:
        bad, src, name = name, eventrules.standard_source(), 'Standard'
        said = 'event rules %s could not be read: %s. Standard is used.' % (bad, str(e).rstrip('.'))
        self.fill_rules('Standard')                  # the box shows the rules in use
        if hasattr(self, 'log'):
            self.say(said)
        else:                                        # at the start: said once the Log is there
            self.rules_said = getattr(self, 'rules_said', []) + [said]
    err = eventrules.use(src, name)
    self.rules_used = name
    if keep:
        save_settings(event_rules=name)
    self.rules_box.setToolTip('Event rules in use: %s%s' % (eventrules.NAME, '\n' + err if err else ''))
    self.rules_box.setStyleSheet('QComboBox { color: #ff6b6b; }' if err else '')
    if hasattr(self, 'log'):
        self.say('event rules: %s%s' % (eventrules.NAME, '  ' + err if err else ''))
    if err and not quiet:
        QMessageBox.warning(self, 'Event rules', err)
    if not quiet and self.race:
        self.say('open the race again to read it with these rules')
    if hasattr(self, 'rules_note'):          # the list still shows what the other rules found
        self.rules_note.setVisible(bool(self.race) and eventrules.NAME != getattr(self, 'read_rules', eventrules.NAME))


def _rules_drag(self, ev):
    if any(u.toLocalFile().lower().endswith('.py') for u in ev.mimeData().urls()):
        ev.acceptProposedAction()


def _rules_drop(self, ev):
    for u in ev.mimeData().urls():
        f = u.toLocalFile()
        if not f.lower().endswith('.py'):
            continue
        try:
            text = self.erules._read(f)
        except OSError as e:
            QMessageBox.warning(self, 'Event rules', '%s: %s' % (os.path.basename(f), e))
            continue
        name = os.path.splitext(os.path.basename(f))[0]
        if os.path.normcase(os.path.dirname(os.path.abspath(f))) != os.path.normcase(os.path.abspath(self.erules.path)):
            name = self.erules.free(name) if name in self.erules.names() and self.erules.load(name) != text else name
            self.erules.save(name, text)
        self.fill_rules(name)
        self.pick_rules(name)
        ev.acceptProposedAction()


Main.setup_rules, Main.fill_rules, Main.pick_rules = _setup_rules, _fill_rules, _pick_rules
Main.rules_trusted, Main.rules_known, Main.rules_may_run = _rules_trusted, _rules_known, _rules_may_run
Main.dragEnterEvent, Main.dropEvent = _rules_drag, _rules_drop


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
    if load_settings().get('remote', True):
        try:
            w.remote = remote.Remote(w, _key, os.path.join(DATA, 'work'), VERSION)      # studioctl.py
        except OSError as e:
            w.say('commands from outside are off: %s' % e)
    if getattr(sys, 'frozen', False):
        w.ask_update()
    if len(sys.argv) > 1:
        w.open(sys.argv[1])
    sys.exit(app.exec())


if __name__ == '__main__':
    main()

