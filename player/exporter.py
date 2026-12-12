"""Render the HUD to a transparent video, and serve the page that asks for it.

WHY A SERVER AT ALL. A browser cannot write a video with an alpha channel,
and alpha is the whole point -- the overlay has to sit on footage in Shotcut
without chroma keying, which is what makes the text edges clean. So the page
cannot export itself. It POSTs the job here instead, and this drives a second,
headless browser over the same HUD and pipes the frames into ffmpeg.

WHY A SECOND BROWSER rather than capturing the visible one: the export must be
at the chosen resolution regardless of the window, must not include the
transport bar, and must advance a frame at a time rather than in real time --
none of which can be done to a window somebody is watching.

Output is ProRes 4444 in a .mov: it carries alpha, Shotcut reads it directly,
and it is the format an editor expects for an overlay. Frames go to ffmpeg
through a pipe, so a long export never fills the disk with PNGs.
"""
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import urllib.request

import rf2clock
import control
import director
from director import DIRECTOR

# Follow mode reads rF2's live replay position through this. One instance for
# the whole server: it holds an open process handle and the resolved address,
# and re-attaches by itself if the game is closed and reopened, so the page
# can be left polling across a restart.
_clock = rf2clock.Clock()

# ---------------------------------------------------------------- the guard
#
# THE FAILURE THIS PREVENTS: follow mode indexes the recording by rF2's replay
# clock, and that clock is just a number of seconds. Load the WRONG recording
# beside a replay and nothing complains -- the times are plausible, the tower
# fills in, and it is quietly showing a different race. No error, no clue, and
# you only find out after cutting a video from it.
#
# rF2's REST surface is useless as a clock (it snapshots at replay load and
# never updates, which is why we read memory at all) but that same snapshot is
# a perfectly good FINGERPRINT of whatever replay is loaded: it carries the
# track name and the full driver list. Comparing those against the recording
# catches the mismatch at the only moment it matters -- before you trust it.
RF2_REST = 'http://127.0.0.1:5397'

# Set by hudplayer before serving:
# {'track': str, 'session': int, 'sessionName': str, 'drivers': [str, ...]}.
fingerprint = None

# Set by hudplayer: the race events (see race_events there), which the
# highlights director plays; where this race's director's cut would be
# (see director.py), and the drivers' names, {slot: name}, for reading it.
EVENTS = []
CUT_PATH = None
# The directed mode's camera set-up (director.RACE['config']), kept in this
# file beside the exe: which cameras look forward or back per car class,
# which trackside sets to use per track.
CAMERAS_PATH = None

# ---------------------------------------------------------------- profiles
# Named copies of the HUD's ini (layout and options), in a "profiles"
# folder beside it. Loading one copies it over the ini and bumps
# PROFILE_VERSION, which every open page (the OBS one included) polls and
# reloads on. Set by hudplayer: INI_FILE, the live ini.
INI_FILE = None
PROFILE_VERSION = [0]

# ---------------------------------------------------------------- your logo
# One picked on the page is kept in a "logo" folder beside the ini as
# custom.<ext>, and used from then on. The page
# asks GET /logo on every load, so OBS's page shows it after its reload.
# Set by hudplayer: LOGO_DEFAULT (blank, or None for --no-logo).
LOGO_DEFAULT = None
# Other logos shipped inside the program, picked by name on the page:
# {name: file in LOGO_BUNDLE_DIR (set by hudplayer)}.
LOGO_BUNDLE_DIR = None
LOGO_BUNDLED = {}
LOGO_TYPES = {'image/png': '.png', 'image/jpeg': '.jpg', 'image/webp': '.webp',
              'image/gif': '.gif', 'image/svg+xml': '.svg'}


def _logo_dir():
    return os.path.join(os.path.dirname(INI_FILE), 'logo') if INI_FILE else None


def _mtimes(paths):
    t = 0.0
    for p in paths:
        try:
            t = max(t, os.path.getmtime(p))
        except OSError:
            pass
    return t


def prefs_rev():
    """Changes whenever the settings files do: pages fetch /prefs then."""
    if not INI_FILE:
        return 0
    return round(_mtimes([INI_FILE, INI_FILE + '.prefs.json']), 3)


def logo_rev():
    """Changes whenever a file in the logo folder does: pages re-read /logo."""
    d = _logo_dir()
    try:
        names = os.listdir(d) if d else []
    except OSError:
        names = []
    return round(_mtimes([d] + [os.path.join(d, n) for n in names]), 3) if d else 0


def custom_logo():
    d = _logo_dir()
    if d and os.path.isdir(d):
        for ext in sorted(set(LOGO_TYPES.values())):
            p = os.path.join(d, 'custom' + ext)
            if os.path.isfile(p):
                return p
    return None


def logo_read(path):
    """(svg text, data URI): an SVG inline, anything else as a URI."""
    import base64, mimetypes
    if not path or not os.path.isfile(path):
        return None, None
    if path.lower().endswith('.svg'):
        with open(path, encoding='utf-8', errors='replace') as f:
            return f.read(), None
    mime = mimetypes.guess_type(path)[0] or 'image/png'
    with open(path, 'rb') as f:
        return None, 'data:%s;base64,%s' % (mime, base64.b64encode(f.read()).decode('ascii'))


def logo_state():
    p = custom_logo()
    svg, uri = logo_read(p or LOGO_DEFAULT)
    l2 = logo2_read()
    return {'custom': bool(p), 'svg': svg, 'uri': uri, 'version': PROFILE_VERSION[0],
            'uri2': l2.get('uri'), 'every2': l2.get('every', 10)}


def logo2_read():
    """The second logo that takes turns with the main one: {'uri', 'every'}."""
    import json
    d = _logo_dir()
    p = os.path.join(d, 'second.json') if d else None
    try:
        with open(p, encoding='utf-8') as f:
            j = json.load(f)
        return j if isinstance(j, dict) else {}
    except Exception:
        return {}


def logo2_action(job):
    import json
    d = _logo_dir()
    if not d:
        return False, 'no settings folder'
    cur = logo2_read()
    if job.get('action') == 'clear2':
        cur.pop('uri', None)
    else:
        if 'data' in job:
            data = str(job.get('data') or '')
            if not data.startswith('data:image/') or len(data) > 8_000_000:
                return False, 'use a PNG, JPG, WebP or GIF image under 6 MB'
            cur['uri'] = data
        if 'every' in job:
            try:
                cur['every'] = max(3, min(600, int(job['every'])))
            except Exception:
                pass
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, 'second.json'), 'w', encoding='utf-8') as f:
        json.dump(cur, f)
    PROFILE_VERSION[0] += 1
    return True, ''


def logo_action(job):
    import base64
    d = _logo_dir()
    if not d:
        return False, 'no settings folder'
    if job.get('action') in ('set2', 'clear2'):
        return logo2_action(job)
    old = custom_logo()
    if job.get('action') == 'set':
        data = str(job.get('data') or '')
        head, _, b64 = data.partition(',')
        mime = head[5:].split(';')[0] if head.startswith('data:') else ''
        if mime not in LOGO_TYPES or ';base64' not in head:
            return False, 'use a PNG, JPG, WebP, GIF or SVG image'
        raw = base64.b64decode(b64)
        if len(raw) > 20_000_000:
            return False, 'that image is over 20 MB'
    elif job.get('action') == 'bundled':
        name = LOGO_BUNDLED.get(str(job.get('name')))
        p = os.path.join(LOGO_BUNDLE_DIR or '', name or '')
        if not name or not os.path.isfile(p):
            return False, 'that logo is not in this build'
        with open(p, 'rb') as f:
            raw = f.read()
        mime = 'image/png'
    elif job.get('action') != 'default':
        return False, 'unknown action'
    os.makedirs(d, exist_ok=True)
    if old:
        # The one it replaces is kept, in logo\old.
        keep = os.path.join(d, 'old')
        os.makedirs(keep, exist_ok=True)
        base, ext = os.path.splitext(os.path.basename(old))
        os.replace(old, os.path.join(keep, '%s-%s%s' % (base, time.strftime('%Y%m%d-%H%M%S'), ext)))
    if job.get('action') in ('set', 'bundled'):
        with open(os.path.join(d, 'custom' + LOGO_TYPES[mime]), 'wb') as f:
            f.write(raw)
    PROFILE_VERSION[0] += 1          # every open page reloads and shows it
    return True, ''


