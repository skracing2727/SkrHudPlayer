"""The four steps at the top of the window: which video, which step, and only the pages (tabs) of that step. The rest is under "More".

Before 31 Dec 2026 there were 12 tabs beside each other, and no order to follow.
What a step says comes from core/steps.py (strip); it is there also when the helper's line is closed.

The pages stay in Main.tabs, all of them and with their names: only their tabs are hidden. So setCurrentWidget, helper.go and studioctl's "tab NAME"
bring any page to the front, and its tab is there as long as it is.

RACE DIRECTOR is the third choice beside the two videos (1 Jan 2027; it was hidden under "More", with "Go to 2 Clips" over it all the time). It is no
job of the helper: nothing is made there, so Play, the overlay and the clips stay as they are. While it is on (Main.director) the strip has two steps,
Replay and Incidents, and the play bar is only there while something plays (show_transport). A page of a video or a click on a job ends it.

LABELS: what a tab is called on the screen. Its name (tabText) is what the program, settings.json and studioctl go by, and stays."""
from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import QHBoxLayout, QLabel, QMenu, QPushButton, QSizePolicy, QTabBar, QVBoxLayout

import steps

WAYS = ('Auto highlights', 'Events', 'Scripted highlights')
PAGES = {'race': {1: ('Replays',), 2: WAYS}, 'laps': {1: ('Replays',), 2: ('Hot laps',)}, None: {1: ('Replays',), 2: WAYS + ('Hot laps',)}}
USUAL = ('Replays', 'Auto highlights', 'Events', 'Scripted highlights', 'Hot laps', 'Overlay', 'Telemetry', 'Record', 'Filming style', 'Clip picking', 'Race director', 'Corners', 'Cameras', 'Log')
LABELS = {'Auto highlights': 'Studio picks', 'Events': 'I pick (events)', 'Scripted highlights': 'Script'}
DIRECTOR = 'Race director'
VIDEO = WAYS + ('Hot laps', 'Overlay', 'Telemetry', 'Record')             # the pages of a video: one of them in front ends the race director
MORE = (('Filming style', 'seconds and cameras of each clip'), ('Clip picking', 'the rules by which Studio picks'), ('Corners', 'the map and the names of the corners'),
        ('Cameras', "try rF2's camera views"), ('Log', 'what Studio has done'))
COLOR = {'done': '#4bd07a', 'do': '#6cb6ff', 'wait': '#9aa3b2', 'warn': '#f6c343', 'rec': '#ff6b6b'}


def label(name):
    """What the user reads for the page of this name."""
    return LABELS.get(name, name)


class Tabs(QTabBar):
    """The tabs with the words of LABELS. Set on the QTabWidget before its first page."""

    def initStyleOption(self, opt, i):
        super().initStyleOption(opt, i)
        opt.text = label(opt.text)

    def tabSizeHint(self, i):
        s, t, m = super().tabSizeHint(i), self.tabText(i), self.fontMetrics()
        s.setWidth(s.width() + m.horizontalAdvance(label(t)) - m.horizontalAdvance(t))
        return s


class Step(QPushButton):
    """One of the four: a number, its name, and below it how it stands."""

    def __init__(self, n):
        super().__init__()
        self.n, self.was = n, None
        self.setFocusPolicy(Qt.TabFocus)           # with Tab, never by a click: after a click Space has to be for the play button
        self.setMinimumHeight(42)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        h = QHBoxLayout(self)
        h.setContentsMargins(10, 3, 8, 3)
        self.num, self.a, self.b = QLabel(str(n)), QLabel(''), QLabel('')
        self.num.setFixedSize(26, 26)
        self.num.setAlignment(Qt.AlignCenter)
        v = QVBoxLayout()
        v.setSpacing(0)
        for x in (self.a, self.b):
            x.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
            x.setTextFormat(Qt.PlainText)
            v.addWidget(x)
        h.addWidget(self.num)
        h.addLayout(v, 1)
        for x in (self.num, self.a, self.b):
            x.setAttribute(Qt.WA_TransparentForMouseEvents)

    def draw(self, title, state, text, front):
        now = title, state, text, front
        if now == self.was:
            return
        self.was = now
        c = COLOR[state]
        self.a.setText(title)
        self.b.setText(text)
        self.num.setText('\u2713' if state == 'done' else str(self.n))
        self.setToolTip('%d %s: %s\nKey: Ctrl+%d' % (self.n, title, text, self.n))
        self.setAccessibleName('Step %d, %s: %s%s' % (self.n, title, text, ', done' if state == 'done' else ''))
        self.setStyleSheet('QPushButton:focus{border:2px solid #ffffff} QPushButton{background:%s;border:1px solid %s;border-bottom:3px solid %s;border-radius:6px;padding:0}' % (
            ('#2b3a52', '#3b414c', '#6cb6ff') if front else ('#23272e', '#3b414c', '#23272e')))
        self.a.setStyleSheet('font-weight:700;font-size:11pt;background:transparent')
        self.b.setStyleSheet('color:%s;font-size:9pt;background:transparent' % c)
        self.num.setStyleSheet('border-radius:13px;font-weight:700;background:%s;color:#10141a' % c)


