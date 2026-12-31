"""The window that cuts a replay into pieces: how to cut it, how many pieces
that makes, and then the work itself (core/vcrsplit.py). Opened by replays_tab.split.

Threads: the window is on the main thread; counting the laps (count) and the cutting (work) each have a
thread of their own and speak to the window only through signals. The packing threads of vcrsplit come on top.
Each split unpacks into a folder of its own, "_split...", beside the replay, the disk whose free room tell()
looks at. It is removed at the end; after a crash Clean up finds it (replayfiles.split_folders)."""
import gc
import math
import os
import shutil
import tempfile
import threading
import time

from PySide6.QtCore import Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QCheckBox, QDialog, QHBoxLayout, QLabel, QMessageBox, QPlainTextEdit, QProgressBar, QPushButton, QRadioButton, QSpinBox, QVBoxLayout

import replayfiles as files
import vcrsplit


def size_text(v):
    """Bytes as text, in GB and MB of 10^9 and 10^6. (The limit of a piece is in MB of 2^20.)"""
    return '%.2f GB' % (v / 1e9) if v >= 1e9 else '%.1f MB' % (v / 1e6)


class Stopped(Exception):
    """The user stopped the split."""


class SplitDialog(QDialog):
    laps_at, laps_are = Signal(float), Signal(int)                      # counting: how far (0..1); the laps, -1 = cannot be read
    said, share, ended = Signal(str), Signal(float), Signal(str)        # cutting: a line of text; how far (0..1); the last line

    def __init__(self, parent, vcr):
        """vcr: path of the replay. An exception when it cannot be read."""
        super().__init__(parent)
        # total: laps of the leader, None = not known (yet); working: a split runs; gone: the counting must stop;
        # stop: the user wants the split stopped
        self.vcr, self.total, self.working, self.gone, self.stop = vcr, None, False, False, False
        h = files.header(vcr)
        # seconds on the session's clock, seconds, unpacked bytes; recs: the .skrrec files to split with it
        self.start, self.span, self.raw = h['start'], h['end'] - h['start'], files.raw_size(vcr)
        self.recs = files.recordings_to_split(vcr)
        self.limit = vcrsplit.DEFAULT_LIMIT_MB * 2 ** 20
        self.setWindowTitle('Split')
        self.setMinimumWidth(640)
        lay = QVBoxLayout(self)
        lay.setSpacing(10)
        t = QLabel(os.path.basename(vcr))
        t.setFont(QFont('Segoe UI', 12, QFont.Bold))
        lay.addWidget(t)
        self.info = QLabel()
        lay.addWidget(self.info)
        self.by_size = QRadioButton('As few pieces as rF2 can play (each under %d MB unpacked)' % vcrsplit.DEFAULT_LIMIT_MB)
        self.by_size.setToolTip('rF2 crashes on a replay of more than 2 GB unpacked.')
        self.by_size.setChecked(True)
        lay.addWidget(self.by_size)
        self.h, self.m, self.n = QSpinBox(), QSpinBox(), QSpinBox()
        for w, a, b, v, s in ((self.h, 0, 48, 1, ' h'), (self.m, 0, 59, 0, ' min'), (self.n, 1, 999, 10, ' laps of the leader')):
            w.setRange(a, b)
            w.setValue(v)
            w.setSuffix(s)
            w.setToolTip('How long each piece is.')
        self.by_time, self.by_laps = QRadioButton('A new piece every'), QRadioButton('A new piece every')
        for r, ws, tip in ((self.by_time, (self.h, self.m), 'Cuts after this much time.'), (self.by_laps, (self.n,), 'Cuts as the leader crosses the line.')):
            r.setToolTip(tip)
            row = QHBoxLayout()
            row.addWidget(r)
            for w in ws:
                row.addWidget(w)
                w.valueChanged.connect(lambda *_, r=r: (r.setChecked(True), self.tell()))
            row.addStretch(1)
            lay.addLayout(row)
        for r in (self.by_size, self.by_time, self.by_laps):
            r.toggled.connect(self.tell)
        self.est = QLabel()
        self.est.setWordWrap(True)
        self.est.setStyleSheet('color:#f6c343')
        lay.addWidget(self.est)
        more = QLabel(('Also split: ' + ', '.join(os.path.basename(p) for p in self.recs) if self.recs else 'There is no recording of it: only the replay is split.')
                      + '\nThe pieces are called "… part 1", "… part 2" and stand next to it. The replay itself is not changed. A big one takes several minutes.')
        more.setWordWrap(True)
        more.setStyleSheet('color:#9aa3b2')
        lay.addWidget(more)
        self.swap = QCheckBox()                  # pieces of an earlier split: asked about before any work starts
        self.swap.setToolTip('Without this, nothing can be split: a piece is never written over another file.')
        self.swap.setStyleSheet('color:#ff8f8f')
        self.swap.toggled.connect(self.tell)
        lay.addWidget(self.swap)
        self.show_old()
        self.bar = QProgressBar()
        self.bar.setRange(0, 1000)
        self.bar.setFormat('%p %')
        self.bar.hide()
        lay.addWidget(self.bar)
        self.out = QPlainTextEdit()
        self.out.setReadOnly(True)
        self.out.setMinimumHeight(170)
        self.out.setToolTip('What it is doing.')
        self.out.hide()
        lay.addWidget(self.out)
        b = QHBoxLayout()
        b.addStretch(1)
        self.no, self.ok = QPushButton('Cancel'), QPushButton('Split')
        self.no.setToolTip('Closes this window. While it is cutting: stops, and removes the pieces written so far.')
        self.ok.setToolTip('Starts cutting.')
        self.no.clicked.connect(self.reject)
        self.ok.clicked.connect(self.go)
        b.addWidget(self.no)
        b.addWidget(self.ok)
        lay.addLayout(b)
        self.laps_at.connect(lambda v: self.gone or self.say_info('counting laps… %d %%' % min(99, 100 * v)))
        self.laps_are.connect(self.counted)
        self.said.connect(self.out.appendPlainText)
        # never back: the estimate of vcrsplit goes down while a long piece is read and nothing is packed
        self.share.connect(lambda v: self.bar.setValue(max(self.bar.value(), round(1000 * v))))
        self.ended.connect(self.finished_work)
        self.say_info('counting laps…')
        self.tell()
        threading.Thread(target=self.count, daemon=True).start()

    def pieces(self):
        """The files a split of this replay writes ("… part 1", "… part 2", of the replay and of its recording) that are there now."""
        base = os.path.splitext(os.path.basename(self.vcr))[0]
        out = []
        for d, ext in [(os.path.dirname(self.vcr), '.vcr')] + ([(os.path.dirname(self.recs[0]), '.skrrec')] if self.recs else []):
            try:
                have = {f.lower(): f for f in os.listdir(d)}
            except OSError:
                continue
            for i in range(1, 1000):             # as in vcrsplit.split_all, which looks for old pieces up to part 999
                for end in (ext, ext + '.part'):
                    f = have.get((vcrsplit.piece_name(base, i) + end).lower())
                    if f:
                        out.append(os.path.join(d, f))
        return out

    def show_old(self):
        """The box that offers to replace the pieces of an earlier split; hidden when there are none."""
        self.old = one = self.pieces()
        one = len(one) == 1
        names = sorted({os.path.basename(p) for p in self.old}, key=str.lower)
        self.swap.setText('This replay was split before: %d file%s of it %s here (%s%s).\nReplace %s: the old one%s to the Recycle Bin.' % (
            len(self.old), '' if one else 's', 'is' if one else 'are', ', '.join(names[:3]), ', …' if len(names) > 3 else '', 'it' if one else 'them', ' goes' if one else 's go'))
        self.swap.setVisible(bool(self.old))

    def say_info(self, laps=''):
        self.info.setText('%s long, %s, %s unpacked%s' % (vcrsplit.clock(self.span), size_text(os.path.getsize(self.vcr)), size_text(self.raw), laps and ', ' + laps))

    def count(self):
        """In its own thread: the laps. It reads the whole replay (about 70 s for 24 hours), so the window does not wait for it."""
        try:
            n = vcrsplit.count_laps(self.vcr, stop=lambda: self.gone, progress=lambda t: self.laps_at.emit((t - self.start) / max(1e-6, self.span)))
            if n is not None:
                self.laps_are.emit(n)
        except RuntimeError:
            pass                                 # the window is gone
        except Exception:
            self.laps_are.emit(-1)

    def counted(self, n):
        self.total = n if n > 0 else None
        self.say_info('%d laps by the leader' % n if n >= 0 else 'its laps cannot be read')
        self.tell()

    def every(self):
        return self.h.value() * 3600 + self.m.value() * 60

    def tell(self, *_):
        """Roughly how many pieces: the race is taken to be written evenly."""
        fits = self.span * self.limit / max(1, self.raw)        # this much time fits in one piece
        over = self.raw > self.limit
        sooner = '\nrF2\'s limit can cut a piece sooner: about %s fits in one.' % vcrsplit.clock(fits) if over else ''
        ok = True
        if self.by_laps.isChecked():
            n = self.n.value()
            if not self.total:
                text = 'How many pieces this makes is known when the laps are counted.' + sooner
            elif self.total > n:
                k = math.ceil(self.total / n)
                text = 'About %d pieces of %d laps, the last one %d.%s' % (k, n, self.total - n * (k - 1), sooner)
            else:
                text, ok = 'The race is not longer than that.' + sooner, over
        else:
            every = self.every() if self.by_time.isChecked() else fits
            step = min(every, fits)
            if not every:
                text, ok = 'Choose a time above 0.', False
            else:
                k = max(1, math.ceil(self.span / step - 1e-6))
                text = 'About %d pieces of %s, the last one %s.%s' % (k, vcrsplit.clock(step), vcrsplit.clock(self.span - step * (k - 1)), sooner if every > fits else '')
                if k == 1:
                    text, ok = 'One piece: nothing to split.', False
        # the unpacked pieces and the packed ones are on the disk together; 1.1: margin; why this number: reason not found
        need, free = self.raw + 1.1 * os.path.getsize(self.vcr), shutil.disk_usage(os.path.dirname(self.vcr)).free
        if ok and free < need:
            text, ok = 'Not enough room on the disk: up to %s is needed, %s is free.' % (size_text(need), size_text(free)), False
        if ok and self.old and not self.swap.isChecked():
            text, ok = text + '\nTick the box below to replace the pieces that are here already, or delete them in the Replays tab first.', False
        self.est.setText(text)
        self.ok.setEnabled(ok and not self.working)

    def go(self):
        """The Split button: old pieces to the Recycle Bin (if the box is ticked), then the work in a thread."""
        if self.working:
            return
        self.old = self.pieces()                 # as it is now
        if self.old:
            if not self.swap.isChecked():
                return self.tell()
            bad = [p for p in self.old if not files.recycle(p)]
            self.show_old()
            if bad or self.old:
                self.out.show()
                self.out.appendPlainText('Not started: an old piece could not be moved to the Recycle Bin. Is rF2 or Studio using it?\n' + '\n'.join(bad or self.old))
                return self.tell()
        self.working, self.gone, self.stop = True, True, False          # gone: stops the counting (it is not begun again after a failed split)
        if not self.total:
            self.say_info()
        every = self.every() if self.by_time.isChecked() else None
        laps = self.n.value() if self.by_laps.isChecked() else None
        for w in (self.by_size, self.by_time, self.by_laps, self.h, self.m, self.n, self.ok):
            w.setEnabled(False)
        self.no.setText('Stop')
        self.bar.setValue(0)
        self.bar.show()
        self.out.show()
        threading.Thread(target=self.work, args=(every, laps), daemon=True).start()

    def work(self, every, laps):
        """In its own thread. every: seconds, or None; laps: a number, or None. Ends with the signal ended,
        whose text begins with "Done" only when all pieces are there (finished_work looks at that)."""
        tmp, began, before = None, time.time(), set(threading.enumerate())

        def step(v):                             # the one place the cutting looks up: here it can be stopped
            if self.stop:
                raise Stopped()
            self.share.emit(v)
        try:
            tmp = tempfile.mkdtemp(prefix='_split', dir=os.path.dirname(self.vcr))      # the unpacked pieces; gone at the end, whatever happens
            files.SPLITTING.add(os.path.normcase(tmp))         # Clean up leaves it alone
            made = vcrsplit.split_all(self.vcr, self.recs or None, log=self.said.emit, every_s=every, every_laps=laps, progress=step, tmpdir=tmp)
            for p, a, b, _ in made:
                self.said.emit('%s   %s to %s' % (os.path.basename(p), vcrsplit.clock(a), vcrsplit.clock(b)))
            end = 'Done: %d piece%s. rF2 shows them after you refresh its replay list.' % (len(made), '' if len(made) == 1 else 's')
        except Exception as e:
            end = 'Stopped.' if isinstance(e, Stopped) else 'It did not work: %s.' % e
            try:
                end += ' ' + self.undo(began, before)
            except Exception as x:
                end += ' The pieces of this try could not be removed: %s' % x
        if tmp:
            gc.collect()                         # a piece that was not finished lets go of its file
            shutil.rmtree(tmp, ignore_errors=True)
            files.SPLITTING.discard(os.path.normcase(tmp))
        try:
            self.ended.emit(end)
        except RuntimeError:
            pass                                 # the window is gone

    def undo(self, began, before):
        """After a stop or a failure: no half split is left behind. Waits for the pieces
        that are being written (each in a thread of its own), then removes what this try wrote."""
        # the packing threads: Python calls a thread "Thread-n (run)" after its function, vcrsplit.split_vcr's run.
        # They cannot be stopped, only waited for: 15 minutes each at most
        busy = [t for t in threading.enumerate() if t not in before and t is not threading.current_thread() and t.name.endswith('(run)')]
        if any(t.is_alive() for t in busy):
            self.said.emit('Waiting for the piece that is being written, then the pieces of this try are removed…')
        for t in busy:
            t.join(900)
        left = []
        for p in self.pieces():
            try:
                if os.path.getmtime(p) >= began - 2:                 # only what this try wrote (2 s of margin)
                    os.remove(p)
            except OSError:
                left.append(os.path.basename(p))
        return 'These could not be removed, delete them in the Replays tab: %s' % ', '.join(left) if left else 'Nothing of this try is left: the replay itself is as it was.'

    def finished_work(self, text):
        """After work, on the main thread."""
        self.working = False
        self.out.appendPlainText(text)
        done = text.startswith('Done')
        self.bar.setValue(1000 if done else 0)
        self.no.setText('Close')
        self.no.setEnabled(True)
        if not done:                             # to try again, with another choice
            for w in (self.by_size, self.by_time, self.by_laps, self.h, self.m, self.n):
                w.setEnabled(True)
            self.show_old()
            self.tell()

    def reject(self):
        """Cancel, Close, Stop, Esc and the X all come here. While it cuts, the window stays: it only asks whether to stop."""
        if not self.working:
            self.gone = True
            return super().reject()
        if self.stop:
            return                               # stopping already
        if QMessageBox.question(self, 'Split', 'Stop cutting? The pieces written so far are removed. The replay itself is not changed.') == QMessageBox.Yes and self.working:
            self.stop = True
            self.no.setText('Stopping…')
            self.no.setEnabled(False)
