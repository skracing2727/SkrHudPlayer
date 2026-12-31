"""Play and record: the video plays in rF2 while OBS records it.

go() asks OBS whether it is free, then lets the play button do its work with `armed` set: the first clip is
set up and waits there (paused) until OBS records, and only then plays. When that video ends in any way (its
last clip, Stop, another replay, another event) the recording is stopped, and rF2 is paused. Only a recording
that was started here is ever stopped. OBS is asked from a thread, so the window never waits for it.

There is one Recorder, made by Main (app/main.py, _build_transport). All its methods run in the window's thread,
except the fn given to ask(). The order of things:
    go()            the button: is OBS free? then Main's play function runs with armed = True
    wait_for(reel)  called by Main.reel_start when the first clip is set up; starts OBS, then sends play to rF2
    watch()         sees that the video ended or that rF2 is gone, and stops OBS
    said()          tells the user where the file is; paused() then looks whether rF2 really stands still
OBS records the scene that is on in OBS, with OBS's own settings: nothing here changes them. Whether the right one of Studio's two overlays is
switched on there is looked at before go(), by app/helper.py (record), and changed only when the user says so."""
import os
import threading
import time

from PySide6.QtCore import QObject, QTimer, Signal

import obs
import rf2

SETTLE = 1.0       # s the first picture gets in rF2 before OBS records; shorter: the jump to the first clip may be in the video
LOST = 15.0        # s without rF2's replay: the video is taken as over. rF2's clock can be silent for seconds during a long jump:
#                    a short time here would end a good recording
WHAT = 'video', 'list', 'laps'        # what "Play:" can be on for this button: it has an end. The other choices play until they are stopped
LOOK = 5.0         # s between two looks whether OBS still records


