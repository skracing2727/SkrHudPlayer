"""rF2 replay control for Studio, and the read-back that proves it.

Sends:  PUT /rest/watch/replayCommand/VCRCOMMAND_STOP   (pause; _PLAY = play)
        PUT /rest/watch/replayTime/<s>                  (seek)
        PUT /rest/watch/focus/<slot>                    (camera car)
        PUT /rest/watch/focus/<type>/GROUP<n>/<advance> (camera)
Reads:  ws /websocket/replaymetrics (rf2clock._Metrics): currentReplayPos,
        replayLength, replayStartET, replayDriver -- rF2's own replay clock, no admin.
        GET /rest/watch/focus and /rest/watch/activeCamera (one number each):
        the car and the kind of camera on screen. Both are live in a replay.

Times are seconds of the session clock (ET), the same clock as the times in the
.Vcr; 0:00 in Studio's lists is the green light, later than ET 0. rF2's clock (what it SAYS) counts
from the beginning of its replay, and that is not ET 0 when the session was joined late (87 of 190 replays,
31 Dec 2026: nearly all practice and qualifying). It says where its replay begins, replayStartET:
status() adds that, and nobody else has to know. A jump (what rF2 is TOLD) is in ET: tried
in rF2 on 31 Dec 2026, a replay that begins at 4146.0: replayTime/5184.60 went to 5184.6. A slot is rF2's number of a car, the same as the car's number in the .Vcr.

Threads: the commands block until rF2 answers and Studio sends them on the window's
own thread (app/main.py _send), so they go out one at a time and in order, and the
window waits when rF2 is slow. status(), wait() and camera_now() do not ask rF2 and may
be called from any thread. The answer 204 only says that rF2 took the command; whether
it did it is seen in status().

Safety (rules from the old project):
  * play, pause, seek, focus, view and camera send WITHOUT any check. Only cue()
    checks by itself. Whoever calls the others asks matches() or why() first: is
    replaymetrics live, and do its begin and end fit the open replay within 1 s?
    So nothing goes out before a session is loaded or into the wrong replay. A
    command before a session is loaded crashed rF2 (30 Nov 2026);
  * never DELETE /rest/watch/replay/...: it deletes the replay file;
  * after a replay load wait ~30 s before seeking (a 6 h jump 25 s after a
    load likely crashed rF2): wait() says how long still. It only holds back
    the START of something (cue, the play button); what plays is never stopped by it.
"""
import math
import sys
import os
import socket
import threading
import time
import urllib.request

import rf2clock

BASE = 'http://127.0.0.1:5397/rest/watch/'      # rF2's own web server
_begin = None        # ET at which the replay open in Studio begins, see opened(). None = not known: then only the end is compared
_m = None            # the one reader of rF2's replay clock, made by metrics()


def metrics():
    """The reader of rF2's replay clock (rf2clock._Metrics), started at the first call.
    It keeps trying to connect by itself for as long as Studio runs."""
    global _m
    if _m is None:
        _m = rf2clock._Metrics()
        _m.start()
    return _m


def opened(begin):
    """Studio has opened a replay that begins at this ET (s)."""
    global _begin
    _begin = begin


def _start(b):
    """The ET at which rF2's replay begins, from its last message. 0 when it does not say."""
    v = b.get('replayStartET')
    return float(v) if isinstance(v, (int, float)) and math.isfinite(v) and v > 0 else 0.0


def fits(s, length):
    """Is what rF2 plays (s: a status()) the replay open in Studio? length: its race['length'], the ET of its end.
    Begin and end are the only signs used: they come with the clock, and a copied or renamed file keeps them. The end alone
    is not enough: a practice ends at the same second whenever one joined it (3662.7 s in many of the user's)."""
    return bool(s.get('live') and s.get('length') and abs(s['length'] - length) < 1.0 and (_begin is None or abs(s.get('start', 0.0) - _begin) < 1.0))