def pages(self, job, n):
    """The names of the pages of step n."""
    if n == 3:
        return (self.overlay_page(),)
    if n == 4:
        return ('Record',)
    return PAGES[job][n]


def step_of(self, name, job):
    """The number of the step that has this page; 0 = none, it is one of "More"."""
    return next((n for n in (1, 2, 3, 4) if name in pages(self, job, n)), 0)


def show_pages(self, *_):
    """Shows the tabs of the step that is in front. The page in front comes FIRST: while the tab in front is hidden, Qt brings the
    next tab that is made visible to the front (QTabWidget::setTabVisible), and Play would follow it."""
    t = self.tabs
    if self.paging:
        return
    self.paging = True
    try:
        front, job = t.tabText(t.currentIndex()), self.helper.job
        if front == DIRECTOR or front in VIDEO:
            set_director(self, front == DIRECTOR)
        n = step_of(self, front, job)
        self.step_at = n or self.step_at
        if n == 2 and front in WAYS and front != self.way and self.race:
            self.way = front
            self.keep(clips_page=front)
        want = {t.tabText(i) for i in range(t.count())} if self.all_tabs else {front} if self.director else set(pages(self, job, self.step_at)) | {front}
        t.setTabVisible(t.currentIndex(), True)
        for on in (True, False):
            for i in range(t.count()):
                if (t.tabText(i) in want) == on and t.isTabVisible(i) != on:
                    t.setTabVisible(i, on)
        t.tabBar().setVisible(len(want) > 1)
    finally:
        self.paging = False
    # Qt gives the keyboard to the first box or list of the new page, as the buttons at the top take none: Space, the key for Play, would tick a
    # driver there. A tab that was clicked has it, and Space plays from there
    at = self.focusWidget()                  # a step that was pressed with the keyboard keeps it: he goes on from there
    if front != self.was_front and not (len(want) > 1 and t.tabBar().hasFocus()) and at not in (*self.step_btns.values(), *self.job_btns.values(), self.director_btn):
        self.setFocus()
    self.was_front = front


def go_step(self, n):
    """To the page of step n; for the clips of a race the one that was used last."""
    job = self.helper.job
    if self.director:
        return self.helper.go(DIRECTOR if n == 2 and self.race else 'Replays')
    names = pages(self, job, n)
    want = names[0]
    if n == 2 and job != 'laps':
        want = ('Hot laps' if self.what_box.currentData() == 'laps' else 'Events') if not job else self.way or ('Events' if self.race and self.picks() else 'Auto highlights')
    self.helper.go(want)


def draw(self, f, g):
    """At every tick of the helper."""
    name = self.tabs.tabText(self.tabs.currentIndex())
    front = step_of(self, name, f.job)
    for n, title, state, text in steps.strip(g)[:2 if self.director else 4]:
        if self.director and n == 2:
            title, state, text = 'Incidents', 'wait' if not f.race or f.reading else 'done', f.incidents if f.race and not f.reading else 'Comes after that'
        self.step_btns[n].draw(title, state, text, name == DIRECTOR if self.director and n == 2 else n == front)
    for k, b in self.job_btns.items():
        b.setChecked(k == f.job and not self.director)
        b.setEnabled(not f.playing)
    self.director_btn.setChecked(self.director)


def set_director(self, on):
    """The race director is on, or a video again. Only what is seen changes."""
    if on != self.director:
        self.director = on
        self.keep(race_director=on)
        for n in (3, 4):
            self.step_btns[n].setVisible(not on)
        self.director_btn.setChecked(on)
        if hasattr(self, 'go_btn'):
            self.show_transport()


