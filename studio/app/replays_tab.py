"""The Replays tab: every replay of rF2 in a table, to open, sort, narrow
down, split, compress and delete. From the old player's start window.

What it shows comes in three steps: the names, dates and sizes at once (refresh), then in a thread
(reading) what each header says, then the slow part: how often each replay saved the cars' places.
What was read is kept in replay_info.json, so only new files are read. The thread gives its finds
back by signals; each reading has a number (turn) and stops when a newer one has begun.

A line of the table (r, in self.rows by path) is a dict: path, name, when, size (replayfiles.listing);
track, type, mod, length, end, cars (replayfiles.info); rate; rec; ready; packed. A value that is
not known yet is not in it, or None. The work on files is in core/replayfiles.py and vcrsplit.py."""
import datetime
import os
import subprocess
import threading
import time

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QKeySequence, QShortcut
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QComboBox, QFileDialog, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QMenu, QMessageBox,
                               QProgressDialog, QPushButton, QSpinBox, QTableWidget, QTableWidgetItem, QTableWidgetSelectionRange, QVBoxLayout, QWidget)

import clean_dialog
import racecache
import recinfo
import skr2
import replayfiles as files
import room
import split_dialog
import vcrsplit

# key in the line's dict, heading, width, tip
COLS = [('when', 'Date', 130, 'When rF2 wrote the file'), ('type', 'Type', 90, 'The session, as the replay itself says'), ('name', 'Replay', 330, 'The name of the file'),
        ('track', 'Track', 210, 'The track, as the replay itself says'), ('mod', 'Mod', 200, 'The rF2 mod it was driven with'), ('length', 'Length', 75, 'How long the replay is'),
        ('cars', 'Cars', 55, 'How many cars are in it'), ('rate', 'Updates', 75, 'How many times a second rF2 saved where each car is, in the first two minutes. More = smoother.'),
        ('size', 'Size', 80, 'The size of the file'), ('rec', 'Recording', 85, 'yes = the recorder plugin saved this session too. It adds car numbers and damage.'),
        ('ready', 'Studio', 70, 'open = open in Studio now. ready = read before, so it opens fast.')]
K = {c[0]: i for i, c in enumerate(COLS)}      # key -> number of the column
PACK_TIP = 'Makes the file of a replay smaller. Nothing in it is lost, and rF2 plays it as before.\nOnly for replays that rF2 saved without compression.'
NUMBERS = ('length', 'cars', 'rate', 'size')
TYPES = ('All types', 'Race', 'Qualifying', 'Practice', 'Warm-up', 'Test day')
# days: younger than, with a minus older than
AGES = (('Any date', None), ('Today', 'today'), ('Last 7 days', 7), ('Last 30 days', 30), ('Older than 30 days', -30))


def show(k, v):
    """The value of column k as text."""
    if v is None:
        return ''
    if k == 'when':
        return datetime.datetime.fromtimestamp(v).strftime('%Y-%m-%d  %H:%M')
    if k == 'length':
        return vcrsplit.clock(v)
    if k == 'rate':
        return '%.0f/s' % v
    if k == 'size':
        return split_dialog.size_text(v)
    if k == 'rec':
        return 'yes' if v else ''
    return str(v)


class Item(QTableWidgetItem):
    """Sorts by the value, not by the text; a number that is not known is the smallest."""

    def __init__(self, k, v):
        super().__init__(show(k, v))
        text = k in ('type', 'name', 'track', 'mod', 'ready')
        self.v = (v or '').lower() if text else -1 if v is None else v

    def __lt__(self, o):
        return self.v < o.v