class Recorder(QObject):
    back = Signal(object)            # work for the window's thread

    def __init__(self, main):
        super().__init__(main)
        # armed: the next video is to be recorded. on: OBS records, and we started it. asking: go() waits for OBS.
        # reel: the video being recorded (the same object as Main.reel). n: goes up when a video begins or ends, so an
        # answer of OBS that comes too late is known by its old number.
        self.w, self.armed, self.on, self.asking, self.reel, self.n = main, False, False, False, None, 0
        self.seen = self.looked = 0.0                # time.monotonic() of the last sign of rF2's replay, and of the last look at OBS
        self.starting, self.starter = 0, None        # the video (its n) for which OBS is asked to start, and that thread
        self.stopper = None                          # the thread that asks OBS to stop
        self.missed = self.finished = False          # a look at OBS got no answer; the video played to its end
        self.cut = None                              # why the video stopped before its end, for the user
        self.left = ''                               # which clips were left out of a video that went on to its end (Main.reel_done)
        self.last = None                             # how the last recording ended, for the helper: dict(kind 'recorded' 'early' 'lost' 'stuck', path, why, left)
        self.back.connect(lambda f: f())

    def ask(self, fn, then):
        """fn() in a thread; then(answer, None) or then(None, why not) in the window's thread."""
        def work():
            try:
                a = fn(), None
            except Exception as x:
                a = None, str(x) or type(x).__name__
            self.back.emit(lambda: then(*a))
        th = threading.Thread(target=work, daemon=True, name='obs')
        th.start()
        return th

    def active(self):
        """Between the click and the end of the recording."""
        return self.asking or self.armed or self.reel is not None

    def held(self):
        """active(), or OBS still ends the file of the one before. Until then no new one can begin, and the overlay stays as it is: it is in that file."""
        return self.active() or self.stopper is not None and self.stopper.is_alive()

    def go(self):
        """The button "Play and record". Does nothing while something plays already or nothing can be played."""
        w = self.w
        t = w.transport()
        if self.held() or w.busy() or t['why'] or w.what_box.currentData() not in WHAT:
            return w.show_transport()
        what = w.what_box.currentData()
        self.asking = True
        w.tell('Asking OBS …')

        def then(st, why):
            # OBS took a moment: everything is looked at again
            self.asking = False
            if not why and st['recording']:
                why = 'OBS is recording already. Stop that recording first'
            if not why and w.what_box.currentData() != what:
                why = 'something else was chosen meanwhile'      # else that one would be recorded, with the overlay of this one
            t = w.transport()
            if why or w.busy() or t['why']:
                return w.tell('Not recorded: %s' % (why or t['why'] or 'something else plays already'), 20)
            w.shown.now('laps' if what == 'laps' else 'race')        # OBS records nothing yet: the overlay of this video, before its first picture
            self.armed = True                        # Main.reel_start sees it and calls wait_for() in place of play
            try:
                t['run']()
            finally:
                self.armed = False
            w.show_transport()
        self.ask(obs.state, then)

    def wait_for(self, reel):
        """The first clip is set up in rF2: record, then play it (called by Main.reel_start).
        rF2 stands still until OBS says that it records, so nothing of the clip is lost."""
        self.armed, self.on, self.reel, self.n = False, False, reel, self.n + 1
        n, w = self.n, self.w
        self.starting, self.missed, self.finished, self.cut, self.left, self.last = n, False, False, None, '', None
        self.seen = self.looked = time.monotonic()
        w.loop_hold = float('inf')                  # the clip waits: nothing is sent to rF2 till OBS records

        def then(_, why):
            if self.starting == n:
                self.starting = 0
            if n != self.n or self.reel is not reel:         # stopped meanwhile: what began after that is not wanted
                if not why:
                    self.stopper = self.ask(obs.stop, lambda path, no: self.said(path, no, 'the video was stopped before it began'))
                return
            if why:
                self.reel = None
                w.stop_loop()
                return w.tell('Not recorded: %s' % why, 20)
            self.on = True                           # from here on this recording is ours to stop
            w.say('OBS records')
            if w.reel is not reel:
                return self.watch()
            # a play command without a session loaded can crash rF2, and up to 9 s have gone by since the jump
            if not (w.race and rf2.matches(w.race['length'])):     # rF2 left this replay meanwhile: nothing is sent to it
                self.cut = 'rF2 does not play this replay any more'
                w.stop_loop()
                return w.tell('Stopped: rF2 does not play this replay any more. The recording is stopped too.', 60)
            w.send(rf2.play)
            w.loop_hold = time.monotonic() + 1.5     # as after every play and jump in Main: rF2's clock is behind for a moment
            if w.loop:
                w.loop['wait'] = time.monotonic() + 5.0
            w.show_transport()

        def begin():
            time.sleep(SETTLE)
            if n == self.n and self.reel is reel:
                obs.start()
            else:
                raise obs.Off('stopped')
        self.starter = self.ask(begin, then)

    def watch(self):
        """Called after everything that can end a video, and four times a second."""
        if self.reel is None:
            return
        w, now = self.w, time.monotonic()
        if w.reel is not self.reel:                 # over, however it ended
            on, self.reel, self.on = self.on, None, False
            cut, self.cut = None if self.finished else self.cut or 'it was stopped before its end', None
            self.n += 1
            if on:
                self.stopper = self.ask(obs.stop, lambda path, why: self.said(path, why, cut, True))
            return
        if not self.on:
            return
        # Main keeps its video while rF2 is silent, so an rF2 that is closed or left the replay is only noticed here
        if w.race and rf2.matches(w.race['length']):
            self.seen = now
        elif now - self.seen > LOST:
            self.cut = 'rF2 does not play this replay any more'
            w.stop_loop()
            return w.tell('Stopped: rF2 does not play this replay any more. The recording is stopped too.', 60)
        if now - self.looked > LOOK:
            self.looked, n = now, self.n

            def then(st, why):
                if n != self.n or not self.on:
                    return
                if why:                             # no answer is not "stopped": it is still ours, stopped at the end
                    if not self.missed:
                        self.missed = True
                        w.say('OBS did not answer, trying again' + ('' if why.startswith('OBS did not answer') else ': ' + why))
                    return
                self.missed = False
                if not st['recording']:
                    self.on = False                 # ended in OBS itself: not ours to stop any more
                    self.last = dict(kind='lost', path='', why='', left='')
                    w.say('OBS does not record any more: stopped in OBS')
                    w.tell('OBS does not record any more: it was stopped in OBS. The video plays on.', 60)
            self.ask(obs.state, then)

    def said(self, path, why, cut=None, check=False):
        """OBS's answer to the stop. path: the file, '' = OBS gave no name, None = nothing was recording. why: it
        could not be stopped. cut: why the video stopped before its end. check: a video that ended,
        looked at again 1.5 s later: rF2 should be paused now."""
        w = self.w
        if cut:
            w.say('the recording stopped early: %s' % cut)
        early = ' (stopped early: %s)' % cut if cut else ''
        if why:
            w.say('OBS: the recording could not be stopped: ' + why)
            note, kind = 'Stop the recording in OBS yourself%s: %s' % (early, why), 'no'
        elif path is None:
            w.say('OBS was not recording any more when the video ended')
            note, kind = 'OBS was not recording any more when the video ended%s: look in OBS what it recorded' % early, 'no'
        else:
            where = os.path.normpath(path) if path else 'see the folder set in OBS'
            w.say('recorded: %s' % (path or '(OBS gave no file name)'))
            if cut:
                note, kind = 'Recording stopped early (%s): %s' % (cut, where), 'no'
            else:
                note, kind = 'Recorded%s: %s' % (self.left and ' (%s)' % self.left, where), 'good'
        self.last = dict(kind='stuck' if why else 'lost' if path is None else 'early' if cut else 'recorded', path=os.path.normpath(path) if path else '', why=why or cut or '', left=self.left)
        w.tell(note, 60, kind)
        if check:
            n = w.cue_n
            QTimer.singleShot(1500, lambda: self.paused(note, n, 1))

    def paused(self, note, n, k):
        """After a recorded video rF2 should be paused (stop record = pause replay). If it still plays, pause is
        sent once more, then the user is told. Nothing is sent when something else plays now, or rF2 has another replay.
        note: the text of said(). n: Main.cue_n at that time (another number = the user did something since). k: 1 or 2,
        which look this is. rate: rF2's play speed, 0 = paused."""
        w = self.w
        if w.busy() or w.cue_n != n or not (w.race and rf2.matches(w.race['length'])) or (rf2.status().get('rate') or 0) < 0.05:
            return
        if k == 1:
            w.say('rF2 still plays after the video: pause sent again')
            w.send(rf2.pause)
            return QTimer.singleShot(1500, lambda: self.paused(note, n, 2))
        w.say('rF2 did not pause after the video')
        w.tell('%s.  rF2 did not pause: pause it yourself.' % note.rstrip('.'), 60)

    def quit(self):
        """Studio closes: our recording does not run on (also one that is just being started), and rF2 does
        not play on. Kept short: Studio waits for this before it closes.
        Runs in Qt's aboutToQuit, in the window's thread: the answers of ask() do not come any more, so OBS is asked
        directly here. mine: a recording is running or about to."""
        mine, busy, th, last = self.on or bool(self.starting), self.active(), self.starter, self.stopper
        self.n += 1                                  # a start that is not sent yet is not sent now
        self.on, self.reel, self.asking, self.armed, self.starting = False, None, False, False, 0
        if mine:
            if th is not None:
                th.join(5.0)                         # a start on its way: stopped after it, not before
            try:
                obs.stop()
            except Exception:
                pass
        elif last is not None:
            last.join(5.0)                           # the stop at the end of the video is still on its way to OBS
        if busy and self.w.busy():
            try:
                self.w.stop_loop()                   # pauses rF2, only while it has this replay loaded
            except Exception:
                pass
