"""The Hot laps tab: every lap of the open replay, to tick and play in rF2; one lap to compare with in the telemetry overlay, also
of another session on the same track; and ticked laps written as a replay in which the cars drive together.

Two choices that must not be mixed up, so the tab says both in words, above the two lists:
  ticked laps     any number, of the open replay only: rF2 can only film a lap of the replay it has loaded
  the hot lap     one, from anywhere: the thin line in the telemetry. A telemetry file has no picture: it can be drawn, not filmed
Nothing is hidden: a lap that is odd has a note, a file that cannot be used has the reason.

core/hotlaps.py knows the laps (Lap, Guest, Found). Main (app/main.py) plays them (play_laps, lap_clips) and asks here for clips()
and video(); it calls set_race when a replay was opened, mark when something else plays, files_back for a file that was held.
app/remote.py uses the same methods as the buttons.

THE ORDER in which the laps play stands in a list of its own at the right, "Will play", with the two play buttons under it.
order: 'slow' (as it comes), 'fast' or 'own'; seq
is the user's own order. The heading of the big list sorts that list only.

SAVED in checks/<replay>.hotlaps.json (path, state): dict(ticks=[[car, lap, t0]] in the order they play, order, before, after, camera,
hot=dict(car, lap, t0) of this replay or hotlaps.keep() of another session or left out, files=[path]). A lap is found again by its car
and t0, not by its number.

THREADS. Reading a file, the search, looking for a file's own replay and writing a replay run in threads (_work). What they find
comes back through the signal `back`; an answer for another race or an older question is thrown away (turn). Of the lookings for a
file's own replay there is one at a time (find_own): each can read whole replays. A click on a replay to read waits for its turn (asked)."""
import os
import threading

from PySide6.QtCore import QAbstractTableModel, QModelIndex, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QComboBox, QDoubleSpinBox, QFileDialog, QFrame, QHBoxLayout, QHeaderView, QLabel, QListWidget, QListWidgetItem, QProgressBar,
                               QPushButton, QTableView, QTabWidget, QVBoxLayout, QWidget)

import drivers
import ghostvcr
import hotlaps
import replayfiles
import savefile
import shapes
import telemetry_tab

SAME = .01                 # s: the same start of a lap
GREY, WARN, PLAYS = '#7d8590', '#f6c343', '#f6c343'
SOURCE = {'replay': 'Replay', 'skrtel': 'SkrTelemetry', 'motec': 'MoTeC'}
SIGNS = YES, NO, ONE, OTHERS = '☑', '☐', '◉', '○'          # ticked, not ticked; the hot lap, not the hot lap
CANNOT_FILM = 'It can be drawn in the telemetry, but not filmed: rF2 only films laps of the replay it has loaded.'


def clock(s):
    """Seconds as m:ss.mmm."""
    ms = round(s * 1000)
    return '%d:%02d.%03d' % (ms // 60000, ms // 1000 % 60, ms % 1000)


def sector(s):
    return '' if s is None else clock(s) if s >= 60 else '%.3f' % s


class Rows(QAbstractTableModel):
    """The rows of a list. cols: [(title, width, pop-up, to the right?)]. cell(row, title) -> dict(text, fg, bg, tip). A model and not a
    QTableWidget: a race of 24 hours has thousands of laps."""

    def __init__(self, cols, cell):
        super().__init__()
        self.cols, self.cell, self.rows, self.big = cols, cell, [], QFont('Segoe UI Symbol', 13)

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.cols)

    def headerData(self, i, way, role):
        if way == Qt.Horizontal and role == Qt.DisplayRole:
            return self.cols[i][0]
        if way == Qt.Horizontal and role == Qt.ToolTipRole:
            return self.cols[i][2]
        if way == Qt.Horizontal and role == Qt.TextAlignmentRole:
            return self.side(i) if not self.cols[i][3] else int(Qt.AlignCenter)       # right: the arrow of the sorting would be on the word

    def side(self, i):
        where = self.cols[i][3]
        return int(Qt.AlignVCenter | (Qt.AlignRight if where else Qt.AlignCenter if where is None else Qt.AlignLeft))

    def data(self, idx, role=Qt.DisplayRole):
        if role == Qt.TextAlignmentRole:
            return self.side(idx.column())
        if role not in (Qt.DisplayRole, Qt.ForegroundRole, Qt.BackgroundRole, Qt.ToolTipRole, Qt.FontRole):
            return None
        c = self.cell(self.rows[idx.row()], self.cols[idx.column()][0])
        if role == Qt.FontRole:
            return self.big if c.get('text') in SIGNS else None
        if role in (Qt.ForegroundRole, Qt.BackgroundRole):
            v = c.get('fg' if role == Qt.ForegroundRole else 'bg')
            return QColor(v) if v else None
        return c.get('text' if role == Qt.DisplayRole else 'tip')

    def put(self, rows):
        self.beginResetModel()
        self.rows = rows
        self.endResetModel()

    def changed(self):
        """The same rows, with other marks."""
        if self.rows:
            self.dataChanged.emit(self.index(0, 0), self.index(len(self.rows) - 1, len(self.cols) - 1))


class Table(QTableView):
    """The list: a click on a cell, or Space on the line, is told with hit(row, title); a click on a heading sorts (order: title and whether
    it goes down; None = as it came). A row without a value stays at the end both ways."""
    hit, sorted = Signal(int, str), Signal()

    def __init__(self, cols, cell, space, wide, order=None):
        super().__init__()
        self.space, self.order = space, order
        self.m = Rows(cols, cell)
        self.setModel(self.m)
        self.setAlternatingRowColors(True)
        self.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.setSelectionMode(QAbstractItemView.SingleSelection)
        self.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.setWordWrap(False)
        self.setStyleSheet('QTableView { background:#20242b; alternate-background-color:#252a32; gridline-color:#2c313a; border:none; }')
        self.verticalHeader().hide()
        self.verticalHeader().setDefaultSectionSize(28)
        h = self.horizontalHeader()
        for i, (_, w, _, _) in enumerate(cols):
            self.setColumnWidth(i, w)
        h.setSectionResizeMode(self.col(wide), QHeaderView.Stretch)
        h.setMinimumSectionSize(28)
        h.setHighlightSections(False)
        h.setSectionsClickable(True)
        h.sectionClicked.connect(self.head)
        self.clicked.connect(lambda i: self.hit.emit(i.row(), self.m.cols[i.column()][0]))
        self.arrow()

    def col(self, title):
        return next(i for i, c in enumerate(self.m.cols) if c[0] == title)

    def arrow(self):
        h = self.horizontalHeader()
        h.setSortIndicatorShown(self.order is not None)
        if self.order:
            h.setSortIndicator(self.col(self.order[0]), Qt.DescendingOrder if self.order[1] else Qt.AscendingOrder)

    def head(self, i):
        t = self.m.cols[i][0]
        self.order = (t, not self.order[1] if self.order and self.order[0] == t else False)
        self.arrow()
        self.sorted.emit()

    def sort_rows(self, rows, value):
        """rows in the order of the heading. value(row, title): None = nothing to sort by."""
        if not self.order:
            return rows
        t, down = self.order
        has = [(value(r, t), r) for r in rows]
        return [r for v, r in sorted((x for x in has if x[0] is not None), key=lambda x: x[0], reverse=down)] + [r for v, r in has if v is None]

    def keyPressEvent(self, ev):
        if ev.key() == Qt.Key_Space and self.currentIndex().isValid():
            return self.hit.emit(self.currentIndex().row(), self.space)
        super().keyPressEvent(ev)