class ReplaysTab(QWidget):
    got = Signal(int, str, object)          # from the reading thread: which reading, path, what it found
    read = Signal(int)                      # a part of that reading is done: all headers, then all rates

    def __init__(self, main, load_settings, save_settings):
        super().__init__()
        self.main, self.save_settings = main, save_settings
        # rows: path -> line (see above); items: path -> its first cell, which knows its line in the table after sorting;
        # turn: number of the newest reading; busy: a replay is being opened (main tells: loading); looking: this tab
        # works on files (look, compress). While one of them is on, nothing else with replays can be started
        self.rows, self.items, self.turn, self.busy, self.shown_text, self.cache, self.looking = {}, {}, 0, False, '', {}, False
        lay = QVBoxLayout(self)
        lay.setContentsMargins(8, 10, 8, 8)
        f = room.Flow(6)
        self.q = QLineEdit()
        self.q.setPlaceholderText('Find: name, track or mod…')
        self.q.setClearButtonEnabled(True)
        self.q.setMinimumWidth(180)
        self.q.setToolTip('Lists only the replays with this in their name, track or mod.')
        self.kind, self.track, self.age, self.rec = QComboBox(), QComboBox(), QComboBox(), QComboBox()
        self.kind.addItems(TYPES)
        self.track.addItem('All tracks')
        self.track.setMinimumWidth(200)
        for t, v in AGES:
            self.age.addItem(t, v)
        for t, v in (('With or without recording', None), ('With a recording', True), ('Without a recording', False)):
            self.rec.addItem(t, v)
        for w, tip in ((self.kind, 'Lists only this kind of session.'), (self.track, 'Lists only replays of this track.'), (self.age, 'Lists only replays from this time.'),
                       (self.rec, 'Lists only replays with, or without, a file of the recorder plugin.')):
            w.setToolTip(tip)
            w.currentIndexChanged.connect(self.narrow)
        self.q.textChanged.connect(self.narrow)

        def caption(text):                       # what the box beside it narrows the list by
            c = QLabel(text)
            c.setStyleSheet('color:#9aa3b2')
            return c
        f.addWidget(room.box(caption('Find'), self.q), 1)
        for w, text in ((self.kind, 'Type'), (self.track, 'Track'), (self.age, 'Date'), (self.rec, 'Recording')):
            f.addWidget(room.box(caption(text), w))
        self.than = QComboBox()
        self.than.addItems(['Longer than', 'Shorter than'])
        self.than.setToolTip('Lists only replays longer, or shorter, than the time beside it. 0 h 0 min = any length.')
        self.than.currentIndexChanged.connect(self.narrow)
        self.h, self.m = QSpinBox(), QSpinBox()
        for w, top, unit in ((self.h, 48, ' h'), (self.m, 59, ' min')):
            w.setRange(0, top)
            w.setSuffix(unit)
            w.setToolTip('0 h 0 min = any length.')
            w.valueChanged.connect(self.narrow)
        f.addWidget(room.box(caption('Length'), self.than, self.h, self.m))
        self.all_btn = QPushButton('Show all')
        self.all_btn.setToolTip('Lists every replay again.')
        self.all_btn.clicked.connect(self.show_all)
        f.addWidget(self.all_btn)
        lay.addLayout(f)

        self.table = t = QTableWidget(0, len(COLS))
        t.setHorizontalHeaderLabels([c[1] for c in COLS])
        for i, c in enumerate(COLS):
            t.horizontalHeaderItem(i).setToolTip(c[3])
        t.setAlternatingRowColors(True)
        t.horizontalHeader().setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)        # as the words under them
        t.verticalHeader().setVisible(False)
        t.verticalHeader().setDefaultSectionSize(30)
        t.setEditTriggers(QAbstractItemView.NoEditTriggers)
        t.setSelectionBehavior(QAbstractItemView.SelectRows)
        t.setSelectionMode(QAbstractItemView.ExtendedSelection)
        t.setShowGrid(False)
        t.setWordWrap(False)
        t.setStyleSheet('QTableWidget::item:selected { background:#2f6fed; color:white; }')
        hd, saved = t.horizontalHeader(), load_settings().get('replay_columns') or []
        for i, c in enumerate(COLS):
            t.setColumnWidth(i, saved[i] if len(saved) == len(COLS) and saved[i] > 10 else c[2])
        hd.setSectionResizeMode(K['name'], QHeaderView.Stretch)
        hd.sectionResized.connect(self.columns_changed)
        k, down = (load_settings().get('replay_sort') or ['when', True])[:2]
        t.setSortingEnabled(True)
        t.sortByColumn(K.get(k, 0), Qt.DescendingOrder if down else Qt.AscendingOrder)
        hd.sortIndicatorChanged.connect(lambda i, o: self.save_settings(replay_sort=[COLS[i][0], o == Qt.DescendingOrder]))
        t.itemSelectionChanged.connect(self.buttons)
        t.itemDoubleClicked.connect(lambda *_: self.open())
        t.setContextMenuPolicy(Qt.CustomContextMenu)
        t.customContextMenuRequested.connect(self.menu)
        for key, do in ((Qt.Key_Delete, self.delete), (Qt.Key_Return, self.open), (Qt.Key_Enter, self.open), (Qt.Key_F5, self.refresh)):
            s = QShortcut(QKeySequence(key), t)
            s.setContext(Qt.WidgetShortcut)
            s.activated.connect(do)
        lay.addWidget(t, 1)

        b = room.Flow(6)
        self.count = QLabel('')
        self.count.setMinimumWidth(1)
        lay.addWidget(self.count)
        b.addStretch(1)

        def button(text, tip, do):
            w = QPushButton(text)
            w.setToolTip(tip)
            w.clicked.connect(lambda *_: do())
            b.addWidget(w)
            return w
        button('Refresh', 'Looks again for new replays (F5).', self.refresh)
        self.clean_btn = button('Clean up…', 'Finds files that no replay needs any more, such as recordings of replays you deleted. Shows them first.', self.clean)
        self.where_btn = button('Show in folder', 'Opens the folder of this replay in Windows.', self.where)
        self.split_btn = button('Split…', 'Cuts a long replay into pieces that rF2 can play. The replay itself is not changed.', self.split)
        self.pack_btn = button('Compress…', PACK_TIP, self.compress)
        self.del_btn = button('Delete…', 'Sends the chosen replays and their recordings to the Recycle Bin. Asks first.', self.delete)
        self.other_btn = button('Open another file…', 'Choose a replay (.Vcr) from any folder.', self.browse)
        self.open_btn = button('Open', 'Reads the chosen replay. A double-click on its line does the same.', self.open)
        self.open_btn.setStyleSheet('QPushButton { font-weight:bold; padding:8px 30px; background:#2ed573; color:#10141a; } QPushButton:disabled { background:#2c313a; color:#9aa3b2; }')
        lay.addLayout(b)
        self.got.connect(self.found)
        self.read.connect(self.done)
        self.buttons()

    # ------------------------------------------------------------ the list

    def showEvent(self, e):
        super().showEvent(e)
        self.refresh()

    def columns_changed(self, i, *_):
        if self.isVisible() and i != K['name']:      # the name takes what is left: not a choice
            self.save_settings(replay_columns=[self.table.columnWidth(n) for n in range(len(COLS))])

    def refresh(self):
        """Reads the folder again. What a header says is kept per file, so only new files are read."""
        keep, at, t = self.chosen(), self.table.verticalScrollBar().value(), self.table
        self.turn += 1
        self.cache = files.load_cache()
        old, self.rows, self.items = self.rows, {}, {}
        for r in files.listing(files.folder()):
            try:
                c = self.cache.get(r['name'])
                r.update(c['info'] if c and c['file'] == files.stamp(r['path']) else {})
            except (OSError, KeyError, TypeError):
                pass
            # until the thread has looked again, these two stay as they were
            was = old.get(r['path'], {}).get('ready', '')
            r['ready'] = 'open' if self.is_open(r['path']) else 'ready' if was == 'open' else was
            r['rec'] = old.get(r['path'], {}).get('rec')
            self.rows[r['path']] = r
        t.blockSignals(True)
        t.setSortingEnabled(False)               # with sorting on, a line moves as soon as its first cells are set
        t.clearSelection()
        t.setRowCount(0)
        t.setRowCount(len(self.rows))
        for i, r in enumerate(self.rows.values()):
            for k in K:
                self.cell(i, k, r)
        t.setSortingEnabled(True)
        for p in keep:
            if p in self.items:
                self.mark(p, True)
        t.blockSignals(False)
        self.tracks()
        self.narrow()
        t.verticalScrollBar().setValue(at)
        threading.Thread(target=self.reading, args=(self.turn, [dict(r) for r in self.rows.values()]), daemon=True).start()

    def cell(self, i, k, r):
        it = Item(k, r.get(k))
        if k in NUMBERS:
            it.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
        if k in ('rec', 'ready'):
            it.setTextAlignment(Qt.AlignCenter)
        if k == 'when':
            self.items[r['path']] = it           # its line, wherever sorting puts it
        if k in ('name', 'track', 'mod'):
            it.setToolTip(r.get(k) or '')
        if k == 'ready' and r.get(k) == 'open':
            it.setForeground(QColor('#2ed573'))
        self.table.setItem(i, K[k], it)

    def reading(self, turn, rows):
        """In its own thread: first every header (quick), then how often the cars' places were saved
        (vcrsplit.update_rate unpacks the first minutes of each file; about a minute for a full folder the
        first time). turn: number of this reading. rows: copies, so the window's own are not touched."""
        try:
            two = None                           # the second recorder's files, read once and only if needed
            for r in rows:
                if turn != self.turn:
                    return
                new = {}
                if 'end' not in r:
                    try:
                        new = files.info(r['path'])
                    except Exception:
                        new = dict(type='?', track='cannot be read')
                new['ready'] = 'ready' if racecache.ready(r['path']) else ''
                r.update(new)
                new['rec'] = bool('end' in r and recinfo.recording(r['path'], r['track'], r['end']))
                if 'end' in r and not new['rec']:
                    try:
                        two = skr2.recordings(skr2.folder(r['path'])) if two is None else two
                        new['rec'] = bool(two and skr2.match(r['path'], two))
                    except Exception:
                        pass
                self.got.emit(turn, r['path'], new)
            self.read.emit(turn)
            # now the rates, newest replay first. None = it could not be told: that is kept too, so it is not tried again
            todo = sorted((r for r in rows if 'rate' not in r and 'length' in r), key=lambda r: -r['when'])
            for r in todo:
                if turn != self.turn:
                    return
                try:
                    v = vcrsplit.update_rate(r['path'])
                except Exception:
                    v = None
                self.got.emit(turn, r['path'], dict(rate=v and round(v, 1)))
            if todo:
                self.read.emit(turn)
        except RuntimeError:
            return                               # the window is gone

    def found(self, turn, path, new):
        """On the main thread: new = {column: value} of one replay. Only cells that change are set."""
        if turn != self.turn or path not in self.rows:
            return
        r = self.rows[path]
        if 'ready' in new and self.is_open(path):
            new['ready'] = 'open'
        change = {k for k, v in new.items() if k in K and r.get(k) != v}
        first = 'type' in new and 'type' not in r
        r.update(new)
        if first:
            self.buttons()                           # how many are read
        if change:
            self.table.setSortingEnabled(False)
            i = self.items[path].row()
            for k in change:
                self.cell(i, k, r)
            self.table.setSortingEnabled(True)       # sorts: the line can be another one now, so its number is asked again
            self.table.setRowHidden(self.items[path].row(), not self.fits(r))

    def done(self, turn):
        """Keep what was read. Replays that could not be read are not kept: they are tried again each time."""
        if turn != self.turn:
            return
        keep = {}
        for p, r in self.rows.items():
            if 'length' in r:
                try:
                    keep[r['name']] = dict(file=files.stamp(p), v=files.INFO_VERSION, info={k: r[k] for k in ('track', 'type', 'mod', 'length', 'end', 'cars', 'rate') if k in r})
                except OSError:
                    pass
        if keep != self.cache:
            files.save_cache(keep)
            self.cache = keep
        self.tracks()
        self.narrow()

    def tracks(self):
        """The box with the tracks: those in the list now, the choice stays."""
        want, names = self.track.currentText(), sorted({r['track'] for r in self.rows.values() if r.get('track')}, key=str.lower)
        self.track.blockSignals(True)
        self.track.clear()
        self.track.addItems(['All tracks'] + names)
        self.track.setCurrentIndex(max(0, self.track.findText(want)))
        self.track.blockSignals(False)

    def fits(self, r):
        """Is this line shown with what is chosen above the table. A replay whose length is not known fits no length."""
        q = self.q.text().strip().lower()
        if q and q not in ' '.join((r['name'], r.get('track') or '', r.get('mod') or '')).lower():
            return False
        if self.kind.currentIndex() and r.get('type') != self.kind.currentText():
            return False
        if self.track.currentIndex() > 0 and r.get('track') != self.track.currentText():
            return False
        if self.rec.currentData() is not None and bool(r['rec']) != self.rec.currentData():
            return False
        a, days = self.age.currentData(), files.age_days(r['when'])
        if a == 'today' and datetime.date.fromtimestamp(r['when']) != datetime.date.today():
            return False
        if isinstance(a, int) and (days > a if a > 0 else days <= -a):
            return False
        s = self.h.value() * 3600 + self.m.value() * 60
        if s and (r.get('length') is None or (r['length'] <= s if self.than.currentIndex() == 0 else r['length'] >= s)):
            return False
        return True

    def narrow(self, *_):
        """Show the lines that fit, hide the others, and count them."""
        n = size = 0
        for p, it in self.items.items():
            ok = self.fits(self.rows[p])
            if not ok and it.isSelected():       # never act on a line that is not shown
                self.mark(p, False)
            self.table.setRowHidden(it.row(), not ok)
            if ok:
                n, size = n + 1, size + self.rows[p]['size']
        self.shown_text = '%d of %d replays, %s' % (n, len(self.rows), show('size', size))
        self.buttons()

    def chose(self):
        """Is the list narrowed by something that is only known when a replay has been read?"""
        return bool(self.q.text().strip() or self.kind.currentIndex() or self.track.currentIndex() > 0 or self.rec.currentData() is not None or self.h.value() or self.m.value())

    def show_all(self):
        self.q.clear()
        for w in (self.kind, self.track, self.age, self.rec):
            w.setCurrentIndex(0)
        self.h.setValue(0)
        self.m.setValue(0)

    def mark(self, p, on):
        i = self.items[p].row()
        self.table.setRangeSelected(QTableWidgetSelectionRange(i, 0, i, len(COLS) - 1), on)

    def chosen(self):
        """Paths of the chosen lines that can be seen."""
        return [p for p, it in self.items.items() if it.isSelected() and not self.table.isRowHidden(it.row())]

    def buttons(self):
        """Which buttons can be pressed now, and the line of text beside them."""
        sel, busy = self.chosen(), self.busy or self.looking
        self.open_btn.setEnabled(len(sel) == 1 and not busy)
        self.other_btn.setEnabled(not busy)
        self.where_btn.setEnabled(len(sel) == 1)
        self.split_btn.setEnabled(len(sel) == 1 and not busy)
        self.del_btn.setEnabled(bool(sel) and not busy)
        self.pack_btn.setEnabled(bool(sel) and not busy and bool(self.plain(sel)))
        self.clean_btn.setEnabled(not busy)
        if not self.rows:
            self.count.setText('No replays found. Use "Open another file…" to look in another folder.')
        else:
            new = sum('type' not in r for r in self.rows.values())        # not read yet: a choice above leaves them out, and they looked as if they did not exist
            self.count.setText((self.shown_text if not new else '%s   ·   Reading details: %d of %d%s' % (self.shown_text, len(self.rows) - new, len(self.rows), ', more may appear' if self.chose() else '')) + ('   ·   %d chosen, %s' % (len(sel), show('size', sum(self.rows[p]['size'] for p in sel))) if sel
                                                  else '   ·   Click a replay and press Open, or double-click it'))

    def menu(self, pos):
        if not self.chosen():
            return
        m = QMenu(self)
        for b in (self.open_btn, self.where_btn, self.split_btn, self.pack_btn, self.del_btn):
            m.addAction(b.text(), b.click).setEnabled(b.isEnabled())
        m.exec(self.table.viewport().mapToGlobal(pos))

    # ------------------------------------------------------------ what can be done

    def is_open(self, p):
        race = self.main.race
        return bool(race) and os.path.normcase(os.path.abspath(race['path'])) == os.path.normcase(os.path.abspath(p))

    def loading(self, on):
        """A replay is being opened, or that has ended."""
        self.busy = on
        self.buttons()
        if not on and self.isVisible():
            self.refresh()

    def may_open(self):
        """Before another replay is opened: a script with changes that are not saved is asked about (save, drop, or stay)."""
        tab = getattr(self.main, 'script_tab', None)
        if tab is None or tab.may_drop():
            return True
        self.main.tabs.setCurrentWidget(tab)     # stay: there it is
        return False

    def open(self):
        sel = self.chosen()
        if len(sel) == 1 and not self.busy and not self.looking and self.may_open():
            self.main.open(sel[0])

    def browse(self):
        if self.busy or self.looking:
            return
        p, _ = QFileDialog.getOpenFileName(self, 'Open replay', files.folder(), 'rF2 replays (*.Vcr)')
        if p and self.may_open():
            self.main.open(os.path.normpath(p))

    def where(self):
        sel = self.chosen()
        if sel:
            subprocess.Popen('explorer /select,"%s"' % os.path.normpath(sel[0]))

    def ask(self, title, text, yes, icon=QMessageBox.Question):
        """True when the user presses the button called yes. Enter means Cancel."""
        b = QMessageBox(icon, title, text, QMessageBox.NoButton, self)
        go = b.addButton(yes, QMessageBox.AcceptRole)
        b.setDefaultButton(b.addButton('Cancel', QMessageBox.RejectRole))
        b.exec()
        return b.clickedButton() is go

    def look(self, what, do):
        """do() in a thread of its own, so the window stays alive; after a moment
        a small window says what is going on. Returns what do() gave, or None
        when it was stopped or went wrong (that is told).
        It waits here and lets the window draw meanwhile (processEvents). Signals and timers run during that,
        so self.looking keeps a second piece of work from starting. do must only read: after Cancel it goes on."""
        if self.looking:
            return None
        out, box, t0 = {}, None, time.monotonic()

        def work():
            try:
                out['got'] = do()
            except Exception as e:
                out['bad'] = e
        th = threading.Thread(target=work, daemon=True)
        self.looking = True
        self.buttons()
        th.start()
        try:
            while th.is_alive():
                th.join(.02)
                # no window for what is done at once
                if box is None and time.monotonic() - t0 > .3:
                    box = QProgressDialog(what, 'Cancel', 0, 0, self)
                    box.setWindowTitle('Replays')
                    box.setWindowModality(Qt.WindowModal)
                    box.setMinimumDuration(0)
                    box.setMinimumWidth(420)
                    box.show()
                if box is not None:
                    QApplication.processEvents()
                    if box.wasCanceled():
                        return None              # the thread only reads: it is left to end by itself
        finally:
            self.looking = False
            if box is not None:
                box.close()
                box.deleteLater()
            self.buttons()
        if 'bad' in out:
            QMessageBox.warning(self, 'Replays', 'It did not work: %s' % out['bad'])
            return None
        return out['got']

    def delete(self):
        sel = self.chosen()
        if not sel or self.busy or self.looking:
            return
        more = self.look('Looking for the recordings of %s…' % ('this replay' if len(sel) == 1 else 'these replays'), lambda: files.recordings_to_delete(sel))
        if more is None:
            return
        todo = sel + more
        size = sum(os.path.getsize(p) for p in todo if os.path.exists(p))
        names = '\n'.join(os.path.basename(p) for p in todo[:12]) + ('\n…' if len(todo) > 12 else '')
        text = 'Send %d replay%s to the Recycle Bin?  %d file%s with the recordings, %s.\n\n%s\n\nYour clips, scripts and comments in Studio stay.' % (
            len(sel), '' if len(sel) == 1 else 's', len(todo), '' if len(todo) == 1 else 's', show('size', size), names)
        if any(map(self.is_open, sel)):
            text += '\n\nOne of them is open in Studio now.'
        if not self.ask('Delete', text, 'Delete'):
            return
        self.bin(todo)

    def clean(self):
        if self.busy or self.looking:
            return
        found = self.look('Looking for files that no replay needs any more…', lambda: files.leftovers(files.folder()))
        if found is None:
            return
        dlg = clean_dialog.CleanDialog(self, found)
        if dlg.exec() and dlg.chosen():
            self.bin(dlg.chosen())

    def bin(self, todo):
        """These files to the Recycle Bin, one by one."""
        lost = files.bin_warning(todo)           # anything lost for good is asked about again
        if lost and not self.ask('Delete for good?', lost + '\n\nDelete anyway?', 'Delete for good', QMessageBox.Warning):
            return
        bar = QProgressDialog('', 'Stop', 0, len(todo), self)
        bar.setWindowTitle('Deleting')
        bar.setWindowModality(Qt.WindowModal)
        bar.setMinimumDuration(0)
        bar.setMinimumWidth(480)
        bad = []
        for n, p in enumerate(todo):
            bar.setLabelText(os.path.basename(p))
            bar.setValue(n)
            QApplication.processEvents()
            if bar.wasCanceled():
                break
            if files.recycle(p):
                self.main.say('to the Recycle Bin: %s' % p)
            else:
                bad.append(p)
        bar.reset()
        if bad:
            QMessageBox.warning(self, 'Delete', 'Could not be deleted. Is rF2 using it?\n\n' + '\n'.join(os.path.basename(p) for p in bad))
        self.refresh()

    def plain(self, paths):
        """Those of these replays that are not compressed."""
        out = []
        for p in paths:
            r = self.rows[p]
            if 'packed' not in r:
                try:
                    r['packed'] = files.packed(p)
                except OSError:
                    continue                     # cannot be read now: asked again next time
            if not r['packed']:
                out.append(p)
        return out

    def compress(self):
        sel = self.chosen()
        todo = self.plain(sel)
        if not todo or self.busy or self.looking:
            return
        size, skip = sum(self.rows[p]['size'] for p in todo), len(sel) - len(todo)
        names = '\n'.join(os.path.basename(p) for p in todo[:12]) + ('\n…' if len(todo) > 12 else '')
        if not self.ask('Compress', 'Compress %d replay%s, %s?\n\n%s\n\nThe name and date stay, and nothing in it is lost: Studio compares the new file with the '
                        'old one before it takes its place. A big replay takes a few minutes.%s' % (
                            len(todo), '' if len(todo) == 1 else 's', show('size', size), names,
                            '\n\n%d of the chosen replays %s compressed already.' % (skip, 'is' if skip == 1 else 'are') if skip else ''), 'Compress'):
            return
        bar = QProgressDialog('', 'Stop', 0, 1000, self)
        bar.setWindowTitle('Compressing')
        bar.setWindowModality(Qt.WindowModal)
        bar.setMinimumDuration(0)
        bar.setMinimumWidth(480)
        bar.setAutoReset(False)
        bar.setAutoClose(False)
        bad, before, after, state = [], 0, 0, dict(share=0.0, stop=False)      # state: shared with the thread

        def work(p, out):
            try:
                out['got'] = files.compress(p, lambda v: state.update(share=v), lambda: state['stop'])
            except Exception as e:
                out['bad'] = e
        self.looking = True                      # nothing else with replays while this runs
        self.buttons()
        try:
            for n, p in enumerate(todo):
                out, state['share'] = {}, 0.0
                bar.setLabelText('%s%s' % (os.path.basename(p), '   (%d of %d)' % (n + 1, len(todo)) if len(todo) > 1 else ''))
                th = threading.Thread(target=work, args=(p, out), daemon=True)
                th.start()
                while th.is_alive():
                    th.join(.05)
                    bar.setValue(int(1000 * (n + state['share']) / len(todo)))
                    QApplication.processEvents()
                    state['stop'] = state['stop'] or bar.wasCanceled()
                if 'got' in out:
                    before, after = before + out['got'][0], after + out['got'][1]
                    self.main.say('compressed: %s, %s to %s' % (os.path.basename(p), show('size', out['got'][0]), show('size', out['got'][1])))
                elif not isinstance(out['bad'], files.Stopped):
                    bad.append('%s: %s' % (os.path.basename(p), out['bad']))
                if state['stop']:
                    break
        finally:
            self.looking = False
            bar.close()
            bar.deleteLater()
            self.refresh()
        if bad:
            QMessageBox.warning(self, 'Compress', 'Not compressed, the replay is as it was:\n\n' + '\n'.join(bad))
        elif before:
            QMessageBox.information(self, 'Compress', '%s%s is now %s.' % ('Stopped. ' if state['stop'] else 'Done. ', show('size', before), show('size', after)))

    def split(self):
        """Not while rF2 is in a session (replayfiles.in_session says why); then the Split window."""
        sel = self.chosen()
        if len(sel) != 1 or self.busy or self.looking:
            return
        why = files.in_session()
        if why:
            QMessageBox.warning(self, 'Split', 'rF2 is %s.\n\nGo back to its menus or close it, then split. When a session ends, the recorder names its '
                                               'file after the newest replay, and that could be a new piece.' % why)
            return
        try:
            dlg = split_dialog.SplitDialog(self, sel[0])
        except Exception as e:
            QMessageBox.warning(self, 'Split', 'This replay cannot be read: %s' % e)
            return
        dlg.exec()
        self.refresh()
