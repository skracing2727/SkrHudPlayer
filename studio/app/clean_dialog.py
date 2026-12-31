"""The window that finds files no replay needs any more, and sends the ticked
ones to the Recycle Bin (what is a leftover: core/replayfiles.py, leftovers).
It only shows and ticks: replays_tab.clean finds the files before and deletes what chosen() gives after."""
import datetime
import os

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QAbstractItemView, QCheckBox, QDialog, QHBoxLayout, QHeaderView, QLabel, QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout

import vcrsplit
from split_dialog import size_text

COLS = (('File', 380), ('Why it is here', 250), ('Date', 130), ('Session', 100), ('Length', 75), ('Size', 80))


class Row(QTableWidgetItem):
    """A cell that sorts by v (a date, a number of bytes) and not by its text."""

    def __init__(self, text, v):
        super().__init__(text)
        self.v = v

    def __lt__(self, o):
        return self.v < o.v


class CleanDialog(QDialog):
    """found: the list of replayfiles.leftovers. Accepted = the user pressed Delete."""

    def __init__(self, parent, found):
        super().__init__(parent)
        self.setWindowTitle('Clean up')
        self.resize(1120, 640)
        self.ticks = []                          # (file, its first cell): the cell keeps its file when the list is sorted
        lay = QVBoxLayout(self)
        t = QLabel('Files you can do without' if found else 'Nothing to clean up')
        t.setFont(QFont('Segoe UI', 12, QFont.Bold))
        lay.addWidget(t)
        more = QLabel('A recording is the file of the recorder plugin. Without its replay Studio cannot use it. Not ticked: recordings with much more in them than Studio uses today. Only the ticked files go, to the Recycle Bin.'
                      if found else 'Every recording belongs to a replay, and there are no temporary files left behind.')
        more.setWordWrap(True)
        more.setStyleSheet('color:#9aa3b2')
        lay.addWidget(more)
        self.table = t = QTableWidget(len(found), len(COLS))
        t.setHorizontalHeaderLabels([c[0] for c in COLS])
        t.verticalHeader().setVisible(False)
        t.setAlternatingRowColors(True)
        t.setShowGrid(False)
        t.setWordWrap(False)
        t.setEditTriggers(QAbstractItemView.NoEditTriggers)
        t.setSelectionBehavior(QAbstractItemView.SelectRows)
        for i, f in enumerate(found):
            name = os.path.basename(f['path'])
            it = Row(name, name.lower())
            it.setFlags(it.flags() | Qt.ItemIsUserCheckable)
            it.setCheckState(Qt.Checked if f.get('tick', True) else Qt.Unchecked)
            it.setToolTip(f['path'])
            self.ticks.append((f, it))
            t.setItem(i, 0, it)
            for c, (text, v) in enumerate(((f['why'], f['why']), (datetime.datetime.fromtimestamp(f['when']).strftime('%Y-%m-%d  %H:%M'), f['when']), (f['session'], f['session']),
                                           (vcrsplit.clock(f['length']) if f['length'] else '', f['length']), (size_text(f['size']), f['size'])), 1):
                it = Row(text, v)
                if c >= 4:
                    it.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                t.setItem(i, c, it)
        for i, c in enumerate(COLS):
            t.setColumnWidth(i, c[1])
        t.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        t.setSortingEnabled(True)
        t.sortByColumn(2, Qt.DescendingOrder)
        t.itemChanged.connect(self.tell)
        lay.addWidget(t, 1)
        t.setVisible(bool(found))
        b = QHBoxLayout()
        self.all = QCheckBox('All')
        self.all.setToolTip('Ticks every file, or none.')
        self.all.setChecked(True)
        self.all.setVisible(bool(found))
        self.all.clicked.connect(self.tick_all)
        b.addWidget(self.all)
        self.count = QLabel('')
        b.addWidget(self.count, 1)
        no, self.ok = QPushButton('Close'), QPushButton('Delete ticked files')
        no.setToolTip('Closes this window. Nothing is deleted.')
        self.ok.setToolTip('Sends the ticked files to the Recycle Bin.')
        no.clicked.connect(self.reject)
        self.ok.clicked.connect(self.accept)
        self.ok.setVisible(bool(found))
        b.addWidget(no)
        b.addWidget(self.ok)
        lay.addLayout(b)
        if not found:
            self.resize(520, 150)
        self.tell()

    def tick_all(self, on):
        self.table.blockSignals(True)            # else tell() runs for every line
        for _, it in self.ticks:
            it.setCheckState(Qt.Checked if on else Qt.Unchecked)
        self.table.blockSignals(False)
        self.table.viewport().update()
        self.tell()

    def chosen(self):
        """The paths of the ticked files."""
        return [f['path'] for f, it in self.ticks if it.checkState() == Qt.Checked]

    def tell(self, *_):
        """How many are ticked, and how big they are. Also called when a tick changes."""
        on = [f for f, it in self.ticks if it.checkState() == Qt.Checked]
        self.all.setChecked(len(on) == len(self.ticks))
        self.count.setText('%d of %d files ticked, %s' % (len(on), len(self.ticks), size_text(sum(f['size'] for f in on))) if self.ticks else '')
        self.ok.setEnabled(bool(on))