def status():
    """dict(live, pos, length, start, driver, lap, rate, age) from replaymetrics; only
    dict(live=False) when there is no connection or no message yet.
    live: the last message is less than 3 s old. rF2 also sends while the replay is paused, but
    nothing before a replay is on screen.
    pos: ET in s, carried forward since the last message. length: the ET at which rF2's replay ENDS (as race['length']);
    start: the ET at which it begins. So it is length - start long.
    driver: the name of who drives the car on camera at that moment. lap: that car's lap.
    rate: how fast the replay runs, 1.0 = normal, 0 = paused, below 0 = backwards. It is measured
    between two messages, so it is about 1, hardly ever exactly 1, and is 0 for one message after a jump.
    age: s since the last message."""
    m = metrics()
    b = m.body or {}
    if not m.last:
        return dict(live=False)
    age = time.monotonic() - m.last[0]
    pos, long, start = m.pos(), b.get('replayLength'), _start(b)
    return dict(live=age < 3.0, pos=None if pos is None else pos + start, length=long and long + start, start=start,
                driver=b.get('replayDriver'), lap=b.get('lapNumber'),
                rate=m.rate, age=age)


# The camera watcher: v = the last answer, at = when it came, want = when somebody last asked,
# run = its thread runs. All times are time.monotonic().
_cam = dict(v=None, at=0.0, want=0.0, run=False)


def _watch_camera():
    """The watcher's thread: asks rF2 about 6 times a second, ends 3 s after the last camera_now()."""
    while time.monotonic() - _cam['want'] < 3:
        v = _active()
        if v is not None:
            _cam.update(v=v, at=time.monotonic())
        time.sleep(0.15)
    _cam['run'] = False


def camera_now():
    """The camera rF2 shows right now, whoever chose it: GET activeCamera,
    0 on board, 1 cockpit, 2 nose, 3 swingman, 4 trackside, 5 spectator.
    None = not known. Only asked while somebody calls this.
    Returns at once with the last answer (at most 1.5 s old); the asking of rF2 is done in a thread.
    The overlay's server calls this each time it works out what a page shows. An on-board camera of the car's
    own (SCV_ONBOARD000) answers 6."""
    _cam['want'] = time.monotonic()
    if not _cam['run']:
        _cam['run'] = True
        threading.Thread(target=_watch_camera, daemon=True).start()
    return _cam['v'] if time.monotonic() - _cam['at'] < 1.5 else None


# work/rf2_commands.log beside the exe (from source: in the Studio folder). It is only ever added to.
LOG = os.path.join((os.path.dirname(sys.executable) if getattr(sys, 'frozen', False) else os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), 'work', 'rf2_commands.log')


def _put(path):
    """Send one command: PUT /rest/watch/<path>. Returns the HTTP status (rF2: 204). Raises
    urllib.error.HTTPError when rF2 refuses it, another OSError when it does not answer in 4 s.

    There is deliberately no check here that rF2 has the right replay: its clock can be silent
    during a long jump, and a check would then refuse the second pause of cue() or the camera
    and PLAY right after a jump, and leave rF2 playing. The check is made where something starts."""
    # Every command, written and flushed BEFORE it is sent: after an rF2
    # crash the last line is the command it died on (as the old player did).
    try:
        os.makedirs(os.path.dirname(LOG), exist_ok=True)
        with open(LOG, 'a') as f:
            s = status() if _m else {}
            f.write('%s PUT %s   (rF2 at %s, %s)\n' % (time.strftime('%Y-%m-%d %H:%M:%S'), path,
                                                      s.get('pos'), s.get('driver')))
    except Exception:
        pass                         # a log that cannot be written never stops a command
    req = urllib.request.Request(BASE + path, method='PUT')   # no body: rF2 answers 415 to a form content type
    with urllib.request.urlopen(req, timeout=4) as r:
        return r.status


def matches(length):
    """Has rF2 the replay loaded that is open in Studio (length: its race['length'], s)? See fits()."""
    return fits(status(), length)


_up = dict(v=None, at=0.0, run=False)      # the look for rFactor2.exe: v = the last answer, at = when, run = a look is under way


def _probe():
    """Is the program rFactor2.exe there, by Windows' list of programs: rF2 itself is not touched."""
    try:
        import psutil
    except ImportError:
        psutil = None
    try:
        if psutil:
            v = any((p.info.get('name') or '').lower() == 'rfactor2.exe' for p in psutil.process_iter(['name']))
        else:                        # only without that list: its port, opened and closed again
            try:
                socket.create_connection(('127.0.0.1', 5397), timeout=0.5).close()
                v = True
            except OSError:
                v = False
    except Exception:
        v = None                     # not known
    _up.update(v=v, at=time.monotonic(), run=False)