def _profile_dir():
    return os.path.join(os.path.dirname(INI_FILE), 'profiles') if INI_FILE else None


def _profile_name(name):
    name = ' '.join(str(name or '').split())[:40]
    ok = name and all(ch.isalnum() or ch in ' _-.()+&' for ch in name) \
        and not name.startswith('.')
    return name if ok else None


def profiles_state():
    d = _profile_dir()
    names, current = [], ''
    if d and os.path.isdir(d):
        names = sorted((f[:-4] for f in os.listdir(d) if f.lower().endswith('.ini')),
                       key=str.lower)
        try:
            with open(os.path.join(d, 'current.txt'), encoding='utf-8') as f:
                current = f.read().strip()
        except OSError:
            pass
    return {'names': names, 'current': current if current in names else '',
            'version': PROFILE_VERSION[0]}


def profile_action(action, name):
    """save / load / delete one profile. Returns (ok, message)."""
    d = _profile_dir()
    if not d:
        return False, 'no settings file'
    name = _profile_name(name)
    if not name:
        return False, 'use letters, numbers, spaces and - _ . ( ) + & (up to 40)'
    os.makedirs(d, exist_ok=True)
    path = os.path.join(d, name + '.ini')
    if action == 'save':
        if not os.path.isfile(INI_FILE):
            return False, 'nothing to save yet: change a setting first'
        shutil.copy2(INI_FILE, path)
        if os.path.isfile(INI_FILE + '.prefs.json'):     # every option, not only the ini's
            shutil.copy2(INI_FILE + '.prefs.json', path + '.prefs.json')
    elif action == 'load':
        if not os.path.isfile(path):
            return False, 'no profile called %s' % name
        tmp = INI_FILE + '.tmp'
        shutil.copy2(path, tmp)
        os.replace(tmp, INI_FILE)
        if os.path.isfile(path + '.prefs.json'):
            shutil.copy2(path + '.prefs.json', INI_FILE + '.prefs.json.tmp')
            os.replace(INI_FILE + '.prefs.json.tmp', INI_FILE + '.prefs.json')
        PROFILE_VERSION[0] += 1
    elif action == 'delete':
        if not os.path.isfile(path):
            return False, 'no profile called %s' % name
        # Kept, not destroyed: moved to profiles\deleted.
        gone = os.path.join(d, 'deleted')
        os.makedirs(gone, exist_ok=True)
        os.replace(path, os.path.join(gone, '%s-%s.ini' % (name, time.strftime('%Y%m%d-%H%M%S'))))
        name = ''
    else:
        return False, 'unknown action'
    with open(os.path.join(d, 'current.txt'), 'w', encoding='utf-8') as f:
        f.write(name)
    return True, ''


def load_cameras():
    try:
        with open(CAMERAS_PATH, encoding='utf-8') as f:
            conf = json.load(f)
        return conf if isinstance(conf, dict) else {}
    except (OSError, ValueError, TypeError):
        return {}


def cameras_state():
    import director as _d
    return {'config': _d.RACE['config'], 'track': _d.RACE['track'],
            'classes': {str(k): v for k, v in _d.RACE['classes'].items()},
            'cameras': _d.CAMERA_ORDER, 'default': _d.DEFAULT_USE}
DRIVERS = {}

# Set by hudplayer: called with the page's whole prefs object every time the
# page saves, so they can be kept in the ini beside the exe.
on_prefs = None
# Set by hudplayer: returns the ini as a prefs dict (or None), read afresh on
# every page load so a reload sees what the last save wrote.
ini_provider = None

_match_cache = {'key': None, 'at': 0.0, 'value': None}

# The car rF2's camera is on. /rest/watch/standings flags it per vehicle
# ('focus'), and unlike the clock that flag IS live during a replay, so the
# tower can select whoever the director has cut to with no memory read at
# all. Polled on its own thread: it is a full standings fetch -- a
# millisecond when rF2 is happy, a one-second timeout when it is not -- and
# /clock, at twenty reads a second, must never wait on it. The thread only
# polls while somebody has asked for the clock recently; a page that is not
# following leaves the game alone.
_focus = {'slot': None, 'at': 0.0, 'wanted': 0.0}


def _focus_poll():
    while True:
        if time.time() - _focus['wanted'] > 3.0:
            time.sleep(0.5)
            continue
        st = _rest('/rest/watch/standings', timeout=0.8)
        slot = None
        if isinstance(st, list):
            hit = ([c for c in st if c.get('focus')]
                   or [c for c in st if c.get('hasFocus')])
            if hit:
                slot = hit[0].get('slotID')
        _focus['slot'] = slot
        _focus['at'] = time.time()
        time.sleep(0.25)


def focused_slot():
    """Slot ID of the car rF2 is showing, or None when that is not known."""
    _focus['wanted'] = time.time()
    if time.time() - _focus['at'] > 2.0:
        return None                       # stale: rF2 gone, or not asked yet
    return _focus['slot']


# ---------------------------------------------------------------- live mode
# Set by hudplayer's live feed: the page's growing data (LIVE['frames'] in
# page form, and the rest whole), refreshed every few seconds.
LIVE = None


SLOW_LOG = os.environ.get('SKR_SLOW_LOG') == '1'   # print requests over 0.5 s
_live_rest = {}                     # LIVE's events etc., packed once per version


# Practice live: the live director run over a FINISHED race's replay, to try
# it out. The race clock is made up: it starts LIVE_TARGET ahead of where the
# replay is when the director starts, and runs in real time, so the director
# only sees each event once it has "happened" -- as it would in a real race.
_practice = {'at': None, 'from': None}


def practice_time():
    if _practice['at'] is None:
        return None
    return _practice['from'] + (time.monotonic() - _practice['at'])


def live_time():
    """The race's own clock, now -- not the replay's."""
    si = _rest('/rest/watch/sessionInfo', timeout=1.0)
    try:
        return float(si['currentEventTime']) if isinstance(si, dict) else None
    except (KeyError, TypeError, ValueError):
        return None


def _rest(path, timeout=1.0):
    try:
        with urllib.request.urlopen(RF2_REST + path, timeout=timeout) as r:
            return json.loads(r.read().decode('utf-8', 'replace'))
    except Exception:
        return None


# The replay remote: the page asks, this passes it on to rF2. A browser page
# cannot call :5397 itself (another origin, and rF2 sends no CORS headers),
# and it is better that it cannot: the same API can delete replays. Only
# these go through, each mapped to the call rF2's own control panel makes.
# Verified against a running replay: every one answers 204 and the clock
# does what it says -- pause 0x, play 1x, slow 1/8x, scan 4x, and the
# backward three the same speeds reversed.
RF2_COMMANDS = ('PLAY', 'STOP', 'SLOW', 'FORWARDSCAN', 'PLAYBACKWARDS',
                'SLOWBACKWARDS', 'REVERSESCAN', 'BEGIN', 'END')
RF2_CAMERAS = ('SCV_COCKPIT', 'SCV_NOSECAM', 'SCV_SWINGMAN',
               'SCV_TRACKSIDE', 'SCV_SPECTATOR') + tuple(
               'SCV_ONBOARD%03d' % n for n in range(8))


# rF2 crashes (access violation in Replays.setCameraControl) if a camera
# or focus command reaches it while it is still starting up -- its web
# server answers before any session is loaded. So commands go through only
# once rF2 has answered steadily for RF2_SETTLE seconds AND is in a session
# with cars in it.
RF2_SETTLE = 20.0
_ready = {'since': None, 'checked': 0.0, 'ok': False, 'why': '', 'session': None}

