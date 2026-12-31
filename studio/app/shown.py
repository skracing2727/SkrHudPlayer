"""The switch beside the play buttons: which overlay is shown, and where.

    Overlay: [Highlights] [Telemetry]    Show in: [OBS] [Off]    ● what is the case now

Only one of the two is shown at a time. Before, each had its own source in OBS and both could be on.

The choice itself is kept by OverlayTab (set_shown); core/overlayserver.py gives a page that is not chosen nothing to show. The two tabs show
their own overlay in their editor whatever is chosen here.

It goes with what "Play:" is on: hot laps need the telemetry, a race the highlights. Somebody who chooses the other one for a job keeps it for
that job. While Studio plays or records something it changes only when what plays is of the other job (follow), never because another page was opened.

A recording or a stream can also be started in OBS by hand. So before each change by itself OBS is asked (try_change), and while it records or
streams the overlay stays, and the user is told. His own click changes it at once. Play and record does not go this way: Recorder.go has just
heard that OBS is free, and sets the overlay of its video there (now). An old answer must never hold that one back."""
import time

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QButtonGroup, QHBoxLayout, QLabel, QPushButton, QWidget

import obs

PAGES = (('overlay', 'Highlights', 'The race overlay: tower, map, driver card, comments. You arrange it in the Overlay tab.'),
         ('telemetry', 'Telemetry', 'The graphs, time gained or lost and driving lines. You arrange it in the Telemetry tab.'))
PLACES = (('obs', 'OBS', 'The Browser source in OBS shows it. The game itself stays clean. Up to 60 pictures a second.'),
          ('off', 'Off', 'It is not shown anywhere'))
AGAIN = 2.0        # s until OBS is asked again while it keeps the overlay from changing
MISSES = 3         # questions in a row without an answer after which an OBS that recorded is taken as closed
USUAL = dict(race='overlay', laps='telemetry')
STYLE = ('QPushButton { padding:4px 8px; border:1px solid #3b414c; border-radius:0; background:#262a33; color:#c6ccd6; }'
         'QPushButton:checked { background:#2f6f86; color:#fff; font-weight:600; } QPushButton:disabled { color:#6b7280; }')


class Shown(QWidget):
    """ov: the Overlay tab. kept: {'race' or 'laps': page}, what the user chose. save: Main's save_settings. busy(): does Studio record,
    or is it about to, or does OBS still end the file.
    changed(asked): another overlay is on; asked = by the user's click. ask(fn, then): Recorder.ask. tell(text, seconds): the line beside Play."""

    def __init__(self, ov, kept, save, busy, changed, ask, tell):
        super().__init__()
        self.ov, self.save, self.busy, self.changed = ov, save, busy, changed
        self.pages = {k: v for k, v in (kept if isinstance(kept, dict) else {}).items() if k in USUAL and v in USUAL.values()}
        self.job, self.said = None, None
        self.ask, self.tell = ask, tell
        # due: the page it should change to by itself. asking: OBS is asked about it. held: 'recording' or 'streaming', why it may not.
        # again: time.monotonic() before which OBS is not asked again
        # missed: questions in a row without an answer since then
        self.due, self.asking, self.held, self.again, self.missed = None, False, '', 0.0, 0
        h = QHBoxLayout(self)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(6)
        self.page_btns = self.row(h, 'Overlay:', PAGES, lambda k: self.choose(k))
        h.addSpacing(4)
        self.where_btns = self.row(h, 'Show in:', PLACES, lambda k: (self.ov.set_shown(where=k), self.refresh()))
        self.lbl = QLabel('')
        self.lbl.setTextFormat(Qt.RichText)
        self.lbl.setMinimumWidth(16)                           # in a narrow window only the dot is seen; the pop-up has the words
        h.addWidget(self.lbl)
        self.setEnabled(bool(ov.srv))
        self.refresh()

    def row(self, h, title, items, fn):
        """A label and buttons of which one is always down."""
        h.addWidget(QLabel(title))
        group, out, inner = QButtonGroup(self), {}, QHBoxLayout()
        inner.setSpacing(0)
        for k, text, tip in items:
            b = out[k] = QPushButton(text)
            b.setCheckable(True)
            b.setStyleSheet(STYLE)
            b.setToolTip(tip)
            b.setFocusPolicy(Qt.NoFocus)                       # Space is for the play button
            b.clicked.connect(lambda _=False, k=k: fn(k))
            group.addButton(b)
            inner.addWidget(b)
        h.addLayout(inner)
        return out

    def choose(self, page):
        """The user's own click: also for the next time with this job."""
        self.pages[self.job or 'race'] = page
        self.save(overlay_pages=self.pages)
        self.put(page, True)

    def put(self, page, asked):
        self.due, self.held = None, ''
        self.ov.set_shown(page=page)
        self.refresh()
        self.changed(asked)

    def want(self):
        return self.pages.get(self.job) or USUAL[self.job]

    def follow(self, job, plays=None):
        """The overlay that belongs to what is about to be played. Called four times a second. plays: the job of what plays now; it changes only
        when that is of the other job than what played before, never because another tab was opened."""
        if not self.ov.srv:
            return
        if not self.busy() and plays != (self.job or 'race'):
            self.job = plays or job
            self.due = self.want() if self.want() != self.ov.srv.page_on else None
            if not self.due:
                self.held = ''
        if self.due and not self.busy():
            self.try_change()
        self.refresh()

    def try_change(self):
        """Change to the page that is due, unless OBS records or streams. It is asked in a thread. No answer = nothing is known, and it changes; but an OBS
        that recorded a moment ago still does: one missed answer must not change the overlay in the middle of that recording."""
        if self.ov.srv.where == 'off':                         # nobody sees it
            return self.put(self.due, False)
        if self.asking or time.monotonic() < self.again:
            return
        self.asking = True

        def then(air, why):
            self.asking = False
            if self.busy() or not self.due:                    # Studio records now, or the user went back or clicked
                return
            self.missed = self.missed + 1 if why else 0
            if why and self.held and self.missed < MISSES:
                self.again = time.monotonic() + AGAIN
                return
            on = '' if why or not air else 'recording' if air['recording'] else 'streaming' if air['streaming'] else ''
            if not on:
                return self.put(self.due, False)
            self.again = time.monotonic() + AGAIN
            if on != self.held:
                self.held = on
                self.tell('%s. Click on the other one to change it now.' % self.stays(), 20)
            self.refresh()
        self.look(then)

    def look(self, then):
        self.ask(obs.on_air, then)

    def stays(self):
        return 'OBS is %s: the overlay stays on %s' % (self.held, dict((p[0], p[1]) for p in PAGES)[self.ov.srv.page_on])

    def now(self, job):
        """The overlay of the video that is recorded from here on, at once. For Recorder.go only, which knows that OBS does not record yet."""
        if self.ov.srv:
            self.job = job
            if self.want() != self.ov.srv.page_on:
                self.put(self.want(), False)
            self.due, self.held = None, ''

    def refresh(self):
        if not self.ov.srv:
            return self.lbl.setText('The overlay could not start')
        now = self.ov.srv.page_on, self.ov.srv.where, self.ov.shown_text(), self.held
        if now == self.said:
            return
        self.said = now
        self.page_btns[now[0]].setChecked(True)
        self.where_btns[now[1]].setChecked(True)
        colour, text, more = now[2]
        if self.held:
            colour, text, more = '#f6c343', self.stays(), 'A click on the other one changes it at once. ' + more
        self.lbl.setText('<span style="color:%s">●</span> %s' % (colour, text))
        self.lbl.setToolTip('%s. %s' % (text[:1].upper() + text[1:], more))
