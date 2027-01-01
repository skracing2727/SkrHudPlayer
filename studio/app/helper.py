"""The helper: one line over every tab that says what to do next to get a video, with a button that does it or goes there.

What the steps are and what they say is in core/steps.py, which knows nothing of windows. Here the facts are gathered (facts), the line and
the list of all steps are drawn, and the buttons do their work (do).

Three rules:
  - it never brings a page to the front by itself, and never opens itself again once it is closed (the ×). The four steps above it
    (app/stepbar.py) get their facts from here too, and go on when the line is closed
  - it looks at the PC only from memory, four times a second (tick, called by Main.tick). OBS is asked in a thread, and only when that
    step is reached, when the user comes back to Studio, when "Check again" is pressed, and always before a recording
  - it changes nothing in OBS or rF2 without a click

record() is the way every "Play and record" button goes, also with the helper closed: a video recorded with the wrong overlay, or with none, is lost. It looks first, then hands over to app/recording.py."""
import os
import subprocess
import time

from PySide6.QtCore import QPoint, Qt, QTimer
from PySide6.QtWidgets import QApplication, QComboBox, QFrame, QGridLayout, QHBoxLayout, QLabel, QPushButton, QSizePolicy, QVBoxLayout

import obs
import recording
import rf2
import script_tab
import stepbar
import steps
from telemetry_tab import PAIRS

AGAIN = 2.0      # s: while OBS says that it records it is asked again. Just after a recording it still says so for a moment, and that stood there until the next video (found 1 Jan 2027)
obs_look, obs_show = obs.look, obs.show          # looked up at each call: the tests put their own here
DEAD = 0.6         # s a button does nothing after it got another meaning: a click meant for the old one must not land on "Record"
OLD = 5.0          # s after which OBS is asked again when the user comes back to Studio
NOTE = 15.0        # s that a message of the play bar is shown here
SHADES = {'do': ('#1d3557', '#6cb6ff'), 'wait': ('#2a2d35', '#9aa3b2'), 'ready': ('#1d4030', '#4bd07a'), 'done': ('#1d4030', '#4bd07a'),
          'rec': ('#5c1f26', '#ff8b94'), 'warn': ('#4a3a12', '#f6c343')}          # state: (background, the colour of the count)
MARK = {'done': '\u2713', 'do': '\u25b6', 'wait': '\u2026', 'extra': '\u2022'}
WAYS = (('Studio picks', 'tab:Auto highlights'), ('I pick', 'tab:Events'), ('Script', 'tab:Scripted highlights'))       # to choose the clips
TIPS = {'pick': 'Studio chooses the clips, as the settings here say', 'best': "Ticks the fastest lap of every driver, in the Hot laps tab",
        'fastest': 'Every lap is compared with the fastest one of this replay, as the thin line in the graphs',
        'use_hot': 'The graphs and time differences that are switched on compare with that lap. Undo is in the Telemetry tab',
        'copy_name': "Copies the name of the replay: in rF2's list of replays it has the same", 'ask_obs': 'Asks OBS again',
        'fix': 'Leaves exactly one source with Studio\'s overlay switched on in OBS. Nothing else is changed there',
        'where': 'Sets "Show in" at the bottom of the window', 'lines': 'Puts the driving lines on the telemetry overlay and opens that tab, where you can move them',
        'keep': 'Studio does not say this again for this replay', 'copy_url': 'Copies the address for the Browser source in OBS',
        'record': 'Looks at OBS first, then plays it all in rF2 from the start and records it', 'stop': 'Stops, and pauses rF2. A recording is ended too',
        'folder': 'Shows the file in its folder', 'clear': 'Goes on with the next step'}
RF2_TIP = 'In rF2 do not press Resume: that puts you in the car.'