# Never while someone is driving, and never in a different session from the
# one first seen: on 30 Nov rF2 crashed, the live player sat waiting, and
# when rF2 was started again for an online race it took over the cameras
# mid-race. So: refused while rF2 is in realtime (in the car), and locked to
# the session (track, session, start time) it first became ready in.
def _session_id(si):
    return (si.get('trackName'), si.get('session'), si.get('startEventTime'),
            si.get('serverName'))


# rF2's own replay of the session being recorded (Replays\_vcr*.tmp). rF2
# crashes reading a replay past 2 GiB (30 Nov 2026: 41 cars, about 1 h 56 min
# at about 450 KB per car per minute) -- and the live director, about two
# minutes behind, is the first thing to read there. So: its size, how fast it
# grows, and how long is left, for both pages; at the limit the director stops.
VCR_LIMIT = 2 ** 31
VCR_WARN = 15 * 60          # s left: warn from here
VCR_STOP = 30               # s of growth short of the limit: director stops
_vcr = {'checked': 0.0, 'state': None, 'hist': [], 'dir': None}


def _replays_dir():
    if _vcr['dir'] is None:
        d = None
        for m in (sys.modules.get('__main__'), sys.modules.get('hudplayer')):
            try:
                d = m.rf2_dirs()[1]
                break
            except Exception:
                pass
        _vcr['dir'] = d or r'C:\Program Files (x86)\Steam\steamapps\common\rFactor 2\UserData\Replays'
    return _vcr['dir']


def vcr_state():
    now = time.monotonic()
    if now - _vcr['checked'] < 5.0:
        return _vcr['state']
    _vcr['checked'] = now
    best = None
    try:
        for e in os.scandir(_replays_dir()):
            if e.name.startswith('_vcr') and e.name.endswith('.tmp'):
                st = e.stat()
                if best is None or st.st_mtime > best[1]:
                    best = (e.name, st.st_mtime, st.st_size)
    except OSError:
        pass
    # Only a replay still being written (touched in the last minute).
    if best is None or time.time() - best[1] > 60:
        _vcr.update(state=None, hist=[])
        return None
    name, _, size = best
    h = [x for x in _vcr['hist'] if x[2] == name and now - x[0] <= 300]
    h.append((now, size, name))
    _vcr['hist'] = h
    rate = None
    if len(h) >= 2 and h[-1][0] - h[0][0] >= 20 and h[-1][1] > h[0][1]:
        rate = (h[-1][1] - h[0][1]) / (h[-1][0] - h[0][0])
    left = (VCR_LIMIT - size) / rate if rate else None
    level = 'ok'
    if size >= VCR_LIMIT - (rate or 0) * VCR_STOP:
        level = 'over'
    elif left is not None and left <= VCR_WARN:
        level = 'warn'
    st = {'bytes': size, 'limit': VCR_LIMIT, 'rate': rate,
          'left': None if left is None else max(0.0, left), 'level': level}
    _vcr['state'] = st
    if level == 'over' and DIRECTOR.status.get('on'):
        threading.Thread(target=DIRECTOR.stop, daemon=True, args=(
            "rF2's replay file has reached its 2 GB limit -- reading past it crashes "
            "rFactor 2, so the director is off. Stay on the live picture",)).start()
    return st


def rf2_ready():
    now = time.monotonic()
    if now - _ready['checked'] < 2.0:
        return _ready['ok']
    _ready['checked'] = now
    si = _rest('/rest/watch/sessionInfo', timeout=1.0)
    st = _rest('/rest/watch/standings', timeout=1.0) if isinstance(si, dict) else None
    up = isinstance(si, dict) and bool(si.get('trackName')) and isinstance(st, list) and len(st) > 0
    if not up:
        _ready['since'] = None
    elif _ready['since'] is None:
        _ready['since'] = now
    try:
        running = float(si.get('currentEventTime') or 0) >= RF2_SETTLE
    except (AttributeError, TypeError, ValueError):
        running = False
    # Settled: the session clock is already past RF2_SETTLE, or rF2 has
    # answered steadily that long (a session that has only just loaded).
    ok = bool(up and (running or now - _ready['since'] >= RF2_SETTLE))
    why = '' if ok else 'rFactor 2 is not in a session yet -- waiting'
    # Up, but only just seen (the player was started a moment ago): say how
    # long, so a refused seek is not a mystery (2026-12-05). Same words
    # 'not in a session' kept: the director's waiting loop looks for them.
    if up and not ok:
        left = max(1, int(RF2_SETTLE - (now - _ready['since']) + 0.99))
        why = ('rFactor 2 is not in a session yet as far as the player knows -- it was '
               'only just started; sending nothing to rF2 for %d s more' % left)
    if ok and si.get('inRealtime'):
        ok, why = False, 'someone is driving in rFactor 2 -- the director stays off while a car is being driven'
    # Online (joined a server): watching is fine, racing is not. You may be
    # in the garage between stints, so "not in the car" is no proof -- if
    # you have a car in the race at all, nothing is sent.
    if ok and str(si.get('gameMode') or '').upper() == 'CLIENT':
        me = (si.get('playerName') or '').strip().lower()
        mine = [c for c in st if c.get('player') or
                (me and (c.get('driverName') or '').strip().lower() == me)]
        if mine:
            ok, why = False, ('you have a car in this online race (%s) -- not sending '
                              'anything' % (mine[0].get('driverName') or '?'))
    if ok:
        sid = _session_id(si)
        if _ready['session'] is None:
            _ready['session'] = sid
        elif sid != _ready['session']:
            ok, why = False, ('rFactor 2 is in a different session (%s) -- not sending '
                              'anything; restart the player for it' % (sid[0] or '?'))
    _ready['ok'], _ready['why'] = ok, why
    return ok


def _ready_poll():
    """rf2_ready() every 2 s from the start, so its 20 s of rF2 answering
    steadily are already counted when the director is first switched on --
    not begun by the first click and refused by it. GETs only: nothing is
    sent to rF2 before a session (a PUT then can crash it)."""
    while True:
        try:
            rf2_ready()
        except Exception:
            pass
        time.sleep(2.0)


# The last camera type put live through rf2_remote (the page's camera
# buttons and every director camera cut go through it), for the HUD's radar:
# shown only on an in-car view. rF2's REST has no read-back of the camera,
# so a camera changed in rF2 itself is not seen here.
LAST_CAMERA = {'type': None, 'at': 0.0}
# The interval summary the HUD page has on screen while the highlights play
# (its "Summary every" option): the cards as text, for the commentator page,
# which reads it back from /clock. None when no summary is up.
SUMMARY = {'cards': None, 'at': 0.0}
# The summary cards' run, timed by the player (2026-12-05: the user's rule --
# the player runs everything; a page only watches and changes things).
# A page sends the cards once (any page: the first wins, by key); every page,
# OBS included, draws card k from /clock; the reel is paused for exactly the
# cards' time and resumed here.
SUM_RUN = {'key': None, 'cards': None, 'texts': None, 'secs': 8.0, 't0': 0.0, 'done': set(),
           'last_to': None, 'last_into': None}
# Reel seconds between two summaries at the least (2026-12-05: 12 in 8 min).
SUM_GAP = 240.0


def sum_run_state():
    r = SUM_RUN
    if not r['cards'] or r['t0'] is None:
        return None             # none, or waiting for the moment on screen to end
    k = int((time.time() - r['t0']) / r['secs'])
    if k >= len(r['cards']):
        r['cards'] = r['texts'] = None
        SUMMARY['cards'] = None
        return None
    if r['texts']:
        SUMMARY['cards'] = [dict(t, now=(i == k)) for i, t in enumerate(r['texts'])]
        SUMMARY['at'] = time.time()
    return {'key': r['key'], 'k': k, 'n': len(r['cards']), 'card': r['cards'][k],
            'left': round(r['t0'] + r['secs'] * len(r['cards']) - time.time(), 1)}


