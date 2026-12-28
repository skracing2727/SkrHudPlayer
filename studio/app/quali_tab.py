"""The Best laps tab: tick drivers, "Make replay" writes a replay file for rF2 in which their best laps
of the open replay (made for qualifying) start at the same time. Data: core/qualilaps.py; the file:
core/ghostvcr.py. User 2026-12-17: "i want a replay file", not a view in Studio."""
import os
import threading

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QDoubleSpinBox, QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QProgressBar, QPushButton,
                               QVBoxLayout, QWidget)

import ghostvcr
import qualilaps
import replayfiles


def _clock(s):
    return '%d:%06.3f' % (s // 60, s % 60)


class QualiTab(QWidget):
    made = Signal(str, object, object)       # from the writing thread: the file, what to say, what went wrong

    def __init__(self, main):
        super().__init__()
        self.main, self.laps, self.race, self.working = main, [], None, False
        v = QVBoxLayout(self)
        v.addWidget(QLabel('<b>Best laps</b>: a replay for rF2 in which the ticked drivers all drive their best lap '
                           'of this replay at the same time. Made for qualifying.'))
        self.note = QLabel('Open a qualifying replay in the Replays tab.')
        self.note.setWordWrap(True)
        v.addWidget(self.note)
        self.list = QListWidget()
        self.list.setMaximumWidth(520)
        self.list.setToolTip('Tick the drivers to put in the replay. Best lap time and the gap to the fastest.')
        v.addWidget(self.list, 1)
        row = QHBoxLayout()
        v.addLayout(row)
        for text, on in (('All', True), ('None', False)):
            b = QPushButton(text)
            b.clicked.connect(lambda _=False, on=on: self.tick_all(on))
            row.addWidget(b)
        row.addWidget(QLabel('Seconds before the line'))
        self.pre = QDoubleSpinBox()
        self.pre.setRange(0, 120)
        self.pre.setDecimals(1)
        self.pre.setValue(3)
        self.pre.setToolTip('How long each car drives before its lap starts. They all cross the line at the same moment.')
        row.addWidget(self.pre)
        row.addWidget(QLabel('after'))
        self.post = QDoubleSpinBox()
        self.post.setRange(0, 300)
        self.post.setDecimals(1)
        self.post.setValue(10)
        self.post.setToolTip('How long each car keeps driving after the line, as the replay recorded it '
                             '(a car that went to the garage stops where it was).')
        row.addWidget(self.post)
        self.make_btn = QPushButton('Make replay')
        self.make_btn.setToolTip('Writes "<this replay> best laps.Vcr" next to the replay that is open. Load it in rF2 like any replay.')
        self.make_btn.clicked.connect(self.make)
        self.make_btn.setEnabled(False)          # until a replay with timed laps is open
        row.addWidget(self.make_btn)
        row.addStretch(1)
        self.bar = QProgressBar()                # moving while the replay is written: how far it is cannot be told
        self.bar.setRange(0, 0)
        self.bar.setTextVisible(False)
        self.bar.setMaximumWidth(520)
        self.bar.hide()
        v.addWidget(self.bar)
        self.made.connect(self.written)
        self.done = QLabel('')
        self.done.setWordWrap(True)
        self.done.setTextInteractionFlags(Qt.TextSelectableByMouse)
        v.addWidget(self.done)

    def set_race(self, race, r):
        """A replay was opened. r: directing.Race of it."""
        self.race = race
        if not self.working:
            self.done.setText('')
        try:
            self.laps = qualilaps.best_laps(race, r)
            self.note.setText('%d drivers with a timed lap in %s.' % (len(self.laps), os.path.basename(race['path'])) if self.laps
                              else 'No timed laps in this replay.')
            kind = replayfiles.info(race['path'])['type']
            if self.laps and kind != 'Qualifying':                   # it works, but say so
                self.note.setText(self.note.text() + ' This replay is of a %s, not of qualifying: these are the best laps driven in it.' % kind.lower())
        except Exception as e:                                       # never in the way of opening a replay
            self.laps = []
            self.note.setText('Could not read the best laps: %s' % e)
        self.list.clear()
        for l in self.laps:
            it = QListWidgetItem('%s   %s   %s' % (l.name, _clock(l.time), '' if l is self.laps[0] else '+%.3f' % (l.time - self.laps[0].time)))
            it.setFlags(it.flags() | Qt.ItemIsUserCheckable)
            it.setCheckState(Qt.Checked)
            it.setData(Qt.UserRole, l.car)
            self.list.addItem(it)
        self.make_btn.setEnabled(bool(self.laps) and not self.working)

    def tick_all(self, on):
        for i in range(self.list.count()):
            self.list.item(i).setCheckState(Qt.Checked if on else Qt.Unchecked)

    def make(self):
        on = {self.list.item(i).data(Qt.UserRole) for i in range(self.list.count()) if self.list.item(i).checkState() == Qt.Checked}
        laps = [l for l in self.laps if l.car in on]
        if self.working:
            return
        if not laps or not self.race:
            self.done.setText('Open a replay in the Replays tab first.' if not self.race else 'This replay has no timed laps.' if not self.laps else 'Tick at least one driver.')
            return
        src = self.race['path']
        base = os.path.join(os.path.dirname(src), os.path.splitext(os.path.basename(src))[0] + ' best laps')
        out, n = base + '.Vcr', 2
        while os.path.exists(out):                                   # never over an earlier one
            out, n = '%s %d.Vcr' % (base, n), n + 1
        self.working = True                      # in a thread of its own: the window stays alive
        self.make_btn.setEnabled(False)
        self.bar.show()
        self.done.setText('Writing the replay… It is read from its start to the last of these laps: a long one takes a few minutes. You can use the other tabs meanwhile.')
        todo, pre, post = [(l.car, l.start, l.start + l.time) for l in laps], self.pre.value(), self.post.value()
        threading.Thread(target=self.write, args=(src, todo, out, pre, post), daemon=True).start()

    def write(self, src, todo, out, pre, post):
        said, text, bad = [], None, None
        try:
            length = ghostvcr.write(src, todo, out, log=said.append, pre=pre, post=post)
            text = 'Written: %s\n%d drivers, %d s, all at the line after %.1f s. In rF2: Replays, "%s". If rF2 shows its replay list already, leave it and come back.' % (
                out, len(todo), round(length), pre, os.path.splitext(os.path.basename(out))[0])
        except Exception as e:
            bad = e
        try:
            self.made.emit(out, said + [text], bad)
        except RuntimeError:
            pass                                 # the window is gone

    def written(self, out, said, bad):
        self.working = False
        self.bar.hide()
        self.make_btn.setEnabled(bool(self.laps))
        for x in said[:-1]:
            (self.main.say if self.main else print)(x)
        if bad is not None:
            for p in (out, out + '.part'):       # what is left of a replay that was not finished
                try:
                    os.remove(p)
                except OSError:
                    pass
            self.done.setText('Could not write the replay: %s' % bad)
        else:
            self.done.setText(said[-1])
