"""Play and record: the video plays in rF2 while OBS records it.

go() asks OBS whether it is free, then lets the play button do its work with `armed` set: the first clip is
set up and waits there (paused) until OBS records, and only then plays. When that video ends in any way (its
last clip, Stop, another replay, another event) the recording is stopped, and rF2 is paused. Only a recording
that was started here is ever stopped. OBS is asked from a thread, so the window never waits for it."""
import os
import threading
import time

from PySide6.QtCore import QObject, QTimer, Signal

import obs
import rf2

SETTLE = 1.0       # s the first picture gets in rF2 before OBS records
LOST = 15.0        # s without rF2's replay: the video is taken as over
LOOK = 5.0         # s between two looks whether OBS still records


class Recorder(QObject):
    back = Signal(object)            # work for the window's thread

    def __init__(self, main):
        super().__init__(main)
        self.w, self.armed, self.on, self.asking, self.reel, self.n = main, False, False, False, None, 0
        self.seen = self.looked = 0.0
        self.starting, self.starter = 0, None        # the video (its n) for which OBS is asked to start, and that thread
        self.stopper = None                          # the thread that asks OBS to stop
        self.missed = self.finished = False          # a look at OBS got no answer; the video played to its end
        self.cut = None                              # why the video stopped before its end, for the user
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

    def go(self):
        w = self.w
        t = w.transport()
        if self.active() or w.busy() or t['why'] or w.what_box.currentData() not in ('video', 'list'):
            return w.show_transport()
        self.asking = True
        w.tell('Asking OBS …')

        def then(st, why):
            self.asking = False
            if not why and st['recording']:
                why = 'OBS is recording already. Stop that recording first'
            t = w.transport()
            if why or w.busy() or t['why']:
                return w.tell('Not recorded: %s' % (why or t['why'] or 'something else plays already'), 20)
            self.armed = True
            try:
                t['run']()
            finally:
                self.armed = False
            w.show_transport()
        self.ask(obs.state, then)

    def wait_for(self, reel):
        """The first clip is set up in rF2: record, then play it (called by Main.reel_start)."""
        self.armed, self.on, self.reel, self.n = False, False, reel, self.n + 1
        n, w = self.n, self.w
        self.starting, self.missed, self.finished, self.cut = n, False, False, None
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
            self.on = True
            w.say('OBS records')
            if w.reel is not reel:
                return self.watch()
            if not (w.race and rf2.matches(w.race['length'])):     # rF2 left this replay meanwhile: nothing is sent to it
                self.cut = 'rF2 does not play this replay any more'
                w.stop_loop()
                return w.tell('Stopped: rF2 does not play this replay any more. The recording is stopped too.', 60)
            w.send(rf2.play)
            w.loop_hold = time.monotonic() + 1.5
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
                if not st['recording']:
                    self.on = False                 # ended in OBS itself: not ours to stop any more
                    w.say('OBS does not record any more: stopped in OBS')
                    w.tell('OBS does not record any more: it was stopped in OBS. The video plays on.', 60)
            self.ask(obs.state, then)

    def said(self, path, why, cut=None, check=False):
        """OBS's answer to the stop. cut: why the video stopped before its end. check: a video that ended,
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
                note, kind = 'Recorded: %s' % where, 'good'
        w.tell(note, 60, kind)
        if check:
            n = w.cue_n
            QTimer.singleShot(1500, lambda: self.paused(note, n, 1))

    def paused(self, note, n, k):
        """After a recorded video rF2 should be paused (stop record = pause replay). If it still plays, pause is
        sent once more, then the user is told. Nothing is sent when something else plays now, or rF2 has another replay."""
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
        not play on. Kept short: Studio waits for this before it closes."""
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