def running():
    """Is rF2 there at all (the program runs): True, False, or None = not known yet.
    Looked up in the background, every 2 s at most, and only while somebody asks. Nothing is
    sent to rF2."""
    if not _up['run'] and time.monotonic() - _up['at'] > 2.0:
        _up['run'] = True
        threading.Thread(target=_probe, daemon=True).start()
    return _up['v']


def state(length):
    """What stands between Studio and playing its replay in rF2 (length: of that replay, s):
      'off'      the program is not running;  'unknown': that is not known yet
      'silent'   it runs and sends no clock. rF2 does so in its menus, while somebody drives, and with a replay LOADED but not in its
                 full view: on 30 Dec 2026 Studio said "no replay is loaded in rF2" there, which was not true, and the user was stuck
      'empty'    a clock without a replay
      'other'    another replay;  'wait': this one, loaded less than LOADED s ago;  'ok'"""
    s = status()
    if not s.get('live'):
        up = running()
        return 'silent' if up else 'off' if up is False else 'unknown'
    if not s.get('length'):
        return 'empty'
    return 'other' if not matches(length) else 'wait' if wait() else 'ok'


WHY = dict(off='rF2 is not running', unknown='rF2 is not playing a replay', empty='no replay is loaded in rF2', other='rF2 has another replay loaded',
           silent='rF2 shows no replay yet: load it there and click its full-screen button')


def why(length):
    """Why no command may be sent now, in plain words for the user; None = rF2 plays this replay."""
    return WHY.get(state(length))


# s after a replay was loaded before rF2 is asked to jump. On 12 Dec 2026 rF2 ended 7 s after a jump of 6 hours
# sent 25 s after a load (the likely cause, not proved). 30 is just above that; no shorter time was tested.
LOADED = 30.0


def left():
    """Whole seconds that rF2 still needs after loading its replay, 0 = none."""
    at = getattr(metrics(), 'loaded', None)
    return max(0, math.ceil(LOADED - (time.monotonic() - at))) if at is not None else 0


def wait():
    """Why nothing may be STARTED yet, in plain words: rF2 has just loaded its replay. None = go on.
    When a load is seen, and when not: rf2clock._Metrics._message. A replay that was loaded before
    Studio began to listen gives no wait.
    Not for a check on something that plays already: that is why()."""
    return 'rF2 has just loaded this replay: wait %d s' % left() if left() else None


def cue(t, slot, length):
    """Pause, seek to t, focus slot. Returns a reason string if refused, or if
    rF2 did not answer.
    t: ET in s. slot: the car, None = leave the camera where it is. length: of the replay open in
    Studio. None as answer means that rF2 took the commands, not that it is there yet: the caller
    looks at status() 1.5 s later (app/main.py _verify)."""
    no = why(length) or wait()
    if no:
        return no
    try:
        # Pause first: with the pause only after the jump the replay ran on for 0.6 s in between.
        _put('replayCommand/VCRCOMMAND_STOP')
        _put('replayTime/%.2f' % max(0.0, t))
        if slot is not None:
            focus(slot)
        # A seek restarts playback (seen 12 Dec 2026: 766 -> 768 s in 2 s after
        # STOP + seek), so pause again after it.
        time.sleep(0.3)
        _put('replayCommand/VCRCOMMAND_STOP')
    except OSError:                  # also when rF2 answers with an error (HTTPError is an OSError). rF2 may be left playing
        return 'rF2 did not answer'
    return None


def play():
    """Play at normal speed. At the end of a replay rF2 takes the command, but its clock stands still."""
    return _put('replayCommand/VCRCOMMAND_PLAY')


def pause():
    """rF2's STOP is a pause: the replay stays loaded and stands still."""
    return _put('replayCommand/VCRCOMMAND_STOP')


def seek(t):
    """Jump to ET t (s) without pausing (a seek keeps or restarts playback). The answer comes before
    rF2 is there: its clock follows after 0.9 s on average, 2.7 s at worst (18 jumps, 5 Dec 2026).
    A time past the end lands at the end."""
    return _put('replayTime/%.2f' % max(0.0, t))


