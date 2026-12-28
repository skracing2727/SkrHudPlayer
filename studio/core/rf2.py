"""rF2 replay control for the new exe, and the read-back that proves it.

Sends:  PUT /rest/watch/replayCommand/VCRCOMMAND_STOP   (pause)
        PUT /rest/watch/replayTime/<s>                  (seek)
        PUT /rest/watch/focus/<slot>                    (camera car)
Reads:  ws /websocket/replaymetrics (rf2clock._Metrics): currentReplayPos,
        replayLength, replayDriver -- rF2's own replay clock, no admin.

Safety (rules from the old project):
  * nothing is sent unless replaymetrics is live AND its replayLength
    matches the open replay file within 1 s -- so no command before a
    session is loaded and never into the wrong replay;
  * never DELETE /rest/watch/replay/...;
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

BASE = 'http://127.0.0.1:5397/rest/watch/'
_m = None


def metrics():
    global _m
    if _m is None:
        _m = rf2clock._Metrics()
        _m.start()
    return _m


def status():
    """dict(live, pos, length, driver, rate, age) from replaymetrics."""
    m = metrics()
    b = m.body or {}
    if not m.last:
        return dict(live=False)
    age = time.monotonic() - m.last[0]
    return dict(live=age < 3.0, pos=m.pos(), length=b.get('replayLength'),
                driver=b.get('replayDriver'), lap=b.get('lapNumber'),
                rate=m.rate, age=age)


_cam = dict(v=None, at=0.0, want=0.0, run=False)


def _watch_camera():
    while time.monotonic() - _cam['want'] < 3:
        v = _active()
        if v is not None:
            _cam.update(v=v, at=time.monotonic())
        time.sleep(0.15)
    _cam['run'] = False


def camera_now():
    """The camera rF2 shows right now, whoever chose it: GET activeCamera,
    0 on board, 1 cockpit, 2 nose, 3 swingman, 4 trackside, 5 spectator.
    None = not known. Only asked while somebody calls this."""
    _cam['want'] = time.monotonic()
    if not _cam['run']:
        _cam['run'] = True
        threading.Thread(target=_watch_camera, daemon=True).start()
    return _cam['v'] if time.monotonic() - _cam['at'] < 1.5 else None


LOG = os.path.join((os.path.dirname(sys.executable) if getattr(sys, 'frozen', False) else os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), 'work', 'rf2_commands.log')


def _put(path):
    # Every command, written and flushed BEFORE it is sent: after an rF2
    # crash the last line is the command it died on (as the old player did).
    try:
        os.makedirs(os.path.dirname(LOG), exist_ok=True)
        with open(LOG, 'a') as f:
            s = status() if _m else {}
            f.write('%s PUT %s   (rF2 at %s, %s)\n' % (time.strftime('%Y-%m-%d %H:%M:%S'), path,
                                                      s.get('pos'), s.get('driver')))
    except Exception:
        pass
    req = urllib.request.Request(BASE + path, method='PUT')   # no body: rF2 answers 415 to a form content type
    with urllib.request.urlopen(req, timeout=4) as r:
        return r.status


def matches(length):
    s = status()
    return s.get('live') and s.get('length') and abs(s['length'] - length) < 1.0


_up = dict(v=None, at=0.0, run=False)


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


def why(length):
    """Why no command may be sent now, in plain words for the user; None = rF2 plays this replay."""
    s = status()
    if not s.get('live'):
        up = running()
        return 'no replay is loaded in rF2' if up else 'rF2 is not running' if up is False else 'rF2 is not playing a replay'
    if not matches(length):
        return 'rF2 has another replay loaded'
    return None


LOADED = 30.0      # s after a replay was loaded before rF2 is asked to jump


def wait():
    """Why nothing may be STARTED yet, in plain words: rF2 has just loaded its replay. None = go on.
    Not for a check on something that plays already: that is why()."""
    at = getattr(metrics(), 'loaded', None)
    left = LOADED - (time.monotonic() - at) if at is not None else 0
    return 'rF2 has just loaded this replay: wait %d s' % math.ceil(left) if left > 0 else None


def cue(t, slot, length):
    """Pause, seek to t, focus slot. Returns a reason string if refused, or if
    rF2 did not answer."""
    no = why(length) or wait()
    if no:
        return no
    try:
        _put('replayCommand/VCRCOMMAND_STOP')
        _put('replayTime/%.2f' % max(0.0, t))
        if slot is not None:
            focus(slot)
        # A seek restarts playback (seen 12 Dec 2026: 766 -> 768 s in 2 s after
        # STOP + seek), so pause again after it.
        time.sleep(0.3)
        _put('replayCommand/VCRCOMMAND_STOP')
    except OSError:
        return 'rF2 did not answer'
    return None


def play():
    return _put('replayCommand/VCRCOMMAND_PLAY')


def pause():
    return _put('replayCommand/VCRCOMMAND_STOP')


def seek(t):
    """Jump without pausing (a seek keeps or restarts playback)."""
    return _put('replayTime/%.2f' % max(0.0, t))


CAMERAS = ('SCV_COCKPIT', 'SCV_NOSECAM', 'SCV_SWINGMAN', 'SCV_TRACKSIDE', 'SCV_SPECTATOR',
           'SCV_ONBOARD000')

# Every view rF2 can be asked for, as the old player's director named them:
# rF2 has no name per on-car view, only a TYPE and "advance" to step to the
# next view of it (what rF2's own control panel does). A view = the type
# selected plainly, then stepped n times. Trackside: the TV camera group.
VIEWS = {'cockpit': ('SCV_COCKPIT', 1, 0), 'nose': ('SCV_NOSECAM', 1, 0),
         'swing': ('SCV_SWINGMAN', 1, 0), 'onboard': ('SCV_ONBOARD000', 1, 0)}
for _n in range(1, 5):
    VIEWS['trackside%d' % _n] = ('SCV_TRACKSIDE', _n, 0)
# Views reached with "advance" (stepping to the next camera of a type) are
# left out (user, 12 Dec 2026): stepping works, but there is no way to know
# which camera it lands on, so a highlight could not be sure of its shot.
# Only cameras selected directly, no advance, are offered.
VIEW_NOTE = {'cockpit': 'driver view', 'nose': 'nose camera', 'trackside1': 'TV cameras, group 1'}


def camera(kind, group=1, advance=False):
    """rF2 camera type: PUT /rest/watch/focus/<type>/GROUP<n>/<advance>, as
    the old player's exporter sent it (Cockpit = the car's own view
    forward; Trackside = the TV cameras round the track)."""
    if kind not in CAMERAS:
        raise ValueError(kind)
    return _put('focus/%s/GROUP%d/%s' % (kind, min(4, max(1, group)), 'true' if advance else 'false'))


def focus(slot):
    """Camera to this car. Not sent if rF2 is on it already: selecting the
    same car again sets its camera up again, seen as a flicker."""
    if _get('focus') == slot:
        return
    return _put('focus/%d' % slot)


INDEX = {'SCV_COCKPIT': 1, 'SCV_NOSECAM': 2, 'SCV_SWINGMAN': 3, 'SCV_TRACKSIDE': 4}      # as activeCamera counts them
_last = dict(view=None)


def _get(what):
    try:
        with urllib.request.urlopen(BASE + what, timeout=1) as r:
            return int(r.read())
    except (OSError, ValueError):
        return None


def _active():
    return _get('activeCamera')


def view(name):
    """Show a named view (see VIEWS) on the car rF2 is focused on."""
    kind, group, steps = VIEWS[name]
    # Already on it: say nothing. A car change keeps the camera (measured 12 Dec
    # 2026), and selecting the same one again sets it up twice in one cut.
    if not steps and _last['view'] == name and _active() == INDEX.get(kind, -1):
        return
    _last['view'] = name
    camera(kind, group, False)
    for _ in range(steps):
        time.sleep(0.15)
        camera(kind, group, True)