class Order(QListWidget):
    """The laps that will play, from top to bottom. A line can be dragged; Delete takes it off. The number in the data of a line is the place of
    the lap in HotLapsTab.laps."""
    moved, off = Signal(), Signal()

    def __init__(self):
        super().__init__()
        self.setDragDropMode(QAbstractItemView.InternalMove)
        self.setDefaultDropAction(Qt.MoveAction)
        self.setAlternatingRowColors(True)
        self.setStyleSheet('QListWidget { background:#20242b; alternate-background-color:#252a32; border:none; } QListWidget::item { padding:4px; }')

    def dropEvent(self, ev):
        super().dropEvent(ev)
        QTimer.singleShot(0, self.moved.emit)          # not now: Qt is still busy with the line that was dragged

    def keyPressEvent(self, ev):
        if ev.key() == Qt.Key_Delete:
            return self.off.emit()
        super().keyPressEvent(ev)

    def order(self):
        return [self.item(i).data(Qt.UserRole) for i in range(self.count())]


ORDERS = (('slow', 'slowest first'), ('fast', 'fastest first'), ('own', 'my own order'))

# The two lists: (title, width, pop-up, to the right; None = in the middle)
MINE = [('Play', 46, 'Ticked = this lap is played, and recorded when you press "Play and record". Click it, or press Space on a line.', None),
        ('', 32, 'Plays only this lap in rF2, now. Click it again to stop.', None),
        ('Driver', 210, 'Who drove at the end of the lap', False), ('Car', 190, 'The car at the end of the lap', False), ('Lap', 46, 'The number of the lap, for this car', True),
        ('Time', 84, "rF2's own lap time. Empty: rF2 gave none", True), ('S1', 68, 'The time of the first sector', True), ('S2', 68, 'The time of the second sector', True),
        ('S3', 68, 'The time of the third sector', True), ('Gap', 72, 'Behind the fastest lap of this replay, also when only some laps are listed', True), ('Note', 200, 'What is odd about this lap. No lap is left out', False),
        ('Compare', 78, 'The one lap that the telemetry overlay compares with: click to choose it, click again for none', None)]
OTHER = [('Compare', 78, 'The one lap that the telemetry overlay compares with: click to choose it, click again for none', None),
         ('Driver', 140, 'Who drove. Empty: the file does not say', False), ('Date', 124, 'When the file was begun; for a replay when it was saved', False), ('Track', 110, 'The name in the file', False),
         ('Lap', 46, 'The number of the lap. In a MoTeC log the laps are counted from its beginning', True), ('Time', 84, 'The lap time. MoTeC: from line to line', True),
         ('S1', 68, 'The time of the first sector', True), ('S2', 68, 'The time of the second sector', True), ('S3', 68, 'The time of the third sector', True),
         ('Source', 106, 'Where the lap comes from. MoTeC has 10 readings a second, SkrTelemetry and replays more', False), ('File', 190, 'The name of the file', False),
         ('Note', 200, 'What is odd about this lap, or why this file cannot be used', False)]