class Helper(QFrame):
    """The line. main: the window. load, save: the settings (Main's own functions)."""

    def __init__(self, main, load, save):
        super().__init__(main)
        self.w, self.load, self.save = main, load, save
        kept = load()
        self.job, self.view = kept.get('helper_job'), 'off' if kept.get('helper_view') == 'off' else 'line'
        self.no_lines = bool(kept.get('helper_no_lines'))         # "Show the driving lines too?": No
        self.always = set(kept.get('helper_pictures') or [])      # what OBS showed when the user said "Always like this" (steps.picture)
        self.pending = False                     # OBS is asked, or a question is open, before a recording: no second one may begin
        # of the replay that is open: skipped, kept: what was passed over. first: the ticks it was opened with, None once they were changed
        self.race, self.skipped, self.kept, self.first, self.seen, self.needed = None, set(), set(), None, set(), False
        # what OBS said last; why it did not; when it was asked; the number of the question; is one out
        self.obs, self.obs_why, self.obs_at, self.obs_n, self.asking = None, '', None, 0, False
        # what plays: the reel, how the line calls it, is it recorded, which job it is of. played: a video that was played to its end only
        self.reel, self.kind, self.was_rec, self.plays_job, self.played = None, None, False, None, None
        self.about, self.active, self.said = None, False, ('', 0.0)
        self.now, self.trouble, self.held, self.fixed = None, '', '', None
        self.build()
        self.setVisible(self.view != 'off')

    # ------------------------------------------------------------------ the line
    def build(self):
        self.setObjectName('helper')
        h = QHBoxLayout(self)
        h.setContentsMargins(8, 3, 4, 3)
        h.setSpacing(8)
        self.job_box = QComboBox()
        for k, t in steps.JOBS.items():
            self.job_box.addItem(t, k)
        self.job_box.setToolTip('What you want to make. The line beside it says what to do next for it.')
        self.job_box.setPlaceholderText('Helper')
        self.job_box.setCurrentIndex(self.job_box.findData(self.job))
        self.job_box.setProperty('no_wheel', True)
        self.job_box.installEventFilter(self.w)
        self.job_box.activated.connect(lambda *_: self.set_job(self.job_box.currentData()))
        self.count = QLabel('')
        self.text = QLabel('')
        self.text.setTextFormat(Qt.PlainText)
        self.text.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Preferred)      # the button stands right behind the words; see setMinimumWidth below
        self.main_btn, self.other_btn = QPushButton(''), QPushButton('')
        self.fit_btn = QPushButton('Fit window')
        self.fit_btn.setToolTip('A part of the window is off the screen: this makes the window fit it again')
        self.fit_btn.clicked.connect(self.fit)
        self.fit_btn.hide()
        self.list_btn = QPushButton('All steps \u25be')
        self.list_btn.setToolTip('All steps from the replay to the finished video, and which are done')
        self.list_btn.clicked.connect(self.open_list)
        self.close_btn = QPushButton('\u00d7')
        self.close_btn.setToolTip('Closes this line. The button "Helper" at the top right brings it back')
        self.close_btn.clicked.connect(lambda: self.set_view('off'))
        for b in (self.main_btn, self.other_btn):
            b.pressed.connect(lambda b=b: setattr(self, 'held', b.property('act')))       # what it said when it was pressed
            b.clicked.connect(lambda *_: self.do(self.held))
            b.hide()
        self.job_box.setParent(self)              # never seen: the two buttons at the top (app/stepbar.py) are this choice. studioctl sets it by its name
        self.job_box.hide()
        h.addWidget(self.count)
        self.text.setMinimumWidth(80)             # a long text is cut off, it does not widen the window
        for x in (self.text, self.main_btn, self.other_btn):
            h.addWidget(x)
        h.addStretch(1)
        for x in (self.fit_btn, self.list_btn, self.close_btn):
            h.addWidget(x)
        self.list_btn.hide()                      # the list is under "More"
        for x in (self.job_box, self.main_btn, self.other_btn, self.fit_btn, self.list_btn, self.close_btn):
            x.setFocusPolicy(Qt.TabFocus)                      # not by a click: Space is for the play button
        self.close_btn.setFixedWidth(30)
        self.pop = QFrame(self, Qt.Popup)                      # over the window: in it, it would push the play buttons off the screen
        self.pop.setObjectName('steps')
        self.pop.setStyleSheet('#steps { background:#20242c; border:1px solid #2f6f86; }')
        self.pop_lay = QVBoxLayout(self.pop)
        self.pop_body = None

    def show_step(self, s, f):
        """Draws the line, only when something is different."""
        s, n, front = self.words(s, f), steps.GROUP.get(s.key), self.at(f)
        now = s, '%s: %d %s' % ('Now' if n == front else 'Next', n, steps.names(f.job)[n - 1]) if n else '', bool(f.playing)
        if now == self.now:
            return
        self.now = now
        shade = SHADES['ready' if s.key == 'record' and s.state == 'do' else s.state]
        self.setStyleSheet('#helper { background:%s; border-radius:6px; } #helper QLabel { background:transparent; } #helper QPushButton { padding:4px 12px; }' % shade[0])
        self.count.setText(now[1])
        self.count.setVisible(bool(now[1]))
        self.count.setStyleSheet('color:%s; font-weight:600;' % shade[1])
        self.text.setText(s.text)
        self.text.setToolTip(s.text + ('\n' + RF2_TIP if s.key == 'rf2' else ''))
        self.job_box.setEnabled(not f.playing)
        for b, t, act in ((self.main_btn, s.button, s.action), (self.other_btn, s.other, s.other_action)):
            self.set_button(b, t, act)

    def at(self, f):
        """The step that the page in front belongs to. The map of a new track is a part of step 1 while Studio asks about it."""
        return 1 if f.map_ask and f.front == 'Corners' and f.job == 'race' else stepbar.step_of(self.w, f.front, f.job)

    def words(self, s, f, line=True):
        """The step with a button that says where it leads: "Go to 3 Overlay" for another of the four steps, else "Open Corners". line: not for a
        list of steps; there a step without a button stays so."""
        at, k, name = self.at(f), *(s.action or '').partition(':')[::2]
        go = lambda n: 'Go to %d %s' % (n, steps.names(f.job)[n - 1])
        if s.button == 'Show me' and k == 'tab':
            n = stepbar.step_of(self.w, name, f.job)
            return s._replace(button=go(n) if n and n != at else 'Open ' + stepbar.label(name))
        n = steps.GROUP.get(s.key)
        if line and n and n != at and not s.button and s.state == 'do' and not (f.job == 'laps' and not f.laps_there):
            return s._replace(button=go(n), action='step:%d' % n)
        return s

    def set_button(self, b, text, act):
        b.setText(text)
        b.setVisible(bool(text))
        b.setToolTip(self.tip(act))
        b.setProperty('act', act)
        was = b.property('last')                               # also when it was hidden in between, while OBS was asked
        if text and act != was:
            b.setProperty('last', act)
            if was:
                n = (b.property('n') or 0) + 1
                b.setProperty('n', n)
                b.setEnabled(False)
                QTimer.singleShot(int(DEAD * 1000), b, lambda: b.property('n') == n and b.setEnabled(True))

    @staticmethod
    def tip(act):
        k, _, v = (act or '').partition(':')
        return TIPS.get(k) or {'tab': 'Opens the page %s' % stepbar.label(v), 'step': 'Opens the page of step %s' % v, 'skip': 'Leaves this step out for this replay', 'job': 'The helper then shows the way to that video'}.get(k, 'Does the step that the line names')

    def fit(self):
        self.w.fit()
        if self.w.off_screen():
            self.fit_btn.setText('Screen too small')   # here, not in the play bar: that is what cannot be seen
            self.fit_btn.setToolTip('Studio needs a larger screen. A smaller scaling in the display settings of Windows helps.')

    def open_list(self):
        """All steps, under step 4. Any click beside it closes it."""
        f = self.facts()
        if self.pop_body:
            self.pop_body.hide()
            self.pop_body.deleteLater()
        self.pop_body = QFrame()
        self.pop_lay.addWidget(self.pop_body)
        g = QGridLayout(self.pop_body)
        self.rows(g, steps.steps(f) or [steps.headline(f)], f)
        self.pop.adjustSize()
        b = self.w.step_btns[4]                                # not under this line: it can be closed
        at = b.mapToGlobal(QPoint(b.width() - self.pop.width(), b.height()))
        self.pop.move(max(at.x(), self.w.mapToGlobal(QPoint(0, 0)).x()), at.y())
        self.pop.show()

    def rows(self, g, its, f, wide=420):
        """These steps as lines of a grid, with their buttons: for the list and for the page Record."""
        g.setHorizontalSpacing(12)
        g.setColumnStretch(2, 1)
        for row, s in enumerate(self.words(s, f, False) for s in its):
            col = SHADES.get(s.state, SHADES['wait'])[1]
            for c, t in enumerate((MARK.get(s.state, ''), s.title, s.text)):
                x = QLabel(t)
                x.setTextFormat(Qt.PlainText)
                x.setStyleSheet('color:%s; font-weight:600;' % col if c < 2 else '')
                x.setWordWrap(c == 2)
                x.setMinimumWidth(wide if c == 2 else 0)
                g.addWidget(x, row, c)
            buttons = [(s.button, s.action), (s.other, s.other_action)]
            if s.key == 'clips' and f.job == 'race' and f.race and not f.reading:
                buttons = WAYS
            line = QHBoxLayout()
            line.setSpacing(6)
            for t, act in buttons:
                if t:
                    b = QPushButton(t)
                    b.setToolTip(self.tip(act))
                    b.setProperty('act', act)
                    b.setFocusPolicy(Qt.TabFocus)
                    b.clicked.connect(lambda *_, act=act: (self.pop.hide(), self.do(act)))
                    line.addWidget(b)
            line.addStretch(1)
            g.addLayout(line, row, 3)

    def set_job(self, job):
        """Which video: also what Play plays, which overlay is shown (Shown.follow) and which pages there are. Not while something plays."""
        w = self.w
        if self.playing() or w.busy():           # busy: it began since the last tick
            self.job_box.setCurrentIndex(self.job_box.findData(self.job))
            return
        self.job, self.now = job, None
        was, _ = w.director, stepbar.set_director(w, False)
        w.pick_what('laps' if job == 'laps' else 'video')
        self.job_box.setCurrentIndex(self.job_box.findData(job))
        self.forget()
        self.save(helper_job=job)
        stepbar.go_step(w, 1 if not w.race else w.step_at if self.ticks()[job] and not was else 2)
        stepbar.show_pages(w)
        self.tick()

    def set_view(self, view):
        """'line' or 'off'. Only the user's own clicks come here."""
        self.view, self.now = view, None
        self.pop.hide()
        self.setVisible(view != 'off')
        self.w.helper_btn.setVisible(view == 'off')
        self.save(helper_view=view)
        self.tick()

    def says(self):
        """For studioctl.py state: what the line shows, None when it is closed."""
        if self.view == 'off' or not self.now:
            return None
        s, count, _ = self.now
        return dict(job=self.job, step=count, text=s.text, button=s.button, other=s.other)

    @staticmethod
    def plays(x):
        """Does this button start something in rF2 (app/remote.py asks)."""
        return (x.property('act') or '').startswith('record:')

    @staticmethod
    def changes(x):
        """Does this button change something in OBS."""
        return x.property('act') == 'fix'

    # ------------------------------------------------------------------ the clock
    def tick(self):
        """Four times a second, and after each click here. A mistake in here is said once and never stops the window's clock."""
        try:
            self.look()
        except Exception as e:
            if str(e) != self.trouble:
                self.trouble = str(e)
                self.w.say('helper: %s: %s' % (type(e).__name__, e))

    def look(self):
        w = self.w
        self.watch()                             # also when it is closed: whether it was recorded is known only from the start on
        if self.race is not w.race:              # these two also: which ticks came from the file is seen only now
            self.race, self.skipped, self.kept, self.seen, self.needed, self.first = w.race, set(), set(), set(), False, None
            if w.race:
                self.first = self.ticks()
        if self.first is not None and self.ticks() != self.first:
            self.first = None
        line = self.view != 'off'
        if w.hot_tab.head.isHidden() != line:    # its two lines say the same: that height is given back
            w.hot_tab.head.setHidden(line)
        if w.tabs.tabText(w.tabs.currentIndex()) == w.overlay_page():
            self.seen.add(w.overlay_page())
        about = id(w.race), self.job, self.ticks().get(self.job)
        if about != self.about:                  # another replay, job or choice of clips: how the last video ended is of before
            if self.about is not None and not w.busy():
                self.forget()
            self.about = about
        back = w.isActiveWindow()
        if back and not self.active and self.obs_at and time.monotonic() - self.obs_at > OLD:
            self.obs_at = None                   # the user was in OBS perhaps: ask again, and show the old answer till then
        self.active = back
        if w.race and w.tabs.currentWidget() is w.rec_tab:
            w.video_info()                       # before the facts: the page and the steps then say the same number from the first moment
        f = self.facts()
        # no job is chosen: the steps and the page Record go by what Play is on
        g = f if f.job else self.facts('laps' if w.what_box.currentData() == 'laps' else 'race')
        if (f.job or w.tabs.currentWidget() is w.rec_tab) and g.clips and not f.playing and not self.pending and f.server and not self.asking and (
                self.obs_at is None or self.obs and self.obs['recording'] and time.monotonic() - self.obs_at > AGAIN):
            self.ask_obs()
        # The graphs are read only when somebody looks at them. For hot laps they are the point of the video
        if f.job == 'laps' and f.clips and not self.needed and not f.playing and 'graph' not in self.skipped and w.tele.T:
            self.needed = True
            w.tele.T.need()
        w.show_map_bar(f)
        stepbar.draw(w, f, g)                       # these are there also when the line is closed
        if w.tabs.currentWidget() is w.rec_tab:
            w.rec_tab.draw(g)
        if not line:
            return
        self.show_step(steps.headline(f), f)
        off = w.off_screen()
        self.fit_btn.setVisible(off)
        if not off:
            self.fit_btn.setText('Fit window')

    def ticks(self):
        """What is ticked now, for each job."""
        w = self.w
        return dict(race=frozenset(w.picks()) if w.race else frozenset(), laps=frozenset(w.hot_tab.ticks))

    def forget(self):
        self.played = self.w.rec.last = None

    def watch(self):
        """Sees a video begin and end. One that was only played says so at its end."""
        w, r = self.w, self.w.reel
        if r is self.reel:
            return
        if self.reel is not None and r is None and self.kind == 'plain' and not self.was_rec and w.rec.finished:
            self.played = dict(kind='played', job=self.plays_job)
        self.reel = r
        if r is None:
            self.obs_at = None                   # after a video OBS is looked at again
            return
        self.was_rec, self.played, self.plays_job = w.rec.reel is r, None, 'laps' if r.get('mode') == 'laps' else 'race'
        if not self.was_rec:
            w.rec.finished, w.rec.last = False, None         # it was still that of the last recording; only a recorded video reads it
        self.kind = ('plain' if r.get('mode') == 'picked' or r.get('mode') == 'laps' and len(r['clips']) == len(w.hot_tab.ticks)
                     else 'test' if r.get('mode') == 'laps' else 'list')

    def playing(self):
        w, rec = self.w, self.w.rec
        if self.pending or rec.asking:
            return 'asking'
        if rec.reel is not None:
            return ('unsure' if rec.missed else 'rec') if rec.on else 'starting' if w.loop_hold == float('inf') else 'lost'
        if w.reel is not None:
            return self.kind
        if w.loop or w.cueing is not None:
            return 'test'
        return 'saving' if rec.held() else None

    def note(self):
        """What the play bar said went wrong, for its first seconds."""
        text, till = self.w.note
        now = time.monotonic()
        if not text or now >= till or self.w.note_kind != 'no':
            return ''
        if self.said[0] != (text, till):
            self.said = (text, till), now
        return text if now - self.said[1] < NOTE else ''

    def shown(self):
        """The switch at the bottom: which overlay, where, and does rF2 draw it now. As steps.judge wants it."""
        o = self.w.overlay
        if not o.srv:
            return {}
        seen = o.game.seen() if o.srv.where == 'game' else None
        return dict(where=o.srv.where, page=o.srv.page_on, drawn=bool(seen and seen[2]))

    def judge(self, look):
        return steps.judge(look, kept=self.kept | self.always, **self.shown())

    def facts(self, job=None):
        """All that core/steps.py has to know, from memory: nothing here may be slow or change anything."""
        w, hot, tele = self.w, self.w.hot_tab, self.w.tele
        job = job or self.job
        d = dict(job=job, front=w.tabs.tabText(w.tabs.currentIndex()), reading=not w.load_bar.isHidden(), playing=self.playing(),
                 director=w.director, incidents=w.inc_tab.stands(), last=self.played or w.rec.last, note=self.note(), skipped=frozenset(self.skipped), kept=frozenset(self.kept | self.always),
                 obs=self.obs, obs_why=self.obs_why, server=bool(w.overlay.srv), **self.shown())
        if w.reel:
            d['clip'], d['plays'] = (w.reel['i'] + 1, len(w.reel['clips'])), 'laps' if w.reel.get('mode') == 'laps' else 'race'
        if w.race:
            d.update(race=os.path.splitext(os.path.basename(w.race['path']))[0], map_ask=not w.map_check.isHidden(), seen=w.overlay_page() in self.seen,
                     rf2=rf2.state(w.race['length']), rf2_wait=rf2.wait() or '',
                     old=bool(self.first and self.first.get(job)))
            if job == 'laps':
                d['clips'], d['secs'] = len(hot.video()[0]), hot.video()[1]
                d.update(order=hot.by.currentText(), laps_there=bool(hot.laps), laps_timed=any(x.time for x in hot.laps), **self.compared())
            else:
                v = w._video                     # as the play button counts (Main.transport)
                d['clips'] = v[0] if v else len(set(w.picks()) - set(w.hidden()))
                d['secs'], d['parts'] = (v[2], len(v[1])) if v else (None, None)
                d['script_waits'] = w.script_tab.cuts is not None and w.script_tab.text.toPlainText() != w.script_tab.used
        if tele.srv:
            on = [e for e in tele.layout_d['elements'].values() if e.get('on') and e['type'] in PAIRS]
            d.update(shown=sum(bool(e.get('on')) for e in tele.layout_d['elements'].values()), graphs=len(on), hot_graphs=sum(tele.ref_now(e) == 'hot' for e in on))
            lines = [e.get('on') for e in tele.layout_d['elements'].values() if e['type'] == 'lines']
            d['lines'] = 'on' if any(lines) else 'no' if self.no_lines else 'off'
            if tele.T:
                d.update(tele=tele.T.state(), tele_why=tele.T.note)
        return steps.Facts(**d)

    def compared(self):
        """The lap to compare with, as facts."""
        tab, T = self.w.hot_tab, self.w.tele.T
        if not tab.hot:
            return {}
        if tab.hot_says:
            return dict(hot='load', hot_name='a lap that is being read') if tab.hot_says.endswith('\u2026') else dict(hot='gone', hot_why=tab.hot_says)
        x = tab.guest or tab.at(tab.hot['car'], tab.hot['t0'])
        st = T.hot() if T else None
        if x is None or st and st['state'] == 'gone':
            return dict(hot='gone', hot_why=st['why'] if st else 'it is not in this replay')
        return dict(hot='load' if st and st['state'] == 'load' else 'ok', hot_name='%s, lap %s%s' % (x.driver, x.lap, ', ' + script_time(x.time) if x.time else ''))

    # ------------------------------------------------------------------ what the buttons do
    def go(self, name):
        for i in range(self.w.tabs.count()):
            if self.w.tabs.tabText(i) == name:
                return self.w.tabs.setCurrentIndex(i)

    def do(self, act):
        w = self.w
        k, _, v = (act or '').partition(':')
        if k == 'tab':
            self.go(v)
        elif k == 'step':
            stepbar.go_step(w, int(v))
        elif k == 'job':
            self.set_job(v)
        elif act == 'skip:script':
            w.script_tab.used = w.script_tab.text.toPlainText()
        elif act == 'skip:lines':
            self.set_lines(False)
        elif k == 'skip':
            self.skipped.add(v)
        elif k == 'keep' and self.obs:
            self.kept.add(steps.picture(self.obs, self.shown().get('where', 'obs')))
        elif k == 'pick':
            w.auto_pick()
        elif k == 'best':
            self.go('Hot laps')
            w.hot_tab.quick('best')
        elif k == 'fastest':
            w.hot_tab.choose(min((x for x in w.hot_tab.laps if x.time), key=lambda x: x.time, default=None))
        elif k == 'use_hot':
            w.tele.use_hot()
        elif k == 'copy_name' and w.race:
            QApplication.clipboard().setText(os.path.splitext(os.path.basename(w.race['path']))[0])
            w.tell('The name of the replay is copied', kind='good')
        elif k == 'copy_url':
            w.overlay.copy_url()
        elif k == 'where':
            w.overlay.set_shown(where=v)
            w.shown.refresh()
        elif k == 'lines':
            self.set_lines(True)
            w.tele.add_lines()
            self.go('Telemetry')
        elif k == 'ask_obs':
            self.obs, self.obs_why = None, ''
            self.ask_obs()
        elif k == 'fix' and not self.pending and not w.rec.active():
            self.put_right(lambda look, why: w.tell(why or 'Changed in OBS', kind='no' if why else 'good'))
        elif k == 'record':
            self.record(v)
        elif k == 'stop':
            w.stop_loop()
        elif k == 'folder' and (w.rec.last or {}).get('path'):
            subprocess.Popen('explorer /select,"%s"' % w.rec.last['path'])
        elif k == 'clear':
            self.forget()
        self.tick()

    # ------------------------------------------------------------------ OBS
    def ask_obs(self):
        """Asks OBS what it would record, in a thread. An answer that comes after another question is dropped."""
        self.obs_n += 1
        n, port, self.asking, self.obs_at = self.obs_n, self.w.overlay.srv and self.w.overlay.srv.port, True, time.monotonic()
        if not port:
            self.asking = False
            return

        def then(look, why):
            if n == self.obs_n:
                self.took(look, why)
                self.tick()
        self.w.rec.ask(lambda: obs_look(port), then)

    def took(self, look, why):
        """The latest answer of OBS."""
        self.obs_n += 1                          # one that is still on its way is older
        self.obs, self.obs_why, self.obs_at, self.asking = look, why or '', time.monotonic(), False

    def set_lines(self, on):
        """The answer to "Show the driving lines too?", kept also for the next replays."""
        self.no_lines = not on
        self.save(helper_no_lines=not on)

    def put_right(self, then):
        """Makes it one overlay in OBS (obs.show), then then(what OBS shows now, None) or then(None, why not)."""
        port = self.w.overlay.srv.port
        self.pending = True

        def done(look, why):
            self.pending = False
            if not look:
                self.obs, self.obs_at = None, None         # it may be half done: asked again
            else:
                self.took(look, None)
                self.w.say('OBS: one source with the overlay is switched on now')
            then(look, why)
            self.w.show_transport()
            self.tick()
        self.w.rec.ask(lambda: obs_show(port), done)

    def record(self, job=None):
        """Play and record. job: from the line's own button, which takes that video from its start; None: from the play bar or the Hot laps tab,
        as "Play:" and "From:" are set there. First OBS is looked at. When it answers nothing, the recorder says why, as it always did."""
        w = self.w
        if self.pending or w.rec.held():
            return
        self.forget()                            # how the one before ended: else "Recorded" would stay there when this one cannot begin
        if job:
            if w.busy():
                w.stop_loop()
            w.pick_what('laps' if job == 'laps' else 'video')
            w.pick_from('start')
            why = w.transport()['why']
            if why:                              # for the line too, not only beside the play button
                return w.tell('Not recorded: %s.' % why, 20)
        race, what = w.race, w.what_box.currentData()
        if w.busy() or w.transport()['why'] or what not in recording.WHAT or not w.overlay.srv:
            return w.rec.go()
        w.show_transport()                       # from here on the overlay holds still; Recorder.go sets the one of this video
        port = w.overlay.srv.port
        same = lambda: w.race is race and w.what_box.currentData() == what and not w.busy() and not w.rec.active()

        def start():
            """The last look before it begins: a second has gone by, or a question was open."""
            if not same():
                return w.tell('Not recorded: something else was chosen meanwhile.', 20)
            w.rec.go()

        def fixed(look, why):
            code, text = self.judge(look) if look else ('ok', '')
            if why or code != 'ok':
                return w.tell('Not recorded: %s' % (why or text), 20)
            start()

        def answer(look, why):
            self.pending = False
            self.took(look, why)
            code, text = self.judge(look) if look else ('unknown', '')
            if code in ('ok', 'unknown', 'busy') or not same():
                return start()
            shows = steps.picture(look, self.shown()['where'])
            names = ((['Fix and record'] if code in ('wrong', 'twice') else []) + ['Record as it is']
                     + ([] if shows in ('obs 0', 'off', 'game') else ['Always like this']))        # a video without any overlay is asked about each time
            self.pending = True                  # a question is open: the other record buttons stay grey
            try:
                i = script_tab.choice(w, 'Play and record', text, *names)
            finally:
                self.pending = False
            if i < 0:
                return w.tell('Not recorded.')
            if names[i] == 'Fix and record':
                return self.put_right(fixed) if same() else start()
            if names[i] == 'Always like this':
                self.always.add(shows)
                self.save(helper_pictures=sorted(self.always))
            self.kept.add(shows)
            start()
        self.pending = True
        w.tell('Looking at OBS \u2026')

        def got(look, why):
            answer(look, why)
            w.show_transport()
            self.tick()
        w.rec.ask(lambda: obs_look(port), got)


def script_time(s):
    """Seconds as 1:23.456."""
    ms = round(s * 1000)
    return '%d:%02d.%03d' % (ms // 60000, ms // 1000 % 60, ms % 1000)
