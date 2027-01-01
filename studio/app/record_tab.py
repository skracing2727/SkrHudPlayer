"""The page Record, step 4: what will play, from top to bottom, and what has to be ready before. Nothing is chosen here.

It must be clear what will play and in what order, before anything is recorded."""
from dataclasses import replace

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QGridLayout, QHBoxLayout, QLabel, QListWidget, QPushButton, QVBoxLayout, QWidget

import steps


class RecordTab(QWidget):
    def __init__(self, main):
        super().__init__()
        # was: the lines of the list; had: the steps at the right as they were drawn, in body
        self.w, self.was, self.had, self.body = main, None, None, None
        h = QHBoxLayout(self)
        h.setContentsMargins(10, 8, 10, 8)
        left, self.right = QVBoxLayout(), QVBoxLayout()
        h.addLayout(left, 3)
        h.addSpacing(16)
        h.addLayout(self.right, 2)
        self.head = QLabel('')
        top = QHBoxLayout()
        top.addWidget(self.head, 1)
        self.change = QPushButton('Change')
        self.change.setToolTip('Back to step 2, where the clips or laps are chosen')
        self.change.clicked.connect(lambda *_: main.step_btns[1].click())
        top.addWidget(self.change, 0, Qt.AlignTop)
        left.addLayout(top)
        self.list = QListWidget()
        self.list.setFocusPolicy(Qt.NoFocus)
        self.list.setToolTip('What plays, from top to bottom. To change it, press Change.')
        left.addWidget(self.list, 1)
        self.right.addWidget(QLabel('<b>Before you record</b>'))
        self.right.addStretch(1)

    def rows(self, f):
        """([a line for each clip or lap, in the order they play], how much it is, what is to be known about it). It goes by what Play is on and not
        by the job: these are two things without a job, and after "Plays" was changed by hand."""
        w = self.w
        what = {'laps': 'laps', 'picked': 'video'}.get((w.reel or {}).get('mode')) or w.what_box.currentData()        # what plays now comes first
        if not f.race:
            return [], 'Nothing yet: open a replay first.', ''
        at = 0 if w.busy() else w.transport().get('at', 0)           # not by the box "From": its place can be missing in the video, then it plays from the top
        start = 'The buttons at the bottom begin at number %d, not at the top.' % (at + 1) if at else ''
        if what == 'laps':
            keys, secs = w.hot_tab.video()
            return (self.laps(), steps.amount(replace(f, job='laps', clips=len(keys), secs=secs, order=w.hot_tab.by.currentText())), start) if keys else ([], 'Nothing yet: tick laps in step 2.', '')
        if what != 'video':
            return [], '"Plays" at the bottom is on "%s": that will play, not the video of the steps.' % w.what_box.currentText(), ''
        n, clips, secs = w.video_info()[:3]
        if not n:
            return [], 'Nothing yet: choose the clips in step 2.', ''
        out = ['%2d.   %5.1f s   %s' % (i, g['b'] - g['a'], '   +   '.join('%s  %s' % (e['clock'], w.clip_text(e)) for e in g['ev'])) for i, g in enumerate(w.video_clips, 1)]
        return out, steps.amount(replace(f, job='race', clips=n, parts=len(clips), secs=secs)), start

    def laps(self):
        """The lines of "Will play" on the page Hot laps."""
        p = self.w.hot_tab.play_list
        return [p.item(i).text() for i in range(p.count())]

    def draw(self, f):
        """At each tick while it is in front."""
        w = self.w
        rows, text, more = now = self.rows(f)
        if now != self.was:
            self.was = now
            self.head.setText(('<b>Will play, from top to bottom:</b> ' if rows else '') + text + ('<br>' + more if more else ''))
            self.list.clear()
            self.list.addItems(rows)
        self.change.setEnabled(bool(f.race) and not f.playing)
        R = w.reel                           # the clip that plays is marked, when it is this video and not another list of clips
        if R and R.get('mode') in ('laps', 'picked') and len(R['clips']) == self.list.count():
            if self.list.currentRow() != R['i']:
                self.list.setCurrentRow(R['i'])
        elif self.list.currentRow() >= 0:
            self.list.setCurrentRow(-1)
        its = [s for s in steps.steps(f) if s.key not in ('open', 'clips', 'record')]
        # the seconds in it would make all buttons anew each second, also under a pressed mouse button
        its = [s._replace(text='rF2 has just loaded this replay. You need to do nothing.') if s.key == 'rf2' and s.state == 'wait' and f.rf2 == 'wait' else s for s in its]
        if f.playing:                        # nothing is to be changed now, and OBS would say "recording already"
            its = []
        if its != self.had:
            self.had = its
            if self.body:
                self.body.hide()
                self.body.deleteLater()
            self.body = QWidget()
            w.helper.rows(QGridLayout(self.body), its, f, 220)
            self.right.insertWidget(1, self.body)