def rf2_remote(job):
    """One replay command from the page. Returns (ok, message)."""
    op = job.get('op')
    if not rf2_ready():
        why = _ready['why'] or 'rFactor 2 is not ready'
        # Driving or a different session: the director stops, with the reason
        # on the HUD and commentator page, rather than keep trying.
        if 'driving' in why or 'different session' in why:
            try:
                if DIRECTOR.status.get('on'):
                    threading.Thread(target=DIRECTOR.stop, args=(why,), daemon=True).start()
            except Exception:
                pass
        return False, why
    try:
        if op == 'time':
            et = float(job['et'])
            if et != et or et in (float('inf'), float('-inf')):
                return False, 'bad replay time'      # never hand rF2 a NaN
            path = '/rest/watch/replayTime/%.3f' % max(0.0, et)
        elif op == 'cmd' and job.get('cmd') in RF2_COMMANDS:
            path = '/rest/watch/replayCommand/VCRCOMMAND_' + job['cmd']
        elif op == 'focus':
            path = '/rest/watch/focus/%d' % int(job['slot'])
        elif op == 'step':
            path = '/rest/watch/focus' + ('Forward' if job.get('dir', 1) > 0
                                          else 'Backward')
        elif op == 'camera' and job.get('type') in RF2_CAMERAS:
            group = int(job.get('group') or 1)
            path = '/rest/watch/focus/%s/GROUP%d/%s' % (
                job['type'], min(4, max(1, group)),
                'true' if job.get('advance', True) else 'false')
        else:
            return False, 'unknown command'
    except (KeyError, TypeError, ValueError):
        return False, 'bad command'
    # Every command rF2 is sent goes in work/rf2_commands.log, written and
    # flushed before the request, so after an rF2 crash the last line is
    # the command it died on.
    try:
        _lp = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'work', 'rf2_commands.log')
        os.makedirs(os.path.dirname(_lp), exist_ok=True)
        with open(_lp, 'a') as _lf:
            _lf.write('%s PUT %s  (%s)\n' % (time.strftime('%H:%M:%S'), path, job))
    except Exception:
        pass
    try:
        req = urllib.request.Request(RF2_REST + path, method='PUT')
        with urllib.request.urlopen(req, timeout=2.0):
            pass
    except Exception:
        return False, 'rFactor 2 is not answering -- is the replay open?'
    if op == 'camera':
        LAST_CAMERA.update(type=job['type'], at=time.time())
    return True, ''


_CATEGORIES = ('TESTDAY', 'PRACTICE', 'QUALIFY', 'WARMUP', 'RACE')