class HotLapsTab(QWidget):
    back = Signal(object)                # from the threads: work for the window's thread

    def __init__(self, main, cams):
        """cams: Main's CAMS, [(key, words)]."""
        super().__init__()
        # order, seq: see the head of the file; shown: what the list "Will play" shows now; said: the same for the two buttons
        # laps: all of this replay. ticks: {(car, t0)}; lost: ticks as saved whose lap is not found (they stay in the file). past: (ticks, order, seq) before
        # each change, for Undo. hot: the saved form of the hot lap; guest: the Guest, once it is read; hot_says: why it is not there
        # found: [Found] of other sessions. turn: goes up with every race and every question, so late answers are known
        # looked: this race's own added files were asked for. reading: how many readings of files run
        # asked: replays that were clicked to be read and are not in the list yet. owns: {file: its own replay or ''} with what it was found with (own_key);
        # seeks: the file whose replay is looked for now, seek_stop: ends that
        # wait: {file: (state, names of what was changed)} for a file that could not be read. plan: see video()
        self.main, self.race, self.laps, self.guest, self.found = main, None, [], None, []
        self.ticks, self.lost, self.past, self.hot, self.hot_says, self.own = set(), [], [], None, '', None
        self.files, self.wait, self.blind, self.changed_, self.now, self.plan = [], {}, False, set(), None, None
        self.turn, self.hot_turn, self.looking, self.stop, self.working, self.filling, self.looked, self.reading = 0, 0, False, threading.Event(), False, False, False, 0
        self.asked, self.owns, self.seeks, self.seek_stop, self.make_stop, self.writer = [], {}, None, threading.Event(), threading.Event(), None
        self.order, self.seq, self.shown, self.said = 'slow', [], None, None
        self.back.connect(lambda f: f())
        v = QVBoxLayout(self)
        v.setContentsMargins(6, 8, 6, 4)
        head = self.head = QLabel('<b>1. Tick the laps.</b> "Each driver\'s best" does it with one click. &nbsp; <b>2. Choose the lap to compare with</b> in the column "Compare": the telemetry draws it as the thin line.<br>'
                      '<b>3. Look at the list at the right:</b> these laps play, from top to bottom. &nbsp; <b>4. Press Play, or Play and record</b> for a video.')
        head.setWordWrap(True)
        v.addWidget(head)
        self.cams = [x for x in cams if x[0] != 'pass_behind']       # that one is about a pass
        self.pages = QTabWidget()
        self.pages.setDocumentMode(True)
        self.pages.tabBar().setDrawBase(False)         # a white line under the two
        both = QHBoxLayout()
        v.addLayout(both, 1)
        both.addWidget(self.pages, 1)
        both.addWidget(self.build_order())
        self.pages.addTab(self.build_mine(), 'Laps of this replay')
        self.pages.addTab(self.build_other(), 'Laps from other sessions')
        self.pages.setTabToolTip(0, 'Every lap of every car of the replay that is open: tick what to play, choose one to compare with')
        self.pages.setTabToolTip(1, 'Laps of other replays, SkrTelemetry files and MoTeC logs of the same track, to compare with')
        self.pages.currentChanged.connect(self.page_shown)
        v.addWidget(self.build_bottom())
        QApplication.instance().aboutToQuit.connect(self.end)
        self.set_race(None)

    def end(self):
        """Studio ends: so do the threads. A replay that is being written is taken away again, and that is waited for: else its unpacked file would stay in
        rF2's folder. 20 s: the last part that cannot be stopped is packing 64 MB, some seconds."""
        self.stop.set(), self.seek_stop.set(), self.make_stop.set()
        if self.writer:
            self.writer.join(20)

    # ------------------------------------------------------------------ the controls
    def button(self, text, tip, fn, row):
        b = QPushButton(text)
        b.setStyleSheet('padding:5px 12px')
        b.setToolTip(tip)
        b.clicked.connect(lambda *_: fn())
        row.addWidget(b)
        return b

    def build_mine(self):
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(0, 8, 0, 0)
        row = QHBoxLayout()
        v.addLayout(row)
        row.addWidget(QLabel('Tick for me:'))
        back = '\nThis takes the place of the ticks that are there. Undo brings those back.'
        self.best_btn = self.button("Each driver's best", 'The best lap of each driver. Two drivers of one car get one each.' + back, lambda: self.quick('best'), row)
        self.top_btn = self.button('Fastest 3', 'The three fastest laps; only of one driver when he is chosen in "Driver".' + back, lambda: self.quick('fastest'), row)
        self.all_btn = self.button('All of this driver', 'Every lap of the driver chosen in "Driver", or of the selected line.' + back, lambda: self.quick('driver'), row)
        self.none_btn = self.button('None', 'Takes all ticks off, also of laps that are not in sight. Undo brings them back.', lambda: self.quick('none'), row)
        self.undo_btn = self.button('Undo', 'The ticks as they were before the last change. Press again to go further back.', self.undo, row)
        row.addSpacing(18)
        row.addWidget(QLabel('Driver'))
        self.who = QComboBox()
        self.who.setMinimumWidth(170)
        self.who.setToolTip('Lists only the laps of one driver. The ticks of the others stay.')
        self.who.currentIndexChanged.connect(lambda *_: self.fill())
        row.addWidget(self.who)
        row.addWidget(QLabel('Show'))
        self.which = QComboBox()
        for k, t in (('all', 'all laps'), ('timed', 'laps with a time'), ('ticked', 'ticked laps')):
            self.which.addItem(t, k)
        self.which.setToolTip('Which laps are listed. It changes no tick.')
        self.which.currentIndexChanged.connect(lambda *_: self.fill())
        row.addWidget(self.which)
        row.addStretch(1)
        self.table = Table(MINE, self.my_cell, 'Play', 'Note', ('Time', False))
        self.table.hit.connect(self.my_hit)
        self.table.sorted.connect(self.fill)
        self.table.selectionModel().currentRowChanged.connect(lambda *_: self.buttons())
        v.addWidget(self.table, 1)
        self.count = QLabel('')
        self.count.setWordWrap(True)
        v.addWidget(self.count)
        return w

    def build_order(self):
        """The list "Will play" at the right: what plays, in which order, and the two buttons."""
        w = QFrame()
        w.setObjectName('hotorder')
        w.setStyleSheet('#hotorder { background:#20303a; border:1px solid #2f6f86; border-radius:6px; } #hotorder QLabel { background:transparent; }')
        w.setFixedWidth(350)
        v = QVBoxLayout(w)
        v.setContentsMargins(10, 8, 10, 10)
        row = QHBoxLayout()
        v.addLayout(row)
        row.addWidget(QLabel('<b>Will play</b>'), 1)
        self.by = QComboBox()
        for k, t in ORDERS:
            self.by.addItem(t, k)
        self.by.setToolTip('The order in which the laps play. Drag a line, or use Up and Down, for an order of your own.')
        self.by.setFocusPolicy(Qt.StrongFocus)
        self.by.currentIndexChanged.connect(lambda *_: self.set_order(self.by.currentData()))
        row.addWidget(self.by)
        self.play_list = Order()
        self.play_list.moved.connect(self.dragged)
        self.play_list.off.connect(self.take_off)
        self.play_list.currentRowChanged.connect(lambda *_: self.buttons())
        v.addWidget(self.play_list, 1)
        row = QHBoxLayout()
        v.addLayout(row)
        self.up_btn = self.button('Up', 'This lap plays one place earlier', lambda: self.move(-1), row)
        self.down_btn = self.button('Down', 'This lap plays one place later', lambda: self.move(1), row)
        self.off_btn = self.button('Take off', 'This lap is not played: its tick goes. Undo brings it back. Key: Delete', self.take_off, row)
        self.long_lbl = QLabel('')
        v.addWidget(self.long_lbl)
        row = QHBoxLayout()
        v.addLayout(row)
        self.go_btn = self.button('', 'Plays these laps in rF2. Nothing is recorded.', self.go, row)
        self.rec_btn = self.button('\u25cf Play and record', 'Plays these laps and records them with OBS. OBS has to be open, with the right scene chosen.', self.go_rec, row)
        self.go_btn.setStyleSheet('QPushButton { font-weight:bold; padding:8px 12px; background:#2ed573; color:#10141a; } QPushButton:disabled { background:#2c313a; color:#6b7280; }')
        self.rec_btn.setStyleSheet('QPushButton { font-weight:bold; padding:8px 12px; background:#c0303c; color:#ffffff; } QPushButton:disabled { background:#2a2d35; color:#6b7280; }')
        self.go_lbl = QLabel('')
        self.go_lbl.setWordWrap(True)
        self.go_lbl.setStyleSheet('color:%s' % WARN)
        v.addWidget(self.go_lbl)
        return w

    def build_other(self):
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(0, 8, 0, 0)
        head = QLabel('A lap of another session is only <b>compared with</b>. A lap from a telemetry file (SkrTelemetry, MoTeC) can be drawn, but not filmed: there is no picture in it. '
                      'To film it, open the replay of its session.')
        head.setWordWrap(True)
        v.addWidget(head)
        row = QHBoxLayout()
        v.addLayout(row)
        self.look_btn = self.button('Look for laps', 'Looks through your replays and the telemetry files of SkrTelemetry and MoTeC on this PC for laps of this track.\n'
                                    'The first time can take some minutes. You can use the other tabs meanwhile.', self.look, row)
        self.add_btn = self.button('Add files…', 'A replay (.Vcr), a SkrTelemetry file (.skrtel) or a MoTeC log (.ld) from any folder', self.add_files, row)
        row.addWidget(QLabel('Show'))
        self.good = QComboBox()
        self.good.addItem('all files', False)
        self.good.addItem('what can be used', True)
        self.good.setToolTip('The files of other tracks, and those that cannot be read, are at the end of the list, each with the reason.\n"What can be used" leaves them out.')
        self.good.currentIndexChanged.connect(lambda *_: self.fill_other())
        row.addWidget(self.good)
        self.look_bar = QProgressBar()
        self.look_bar.setTextVisible(False)
        self.look_bar.setFixedSize(180, 16)
        self.look_bar.hide()
        row.addWidget(self.look_bar)
        self.look_lbl = QLabel('')
        row.addWidget(self.look_lbl, 1)
        self.others = Table(OTHER, self.other_cell, 'Compare', 'Note')
        self.others.hit.connect(self.other_hit)
        self.others.sorted.connect(self.fill_other)
        v.addWidget(self.others, 1)
        return w

    def build_bottom(self):
        w = QFrame()
        w.setObjectName('hotbottom')
        w.setStyleSheet('#hotbottom { background:#20303a; border:1px solid #2f6f86; border-radius:6px; } #hotbottom QLabel { background:transparent; }')
        v = QVBoxLayout(w)
        v.setContentsMargins(10, 8, 10, 8)
        row = QHBoxLayout()
        v.addLayout(row)
        self.hot_lbl = QLabel('')
        self.hot_lbl.setTextFormat(Qt.PlainText)
        self.hot_lbl.setWordWrap(True)
        row.addWidget(self.hot_lbl, 1)
        self.clear_btn = self.button('No lap', 'The telemetry overlay compares with no hot lap any more', lambda: self.choose(None), row)
        self.own_btn = self.button('Open its replay', 'Opens the replay of the session in which this lap was driven. There the lap can be ticked and filmed.', self.open_own, row)

        def number(tip, value, most):
            x = QDoubleSpinBox()
            x.setRange(0, most)
            x.setDecimals(1)
            x.setValue(value)
            x.setSuffix(' s')
            x.setToolTip(tip)
            return x
        row = QHBoxLayout()
        v.addLayout(row)
        row.addWidget(QLabel('Playing: seconds before the line'))
        self.before = number('How long the car is shown before its lap begins', 3, 60)
        self.after = number('How long the car is shown after its lap has ended. The telemetry keeps the finished lap on screen.', 3, 60)
        row.addWidget(self.before)
        row.addWidget(QLabel('after'))
        row.addWidget(self.after)
        row.addSpacing(12)
        row.addWidget(QLabel('Camera'))
        self.camera = QComboBox()
        self.camera.setToolTip('The camera for all played laps. "From the car behind": of the car that is behind as the lap begins, if it is near; else the TV cameras.')
        row.addWidget(self.camera)
        for x in (self.before, self.after):
            x.valueChanged.connect(lambda *_: self.set_play())
        self.camera.currentIndexChanged.connect(lambda *_: self.set_play())
        row.addStretch(1)
        row = QHBoxLayout()
        v.addLayout(row)
        row.addWidget(QLabel('A new replay with the ticked laps driven together, one of each car: seconds before the line'))
        self.pre = number('How long each car drives before its lap starts. They all cross the line at the same moment.', 3, 120)
        self.post = number('How long each car keeps driving after the line, as the replay recorded it (a car that went to the garage stops where it was)', 10, 300)
        row.addWidget(self.pre)
        row.addWidget(QLabel('after'))
        row.addWidget(self.post)
        self.make_btn = self.button('Make replay', 'Writes "<this replay> hot laps.Vcr" next to the replay that is open. Load it in rF2 like any replay.', self.make, row)
        self.bar = QProgressBar()                      # moving while the replay is written: how far it is cannot be told
        self.bar.setRange(0, 0)
        self.bar.setTextVisible(False)
        self.bar.setFixedSize(120, 16)
        self.bar.hide()
        row.addWidget(self.bar)
        self.why_lbl = QLabel('')
        self.why_lbl.setWordWrap(True)
        self.why_lbl.setStyleSheet('color:%s' % WARN)
        row.addWidget(self.why_lbl, 1)
        self.done = QLabel('')
        self.done.setWordWrap(True)
        self.done.setTextFormat(Qt.PlainText)
        self.done.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.done.hide()
        v.addWidget(self.done)
        for x in (self.who, self.which, self.good, self.camera, self.before, self.after, self.pre, self.post):
            x.setFocusPolicy(Qt.StrongFocus)
        return w

    # ------------------------------------------------------------------ the race
    def set_race(self, race):
        """A replay was opened, or none is open any more. Called after the telemetry got the race: that forgets its hot lap."""
        self.turn, self.race, self.now, self.plan = self.turn + 1, race, None, None
        self.stop.set()                                # a search for the race before
        self.stop, self.looked, self.reading, self.asked = threading.Event(), False, 0, []
        self.end_look()
        self.laps, self.found, self.past, self.guest, self.own, trouble = [], [], [], None, None, ''
        if race:
            try:
                self.laps = race['hotlaps'] if 'hotlaps' in race else hotlaps.laps(race)
            except Exception as e:                     # never in the way of opening a replay
                trouble = 'The laps of this replay could not be listed: %s' % e
                self.main.say(trouble)
        self.fast = min((x.time for x in self.laps if x.time), default=None)
        self.nums = {c['id']: c['num'] for c in self.main.tele.cars()} if race and self.main.tele.srv else {}
        self.none = trouble or ('' if self.laps else 'Open a replay in the Replays tab: its laps are listed here.' if not race else
                                'There are no laps in this replay that Studio can find. (A replay with best laps that Studio made before 30 December 2026 does not say where they are.)')
        self.filling = True
        if not self.camera.count():
            for k, t in self.cams:
                self.camera.addItem(t, k)
        self.who.clear()
        self.who.addItem('all drivers', None)
        for n in sorted({x.driver for x in self.laps}, key=str.lower):
            self.who.addItem(n, n)
        self.which.setCurrentIndex(0)
        self.look_lbl.setText('')
        if not self.working:
            self.say_done('')
        self.filling = False
        self.take(self.load())
        self.page_shown()

    def car(self, x):
        """The car of a lap in words. The number the other tabs know (self.nums) is that of the last car of the slot; of one before it OverlayData knows it."""
        model, file = x.model
        if file == drivers.car_at(self.race, x.car)[1]:
            num = self.nums.get(x.car)
        else:
            d = self.main.tele.ov.data if self.main.tele.srv else None
            num = d.number(x.car, x.t1) if d else ''
        return ' '.join(s for s in ('#%s' % num if num else '', model) if s) or 'car %d' % x.car

    def path(self):
        return self.main.vfile()[:-5] + '.hotlaps.json' if self.main.race else None

    def load(self):
        """What is saved for this race, as state(). A file that could not be read before gets what was changed meanwhile."""
        path = self.path() if self.race else None
        if not path:
            self.blind = False
            return {}
        d, odd = shapes.hot_laps(savefile.read_json(path, {}))
        self.blind = path in savefile.UNREAD
        if self.blind:
            d, self.changed_ = self.wait.get(path, ({}, set()))
            return dict(d)
        self.changed_ = set()
        if odd:
            savefile.keep_spoiled(path)
        return self.join(path, d)

    def join(self, path, d):
        """d (what is in the file) with what was changed while it could not be read; that is saved. Ticks are added, the rest takes the place."""
        if path in self.wait:
            mine, names = self.wait.pop(path)
            ticks = d.get('ticks', [])
            d = dict({k: v for k, v in d.items() if k not in names}, **{k: v for k, v in mine.items() if k in names and k != 'ticks'})
            d['ticks'] = ticks + [x for x in mine.get('ticks', []) if not any(x[0] == y[0] and abs(x[2] - y[2]) < SAME for y in ticks)]
            savefile.write_json(path, d, ensure_ascii=False, indent=1)
            savefile.joined(path)
        return d

    def files_back(self, back):
        """Files that could not be read now can (Main.files_back)."""
        here = self.path() if self.race else None
        for p in [p for p in self.wait if p in back and p != here]:
            self.join(p, shapes.hot_laps(savefile.read_json(p, {}))[0])
        if here in back and self.blind:
            self.past = []
            self.take(self.load())

    def take(self, d):
        """The saved choices into the controls."""
        self.filling = True
        self.ticks, self.lost, self.seq, self.order = set(), [], [], d.get('order', 'slow')
        for x in d.get('ticks', []):
            at = self.at(x[0], x[2])
            if not at:
                self.lost.append(x)
            elif self.key(at) not in self.ticks:
                self.ticks.add(self.key(at))
                self.seq.append(self.key(at))
        self.before.setValue(d.get('before', 3.0))
        self.after.setValue(d.get('after', 3.0))
        self.camera.setCurrentIndex(max(0, self.camera.findData(d.get('camera', 'onboard'))))
        self.files, self.plan = d.get('files', []), None
        self.filling = False
        self.take_hot(d.get('hot'))
        self.fill()

    def state(self):
        return dict(ticks=[[x.car, x.lap, round(x.t0, 3)] for x in self.ticked_laps()] + self.lost, order=self.order, before=self.before.value(), after=self.after.value(),
                    camera=self.camera.currentData(), files=self.files, **(dict(hot=self.hot) if self.hot else {}))

    def save(self, *what):
        """what: the names in state() that were changed."""
        path = self.path()
        if not path or self.filling:
            return
        savefile.write_json(path, self.state(), ensure_ascii=False, indent=1)
        if path in savefile.UNREAD:
            self.changed_ |= set(what)
            self.wait[path] = self.state(), set(self.changed_)

    @staticmethod
    def key(x):
        return x.car, round(x.t0, 3)

    def at(self, car, t0):
        """The lap of this car that begins at t0, or None."""
        return next((x for x in self.laps if x.car == car and abs(x.t0 - t0) < SAME), None)

    def _work(self, fn, then, always=False):
        """fn() in a thread; then(answer, None) or then(None, the error) in the window's thread, if the race is still the same, or always."""
        turn = self.turn

        def run():
            try:
                a = fn(), None
            except Exception as e:
                a = None, e
            try:
                self.back.emit(lambda: then(*a) if always or turn == self.turn else None)
            except RuntimeError:
                pass                                   # the window is gone
        threading.Thread(target=run, daemon=True, name='hot laps').start()

    # ------------------------------------------------------------------ the laps of this replay
    def value(self, x, title):
        """What a lap is sorted by in this column. None: at the end."""
        return {'Play': lambda: (self.key(x) not in self.ticks, x.t0), '': lambda: x.t0, 'Driver': lambda: (x.driver.lower(), x.t0), 'Car': lambda: (self.car(x), x.car, x.t0),
                'Lap': lambda: (x.lap, x.t0), 'Time': lambda: x.time, 'S1': lambda: x.s1, 'S2': lambda: x.s2, 'S3': lambda: x.s3, 'Gap': lambda: x.time,
                'Note': lambda: hotlaps.note(x) or None, 'Compare': lambda: (not self.is_hot(x), x.t0)}[title]()

    def fill(self):
        """The list as the filter and the heading say. Neither touches a tick."""
        if self.filling:
            return
        at = self.current()
        who, which = self.who.currentData(), self.which.currentData()
        rows = [x for x in self.laps if (who is None or x.driver == who) and (which != 'timed' or x.time) and (which != 'ticked' or self.key(x) in self.ticks)]
        self.table.m.put(self.table.sort_rows(rows, self.value))
        if at in self.table.m.rows:                    # the same line stays the selected one
            self.table.setCurrentIndex(self.table.m.index(self.table.m.rows.index(at), 0))
        self.plan = None
        self.marks()

    def current(self):
        i = self.table.currentIndex()
        return self.table.m.rows[i.row()] if i.isValid() and i.row() < len(self.table.m.rows) else None

    def my_cell(self, x, t):
        grey = dict(fg=GREY) if not x.valid else {}
        if t == 'Play':
            on = self.key(x) in self.ticks
            return dict(text=YES if on else NO, fg='#2ed573' if on else '#9aa3b2', tip='Ticked: this lap is played' if on else 'Tick it to have it played')
        if t == '':
            on = self.now == self.key(x)
            return dict(text='■' if on else '▶', fg='#111111' if on else '#2ed573', tip='Playing: click to stop' if on else 'Plays only this lap in rF2, now', **(dict(bg=PLAYS) if on else {}))
        if t == 'Compare':
            on = self.is_hot(x)
            return dict(text=ONE if on else OTHERS, fg='#8ec5ff' if on else GREY, tip='The telemetry overlay compares with this lap. Click for none' if on else 'Compare with this lap')
        text = {'Driver': x.driver, 'Car': self.car(x), 'Lap': str(x.lap), 'Time': clock(x.time) if x.time else '', 'S1': sector(x.s1), 'S2': sector(x.s2), 'S3': sector(x.s3),
                'Gap': '' if not x.time else 'fastest' if x.time == self.fast else '+%.3f' % (x.time - self.fast), 'Note': hotlaps.note(x)}[t]
        return dict(text=text, tip=text if t in ('Driver', 'Car', 'Note') and text else None, **grey)

    def my_hit(self, row, t):
        x = self.table.m.rows[row]
        if t == 'Play':
            self.tick(x, self.key(x) not in self.ticks)
        elif t == '':
            self.play_one(x)
        elif t == 'Compare':
            self.choose(None if self.is_hot(x) else x)

    def play_one(self, x):
        if self.now == self.key(x):
            return self.main.stop_loop()
        self.main.play_laps([x])

    def tick(self, x, on):
        self.set_ticks((self.ticks | {self.key(x)}) if on else self.ticks - {self.key(x)})

    def set_ticks(self, new):
        """Every change of the ticks comes through here, so every one can be undone."""
        if new == self.ticks:
            return
        self.keep_past()
        self.ticks = set(new)
        self.seq = [k for k in self.seq if k in new]   # his own order stays; what is new comes after it, the slowest first
        self.seq += [self.key(x) for x in self.in_order([x for x in self.laps if self.key(x) in new and self.key(x) not in set(self.seq)], 'slow')]
        self.ticked('ticks')

    def keep_past(self):
        self.past = self.past[-49:] + [(self.ticks, self.order, self.seq)]

    def ticked(self, *what):
        self.plan = None
        self.save(*what)
        if self.which.currentData() == 'ticked' or self.table.order and self.table.order[0] == 'Play':
            self.fill()
        self.marks()
        self.main.show_transport()

    def undo(self):
        if self.past:
            self.ticks, self.order, self.seq = self.past.pop()
            self.ticked('ticks', 'order')

    # ------------------------------------------------------------------ the order in which they play
    @staticmethod
    def in_order(laps, how):
        """'slow': the slowest first, so that the best comes last; a lap without a time before them. 'fast': the other way round."""
        slow = sorted(laps, key=lambda x: (bool(x.time), -(x.time or 0), x.t0))
        return slow[::-1] if how == 'fast' else slow

    def set_order(self, how, seq=None):
        """how: 'slow', 'fast' or 'own'. seq: his own order, [key]; without it that is the order as it is now."""
        if self.filling or how == self.order and seq in (None, self.seq):
            return
        now = [self.key(x) for x in self.ticked_laps()]
        self.keep_past()
        self.order, self.seq = how, seq or now
        self.ticked('ticks', 'order')

    def dragged(self):
        self.set_order('own', [self.key(self.laps[i]) for i in self.play_list.order()])

    def move(self, by):
        """The selected line one up or down."""
        i, keys = self.play_list.currentRow(), [self.key(x) for x in self.ticked_laps()]
        if 0 <= i < len(keys) and 0 <= i + by < len(keys):
            keys[i], keys[i + by] = keys[i + by], keys[i]
            self.set_order('own', keys)
            self.play_list.setCurrentRow(i + by)

    def take_off(self):
        i, laps = self.play_list.currentRow(), self.ticked_laps()
        if 0 <= i < len(laps):
            self.tick(laps[i], False)
            self.play_list.setCurrentRow(min(i, len(laps) - 2))

    def fill_order(self):
        """The list "Will play" as things are now. Made anew only when it is another one: a tick is set often."""
        laps, filling = self.ticked_laps(), self.filling
        now = [(self.key(x), x.driver) for x in laps], self.now, self.turn
        self.filling = True                            # the box: no change of his
        self.by.setCurrentIndex(self.by.findData(self.order))
        self.filling = filling
        if now == self.shown:
            return
        same, self.shown = self.shown and self.shown[0] == now[0] and self.shown[2] == now[2], now
        if not same:
            at, where = self.play_list.currentRow(), {self.key(x): i for i, x in enumerate(self.laps)}
            self.play_list.clear()
            for x in laps:
                it = QListWidgetItem()
                it.setData(Qt.UserRole, where[self.key(x)])
                self.play_list.addItem(it)
            self.play_list.setCurrentRow(min(at, len(laps) - 1))
        for i, x in enumerate(laps):
            it, on = self.play_list.item(i), self.key(x) == self.now
            it.setText('%s %d.  %s   %s' % ('\u25b6' if on else ' ', i + 1, clock(x.time) if x.time else 'no time', x.driver))
            it.setToolTip('%s, %s, lap %d' % (x.driver, self.car(x), x.lap))
            it.setForeground(QColor(PLAYS if on else '#e6ebf2'))
            if on:
                self.play_list.scrollToItem(it)

    def go(self):
        """The button Play, or Stop while something plays."""
        if not self.main.busy():
            self.main.pick_what('laps')
        self.main.transport_go()

    def go_rec(self):
        self.main.pick_what('laps')
        self.main.helper.record()

    def show_play(self):
        """The two buttons and the words under them. Main asks at every tick of the window, so they are only touched when something is different."""
        w = self.main
        busy, t = w.busy(), w.transport()
        if busy:
            why, text = None, '\u25a0 Stop'
            says = 'Playing. This is NOT recorded.' if w.rec.reel is None else 'Recording.' if w.rec.on else 'OBS starts to record \u2026' if w.loop_hold == float('inf') else 'OBS does NOT record any more.'
        else:
            mine = w.what_box.currentData() == 'laps'
            why = 'tick the laps first' if self.race and not self.ticks else t['why'] if mine else w.rf2_why()
            text = t['text'] if w.what_box.currentData() == 'laps' and 'from' in t['text'] else '\u25b6 Play'
            says = '' if not why else w.why_not(dict(why=why, kind=t.get('kind', 'own') if mine and why == t['why'] else 'own'))[0]
        hold = w.rec.held() or w.helper.pending
        now = text, says, bool(why), busy, hold
        if now != self.said:
            self.said = now
            self.go_btn.setText(text)
            self.go_btn.setEnabled(not why)
            self.rec_btn.setEnabled(not why and not busy and not hold)
            self.go_lbl.setText(says)

    def driver(self):
        """Whose laps "All of this driver" ticks: the chosen one, else the one of the selected line."""
        x = self.current()
        return self.who.currentData() or (x.driver if x else None)

    def quick(self, what):
        who = self.who.currentData()
        some = {'best': lambda: hotlaps.best(self.laps), 'none': lambda: [], 'driver': lambda: [x for x in self.laps if x.driver == self.driver()],
                'fastest': lambda: sorted((x for x in self.laps if x.time and who in (None, x.driver)), key=lambda x: x.time)[:3]}[what]()
        new = {self.key(x) for x in some}
        if self.order == 'own' and new != self.ticks and new:                  # other laps: his order was for those before
            self.keep_past()
            self.order, self.ticks, self.seq = 'slow', new, [self.key(x) for x in self.in_order(some, 'slow')]
            return self.ticked('ticks', 'order')
        self.set_ticks(new)

    def marks(self):
        """Ticks, the played lap or the hot lap changed: the list draws them anew, and the lines under it."""
        self.table.m.changed()
        self.others.m.changed()
        if not self.laps:
            text = self.none
        else:
            seen = {self.key(x) for x in self.table.m.rows}
            away, n = len(self.ticks - seen), len(self.ticks)
            secs = self.video()[1]
            text = ('%d lap%s, %d in sight. ' % (len(self.laps), '' if len(self.laps) == 1 else 's', len(seen))
                    + ('No lap is ticked.' if not n else '%d ticked%s.' % (n, ', %d of them not in sight' % away if away else '')))
            self.long_lbl.setText('%d lap%s, %d:%02d with the seconds before and after' % (n, '' if n == 1 else 's', secs // 60, secs % 60) if n else 'Nothing is ticked.')
        if not self.laps:
            self.long_lbl.setText('')
        if self.lost:
            text += '  %d saved tick%s of a lap that is not found in this replay now.' % (len(self.lost), ' is' if len(self.lost) == 1 else 's are')
        self.count.setText(text)
        self.fill_order()
        self.buttons()
        self.tell_hot()

    def buttons(self):
        """What can be pressed now."""
        some = bool(self.laps)
        for b in (self.best_btn, self.top_btn):
            b.setEnabled(any(x.time for x in self.laps))
        self.all_btn.setEnabled(some and self.driver() is not None)
        self.none_btn.setEnabled(bool(self.ticks))
        self.undo_btn.setEnabled(bool(self.past))
        i, n = self.play_list.currentRow(), self.play_list.count()
        self.up_btn.setEnabled(i > 0)
        self.down_btn.setEnabled(0 <= i < n - 1)
        self.off_btn.setEnabled(i >= 0)
        why = self.cannot_make()
        self.make_btn.setEnabled(not why)
        self.why_lbl.setText(why if self.ticks and not self.working else '')
        for b in (self.look_btn, self.add_btn):
            b.setEnabled(bool(self.race))

    # ------------------------------------------------------------------ playing: Main asks
    def ticked_laps(self):
        """The ticked laps in the order in which they play: that of the list "Will play", also those the filter leaves out."""
        laps = {self.key(x): x for x in self.laps if self.key(x) in self.ticks}
        return [laps[k] for k in self.seq if k in laps] if self.order == 'own' else self.in_order(laps.values(), self.order)

    def clips(self, laps=None):
        """The clips of these laps, or of the ticked ones (Main.lap_clips)."""
        return self.main.lap_clips(self.ticked_laps() if laps is None else laps, self.before.value(), self.after.value(), self.camera.currentData())

    def video(self):
        """([the _key of each ticked lap], seconds). Kept: the play button asks at every tick of the window."""
        if self.plan is None:
            got = self.clips() if self.race else []
            self.plan = [g['key'] for g in got], sum(g['b'] - g['a'] for g in got)
        return self.plan

    def set_play(self):
        """Seconds or camera were changed. What plays now goes on as it began."""
        if not self.filling:
            self.plan = None
            self.save('before', 'after', 'camera')
            self.marks()
            self.main.show_transport()

    def mark(self, e):
        """Main: this event plays now, or None. The line of a hot lap gets the mark."""
        now = (e['car'], round(e['t'], 3)) if e and e['kind'] == 'hot lap' else None
        if now != self.now:
            self.now = now
            self.table.m.changed()
            self.fill_order()
            i = next((i for i, x in enumerate(self.table.m.rows) if self.key(x) == now), None)
            if i is not None:
                self.table.scrollTo(self.table.m.index(i, 0))

    # ------------------------------------------------------------------ the hot lap
    def is_hot(self, x):
        h = self.hot
        return bool(h) and 'path' not in h and h['car'] == x.car and abs(h['t0'] - x.t0) < SAME

    def is_hot_guest(self, g):
        h = self.hot
        return bool(h) and 'path' in h and (h['piece'], h.get('car')) == (g.piece, g.car) and abs(h['t0'] - g.t0) < SAME and os.path.normcase(h['path']) == os.path.normcase(g.path)

    def choose(self, x):
        """x: a Lap of this replay, a Guest, or None."""
        self.guest = x if isinstance(x, hotlaps.Guest) else None
        self.hot = None if x is None else hotlaps.keep(x) if self.guest else dict(car=x.car, lap=x.lap, t0=round(x.t0, 3))
        self.hot_turn, self.hot_says, self.own = self.hot_turn + 1, '', None
        self.save('hot')
        self.main.tele.set_hot(None if x is None else x if self.guest else dict(car=x.car, lap=x.lap))
        if x is not None:
            self.main.tele.use_hot()                   # else it would be chosen here and shown nowhere
        self.find_own()
        self.marks()

    def take_hot(self, h):
        """The saved hot lap. One of another session is read first; if its file is gone it stays saved, and the overlay has none."""
        self.hot, self.guest, self.hot_says, self.own = h, None, '', None
        self.hot_turn += 1
        turn = self.hot_turn
        if self.seeks and not (h and self.race and os.path.normcase(h.get('path', '')) == self.seeks[0]):
            self.seek_stop.set()                       # another race or lap: that replay is not wanted any more
        if not self.race:
            return
        if h and 'path' not in h:
            x = self.at(h['car'], h['t0'])
            self.hot_says = '' if x else 'lap %d is not found in this replay now' % h['lap']
            return self.main.tele.set_hot(dict(car=x.car, lap=x.lap) if x else None)
        self.main.tele.set_hot(None)
        if h:
            self.hot_says, race = 'reading %s …' % os.path.basename(h['path']), self.race

            def then(g, e):
                if turn != self.hot_turn:              # another one was chosen meanwhile
                    return
                self.guest, self.hot_says = g, '' if g else '%s, lap %d: %s' % (os.path.basename(h['path']), h['lap'], e)
                if g:
                    self.main.tele.set_hot(g)
                    self.find_own()
                self.marks()
            self._work(lambda: hotlaps.again(race, h), then)

    def find_own(self):
        """Looks for the replay of the session of a lap from another session: it is only offered, never opened by itself. That can read some
        whole replays, so there is one looking at a time, and what it found is kept: all laps of a file have the same one."""
        g = self.guest
        key = g and self.own_key(g.path)
        if self.seeks and self.seeks != key:
            self.seek_stop.set()                       # for a file that is not chosen any more
        if not g:
            return
        if g.kind == 'replay':
            self.own = g.path if os.path.isfile(g.path) else ''
            return
        got = self.owns.get(key)
        if got is not None and (not got or os.path.isfile(got)):
            self.own = got
            return
        self.own = '…'
        if self.seeks:                                 # its end begins this one, or is the answer
            return
        self.seeks, self.seek_stop = key, threading.Event()
        stop = self.seek_stop

        def then(path, e):
            self.seeks = None
            if path or not stop.is_set():
                self.owns[key] = path or ''
            if self.own == '…':                        # still wanted, for this file or by now for another one
                self.find_own()
                self.tell_hot()
        self._work(lambda: hotlaps.own_replay(g, stop.is_set), then, always=True)

    @staticmethod
    def own_key(path):
        """What the answer of find_own goes with: the file, and rF2's replay folder as it is now. A replay that was saved since is found."""
        def when(p):
            try:
                return os.stat(p).st_mtime_ns
            except OSError:
                return None
        return os.path.normcase(path), when(path), when(replayfiles.folder())

    def tell_hot(self):
        """The line that says which lap is compared with."""
        if not self.hot:
            text = 'Compare with: no lap chosen.' if self.laps else 'Compare with: no lap.'
        elif self.hot_says:
            text = 'Compare with: ' + self.hot_says
        elif self.guest:
            g = self.guest
            text = 'Compare with: %s, from %s (%s%s).' % (', '.join(x for x in (g.driver, 'lap %d' % g.lap, clock(g.time) if g.time else 'no time', g.date) if x), os.path.basename(g.path), SOURCE[g.kind],
                                                       ', 10 readings a second' if g.kind == 'motec' else '')
            if g.kind != 'replay':
                text += ' ' + CANNOT_FILM
            text += {'…': ' Looking for its replay …', '': ' Its replay was not found.', None: ''}.get(self.own, ' Its replay: %s.' % os.path.basename(self.own or ''))
        else:
            x = self.at(self.hot['car'], self.hot['t0'])
            text = 'Compare with: %s, lap %d, %s, of this replay.' % (x.driver, x.lap, clock(x.time) if x.time else 'no time')
        t = self.main.tele
        state = t.T.hot() if self.hot and t.T else None
        if state and state['state'] == 'gone':
            text += ' It cannot be shown: %s.' % state['why']
        elif self.hot and not self.hot_says and t.srv and not any(e.get('on') and e['type'] in telemetry_tab.PAIRS and t.ref_now(e) == 'hot' for e in t.layout_d['elements'].values()):
            text += ' No graph shows it yet: in the Telemetry tab set "Compare with" to "the chosen hot lap", and tick a graph.'
        if text != self.hot_lbl.text():
            self.hot_lbl.setText(text)
        self.clear_btn.setEnabled(bool(self.hot))
        self.own_btn.setEnabled(bool(self.own) and self.own != '…')
        self.own_btn.setVisible(bool(self.hot) and 'path' in self.hot)

    def showEvent(self, ev):
        super().showEvent(ev)
        self.tell_hot()                                # the layout of the telemetry can be another one by now

    def open_own(self):
        r = self.main.replays
        if self.own and self.own != '…' and not r.busy and not r.looking and r.may_open():
            self.main.open(self.own)

    # ------------------------------------------------------------------ laps from other sessions
    def page_shown(self, *_):
        """The files that were added by hand for this race are read when this list is looked at for the first time."""
        if self.race and self.pages.currentIndex() == 1 and self.files and not self.looked:
            self.read_files(self.files)
        self.fill_other()

    def look(self):
        """The button: starts the search, or stops it."""
        if self.looking:
            self.stop.set()
            return self.look_lbl.setText('Stopping …')
        if not self.race:
            return
        race, files, stop, last = self.race, list(self.files), threading.Event(), [0.0]
        self.stop, self.looking, self.looked = stop, True, True
        self.look_btn.setText('Stop')
        self.look_bar.setRange(0, 0)
        self.look_bar.show()
        self.look_lbl.setText('Looking …')

        def tell(done, all_):
            share = done / all_ if all_ else 0.0
            if abs(share - last[0]) >= .01 and not stop.is_set():
                last[0] = share
                self.back.emit(lambda: self.progress(stop, done, all_))
        def then(got, e):
            self.end_look()
            if e is not None:
                return self.look_lbl.setText('The search failed: %s' % e)
            # what was read or added before, or meanwhile, stays: also a replay that the search itself only lists as "not read yet"
            had = {os.path.normcase(f.path): f for f in self.found}
            took = [(had.pop(os.path.normcase(f.path), None), f) for f in got]
            self.found = [old if f.laps is None and old and old.laps is not None else f for old, f in took] + list(had.values())
            self.fill_other('stopped, not all files were looked at' if stop.is_set() else '')
        self._work(lambda: hotlaps.search(race, files, tell=tell, stop=stop.is_set), then)

    def progress(self, stop, done, all_):
        if self.looking and stop is self.stop:
            self.look_bar.setRange(0, all_)
            self.look_bar.setValue(done)
            self.look_lbl.setText('%d of %d files' % (done, all_))

    def end_look(self):
        self.looking = False
        self.look_btn.setText('Look for laps')
        self.look_bar.hide()

    def add_files(self, paths=None):
        if not self.race:
            return
        paths = paths or QFileDialog.getOpenFileNames(self, 'Laps from other sessions', replayfiles.folder(), 'Replays and telemetry (*.Vcr *.skrtel *.ld)')[0]
        if paths:
            paths = [os.path.abspath(p) for p in paths]
            self.files = list(dict.fromkeys(self.files + paths))
            self.save('files')
            if not self.looked:
                paths = self.files                     # those of before were not read yet: all in one go
                self.looked = True
            self.pages.setCurrentIndex(1)
            self.read_files(paths)

    def read_files(self, paths):
        """Reads these files whole, one after the other, and puts them in the list."""
        race, self.looked, self.reading, paths = self.race, True, self.reading + 1, list(paths)
        self.look_lbl.setText('Reading %s …' % ', '.join(os.path.basename(p) for p in paths[:3]))
        self._work(lambda: [hotlaps.open_file(race, p) for p in paths], lambda got, e: self.take_files(got, e, paths))

    def take_files(self, got, e=None, paths=()):
        self.reading = max(0, self.reading - 1)
        done = {os.path.normcase(p) for p in paths}
        self.asked = [p for p in self.asked if os.path.normcase(p) not in done]
        if self.asked and not self.reading:
            self.read_files(self.asked[:1])            # the next one that was clicked meanwhile
        if e is not None:
            return self.look_lbl.setText('It cannot be read: %s' % e)
        new = {os.path.normcase(f.path): f for f in got}
        old = [new.pop(os.path.normcase(f.path), f) for f in self.found]         # one that is listed stays at its place
        self.found = list(new.values()) + old
        self.fill_other()

    def other_rows(self):
        """[(Found, Guest or None)]: a line for each lap; one for a replay that was not read yet, and one for a file that cannot be used."""
        good = [(f, g) for f in self.found if f.why is None for g in (f.laps if f.laps else [None])]
        return good, [] if self.good.currentData() else [(f, None) for f in self.found if f.why is not None]

    def fill_other(self, says=''):
        good, bad = self.other_rows()
        self.others.m.put(self.others.sort_rows(good, self.other_value) + self.others.sort_rows(bad, self.other_value))      # what cannot be used stays at the end
        if not self.found:
            text = '' if not self.race else 'Press "Look for laps", or add a file.' if not self.looked else self.look_lbl.text() if not says else says
        else:
            unread, no = sum(f.why is None and f.laps is None for f in self.found), sum(f.why is not None for f in self.found)
            many = lambda n, what: '%d %s%s' % (n, what, '' if n == 1 else 's')
            text = '%s in %s%s%s' % (many(sum(g is not None for _, g in good), 'lap'), many(sum(f.why is None for f in self.found) - unread, 'file'),
                                                ', %s not read yet: click one' % many(unread, 'replay') if unread else '', ', %s cannot be used' % many(no, 'file') if no else '') + (' (%s)' % says if says else '')
        if not self.looking and not self.reading:
            self.look_lbl.setText(text)

    def other_value(self, row, t):
        f, g = row
        if g is None and t in ('Driver', 'Lap', 'Time', 'S1', 'S2', 'S3'):
            return None
        return {'Compare': lambda: not (g and self.is_hot_guest(g)), 'Driver': lambda: g.driver.lower() or None, 'Date': lambda: f.date or None, 'Track': lambda: f.track.lower(), 'Lap': lambda: g.lap,
                'Time': lambda: g.time, 'S1': lambda: g.s1, 'S2': lambda: g.s2, 'S3': lambda: g.s3, 'Source': lambda: f.kind, 'File': lambda: os.path.basename(f.path).lower(),
                'Note': lambda: (f.why or (g.note if g else '')) or None}[t]()

    def other_cell(self, row, t):
        f, g = row
        grey = dict(fg=GREY) if f.why is not None else {}
        if t == 'Compare':
            if g is None:
                if f.path in self.asked:
                    return dict(text='waits', fg=GREY, tip='It is read, or it is its turn after the file that is read now')
                return {} if f.why is not None or f.laps is not None else dict(text='read it', fg='#8ec5ff', tip='Reads this replay, then its laps are listed')
            on = self.is_hot_guest(g)
            return dict(text=ONE if on else OTHERS, fg='#8ec5ff' if on else GREY, tip='The telemetry overlay compares with this lap. Click for none' if on else 'Compare with this lap')
        text = {'Date': f.date, 'Track': f.track, 'Source': SOURCE.get(f.kind, ''), 'File': os.path.basename(f.path),
                'Note': f.why if f.why is not None else g.note if g else 'not read yet: click to list its laps' if f.laps is None else 'no laps in it'}.get(t)
        if text is None:
            text = '' if g is None else {'Driver': g.driver, 'Lap': str(g.lap), 'Time': clock(g.time) if g.time else '', 'S1': sector(g.s1), 'S2': sector(g.s2), 'S3': sector(g.s3)}[t]
        return dict(text=text, tip=f.path if t == 'File' else text or None, **grey)

    def other_hit(self, row, t):
        f, g = self.others.m.rows[row]
        if g is not None and t == 'Compare':
            self.choose(None if self.is_hot_guest(g) else g)
        elif g is None and f.why is None and f.laps is None and f.path not in self.asked:
            self.asked.append(f.path)                  # one at a time: a replay can have some GB
            if not self.reading:
                self.read_files([f.path])
            self.others.m.changed()

    # ------------------------------------------------------------------ laps driven together
    def cannot_make(self):
        """Why no replay can be made now, or ''."""
        laps = [x for x in self.laps if self.key(x) in self.ticks]
        twice = [c for c in {x.car for x in laps} if sum(x.car == c for x in laps) > 1]
        if self.working:
            return 'A replay is being written.'
        if not laps:
            return 'Tick the laps first, one of each car.'
        if twice:
            return 'Two laps of one car are ticked: %s. A car can only be in one place, so tick one lap of each car.' % ', '.join(
                '%s (%s)' % (next(self.car(x) for x in laps[::-1] if x.car == c), ' and '.join('%s lap %d' % (x.driver, x.lap) for x in laps if x.car == c)) for c in sorted(twice)[:3])
        return ''

    def say_done(self, text):
        self.done.setText(text)
        self.done.setVisible(bool(text))

    def make(self):
        """The button: finds a free name and starts the writing."""
        if self.cannot_make():
            return self.say_done(self.cannot_make())
        src, laps = self.race['path'], self.ticked_laps()
        base = os.path.join(os.path.dirname(src), os.path.splitext(os.path.basename(src))[0] + ' hot laps')
        out, n = base + '.Vcr', 2
        while os.path.exists(out):                     # never over an earlier one
            out, n = '%s %d.Vcr' % (base, n), n + 1
        self.working, self.make_stop = True, threading.Event()
        self.bar.show()
        self.buttons()
        self.say_done('Writing the replay … It is read from its start to the last of these laps: a long one takes a few minutes. You can use the other tabs meanwhile.')
        pre, post, said, stop = self.pre.value(), self.post.value(), [], self.make_stop

        def write():
            try:
                length, bad = ghostvcr.write(src, [(x.car, x.t0, x.t1) for x in laps], out, log=said.append, pre=pre, post=post, stop=stop.is_set), None
            except Exception as e:
                length, bad = 0, e
            else:
                try:
                    hotlaps.made_note(out, laps, pre)  # it has no line crossings: only this knows where its laps are
                except Exception as e:                 # the replay is good all the same
                    said.append('where the laps of %s are could not be kept, Studio will not list them: %s' % (out, e))
            try:
                self.back.emit(lambda: self.written(out, len(laps), length, pre, said, bad))      # not through _work: it counts when another race is open too
            except RuntimeError:
                pass
        self.writer = threading.Thread(target=write, daemon=True, name='hot laps')
        self.writer.start()

    def written(self, out, n, length, pre, said, bad):
        self.working, self.writer = False, None
        self.bar.hide()
        self.buttons()
        for x in said:
            self.main.say(x)
        text = 'Could not write the replay: %s' % bad if bad is not None else (
            'Written: %s\n%d laps, %d s, all at the line after %.1f s. In rF2: Replays, "%s". If rF2 shows its replay list already, leave it and come back.' % (
                out, n, round(length), pre, os.path.splitext(os.path.basename(out))[0]))
        self.main.say(text)
        self.say_done(text)