# The camera types camera() lets through. rF2 also knows SCV_TV_COCKPIT, which in a replay shows the same as SCV_COCKPIT. SCV_ONBOARD001
# and higher do not exist (404): all cameras a car brings along sit behind SCV_ONBOARD000.
CAMERAS = ('SCV_COCKPIT', 'SCV_NOSECAM', 'SCV_SWINGMAN', 'SCV_TRACKSIDE', 'SCV_SPECTATOR',
           'SCV_ONBOARD000')

# Every view rF2 can be asked for, as the old player's director named them:
# rF2 has no name per on-car view, only a TYPE and "advance" to step to the
# next view of it (what rF2's own control panel does). A view = the type
# selected plainly, then stepped n times. Trackside: the TV camera group.
# name: (type, group, steps). steps is 0 for all of them now, see below. The names are
# saved in cameras.json: do not rename them.
VIEWS = {'cockpit': ('SCV_COCKPIT', 1, 0), 'nose': ('SCV_NOSECAM', 1, 0),
         'swing': ('SCV_SWINGMAN', 1, 0), 'onboard': ('SCV_ONBOARD000', 1, 0)}
for _n in range(1, 5):
    VIEWS['trackside%d' % _n] = ('SCV_TRACKSIDE', _n, 0)
# Views reached with "advance" (stepping to the next camera of a type) are
# left out (user, 12 Dec 2026): stepping works, but there is no way to know
# which camera it lands on, so a highlight could not be sure of its shot.
# Only cameras selected directly, no advance, are offered.
# VIEW_NOTE is not used at the moment.
VIEW_NOTE = {'cockpit': 'driver view', 'nose': 'nose camera', 'trackside1': 'TV cameras, group 1'}


def camera(kind, group=1, advance=False):
    """rF2 camera type: PUT /rest/watch/focus/<type>/GROUP<n>/<advance>, as
    the old player's exporter sent it (Cockpit = the car's own view
    forward; Trackside = the TV cameras round the track).
    group: 1 to 4, only means something for trackside. advance: true steps to the next view of the
    type each time it is sent; SCV_COCKPIT with true is the on-board view (activeCamera 0)."""
    if kind not in CAMERAS:
        raise ValueError(kind)
    return _put('focus/%s/GROUP%d/%s' % (kind, min(4, max(1, group)), 'true' if advance else 'false'))


def focus(slot):
    """Camera to this car. Not sent if rF2 is on it already: selecting the
    same car again sets its camera up again, seen as a flicker. rF2 keeps the kind of camera
    when the car changes. When rF2 does not say which car it is on, the command is sent."""
    if _get('focus') == slot:
        return
    return _put('focus/%d' % slot)


# SCV_ONBOARD000 (6) is not in here, so view('onboard') is sent every time, also when rF2 is on it already.
INDEX = {'SCV_COCKPIT': 1, 'SCV_NOSECAM': 2, 'SCV_SWINGMAN': 3, 'SCV_TRACKSIDE': 4}      # as activeCamera counts them
_last = dict(view=None)      # the view Studio chose last: activeCamera gives the type only, not the trackside group


def _get(what):
    """The number rF2 answers to GET /rest/watch/<what>, or None: no answer within 1 s, or not a number."""
    try:
        with urllib.request.urlopen(BASE + what, timeout=1) as r:
            return int(r.read())
    except (OSError, ValueError):
        return None


def _active():
    return _get('activeCamera')


def view(name):
    """Show a named view (see VIEWS) on the car rF2 is focused on. Focus the car first.
    A trackside group changed in rF2 by hand is not noticed: the type is still the same."""
    kind, group, steps = VIEWS[name]
    # Already on it: say nothing. A car change keeps the camera (measured 12 Dec
    # 2026), and selecting the same one again sets it up twice in one cut.
    if not steps and _last['view'] == name and _active() == INDEX.get(kind, -1):
        return
    _last['view'] = name
    camera(kind, group, False)
    for _ in range(steps):
        time.sleep(0.15)             # not reached while every view has 0 steps
        camera(kind, group, True)