def to_director(self):
    """The click on "Race director"."""
    set_director(self, True)
    self.helper.go(DIRECTOR if self.race else 'Replays')
    show_pages(self)
    self.helper.tick()


def more(self):
    """The menu under "More": the pages of no step, all steps as a list, all tabs, help."""
    m = QMenu(self)
    m.setToolTipsVisible(True)
    other = 'Overlay' if self.overlay_page() == 'Telemetry' else 'Telemetry'
    for name, text in MORE[:-1] + ((other, 'the overlay that is not shown now'), MORE[-1]):
        m.addAction('%s:  %s' % (label(name), text), lambda name=name: self.helper.go(name))
    m.addSeparator()
    m.addAction('All steps as a list', self.helper.open_list)
    a = m.addAction('Show all tabs', lambda: set_all(self, not self.all_tabs))
    a.setCheckable(True)
    a.setChecked(self.all_tabs)
    a.setToolTip('Every page has its tab, in a row that you can drag into your own order')
    m.addAction('Manual:  the chapter of this page', self.open_manual)
    m.addAction('Ask on Discord', self.help_btn.click)
    m.setAttribute(Qt.WA_DeleteOnClose)
    # popup and not exec: that would hold up a click that comes from studioctl until the menu is closed
    m.popup(self.more_btn.mapToGlobal(QPoint(0, self.more_btn.height())))
    self.more_menu = m


def set_all(self, on):
    self.all_tabs = on
    self.keep(all_tabs=on)
    self.tabs.setMovable(on)                 # with some of them hidden a dragged tab would land between ones nobody sees
    show_pages(self)


def build(self, top, load, save):
    """The row, as the first thing of the window. self: Main. load, save: its settings."""
    self.keep, kept = save, load()
    # paging: show_pages is at work. step_at: the step whose tabs are shown. way: the page for the clips that was used last
    # was_front: the page that was in front
    self.paging, self.step_at, self.way, self.all_tabs, self.was_front = False, 1, kept.get('clips_page'), bool(kept.get('all_tabs')), None
    self.director = False
    self.job_btns, self.step_btns = {}, {}
    row = QHBoxLayout()
    row.setSpacing(0)
    look = 'QPushButton{padding:4px 9px;border-radius:0} QPushButton:checked{background:#2f6fed;color:#fff} QPushButton:focus{border:2px solid #ffffff}'
    for k, t in steps.JOBS.items():
        b = self.job_btns[k] = QPushButton(t)
        b.setCheckable(True)
        b.setMinimumHeight(42)
        b.setFocusPolicy(Qt.TabFocus)
        b.setToolTip('The video you want to make')
        b.setStyleSheet(look)
        b.clicked.connect(lambda *_, k=k: self.helper.set_job(k))
        row.addWidget(b)
    b = self.director_btn = QPushButton(DIRECTOR)
    b.setCheckable(True)
    b.setMinimumHeight(42)
    b.setFocusPolicy(Qt.TabFocus)
    b.setToolTip('No video: look at contacts, overtakes and the racing line, from above and with the pedals\nKey: Ctrl+5')
    b.setStyleSheet(look)
    b.clicked.connect(lambda *_: to_director(self))
    row.addWidget(b)
    top.addLayout(row)
    for n in (1, 2, 3, 4):
        b = self.step_btns[n] = Step(n)
        b.clicked.connect(lambda *_, n=n: go_step(self, n))
        top.addWidget(b, 1)
    m = self.more_btn = QPushButton('More \u25be')
    m.setMinimumHeight(42)
    m.setFocusPolicy(Qt.TabFocus)
    m.setToolTip('The other pages: filming style, clip picking, corners, cameras, the log. And all tabs at once, the manual and help\nKey: Ctrl+M')
    m.clicked.connect(lambda *_: more(self))
    top.addWidget(m)
    self.step_keys = [QShortcut(QKeySequence(k), self) for k in ('Ctrl+1', 'Ctrl+2', 'Ctrl+3', 'Ctrl+4', 'Ctrl+5', 'Ctrl+M')]
    for n, k in enumerate(self.step_keys[:4], 1):
        k.activated.connect(lambda n=n: self.step_btns[n].isVisibleTo(self) and go_step(self, n))
    self.step_keys[4].activated.connect(lambda: to_director(self))
    self.step_keys[5].activated.connect(lambda: more(self))
    if kept.get('race_director'):
        self.director = True
        for n in (3, 4):
            self.step_btns[n].hide()