def _category(value):
    """Coarse session type, from either rF2's name or a .skrrec session number.

    rF2 numbers sessions 0 test day, 1-4 practice, 5-8 qualifying, 9 warmup,
    10-13 race, and reports the same thing over REST as text like 'RACE1'.
    Reducing both to one of _CATEGORIES lets them be compared. Returns None
    for anything unrecognised, and callers must read that as "cannot tell"
    rather than as a mismatch.
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        if value == 0:
            return 'TESTDAY'
        if 1 <= value <= 4:
            return 'PRACTICE'
        if 5 <= value <= 8:
            return 'QUALIFY'
        if value == 9:
            return 'WARMUP'
        if 10 <= value <= 13:
            return 'RACE'
        return None
    if isinstance(value, str):
        t = ''.join(ch for ch in value if ch.isalpha()).upper()
        for c in _CATEGORIES:
            if t and (t.startswith(c) or c.startswith(t)):
                return c
    return None


def replay_match():
    """Does the replay rF2 has loaded look like the recording we are serving?

    Returns None when it cannot be determined (rF2 not running, no replay
    loaded, no fingerprint) -- which is NOT the same as a mismatch and must
    not be reported as one.
    """
    if not fingerprint:
        return None

    info = _rest('/rest/watch/replayInfo')
    if info is None:
        return None
    key = (info.get('id'), info.get('replayName'))

    # Re-check when the loaded replay changes, and otherwise rarely: this is
    # three HTTP round trips to the game and the answer only moves when
    # somebody loads a different replay.
    now = time.time()
    c = _match_cache
    if c['value'] is not None and c['key'] == key and now - c['at'] < 5.0:
        return c['value']

    standings = _rest('/rest/watch/standings')
    session = _rest('/rest/watch/sessionInfo') or {}
    if not isinstance(standings, list) or not standings:
        return None                       # monitor not populated yet

    live = set(c2.get('driverName', '') for c2 in standings) - {''}
    mine = set(fingerprint.get('drivers') or ())
    overlap = len(live & mine)
    missing = len(mine) - overlap

    live_track = (session.get('trackName') or '').strip()
    my_track = (fingerprint.get('track') or '').strip()
    track_ok = (not live_track or not my_track
                or live_track.lower() == my_track.lower())

    # Session type. Both sides of this come from the session itself rather
    # than from a file name or a timestamp, so it still holds for a replay
    # that was copied from another driver's PC -- which a file time does not,
    # because copying rewrites it.
    live_cat = _category(session.get('session'))
    my_cat = _category(fingerprint.get('session'))
    if my_cat is None:
        my_cat = _category(fingerprint.get('sessionName'))
    session_ok = not (live_cat and my_cat and live_cat != my_cat)

    # The roster alone is a weak signal in a league, where the same people
    # race every week: the Silverstone and Istanbul rounds of this one share
    # 8 of 12 names, so any threshold loose enough to be safe would pass two
    # different races. One absent driver is ordinary -- a recording made on
    # someone else's PC can miss a late joiner -- so allow one, plus a tenth
    # of a big field, and let track and session type do the real work.
    allowed = max(1, int(round(0.1 * len(mine))))
    roster_ok = (not mine) or missing <= allowed

    ok = track_ok and session_ok and roster_ok
    if ok:
        reason = ''
    elif not track_ok:
        reason = 'replay is %s, recording is %s' % (live_track, my_track)
    elif not session_ok:
        reason = 'replay is a %s session, recording is a %s' % (
            live_cat.lower(), my_cat.lower())
    else:
        reason = 'only %d of %d drivers match' % (overlap, len(mine))

    value = {
        'ok': ok,
        'reason': reason,
        'replayName': info.get('replayName') or '',
        'replayTrack': live_track,
        'recordingTrack': my_track,
        'replaySession': live_cat or '',
        'recordingSession': my_cat or '',
        'overlap': overlap,
        'ofDrivers': len(mine),
        'liveCars': session.get('numberOfVehicles'),
    }
    c.update(key=key, at=now, value=value)
    return value

# One job at a time, described here so the page can poll it.
STATE = {'state': 'idle', 'message': '', 'percent': 0, 'cancel': False}
_lock = threading.Lock()


def set_state(**kw):
    with _lock:
        STATE.update(kw)


def get_state():
    with _lock:
        return dict(STATE)


def find_ffmpeg():
    exe = shutil.which('ffmpeg')
    if exe:
        return exe
    for guess in (r'C:\ffmpeg\bin\ffmpeg.exe',
                  r'C:\Program Files\ffmpeg\bin\ffmpeg.exe'):
        if os.path.exists(guess):
            return guess
    return None


def _worker(page_url, width, height, start, fps, total, claim, deposit, fail,
            prefs=None):
    """One browser, rendering whichever frames it can claim.

    Each worker owns a WHOLE playwright instance rather than sharing pages:
    playwright's sync objects belong to the thread that made them, so sharing
    one browser across threads is not allowed. A browser process each costs
    memory and buys back most of a machine.
    """
    from playwright.sync_api import sync_playwright
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel='msedge', headless=True)
            page = browser.new_page(viewport={'width': width, 'height': height},
                                    device_scale_factor=1)
            page.goto(page_url, wait_until='load')
            page.wait_for_function('typeof window.skrRenderAt === "function"',
                                   timeout=20000)
            # GEOMETRY FIRST. skrPrepareForExport strips the letterbox and
            # resizes the stage to fill the frame; skrApplyPrefs then does the
            # one and only positioning pass, against that final geometry.
            # Doing it the other way round -- positioning against a stage
            # that is about to change shape, then again afterward -- does not
            # correct the first pass, it adds a second, different drift on
            # top of it (measured on the map, which nudges its own stored
            # position to stay centred when it resizes).
            page.evaluate('window.skrPrepareForExport()')
            page.evaluate('window.skrApplyPrefs(%s)' % json.dumps(prefs or {}))
            while True:
                i = claim()
                if i is None:
                    break
                page.evaluate('window.skrRenderAt(%r)' % (start + i / float(fps)))
                deposit(i, page.screenshot(omit_background=True, type='png'))
            browser.close()
    except Exception as e:
        fail('%s: %s' % (type(e).__name__, e))


def render(page_url, out_path, start, end, height, fps, codec='prores',
           mbps=60, quality=None, workers=None, prefs=None):
    """Render the HUD frame by frame and pipe every frame into ffmpeg."""
    try:
        from playwright.sync_api import sync_playwright   # noqa: F401
    except ImportError:
        set_state(state='error', message='playwright is not installed')
        return

    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        set_state(state='error', message='ffmpeg not found on PATH')
        return

    # ALWAYS 16:9, derived from the height alone -- 1920x1080, 2560x1440,
    # 3840x2160. The HUD positions everything in fractions of the stage, so
    # it composes correctly at any of them, and an overlay that is not the
    # same shape as the footage cannot be laid over it without scaling.
    width = int(round(height * 16 / 9))
    if width % 2:
        width += 1                # every codec here wants even dimensions
    total_frames = max(1, int(round((end - start) * fps)))
    set_state(state='running', percent=0,
              message='opening %dx%d ...' % (width, height))

    proc = None
    try:
        if True:
            args = [ffmpeg, '-y', '-hide_banner', '-loglevel', 'error', '-nostats',
                    '-f', 'image2pipe', '-framerate', str(fps), '-i', 'pipe:0']
            if codec == 'vp9':
                # VP9 carries alpha AND takes a bitrate, which ProRes does not.
                #
                # libvpx is a software encoder that threads BADLY unless it is
                # told how to split the work, and on its defaults it will use
                # about one core no matter how many the machine has. Left like
                # that a 20Mbps export crawls on a 20-core part.
                #
                #   row-mt      threads within a tile row
                #   tile-columns  splits the frame so those threads have
                #                 independent work -- 4 means 2^4 columns
                #   cpu-used    the speed/quality dial, 0 slowest .. 8 fastest.
                #               5 is the usual sweet spot, and this content is
                #               flat colour and text, which is exactly what
                #               VP9 compresses well regardless.
                # The frames coming in are full-range sRGB PNGs (that is what
                # a browser screenshot is). Converting RGB to YUV without
                # saying so lets ffmpeg guess -- and its guess is studio
                # (limited, "tv") range, which is what "the colours all look
                # wrong" actually was: everything crushed a little dark and
                # a little dull, most visible on saturated HUD colours. The
                # scale filter and the output flags both have to say "full
                # range" -- the filter controls what swscale actually does,
                # the flags are the metadata a player uses to decide how to
                # display it, and a mismatch between them is its own way to
                # get the wrong colours.
                cores = os.cpu_count() or 8
                args += ['-vf', 'scale=in_range=full:out_range=full:'
                                'in_color_matrix=bt709:out_color_matrix=bt709',
                         '-c:v', 'libvpx-vp9', '-pix_fmt', 'yuva420p',
                         '-color_range', 'pc', '-colorspace', 'bt709',
                         '-color_primaries', 'bt709', '-color_trc', 'bt709',
                         '-b:v', '%dM' % mbps,
                         '-deadline', 'good', '-cpu-used', '5',
                         '-row-mt', '1', '-tile-columns', '4',
                         '-frame-parallel', '1',
                         '-threads', str(min(16, cores))]
            else:
                # ProRes ignores -b:v -- it is fixed-RATE, not fixed-size, so
                # a bitrate box over it would be a dial connected to nothing.
                # It does take a quantiser, which is the honest quality
                # control: 4 is near-lossless, 26 is visibly soft.
                args += ['-c:v', 'prores_ks', '-profile:v', '4444',
                         '-pix_fmt', 'yuva444p10le',
                         '-qscale:v', str(int(quality if quality else 9))]
            args += ['-threads', '0']       # let ffmpeg use every core
            args.append(out_path)

            # stderr goes to a FILE, never to an unread pipe. ffmpeg writes
            # progress to stderr; with a pipe nobody drains, its 64KB buffer
            # fills and ffmpeg BLOCKS mid-encode -- measured here as a render
            # that stopped dead at frame 153 of 180 and left an unfinalised
            # file with no moov atom.
            log_path = out_path + '.log'
            log = open(log_path, 'wb')
            proc = subprocess.Popen(args, stdin=subprocess.PIPE,
                                    stdout=subprocess.DEVNULL, stderr=log)

            # WHY A POOL. The slow step is not the encode -- it is the
            # browser turning each frame into a PNG, which is one core's work
            # per browser. A single browser therefore left most of the machine
            # idle while ffmpeg sat waiting for something to encode. Several
            # browsers render different frames at once and ffmpeg is fed
            # continuously; the export becomes limited by the machine rather
            # than by one core.
            n = workers or max(1, min(8, (os.cpu_count() or 4) - 1))
            began = time.time()
            state = {'next': 0, 'error': None}
            done_frames = {}
            guard = threading.Lock()
            # Frames must reach ffmpeg IN ORDER, and a rendered frame is
            # several megabytes, so workers are held back rather than allowed
            # to run ahead and fill memory with frames nobody can write yet.
            room = threading.Semaphore(n * 4)
            ready = threading.Condition(guard)

            def claim():
                # THE PERMIT COMES FIRST. Taking the frame number and then
                # waiting for buffer space lets a worker own a frame it
                # cannot yet render: if that frame is the one the writer is
                # waiting for, and the buffer is full of later frames already
                # rendered, the writer waits for the worker and the worker
                # waits for the writer. It takes frames finishing out of
                # order and a full buffer, so one export would go through and
                # a later one would stop dead on a frame.
                #
                # Acquiring the permit first means a claimed frame is always
                # one that can be rendered and deposited straight away.
                if get_state()['cancel'] or state['error']:
                    return None
                room.acquire()
                if get_state()['cancel'] or state['error']:
                    room.release()
                    return None
                with guard:
                    i = state['next']
                    if i >= total_frames:
                        room.release()
                        return None
                    state['next'] = i + 1
                return i

            def deposit(i, png):
                with ready:
                    done_frames[i] = png
                    ready.notify_all()

            def fail(msg):
                with ready:
                    state['error'] = state['error'] or msg
                    ready.notify_all()

            pool = [threading.Thread(target=_worker,
                                     args=(page_url, width, height, start, fps,
                                           total_frames, claim, deposit, fail,
                                           prefs),
                                     daemon=True) for _ in range(n)]
            for th in pool:
                th.start()

            set_state(message='rendering on %d browsers ...' % n)
            written = 0
            moved = time.time()
            while written < total_frames:
                with ready:
                    while (written not in done_frames and not state['error']
                           and not get_state()['cancel']
                           and any(th.is_alive() for th in pool)):
                        ready.wait(0.25)
                        # A frame is one screenshot; nothing here should take
                        # minutes. If the pipeline ever wedges again it says
                        # so and stops, instead of appearing to hang forever.
                        if time.time() - moved > 180:
                            state['error'] = ('stalled on frame %d of %d'
                                              % (written + 1, total_frames))
                            break
                    if state['error'] or get_state()['cancel']:
                        break
                    png = done_frames.pop(written, None)
                if png is None:
                    if not any(th.is_alive() for th in pool):
                        fail('a render worker stopped early')
                        break
                    continue
                proc.stdin.write(png)
                room.release()
                written += 1
                moved = time.time()

                if written % 15 == 0:
                    frac = written / float(total_frames)
                    left = (time.time() - began) / max(frac, 1e-6) * (1 - frac)
                    set_state(percent=frac * 100,
                              message='frame %d/%d   about %d:%02d left'
                                      % (written, total_frames,
                                         int(left) // 60, int(left) % 60))
            for th in pool:
                th.join(timeout=20)
            if state['error']:
                set_state(state='error', message=state['error'])
                return
            if get_state()['cancel']:
                set_state(state='cancelled', message='stopped')

        proc.stdin.close()
        proc.wait()
        try:
            log.close()
        except Exception:
            pass
        if get_state()['state'] == 'cancelled':
            return
        if proc.returncode != 0:
            err = ''
            try:
                with open(log_path, 'rb') as f:
                    err = f.read().decode('utf-8', 'replace').strip()
            except OSError:
                pass
            set_state(state='error',
                      message='ffmpeg failed: ' + (err[-160:] or 'no detail'))
            return
        try:
            os.remove(log_path)
        except OSError:
            pass
        size = os.path.getsize(out_path) / 1e6 if os.path.exists(out_path) else 0
        set_state(state='done', percent=100,
                  message='saved %s (%.0f MB)' % (os.path.basename(out_path), size))
        # The full path goes to the console as well: the status line has room
        # for a filename but not for a folder, and "saved" is useless if you
        # cannot find the thing afterwards.
        print('  exported %s  (%.0f MB)' % (out_path, size), flush=True)
    except Exception as e:
        set_state(state='error', message='%s: %s' % (type(e).__name__, e))
    finally:
        if proc and proc.poll() is None:
            try:
                proc.stdin.close()
            except Exception:
                pass
            proc.terminate()


class Handler(BaseHTTPRequestHandler):
    html = b''
    html_name = 'hud.html'
    out_dir = '.'
    out_base = 'overlay'
    port = 0
    job = None                # the render thread, so a dead one can be seen

    def log_message(self, *a):
        pass                      # the console belongs to the export progress

    def handle(self):
        # A browser that drops the connection before the reply is out (OBS
        # refreshing, a reload, a page closed) is normal, not an error.
        t0 = time.perf_counter()
        try:
            super().handle()
        except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
            pass
        took = time.perf_counter() - t0
        if SLOW_LOG and took > 0.5:
            print('  slow: %.1fs %s' % (took, (getattr(self, 'path', '') or '')[:60]))

    def _send(self, code, body, ctype='application/json'):
        self.send_response(code)
        self.send_header('Content-Type', ctype)
        self.send_header('Content-Length', str(len(body)))
        # EVERY recording is served from the same URL, so without this the
        # browser will happily show the PREVIOUS race's page again -- a HUD
        # that looks entirely correct and is simply the wrong session. It
        # cost a twenty-six minute race that appeared to be two minutes long.
        self.send_header('Cache-Control', 'no-store, no-cache, must-revalidate')
        self.send_header('Pragma', 'no-cache')
        self.send_header('Expires', '0')
        self.end_headers()
        try:
            self.wfile.write(body)
        except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
            # The page went away mid-reply: OBS refreshing its source, a tab
            # closed or reloaded. Nothing to do -- and no traceback.
            pass

    def _control(self, method, path):
        if not path.startswith('/control/'):
            return False
        body = {}
        if method == 'POST':
            n = int(self.headers.get('Content-Length', 0))
            try:
                body = json.loads(self.rfile.read(n) or b'{}')
            except ValueError:
                body = {}
        r = control.handle(method, path, body)
        if r is None:
            self._send(404, b'{}')
        else:
            self._send(r[0], json.dumps(r[1], default=str).encode())
        return True

    def do_GET(self):
        path = self.path.split('?')[0]
        if self._control('GET', path):
            return
        if path in ('/', '/' + self.html_name, '/commentator') or (
                path.endswith('.html') and '/' not in path[1:]):
            body = Handler.html
            # The layout file goes in on EVERY page load, not once when the
            # page was built: the page is what writes it, so a reload has
            # to see what the last save put there.
            if ini_provider is not None:
                try:
                    ini = json.dumps(ini_provider())
                except Exception:
                    ini = 'null'
                body = body.replace(b'/*__INI__*/ null', ini.encode('utf-8'), 1)
            # jokes.json beside the player: your own witty comments, read on
            # every load so an edit shows on the next reload.
            body = body.replace(b'/*__QUIPS_USER__*/ null', _jokes().encode('utf-8'), 1)
            self._send(200, body, 'text/html; charset=utf-8')
        elif path == '/render/status':
            self._send(200, json.dumps(get_state()).encode())
        elif path == '/render/where':
            self._send(200, json.dumps({'dir': self.out_dir}).encode())
        elif path == '/cameras':
            self._send(200, json.dumps(cameras_state()).encode())
        elif path == '/profiles':
            self._send(200, json.dumps(profiles_state()).encode())
        elif path == '/live':
            # The frames from ?from=N on, and everything else whole.
            lv = LIVE
            if not lv:
                self._send(200, b'{"live":false}')
                return
            try:
                frm = int(self.path.split('from=')[1].split('&')[0]) if 'from=' in self.path else 0
            except ValueError:
                frm = 0
            frames = json.dumps(lv['frames'][max(0, frm):], separators=(',', ':'))
            head = '{"live":true,"version":%s,"total":%d,"now":%s,"frames":%s' % (
                json.dumps(lv.get('version')), len(lv['frames']), json.dumps(live_time()), frames)
            # The rest only when it changed since the page's last look -- and
            # packed once per version, not once per page asking.
            if 'v=%s&' % lv.get('version') in self.path + '&':
                body = head + '}'
            else:
                if _live_rest.get('v') is not lv:
                    rest = {k: lv[k] for k in ('events', 'pitStops', 'flags', 'lights', 'damage', 'damageTele',
                                               'stints', 'results', 'sectors', 'roster', 'tyres', 'meta', 'map')
                            if k in lv}
                    _live_rest.update(v=lv, text=json.dumps(rest, separators=(',', ':'))[1:-1])
                body = head + (',' + _live_rest['text'] if _live_rest['text'] else '') + '}'
            self._send(200, body.encode())
        elif path == '/logo':
            self._send(200, json.dumps(logo_state()).encode())
        elif path == '/prefs':
            # The player's settings, for a page to catch up on a change made
            # elsewhere (another page, a profile, a hand edit).
            try:
                p = ini_provider() if ini_provider is not None else None
            except Exception:
                p = None
            self._send(200, json.dumps({'rev': prefs_rev(), 'prefs': p}).encode())
        elif path == '/banner':
            # The card banner (logoanner.png/jpg/webp beside the exe):
            # a wide image on the splash and the end card. 404 hides it.
            d = _logo_dir()
            hit = None
            for ext, ct in (('.png', 'image/png'), ('.jpg', 'image/jpeg'), ('.webp', 'image/webp')):
                f = os.path.join(d or '', 'banner' + ext)
                if d and os.path.isfile(f):
                    hit = (f, ct)
                    break
            if hit:
                with open(hit[0], 'rb') as fh:
                    self._send(200, fh.read(), hit[1])
            else:
                self._send(404, b'', 'text/plain')
        elif path == '/clock':
            # rF2's replay position, in seconds. This IS the session ET, the
            # same quantity the recording stores as a frame's 'et', so the
            # page can use it as a playhead with no conversion at all.
            et = _clock.read()
            out = {'et': et, 'error': None if et is not None else _clock.error,
                   'match': replay_match(), 'focus': focused_slot(),
                   'camera': LAST_CAMERA['type']}
            # The telemetry panel's data, only when the page has it on: no
            # point keeping rF2 sending it to nobody.
            if 'tele=1' in self.path:
                out['tele'] = _clock.telemetry()
            out['director'] = DIRECTOR.status
            out['sumRun'] = sum_run_state()
            out['sumLastTo'] = SUM_RUN['last_to']
            out['prefsRev'] = prefs_rev()
            out['logoRev'] = logo_rev()
            out['version'] = getattr(sys.modules.get('__main__'), 'VERSION', '')
            # A summary left up by a page that went away stops after 10 min.
            out['summary'] = SUMMARY['cards'] if SUMMARY['cards'] and time.time() - SUMMARY['at'] < 600 else None
            out['run'] = RUN_ID
            try:
                out['vcr'] = vcr_state()
            except Exception:
                out['vcr'] = None
            # The live director's plan, for the commentator page.
            if '/commentator' in (self.headers.get('Referer') or '') and DIRECTOR.status.get('on'):
                out['plan'] = getattr(DIRECTOR, '_plan', None)
            self._send(200, json.dumps(out).encode())
        else:
            self._send(404, b'{}')

    def do_POST(self):
        path = self.path.split('?')[0]
        if self._control('POST', path):
            return
        if path == '/render/cancel':
            set_state(cancel=True)
            self._send(200, b'{"ok":true}')
            return
        if path == '/director':
            # Highlights or a director's cut: started, stopped and shown
            # from the page, run here (see director.py for why not in the
            # page). The cut file is read at every start, so it can be
            # rewritten while the player runs.
            n = int(self.headers.get('Content-Length', 0))
            try:
                job = json.loads(self.rfile.read(n) or b'{}')
            except ValueError:
                job = {}
            ok, msg, reply = True, '', {}
            mode = job.get('camera')
            if mode not in ('replay', 'outside', 'keep', 'directed'):
                mode = 'replay'
            action = job.get('action')
            if action in ('start', 'plan', 'best', 'live', 'settings'):
                try:
                    lead = float(job.get('lead') or 5)
                    director.set_finish(job.get('finish'))
                    director.set_bookends(job.get('bookends'))
                    if job.get('minShot') is not None:
                        director.set_min_shot(job.get('minShot'))
                    if job.get('battleGap') is not None:
                        director.set_battle_gap(job.get('battleGap'), job.get('battleMin'),
                                                job.get('battleJoin'))
                    picked = ([int(i) for i in job['picked']]
                              if job.get('picked') is not None else None)
                    if action == 'settings':
                        # The battle, finish and shortest-shot settings are
                        # set just above; the rest go to the running director.
                        ok, msg = DIRECTOR.live_settings(
                            list(job.get('groups') or []), lead, mode,
                            int(job.get('group') or 1))
                    elif action == 'live':
                        clock_fn = live_time
                        if LIVE is None:
                            # A finished race: practice live (see practice_time).
                            p = _clock.read()
                            _practice['at'] = time.monotonic()
                            _practice['from'] = (p or 0.0) + director.LIVE_TARGET
                            clock_fn = practice_time
                            print('  practice live: the race clock starts at %.0f s, '
                                  'the replay at %.0f s' % (_practice['from'], p or 0.0))
                        ok, msg = DIRECTOR.start_live(
                            lambda: EVENTS, clock_fn, list(job.get('groups') or []),
                            lead, mode, int(job.get('group') or 1),
                            _clock.read, lambda j: rf2_remote(j))
                    elif action == 'plan':
                        # The ticked events' running time, as they are ticked.
                        try:
                            reel, total = director.picked_reel(EVENTS, picked or [], lead, mode)
                            reply = {'count': total, 'length': round(sum(
                                director.shot_length(s) for _, s in reel), 1),
                                     # each shot is a jump: rF2's landing time,
                                     # as measured on the last reels
                                     'shots': len(reel), 'jumpAvg': director.jump_avg()}
                        except director.CutError:
                            reply = {'count': 0, 'length': 0}
                    elif action == 'best':
                        # The best of the shown kinds for a length, to tick.
                        among = ([int(i) for i in job['among']]
                                 if job.get('among') is not None else None)
                        reply = {'picked': director.pick(
                            EVENTS, list(job.get('groups') or []), lead, mode, 0.0,
                            float(job.get('length') or 0), among,
                            [int(d) for d in job.get('drivers') or []])}
                    else:
                        start = float(job.get('from') or 0)
                        title = None
                        if job.get('source') == 'cut':
                            reel, total, title = director.cut_reel(CUT_PATH, DRIVERS)
                        elif picked is not None:
                            reel, total = director.picked_reel(EVENTS, picked, lead, mode)
                        else:
                            reel, total = director.highlight_reel(
                                EVENTS, list(job.get('groups') or []), lead, mode, start,
                                float(job.get('length') or 0))
                        DIRECTOR._evs = EVENTS
                        # The whole reel, started where the page says:
                        # at the event marked in its list.
                        ok, msg = DIRECTOR.start(reel, total, int(job.get('group') or 1),
                                                 _clock.read, lambda j: rf2_remote(j),
                                                 title, director.first_shot(reel, start))
                        # Every page knows the reel's source (summaries, picks).
                        DIRECTOR.status = dict(DIRECTOR.status, source=job.get('source') or 'auto',
                                               picks=picked, drivers=job.get('drivers'))
                        SUM_RUN.update(cards=None, texts=None, done=set(), last_to=None, last_into=None)
                except director.CutError as e:
                    ok, msg = False, str(e)
                except (KeyError, TypeError, ValueError):
                    ok, msg = False, 'bad request'
            elif action == 'lengths':
                try:
                    evs = EVENTS
                    ls = director.event_lengths(evs, float(job.get('lead') or 5))
                    # With each event's own key: in a live race the list the
                    # page holds and this one can differ by a refresh.
                    reply = {'lengths': [[e[0], e[1], e[2], s] for e, s in zip(evs, ls) if s]}
                except Exception:
                    reply = {'lengths': []}
            elif action == 'replay':
                try:
                    ok, msg = DIRECTOR.replay_event(job['et'], job['kind'], job.get('car'),
                                                    job.get('view'))
                except (KeyError, TypeError, ValueError):
                    ok, msg = False, 'bad request'
            elif action == 'pause':
                DIRECTOR.pause(job.get('hold'))
            elif action == 'resume':
                DIRECTOR.resume()
            elif action == 'sumstart':
                key = str(job.get('key') or '')
                cards = job.get('cards')
                try:
                    to = float(job.get('to'))
                except (TypeError, ValueError):
                    to = None
                into = DIRECTOR.status.get('into') if DIRECTOR.status.get('on') else None
                # One per stretch of race: a second page's run ending where
                # the last one did is the same summary (2026-12-05: shown
                # twice); and not again within SUM_GAP s of reel.
                dup = to is not None and SUM_RUN['last_to'] is not None and to <= SUM_RUN['last_to'] + 1
                soon = (into is not None and SUM_RUN['last_into'] is not None
                        and into - SUM_RUN['last_into'] < SUM_GAP and job.get('pause'))
                busy = bool(SUM_RUN['cards'])
                if key and isinstance(cards, list) and cards and key not in SUM_RUN['done'] \
                        and not dup and not soon and not busy:
                    SUM_RUN['done'].add(key)
                    if to is not None:
                        SUM_RUN['last_to'] = to
                    if into is not None:
                        SUM_RUN['last_into'] = into
                    try:
                        secs = min(60.0, max(3.0, float(job.get('secs') or 8)))
                    except (TypeError, ValueError):
                        secs = 8.0
                    if job.get('pause') and DIRECTOR.status.get('on'):
                        # At the next moment's start, never inside one: the
                        # director stops there, then the cards run.
                        SUM_RUN.update(key=key, cards=cards, texts=job.get('texts'), secs=secs, t0=None)
                        def go(_c=cards, _s=secs):
                            SUM_RUN['t0'] = time.time()
                        DIRECTOR.hold_next(secs * len(cards) + 0.5, go)
                    else:
                        SUM_RUN.update(key=key, cards=cards, texts=job.get('texts'), secs=secs, t0=time.time())
                    director.dlog('summary %s: %d cards, %.0f s each' % (key, len(cards), secs))
                    reply = {'started': True}
                else:
                    reply = {'started': False}
            elif action == 'summary':
                # The HUD page says what summary cards it is showing (or
                # that none is): relayed to the commentator page by /clock.
                cards = job.get('cards')
                SUMMARY['cards'] = cards if isinstance(cards, list) and cards else None
                SUMMARY['at'] = time.time()
            elif action == 'goto':
                try:
                    DIRECTOR.goto(int(job.get('n')))
                except (TypeError, ValueError):
                    ok, msg = False, 'bad request'
            else:
                why = str(job.get('why') or 'stopped')[:120]
                print('  director stopped: %s' % why)
                DIRECTOR.stop(why)
            self._send(200, json.dumps(dict(reply, ok=ok, message=msg)).encode())
            return
        if path == '/logo':
            n = int(self.headers.get('Content-Length', 0))
            try:
                job = json.loads(self.rfile.read(n) or b'{}')
                ok, msg = logo_action(job if isinstance(job, dict) else {})
            except (ValueError, OSError) as e:
                ok, msg = False, str(e)
            st = logo_state() if ok else {}
            self._send(200, json.dumps(dict(st, ok=ok, message=msg)).encode())
            return
        if path == '/profiles':
            n = int(self.headers.get('Content-Length', 0))
            try:
                job = json.loads(self.rfile.read(n) or b'{}')
                ok, msg = profile_action(job.get('action'), job.get('name'))
            except (ValueError, AttributeError, OSError) as e:
                ok, msg = False, str(e)
            self._send(200, json.dumps(dict(profiles_state(), ok=ok, message=msg)).encode())
            return
        if path == '/cameras':
            # The whole set-up, from the page's Director cameras box.
            n = int(self.headers.get('Content-Length', 0))
            try:
                conf = json.loads(self.rfile.read(n) or b'{}')
                assert isinstance(conf, dict)
                conf = {'classes': dict(conf.get('classes') or {}),
                        'tracks': dict(conf.get('tracks') or {})}
                director.set_config(conf)
                if CAMERAS_PATH:
                    with open(CAMERAS_PATH, 'w', encoding='utf-8') as f:
                        json.dump(conf, f, indent=1)
                self._send(200, json.dumps(dict(cameras_state(), ok=True)).encode())
            except (ValueError, AssertionError, TypeError, OSError) as e:
                self._send(200, json.dumps({'ok': False, 'message': str(e)}).encode())
            return
        if path == '/rf2':
            n = int(self.headers.get('Content-Length', 0))
            try:
                job = json.loads(self.rfile.read(n) or b'{}')
            except ValueError:
                job = {}
            ok, msg = rf2_remote(job if isinstance(job, dict) else {})
            self._send(200, json.dumps({'ok': ok, 'message': msg}).encode())
            return
        if path == '/prefs':
            # The page's settings, for the ini beside the exe -- see
            # ini_save in hudplayer. The page sends its whole prefs object
            # and the file is rewritten from it every time.
            n = int(self.headers.get('Content-Length', 0))
            try:
                prefs = json.loads(self.rfile.read(n) or b'{}')
            except ValueError:
                self._send(400, b'{"ok":false}')
                return
            if on_prefs is not None and isinstance(prefs, dict):
                try:
                    on_prefs(prefs)
                except Exception as e:
                    self._send(200, json.dumps(
                        {'ok': False, 'message': str(e)}).encode())
                    return
            self._send(200, b'{"ok":true}')
            return
        if path != '/render':
            self._send(404, b'{}')
            return

        n = int(self.headers.get('Content-Length', 0))
        job = json.loads(self.rfile.read(n) or b'{}')

        # "running" only counts if something is actually running. A job that
        # died without tidying up would otherwise refuse every export after
        # it for the rest of the session.
        alive = Handler.job is not None and Handler.job.is_alive()
        if get_state()['state'] == 'running' and alive:
            self._send(200, b'{"ok":false,"message":"already rendering"}')
            return

        start = float(job.get('from', 0))
        end = float(job.get('to', 0))
        height = int(job.get('height', 1440))
        fps = int(job.get('fps', 60))

        # Named for what it contains: the session, and the stretch of it the
        # clip covers, written the way the clock on the player reads it.
        # The units are spelled out rather than punctuated: a colon is not
        # legal in a Windows filename, and a bare "00-42" reads as a range
        # rather than a time. Two exports from one recording must not
        # overwrite each other.
        def stamp(t):
            t = max(0, int(round(t)))
            return '%02dm%02ds' % (t // 60, t % 60)
        codec = job.get('codec', 'prores')
        mbps = int(job.get('mbps', 60))
        quality = int(job.get('quality', 9))
        page_prefs = job.get('prefs') or None
        ext = 'webm' if codec == 'vp9' else 'mov'
        # The page may name a folder; otherwise the one the player was
        # started with. Burying exports inside the rF2 install was a bad
        # default -- they belong somewhere you would go looking for them.
        where = (job.get('outDir') or '').strip() or self.out_dir
        try:
            os.makedirs(where, exist_ok=True)
        except OSError as e:
            self._send(200, json.dumps(
                {'ok': False, 'message': 'cannot write to %s: %s' % (where, e)}
            ).encode())
            return
        out = os.path.join(where, '%s from %s to %s %dp.%s'
                           % (self.out_base, stamp(start), stamp(end),
                              height, ext))
        set_state(state='running', percent=0, cancel=False, message='starting...')
        url = 'http://127.0.0.1:%d/%s' % (self.port, self.html_name)
        Handler.job = threading.Thread(
            target=render,
            args=(url, out, start, end, height, fps, codec,
                  mbps, quality, None, page_prefs),
            daemon=True)
        Handler.job.start()
        self._send(200, b'{"ok":true}')


# Changes each time the player starts. The pages poll /clock; when this
# changes under them (Open another race... restarted the player with a
# different race) they load again, OBS's too, with nobody to click.
RUN_ID = '%x' % int(time.time() * 1000)


def _jokes():
    """jokes.json beside the player as JSON text for the page, or 'null'.
    A file that does not parse is reported once per change and left out."""
    base = os.path.dirname(INI_FILE) if INI_FILE else os.path.dirname(os.path.abspath(__file__))
    p = os.path.join(base, 'jokes.json')
    try:
        with open(p, encoding='utf-8') as f:
            data = json.load(f)
        return json.dumps(data, ensure_ascii=False).replace('</', '<\\/')
    except FileNotFoundError:
        return 'null'
    except (OSError, ValueError) as e:
        if _jokes.bad != (p, str(e)):
            _jokes.bad = (p, str(e))
            print('  ! jokes.json not used: %s' % e)
        return 'null'


_jokes.bad = None


def _control_extra():
    out = {'port': Handler.port, 'url': 'http://127.0.0.1:%d/%s' % (Handler.port, Handler.html_name)}
    try:
        out['director'] = dict(DIRECTOR.status)
    except Exception:
        pass
    try:
        out['rf2'] = {'ready': bool(_ready.get('ok')), 'why': _ready.get('why')}
    except Exception:
        pass
    return out


control.extra_state = _control_extra


def serve(html_text, out_dir, out_base, port=8749):
    """Starts the server and returns its URL. Runs until the process ends."""
    Handler.html = html_text.encode('utf-8')
    Handler.out_dir = out_dir
    Handler.out_base = out_base
    # http.server binds with SO_REUSEADDR, and on Windows that lets a SECOND
    # copy bind a port that is already being listened on. Two SkrHudPlayers
    # then share 8749, each answering some of the requests, and the step to
    # the next port below never happens. Exclusive, so the second copy fails
    # to bind and moves on to 8750 as intended.
    class _Server(ThreadingHTTPServer):
        allow_reuse_address = False

    for attempt in range(20):
        try:
            httpd = _Server(('127.0.0.1', port + attempt), Handler)
            break
        except OSError:
            continue
    else:
        raise SystemExit('could not open a local port for the exporter')

    Handler.port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    threading.Thread(target=_focus_poll, daemon=True).start()
    threading.Thread(target=_ready_poll, daemon=True).start()
    return 'http://127.0.0.1:%d/%s' % (Handler.port, Handler.html_name)
