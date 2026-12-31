"""The four steps at the top of the window: which video, which step, and only the pages (tabs) of that step. The rest is under "More".

Before 31 Dec 2026 there were 12 tabs beside each other, and no order to follow.
What a step says comes from core/steps.py (strip); it is there also when the helper's line is closed.

The pages stay in Main.tabs, all of them and with their names: only their tabs are hidden. So setCurrentWidget, helper.go and studioctl's "tab NAME"
bring any page to the front, and its tab is there as long as it is."""
from PySide6.QtCore import QPoint, Qt
from PySide6.QtWidgets import QHBoxLayout, QLabel, QMenu, QPushButton, QSizePolicy, QVBoxLayout

import steps

WAYS = ('Auto highlights', 'Events', 'Scripted highlights')
PAGES = {'race': {1: ('Replays',), 2: WAYS}, 'laps': {1: ('Replays',), 2: ('Hot laps',)}, None: {1: ('Replays',), 2: WAYS + ('Hot laps',)}}
USUAL = ('Replays', 'Auto highlights', 'Events', 'Scripted highlights', 'Hot laps', 'Overlay', 'Telemetry', 'Record', 'Filming style', 'Clip picking', 'Race director', 'Corners', 'Cameras', 'Log')
MORE = (('Race director', 'contacts, overtakes and weaving, seen from above'), ('Filming style', 'seconds and cameras of each clip'), ('Clip picking', 'the rules by which Studio picks'), ('Corners', 'the map and the names of the corners'),
        ('Cameras', "try rF2's camera views"), ('Log', 'what Studio has done'))
COLOR = {'done': '#4bd07a', 'do': '#6cb6ff', 'wait': '#9aa3b2', 'warn': '#f6c343', 'rec': '#ff6b6b'}


class Step(QPushButton):
    """One of the four: a number, its name, and below it how it stands."""

    def __init__(self, n):
        super().__init__()
        self.n, self.was = n, None
        self.setFocusPolicy(Qt.NoFocus)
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
        self.setToolTip('%d %s: %s' % (self.n, title, text))
        self.setStyleSheet('QPushButton{background:%s;border:1px solid %s;border-bottom:3px solid %s;border-radius:6px;padding:0}' % (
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
        n = step_of(self, front, job)
        self.step_at = n or self.step_at
        if n == 2 and front in WAYS and front != self.way and self.race:
            self.way = front
            self.keep(clips_page=front)
        want = {t.tabText(i) for i in range(t.count())} if self.all_tabs else set(pages(self, job, self.step_at)) | {front}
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
    if front != self.was_front and not (len(want) > 1 and t.tabBar().hasFocus()):
        self.setFocus()
    self.was_front = front


def go_step(self, n):
    """To the page of step n; for the clips of a race the one that was used last."""
    job = self.helper.job
    names = pages(self, job, n)
    want = names[0]
    if n == 2 and job != 'laps':
        want = ('Hot laps' if self.what_box.currentData() == 'laps' else 'Events') if not job else self.way or ('Events' if self.race and self.picks() else 'Auto highlights')
    self.helper.go(want)


def draw(self, f, g):
    """At every tick of the helper."""
    front = step_of(self, self.tabs.tabText(self.tabs.currentIndex()), f.job)
    for n, title, state, text in steps.strip(g):
        self.step_btns[n].draw(title, state, text, n == front)
    for k, b in self.job_btns.items():
        b.setChecked(k == f.job)
        b.setEnabled(not f.playing)


def more(self):
    """The menu under "More": the pages of no step, all steps as a list, all tabs, help."""
    m = QMenu(self)
    m.setToolTipsVisible(True)
    other = 'Overlay' if self.overlay_page() == 'Telemetry' else 'Telemetry'
    for name, text in MORE[:-1] + ((other, 'the overlay that is not shown now'), MORE[-1]):
        m.addAction('%s:  %s' % (name, text), lambda name=name: self.helper.go(name))
    m.addSeparator()
    m.addAction('All steps as a list', self.helper.open_list)
    a = m.addAction('Show all tabs', lambda: set_all(self, not self.all_tabs))
    a.setCheckable(True)
    a.setChecked(self.all_tabs)
    a.setToolTip('Every page has its tab, in a row that you can drag into your own order')
    m.addAction('Help / Discord', self.help_btn.click)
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
    self.job_btns, self.step_btns = {}, {}
    row = QHBoxLayout()
    row.setSpacing(0)
    for k, t in steps.JOBS.items():
        b = self.job_btns[k] = QPushButton(t)
        b.setCheckable(True)
        b.setMinimumHeight(42)
        b.setFocusPolicy(Qt.NoFocus)
        b.setToolTip('The video you want to make')
        b.setStyleSheet('QPushButton{padding:4px 10px;border-radius:0} QPushButton:checked{background:#2f6fed;color:#fff}')
        b.clicked.connect(lambda *_, k=k: self.helper.set_job(k))
        row.addWidget(b)
    top.addLayout(row)
    for n in (1, 2, 3, 4):
        b = self.step_btns[n] = Step(n)
        b.clicked.connect(lambda *_, n=n: go_step(self, n))
        top.addWidget(b, 1)
    m = self.more_btn = QPushButton('More \u25be')
    m.setMinimumHeight(42)
    m.setFocusPolicy(Qt.NoFocus)
    m.setToolTip('The other pages: race director, filming style, clip picking, corners, cameras, the log. And all tabs at once, and help')
    m.clicked.connect(lambda *_: more(self))
    top.addWidget(m)
