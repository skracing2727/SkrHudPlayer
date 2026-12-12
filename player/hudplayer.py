"""Build a self-contained HTML player for a recorded session and open it.

    python hudplayer.py                      pick from a list
    python hudplayer.py --newest             skip the picker, use the newest
    python hudplayer.py <file.skrrec>        that one
    python hudplayer.py <file.Vcr>           a race replay, timing and all,
                                             with no recording needed
    python hudplayer.py --list               what is on disk
    python hudplayer.py <file> --no-open     do not launch the browser
    python hudplayer.py <file> --out DIR     where exports are written
    python hudplayer.py <file> --no-serve    write a standalone .html instead
                                             (no export button -- see below)
    python hudplayer.py <file> --decimate 2  every 2nd frame, for a long race
    python hudplayer.py <file> --logo x.png  use this logo
    python hudplayer.py <file> --no-logo     no logo at all
    python hudplayer.py <file> --overlay rf2 which overlay to serve: skr
                                             (the HUD), rf2 (rF2's own
                                             broadcast overlay, see
                                             overlayfeed) or both
    python hudplayer.py <file> --no-elevate  do not ask for administrator
                                             rights (the packed exe asks)

The output is ONE .html file with the data embedded, so it opens by double
click with no server and no CORS argument, and can be moved or kept.

THE TIMING comes from the .skrrec the recorder plugin wrote, or -- for a
race nobody recorded -- straight from rF2's own .Vcr replay (see vcrdecode).
The picker offers both, and says which a race has. The recording is the
default when there is one: it carries tyre compounds and penalties, which
have not been found in the replay.

THE TRACK MAP comes first from the track's own AI path (the .aiw in the
installed track's .mas, see trackaiw.py -- exact outline, pit lane and sector
lines, cached in workiwcache). Without one, it comes from the paired .Vcr
replay when one can be found: the
replay carries world coordinates, so the outline is traced from the session
itself and works for any track. A TinyPedal SVG is used when the .Vcr cannot
be read -- it is faster, but it only exists for tracks somebody has already
made one for, so it is the fallback and not the source.
"""
import base64
import bisect
import datetime
import json
import math
import mimetypes
import os
import re
import shutil
import subprocess
import struct
import sys
import threading
import time
import webbrowser
import control
import warnings
# Harmless: tkinter windows (progress, start) are made on worker threads.
warnings.filterwarnings('ignore', message='.*Tcl interpreter.*')

import director
import exporter
import overlayfeed
import skrrec
import vcrmap

# ---------------------------------------------------------------- finding rF2
#
# Nothing here is hardcoded to one machine. The search runs cheapest first and
# stops as soon as it finds a real install, so the common case costs nothing
# and the rare one still works:
#
#   1. an SKR_RF2 environment variable, if somebody wants to force it
#   2. the usual Steam location on each fixed drive
#   3. Steam's own libraryfolders.vdf, which lists every library the user has
#      added -- this is the one that finds a game moved to another drive
#   4. a bounded walk of each drive, looking for the Bin64\rFactor2.exe that
#      only a real install has
#
# The result is cached in a file next to the exe, so the expensive step
# happens at most once.
CACHE = None


def _candidate_roots():
    env = os.environ.get('SKR_RF2')
    if env:
        yield env

    drives = ['%s:\\' % chr(c) for c in range(ord('C'), ord('Z') + 1)
              if os.path.exists('%s:\\' % chr(c))]

    for d in drives:
        yield os.path.join(d, r'Program Files (x86)\Steam\steamapps\common\rFactor 2')
        yield os.path.join(d, r'Program Files\Steam\steamapps\common\rFactor 2')
        yield os.path.join(d, r'SteamLibrary\steamapps\common\rFactor 2')
        yield os.path.join(d, r'Games\SteamLibrary\steamapps\common\rFactor 2')

    # Steam keeps the authoritative list of libraries here. Parsed loosely on
    # purpose: the file is a bespoke format and only the quoted paths matter.
    for d in drives:
        for vdf in (os.path.join(d, r'Program Files (x86)\Steam\steamapps\libraryfolders.vdf'),
                    os.path.join(d, r'Program Files\Steam\steamapps\libraryfolders.vdf')):
            if not os.path.exists(vdf):
                continue
            try:
                with open(vdf, encoding='utf-8', errors='replace') as f:
                    for line in f:
                        if '"path"' not in line:
                            continue
                        parts = line.split('"')
                        if len(parts) >= 4:
                            yield os.path.join(parts[3].replace('\\\\', '\\'),
                                               r'steamapps\common\rFactor 2')
            except OSError:
                pass


def _is_rf2(root):
    return bool(root) and os.path.exists(os.path.join(root, 'Bin64', 'rFactor2.exe'))


def _deep_search(status=None):
    """Last resort: walk each drive, but only a few levels down. A full walk
    of a modern drive takes minutes; an install is never twenty levels deep."""
    for c in range(ord('C'), ord('Z') + 1):
        drive = '%s:\\' % chr(c)
        if not os.path.exists(drive):
            continue
        if status:
            status('searching %s ...' % drive)
        for dirpath, dirnames, _ in os.walk(drive):
            depth = dirpath.rstrip('\\').count(os.sep)
            if depth > 6:
                dirnames[:] = []
                continue
            # Skip the places an install never is, so the walk stays quick.
            dirnames[:] = [d for d in dirnames
                           if not d.startswith('$') and
                           d.lower() not in ('windows', 'system volume information',
                                             'appdata', 'node_modules', '.git')]
            if 'rFactor 2' in dirnames:
                cand = os.path.join(dirpath, 'rFactor 2')
                if _is_rf2(cand):
                    return cand
    return None


def find_rf2(status=None, allow_deep=True):
    global CACHE
    if CACHE and _is_rf2(CACHE):
        return CACHE

    cache_file = os.path.join(HERE, 'rf2path.txt')
    if os.path.exists(cache_file):
        try:
            with open(cache_file, encoding='utf-8') as f:
                cached = f.read().strip()
            if _is_rf2(cached):
                CACHE = cached
                return cached
        except OSError:
            pass

    for root in _candidate_roots():
        if _is_rf2(root):
            CACHE = root
            break
    else:
        CACHE = _deep_search(status) if allow_deep else None

    if CACHE:
        try:
            with open(cache_file, 'w', encoding='utf-8') as f:
                f.write(CACHE)
        except OSError:
            pass
    return CACHE


def rf2_dirs(status=None):
    """(recordings, replays, trackmaps). Falls back to the usual place so the
    error messages still name something sensible when nothing is found."""
    root = find_rf2(status) or r'C:\Program Files (x86)\Steam\steamapps\common\rFactor 2'
    svg = r'C:\Program Files (x86)\TinyPedal\trackmap'
    for c in range(ord('C'), ord('Z') + 1):
        guess = '%s:\\Program Files (x86)\\TinyPedal\\trackmap' % chr(c)
        if os.path.isdir(guess):
            svg = guess
            break
    return (os.path.join(root, r'UserData\Log\SkrRecordings'),
            os.path.join(root, r'UserData\Replays'),
            svg)


RECDIR, REPLAYDIR, SVGDIR = '', '', ''
SERVER_XML = None      # the server results file picked for this race, if any
PAIRED_VCR = None      # the race's replay file, when there is one
REPLAY_SRC = None      # the replay a race was read from, when read from one


# Two different directories once this is packed into an exe, and confusing
# them is the classic frozen-app bug: the template and the logo are BUNDLED
# (unpacked to a temp dir at run time), while anything written goes next to
# the exe itself.
FROZEN = getattr(sys, 'frozen', False)
BUNDLE = getattr(sys, '_MEIPASS', None) or os.path.dirname(os.path.abspath(__file__))
HERE = (os.path.dirname(sys.executable) if FROZEN
        else os.path.dirname(os.path.abspath(__file__)))

TEMPLATE = os.path.join(BUNDLE, 'hud_template.html')


def recordings():
    if not os.path.isdir(RECDIR):
        return []
    out = [os.path.join(RECDIR, f) for f in os.listdir(RECDIR)
           if f.lower().endswith('.skrrec')]
    return sorted(out, key=os.path.getmtime, reverse=True)


def replays():
    """{normcased path: (path, write time)} for every replay on disk. Built
    once for the whole picker: pairing a few hundred recordings against a
    few hundred replays one listing each was most of the picker's start."""
    out = {}
    if not os.path.isdir(REPLAYDIR):
        return out
    for f in os.listdir(REPLAYDIR):
        if not f.lower().endswith('.vcr'):
            continue
        p = os.path.join(REPLAYDIR, f)
        try:
            out[os.path.normcase(p)] = (p, os.path.getmtime(p))
        except OSError:
            pass
    return out


def replay_track_differs(rec_path, vcr):
    """True when a recording is plainly of another track than the replay it
    is named after. The recorder names its file after the newest replay when
    a session ends, so watching a Trembling Mountain replay right after a
    split named that recording "24 Hours of Spa ... part 2" (2026-12-03).
    Compared with the track in the replay's header; unknown means no."""
    try:
        track = (skrrec.read_header(rec_path).get('track') or '').strip()
    except Exception:
        return False
    if not track:
        return False
    try:
        import vcrsplit
        with vcrsplit._open_raw(vcr) as f:
            head = f.read(1 << 20)
        m = (re.search(rb'Layout\s*=\s*"?([^"\r\n]+)', head)
             or re.search(rb'TrackName\s*=\s*"?([^"\r\n]+)', head))
        if not m:
            return False
        vt = m.group(1).decode('latin-1').strip()
    except Exception:
        return False
    norm = lambda t: re.sub(r'[^a-z0-9]', '', t.lower())
    return bool(vt) and norm(vt) != norm(track) and norm(track) not in norm(vt) and norm(vt) not in norm(track)


def find_replay(rec_path, index=None):
    """The .Vcr for this recording. The recorder renames a recording to the
    replay's own base name when it closes, so an exact match is both the
    common case and the certain one; failing that, nearest by write time."""
    if index is None:
        index = replays()
    base = os.path.splitext(os.path.basename(rec_path))[0]
    exact = index.get(os.path.normcase(os.path.join(REPLAYDIR, base + '.Vcr')))
    if exact and not replay_track_differs(rec_path, exact[0]):
        return exact[0]

    try:
        when = os.path.getmtime(rec_path)
    except OSError:
        return None
    # Nearest by time only for a replay of the same track: a split piece or
    # a copy written at the same moment (2026-12-03: a Trembling Mountain
    # recording took the 24 h Spa "part 2" written two minutes later) is not
    # this race. Split pieces are never matched by time at all.
    try:
        track = (skrrec.read_header(rec_path).get('track') or '').strip()
    except Exception:
        track = ''
    norm = lambda t: re.sub(r'[^a-z0-9]', '', t.lower())
    best, best_gap = None, 240.0
    for p, m in index.values():
        name = os.path.splitext(os.path.basename(p))[0]
        if ' part ' in name:
            continue
        if track:
            mm = SESSION_IN_NAME.search(name)
            if norm(name[:mm.start()] if mm else name) != norm(track) and not norm(name).startswith(norm(track)):
                continue
        gap = abs(m - when)
        if gap < best_gap:
            best, best_gap = p, gap
    return best


# The session code rF2 puts in a replay's file name, "<track> R1 25.Vcr".
# The same pattern as vcrdecode.SESSION_IN_NAME, repeated here so that
# listing races does not load numpy.
SESSION_IN_NAME = re.compile(r'\s+(P\d+|Q\d+|R\d+|WU)\s+\d+(\s.*)?$', re.I)
# Smaller than this, a race replay is an aborted start or an empty server.
MIN_REPLAY = 500_000


def replay_session(path):
    """'R1', 'Q1', 'WU'... from the file name, or None for a renamed replay."""
    m = SESSION_IN_NAME.search(os.path.splitext(os.path.basename(path))[0])
    return m.group(1).upper() if m else None


def race_replay(path):
    """Can the timing be read from this replay? Races only -- the running
    order is rebuilt from race distance, which means nothing in practice or
    qualifying. Judged by rF2's own file name; a renamed replay has no code
    and is let through, and opening it says so if it is not a race."""
    code = replay_session(path)
    return code is None or code.startswith('R')


def races():
    """What the picker offers, newest first, as (time, recording, replay)
    with either side possibly None: every recording with the replay it pairs
    with, then every race replay no recording claimed -- the races that can
    only be opened from the replay."""
    index = replays()
    out, claimed = [], set()
    for r in recordings():
        rp = find_replay(r, index)
        if rp:
            claimed.add(os.path.normcase(rp))
        try:
            out.append((os.path.getmtime(r), r, rp))
        except OSError:
            pass
    for key, (p, m) in index.items():
        if key in claimed or not race_replay(p):
            continue
        try:
            if os.path.getsize(p) < MIN_REPLAY:
                continue
        except OSError:
            continue
        out.append((m, None, p))
    out.sort(key=lambda e: e[0], reverse=True)
    return out


def tinypedal_svg(track):
    """The TinyPedal map for this track, as text, or None."""
    svg_path = os.path.join(SVGDIR, track + '.svg')
    if not os.path.exists(svg_path):
        return None
    with open(svg_path, encoding='utf-8', errors='replace') as f:
        return f.read()


def pit_trace(runs, min_len=120.0, track=None):
    """vcrdecode.pit_trace: one copy of it."""
    import vcrdecode
    return vcrdecode.pit_trace(runs, min_len, track)


def _pit_collect(*a):
    import vcrdecode
    return vcrdecode._pit_collect(*a)


def _pit_runs_done(*a):
    import vcrdecode
    return vcrdecode._pit_runs_done(*a)


def rec_map(frames):
    """The track map from the recording itself (recorder 26.11.30.3 on stores
    each car's world x/z), made the way rF2SkrOverlay's TrackMap records its
    maps -- the same method TinyPedal uses:

      * ONE car's ONE clean lap: started at the line (lap distance under
        200 m, out of the pits), no pit visit during it, finished by the lap
        counter going up by one, covering the lap (first point under 100 m,
        last over track length - 150 m);
      * a point every 2 m of FORWARD progress only, so a spin that rolls the
        distance back cannot fold the line; a jump over 150 m drops the lap;
      * each point stored as world (x, -z) -- TinyPedal's convention -- with
        its lap distance beside it.

    Of all the cars' clean laps, the fastest is used (the cleanest line).
    Cars are then placed by lap distance along that same list, scaled by
    map length / rF2's track length, exactly as the overlay's PlaceByLapDist.
    (map dict, None) or (None, reason)."""
    if not frames or not any(c.get('pos') for c in frames[len(frames) // 2]['cars']):
        return None, 'recording has no car positions (recorder before 26.11.30.3)'
    game_len = next((f.get('trackLength') for f in reversed(frames) if f.get('trackLength')), 0)
    if not game_len:
        return None, 'no track length in the recording'
    laps = {}            # car id -> state of the lap being recorded
    best = None          # (lap time, points, dists)
    pit_runs, in_pit = [], {}     # the pit lane: each car's visits, entry to exit
    for f in frames:
        for c in f['cars']:
            p = c.get('pos')
            if p is None:
                continue
            cid, d = c['id'], c['lapDist']
            _pit_collect(f['et'], cid, bool(c['inPits']), (p[0], -p[1], d),
                         in_pit, pit_runs)
            r = laps.get(cid)
            if r is None or c['laps'] != r['laps']:
                if r is not None and r['active'] and c['laps'] == r['laps'] + 1:
                    dist = r['dist']
                    spans = (len(dist) >= 50 and dist[0] < 100.0
                             and dist[-1] > game_len - 150.0)
                    t = c.get('lastLap') or 0.0
                    if spans and not r['pit'] and t > 0 and (best is None or t < best[0]):
                        best = (t, r['map'], dist)
                laps[cid] = r = {'laps': c['laps'], 'map': [], 'dist': [], 'last': -1.0,
                                 'active': 0.0 <= d < 200.0 and not c['inPits'],
                                 'pit': bool(c['inPits'])}
            if c['inPits']:
                r['pit'] = True
            if not r['active']:
                continue
            if r['last'] >= 0.0 and abs(d - r['last']) > 150.0:
                r['active'] = False
                continue
            if r['last'] < 0.0 or d - r['last'] >= 2.0:
                r['map'].append((p[0], -p[1]))
                r['dist'].append(d)
                r['last'] = d
    if best is None:
        return None, 'no car has driven a clean lap yet'
    t, pts, dist = best
    # Length as the overlay works it out: the lap's own span plus the
    # closing step from its last point back to its first.
    close = ((pts[0][0] - pts[-1][0]) ** 2 + (pts[0][1] - pts[-1][1]) ** 2) ** 0.5
    length = (dist[-1] - dist[0]) + close
    xs, zs = [q[0] for q in pts], [q[1] for q in pts]
    return {
        'points': [[round(x, 2), round(z, 2)] for x, z in pts],
        'dist': [round(v, 2) for v in dist],
        'length': round(length, 2),
        'gameLength': round(game_len, 2),     # lap distances are scaled by length / this
        'offset': 0.0,
        'closed': True,
        'source': 'recording',
        'pit': pit_trace(_pit_runs_done(in_pit, pit_runs), track=[[x, z] for x, z in pts]),
        'lapTime': round(t, 3),
        'extent': [round(min(xs), 1), round(min(zs), 1), round(max(xs), 1), round(max(zs), 1)],
    }, None


def aiw_map(rec):
    """The track's own AI path from its installed .mas (trackaiw, a port of
    rF2SkrOverlay's TrackAiw): (map dict, note) or (None, reason). Tried
    before any map traced from the replay or the recording, as the overlay
    does since 2026-12-03."""
    import trackaiw
    frames = rec.get('frames') or []
    track = (rec.get('header') or {}).get('track') or ''
    game_len = next((f.get('trackLength') for f in reversed(frames) if f.get('trackLength')), 0)
    try:
        return trackaiw.load(track, game_len or 0, find_rf2(),
                             os.path.join(HERE, 'work', 'aiwcache'))
    except Exception as e:
        return None, 'AI path could not be read: %s: %s' % (type(e).__name__, e)


def track_map(rec, rec_path, quiet=False, progress=None):
    """(map dict or None, svg text or None, note)."""
    m, why = aiw_map(rec)
    if m:
        return m, None, why
    frames = rec['frames']
    ncars = max((len(f['cars']) for f in frames), default=0)
    vcr = find_replay(rec_path)

    if vcr and ncars:
        try:
            # The track length rF2 itself reports is passed in so the traced
            # path can be cut at one lap. Without it the trace is however far
            # that car got -- measured at 3817m and 7715m against a real lap
            # of 2838.5m -- and since dots are placed by lap distance against
            # the path's length, EVERY dot then sits at the wrong point.
            # A mid-session frame is the reference, not the first: on the
            # grid the whole field is bunched within a few car lengths, and
            # cars that are all in the same place cannot say where the
            # start/finish line is.
            ref = frames[len(frames) // 2]
            m, err = vcrmap.build(
                vcr, ncars,
                track_length=ref.get('trackLength') or None,
                ref_lapdist={c['id']: c['lapDist'] for c in ref['cars']},
                rec_frames=frames,
                ids=list(rec['roster'].keys()),
                progress=progress)
            if m:
                if m.get('source') == 'paired':
                    note = ('map measured from %s: %d samples over a %.0fm lap, '
                            '%.0f%% covered, fit %.1fm%s'
                            % (os.path.basename(vcr), m['samples'], m['length'],
                               m['coverage'], m['fit'],
                               ', lined up by time' if m.get('timed')
                               else ' at %.1f replay fps' % m['fps']))
                else:
                    note = 'map traced from %s (%d frames, %.0fm%s%s)' % (
                        os.path.basename(vcr), m['frames'], m['traced'],
                        ' of a %.0fm lap' % ref['trackLength'] if m.get('trimmed') else '',
                        '' if m['closed'] else ', lap not closed')
                return m, None, note
            note = 'replay found but no map: %s' % err
        except Exception as e:
            note = 'replay could not be read: %s: %s' % (type(e).__name__, e)
    else:
        note = 'no paired replay found'

    m, why = rec_map(frames)
    if m:
        return m, None, note + '; map from the recording\'s own car positions'
    return None, None, note + '; no map (%s)' % why


DEFAULT_LOGO = ''      # none is bundled: load your own on the page


def logo_asset(path):
    """(raw svg text, data URI) -- exactly one of them, or (None, None).

    An SVG is INLINED rather than turned into a data URI: an <img> pointing
    at an SVG needs intrinsic dimensions to size itself, and a data URI does
    not reliably supply them -- the mark loaded but measured zero high.
    Inline it is also genuinely resolution-free at any size the slider
    reaches. A raster logo has real dimensions, so it goes in as a URI and
    the file stays self-contained either way.
    """
    if not path or not os.path.exists(path):
        return None, None
    if path.lower().endswith('.svg'):
        with open(path, encoding='utf-8', errors='replace') as f:
            return f.read(), None
    mime, _ = mimetypes.guess_type(path)
    if not mime:
        mime = 'image/png'
    with open(path, 'rb') as f:
        return None, 'data:%s;base64,%s' % (
            mime, base64.b64encode(f.read()).decode('ascii'))


def describe(path):
    """One line for the picker. Everything here has to survive a file whose
    header was never stamped, which is most of them."""
    name = os.path.basename(path)
    when = datetime.datetime.fromtimestamp(os.path.getmtime(path))
    size = os.path.getsize(path)
    h = None
    try:
        h = skrrec.read_header(path)
    except Exception:
        pass

    track = h['track'] if h else '?'
    sess = h['sessionName'] if h else '?'

    # frameCount and durationSeconds are stamped only by a v3 recorder that
    # closed cleanly, so they are zero on plenty of perfectly good files.
    # File SIZE always tells the truth about whether anything was captured.
    if h and h['durationSeconds'] > 0:
        length = '%d:%02d' % (int(h['durationSeconds']) // 60,
                              int(h['durationSeconds']) % 60)
    else:
        length = '%.1f MB' % (size / 1e6)

    # A recording with a single frame in it is a few kilobytes. Saying so in
    # the menu beats picking one and finding an empty HUD.
    flag = '   -- looks empty' if size < 20000 else ''

    return '%s   %-8s  %-22s  %8s%s' % (
        when.strftime('%Y-%m-%d %H:%M'), sess, track[:22], length, flag)


def describe_replay(path):
    """One picker line for a race known only from its replay, laid out like
    describe()'s. Size stands in for length: the replay's own duration is
    behind a decompress, and a picker should not stop to do one per row."""
    name = os.path.splitext(os.path.basename(path))[0]
    when = datetime.datetime.fromtimestamp(os.path.getmtime(path))
    code = replay_session(path)
    m = SESSION_IN_NAME.search(name)
    track = name[:m.start()] if m else name
    return '%s   %-8s  %-22s  %8s' % (
        when.strftime('%Y-%m-%d %H:%M'), 'Race' if code else '?', track[:22],
        '%.0f MB' % (os.path.getsize(path) / 1e6))


def race_label(entry):
    _, rec, vcr = entry
    if not rec:
        return describe_replay(vcr) + '   replay only'
    tag = '   recording + replay' if vcr and race_replay(vcr) else '   recording'
    return describe(rec) + tag


# Shown in the start-up window's title. Bump on every build: YY.MM.DD.n.
VERSION = '2026.12.06.37'


OVERLAYS = (('skr', 'SKR HUD -- SkrHudPlayer\'s own tower, battle bar and map'),
            ('rf2', 'rF2 broadcast overlay -- the game\'s own overlay and control '
                    'panel, following the replay'),
            ('both', 'Both'))


def live_map(rec, live_path):
    """A live race has no replay file yet to measure its map from, so it
    borrows one: the newest other recording of the same track that has its
    replay (the practice or qualifying just before, usually). The track's
    own AI path, when installed, comes before both."""
    m, why = aiw_map(rec)
    if m:
        return m, None, 'live: ' + why
    m, why = rec_map(rec['frames'])
    if m:
        return m, None, 'live: map from the recording\'s own car positions'
    track = (rec.get('header') or {}).get('track') or ''
    keys = {track.lower(), track.replace(' ', '_').lower()}
    tried = 0
    for p in recordings():
        if os.path.normcase(p) == os.path.normcase(live_path):
            continue
        base = os.path.basename(p).lower()
        if not any(k and base.startswith(k) for k in keys):
            continue
        if not find_replay(p):
            continue
        tried += 1
        try:
            other = skrrec.read(p)
            m, svg, note = track_map(other, p)
            if m:
                return m, None, 'live: map from %s' % os.path.basename(p)
        except (Exception, SystemExit):
            pass
        if tried >= 4:
            break
    return None, None, 'live: no earlier session of this track with a replay; no map'


_LIVE_READ = {}
# rF2's replay of the session in progress, read as rF2 writes it (tested
# 2026-12-01 at VIR: 0.5-2.5 s behind the race). The file is
# UserData\Replays\_vcr<n>.tmp: a short "//[[gMb..." banner, no driver
# list, plain (not gzip), then the same tick stream as a finished .Vcr --
# car slots there are the recording's car ids. Read on from where the last
# refresh stopped; only its impacts are used (they name the other car,
# which telemetry does not).
_LIVE_TMP = {}


def _tmp_ticks_ok(d, o, want=20):
    last = -1.0
    for _ in range(want):
        if o + 6 > len(d):
            return False
        t, n = struct.unpack_from('<fH', d, o)
        # Not strictly in time order: car 104 (not a driver -- the parked
        # safety car?) writes ticks on a clock of its own, from 0, between
        # everyone else's (seen at VIR, 2026-12-01).
        if not (-1 < t < 1e6) or not 0 < n <= 1024:
            return False
        p = o + 6
        for _ in range(n):
            # The low 3 bits of byte 3 vary between replays (5 races, 0
            # practice, 2 an online qualifying): not checked, as in the
            # overlay (26.12.02.3).
            if p + 5 > len(d):
                return False
            p += 5 + (d[p + 1] | ((d[p + 2] & 1) << 8))
        o = p
    return True


def live_replay_impacts(rec_path, rec):
    """IMPACTS for a live race from rF2's replay in progress, or None when
    there is none for this session (no .tmp written in the last minute, or
    one whose clock is not this recording's)."""
    import vcrdecode
    m = _LIVE_TMP
    rdir = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(
        os.path.abspath(rec_path)))), 'Replays')
    try:
        tmps = [e for e in os.scandir(rdir) if e.name.startswith('_vcr') and e.name.endswith('.tmp')]
    except OSError:
        return None
    if not tmps:
        return None
    e = max(tmps, key=lambda x: x.stat().st_mtime)
    if time.time() - e.stat().st_mtime > 60:
        return None
    if m.get('name') != e.path or m.get('rec') != rec_path:
        m.clear()
        m.update(name=e.path, rec=rec_path, pos=None, out=[], last=None, pens={})
    try:
        # rF2 reuses the file's name: shorter than what was read is a new one.
        if m['pos'] is not None and e.stat().st_size < m['pos']:
            m.update(pos=None, out=[], last=None, pens={})
        with open(e.path, 'rb') as f:
            if m['pos'] is not None:
                f.seek(m['pos'])
            d = f.read()
    except OSError:
        return m['out'] or None
    o = 0
    if m['pos'] is None:
        o = next((s for s in range(16, 400) if _tmp_ticks_ok(d, s)), None)
        if o is None:
            return None              # too little written yet
    ids = set(rec['roster'])
    out = m['out']
    while o + 6 <= len(d):
        t, n = struct.unpack_from('<fH', d, o)
        p, whole, got = o + 6, True, []
        for _ in range(n):
            if p + 5 > len(d):
                whole = False
                break
            cid, b1, b2, b3 = d[p], d[p + 1], d[p + 2] & 0x7F, (d[p + 3] & 0xF8) | 5
            ln = b1 | ((b2 & 1) << 8)
            q = p + 5
            if q + ln > len(d):
                whole = False
                break
            if cid in ids and b3 == 0x45 and b2 == 0x22 and ln == 33:
                other = d[q + 32]
                if other in IMPACT_OBJECTS:
                    got.append((t, cid, None))
                elif other != cid and other in ids:
                    got.append((t, cid, other))
            elif cid in ids and (b3 >> 5) == 2 and (b2 >> 1) == 5 and 3 <= ln < 120:
                why = d[q + 3:q + ln].split(bytes(1))[0].decode('latin-1').strip()
                got.append(('pen', cid, (t, why)))
            p = q + ln
        if not whole:
            break                    # rF2 is still writing this tick
        for g in got:
            if g[0] == 'pen':
                m['pens'].setdefault(g[1], []).append(g[2])
            else:
                out.append(g)
        if any(d[x] in ids for x in [o + 6] if x < len(d)):
            m['last'] = max(m['last'] or 0.0, t)    # the drivers' clock, not car 104's
        o = p
    m['pos'] = (m['pos'] or 0) + o
    # This session's? Its clock must be where the recording's is.
    fr = rec['frames']
    if not fr or m['last'] is None or abs(fr[-1]['et'] - m['last']) > 60:
        return None
    return out


def _live_job(path, decimate, want_map, have, battle=None):
    """The heavy part of the live feed, run in a separate PROCESS: reading
    the whole recording and working out a race's events takes ten seconds
    late on, and done in the server's own process it held Python's lock all
    that time -- the clock went unanswered for seconds and the map's dots
    froze, then jumped. Only the frames after the first `have` come back,
    with the director's race data already worked out: what crosses back to
    the server is small, so unpacking it is quick too."""
    # The worker process lives as long as the live feed: the recording read
    # last time is kept and only what rF2 has added since is read now.
    rec = skrrec.read(path, _LIVE_READ)
    n = len(rec['frames'])
    if not n:
        return None
    # rF2's own impacts from its replay in progress, when it can be read;
    # otherwise race_events falls back to the recorder's.
    global IMPACTS
    try:
        IMPACTS = live_replay_impacts(path, rec)
    except (OSError, struct.error, ValueError):
        IMPACTS = None
    # And from the same replay in progress: the penalties' reasons -- for
    # everyone's car, online too. Only when it is this session's replay.
    if _LIVE_TMP.get('rec') == path and _LIVE_TMP.get('last') is not None and rec['frames']             and abs(rec['frames'][-1]['et'] - _LIVE_TMP['last']) <= 60:
        rec['_vcrPens'] = {k: list(v) for k, v in (_LIVE_TMP.get('pens') or {}).items()}
    total = len(rec['frames'][::decimate] if decimate > 1 else rec['frames'])
    start = have if have <= total else 0
    pl = payload(rec, None, None, decimate, None, None, battle, start)
    live = {k: pl[k] for k in ('frames', 'events', 'pitStops', 'flags', 'lights', 'damage', 'damageTele', 'results',
                               'sectors', 'roster', 'tyres', 'meta', 'stints')}
    live['version'] = n
    # Only the battles of the battle settings in use (gap, for at least,
    # same battle if apart under). The full set -- one copy of every battle
    # per combination the page offers, 180 of them -- ran to 138,000 events
    # and 7 MB by 80 minutes, sent to every page on every refresh: the
    # server could not keep up and the clock went unanswered.
    if battle:
        g, mn, jn = battle
        live['events'] = [e for e in live['events'] if e[1] != 'battle' or len(e) < 11 or (
            abs(e[8] - g) < 0.01 and abs(e[9] - mn) < 0.01 and abs(e[10] - jn) < 0.01)]
    live['from'] = start            # the frames are already from here on
    m = (aiw_map(rec)[0] or rec_map(rec['frames'])[0]) if want_map else None
    drivers = {i: r.get('driver') or '' for i, r in rec['roster'].items()}
    race = director.race_info(rec['frames'], rec['roster'],
                              (rec.get('header') or {}).get('track') or '', None)
    return live, m, drivers, race


_WORKERS = []        # the live feed's process pool, ended before exiting


def stop_workers():
    """End the live feed's worker process. Left running, it holds the exe's
    unpacked files open and closing the window warns "Failed to remove
    temporary directory"."""
    for pool in _WORKERS:
        try:
            for p in list((getattr(pool, '_processes', None) or {}).values()):
                p.terminate()
                p.join(2.0)
            pool.shutdown(wait=False, cancel_futures=True)
        except Exception:
            pass


def live_feed(path, decimate, every=6.0):
    """Re-reads the recording as rF2 writes it, and hands the page (GET
    /live) and the director the race so far. Runs until the program ends.
    The work is done in a worker process (see _live_job); this thread only
    waits for it, which costs the server nothing."""
    import threading
    from concurrent.futures import ProcessPoolExecutor

    pool = ProcessPoolExecutor(max_workers=1)
    _WORKERS.append(pool)
    state = {'map': None, 'map_at': 0.0, 'frames': []}

    def run():
        while True:
            began = time.monotonic()
            try:
                want_map = time.monotonic() - state['map_at'] > 60.0
                have = len(state['frames'])
                battle = (director.BATTLE['gap'], director.BATTLE['min'], director.BATTLE['join'])
                got = pool.submit(_live_job, path, decimate, want_map, have, battle).result()
                if got:
                    live, m, drivers, race = got
                    # The frames held, plus the new ones (or all of them anew).
                    frames = state['frames'][:live.pop('from')] + live['frames']
                    state['frames'] = frames
                    live['frames'] = frames
                    if want_map:
                        state['map_at'] = time.monotonic()
                        if m:
                            state['map'] = m
                            if m.get('source') == 'aiw':     # exact: never re-traced
                                state['map_at'] = float('inf')
                    if state['map']:
                        live['map'] = state['map']
                    exporter.LIVE = live
                    exporter.EVENTS = live['events']
                    exporter.DRIVERS = drivers
                    exporter.ROSTER = live.get('roster') or {}
                    race['config'] = exporter.load_cameras() or {}
                    director.RACE.update(race)
            except Exception as e:
                print('  live: could not read the recording yet (%s)' % e)
            # Wait for the next refresh -- but a changed battle setting is
            # worked out straight away (only the setting in use is).
            while time.monotonic() - began < every:
                time.sleep(0.25)
                if (director.BATTLE['gap'], director.BATTLE['min'],
                        director.BATTLE['join']) != battle:
                    break

    threading.Thread(target=run, daemon=True).start()


# The picker's table: one row per race, with what it is sorted and filtered by.
SESSION_TYPES = ('All', 'Race', 'Qualifying', 'Practice', 'Warm-up', 'Other')


def session_type(name):
    n = (name or '').strip().lower()
    if n.startswith('r'):
        return 'Race'
    if n.startswith('q'):
        return 'Qualifying'
    if n.startswith('p'):
        return 'Practice'
    if n.startswith('w'):
        return 'Warm-up'
    return 'Other'


def race_row(entry):
    """{when, type, track, length (s or None), size (bytes), source} for one
    picker row. The length is the recorder's own, when it stamped one; a
    replay's would need a decompress, so a replay-only row has none."""
    _, rec, vcr = entry
    path = rec or vcr
    try:
        when = os.path.getmtime(path)
    except OSError:
        when = 0
    size = sum(os.path.getsize(p) for p in (rec, vcr) if p and os.path.exists(p))
    length, track, sess = None, '', ''
    if rec:
        try:
            h = skrrec.read_header(rec)
            track, sess = h.get('track') or '', h.get('sessionName') or ''
            if h.get('durationSeconds', 0) > 0:
                length = float(h['durationSeconds'])
                # The stamp is last clock minus first: a replay skipped
                # through (24 h in one jump) or time in the garage counts.
                # What was actually recorded is the frames, 5 a second.
                if h.get('frameCount'):
                    length = min(length, h['frameCount'] * 0.2)
        except Exception:
            pass
    name = os.path.splitext(os.path.basename(path))[0]
    m = SESSION_IN_NAME.search(name)
    if not track:
        track = (name[:m.start()] if m else name).replace('_', ' ')
    if not sess:
        if m:
            sess = m.group(1)
        else:
            low = name.lower()
            sess = next((k for k in ('race', 'qualifying', 'practice', 'warmup')
                         if '_%s_' % k in low), '')
        if not rec:
            sess = sess or 'Race'
    src = ('recording + replay' if rec and vcr
           else ('recording' if rec else 'replay only'))
    return {'when': when, 'type': session_type(sess), 'track': track, 'length': length,
            'size': size, 'source': src}


def bin_state(path):
    """(limit, used, off) of the Recycle Bin on this file's drive, in bytes;
    limit None when it cannot be told, off when the drive keeps nothing."""
    import ctypes
    import winreg

    class SHQUERYRBINFO(ctypes.Structure):
        _fields_ = [('cbSize', ctypes.c_uint32), ('i64Size', ctypes.c_int64),
                    ('i64NumItems', ctypes.c_int64)]
    root = os.path.splitdrive(os.path.abspath(path))[0] + '\\'
    if ctypes.windll.kernel32.GetDriveTypeW(root) != 3:      # not a fixed disk: no bin
        return None, 0, True
    q = SHQUERYRBINFO(ctypes.sizeof(SHQUERYRBINFO), 0, 0)
    if ctypes.windll.shell32.SHQueryRecycleBinW(root, ctypes.byref(q)):
        return None, 0, False
    buf = ctypes.create_unicode_buffer(64)
    if not ctypes.windll.kernel32.GetVolumeNameForVolumeMountPointW(root, buf, 64):
        return None, q.i64Size, False
    guid = buf.value[buf.value.find('{'):buf.value.find('}') + 1]
    key = r'Software\Microsoft\Windows\CurrentVersion\Explorer\BitBucket\Volume' + '\\' + guid
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as k:
            limit = winreg.QueryValueEx(k, 'MaxCapacity')[0] * 1048576
            try:
                off = bool(winreg.QueryValueEx(k, 'NukeOnDelete')[0])
            except OSError:
                off = False
    except OSError:
        return None, q.i64Size, False
    return limit, q.i64Size, off


def bin_warning(paths):
    """What deleting these would lose for good, in words; '' when nothing.
    A file over the bin's limit (or on a drive with no bin) is never kept;
    going over the limit throws out the oldest things already in the bin."""
    drives = {}
    for p in paths:
        drives.setdefault(os.path.splitdrive(os.path.abspath(p))[0].upper(), []).append(p)
    out = []
    for d, ps in drives.items():
        limit, used, off = bin_state(ps[0])
        sizes = {p: os.path.getsize(p) for p in ps if os.path.exists(p)}
        if off:
            lost = list(sizes)
        elif limit is None:
            out.append('The Recycle Bin on %s could not be checked: these files may be '
                       'deleted permanently.' % d)
            continue
        else:
            lost = [p for p in sizes if sizes[p] > limit]
        if lost:
            out.append('DELETED PERMANENTLY, the Recycle Bin on %s cannot keep them:\n%s%s' % (
                d, '\n'.join(os.path.basename(p) for p in lost[:12]),
                '\n...' if len(lost) > 12 else ''))
        kept = sum(v for p, v in sizes.items() if p not in lost)
        if kept and used + kept > limit:
            out.append('The Recycle Bin on %s does not have room (%.1f of %.1f GB used, %.1f GB '
                       'to add). Windows will PERMANENTLY delete the oldest files in it, which '
                       'can include some of these.' % (d, used / 2**30, limit / 2**30, kept / 2**30))
    return '\n\n'.join(out)


def recycle(paths):
    """Send files to the Windows Recycle Bin (they can be put back from
    there). Returns the ones that could not be moved."""
    import ctypes
    from ctypes import wintypes

    class SHFILEOPSTRUCTW(ctypes.Structure):
        _fields_ = [('hwnd', wintypes.HWND), ('wFunc', wintypes.UINT),
                    ('pFrom', wintypes.LPCWSTR), ('pTo', wintypes.LPCWSTR),
                    ('fFlags', ctypes.c_uint16), ('fAnyOperationsAborted', wintypes.BOOL),
                    ('hNameMappings', ctypes.c_void_p), ('lpszProgressTitle', wintypes.LPCWSTR)]
    failed = []
    for p in paths:
        if not p or not os.path.exists(p):
            continue
        # FO_DELETE with FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_NOERRORUI | FOF_SILENT,
        # and FOF_WANTNUKEWARNING: Windows' own warning if it cannot recycle one
        op = SHFILEOPSTRUCTW(None, 3, os.path.abspath(p) + '\0', None,
                             0x40 | 0x10 | 0x400 | 0x4 | 0x4000, False, None, None)
        if ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op)) or os.path.exists(p):
            failed.append(p)
    return failed


# ------------------------------------------------------------ replay split
#
# rF2 cannot play a replay past ~2 GiB uncompressed, so a long race is split
# into pieces that each play on their own: vcrsplit.py / vcrformat.py, copied
# from rF2SkrReplay (tested there 2026-11-30, Lausitzring R1 1 in 3 pieces).
# Pieces are "<name> part N" next to the originals, which are never changed.

def split_recordings(vcr, recdir):
    """Recordings of the same session as the replay, to split with it: the
    one of the same name, and any of the same track and session written while
    the session ran (the recorder sometimes leaves one race in two files).
    Pieces of an earlier split are left out."""
    import vcrsplit
    if not recdir or not os.path.isdir(recdir):
        return []
    base = os.path.splitext(os.path.basename(vcr))[0]
    exact = os.path.join(recdir, base + '.skrrec')
    vt = os.path.getmtime(vcr)
    try:
        import gzip
        with open(vcr, 'rb') as f:
            gz = f.read(2) == b'\x1f\x8b'
        with (gzip.open(vcr, 'rb') if gz else open(vcr, 'rb')) as f:
            hdr = vcrsplit.vf.parse_header(f.read(4 << 20))
        dur = hdr['end'] - hdr['start']
        lay = re.search(r'Layout = ([^\r\n]+)', hdr.get('rfm') or '')
        layout = lay.group(1).strip() if lay else None
    except Exception:
        dur, layout = 4 * 3600, None
    m = re.search(r'\s+(P\d+|Q\d+|R\d+|WU)\s+\d+', base, re.I)
    want = {'P': 'practice', 'Q': 'qual', 'R': 'race', 'W': 'warm'}[m.group(1)[0].upper()] if m else None
    # The track the replay itself names; else from rF2's file name. With
    # neither, only the recording of the same name: never a guess.
    track = layout or (base[:m.start()] if m else None)
    if not track:
        return [exact] if os.path.exists(exact) else []
    out = [exact] if os.path.exists(exact) else []
    lo, hi = vt - dur - 60, vt + 300
    for f in os.listdir(recdir):
        p = os.path.join(recdir, f)
        if not f.lower().endswith('.skrrec') or p == exact or ' part ' in f:
            continue
        try:
            if not lo <= os.path.getmtime(p) <= hi:
                continue
            info = vcrsplit.skrrec_info(p)
        except OSError:
            continue
        if not info:
            continue
        if want and not info[1].lower().startswith(want):
            continue
        if track and info[0].lower() != track.lower() and not f.lower().startswith(
                track.replace(' ', '_').lower()):
            continue
        out.append(p)
    return sorted(set(out), key=os.path.getmtime)


# ------------------------------------------------------------ look
#
# Light and clean, for the start window and its dialogs: white, one blue,
# Segoe UI, flat buttons. Windows' own message boxes are replaced by ui_ask /
# ui_info so every box looks the same, and the title bars are made white
# (Windows 11 otherwise tints them with the accent colour).

# rFactor 2 look: dark charcoal, white text, rF2 red.
UI_BG, UI_TEXT, UI_MUTED, UI_LINE = '#1b1d21', '#ececec', '#9aa0a8', '#34373d'
UI_ACCENT, UI_ACCENT_DARK, UI_SOFT, UI_SEL = '#e2231a', '#b81b14', '#26292e', '#4a2220'
UI_HOVER, UI_PRESS, UI_DIM = '#30333a', '#3a3d44', '#5f646c'


def ui_titlebar(w):
    """White title bar, dark title text (Windows 11; ignored elsewhere)."""
    try:
        import ctypes
        w.update_idletasks()
        hwnd = ctypes.windll.user32.GetParent(w.winfo_id()) or w.winfo_id()
        for attr, colour in ((35, 0x00211D1B), (36, 0x00ECECEC), (34, 0x003D3734)):
            v = ctypes.c_int(colour)
            ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(v), 4)
    except Exception:
        pass


def ui_style(root):
    from tkinter import ttk
    f, fb = ('Segoe UI', 10), ('Segoe UI', 10, 'bold')
    for k, v in (('*Background', UI_BG), ('*Foreground', UI_TEXT), ('*Font', 'Segoe\\ UI 10'),
                 ('*highlightBackground', UI_LINE), ('*selectBackground', UI_SEL),
                 ('*selectForeground', UI_TEXT), ('*selectColor', UI_SOFT), ('*activeBackground', UI_HOVER),
                 ('*activeForeground', UI_TEXT), ('*insertBackground', UI_TEXT), ('*troughColor', UI_SOFT), ('*TCombobox*Listbox.background', UI_BG),
                 ('*TCombobox*Listbox.selectBackground', UI_SEL),
                 ('*TCombobox*Listbox.selectForeground', UI_TEXT)):
        root.option_add(k, v)
    root.configure(bg=UI_BG)
    st = ttk.Style(root)
    try:
        st.theme_use('clam')
    except Exception:
        return
    st.configure('.', background=UI_BG, foreground=UI_TEXT, font=f, bordercolor=UI_LINE,
                 lightcolor=UI_BG, darkcolor=UI_BG, troughcolor=UI_SOFT, focuscolor=UI_ACCENT)
    st.configure('TButton', padding=(14, 6), background=UI_SOFT, relief='flat', borderwidth=1)
    st.map('TButton', background=[('disabled', UI_BG), ('pressed', UI_PRESS), ('active', UI_HOVER)],
           foreground=[('disabled', UI_DIM)], bordercolor=[('focus', UI_ACCENT)])
    for name in ('Go.TButton', 'Accent.TButton'):
        st.configure(name, background=UI_ACCENT, foreground='#ffffff', bordercolor=UI_ACCENT, font=fb)
        st.map(name, background=[('disabled', '#5a2a27'), ('pressed', UI_ACCENT_DARK),
                                 ('active', UI_ACCENT_DARK)], foreground=[('disabled', '#b0a0a0')])
    st.configure('TCheckbutton', background=UI_BG, indicatorbackground=UI_BG, indicatorforeground=UI_ACCENT)
    st.configure('TRadiobutton', background=UI_BG, indicatorbackground=UI_BG, indicatorforeground=UI_ACCENT)
    st.map('TCheckbutton', background=[('active', UI_BG)], indicatorbackground=[('selected', UI_ACCENT)],
           indicatorforeground=[('selected', '#ffffff')])
    st.map('TRadiobutton', background=[('active', UI_BG)], indicatorbackground=[('selected', UI_BG)],
           indicatorforeground=[('selected', UI_ACCENT)])
    st.configure('Big.TRadiobutton', font=('Segoe UI', 12, 'bold'))
    for name in ('TCombobox', 'TSpinbox', 'TEntry'):
        st.configure(name, fieldbackground=UI_SOFT, background=UI_SOFT, foreground=UI_TEXT, insertcolor=UI_TEXT,
                     arrowcolor=UI_MUTED, padding=(6, 3))
        st.map(name, fieldbackground=[('readonly', UI_SOFT)], selectbackground=[('readonly', UI_SOFT)],
               selectforeground=[('readonly', UI_TEXT)], bordercolor=[('focus', UI_ACCENT)])
    st.configure('Treeview', foreground=UI_TEXT, background=UI_BG, fieldbackground=UI_BG, rowheight=26, borderwidth=0)
    st.map('Treeview', background=[('selected', UI_SEL)], foreground=[('selected', UI_TEXT)])
    st.configure('Treeview.Heading', background=UI_SOFT, foreground=UI_MUTED, relief='flat',
                 font=('Segoe UI', 9, 'bold'), padding=(6, 5))
    st.map('Treeview.Heading', background=[('active', UI_HOVER)])
    st.configure('Vertical.TScrollbar', background=UI_SOFT, troughcolor=UI_BG, arrowcolor=UI_MUTED,
                 bordercolor=UI_BG, relief='flat')
    st.configure('TProgressbar', background=UI_ACCENT, troughcolor=UI_SOFT, thickness=6,
                 bordercolor=UI_SOFT, lightcolor=UI_ACCENT, darkcolor=UI_ACCENT)
    root.bind_class('Toplevel', '<Map>', lambda e: ui_titlebar(e.widget), add='+')
    root.after(0, lambda: ui_titlebar(root))


def ui_ask(title, text, parent=None, icon=None, default=None, yes='Yes', no='No'):
    """A Yes/No box in the player's own look. True for Yes."""
    return _ui_box(title, text, parent, icon == 'warning', [(no, False), (yes, True)],
                   default != 'no')


def ui_warn(title, text, parent=None):
    _ui_box(title, text, parent, True, [('OK', None)], True)


def ui_info(title, text, parent=None, warn=False):
    _ui_box(title, text, parent, warn, [('OK', None)], True)


def _ui_box(title, text, parent, warn, buttons, default_last):
    import tkinter as tk
    from tkinter import ttk
    win = tk.Toplevel(parent)
    win.title(title)
    win.configure(bg=UI_BG, padx=22, pady=18)
    win.resizable(False, False)
    if parent is not None:
        win.transient(parent)
    head = tk.Frame(win, bg=UI_BG)
    head.pack(fill='x')
    tk.Label(head, text='!' if warn else 'i', width=2, font=('Segoe UI', 12, 'bold'),
             fg='#ffffff', bg='#c2410c' if warn else UI_ACCENT).pack(side='left', anchor='n', padx=(0, 12))
    tk.Label(head, text=text, justify='left', wraplength=440, bg=UI_BG, fg=UI_TEXT,
             font=('Segoe UI', 10)).pack(side='left', fill='x')
    row = tk.Frame(win, bg=UI_BG)
    row.pack(fill='x', pady=(18, 0))
    out = {'v': buttons[0][1] if len(buttons) > 1 else None}

    def done(v):
        out['v'] = v
        win.destroy()
    btns = []
    for i, (label, value) in enumerate(reversed(buttons)):
        last = i == 0
        b = ttk.Button(row, text=label, command=lambda v=value: done(v),
                       style='Accent.TButton' if last and not (warn and len(buttons) > 1) else 'TButton')
        b.pack(side='right', padx=(8, 0))
        btns.append((value, b))
    focus = btns[0][1] if default_last else btns[-1][1]
    win.bind('<Return>', lambda e: (win.focus_get() if win.focus_get() in [b for _, b in btns]
                                    else focus).invoke())
    win.bind('<Escape>', lambda e: done(buttons[0][1] if len(buttons) > 1 else None))
    win.update_idletasks()
    if parent is not None:
        x = parent.winfo_rootx() + (parent.winfo_width() - win.winfo_width()) // 2
        y = parent.winfo_rooty() + (parent.winfo_height() - win.winfo_height()) // 3
        win.geometry('+%d+%d' % (max(0, x), max(0, y)))
    focus.focus_set()
    win.grab_set()
    win.wait_window()
    return out['v']


def pick_race(entries, overlay='skr', open_browser=True):
    """A dropdown of what is on disk, where the timing should come from,
    which overlay to serve and whether to open its pages. Returns
    (recording, replay, source, overlay, open_browser) -- source 'recording'
    or 'replay', overlay 'skr', 'rf2' or 'both' -- or None if cancelled.

    The choice of source lives HERE rather than on the page: the page is
    built around one set of timing, and switching means building it again.

    Falls back to the newest recording when there is no GUI to be had --
    a headless run should still do something sensible rather than fail.
    """
    try:
        import tkinter as tk
        from tkinter import ttk
    except Exception:
        print('  (no GUI available -- using the newest recording)')
        e = next((e for e in entries if e[1]), entries[0])
        return e[1], e[2], 'recording' if e[1] else 'replay', overlay

    # Two jobs, chosen first and big: follow the race running in rF2 now, or
    # watch a finished one. Everything that only matters to one of them is
    # shown only for it -- a live race has no race list and no choice of
    # timing (it is the recording being written), so neither is on screen.
    # The main button says what it will do.
    BLUE, GREY, RED, GREEN = UI_ACCENT, UI_MUTED, '#ff5a52', '#3fbf6f'

    def growing(p):
        try:
            return bool(p) and time.time() - os.path.getmtime(p) < 60
        except OSError:
            return False
    every = [e for e in entries if not growing(e[1])]  # finished races only

    # A recording under 20 kB has next to nothing in it (rF2 loaded a
    # session and left) -- "looks empty" in the list. Hidden unless asked.
    def empty(e):
        try:
            return bool(e[1]) and os.path.getsize(e[1]) < 20000 and not e[2]
        except OSError:
            return False
    done = list(every)
    labels = []
    chosen = {'value': None}

    root = tk.Tk()
    ui_style(root)
    root.title('SKR HUD Player ' + VERSION)
    root.configure(padx=20, pady=16)
    root.resizable(False, False)
    big = ('Segoe UI', 12, 'bold')
    small = ('Segoe UI', 9)
    try:
        ttk.Style().configure('Go.TButton', padding=(18, 7))
    except Exception:
        pass

    mode = tk.StringVar(value='live' if any(growing(e[1]) for e in entries) else 'done')

    # ---- 1. Live race
    live_box = tk.Frame(root, padx=12, pady=10, highlightthickness=2)
    live_box.grid(row=0, column=0, columnspan=3, sticky='we')
    ttk.Radiobutton(live_box, variable=mode, value='live', style='Big.TRadiobutton',
                    text='Live race', command=lambda: sync()).grid(row=0, column=0, sticky='w')
    tk.Label(live_box, text='Follow the race running in rFactor 2 right now, as it '
                            'is recorded. Run the live director from the HUD page.',
             fg=GREY, font=small, justify='left', wraplength=600).grid(
        row=1, column=0, sticky='w', padx=(22, 0))
    live_state = tk.Label(live_box, text='Checking rFactor 2...', font=small,
                          justify='left', wraplength=600)
    live_state.grid(row=2, column=0, sticky='w', padx=(22, 0), pady=(6, 0))

    # ---- 2. Finished race
    done_box = tk.Frame(root, padx=12, pady=10, highlightthickness=2)
    done_box.grid(row=1, column=0, columnspan=3, sticky='we', pady=(10, 0))
    ttk.Radiobutton(done_box, variable=mode, value='done', style='Big.TRadiobutton',
                    text='Finished race', command=lambda: sync()).grid(row=0, column=0, sticky='w')
    tk.Label(done_box, text='Watch a race that is over, from its recording or replay.',
             fg=GREY, font=small).grid(row=1, column=0, sticky='w', padx=(22, 0))
    done_body = tk.Frame(done_box)
    done_body.grid(row=2, column=0, sticky='we', padx=(22, 0), pady=(8, 0))
    # A table: click a heading to sort by it (again to reverse), the type
    # box to show only races, practice..., Delete to bin what is selected.
    rows = {id(e): race_row(e) for e in every}
    COLS = (('when', 'Date', 125), ('type', 'Type', 80), ('track', 'Track', 230),
            ('length', 'Length', 65), ('rate', 'Updates', 70), ('size', 'Size', 75),
            ('source', 'Has', 130))
    sort = {'key': 'when', 'rev': True}
    tbl = tk.Frame(done_body)
    tbl.grid(row=0, column=0, columnspan=2, sticky='we')
    box = ttk.Treeview(tbl, columns=[c[0] for c in COLS], show='headings', height=12,
                       selectmode='extended')
    for key, text, w in COLS:
        box.heading(key, text=text, command=lambda k=key: resort(k))
        box.column(key, width=w, anchor='e' if key in ('length', 'size', 'rate') else 'w',
                   stretch=key == 'track')
    sb = ttk.Scrollbar(tbl, orient='vertical', command=box.yview)
    box.configure(yscrollcommand=sb.set)
    box.grid(row=0, column=0, sticky='nsew')
    sb.grid(row=0, column=1, sticky='ns')
    # Replay fidelity (car position updates a second), measured in the
    # background from the first minutes of each replay and cached by
    # path, size and date, so only new replays cost anything.
    rate_cache_path = os.path.join(HERE, 'replay_rates.json')
    try:
        with open(rate_cache_path) as fh:
            rate_cache = json.load(fh)
    except Exception:
        rate_cache = {}

    def rate_key(p):
        st = os.stat(p)
        return '%s|%d|%d' % (p, st.st_size, int(st.st_mtime))

    for e in every:
        r = rows[id(e)]
        r['rate'] = None
        try:
            r['rate'] = rate_cache.get(rate_key(e[2])) if e[2] else None
        except OSError:
            pass

    def show_rate(e):
        try:
            for i, x in enumerate(done):
                if x is e:
                    box.set(str(i), 'rate', cell(rows[id(e)], 'rate'))
        except Exception:
            pass

    def measure_rates():
        import vcrsplit
        changed = False
        for e in list(every):
            if not e[2] or rows.get(id(e), {}).get('rate') is not None:
                continue
            try:
                k = rate_key(e[2])
                v = vcrsplit.update_rate(e[2])
            except Exception:
                continue
            if v is None:
                continue
            rate_cache[k] = rows[id(e)]['rate'] = round(v, 1)
            changed = True
            rate_ready.append(e)          # shown by the main thread (no tk here)
        if changed:
            try:
                with open(rate_cache_path, 'w') as fh:
                    json.dump(rate_cache, fh)
            except OSError:
                pass
    rate_ready = []

    def rate_poll():
        while rate_ready:
            show_rate(rate_ready.pop(0))
        try:
            root.after(500, rate_poll)
        except Exception:
            pass
    threading.Thread(target=measure_rates, daemon=True).start()
    root.after(500, rate_poll)
    hide_empty = tk.BooleanVar(value=True)
    kind = tk.StringVar(value='All')
    n_empty = sum(1 for e in every if empty(e))

    def cell(r, key):
        v = r.get(key)
        if key == 'when':
            return datetime.datetime.fromtimestamp(v).strftime('%Y-%m-%d %H:%M') if v else ''
        if key == 'length':
            return '%d:%02d' % (v // 60, v % 60) if v else ''
        if key == 'size':
            return '%.1f MB' % (v / 1e6)
        if key == 'rate':
            return '' if v is None else '%.0f/s' % v
        return v

    def sort_key(e):
        v = rows[id(e)].get(sort['key'])
        return str(v).lower() if isinstance(v, str) else (v or 0)

    def fill(*_):
        sel = box.selection()
        keep = done[int(sel[0])] if sel and done else None
        done[:] = [e for e in every if not (hide_empty.get() and empty(e)) and shown(rows[id(e)])]
        done.sort(key=sort_key, reverse=sort['rev'])
        if sort['key'] == 'length':      # rows with no length last, either way
            done.sort(key=lambda e: rows[id(e)]['length'] is None)
        box.delete(*box.get_children())
        try:
            count.configure(text='%d of %d shown' % (len(done), len(every)))
        except NameError:
            pass
        for i, e in enumerate(done):
            box.insert('', 'end', iid=str(i), values=[cell(rows[id(e)], c[0]) for c in COLS])
        for key, text, _w in COLS:
            arrow = (' \u25bc' if sort['rev'] else ' \u25b2') if key == sort['key'] else ''
            box.heading(key, text=text + arrow)
        if done:
            at = done.index(keep) if keep in done else 0
            box.selection_set(str(at))
            box.see(str(at))
        try:
            sync_source()
            go_btn.state(['!disabled'] if mode.get() == 'live' or done else ['disabled'])
        except NameError:
            pass

    def resort(k):
        sort['rev'] = (not sort['rev']) if sort['key'] == k else k in ('when', 'length', 'size')
        sort['key'] = k
        fill()

    def delete():
        from tkinter import messagebox
        sel = [done[int(i)] for i in box.selection()]
        if not sel:
            return
        # A replay can belong to two recordings (the race, and one made while
        # watching it): it goes only when every session using it goes.
        stay = {os.path.normcase(e[2]) for e in every if e[2] and e not in sel}
        files = list(dict.fromkeys(
            p for e in sel for p in (e[1], e[2])
            if p and not (p == e[2] and os.path.normcase(p) in stay)))
        if not files:
            ui_info('Delete', 'Nothing to delete: the replay is also used by a '
                                          'session that is not selected.', parent=root)
            return
        names = '\n'.join(os.path.basename(p) for p in files[:12])
        if len(files) > 12:
            names += '\n...'
        if not ui_ask(
                'Delete', 'Send %d session%s (%d file%s, %.0f MB) to the Recycle Bin?\n\n%s' % (
                    len(sel), '' if len(sel) == 1 else 's', len(files),
                    '' if len(files) == 1 else 's',
                    sum(os.path.getsize(p) for p in files if os.path.exists(p)) / 1e6,
                    names), parent=root):
            return
        # Anything that would be lost for good is asked about again, No first.
        lost = bin_warning(files)
        if lost and not ui_ask('Delete permanently?', lost + '\n\nDelete anyway?',
                                            icon='warning', default='no', parent=root):
            return
        # A small window with a bar, one file at a time, so a big batch is
        # seen to be moving (and can be stopped between files).
        win = tk.Toplevel(root)
        win.title('Deleting')
        win.transient(root)
        win.resizable(False, False)
        win.configure(padx=16, pady=12)
        stop = {'v': False}
        win.protocol('WM_DELETE_WINDOW', lambda: stop.update(v=True))
        msg = tk.Label(win, text='', font=small, width=60, anchor='w')
        msg.pack(fill='x')
        bar = ttk.Progressbar(win, length=420, maximum=len(files))
        bar.pack(fill='x', pady=(8, 8))
        ttk.Button(win, text='Stop', command=lambda: stop.update(v=True)).pack(side='right')
        win.grab_set()
        bad, gone = [], set()
        for n, p in enumerate(files):
            if stop['v']:
                break
            msg.configure(text='%d of %d:  %s' % (n + 1, len(files), os.path.basename(p)))
            win.update()
            if recycle([p]):
                bad.append(p)
            else:
                gone.add(p)
            bar['value'] = n + 1
            win.update()
        win.grab_release()
        win.destroy()
        for e in sel:
            if not all(p in gone for p in (e[1], e[2]) if p and p in files):
                continue
            if not any(p in bad for p in (e[1], e[2])):
                every.remove(e)
        if bad:
            ui_warn('Delete', 'Could not delete:\n' + '\n'.join(bad), parent=root)
        fill()

    # Filters, one per column that is worth narrowing by: type, track, how
    # long, how old, what it has. Each one narrows the table straight away.
    track_f, has_f = tk.StringVar(value='All'), tk.StringVar(value='All')
    len_f, age_f = tk.StringVar(value='Any'), tk.StringVar(value='Any')
    LENS = {'Any': 0, 'Under 5 min': 300, 'Under 10 min': 600, 'Under 20 min': 1200, 'Under 45 min': 2700}
    AGES = {'Any': None, 'Today': 1, 'Last 7 days': 7, 'Last 30 days': 30, 'Older than 30 days': -30}

    def shown(r):
        if kind.get() not in ('All', r['type']):
            return False
        if track_f.get() not in ('All', r['track']):
            return False
        if has_f.get() not in ('All', r['source']):
            return False
        lim = len_limit()
        if lim and (r['length'] is None or r['length'] >= lim):
            return False
        a = AGES[age_f.get()]
        if a:
            days = (time.time() - r['when']) / 86400
            if (a > 0 and days > a) or (a < 0 and days <= -a):
                return False
        return True

    opts = tk.Frame(done_body)
    opts.grid(row=2, column=0, columnspan=2, sticky='we', pady=(6, 0))
    tracks = ['All'] + sorted({r['track'] for r in rows.values()}, key=str.lower)
    for label, var, vals, w in (('Type', kind, list(SESSION_TYPES), 10),
                                ('Track', track_f, tracks, 24),
                                ('Date', age_f, list(AGES), 15),
                                ('Has', has_f, ['All', 'recording + replay', 'recording', 'replay only'], 16)):
        tk.Label(opts, text=label + ':', font=small).pack(side='left')
        cb = ttk.Combobox(opts, textvariable=var, values=vals, state='readonly', width=w)
        cb.pack(side='left', padx=(3, 10))
        cb.bind('<<ComboboxSelected>>', fill)
    # Length: shorter than the hours and minutes typed (0 h 0 min: any).
    len_h, len_m = tk.StringVar(value='0'), tk.StringVar(value='0')

    def len_limit():
        try:
            return int(len_h.get() or 0) * 3600 + int(len_m.get() or 0) * 60
        except ValueError:
            return 0
    tk.Label(opts, text='Shorter than:', font=small).pack(side='left')
    for var, top, unit in ((len_h, 48, 'h'), (len_m, 59, 'min')):
        sp = ttk.Spinbox(opts, from_=0, to=top, width=3, textvariable=var, command=fill)
        sp.pack(side='left', padx=(3, 1))
        sp.bind('<KeyRelease>', fill)
        tk.Label(opts, text=unit, font=small).pack(side='left', padx=(0, 6))
    opts2 = tk.Frame(done_body)
    opts2.grid(row=4, column=0, columnspan=2, sticky='we', pady=(6, 0))
    ttk.Checkbutton(opts2, variable=hide_empty, command=fill,
                    text='Hide empty recordings (%d)' % n_empty).pack(side='left')
    count = tk.Label(opts2, text='', fg=GREY, font=small)
    count.pack(side='left', padx=(12, 0))
    ttk.Button(opts2, text='Delete selected\u2026', command=delete).pack(side='right')

    def split():
        """Split the selected race's replay (and its recordings) into pieces
        rF2 can play: a window with a log, the work on a thread."""
        from tkinter import messagebox, filedialog
        import queue
        cur = current()
        vcr = cur[2] if cur else None
        if not vcr:
            vcr = filedialog.askopenfilename(parent=root, initialdir=REPLAYDIR, title='Replay to split',
                                             filetypes=[('rFactor 2 replay', '*.Vcr')])
            if not vcr:
                return
            vcr = os.path.normpath(vcr)
        # Refused only while rF2 is IN a session: when a session ends the
        # recorder names its file after the newest replay, which could be a
        # new piece. rF2 open in its menus is fine. Asked as the Live race
        # box asks (a REST read); no answer while it runs = not known = no.
        if rf2_running():
            try:
                si = exporter._rest('/rest/watch/sessionInfo', timeout=1.0)
            except Exception:
                si = None
            if not isinstance(si, dict) or si.get('trackName'):
                where = ('in a session (%s, %s)' % (si.get('trackName'), (si.get('session') or '').title())
                         if isinstance(si, dict) else 'running, and it did not say whether it is in a session')
                ui_warn(
                    'Split replay', 'rFactor 2 is %s.\n\nLeave the session (back to the menus) or close '
                    'rF2, then split. When a session ends the recorder names its timing file after the '
                    'newest replay, and it could pair with a new piece instead.' % where, parent=root)
                return
        recs = split_recordings(vcr, RECDIR)
        if cur and cur[1] and cur[1] not in recs:
            recs.insert(0, cur[1])
        # The replay's length (header) and unpacked size (gzip trailer, which
        # counts modulo 4 GiB: 4 GiB is added until it is no smaller than the
        # file), for the estimates below.
        span = raw = None
        try:
            import gzip, struct, vcrsplit
            with gzip.open(vcr, 'rb') as f:
                hd = vcrsplit.vf.parse_header(f.read(4 << 20))
            span = hd['end'] - hd['start']
            with open(vcr, 'rb') as f:
                f.seek(-4, 2)
                raw = struct.unpack('<I', f.read(4))[0]
            while raw < os.path.getsize(vcr):
                raw += 1 << 32
        except Exception:
            pass
        import math, vcrsplit
        limit = vcrsplit.DEFAULT_LIMIT_MB * 2 ** 20

        def estimate(every):
            """Roughly how long each piece will be: cut by size, every piece
            but the last is full (even in time if the race writes evenly);
            cut by time, the size limit can still cut a long piece."""
            if not span or not raw:
                return 'Length unknown: the replay header could not be read.'
            per_size = span * limit / raw
            step = min(every, per_size) if every else per_size
            n = max(1, math.ceil(span / step - 1e-6))
            if n == 1:
                return 'The replay is %s long: one piece, nothing to split.' % vcrsplit.clock(span)
            last = max(0, span - step * (n - 1))
            msg = 'The replay is %s long: about %d pieces of %s, the last %s.' % (
                vcrsplit.clock(span), n, vcrsplit.clock(step), vcrsplit.clock(last))
            if every and per_size < every:
                msg += '\nShorter than asked: a piece can hold only about %s before rF2\'s size limit.' \
                       % vcrsplit.clock(per_size)
            return msg

        # Ask: by size (fit rF2), or every so many hours and minutes.
        dlg = tk.Toplevel(root)
        dlg.title('Split replay')
        dlg.transient(root)
        dlg.resizable(False, False)
        dlg.configure(padx=16, pady=12)
        tk.Label(dlg, text='%s  (%.1f GB)' % (os.path.basename(vcr), os.path.getsize(vcr) / 1e9),
                 font=('Segoe UI', 10, 'bold')).pack(anchor='w')
        how = tk.StringVar(value='size')
        hh, mm = tk.StringVar(value='1'), tk.StringVar(value='0')
        ttk.Radiobutton(dlg, variable=how, value='size',
                        text='As few pieces as rFactor 2 can play (each under 1900 MB)').pack(anchor='w', pady=(10, 0))
        row = tk.Frame(dlg)
        row.pack(anchor='w', pady=(4, 0))
        ttk.Radiobutton(row, variable=how, value='time', text='A new piece every').pack(side='left')
        for var, top, unit in ((hh, 48, 'h'), (mm, 59, 'min')):
            sp = ttk.Spinbox(row, from_=0, to=top, width=3, textvariable=var)
            sp.pack(side='left', padx=(4, 1))
            sp.bind('<KeyRelease>', lambda e: (how.set('time'), upd()))
            sp.configure(command=lambda: (how.set('time'), upd()))
            tk.Label(row, text=unit, font=small).pack(side='left', padx=(0, 4))
        nlaps = tk.StringVar(value='10')
        row2 = tk.Frame(dlg)
        row2.pack(anchor='w', pady=(4, 0))
        ttk.Radiobutton(row2, variable=how, value='laps', text='A new piece every').pack(side='left')
        ttk.Spinbox(row2, from_=1, to=999, width=4, textvariable=nlaps).pack(side='left', padx=(4, 1))
        tk.Label(row2, text="laps of the leader", font=small).pack(side='left')
        lapinfo = tk.Label(dlg, text='Race length: counting laps...', font=small, justify='left')
        lapinfo.pack(anchor='w', pady=(10, 0))
        est = tk.Label(dlg, text='', fg=GREY, font=small, justify='left', wraplength=460)
        est.pack(anchor='w', pady=(4, 0))
        total = {'laps': None}

        def count_bg():
            try:
                n = vcrsplit.count_laps(vcr, stop=lambda: not dlg.winfo_exists(),
                                       progress=lambda t: dlg.after(0, lambda: dlg.winfo_exists() and lapinfo.configure(
                                           text='Race length: counting laps... %d%%' % min(99, 100 * (t - hd['start']) / span))) if span else None)
            except Exception:
                n = -1
            def show():
                if not dlg.winfo_exists() or n is None:
                    return
                if n < 0:
                    lapinfo.configure(text='Race length: laps could not be read.')
                    return
                total['laps'] = n
                lapinfo.configure(text='Race length: %d lap%s by the leader%s.' % (
                    n, '' if n == 1 else 's', ', %s' % vcrsplit.clock(span) if span else ''))
                upd()
            try:
                dlg.after(0, show)
            except Exception:
                pass
        import threading
        threading.Thread(target=count_bg, daemon=True).start()
        tk.Label(dlg, text='With %s.\nPieces are saved as "<name> part 1, 2..." next to it; the original '
                           'files are not changed. A big replay takes several minutes.' % (
                               ('its recording%s: ' % ('s' if len(recs) > 1 else '')) + ', '.join(
                                   os.path.basename(r) for r in recs) if recs else 'no recording (replay only)'),
                 font=small, justify='left', wraplength=460).pack(anchor='w', pady=(10, 0))
        btns = tk.Frame(dlg)
        btns.pack(fill='x', pady=(12, 0))
        pick = {'every': False}

        def every_s():
            try:
                return int(hh.get() or 0) * 3600 + int(mm.get() or 0) * 60
            except ValueError:
                return 0

        def every_laps():
            try:
                return max(0, int(nlaps.get() or 0))
            except ValueError:
                return 0

        def upd(*_):
            if how.get() == 'laps':
                if not every_laps():
                    est.configure(text='Set at least 1 lap.')
                    ok.state(['disabled'])
                    return
                ok.state(['!disabled'])
                if total['laps']:
                    import math as _m
                    k = max(1, _m.ceil(total['laps'] / every_laps()))
                    last = total['laps'] - every_laps() * (k - 1)
                    est.configure(text=('One piece, nothing to split.' if k == 1 else
                                        'About %d pieces of %d laps, the last %d.' % (k, every_laps(), last))
                                  + ('' if not (span and raw and raw > limit) else
                                     " rF2's size limit can cut a piece sooner (about %s of race)."
                                     % vcrsplit.clock(span * limit / raw)))
                    return
                est.configure(text='Cut as the leader starts every %d%s lap. How long each piece is '
                                   'depends on the lap times%s.' % (
                                       every_laps(), {1: 'st', 2: 'nd', 3: 'rd'}.get(every_laps() % 10, 'th')
                                       if every_laps() % 100 not in (11, 12, 13) else 'th',
                                       ', and a piece can be cut sooner by rF2\'s size limit '
                                       '(about %s of race)' % vcrsplit.clock(span * limit / raw)
                                       if span and raw and raw > limit else ''))
                return
            e = every_s() if how.get() == 'time' else None
            if how.get() == 'time' and not e:
                est.configure(text='Set a time above 0.')
                ok.state(['disabled'])
                return
            ok.state(['!disabled'])
            est.configure(text=estimate(e))

        def go_split():
            pick['every'] = every_s() if how.get() == 'time' else None
            pick['laps'] = every_laps() if how.get() == 'laps' else None
            dlg.destroy()
        ttk.Button(btns, text='Cancel', command=dlg.destroy).pack(side='left')
        ok = ttk.Button(btns, text='Split', command=go_split, style='Accent.TButton')
        ok.pack(side='right')
        how.trace_add('write', upd)
        # typing or the arrows: the time is the choice, and the estimate follows
        for v in (hh, mm):
            v.trace_add('write', lambda *_: (how.set('time') if how.get() != 'time' else upd()))
        nlaps.trace_add('write', lambda *_: (how.set('laps') if how.get() != 'laps' else upd()))
        upd()
        dlg.grab_set()
        dlg.wait_window()
        if pick['every'] is False:
            return
        cut_every, cut_laps = pick['every'], pick.get('laps')
        win = tk.Toplevel(root)
        win.title('Split replay')
        win.transient(root)
        win.configure(padx=12, pady=10)
        bar = ttk.Progressbar(win, mode='determinate', length=520, maximum=1000)
        bar.pack(fill='x')
        pct = tk.Label(win, text='0%', fg=GREY, font=small, anchor='w')
        pct.pack(fill='x', pady=(2, 0))
        frac = {'v': 0.0}
        out = tk.Text(win, height=14, width=80, state='disabled', font=('Consolas', 9),
                      bg=UI_SOFT, fg=UI_TEXT, relief='flat', bd=0, padx=8, pady=6,
                      highlightthickness=1, highlightbackground=UI_LINE)
        out.pack(fill='both', expand=True, pady=(8, 8))
        close = ttk.Button(win, text='Working\u2026', state='disabled', command=win.destroy)
        close.pack(side='right')
        win.protocol('WM_DELETE_WINDOW', lambda: None)   # not while it writes
        win.grab_set()
        q = queue.Queue()

        def say(m):
            out.configure(state='normal')
            out.insert('end', m + '\n')
            out.see('end')
            out.configure(state='disabled')

        def work():
            try:
                import vcrsplit
                pieces = vcrsplit.split_all(vcr, recs or None, log=lambda m: q.put(('log', m)), every_s=cut_every,
                                            every_laps=cut_laps,
                                            progress=lambda v: frac.update(v=v))
                for p, a, b, n in pieces:
                    q.put(('log', '  %s   %s - %s   (%s long)' % (
                        os.path.basename(p), vcrsplit.clock(a), vcrsplit.clock(b), vcrsplit.clock(b - a))))
                q.put(('done', 'Done: %d piece%s. In rFactor 2, refresh the replay list to see them.'
                       % (len(pieces), '' if len(pieces) == 1 else 's')))
            except Exception as ex:
                q.put(('done', 'FAILED: %s' % ex))

        def poll():
            try:
                while True:
                    kind, m = q.get_nowait()
                    say(m)
                    if kind == 'done':
                        bar.configure(value=1000)
                        pct.configure(text='100%')
                        win.grab_release()
                        win.protocol('WM_DELETE_WINDOW', win.destroy)
                        close.configure(text='Close', state='normal')
                        # the new pieces in the table
                        have = {(e[1], e[2]) for e in every}
                        for e in races():
                            new = any(p and ' part ' in os.path.basename(p) for p in (e[1], e[2]))
                            if (e[1], e[2]) not in have and (new or not growing(e[1])):
                                every.append(e)
                                rows[id(e)] = race_row(e)
                        fill()
                        return
            except queue.Empty:
                pass
            bar.configure(value=int(frac['v'] * 1000))
            pct.configure(text='%d%%' % (frac['v'] * 100))
            win.after(200, poll)
        say('Splitting %s ...' % os.path.basename(vcr))
        threading.Thread(target=work, daemon=True).start()
        poll()
    ttk.Button(opts2, text='Split replay\u2026', command=split).pack(side='right', padx=(0, 6))
    box.bind('<Delete>', lambda *_: delete())

    # Shift+Up/Down: grow the selection from where it started, as Explorer does.
    anchor = {'i': None}

    def shift_move(step):
        items = box.get_children()
        if not items:
            return 'break'
        cur = box.focus() or (box.selection() or items[:1])[0]
        if anchor['i'] is None or anchor['i'] not in items:
            anchor['i'] = cur
        j = max(0, min(len(items) - 1, items.index(cur) + step))
        a, b = sorted((items.index(anchor['i']), j))
        box.selection_set(items[a:b + 1])
        box.focus(items[j])
        box.see(items[j])
        return 'break'
    box.bind('<Shift-Down>', lambda e: shift_move(1))
    box.bind('<Shift-Up>', lambda e: shift_move(-1))
    for k in ('<Up>', '<Down>', '<ButtonRelease-1>'):
        box.bind(k, lambda e: anchor.update(i=None) if not (e.state & 1) else None, add='+')
    # Where the timing comes from. The recording wins when there is one --
    # it has tyre compounds and penalties -- but either can be picked when a
    # race has both.
    source = tk.StringVar(value='recording')
    wanted = {'source': 'recording'}       # the last one picked by hand
    tk.Label(done_body, text='Timing from:', font=small).grid(
        row=1, column=0, sticky='nw', pady=(8, 0), padx=(0, 8))
    tf = tk.Frame(done_body)
    tf.grid(row=1, column=1, sticky='w', pady=(8, 0))
    rb_rec = ttk.Radiobutton(tf, variable=source, value='recording',
                             text="Recording -- rF2's own timing, with tyres and penalties",
                             command=lambda: wanted.update(source='recording'))
    rb_vcr = ttk.Radiobutton(tf, variable=source, value='replay',
                             text='Replay file -- no plugin needed; no tyres',
                             command=lambda: wanted.update(source='replay'))
    rb_rec.grid(row=0, column=0, sticky='w')
    rb_vcr.grid(row=1, column=0, sticky='w')
    note = tk.Label(tf, text='', fg=GREY, font=small, justify='left')
    note.grid(row=2, column=0, sticky='w')

    # The race server's results file (<date>R1.xml), if you have it:
    # compounds, penalty reasons and the official finish.
    # Optional, and asked for -- never searched for.
    xml_path = tk.StringVar(value='')
    tk.Label(done_body, text='Server results:', font=small).grid(
        row=3, column=0, sticky='nw', pady=(8, 0), padx=(0, 8))
    xf = tk.Frame(done_body)
    xf.grid(row=3, column=1, sticky='w', pady=(8, 0))
    xml_lbl = tk.Label(xf, text='none (optional: compounds and the official finish)',
                       fg=GREY, font=small)

    def pick_xml():
        from tkinter import filedialog
        p = filedialog.askopenfilename(parent=root, title="The race server's results file",
                                       filetypes=[('rFactor 2 results', '*.xml'), ('All files', '*.*')])
        if p:
            xml_path.set(p)
            xml_lbl.configure(text=os.path.basename(p), fg=UI_TEXT)

    def clear_xml():
        xml_path.set('')
        xml_lbl.configure(text='none (optional: compounds and the official finish)', fg=GREY)
    ttk.Button(xf, text='Choose…', command=pick_xml).grid(row=0, column=0, sticky='w')
    ttk.Button(xf, text='Clear', command=clear_xml).grid(row=0, column=1, sticky='w', padx=(4, 8))
    xml_lbl.grid(row=0, column=2, sticky='w')

    # ---- 3. For both: which overlay, and the browser
    both = tk.Frame(root)
    both.grid(row=2, column=0, columnspan=3, sticky='w', pady=(14, 0))
    which = tk.StringVar(value=overlay if overlay in dict(OVERLAYS) else 'skr')
    tk.Label(both, text='Overlay:', font=small).grid(row=0, column=0, sticky='nw', padx=(0, 8))
    for i, (key, text) in enumerate(OVERLAYS):
        ttk.Radiobutton(both, variable=which, value=key, text=text).grid(
            row=i, column=1, sticky='w')
    # Off when the pages are already open somewhere -- an OBS dock, a tab
    # kept from last time -- so the player adds no tabs of its own.
    opening = tk.BooleanVar(value=open_browser)
    ttk.Checkbutton(both, variable=opening, text='Open the pages in the browser').grid(
        row=len(OVERLAYS), column=1, sticky='w', pady=(6, 0))

    ttk.Button(root, text='Cancel', command=root.destroy).grid(
        row=3, column=0, sticky='w', pady=(16, 0))
    go_btn = ttk.Button(root, text='Start', style='Go.TButton')
    go_btn.grid(row=3, column=2, sticky='e', pady=(16, 0))
    # A thank-you, at the foot of the window every time it opens.
    tk.Frame(root, height=1, bg=UI_LINE).grid(row=4, column=0, columnspan=3,
                                                sticky='we', pady=(14, 8))
    tk.Label(root, text='Thank you to the SRGP and Motorlaps communities for all the '
                        'great racing and support.  \U0001F3C1',
             fg=UI_MUTED, font=('Segoe UI', 9, 'italic')).grid(row=5, column=0,
                                                               columnspan=3)
    root.columnconfigure(1, weight=1)

    def current():
        sel = box.selection()
        return done[int(sel[0])] if sel and done else None

    def sync_source():
        if not current():
            return
        _, rec, vcr = current()
        can_vcr = bool(vcr) and race_replay(vcr)
        rb_rec.state(['!disabled'] if rec else ['disabled'])
        rb_vcr.state(['!disabled'] if can_vcr else ['disabled'])
        if not rec:
            source.set('replay')
            note.configure(text='No recording of this race: the timing is '
                                'rebuilt from the replay (a few seconds).')
        elif not can_vcr:
            source.set('recording')
            note.configure(text='No race replay found for this recording.'
                           if not vcr else 'Its replay is not a race -- only race '
                                           'replays can be read for timing.')
        else:
            source.set(wanted['source'])
            note.configure(text='')

    def sync(*_):
        live = mode.get() == 'live'
        live_box.configure(highlightbackground=BLUE if live else UI_LINE,
                           highlightcolor=BLUE if live else UI_LINE)
        done_box.configure(highlightbackground=UI_LINE if live else BLUE,
                           highlightcolor=UI_LINE if live else BLUE)
        if live:
            done_body.grid_remove()
            live_state.grid()
        else:
            done_body.grid()
            live_state.grid_remove()
            sync_source()
        go_btn.configure(text='Start live' if live else 'Open race')
        go_btn.state(['!disabled'] if live or done else ['disabled'])

    # Is there a race to follow? Asked of rF2 (a read, nothing sent) and of
    # the recorder's newest file, every few seconds while the window is up.
    def check_live():
        try:
            if not root.winfo_exists():
                return
        except Exception:
            return
        msg, col = 'rFactor 2 is not running. Start the race, then press Start live.', RED
        try:
            si = exporter._rest('/rest/watch/sessionInfo', timeout=0.4)
        except Exception:
            si = None
        rec = next((e[1] for e in entries if e[1]), None)
        if isinstance(si, dict) and si.get('trackName'):
            where = '%s, %s' % (si.get('trackName'), (si.get('session') or '').title())
            if growing(rec):
                msg, col = 'Ready: rFactor 2 is in %s and the recorder is writing.' % where, GREEN
            else:
                msg, col = ('rFactor 2 is in %s, but nothing has been recorded for a '
                            'minute. Is the rF2SkrRecorder plugin on?' % where), RED
        elif isinstance(si, dict):
            msg, col = 'rFactor 2 is running, not in a session yet.', GREY
        live_state.configure(text=msg, fg=col)
        root.after(3000, check_live)

    def go(*_):
        if mode.get() == 'live':
            # The race being recorded now: the newest recording, read as it grows.
            chosen['value'] = ('LIVE', None, 'live', which.get(), opening.get())
        else:
            if not current():
                return
            _, rec, vcr = current()
            global SERVER_XML, PAIRED_VCR
            SERVER_XML = xml_path.get() or None
            PAIRED_VCR = vcr or None
            chosen['value'] = (rec, vcr, source.get(), which.get(), opening.get())
        root.destroy()

    go_btn.configure(command=go)
    fill()
    box.bind('<<TreeviewSelect>>', lambda *_: sync_source())
    box.bind('<Double-1>', lambda ev: go() if box.identify_region(ev.x, ev.y) == 'cell' else None)
    root.bind('<Return>', go)
    root.bind('<Escape>', lambda *_: root.destroy())
    sync()
    root.after(100, check_live)

    # In front of whatever is already on screen: launched from a shortcut it
    # would otherwise open behind the window that started it.
    root.update_idletasks()
    root.lift()
    root.attributes('-topmost', True)
    root.after(200, lambda: root.attributes('-topmost', False))
    go_btn.focus_set()
    root.mainloop()
    return chosen['value']


# ------------------------------------------------------------ progress
#
# Opening a race is a few seconds of work after the picker closes -- reading
# a replay, tracing the map -- and a console that sits silent through it
# looks hung, when it is visible at all: started from a shortcut it is
# usually behind something. So the work runs on a thread under a small
# window with a bar, and the window goes when the page opens.

class Cancelled(Exception):
    """The progress window was closed."""


class Progress:
    """How far the work has got. The worker only ever sets these fields and
    the window reads them on a timer, so tkinter is never touched off the
    main thread. Each stage owns a slice of the bar (lo..hi); calling the
    object with 0..1 moves within the current slice."""

    def __init__(self):
        self.text, self.frac, self.lo, self.hi = 'Starting', 0.0, 0.0, 1.0
        self.cancelled = False

    def stage(self, text, lo, hi):
        if self.cancelled:
            raise Cancelled()
        self.text, self.lo, self.hi, self.frac = text, lo, hi, lo
        print('  %s...' % text)

    def __call__(self, f):
        if self.cancelled:
            raise Cancelled()
        self.frac = self.lo + (self.hi - self.lo) * min(max(f, 0.0), 1.0)


def with_progress(work):
    """work(progress) on a thread, under a window with a progress bar.
    Returns what work returned and raises what it raised -- Cancelled if the
    window was closed. With no desktop the work just runs, and the console
    lines each stage prints are the progress."""
    prog = Progress()
    try:
        import tkinter as tk
        from tkinter import ttk
        root = tk.Tk()
        ui_style(root)
    except Exception:
        return work(prog)

    result = {}

    def run():
        try:
            result['value'] = work(prog)
        except BaseException as e:      # SystemExit included: re-raised below
            result['error'] = e

    root.title('SKR Replay HUD')
    root.configure(padx=16, pady=14)
    root.resizable(False, False)
    label = tk.Label(root, text=prog.text, anchor='w', width=48)
    label.grid(row=0, column=0, sticky='w')
    pct = tk.Label(root, text='0%', anchor='e', width=5)
    pct.grid(row=0, column=1, sticky='e')
    bar = ttk.Progressbar(root, length=420, mode='determinate', maximum=1000)
    bar.grid(row=1, column=0, columnspan=2, pady=(6, 0))
    # What the read costs, every half second: this process and its children
    # (the Rust reader) together. CPU as cores in use, so one busy core on a
    # 16-core machine reads "1.0 of 16" rather than a misleading 6%.
    stats = tk.Label(root, text='', anchor='w', fg=UI_MUTED, font=('Segoe UI', 9))
    stats.grid(row=2, column=0, columnspan=2, sticky='w', pady=(6, 0))
    try:
        import psutil
        me = psutil.Process()
        me.cpu_percent(None)
        ncpu = psutil.cpu_count() or 1
        watched = {me.pid: me}
    except Exception:
        psutil = me = None

    def stats_tick():
        if psutil is None:
            return
        try:
            for c in me.children(recursive=True):
                if c.pid not in watched:
                    watched[c.pid] = c
                    c.cpu_percent(None)
            ram = cores = 0.0
            for p in list(watched.values()):
                try:
                    ram += p.memory_info().rss
                    cores += p.cpu_percent(None) / 100.0
                except psutil.Error:
                    watched.pop(p.pid, None)
            stats.configure(text='RAM %.1f GB   CPU %.1f of %d cores' % (ram / 2**30, cores, ncpu))
        except Exception:
            pass
        root.after(500, stats_tick)

    def cancel():
        prog.cancelled = True
        label.configure(text='Cancelling...')
    root.protocol('WM_DELETE_WINDOW', cancel)

    worker = threading.Thread(target=run, daemon=True)

    def tick():
        if not worker.is_alive():
            # a timer left pending would fire into the NEXT window's event
            # loop and print "invalid command name" to the console
            root.after_cancel(unpin)
            root.destroy()
            return
        if not prog.cancelled:
            label.configure(text=prog.text)
        bar['value'] = prog.frac * 1000
        pct.configure(text='%d%%' % (prog.frac * 100))
        root.after(80, tick)

    root.update_idletasks()
    root.lift()
    root.attributes('-topmost', True)
    unpin = root.after(200, lambda: root.attributes('-topmost', False))
    worker.start()
    root.after(80, tick)
    root.after(500, stats_tick)
    root.mainloop()
    worker.join()
    if 'error' in result:
        raise result['error']
    if prog.cancelled:
        raise Cancelled()
    return result.get('value')


def ensure_admin(args):
    """Ask Windows for administrator rights by starting again elevated.
    True when the elevated copy has taken over and this one should end.

    Follow rF2 and the broadcast overlay read the replay clock out of the
    game's memory, and rF2 started from Steam runs as administrator, which a
    normal program cannot read. Forgetting "Run as administrator" failed
    quietly -- the HUD just froze -- so the exe asks every time. Saying No
    is allowed: everything except following the game still works, and the
    console says so. Only the packed exe asks; a run from source never
    does, so a test cannot put a prompt in front of a race.
    """
    if not FROZEN or os.name != 'nt' or '--no-elevate' in args:
        return False
    import ctypes
    try:
        if ctypes.windll.shell32.IsUserAnAdmin():
            return False
        # --no-elevate on the elevated copy: it must never ask again, even
        # if Windows were somehow to start it without the rights.
        rc = ctypes.windll.shell32.ShellExecuteW(
            None, 'runas', sys.executable,
            subprocess.list2cmdline(args + ['--no-elevate']), os.getcwd(), 1)
    except Exception:
        return False
    if rc > 32:
        return True
    print('  ! running without administrator rights: Follow rF2 and rF2\'s '
          'broadcast overlay')
    print('    cannot read the replay clock while rFactor 2 runs as administrator.')
    return False


# ------------------------------------------------------------ replay cache
#
# Reading a replay is slow (the 24 h Spa: minutes and ~13 GB), and the
# result never changes while the file does not, so each read is kept in
# work/replaycache, keyed by the replay's path, size and date and by what
# was read. Bump REPLAY_CACHE_VERSION when the decoder's output changes.

REPLAY_CACHE_VERSION = 5            # 2: frames as vcrdecode.Frames (arrays), not dicts


def replay_cached(kind, vcr, fn, extra=''):
    import hashlib, pickle
    try:
        st = os.stat(vcr)
        key = '%s|%s|%d|%d|%s|%d' % (kind, os.path.abspath(vcr).lower(), st.st_size,
                                     int(st.st_mtime), extra, REPLAY_CACHE_VERSION)
    except OSError:
        return fn()
    d = os.path.join(HERE, 'work', 'replaycache')
    p = os.path.join(d, hashlib.sha1(key.encode('utf-8', 'replace')).hexdigest() + '.pkl')
    try:
        with open(p, 'rb') as f:
            k, v = pickle.load(f)
        if k == key:
            print('  %s: from the cache (read once before)' % kind)
            return v
    except Exception:
        pass
    v = fn()
    try:
        os.makedirs(d, exist_ok=True)
        with open(p + '.part', 'wb') as f:
            pickle.dump((key, v), f, protocol=pickle.HIGHEST_PROTOCOL)
        os.replace(p + '.part', p)
    except Exception as e:
        print('  ! could not save %s to the cache: %s' % (kind, e))
    return v


# ------------------------------------------------------------ race summary
#
# What a finished race came to -- its events, pit stops, flags, start lights
# and results -- kept in work/racecache once the race has been read, so the
# next question about it (skrctl incidents, a comparison with someone else's
# list) is answered from the file, with no player started. Keyed on the race
# file, its paired replay and the player's version: a new version reads the
# race again, so better detection is never hidden behind an old file.
SUMMARY_KEYS = ('events', 'pitStops', 'flags', 'lights', 'results')


def _summary_file(path):
    import hashlib
    parts = []
    vcr = None if path.lower().endswith('.vcr') else find_replay(path)
    for p in (path, vcr):
        if p:
            st = os.stat(p)
            parts.append('%s|%d|%d' % (os.path.abspath(p).lower(), st.st_size, int(st.st_mtime)))
    key = '|'.join(parts + [VERSION, 'contact10-1'])
    d = os.path.join(HERE, 'work', 'racecache')
    return key, os.path.join(d, hashlib.sha1(key.encode('utf-8', 'replace')).hexdigest() + '.json')


def summary_save(path, pl, rec):
    """Write the summary of a race just read. Never fatal."""
    try:
        key, p = _summary_file(path)
        h = rec['header']
        out = {'key': key, 'race': os.path.basename(path), 'version': VERSION,
               'track': h.get('track'), 'session': h.get('sessionName'),
               'roster': {str(k): v.get('driver') for k, v in rec['roster'].items()}}
        out.update({k: pl.get(k) for k in SUMMARY_KEYS})
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p + '.part', 'w', encoding='utf-8') as f:
            json.dump(out, f, separators=(',', ':'))
        os.replace(p + '.part', p)
        return out
    except Exception as e:
        print('  ! could not save the race summary: %s' % e)
        return None


def race_summary(path):
    """The summary of a finished race: from the cache, else read now (and
    saved). path: a .skrrec, or a .Vcr for a race with no recording."""
    global IMPACTS
    key, p = _summary_file(path)
    try:
        with open(p, encoding='utf-8') as f:
            out = json.load(f)
        if out.get('key') == key:
            out['cached'] = True
            return out
    except Exception:
        pass

    class _Quiet:
        def stage(self, *a, **k): pass
        def update(self, *a, **k): pass
        def __getattr__(self, name): return lambda *a, **k: None
        def __call__(self, *a, **k): return None   # read_replay calls it too

    was = IMPACTS
    try:
        if path.lower().endswith('.vcr'):
            rec = read_replay(path, _Quiet())
            IMPACTS = replay_impacts(path, rec['roster'])
        else:
            rec = skrrec.read(path)
            IMPACTS = None
            vcr = find_replay(path)
            if vcr:
                IMPACTS = replay_impacts(vcr, rec['roster'])
                if not rec.get('damage'):
                    apply_replay_damage(rec['frames'])
        pl = payload(rec, None, None, 1, None, None)
    finally:
        IMPACTS = was
    out = summary_save(path, pl, rec) or {}
    out['cached'] = False
    return out


def read_replay(vcr, progress):
    """Timing rebuilt from a .Vcr, as a recording-shaped dict, or SystemExit
    with a reason a person can act on."""
    global REPLAY_SRC
    REPLAY_SRC = vcr
    import vcrdecode        # numpy: loaded only when a replay is really read
    try:
        rec = replay_cached('timing', vcr, lambda: vcrdecode.decode(vcr, progress=progress))
        if isinstance(rec, dict) and not rec.get('lights'):
            rec['lights'] = replay_lights(vcr)
        return rec
    except Cancelled:
        raise
    except ValueError as e:
        raise SystemExit('%s: %s' % (os.path.basename(vcr), e))
    except Exception as e:
        raise SystemExit('could not read the timing from %s (%s: %s)'
                         % (os.path.basename(vcr), type(e).__name__, e))


def replay_lights(vcr):
    """rF2's start lights from the replay, in the recorder's shape
    [{'et', 'frame', 'reds', 'phase'}]: the session record id 255, class 1
    type 10 (0x2d/0x14), 3 bytes, byte 0 = rF2's start-light frame. Checked
    12 Dec 2026 on Mount Panorama R1 1 against the recorder's mStartLight:
    frames 1-5 at 63, 64, 65, 66, 67 s in both, 6 (green) at 69.42 in the
    replay and 69.6 (next scoring frame) in the recorder. Reads only up to
    the first green. [] when none is found."""
    return replay_cached('lights', vcr, lambda: _replay_lights(vcr))


def _replay_lights(vcr):
    import gzip, vcrdecode
    try:
        head = vcrdecode.load_head(vcr, 64 << 20)
        info, start = vcrdecode.parse_header(head)
    except Exception:
        return []
    seen = []
    try:
        with gzip.open(vcr, 'rb') as f:
            f.read(start)
            buf, pos, eof = b'', 0, False
            while True:
                if len(buf) - pos < 4096 and not eof:
                    b = f.read(8 << 20)
                    eof = not b
                    buf, pos = buf[pos:] + b, 0
                if len(buf) - pos < 6:
                    break
                t, cnt = vcrdecode.TICK.unpack_from(buf, pos)
                pos += 6
                for _ in range(cnt):
                    if len(buf) - pos < 5:
                        break
                    cid, b1, b2, b3 = buf[pos], buf[pos + 1], buf[pos + 2] & 0x7F, (buf[pos + 3] & 0xF8) | 5
                    ln = b1 | ((b2 & 1) << 8)
                    p = pos + 5
                    if len(buf) - p < ln:
                        break
                    if cid == 255 and b3 == 0x2d and b2 == 0x14 and ln == 3:
                        seen.append((t, buf[p]))
                    pos = p + ln
                if any(fr > 5 for _, fr in seen) or t > 3600:
                    break
    except Exception:
        pass
    # Only a standing start's sequence counts: frames rising 1, 2, ... one
    # after another (each within 3 s) and ending just before the green (6).
    # A rolling start never steps through them (Spa 24h part 1: frame 1 for
    # 93 s, then 0, then 6): no reds, and the page counts down instead.
    g = next((i for i, (_, fr) in enumerate(seen) if fr > 5), None)
    if g is None:
        return []
    run, i, want = [], g - 1, None
    while i >= 0:
        t, fr = seen[i]
        if fr == 0 or (want is not None and fr != want) or (run and run[0][0] - t > 3.0):
            break
        if not run or fr < run[0][1]:
            run.insert(0, (t, fr))
            want = fr - 1 if fr > 1 else -1
        i -= 1
    if not run or run[0][1] != 1:
        return []
    reds = run[-1][1]
    return [{'et': round(t, 2), 'frame': fr, 'reds': reds, 'phase': 4} for t, fr in run] + \
           [{'et': round(seen[g][0], 2), 'frame': seen[g][1], 'reds': reds, 'phase': 5}]


FIELDS = ['id', 'place', 'laps', 'pits', 'inPits', 'isPlayer',
          'bestLap', 'lastLap', 'behindNext', 'behindLeader',
          'lapsBehindNext', 'lapsBehindLeader', 'lapDist', 'lateral',
          'penalties', 'invalidLaps']


# The radar (hud_template.html's drawRadar, a port of rF2SkrOverlay's
# DrawRadar): each car's world position and heading, appended to the page's
# car rows. Position is the recorder's world (x, z) ('pos', recorder
# 26.11.30.3 on) or, for timing rebuilt from a .Vcr, the replay's own
# ('radarPos'). Heading is NOT recorded by either, so it is DERIVED FROM
# MOTION: the direction from the car's position one recorded frame before to
# one frame after (about 0.4 s at the recorder's 5 Hz), in the overlay's
# convention -- heading = atan2(mOri[2].x, mOri[2].z), for which a car
# moving along (vx, vz) has heading atan2(vx, -vz). Under RADAR_MIN_MOVE m
# between those frames (stopped, crawling) the last heading is held. Speed
# (m/s) the same way, for the overlay's pit-traffic and parked tests.
RADAR_FIELDS = ['wx', 'wz', 'hdg', 'spd']
RADAR_NONE = (None, None, None, None)
RADAR_MIN_MOVE = 0.3


def radar_motion(frames, decimate=1, skip=0):
    """Sets c['_radar'] = (x, z, heading, speed) on every car of the frames
    the page is sent (every decimate-th from skip on); None where the car
    has no position."""
    if hasattr(frames, 'radar_motion'):      # vcrdecode.Frames: arrays, the same sums
        frames.radar_motion(decimate, skip)
        return
    step = max(1, decimate)
    held = {}

    def pos_of(c):
        return c.get('pos') or c.get('radarPos')

    def byid(i):
        return {c['id']: c for c in frames[i]['cars']} if 0 <= i < len(frames) else {}

    for i in range(skip * step, len(frames), step):
        f = frames[i]
        a, b = byid(max(0, i - 1)), byid(min(len(frames) - 1, i + 1))
        ta = frames[max(0, i - 1)]['et']
        tb = frames[min(len(frames) - 1, i + 1)]['et']
        for c in f['cars']:
            p = pos_of(c)
            if not p:
                c['_radar'] = None
                continue
            pa = pos_of(a.get(c['id']) or c) or p
            pb = pos_of(b.get(c['id']) or c) or p
            dx, dz = pb[0] - pa[0], pb[1] - pa[1]
            dist = math.hypot(dx, dz)
            spd = dist / (tb - ta) if tb > ta else 0.0
            if dist >= RADAR_MIN_MOVE and spd < 150.0:     # not a garage teleport
                held[c['id']] = math.atan2(dx, -dz)
            else:
                spd = 0.0 if spd >= 150.0 else spd
            h = held.get(c['id'])
            c['_radar'] = (round(p[0], 2), round(p[1], 2),
                           None if h is None else round(h, 4), round(spd, 1))


def frame_ets(frames):
    """Every frame's et, in order. A recording's frames are dicts in a list;
    a replay's (vcrdecode.Frames) build each dict on demand, and keep the
    times as an array -- asking it is instant, a pass over the frames is not."""
    ets = getattr(frames, '_ets', None)
    return ets if ets is not None else [f['et'] for f in frames]


def count_invalid_laps(frames):
    """Adds 'invalidLaps' to every car in every frame: how many laps it has
    finished so far that rF2 gave no time.

    That is how rF2 marks a lap it invalidated -- a track-limits cut, mostly
    -- and it is the only trace of one: a cut becomes a PENALTY only when
    the server is set up to hand them out, so the penalty column can stay
    empty through a race full of cuts. lastLap goes to -1 on the very frame
    laps goes up; checked against the replay of the same race (whose own
    lap records carry the same -1), car by car, 22 laps of 22.

    A lap that touched the pit lane is not counted: out-laps and in-laps
    carry no time either -- 43 of them in one qualifying session, against 2
    real invalid laps -- and they are not what the column is for.
    """
    if hasattr(frames, 'count_invalid_laps'):      # vcrdecode.Frames: arrays, same count
        frames.count_invalid_laps()
        return
    prev, pitted, count = {}, {}, {}
    for f in frames:
        for c in f['cars']:
            cid = c['id']
            if c['inPits']:
                pitted[cid] = True
            p = prev.get(cid)
            if p is not None and c['laps'] < p:         # session restarted
                count[cid] = 0
            elif p is not None and c['laps'] > p:
                if c['lastLap'] <= 0 and not pitted.get(cid):
                    count[cid] = count.get(cid, 0) + 1
                pitted[cid] = bool(c['inPits'])
            prev[cid] = c['laps']
            c['invalidLaps'] = count.get(cid, 0)


# ------------------------------------------------------------ race events
#
# The moments worth going back to, for the list under the HUD that jumps
# rF2's replay to each one. Worked out once, from every frame -- before the
# page's copy is thinned out -- and handed over as rows of
# [et, kind, car, other, place, lap, value], in time order:
#
#   start   the green flag                fcy     a full-course yellow
#   pass    car passes other, now P place drop    car loses value places at once
#           (value: when car drew alongside other -- see alongside below)
#   pit     car enters the pits, stop no. pen     car is given a penalty
#   fast    fastest lap so far, value s   inv     a lap with no time
#   dnf     car retires                   finish  car takes the flag first
#   slow    car loses value seconds at once (see time_losses)
#
# A drop that came with a time loss carries the seconds as an eighth item.
#
# A pass is only a pass if it lasts. rF2's running order flickers: two cars
# side by side swap places frame by frame, and a car crossing the line can
# read last for one frame -- at Silverstone one did, and came back as
# "passes six cars" 0.2 s later. So the order is compared across the moment
# instead of frame to frame: the other car ahead EVENT_BEFORE seconds
# earlier, still behind EVENT_HOLD seconds later. Places that change hands
# because one of the two is in the pit lane are not passes either.
#
# Several cars going by one car within DROP_SPAN seconds is not a string of
# passes, it is that car spinning or crashing -- one "drop" event, which is
# the moment a broadcast wants, in place of the passes it caused.
EVENT_BEFORE = 1.5
EVENT_HOLD = 3.0
ALONGSIDE, ALONGSIDE_LOOK = 1.0, 10.0
DROP_CARS, DROP_SPAN = 3, 15.0
LOSS_MIN, LOSS_SPAN, LOSS_PEAK = 3.0, 20.0, 40.0
LOSS_BINS = 200


def time_losses(frames):
    """Moments a car suddenly lost LOSS_MIN seconds or more, places or not:
    a spin with nobody close behind, a leader running wide, a car limping.

    Each car is measured against ITSELF: its typical time into the lap at
    every point round it, the median of its clean laps (green, no pits, not
    the standing start), so a slow car is not "losing time" for being slow.
    The difference to that is the delta a driver sees on the dash, carried
    on from lap to lap (laps done times the typical lap) so a moment that
    runs over the line is not cut in two by it. A loss is that delta
    climbing LOSS_MIN within LOSS_SPAN seconds; it is reported from where
    the climb starts -- the moment it went wrong -- and sized by the highest
    it reaches in the next LOSS_PEAK seconds, since a car stopping,
    rejoining and getting back up to speed loses time in fits and starts.

    Only stretches at green, out of the pits, are looked at, so pit stops
    and yellows are not losses. A frame where the delta leaps by most of a
    lap is the lap counter and the lap distance disagreeing at the line (a
    replay file has those, one frame each) and is dropped. Smaller leaps are
    real: a car off the track has its lap distance jump BACK -- Veloz at
    Silverstone went 5363 m to 5311 m mid-spin -- which is time lost too.

    Measured on Silverstone: the three drops found at the same moments,
    plus eight losses the order never showed, recording and replay agreeing
    to a few tenths. Returns [(et, car, lap, place, seconds), ...].
    """
    import numpy as np
    cols = _cols(frames)
    if cols is not None:
        return _time_losses_cols(cols)
    L = frames[0].get('trackLength') or 0
    if L <= 0 or len(frames) < 2:
        return []
    edges = np.linspace(0.0, L, LOSS_BINS + 1)
    step = float(np.median(np.diff([f['et'] for f in frames[:200]])))
    span = max(2, int(round(LOSS_SPAN / step)))
    per = {}
    for f in frames:
        for c in f['cars']:
            per.setdefault(c['id'], []).append(
                (f['et'], c['laps'], c['lapDist'], c['inPits'], c['lapStartET'],
                 f['gamePhase'], c['finishStatus'], c['place']))
    out = []
    for cid, rows in per.items():
        et, laps, d, pit, ls, ph, fs, place = np.array(rows, dtype=float).T
        _time_losses_car(cid, et, laps, d, pit, ls, ph, fs, place, L, edges, span, out)
    return sorted(out)


def _time_losses_car(cid, et, laps, d, pit, ls, ph, fs, place, L, edges, span, out):
    """time_losses for one car, its series as float arrays, onto out."""
    import numpy as np
    if True:
        green = (ph == 5) & (pit == 0) & (fs == 0) & (laps >= 1) & (d >= 0) & (d <= L)
        traces = []
        # The frames of each lap (a lap with a frame not at green is no
        # clean lap, so every lap can be tried): grouped once, in frame order.
        srt = np.argsort(laps, kind='stable')
        tls = et - ls
        for idx in np.split(srt, np.flatnonzero(np.diff(laps[srt])) + 1):
            if not green[idx].all():
                continue
            dd, tt = d[idx], tls[idx]
            if len(dd) < 50 or dd.min() > L * 0.05 or dd.max() < L * 0.95:
                continue
            o = np.argsort(dd)
            traces.append(np.interp(edges, dd[o], tt[o]))
        if len(traces) < 3:
            return
        ref = np.median(traces, axis=0)
        delta = et - np.interp(np.clip(d, 0, L), edges, ref) - laps * ref[-1]

        # Green frames, minus the impossible ones, in unbroken runs: a
        # frame is dropped when it leaps against the LAST KEPT one, so
        # after a drop the next frames are judged one by one until one is
        # kept, and from there all at once again (a drop is rare).
        g = np.flatnonzero(green)
        if not len(g):
            return
        dte = et[g[1:]] - et[g[:-1]]
        bad = (dte <= 1.0) & (np.abs(delta[g[1:]] - delta[g[:-1]]) > dte + 10.0)
        keep = []
        j, n_g = 0, len(g)
        while j < n_g:
            nxt = np.flatnonzero(bad[j:])            # bad[m]: g[m + 1] against g[m]
            if not len(nxt):
                keep.extend(g[j:].tolist())
                break
            m = j + int(nxt[0]) + 1                  # g[m] leaps against g[m - 1], kept
            keep.extend(g[j:m].tolist())
            last = g[m - 1]
            while m < n_g and et[g[m]] - et[last] <= 1.0 \
                    and abs(delta[g[m]] - delta[last]) > et[g[m]] - et[last] + 10.0:
                m += 1
            j = m
        if not keep:
            return
        keep = np.array(keep)
        breaks = np.flatnonzero(np.diff(et[keep]) > 1.0) + 1
        for run in np.split(keep, breaks):
            if len(run) < 2:
                continue
            dl = delta[run]
            padded = np.concatenate([dl, np.full(span - 1, -np.inf)])
            ahead = np.lib.stride_tricks.sliding_window_view(padded, span).max(axis=1)
            cands = np.flatnonzero(ahead - dl >= LOSS_MIN)
            nxt = 0
            for i in cands:
                if i < nxt:
                    continue
                k = i + int(np.argmax(dl[i:i + span]))
                st = i + int(np.flatnonzero(dl[i:k + 1] <= dl[i] + 0.3)[-1])
                end = int(np.searchsorted(et[run], et[run][st] + LOSS_PEAK, 'right'))
                lost = float(dl[st:end].max() - dl[st])
                g = run[st]
                out.append((float(et[g]), cid, int(laps[g]) + 1, int(place[g]),
                            round(lost, 1)))
                nxt = end


PIT_MARGIN = 25.0
PIT_SPAN = None        # (entry, exit) lap distance of the pit lane, from the track's AIW
def outside_pit_lane(d):
    """True when lap distance d is on a stretch of track the pit lane does
    not run beside (PIT_SPAN, with 40 m spare): a car there has left it."""
    if not PIT_SPAN:
        return False
    a, b = PIT_SPAN
    m = 40.0
    inside = (d >= a - m or d <= b + m) if a > b else (a - m <= d <= b + m)
    return not inside
PIT_LANE_MAX = 1500.0  # m: no pit lane is longer; driven further, the car is out
STOPPED_M = 15.0     # m in 6 s: a car moving less is standing still
PASS_PIT = 20.0      # s: a pass this near either car's pit visit is pit traffic
BATTLE_GAP = 0.3      # s between two cars on the road: a battle (default)
# Every gap the page offers: the battles are worked out for each, so the
# setting switches between them with no reload. e[8] says which.
BATTLE_GAPS = (0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 1.0)
# And every 'for at least' and 'apart less than' (e[9], e[10]).
BATTLE_MINS = (3.0, 5.0, 8.0, 12.0, 20.0, 30.0)
BATTLE_JOINS = (5.0, 10.0, 20.0)
BATTLE_MIN = 8.0      # s that close, at least
BATTLE_JOIN = 10.0    # s apart: still the same battle


def battles(frames, gaps=(BATTLE_GAP,), mins=(BATTLE_MIN,), joins=(BATTLE_JOIN,)):
    """Two cars fighting for a place: [(start et, chaser, car ahead, place
    of the car ahead, lap, seconds, closest gap), ...]. Close is the time
    gap on the road -- distance to the car ahead in the order over the
    chaser's speed -- under BATTLE_GAP for BATTLE_MIN s, at green, neither
    in the pits. Taken from lap distance, not the timing gaps, which step
    three times a lap with Realtime Splits off. With several gaps, the
    same for each: [(gap, min, join, battles), ...]."""
    L = frames[0].get('trackLength') or 0 if frames else 0
    if L <= 0 or len(frames) < 2:
        return [(g, m, j, []) for g in gaps for m in mins for j in joins]
    cols = _cols(frames)
    if cols is not None:
        return _battle_sets(_battle_samples_cols(cols, max(gaps)), gaps, mins, joins)
    prev, samples = None, []
    for f in frames:
        et = f['et']
        cars = {c['id']: c for c in f['cars']}
        if f['gamePhase'] == 5 and prev is not None:
            dt = et - prev[0]
            order = sorted((c for c in f['cars'] if c['place'] > 0),
                           key=lambda c: c['place'])
            for a, b in zip(order, order[1:]):
                if a['inPits'] or b['inPits'] or a['finishStatus'] or b['finishStatus']:
                    continue
                pb = prev[1].get(b['id'])
                if pb is None or dt <= 0:
                    continue
                ds = (b['laps'] * L + b['lapDist']) - (pb['laps'] * L + pb['lapDist'])
                v = ds / dt
                gap_m = (a['laps'] * L + a['lapDist']) - (b['laps'] * L + b['lapDist'])
                if v < 10 or not 0 < gap_m < L / 2:
                    continue
                gap = gap_m / v
                if gap <= max(gaps):
                    samples.append((et, gap, a['id'], b['id'], a['place'], b['laps']))
        prev = (et, cars)
    return _battle_sets(samples, gaps, mins, joins)


def _battle_sets(samples, gaps, mins, joins):
    """battles' second half: the samples (et, gap, chaser, car ahead, its
    place, its laps), in time order, joined into fights -- the same for
    each gap / join / min. A fight is one pair's samples under the gap no
    more than join apart (a swap is the same fight); its row is (start,
    car ahead and chaser at the start, best place of the chaser, lap at the
    start, how long, the closest gap). Each pair's samples are joined on
    their own, which is what the old pass did one sample at a time."""
    import numpy as np
    result = []
    if not samples:
        for g in gaps:
            for jn in joins:
                for m in mins:
                    result.append((g, m, jn, []))
        return result
    et = np.array([x[0] for x in samples], dtype=float)
    gap = np.array([x[1] for x in samples], dtype=float)
    aid = np.array([x[2] for x in samples], dtype=np.int64)
    bid = np.array([x[3] for x in samples], dtype=np.int64)
    apl = np.array([x[4] for x in samples], dtype=np.int64)
    blap = np.array([x[5] for x in samples], dtype=np.int64)
    key = np.minimum(aid, bid) * (1 << 20) + np.maximum(aid, bid)
    srt = np.argsort(key, kind='stable')          # by pair, time order kept
    for g in gaps:
        sel = srt[gap[srt] <= g]
        k, t = key[sel], et[sel]
        for jn in joins:
            if len(sel):
                new = np.ones(len(sel), dtype=bool)
                new[1:] = (k[1:] != k[:-1]) | ((t[1:] - t[:-1]) > jn)
                starts = np.flatnonzero(new)
                ends = np.append(starts[1:], len(sel))
                t0, t1 = t[starts], t[ends - 1]
                gmin = np.minimum.reduceat(gap[sel], starts)
                pmin = np.minimum.reduceat(apl[sel], starts)
                b0, a0, l0 = bid[sel][starts], aid[sel][starts], blap[sel][starts] + 1
                dur = t1 - t0
            for m in mins:
                if not len(sel):
                    result.append((g, m, jn, []))
                    continue
                keep = dur >= m
                result.append((g, m, jn, sorted(zip(
                    t0[keep].tolist(), b0[keep].tolist(), a0[keep].tolist(), pmin[keep].tolist(),
                    l0[keep].tolist(), [round(x, 1) for x in dur[keep].tolist()],
                    [round(x, 2) for x in gmin[keep].tolist()]))))
    return result

# Contacts. rF2's recording has no collision in it, so this is read from
# the cars' movement: two cars close enough to be touching (centres within
# CONTACT_ALONG along the track and CONTACT_SIDE across it) AND, within
# CONTACT_WINDOW s, a jolt no driver makes on purpose -- a sideways jerk of
# CONTACT_LAT m/s2 or more, or one car slowing CONTACT_DECEL_DIFF m/s2
# harder than the other (both braking hard together is a braking zone, not
# a hit). Being side by side on its own is a battle, never a contact.
CONTACT_ALONG = 5.0
CONTACT_SIDE = 2.3
CONTACT_WINDOW = 3            # frames either side
CONTACT_LAT = 15.0
CONTACT_DECEL_DIFF = 10.0
CONTACT_OVERLAP = (2.5, 1.5)  # this close is cars inside each other: a contact
CONTACT_JOIN = 3.0            # s: the same pair again this soon is the same one

# rF2's own impacts, from the race's .Vcr: [(t, car, other car or None)],
# None meaning a wall or object. Set before race_events for a finished race
# (the replay is only complete once the session is over); None when there is
# no replay, so contacts are the detector's alone. Checked on Adelaide R1 4:
# the replay has the harder hits the detector misses (Santos into Trigueiros)
# and the detector the light touches the replay never logs (Cardoso/Sousa).
IMPACTS = None
# The other-car byte for an object (lordp.github.io/rFactor2-VCR-format,
# "incidents", class 2 type 17): 106 post, 107 sign, 112 immovable (walls).
# 109 (a wing) and 108 (seen, not documented: likely debris) are bits of
# cars on the track, not something a car crashed into: left out.
IMPACT_OBJECTS = (106, 107, 112)
WALL_JOIN = 3.0               # s: one car's object hits this close are one


# The replay's detachable-part bits, low bit first (lordp's 'driver' page).
DAMAGE_PARTS = ['front-left wheel', 'front-right wheel', 'rear-left wheel',
                'rear-right wheel', 'front wing', 'rear wing'] + ['debris'] * 12
IMPACT_NEAR = 5.5             # m: another car this close at a hit is the one it hit

# rF2's contact record (class 1 type 6: 0x25/0x0c, 10 bytes; bytes 6-9 a f32
# timestamp = the replay time). Checked 11-12 Dec 2026 against what the user
# watched in Mount Panorama R1 1 (BMW M2 G87, ~50 moments):
#   * two cars whose records carry the SAME timestamp bytes hit each other;
#   * a record with no partner and no car within IMPACT_NEAR is a wall/object;
#     no partner but a car that close: a contact the other car has no record of;
#   * byte 0 = side of the car hit (right / left), byte 2 = front to rear.
# Only the bands seen in those checks are named; any other value is kept raw.
# Light taps can leave no record at all, so no record is not "no contact".
CONTACT_SIDE_BANDS = ((31, 35, 'right'), (52, 64, 'centre'), (75, 87, 'left'))  # centre: agreed 12 Dec 2026 (rear-end hits 60, 62, 64, 52)
CONTACT_LONG_BANDS = ((3, 4, 'front'), (50, 60, 'side'), (120, 124, 'rear'))


def contact_where(b0, b2):
    """[byte 0, byte 2, label or None] for one car's contact record."""
    side = next((n for lo, hi, n in CONTACT_SIDE_BANDS if lo <= b0 <= hi), None)
    pos = next((n for lo, hi, n in CONTACT_LONG_BANDS if lo <= b2 <= hi), None)
    label = ' '.join(x for x in (side, pos) if x) or None
    return [b0, b2, label]


def recorder_impacts(frames):
    """The same list from the recording itself (recorder 2026.12.01.1 on:
    each car's last-impact time from telemetry, so a new time is a new hit).
    Telemetry does not say what was hit: the nearest car within IMPACT_NEAR
    metres at that moment, else a wall. [] for older recordings."""
    out, last = [], {}
    if _cols(frames) is not None:        # a replay's frames carry no telemetry
        return out
    for f in frames:
        hits = []
        for c in f['cars']:
            imp = c.get('impact')
            if not imp:
                continue
            # The first value seen is a hit from before the recording began
            # (or 0, none yet): only a change after it is a new one.
            prev = last.get(c['id'])
            last[c['id']] = imp[0]
            if prev is not None and imp[0] > 0 and imp[0] != prev:
                hits.append((imp[0], c))
        for t, c in hits:
            other, best = None, IMPACT_NEAR
            # Two cars with a hit at the same instant hit each other: only
            # those are candidates then, however close a third car is (a
            # concertina in a slow corner has three or four within reach).
            same = [o for tt, o in hits if o is not c and abs(tt - t) < 0.005]
            if c.get('pos'):
                x, z = c['pos']
                for o in (same or f['cars']):
                    if o['id'] != c['id'] and o.get('pos'):
                        dd = ((o['pos'][0] - x) ** 2 + (o['pos'][1] - z) ** 2) ** 0.5
                        if dd < best:
                            other, best = o['id'], dd
            out.append((t, c['id'], other))
    return out


# Damage from the paired replay, read with the impacts: {car: [(t, bits)]}.
REPLAY_DAMAGE = {}


WHEELS = ('front-left', 'front-right', 'rear-left', 'rear-right')
DAMAGE_JOIN = 3.0             # s: damage steps this close on one car are one event


def tele_damage(rec):
    out = {}
    for d in rec.get('damage') or []:
        out.setdefault(d['id'], []).append(
            [round(d['et'], 2), d['dent'], d['flat'], d['off'], d['flags']])
    return out


def tele_damage_events(rec):
    """[(et, car, [what])] from the recorder's damage records: a wheel
    lost, a puncture, bodywork lost, a dent gone heavy (2), or a new light
    one (1)."""
    out, prev = [], {}
    for d in rec.get('damage') or []:
        p = prev.get(d['id'], {'dent': [0] * 8, 'flat': 0, 'off': 0, 'flags': 0})
        prev[d['id']] = d
        what = []
        for w in range(4):
            if d['off'] >> w & 1 and not p['off'] >> w & 1:
                what.append(WHEELS[w] + ' wheel off')
            elif d['flat'] >> w & 1 and not p['flat'] >> w & 1:
                what.append(WHEELS[w] + ' puncture')
        if d['flags'] & 1 and not p['flags'] & 1:
            what.append('bodywork lost')
        if any(a == 2 and b < 2 for a, b in zip(d['dent'], p['dent'])):
            what.append('heavy damage')
        elif any(a == 1 and b == 0 for a, b in zip(d['dent'], p['dent'])):
            what.append('light damage')     # a small knock: low in the director's rank
        if what:
            out.append((d['et'], d['id'], what))
    # One crash is several records in a second or two (dents spread, then a
    # part comes off): steps on the same car within DAMAGE_JOIN s of the
    # previous are one event, at the first, saying the worst of it.
    joined = []
    for et, cid, what in out:
        j = next((x for x in reversed(joined[-6:]) if x[1] == cid and et - x[3] <= DAMAGE_JOIN), None)
        if j:
            j[2] += [w for w in what if w not in j[2]]
            j[3] = et
        else:
            joined.append([et, cid, list(what), et])
    for j in joined:
        if len(j[2]) > 1:
            j[2] = [w for w in j[2] if w != 'light damage']
            if any(w != 'heavy damage' for w in j[2]):
                j[2] = [w for w in j[2] if w != 'heavy damage']
    return [(et, cid, what) for et, cid, what, _ in joined]


def damage_changes(frames):
    """{car: [[et, bits], ...]} at each change of its damage bits, for the
    page's damage panel. {} when the race has no damage data."""
    cols = _cols(frames)
    if cols is not None:
        return _damage_changes_cols(cols)
    out, now = {}, {}
    for f in frames:
        for c in f['cars']:
            b = c.get('damage') or 0
            if b != now.get(c['id'], 0):
                out.setdefault(c['id'], []).append([round(f['et'], 2), b])
                now[c['id']] = b
    return out


def apply_replay_damage(frames):
    """Each car's damage bits onto a recording's frames, from REPLAY_DAMAGE
    (what a race read from the replay itself already has)."""
    if not REPLAY_DAMAGE:
        return
    for cid, xs in REPLAY_DAMAGE.items():
        ts = [t for t, _ in xs]
        for f in frames:
            i = bisect.bisect_right(ts, f['et'])
            if i:
                for c in f['cars']:
                    if c['id'] == cid:
                        c['damage'] = xs[i - 1][1]
                        break


def replay_impacts(vcr, roster):
    return replay_cached('impacts', vcr, lambda: _replay_impacts(vcr, roster),
                         extra=repr(sorted((str(k), r.get('driver')) for k, r in roster.items())))


def _replay_impacts(vcr, roster):
    """rF2's impact events (0x45/0x22, 33 bytes; the last byte the other
    car's slot or one of IMPACT_OBJECTS) from a .Vcr, with cars as roster ids --
    matched by driver name, since a recording's ids need not be the replay's
    slots. [] when it cannot be read."""
    import vcrdecode
    try:
        d = vcrdecode.load(vcr)
        info, o = vcrdecode.parse_header(d)
    except Exception as e:
        print('  ! impacts: could not read %s (%s)' % (os.path.basename(vcr), e))
        return []
    by_name = {r['driver']: cid for cid, r in roster.items()}
    slot = {s: by_name.get(r['driver']) for s, r in info['roster'].items()}
    out, tick = [], vcrdecode.TICK
    REPLAY_DAMAGE.clear()
    now = {}
    where = {}                   # replay slot -> (x, z) at its last car record
    recs = []                    # 10-byte contact records: (t, slot, bytes, nearest slot, m)
    try:
        while o + 6 <= len(d):
            t, cnt = tick.unpack_from(d, o)
            o += 6
            for _ in range(cnt):
                cid, b1, b2, b3 = d[o], d[o + 1], d[o + 2] & 0x7F, (d[o + 3] & 0xF8) | 5
                ln = b1 | ((b2 & 1) << 8)
                p = o + 5
                if b3 == 0x05 and ln == 65 and slot.get(cid) is not None:
                    # The car state's detachable-part bits (vcrdecode).
                    bits = (d[p + 4] | (d[p + 5] << 8) | (d[p + 6] << 16)) & 0x3FFFF
                    if bits != now.get(cid, 0):
                        REPLAY_DAMAGE.setdefault(slot[cid], []).append((t, bits))
                    now[cid] = bits
                    x, z = struct.unpack_from('<f', d, p + 41)[0], struct.unpack_from('<f', d, p + 49)[0]
                    if abs(x) < 1e5 and abs(z) < 1e5:
                        where[cid] = (x, z)
                elif cid != 255 and b3 == 0x45 and b2 == 0x22 and ln == 33:
                    a, other = slot.get(cid), d[p + 32]
                    if a is not None:
                        if other in IMPACT_OBJECTS:
                            out.append((t, a, None, None))
                        elif other != cid and slot.get(other) is not None:
                            out.append((t, a, slot[other], None))
                elif cid != 255 and b3 == 0x25 and b2 == 0x0c and ln == 10 and slot.get(cid) is not None:
                    near, best = None, IMPACT_NEAR
                    me = where.get(cid)
                    if me:
                        for s2, q in where.items():
                            if s2 != cid and slot.get(s2) is not None:
                                dd = ((q[0] - me[0]) ** 2 + (q[1] - me[1]) ** 2) ** 0.5
                                if dd < best:
                                    near, best = s2, dd
                    recs.append((t, cid, bytes(d[p:p + 10]), near))
                o = p + ln
    except (IndexError, struct.error):
        pass                     # a torn last tick: everything before it stands
    # The contact records: same timestamp bytes = the two cars hit each other.
    from collections import defaultdict
    by_ts = defaultdict(set)
    for t, cid, b, near in recs:
        by_ts[b[6:10]].add(cid)
    for t, cid, b, near in recs:
        w = {slot[cid]: contact_where(b[0], b[2]) + [b.hex()]}
        partners = [s for s in by_ts[b[6:10]] if s != cid]
        if partners:
            other = near if near in partners else partners[0]
            out.append((t, slot[cid], slot[other], w))
        elif near is not None:
            out.append((t, slot[cid], slot[near], w))
        else:
            out.append((t, slot[cid], None, w))
    out.sort(key=lambda x: x[0])
    return out


# The live feed asks for the contacts of the same race again every few
# seconds, a little longer each time -- a third of each refresh late in a long
# race. A contact needs only a few seconds either side of it, so the earlier
# answer is kept (in the live worker process) and only the last
# CONTACT_REDO s and the new frames are looked at again.
CONTACT_REDO = 30.0
_contact_memo = {'key': None, 'upto': None, 'out': []}


def contacts(frames):
    """[(et, car, other car, place, lap, 'side'/'rear'), ...]. car is the
    one behind (either, when level)."""
    L = frames[0].get('trackLength') or 0 if frames else 0
    if L <= 0:
        return []
    key = (frames[0]['et'], L)
    m = _contact_memo
    if m['key'] == key and m['upto'] is not None and frames[-1]['et'] >= m['upto']:
        cutoff = m['upto'] - CONTACT_REDO
        keep = [o for o in m['out'] if o[0] < cutoff]
        # Seen-recently pairs, as the full pass would have them at cutoff.
        last = {}
        for o in keep:
            if o[0] >= cutoff - CONTACT_JOIN - 5.0:
                last[tuple(sorted((o[1], o[2])))] = o[0]
        i0 = bisect.bisect_left(frame_ets(frames), cutoff - 10.0)
        out = keep + _contacts_scan(frames[i0:], L, cutoff, last)
    else:
        out = _contacts_scan(frames, L, None, {})
    m.update(key=key, upto=frames[-1]['et'], out=out)
    return sorted(out)


# Possible touches: two cars' bodies meeting, from their positions alone.
# Each car is a TOUCH_LEN x TOUCH_WID rectangle on its world position,
# pointing the way it is moving; positions are stepped TOUCH_SUB times
# between frames, and the rectangles overlapping is a touch. No jolt is
# asked for, so this catches the light rubs of a close fight that leave no
# mark in rF2's own impacts -- and now and then two cars that only looked
# that close: 'possible', never a contact. Sized on COTA R1 1 (3 Dec 2026)
# against an organiser's incident list: 33 of its 35 incidents found, 3 of
# ours not in it. Recordings only (a replay's rows carry no world position).
TOUCH_LEN = 4.6
TOUCH_WID = 1.95
TOUCH_SUB = 4
TOUCH_NEAR = 8.0              # m: centres further apart are not looked at
TOUCH_JOIN = 3.0              # s: the same pair again this soon is the same one
_touch_memo = {'key': None, 'upto': None, 'out': []}

# Each class's real size, the radar's table (rF2SkrOverlay CarState.cpp:
# published length x width of a representative car; GT4/TCR/formula are
# class-typical). Matched on the car's class, then its name; first match
# wins, none = TOUCH_LEN x TOUCH_WID. rF2 gives no per-car size.
CAR_SIZES = (('GTE', 4.56, 2.04), ('GT3', 4.60, 2.00), ('GT4', 4.40, 1.90),
             ('TCR', 4.30, 1.80), ('TOURING', 4.30, 1.80), ('BTCC', 4.30, 1.80),
             ('TRUCK', 4.90, 2.00), ('NASCAR', 4.90, 2.00), ('DPI', 4.76, 1.90),
             ('LMP', 4.74, 1.90), ('PROTOTYPE', 4.74, 1.90), ('INDYCAR', 5.08, 2.00),
             ('IR18', 5.08, 2.00), ('FORMULA', 5.00, 1.80),
             # BMW M2 (G87), GTC's car: 4580 x 1887 mm, published.
             ('M2_G87', 4.58, 1.89), ('BMW_M2', 4.58, 1.89), ('BMW M2', 4.58, 1.89))
# The test was tuned on M2 G87s (COTA R1 1) at 1.95 wide against a real
# 1.89: position noise wants a little more. Every class gets the same.
TOUCH_TRIM = -0.06
CAR_DIMS = {}                 # car id -> (length, width), set per race


def car_dims(roster):
    """{id: (length, width)} for a race's roster, from CAR_SIZES."""
    out = {}
    for cid, r in (roster or {}).items():
        for key in ('carClass', 'vehicle'):
            s = (r.get(key) or '').upper()
            hit = next((x for x in CAR_SIZES if x[0] in s), None)
            if hit:
                out[cid] = (hit[1], hit[2] - TOUCH_TRIM)
                break
    return out


def _box_gap(pa, ha, pb, hb, da=None, db=None):
    """The gap between two car rectangles (negative: they overlap), by the
    separating axes: each car's own length and width directions. da, db:
    each car's (length, width), else TOUCH_LEN x TOUCH_WID."""
    dx, dz = pb[0] - pa[0], pb[1] - pa[1]
    la, wa = da or (TOUCH_LEN, TOUCH_WID)
    lb, wb = db or (TOUCH_LEN, TOUCH_WID)
    la, wa, lb, wb = la / 2.0, wa / 2.0, lb / 2.0, wb / 2.0
    best = -1e9
    for ux, uz in (ha, (-ha[1], ha[0]), hb, (-hb[1], hb[0])):
        ra = la * abs(ha[0] * ux + ha[1] * uz) + wa * abs(-ha[1] * ux + ha[0] * uz)
        rb = lb * abs(hb[0] * ux + hb[1] * uz) + wb * abs(-hb[1] * ux + hb[0] * uz)
        best = max(best, abs(dx * ux + dz * uz) - ra - rb)
    return best


def touches(frames):
    """[(et, car behind, car ahead, place, lap, 'side'/'rear'), ...]."""
    if not frames or _cols(frames) is not None:
        return []
    L = frames[0].get('trackLength') or 0
    key = (frames[0]['et'], L)
    m = _touch_memo
    i0, keep, last = 1, [], {}
    if m['key'] == key and m['upto'] is not None and frames[-1]['et'] >= m['upto']:
        # Live: only the last CONTACT_REDO s and the new frames again.
        cutoff = m['upto'] - CONTACT_REDO
        keep = [o for o in m['out'] if o[0] < cutoff]
        for o in keep:
            last[frozenset((o[1], o[2]))] = o[0]
        i0 = max(1, bisect.bisect_left(frame_ets(frames), cutoff - 5.0))
    else:
        cutoff = None
    out, head = [], {}
    for i in range(i0, len(frames)):
        f0, f1 = frames[i - 1], frames[i]
        dt = f1['et'] - f0['et']
        if f1['gamePhase'] != 5 or not 0.05 < dt < 0.5:
            continue
        was = {c['id']: c for c in f0['cars']}
        cs = []
        for c in f1['cars']:
            p = was.get(c['id'])
            if (not p or c['inPits'] or p['inPits'] or c['finishStatus']
                    or not c.get('pos') or not p.get('pos')):
                continue
            vx, vz = c['pos'][0] - p['pos'][0], c['pos'][1] - p['pos'][1]
            sp = (vx * vx + vz * vz) ** 0.5
            if c.get('yaw') is not None:
                # rF2's own orientation (recorder 2026.12.04.3 on): where
                # the car points, right in a slide or a spin. Sign does not
                # matter -- a box turned half round is the same box.
                head[c['id']] = (math.sin(c['yaw']), math.cos(c['yaw']))
            elif sp / dt > 3.0:               # slower: keep the heading it had
                head[c['id']] = (vx / sp, vz / sp)
            if c['id'] in head:
                cs.append((c, p['pos'], c['pos'], head[c['id']]))
        if cutoff is not None and f1['et'] < cutoff:
            continue                          # only here for the headings
        for x in range(len(cs)):
            for y in range(x + 1, len(cs)):
                a, b = cs[x], cs[y]
                if abs(a[2][0] - b[2][0]) > TOUCH_NEAR or abs(a[2][1] - b[2][1]) > TOUCH_NEAR:
                    continue
                pair = frozenset((a[0]['id'], b[0]['id']))
                for k in range(1, TOUCH_SUB + 1):
                    u = k / TOUCH_SUB
                    pa = (a[1][0] + (a[2][0] - a[1][0]) * u, a[1][1] + (a[2][1] - a[1][1]) * u)
                    pb = (b[1][0] + (b[2][0] - b[1][0]) * u, b[1][1] + (b[2][1] - b[1][1]) * u)
                    if _box_gap(pa, a[3], pb, b[3], CAR_DIMS.get(a[0]['id']),
                                CAR_DIMS.get(b[0]['id'])) >= 0.0:
                        continue
                    t = f0['et'] + dt * u
                    if pair in last and t - last[pair] <= TOUCH_JOIN:
                        last[pair] = t
                        continue
                    last[pair] = t
                    ca, cb = a[0], b[0]
                    if (ca['laps'] * L + ca['lapDist']) > (cb['laps'] * L + cb['lapDist']):
                        ca, cb = cb, ca       # ca: the car behind
                    # Side to side when the gap is across the cars, not along.
                    dx, dz = pb[0] - pa[0], pb[1] - pa[1]
                    along = abs(dx * a[3][0] + dz * a[3][1])
                    how = 'rear' if along > TOUCH_LEN * 0.6 else 'side'
                    out.append((round(t, 2), ca['id'], cb['id'], cb['place'], cb['laps'] + 1, how))
    out = sorted(keep + out)
    m.update(key=key, upto=frames[-1]['et'], out=out)
    return out


def _with_impacts(frames, found, impacts):
    """The detector's contacts joined with the replay's impacts: a contact
    either has is kept; where both have it, the replay's time. Returns
    (contacts, wall hits [(et, car, place, lap)]), racing only."""
    L = frames[0].get('trackLength') or 0
    ets = frame_ets(frames)

    def at(t):
        i = min(max(bisect.bisect_left(ets, t), 0), len(frames) - 1)
        f = frames[i]
        return f, {c['id']: c for c in f['cars']}

    pairs, walls = [], []
    for t, a, b, *w in sorted(impacts, key=lambda x: x[0]):
        w = w[0] if w and w[0] else {}
        f, cars = at(t)
        if f['gamePhase'] != 5 or a not in cars:
            continue
        if b is None:
            if walls and walls[-1][1] == a and t - walls[-1][4] <= WALL_JOIN:
                walls[-1][4] = t
                for k, v in w.items():
                    walls[-1][5].setdefault(k, v)
            else:
                c = cars[a]
                walls.append([t, a, c['place'], c['laps'] + 1, t, dict(w)])
            continue
        if b not in cars:
            continue
        key = frozenset((a, b))
        if pairs and any(k == key and t - last <= CONTACT_JOIN for k, _, last, _w in pairs[-8:]):
            for p in pairs[-8:]:
                if p[0] == key and t - p[2] <= CONTACT_JOIN:
                    p[2] = t
                    for k, v in w.items():
                        p[3].setdefault(k, v)
            continue
        pairs.append([key, t, t, dict(w)])

    out = list(found)
    for key, t, _, w in pairs:
        a, b = tuple(key)
        hit = [i for i, o in enumerate(out)
               if frozenset((o[1], o[2])) == key and abs(o[0] - t) <= CONTACT_JOIN]
        if hit:
            o = out[hit[0]]
            out[hit[0]] = (t,) + tuple(o[1:6]) + (True, w or None)
            continue
        f, cars = at(t)
        ca, cb = cars[a], cars[b]
        if (ca['laps'] * L + ca['lapDist']) > (cb['laps'] * L + cb['lapDist']):
            a, b, ca, cb = b, a, cb, ca          # a: the car behind
        how = 'side' if abs(ca['lateral'] - cb['lateral']) > 1.5 else 'rear'
        out.append((t, a, b, cb['place'], cb['laps'] + 1, how, True, w or None))
    # A car's 'object' hit in the same moment as a contact is that contact
    # (rF2 logs the car hit as an object for one of the two, now and then).
    touched = [(o[0], c) for o in out for c in (o[1], o[2])]
    walls = [(w[0], w[1], w[2], w[3], w[5] or None) for w in walls
             if not any(c == w[1] and -1.5 <= w[0] - t <= 2.5 for t, c in touched)]
    return sorted(out), walls


def _contacts_scan(frames, L, emit_from, last):
    """The contacts in frames; with emit_from, only those from that et on
    (the frames before it are there for the jolt measurement)."""
    cols = _cols(frames)
    if cols is not None:
        got = _contacts_scan_cols(cols, L, emit_from, last)
        if got is not None:
            return got
    ser = {}
    for f in frames:
        if f['gamePhase'] != 5:
            continue
        for c in f['cars']:
            if c['inPits'] or c['finishStatus']:
                continue
            ser.setdefault(c['id'], []).append((f['et'], c['laps'] * L + c['lapDist'], c['lateral']))
    where = {cid: {round(e[0], 2): i for i, e in enumerate(s)} for cid, s in ser.items()}

    def jolt(cid, et):
        s = ser[cid]
        i = where[cid].get(round(et, 2))
        if i is None:
            return 0.0, 0.0
        lat = dec = 0.0
        for j in range(max(2, i - CONTACT_WINDOW), min(len(s), i + CONTACT_WINDOW + 1)):
            dt1, dt0 = s[j][0] - s[j - 1][0], s[j - 1][0] - s[j - 2][0]
            if not (0.05 < dt0 < 0.5 and 0.05 < dt1 < 0.5):
                continue
            vl1 = (s[j][2] - s[j - 1][2]) / dt1
            vl0 = (s[j - 1][2] - s[j - 2][2]) / dt0
            v1 = (s[j][1] - s[j - 1][1]) / dt1
            v0 = (s[j - 1][1] - s[j - 2][1]) / dt0
            lat = max(lat, abs(vl1 - vl0) / dt1)
            dec = max(dec, (v0 - v1) / dt1)
        return lat, dec

    out = []
    for f in frames:
        if f['gamePhase'] != 5:
            continue
        if emit_from is not None and f['et'] < emit_from:
            continue
        cs = [c for c in f['cars'] if not c['inPits'] and not c['finishStatus']]
        for i in range(len(cs)):
            for j in range(i + 1, len(cs)):
                a, b = cs[i], cs[j]
                d = (a['laps'] * L + a['lapDist']) - (b['laps'] * L + b['lapDist'])
                side = a['lateral'] - b['lateral']
                if abs(d) >= CONTACT_ALONG or abs(side) >= CONTACT_SIDE:
                    continue
                key = tuple(sorted((a['id'], b['id'])))
                et = f['et']
                if key in last and et - last[key] < CONTACT_JOIN:
                    last[key] = et
                    continue
                la, da = jolt(a['id'], et)
                lb, db = jolt(b['id'], et)
                hit = (max(la, lb) >= CONTACT_LAT or abs(da - db) >= CONTACT_DECEL_DIFF
                       or (abs(d) < CONTACT_OVERLAP[0] and abs(side) < CONTACT_OVERLAP[1]))
                if not hit:
                    continue
                last[key] = et
                if abs(d) < 3.0:
                    first, other, how = a, b, 'side'
                else:
                    first, other, how = (b, a, 'rear') if d > 0 else (a, b, 'rear')
                out.append((et, first['id'], other['id'], min(a['place'], b['place']),
                            max(a['laps'], b['laps']) + 1, how))
    return out

OFF_BIN = 10.0        # m of lap per bin of the track's driven width
OFF_EDGE = (0.5, 99.5)  # percentiles of the field's lateral = the edges
OFF_BEYOND = 1.5      # m past an edge to count as off
OFF_MIN = 0.5         # s off, at least
OFF_JOIN = 3.0        # s: two excursions closer than this are one


# Off track from rF2's own wheel surfaces (recorder 26.11.30.4 on): two or
# more wheels on grass, dirt or gravel for OFF_MIN s; kerbs are on track.
# Two offs under OFF_JOIN s apart are one. Each moment is judged on its own,
# so the live feed re-checks only the last OFF_REDO s and the new frames.
# Checked on a test drive at Buddh (30 Nov 2026): every off found, the old
# edge-guessing method below found none of them.
OFF_SURFACES = (2, 3, 4)      # grass, dirt, gravel
OFF_REDO = 30.0
_off_memo = {'key': None, 'upto': None, 'out': []}


def _has_surfaces(frames):
    for f in frames[-50:]:
        for c in f['cars']:
            sf = c.get('surface')
            if sf and any(x != 255 for x in sf):
                return True
    return False


def off_tracks_surface(frames):
    """[(et, car, lap, place, size), ...] from the wheel surfaces. size: how
    long it was off, x2, plus 3 if it reached gravel, at most 10 -- the
    director's weight for it, as the old method's metres were."""
    key = (frames[0]['et'], frames[0].get('trackLength'))
    m = _off_memo
    if m['key'] == key and m['upto'] is not None and frames[-1]['et'] >= m['upto']:
        cutoff = m['upto'] - OFF_REDO
        keep = [o for o in m['out'] if o[0] < cutoff - OFF_JOIN]
        i0 = bisect.bisect_left(frame_ets(frames), cutoff - OFF_JOIN)
        out = keep + _off_scan(frames[i0:], cutoff - OFF_JOIN)
    else:
        out = _off_scan(frames, None)
    m.update(key=key, upto=frames[-1]['et'], out=out)
    return sorted(out)


def _off_scan(frames, emit_from):
    runs = {}                       # car -> [start et, end et, lap, place, gravel]
    out = []

    def close(cid, r):
        secs = r[1] - r[0]
        # An off already under way where a re-check starts was kept from last time.
        if emit_from is not None and r[0] <= frames[0]['et']:
            return
        if secs >= OFF_MIN and (emit_from is None or r[0] >= emit_from):
            out.append((r[0], cid, r[2], r[3], round(min(10.0, secs * 2 + (3 if r[4] else 0)), 1)))
    for f in frames:
        et = f['et']
        green = f['gamePhase'] == 5
        for c in f['cars']:
            sf = c.get('surface') or ()
            off = (green and not c['inPits'] and not c['finishStatus']
                   and sum(1 for x in sf if x in OFF_SURFACES) >= 2)
            r = runs.get(c['id'])
            if off:
                if r and et - r[1] <= OFF_JOIN:
                    r[1] = et
                    r[4] = r[4] or 4 in sf
                else:
                    if r:
                        close(c['id'], r)
                    runs[c['id']] = [et, et, c['laps'] + 1, c['place'], 4 in sf]
    for cid, r in runs.items():
        close(cid, r)
    return out


def off_tracks(frames):
    if frames and _cols(frames) is None and _has_surfaces(frames):
        return off_tracks_surface(frames)
    return off_tracks_edges(frames)


def off_tracks_edges(frames):
    """Moments a car leaves the track: [(et, car, lap, place, metres), ...].

    A recording has no track width, only each car's lateral offset from the
    centre line, so the edges are taken from where the WHOLE FIELD drives:
    per 10 m of lap, the 0.5th and 99.5th percentile of every car's lateral
    at green, out of the pits. A car more than OFF_BEYOND past that for
    OFF_MIN s is off. Measured on Monza (15 cars, 93 min): 51 moments, the
    big ones lining up with the time losses already found there.
    """
    import numpy as np
    cols = _cols(frames)
    if cols is not None:
        return _off_tracks_edges_cols(cols)
    L = frames[0].get('trackLength') or 0 if frames else 0
    if L <= 0:
        return []
    nb = int(L // OFF_BIN) + 1
    samples = [[] for _ in range(nb)]
    rows = []
    for f in frames:
        if f['gamePhase'] != 5:
            continue
        for c in f['cars']:
            d = c['lapDist']
            if c['inPits'] or c['finishStatus'] or not 0 <= d <= L:
                continue
            b = int(d // OFF_BIN)
            samples[b].append(c['lateral'])
            rows.append((f['et'], c['id'], b, c['lateral'], c['laps'] + 1, c['place']))
    lo = np.full(nb, -1e9)
    hi = np.full(nb, 1e9)
    for b, s in enumerate(samples):
        if len(s) >= 200:               # too few cars past here to know the edge
            lo[b], hi[b] = np.percentile(s, OFF_EDGE)
    per = {}
    for et, cid, b, x, lap, place in rows:
        out = max(lo[b] - OFF_BEYOND - x, x - hi[b] - OFF_BEYOND)
        if out > 0:
            per.setdefault(cid, []).append((et, out + OFF_BEYOND, lap, place))
    res = []
    for cid, xs in per.items():
        _off_runs(cid, xs, res)
    return sorted(res)


def _off_runs(cid, xs, res):
    """off_tracks_edges' joining of one car's off moments (et, metres,
    lap, place) into excursions, onto res."""
    cur = None
    for et, out, lap, place in xs:
        if cur and et - cur[1] < OFF_JOIN:
            cur[1] = et
            cur[2] = max(cur[2], out)
            continue
        if cur and cur[1] - cur[0] >= OFF_MIN:
            res.append((cur[0], cid, cur[3], cur[4], round(cur[2], 1)))
        cur = [et, et, out, lap, place]
    if cur and cur[1] - cur[0] >= OFF_MIN:
        res.append((cur[0], cid, cur[3], cur[4], round(cur[2], 1)))


def place_after_pit(frames, cid, et):
    """(place, exit et): the car's place on completing its first full lap
    after the pit exit following et, and when it left the lane. Either is
    None if it never happens (retired, race over)."""
    import bisect
    ets = frame_ets(frames)
    cols = _cols(frames)
    if cols is not None:
        return _place_after_pit_cols(cols, ets, cid, et)
    target, exit_et = None, None
    for f in frames[bisect.bisect_left(ets, et):]:
        c = next((c for c in f['cars'] if c['id'] == cid), None)
        if c is None or c['finishStatus'] > 1:
            return None, exit_et
        if target is None:
            if not c['inPits']:
                target = c['laps'] + 1      # out of the lane: one more lap
                exit_et = round(f['et'], 2)
        elif c['laps'] >= target and c['place'] > 0:
            return c['place'], exit_et
        if c['finishStatus'] == 1 and target is not None and c['laps'] < target:
            return (c['place'] if c['place'] > 0 else None), exit_et
    return None, exit_et


def _next_line(frames, cid, et):
    """When car cid next crosses the line after et (its lap count going
    up), or None. The tower holds a stop's time on screen until then."""
    cols = _cols(frames)
    if cols is not None:
        return _next_line_cols(cols, cid, et)
    lo, hi = 0, len(frames)
    while lo < hi:
        mid = (lo + hi) // 2
        if frames[mid]['et'] < et:
            lo = mid + 1
        else:
            hi = mid
    laps = None
    for f in frames[lo:]:
        c = next((c for c in f['cars'] if c['id'] == cid), None)
        if c is None:
            continue
        if laps is None or c['inPits']:
            laps = c['laps']            # a line crossed in the pit lane does not count
        elif c['laps'] > laps:
            return round(f['et'], 2)
    return None


def flag_changes(frames):
    """[[et, fcy, sector mask], ...] at every change of the yellows: fcy 1
    while rF2's phase is 6 (full-course yellow), the mask bit 0/1/2 for a
    local yellow in sector 1/2/3 (recorder 26.11.30 and later; 0 before)."""
    cols = _cols(frames)
    if cols is not None:
        return _flag_changes_cols(cols)
    out, last = [], None
    for f in frames:
        cur = (1 if f['gamePhase'] == 6 else 0, int(f.get('sectorYellow') or 0)
               if f['gamePhase'] in (5, 6) else 0)
        if cur != last:
            out.append([round(f['et'], 2), cur[0], cur[1]])
            last = cur
    return out


def start_lights(rec):
    """The start lights panel's data, races only:
    {'greens': [[et, kind, since], ...], 'reds': [[et, lit, of], ...]}.
    greens: every time the race went green -- kind 'standing' or 'rolling'
    for the start (standing when the field sat still in the second before
    it), 'restart' after a full-course yellow or a stopped race; since is
    when the phase before it began, so a countdown never starts earlier.
    reds: rF2's own lights from the recorder (2026.12.04 on), lit of how
    many, at each change; empty otherwise and the page keeps its own time."""
    frames = rec['frames']
    n = len(frames)
    if not n or not frames[0].get('isRace'):
        return None
    cols = _cols(frames)
    if cols is not None:
        phase, ets = cols.phase.tolist(), cols.et.tolist()
    else:
        phase, ets = [f['gamePhase'] for f in frames], [f['et'] for f in frames]
    greens, since, started = [], 0, False
    for i in range(1, n):
        if phase[i] == phase[i - 1]:
            continue
        if phase[i] == 5:
            was = phase[i - 1]
            if was in (6, 7) and started:
                greens.append([round(ets[i], 2), 'restart', round(ets[since], 2)])
            elif was < 5 and not started:
                a, b = frames[max(0, i - 6)], frames[i - 1]
                was_at = {c['id']: c['lapDist'] for c in a['cars']}
                moved = sorted(abs(c['lapDist'] - was_at[c['id']]) for c in b['cars']
                               if c['id'] in was_at and not c.get('inPits'))
                still = not moved or moved[len(moved) // 2] < 2.0
                greens.append([round(ets[i], 2), 'standing' if still else 'rolling',
                               round(ets[since], 2)])
            started = True
        since = i
    reds = [[round(x['et'], 2), min(x['frame'], x['reds']), x['reds']]
            for x in rec.get('lights') or [] if x['reds'] and x['phase'] < 5]
    return {'greens': greens, 'reds': reds}


def sector_bounds(frames):
    """Where sectors 2 and 3 start, in metres of lap distance: the median
    lap distance of cars as their sector 1 (then 2) time first appears.
    None when the recording has no sector times."""
    import statistics
    cols = _cols(frames)
    if cols is not None:
        s1, s2 = _sector_samples_cols(cols)
    else:
        s1, s2 = _sector_samples(frames)
    if len(s1) < 5 or len(s2) < 5:
        return None
    return [round(statistics.median(s1), 1), round(statistics.median(s2), 1)]


def _sector_samples(frames):
    s1, s2, prev = [], [], {}
    for f in frames:
        if f['gamePhase'] != 5:
            continue
        for c in f['cars']:
            p = prev.get(c['id'])
            if p and not c['inPits'] and c['laps'] == p[0]:
                if p[1] <= 0 < c['curS1']:
                    s1.append(c['lapDist'])
                if p[2] <= 0 < c['curS2']:
                    s2.append(c['lapDist'])
            prev[c['id']] = (c['laps'], c['curS1'], c['curS2'])
    return s1, s2


def race_results(frames, events, roster):
    """The broadcast cards' data: when the green flag fell, when the last
    car took the chequered flag, and the finishing order --
    [{'id', 'place', 'grid', 'time', 'gap', 'best', 'pits', 'pen', 'out'}].
    time is the winner's race time; gap the rest's to the winner in
    seconds, or laps down; out True for a car that did not finish."""
    cols = _cols(frames)
    if cols is not None:
        return _race_results_cols(cols, events, roster)
    green = next((f['et'] for f in frames if f['gamePhase'] == 5), None)
    if green is None or not frames:
        return None
    fin, laps_at, seen = {}, {}, {}
    for f in frames:
        for c in f['cars']:
            # Each car as last seen racing -- up to its flag, or the end of
            # its race: the file's last frame is after the session, when
            # cars have gone back to the garage (2026-12-06: only 3 cars,
            # a back-marker first).
            if c['id'] not in fin and f['gamePhase'] >= 5:
                seen[c['id']] = c
            if c['finishStatus'] == 1 and c['id'] not in fin:
                # The lap that just started began on the line: rF2's own
                # crossing time, exact, where the frame is 0.2 s coarse.
                ls = c.get('lapStartET') or 0
                fin[c['id']] = ls if f['et'] - 2.0 <= ls <= f['et'] else f['et']
                laps_at[c['id']] = c['laps']
    return _results_rows({'cars': list(seen.values())} if seen else frames[-1],
                         green, fin, laps_at, events, roster)


def _results_rows(last, green, fin, laps_at, events, roster):
    """race_results' table from the last frame, the green flag, each
    finisher's flag time and laps."""
    pits = {}
    for e in events:
        if e[1] == 'pit':
            pits[e[2]] = pits.get(e[2], 0) + 1
    # Classified by the race, not rF2's place at the end: finishers by laps
    # done then when they crossed; then cars still running by laps and
    # distance; then cars out, the same way (2026-12-06).
    def order(c):
        cid = c['id']
        if cid in fin:
            return (0, -laps_at.get(cid, c['laps']), fin[cid])
        return (2 if c['finishStatus'] > 1 else 1, -c['laps'], -(c.get('lapDist') or 0))
    cars = sorted(last['cars'], key=order)
    if not cars:
        return None
    cars = [dict(c, place=k) for k, c in enumerate(cars, 1)]
    win = cars[0]
    wt = fin.get(win['id'])
    rows = []
    for c in cars:
        cid = c['id']
        r = roster.get(cid) or roster.get(str(cid)) or {}
        row = {'id': cid, 'place': c['place'], 'grid': r.get('startPlace') or 0,
               'best': round(c['bestLap'], 3) if c['bestLap'] > 0 else None,
               'pits': pits.get(cid, 0), 'pen': c['penalties'],
               # Out only when rF2 says so (retired, disqualified). A car with
               # no flag yet when the data ends -- a recording that stops a
               # few metres before its line -- is classified, not retired.
               'out': c['finishStatus'] > 1,
               'time': None, 'gap': None}
        if c is win and wt is not None:
            row['time'] = round(wt - green, 3)
        if cid in fin:
            row['at'] = round(fin[cid], 2)   # when it took the flag (the caption's "takes P3")
        if c is win:
            pass
        elif cid in fin and wt is not None:
            down = laps_at.get(win['id'], 0) - laps_at.get(cid, 0)
            row['gap'] = '+%d L' % down if down > 0 else round(fin[cid] - wt, 3)
        elif not row['out'] and cid not in fin and wt is not None:
            # Still on its last lap when the data ends: laps down, if any.
            # (the lap it is on counts: it is finishing it)
            down = laps_at.get(win['id'], 0) - c['laps'] - 1
            row['gap'] = '+%d L' % down if down > 0 else None
        rows.append(row)
    return {'green': round(green, 2),
            'flag': round(max(fin.values()), 2) if fin else None,
            'rows': rows}


def pit_stops(frames):
    """Every pit stop's STATIONARY time: [car, from et, to et]. Stationary is
    in the pit lane and moving under 0.5 m/s along the lap; the longest such
    run in one pit-lane visit is the stop (a short halt in the queue at the
    lane's entry is not)."""
    cols = _cols(frames)
    if cols is not None:
        return _pit_stops_cols(cols)
    seqs = {}
    for f in frames:
        for c in f['cars']:
            seqs.setdefault(c['id'], []).append((f['et'], c['lapDist'], c['inPits']))
    out = []
    for cid, seq in seqs.items():
        best, run = None, None
        for k in range(1, len(seq)):
            (t0, d0, p0), (t1, d1, p1) = seq[k - 1], seq[k]
            if not p1:
                if best and best[1] - best[0] >= 1.0:
                    out.append([cid, round(best[0], 2), round(best[1], 2)])
                best, run = None, None
                continue
            dt = t1 - t0
            still = dt > 0 and abs(d1 - d0) / dt < 0.5
            if still:
                run = [run[0] if run else t0, t1]
                if not best or run[1] - run[0] > best[1] - best[0]:
                    best = list(run)
            else:
                run = None
        if best and best[1] - best[0] >= 1.0:
            out.append([cid, round(best[0], 2), round(best[1], 2)])
    out.sort(key=lambda s: s[1])
    return out


def race_events(frames, battle=None):
    """battle: (gap, for at least, apart under) to work out battles for that
    one setting only -- live mode, where only the setting in use is shown.
    None: every combination the page offers (a finished race: switching is
    then instant)."""
    if not frames:
        return []
    ets = frame_ets(frames)
    cols = _cols(frames)
    places = {}                      # frame index -> {car: place}, as asked for

    def order_at(et):
        i = min(len(frames) - 1, bisect.bisect_left(ets, et))
        d = places.get(i)
        if d is None:
            if cols is not None:
                d = dict(zip(cols.cells['id'][i].tolist(), range(1, cols.nc + 1)))
            else:
                d = {c['id']: c['place'] for c in frames[i]['cars']}
            places[i] = d
        return d

    if cols is not None:
        in_pits, ev, passes, green, settled, half = _race_scan_cols(cols)
    else:
        in_pits, ev, passes, green, settled, half = _race_scan(frames)

    def near_pits(cid, et, span=5.0):
        xs = in_pits.get(cid)
        if not xs:
            return False
        i = bisect.bisect_left(xs, et - span)
        return i < len(xs) and xs[i] <= et + span

    is_race = bool(frames[0].get('isRace'))
    # A car standing still (a long stop in the box or garage, not always
    # flagged in the pit lane): cars going by it are not passes -- the pit
    # stop's own event tells the places, from the stop to a lap later
    # (2026-12-05). Moved under STOPPED_M metres over +-3 s.
    f_ets = [f['et'] for f in frames]
    def _dist(cid, et):
        i = min(len(frames) - 1, max(0, bisect.bisect_left(f_ets, et)))
        for c in frames[i]['cars']:
            if c['id'] == cid:
                return c.get('laps', 0) * 1e5 + c.get('lapDist', 0.0)
        return None
    def stopped(cid, et):
        a, b = _dist(cid, et - 3.0), _dist(cid, et + 3.0)
        return a is not None and b is not None and abs(b - a) < STOPPED_M
    # And the lap after a stop: from the pit lane until a lap after leaving
    # it, places lost or won are the stop's ("P23 a lap later" in its
    # caption), never passes. A lap: the race's typical lap, from the
    # leader's laps over the race clock.
    try:
        last = frames[-1]
        top = max(c.get('laps', 0) for c in last['cars'])
        lap_s = (last['et'] - frames[0]['et']) / top if top > 0 else 120.0
    except (ValueError, KeyError, ZeroDivisionError):
        lap_s = 120.0
    lap_s = min(max(lap_s, 40.0), 400.0)
    def pit_cycle(cid, et):
        xs = in_pits.get(cid)
        if not xs:
            return False
        i = bisect.bisect_right(xs, et)
        return i > 0 and et - xs[i - 1] <= lap_s * 1.1
    kept, seen = [], {}
    for et, a, b, lap in passes:
        if settled is not None and et - EVENT_BEFORE < settled:
            continue
        if et - seen.get((a, b), -1e9) < EVENT_BEFORE + EVENT_HOLD:
            continue
        before, after = order_at(et - EVENT_BEFORE), order_at(et + EVENT_HOLD)
        if a not in before or b not in before or a not in after or b not in after:
            continue
        if not (before[a] > before[b] and after[a] < after[b]):
            continue
        # Pit traffic, not a pass: at some tracks (the Lausitzring) the pit
        # road splits off long before rF2's in-pits flag, so a car taking it
        # gains distance on the cars that stay out, and one rejoining is
        # slow. Anything within PASS_PIT s of either car's pit visit.
        if near_pits(a, et, PASS_PIT) or near_pits(b, et, PASS_PIT):
            continue
        if stopped(b, et) or stopped(a, et) or pit_cycle(a, et) or pit_cycle(b, et):
            continue
        seen[(a, b)] = et
        kept.append({'et': et, 'a': a, 'b': b, 'place': after[a], 'lap': lap})

    # When the attacker drew alongside, which is where the highlights cut
    # from its cockpit to the one it is passing. Going back from the pass,
    # the last moment the other car was still more than ALONGSIDE up the
    # road; the moment after, the two are side by side. A metre, measured on
    # the test race: a pass registers about 0.2 s after the cars are level,
    # and within a metre is typically 0.4 s before that, never more than
    # 1.6 s. A car's length (5 m) cut far too early -- a second before as a
    # rule, and up to 20 s in a nose-to-tail fight, where the two run
    # inside 5 m of each other lap after lap. Along the track only: side by
    # side and nose to tail look the same in lap distance.
    def alongside(et, a, b):
        if half <= 0:
            return None
        lap = 2 * half
        i = min(len(frames) - 1, bisect.bisect_left(ets, et))
        lo = bisect.bisect_left(ets, et - ALONGSIDE_LOOK)
        while i > lo:
            i -= 1
            if cols is not None:
                ca, cb = cols.index.get(a), cols.index.get(b)
                if ca is None or cb is None:
                    break
                dcol = cols.col('lapDist')
                da, db = float(dcol[i, ca]), float(dcol[i, cb])
            else:
                cars = {c['id']: c for c in frames[i]['cars'] if c['id'] in (a, b)}
                if len(cars) < 2:
                    break
                da, db = cars[a]['lapDist'], cars[b]['lapDist']
            ahead = (db - da + half) % lap - half
            if ahead > ALONGSIDE:
                return round(ets[i + 1], 3)
        return round(ets[i], 3)

    for k in kept:
        k['side'] = alongside(k['et'], k['a'], k['b'])

    # Stood still in the last 3 min (a garage repair, not always flagged in
    # the pits): crawling off again is not a slow lap or an off (2026-12-05:
    # #20 leaving the garage at the pit limiter "lost 23 s").
    def stood(cid, et):
        return stopped(cid, et) or any(stopped(cid, et - k) for k in range(10, 181, 10))
    return _race_events_tail(frames, cols, ev, kept, order_at, near_pits, is_race, battle,
                             pit_cycle, stood, lap_s)


def _race_scan(frames):
    """race_events' pass over a recording's frames (dicts): the pit lane
    times, the frame-to-frame events, the raw passes, the green flag and
    when the field had settled after it."""
    in_pits = {}                     # car -> every et it was in the pit lane
    for f in frames:
        for c in f['cars']:
            if c['inPits']:
                in_pits.setdefault(c['id'], []).append(f['et'])

    is_race = bool(frames[0].get('isRace'))
    ev, passes = [], []
    # The session best so far. A recording that starts mid-race (a piece of
    # a split replay) already has one: the first frame's best laps -- as the
    # tower shows -- so the first laps in the file are not 'fastest' for being first.
    best = min((c['bestLap'] for c in frames[0]['cars'] if c.get('bestLap', 0) > 0),
               default=None) if frames else None
    stops = {}
    winner = False
    prev, prev_phase = None, None
    for f in frames:
        et, phase = f['et'], f['gamePhase']
        cars = {c['id']: c for c in f['cars']}
        if is_race and prev_phase is not None and prev_phase < 5 <= phase:
            ev.append([et, 'start', None, None, None, 1, None])
        if prev_phase is not None and phase == 6 and prev_phase != 6:
            ev.append([et, 'fcy', None, None, None, f['leaderLaps'] + 1, None])
        if prev_phase == 6 and phase == 5:
            # Green again after a full-course yellow: the restart, led by
            # whoever is P1 now.
            lead = next((c['id'] for c in f['cars'] if c['place'] == 1), None)
            ev.append([et, 'restart', lead, None, 1, f['leaderLaps'] + 1, None])
        if prev is not None:
            for cid, c in cars.items():
                p = prev.get(cid)
                if p is None:
                    continue
                lap = c['laps'] + 1
                # Not after the flag (the cool-down lap) nor into retirement.
                if (c['inPits'] and not p['inPits'] and phase >= 5
                        and c['finishStatus'] == 0):
                    stops[cid] = stops.get(cid, 0) + 1
                    ev.append([et, 'pit', cid, None, c['place'], lap, stops[cid]])
                if c['penalties'] > p['penalties']:
                    ev.append([et, 'pen', cid, None, c['place'], lap, c['penalties'],
                               c.get('penNote') or None])
                # Parts newly damaged (the replay's detachable-part bits;
                # e[6] the parts, as DAMAGE_PARTS names). Racing only.
                nb = (c.get('damage') or 0) & ~(p.get('damage') or 0)
                if nb and phase == 5 and not c['inPits']:
                    parts = [n + ' broken' for i, n in enumerate(DAMAGE_PARTS) if nb >> i & 1]
                    ev.append([et, 'damage', cid, None, c['place'], lap, parts])
                if c['finishStatus'] != p['finishStatus']:
                    if c['finishStatus'] == 1 and not winner and is_race:
                        winner = True
                        ev.append([et, 'finish', cid, None, c['place'], c['laps'], None])
                    elif c['finishStatus'] in (2, 3):
                        ev.append([et, 'dnf', cid, None, c['place'], lap, None])
                if c['laps'] > p['laps']:
                    t = c['lastLap']
                    # The first lap of a race is the standing start: never
                    # the fastest, but always "fastest so far" at the time.
                    if t > 0 and (best is None or t < best):
                        best = t
                        if c['laps'] > 1 or not is_race:
                            ev.append([et, 'fast', cid, None, c['place'], c['laps'],
                                       round(t, 3)])
                    if c.get('invalidLaps', 0) > p.get('invalidLaps', 0):
                        ev.append([et, 'inv', cid, None, c['place'], c['laps'], None])
                # Who did a car that gained places go by? Every car that was
                # ahead of it and now is not. Checked properly below.
                if is_race and phase in (5, 6) and c['place'] < p['place']:
                    for oid, o in cars.items():
                        q = prev.get(oid)
                        if (q is not None and q['place'] < p['place']
                                and o['place'] > c['place']):
                            passes.append((et, cid, oid, lap))
        prev, prev_phase = cars, phase

    # The grid sits behind the start line, and until every car has crossed
    # it the running order is not worth reading: from a replay file it is
    # scrambled outright -- eleven cars "dropping five places" in the first
    # twelve seconds at Silverstone, where the recording of the same race
    # has none. So no passes until the whole field is over the line (lap
    # distance between 0 and half a lap), or a minute after the green if a
    # car never gets going. The start itself is an event of its own.
    green = next((f['et'] for f in frames if f['gamePhase'] >= 5), None)
    settled = green
    half = (frames[0].get('trackLength') or 0) / 2
    if green is not None and half > 0:
        settled = green + 60.0
        for f in frames:
            if f['et'] >= settled:
                break
            if f['et'] >= green and all(0 <= c['lapDist'] < half for c in f['cars']
                                        if c['finishStatus'] == 0 and not c['inPits']):
                settled = f['et']
                break
    return in_pits, ev, passes, green, settled, half


def _race_events_tail(frames, cols, ev, kept, order_at, near_pits, is_race, battle, pit_cycle=lambda c, t: False,
                      stopped=lambda c, t: False, lap_s=120.0):
    """race_events from the passes on: drops, time losses, offs, battles,
    contacts, the yellows and the garage."""
    # A car being swamped becomes one "drop" in place of the passes.
    by_victim = {}
    for k in kept:
        by_victim.setdefault(k['b'], []).append(k)
    for b, ks in by_victim.items():
        i = 0
        while i < len(ks):
            j = i
            while j + 1 < len(ks) and ks[j + 1]['et'] - ks[i]['et'] <= DROP_SPAN:
                j += 1
            group = ks[i:j + 1]
            if len({k['a'] for k in group}) >= DROP_CARS:
                was = order_at(group[0]['et'] - EVENT_BEFORE).get(b)
                now = order_at(group[-1]['et'] + EVENT_HOLD).get(b)
                # Places lost to a pit stop are the stop, not a drop.
                if was and now and now > was and not near_pits(b, group[0]['et'], PIT_MARGIN):
                    ev.append([group[0]['et'], 'drop', b, None, now,
                               group[0]['lap'], now - was])
                    for k in group:
                        k['folded'] = True
                i = j + 1
            else:
                i += 1
    for k in kept:
        if not k.get('folded'):
            ev.append([k['et'], 'pass', k['a'], k['b'], k['place'], k['lap'], k['side']])

    # A time loss that also cost places is the same moment as the drop: it
    # goes on the drop, which moves back to where the loss began -- the
    # spin, not the cars filing past afterwards.
    if is_race:
        for et, cid, lap, place, lost in time_losses(frames):
            # Braking for the pit entry and the run back up to speed after
            # the exit are outside the pit lane flag but are the stop, not a
            # mistake: nothing within PIT_MARGIN s of a pit visit counts.
            if near_pits(cid, et, PIT_MARGIN) or pit_cycle(cid, et) or pit_cycle(cid, et + lap_s) or stopped(cid, et):
                continue
            drop = next((e for e in ev if e[1] == 'drop' and e[2] == cid
                         and et - 5.0 <= e[0] <= et + 30.0), None)
            if drop is not None:
                drop[0] = min(drop[0], et)
                drop.append(lost)
            else:
                ev.append([et, 'slow', cid, None, place, lap, lost])

        for et, cid, lap, place, metres in off_tracks(frames):
            if near_pits(cid, et, PIT_MARGIN) or pit_cycle(cid, et) or stopped(cid, et):
                continue
            ev.append([et, 'off', cid, None, place, lap, metres])

        # Battles: e[6] how long, e[7] the closest gap, e[8] the gap
        # setting it belongs to (one set per BATTLE_GAPS entry), e[9] and
        # e[10] the 'for at least' and 'apart less than' ones.
        if battle:
            sets = battles(frames, (battle[0],), (battle[1],), (battle[2],))
        else:
            sets = battles(frames, BATTLE_GAPS, BATTLE_MINS, BATTLE_JOINS)
        for g, m, jn, found in sets:
            for et, a, b, place, lap, secs, closest in found:
                ev.append([et, 'battle', a, b, place, lap, secs, closest, g, m, jn])

        # Contacts: e[6] 'side' (side to side) or 'rear' (car behind into
        # the one ahead: e[2] behind, e[3] ahead).
        # With rF2's own records from the replay (IMPACTS), only those count:
        # the movement detector and the rectangle touches are guesses and
        # are switched off then (user, 12 Dec 2026).
        found = [] if IMPACTS else contacts(frames)
        # rF2's impacts: from the replay when the race is over and it was
        # read (IMPACTS), otherwise the recorder's own -- live, or no replay.
        # Both when there are both: the replay logs hits the recorder has no
        # telemetry for, and the recorder has hits the replay never logs
        # (COTA R1 1, 3 Dec 2026: one pair's hit at 433.28, the biggest of
        # three in a row, was in the recording alone). Car-to-car only from
        # the recorder then: its walls are a guess (nothing near), the
        # replay's are rF2's own.
        rimp = recorder_impacts(frames)
        imps = (list(IMPACTS) + [x for x in rimp if x[2] is not None]) if IMPACTS else rimp
        if imps:
            found, walls = _with_impacts(frames, found, imps)
            # Wall hits: e[2] the car. Not in the pits, and not one already
            # told as an off (the same moment, the off is the story).
            offs = [(e[0], e[2]) for e in ev if e[1] == 'off']
            for et, cid, place, lap, *wh in walls:
                # rF2's own hit: real, so only one in the pit lane itself is
                # dropped -- a car that crashes and then retires (rF2 puts a
                # retired car in the pits at once) is the story, not noise.
                if near_pits(cid, et, 0.5) or any(
                        c == cid and -3.0 <= et - t <= 6.0 for t, c in offs):
                    continue
                ev.append([et, 'wall', cid, None, place, lap, None] + ([wh[0]] if wh and wh[0] else []))
        for et, a, b, place, lap, how, *real in found:
            span = 0.5 if real else 10.0       # real: the replay has it too
            if near_pits(a, et, span) or near_pits(b, et, span):
                continue
            # e[7]: where on each car, from rF2's contact records:
            # {car: [byte 0, byte 2, label or None, record hex]}.
            ev.append([et, 'contact', a, b, place, lap, how]
                      + ([real[1]] if len(real) > 1 and real[1] else []))
        # Possible touches: not the ones already told as a contact.
        told = [(e[0], frozenset((e[2], e[3]))) for e in ev if e[1] == 'contact']
        for et, a, b, place, lap, how in ([] if IMPACTS else touches(frames)):
            pair = frozenset((a, b))
            if any(p == pair and abs(t - et) <= CONTACT_JOIN + 1.0 for t, p in told):
                continue
            if near_pits(a, et, 10.0) or near_pits(b, et, 10.0):
                continue
            ev.append([et, 'touch', a, b, place, lap, how])

    # Under a full-course yellow nobody may overtake: a place changing then
    # is a pit stop or a car slowing, already told by its own event.
    fcy = [(a, b) for a, b in _phase_spells(frames, 6)]
    if fcy:
        ev = [e for e in ev if not (e[1] == 'pass' and
                                    any(a <= e[0] <= b + 5.0 for a, b in fcy))]
    # A car parked in its garage (see director.garage_spans): told, never
    # shown -- the director has no story for it, only the list and the log.
    # (A replay's frames have no positions: nothing to find.)
    st = min((e[0] for e in ev if e[1] == 'start'), default=None)
    if cols is None:
        byid = {}
        for f in frames:
            for c in f['cars']:
                byid.setdefault(c['id'], []).append((f['et'], c))
        for cid, spans in director.garage_spans(frames).items():
            for a, b in spans:
                # In the garage before the green flag: not news.
                if st is not None and a < st:
                    continue
                c = next((c for t, c in byid.get(cid, ()) if t >= a), None)
                if c is not None and c.get('finishStatus', 0) == 0:
                    ev.append([a, 'garage', cid, None, c['place'], c['laps'] + 1,
                               round(b - a)])
    ev.sort(key=lambda e: e[0])
    for e in ev:
        e[0] = round(e[0], 3)
    return ev


def _phase_spells(frames, phase):
    """[(from, to)] for each stretch with rF2's game phase at phase."""
    cols = _cols(frames)
    if cols is not None:
        return _phase_spells_cols(cols, phase)
    out, start = [], None
    for f in frames:
        if f['gamePhase'] == phase and start is None:
            start = f['et']
        elif f['gamePhase'] != phase and start is not None:
            out.append((start, f['et']))
            start = None
    if start is not None and frames:
        out.append((start, frames[-1]['et']))
    return out


def splits_mode(rec):
    """Was this recorded with rF2's "Realtime Splits" on? ('on'/'off'/'mixed'
    or None when there is not enough to tell, plus the negative share).

    rF2 puts a DIFFERENT QUANTITY in mTimeBehindLeader depending on that one
    display setting, and the recorder copies whatever it is given:

      on  -- a live time-behind, positive, recomputed at the full 5Hz the
             scoring callback runs at.
      off -- the race split as the in-game HUD draws it ("show race splits at
             sectors only"): refreshed three times a lap at the timing lines,
             and NEGATIVE.

    Worth saying out loud because the failure is so quiet: with it off the
    gap column was simply blank for a whole race, while lap times, positions
    and lapped-car markers all kept working, so nothing looked broken until
    someone went to cut the footage. Verified by recording the same race on
    two machines and by toggling the setting mid-session -- the sign and the
    refresh rate flip together, on the same frame, every time.

    The share is used rather than "is anything negative" because a good
    recording still carries a few transient negatives around lap boundaries
    -- 0.3% of samples in the reference file, against 100% in a bad one.
    Frames before the green flag are skipped: on the grid the field holds
    meaningless placeholder values (not even ordered by position) on every
    machine, whatever the setting says.
    """
    neg = pos = 0
    for fr in rec['frames']:
        if fr['gamePhase'] < 5:
            continue
        for c in fr['cars']:
            if c['place'] <= 0:
                continue
            v = c['behindLeader']
            if v < 0:
                neg += 1
            elif v > 0:
                pos += 1
    total = neg + pos
    if total < 50:
        return None, 0.0
    share = neg / total
    if share > 0.90:
        return 'off', share
    if share < 0.10:
        return 'on', share
    return 'mixed', share


# The setting itself, in player.JSON. Matched as TEXT rather than parsed as
# JSON on purpose: rewriting that file through json.dump would reformat all
# 2000-odd lines of somebody's configuration to suit us, and the one thing
# worse than a wrong gap column is handing back a mangled player.JSON. This
# rewrites the single value and leaves every other byte alone.
# The key with the trailing quote cannot match the "Realtime Splits#" comment
# line that sits next to it. Both encodings are accepted because the game
# writes true/false here while its own help text still says 0/1.
_SPLITS_RE = re.compile(r'("Realtime Splits"\s*:\s*)(true|false|0|1)', re.I)


def rf2_running():
    """True if rFactor 2 is up. It rewrites player.JSON when it exits, so an
    edit made now would be thrown away at the end of the session -- silently,
    which is the worst way for a fix to fail."""
    try:
        out = subprocess.run(['tasklist', '/FI', 'IMAGENAME eq rFactor2.exe'],
                             capture_output=True, text=True, timeout=10,
                             creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        return 'rFactor2.exe' in out.stdout
    except Exception:
        return False        # cannot tell -- say so rather than block the fix


def realtime_splits(path):
    """(True/False/None, raw text). None when the setting is not in the file."""
    # Read as BYTES and decoded losslessly (latin-1 maps every byte to one
    # character and back): the text is only searched, and anything written
    # back must be byte-for-byte the game's own file but for the one value.
    # Read as UTF-8 text it lost its CRLFs and could mangle any byte that
    # was not UTF-8, and the game then could not read the file and reset
    # every setting to defaults.
    try:
        with open(path, 'rb') as f:
            raw = f.read().decode('latin-1')
    except OSError:
        return None, None
    m = _SPLITS_RE.search(raw)
    if not m:
        return None, raw
    return m.group(2).lower() in ('true', '1'), raw


def ask_yes_no(title, message):
    """A dialog when there is a desktop, the console otherwise, and False when
    there is neither -- a non-interactive run must never sit waiting on input
    nobody is there to give."""
    try:
        import tkinter as tk
        root = tk.Tk()
        root.withdraw()
        ui_style(root)
        answer = ui_ask(title, message)
        root.destroy()
        return bool(answer)
    except Exception:
        pass
    if not (sys.stdin and sys.stdin.isatty()):
        return False
    try:
        return input('%s [y/N] ' % message.splitlines()[0]).strip().lower() \
            .startswith('y')
    except Exception:
        return False


def preflight_realtime_splits():
    """Check the setting that decides whether the NEXT recording is any good,
    and offer to put it right -- here rather than in the plugin because this
    runs while the game is closed, which is the only time the file can be
    edited and made to stick. The plugin could only toggle it mid-session by
    taking over the pit-menu control, which is a real risk to somebody's pit
    stop for a setting that is better fixed before the race anyway."""
    root = find_rf2(allow_deep=False)
    if not root:
        return
    path = os.path.join(root, 'UserData', 'player', 'player.JSON')
    if not os.path.exists(path):
        return

    on, raw = realtime_splits(path)
    if on is None or on:
        return                      # already correct, or nothing to change

    print('  ! rFactor 2 has "Realtime Splits" turned OFF -- recordings made '
          'now will have stepped gaps')
    if rf2_running():
        print('    rFactor 2 is running; it rewrites player.JSON when it '
              'closes, so it cannot be changed from here right now.')
        print('    Either toggle it in game with the pit decrement key, or '
              'close the game and run this again.')
        return

    if not ask_yes_no(
            'Turn on Realtime Splits?',
            'rFactor 2 has "Realtime Splits" turned off.\n\n'
            'Recordings made with it off carry gaps that refresh only three '
            'times a lap instead of live, so the timing tower steps instead '
            'of counting.\n\n'
            'Turn it on now? (player.JSON is backed up first.)'):
        print('    left as it is')
        return

    # A fresh, exact copy every time, named by the time: the backup is the
    # file as the game wrote it, bytes and all.
    bak = path + '.bak-skrhudplayer-' + time.strftime('%Y%m%d-%H%M%S')
    try:
        shutil.copy2(path, bak)
        fixed, n = _SPLITS_RE.subn(lambda m: m.group(1) + 'true', raw, count=1)
        if not n:
            print('    could not find the setting to change -- left alone')
            return
        data = fixed.encode('latin-1')
        # Never hand the game a file it cannot read: the change has to
        # leave it valid JSON, and only the one value different.
        try:
            json.loads(data.decode('utf-8-sig', errors='strict'))
        except ValueError:
            try:
                json.loads(data.decode('latin-1').lstrip('ï»¿'))
            except ValueError:
                print('    the changed file would not be valid -- left alone')
                return
        if len(data) - len(raw.encode('latin-1')) not in (-1, 0, 1, 3):
            print('    unexpected change in size -- left alone')
            return
        tmp = path + '.skrtmp'
        with open(tmp, 'wb') as f:
            f.write(data)
        os.replace(tmp, path)
    except OSError as e:
        print('    could not write player.JSON: %s' % e)
        print('    (set "Realtime Splits" to true by hand, with the game closed)')
        return
    print('    done -- "Realtime Splits" is now on (backup: %s)'
          % os.path.basename(bak))


def roster_with_entries(rec):
    """The roster for the page, each car with its number and drivers."""
    # The paired replay, or the replay the race was read from: either way
    # its header has every car's driver stints.
    ent = car_entries(globals().get('PAIRED_VCR') or globals().get('REPLAY_SRC'))
    out = {}
    for k, v in rec['roster'].items():
        v = dict(v)
        e = ent.get(k) or ent.get(int(k)) if str(k).isdigit() else ent.get(k)
        if e:
            v.setdefault('number', e['number'])
            v['drivers'] = e['drivers']
        if not v.get('number'):
            m = re.search(r'#\s*(\d+)', v.get('vehicle') or '') or re.match(r'(\d+)', os.path.basename(v.get('vehicle') or ''))
            if m:
                v['number'] = m.group(1).lstrip('0') or '0'
        out[str(k)] = v
    return out


def car_entries(vcr):
    """{slot: {'number', 'drivers': [{'name', 'enter', 'exit'}]}} from the
    replay header. rF2 keeps a car's slot through driver changes (24 h:
    one slot, a dozen stints) and lists each stint with its times, so a car
    can be picked by number with everyone who drove it."""
    out = {}
    if not vcr or not os.path.exists(vcr):
        return out
    try:
        import vcrformat
        import vcrsplit
        with vcrsplit._open_raw(vcr) as f:
            hd = vcrformat.parse_header(f.read(16 << 20))
    except Exception:
        return out
    for c in hd.get('cars') or []:
        e = out.setdefault(c['id'], {'number': '', 'drivers': []})
        m = re.match(r'(\d+)', os.path.basename(c.get('veh') or ''))
        if m and not e['number']:
            e['number'] = m.group(1).lstrip('0') or '0'
        ex = c.get('exit')
        e['drivers'].append({'name': c.get('name') or '', 'enter': c.get('enter') or 0.0,
                             'exit': ex if ex is not None and ex >= 0 else None})
    return out


# ------------------------------------------------------- the array passes
#
# A long replay's frames come from vcrdecode as arrays (vcrdecode.Frames):
# frames[i] builds that frame's dicts when asked for, and the passes above
# asked some thirty times over -- on a 24 h race, tens of minutes spent
# making the same fourteen million dicts again and again. These are the
# same passes over the arrays themselves, a field at a time, racer-major
# (_cols(frames).col('laps')[i, ci] is racer ci's lap count in frame i,
# cols.ids[ci] its id; cols.cells[i, k] the car in place k + 1). Each is the
# pass above in another shape and gives the very same answer -- the same
# values in the same order, checked byte for byte on the page's JSON. A
# recording's frames (dicts) never come this way; its code above stands.

def _cols(frames):
    """vcrdecode's column view of a Frames object; None for a list of dicts."""
    f = getattr(frames, 'columns', None)
    return f() if f is not None else None


def _phase_spells_cols(c, phase):
    import numpy as np
    m = c.phase == phase
    if not len(m):
        return []
    d = np.diff(m.astype(np.int8))
    starts = np.flatnonzero(d == 1) + 1
    ends = np.flatnonzero(d == -1) + 1
    if m[0]:
        starts = np.concatenate([[0], starts])
    et = c.et
    out = [(float(et[a]), float(et[b])) for a, b in zip(starts.tolist(), ends.tolist())]
    if len(starts) > len(ends):
        out.append((float(et[starts[-1]]), float(et[-1])))
    return out


def _flag_changes_cols(c):
    """flag_changes: a replay has no local yellows, the mask is 0."""
    import numpy as np
    fcy = (c.phase == 6).astype(np.int8)
    if not len(fcy):
        return []
    idx = np.concatenate([[0], np.flatnonzero(np.diff(fcy) != 0) + 1])
    return [[round(float(c.et[i]), 2), int(fcy[i]), 0] for i in idx.tolist()]


def _damage_changes_cols(c):
    import numpy as np
    dmg = c.col('damage')
    n, nc = dmg.shape
    if not n:
        return {}
    prev = np.zeros_like(dmg)
    prev[1:] = dmg[:-1]
    chg = dmg != prev                     # frame 0 counts from no damage
    inv = c.inv_order
    firsts, rows = [], {}
    for ci in range(nc):
        r = np.flatnonzero(chg[:, ci])
        if len(r):
            firsts.append((int(r[0]), int(inv[r[0], ci]), ci))    # cars in the order first seen
            rows[ci] = r
    out = {}
    for _, _, ci in sorted(firsts):
        r = rows[ci]
        out[c.ids[ci]] = [[round(t, 2), b] for t, b in zip(c.et[r].tolist(), dmg[r, ci].tolist())]
    return out


def _sector_samples_cols(c):
    import numpy as np
    sel = np.flatnonzero(c.phase == 5)
    if len(sel) < 2:
        return [], []
    laps, inp = c.col('laps')[sel], c.col('inPits')[sel]
    s1a, s2a, d = c.col('curS1')[sel], c.col('curS2')[sel], c.col('lapDist')[sel]
    base = (laps[1:] == laps[:-1]) & (inp[1:] == 0)
    c1 = base & (s1a[:-1] <= 0) & (s1a[1:] > 0)
    c2 = base & (s2a[:-1] <= 0) & (s2a[1:] > 0)
    return d[1:][c1].tolist(), d[1:][c2].tolist()


def _race_results_cols(c, events, roster):
    import numpy as np
    g = np.flatnonzero(c.phase == 5)
    if not len(g) or not c.n:
        return None
    green = float(c.et[g[0]])
    fs, laps, ls_all = c.col('finishStatus'), c.col('laps'), c.col('lapStartET')
    f1 = fs == 1
    has = f1.any(axis=0)
    first = np.argmax(f1, axis=0)
    order = sorted((int(first[ci]), int(c.inv_order[first[ci], ci]), ci) for ci in range(c.nc) if has[ci])
    fin, laps_at = {}, {}
    for fi, _, ci in order:
        et = float(c.et[fi])
        ls = float(ls_all[fi, ci]) or 0
        fin[c.ids[ci]] = ls if et - 2.0 <= ls <= et else et
        laps_at[c.ids[ci]] = int(laps[fi, ci])
    return _results_rows(c.frame(c.n - 1), green, fin, laps_at, events, roster)


def _pit_stops_cols(c):
    import numpy as np
    n = c.n
    if n < 2:
        return []
    et = c.et
    d, inp = c.col('lapDist'), c.col('inPits') != 0
    dt = np.diff(et)
    with np.errstate(divide='ignore', invalid='ignore'):
        still = (dt > 0)[:, None] & (np.abs(d[1:] - d[:-1]) / dt[:, None] < 0.5)
    p1 = inp[1:]                          # step k - 1 -> k, by k - 1
    etl = et.tolist()
    out = []
    for ci in c.order[0].tolist():        # cars as the first frame has them
        pc = p1[:, ci]
        if not pc.any():
            continue
        dp = np.diff(pc.astype(np.int8))
        vs = np.flatnonzero(dp == 1) + 1
        ve = np.flatnonzero(dp == -1) + 1
        if pc[0]:
            vs = np.concatenate([[0], vs])
        if len(vs) > len(ve):
            ve = np.append(ve, len(pc))
        st = still[:, ci]
        for u, v in zip(vs.tolist(), ve.tolist()):           # one pit lane visit: steps [u, v)
            sv = st[u:v]
            if not sv.any():
                continue
            ds = np.diff(sv.astype(np.int8))
            rs = np.flatnonzero(ds == 1) + 1 + u
            re_ = np.flatnonzero(ds == -1) + 1 + u
            if sv[0]:
                rs = np.concatenate([[u], rs])
            if len(rs) > len(re_):
                re_ = np.append(re_, v)
            best = None
            for x, y in zip(rs.tolist(), re_.tolist()):      # a stationary run: steps [x, y)
                run = (etl[x], etl[y])
                if not best or run[1] - run[0] > best[1] - best[0]:
                    best = run
            if best and best[1] - best[0] >= 1.0:
                out.append([c.ids[ci], round(best[0], 2), round(best[1], 2)])
    out.sort(key=lambda s: s[1])
    return out


def _place_after_pit_cols(c, ets, cid, et):
    import bisect
    ci = c.index.get(cid)
    if ci is None:
        return None, None
    fs, inp = c.col('finishStatus')[:, ci], c.col('inPits')[:, ci]
    laps, place = c.col('laps')[:, ci], c.col('place')[:, ci]
    ld = c.col('lapDist')[:, ci]
    target, exit_et = None, None
    j, n, W = bisect.bisect_left(ets, et), c.n, 3000
    # Road covered since going in (lapDist's forward steps; the drop at the
    # line skipped): past PIT_LANE_MAX the car is out, whatever the flag
    # says -- the replay can record the way out a stint late (Spa 24h:
    # "2110 s in the pit lane"). The exit is put where it had done half
    # that. A car stood in its garage covers nothing. 2026-12-05.
    road, prev, half_at = 0.0, None, None
    while j < n:
        hi = min(n, j + W)
        for k, (f, p, l, pl, d) in enumerate(zip(fs[j:hi].tolist(), inp[j:hi].tolist(),
                                                  laps[j:hi].tolist(), place[j:hi].tolist(),
                                                  ld[j:hi].tolist())):
            if f > 1:
                return None, exit_et
            if target is None:
                if prev is not None and 0 < d - prev < 200:
                    road += d - prev
                prev = d
                if half_at is None and road > PIT_LANE_MAX * 0.9:
                    half_at = (j + k, l)
                if p and PIT_SPAN and outside_pit_lane(d):
                    target = l + 1
                    exit_et = round(ets[j + k], 2)
                    continue
                if p and not PIT_SPAN and road > PIT_LANE_MAX and half_at is not None:
                    target = half_at[1] + 1
                    exit_et = round(ets[half_at[0]], 2)
                    continue
                if not p:
                    target = l + 1
                    exit_et = round(ets[j + k], 2)
            elif l >= target and pl > 0:
                return pl, exit_et
            if f == 1 and target is not None and l < target:
                return (pl if pl > 0 else None), exit_et
        j = hi
    return None, exit_et


def _next_line_cols(c, cid, et):
    import bisect
    ets = c.ets
    ci = c.index.get(cid)
    if ci is None:
        return None
    inp, laps = c.col('inPits')[:, ci], c.col('laps')[:, ci]
    j, n, W, cur = bisect.bisect_left(ets, et), c.n, 3000, None
    while j < n:
        hi = min(n, j + W)
        for k, (p, l) in enumerate(zip(inp[j:hi].tolist(), laps[j:hi].tolist())):
            if cur is None or p:
                cur = l
            elif l > cur:
                return round(ets[j + k], 2)
        j = hi
    return None


def _time_losses_cols(c):
    import numpy as np
    L = c.L
    if L <= 0 or c.n < 2:
        return []
    edges = np.linspace(0.0, L, LOSS_BINS + 1)
    step = float(np.median(np.diff(c.et[:200])))
    span = max(2, int(round(LOSS_SPAN / step)))
    et, ph = c.et, c.phase.astype(float)
    laps, d, pit = c.col('laps'), c.col('lapDist'), c.col('inPits')
    ls, fs, place = c.col('lapStartET'), c.col('finishStatus'), c.col('place')
    out = []
    for ci in c.order[0].tolist():
        _time_losses_car(c.ids[ci], et, laps[:, ci].astype(float), d[:, ci], pit[:, ci].astype(float),
                         ls[:, ci], ph, fs[:, ci].astype(float), place[:, ci].astype(float),
                         L, edges, span, out)
    return sorted(out)


def _off_tracks_edges_cols(c):
    import numpy as np
    L = c.L
    if L <= 0:
        return []
    nb = int(L // OFF_BIN) + 1
    d, inp, fs, lat = c.col('lapDist'), c.col('inPits'), c.col('finishStatus'), c.col('lateral')
    ok = (c.phase == 5)[:, None] & (inp == 0) & (fs == 0) & (d >= 0) & (d <= L)
    fi, ci = np.nonzero(ok)
    bb = (d[fi, ci] // OFF_BIN).astype(np.int64)
    xx = lat[fi, ci]
    lo = np.full(nb, -1e9)
    hi = np.full(nb, 1e9)
    cnt = np.bincount(bb, minlength=nb)
    srt = np.argsort(bb, kind='stable')
    bs, xs = bb[srt], xx[srt]
    bounds = np.searchsorted(bs, np.arange(nb + 1))
    for b in np.flatnonzero(cnt >= 200).tolist():    # too few cars past here to know the edge
        lo[b], hi[b] = np.percentile(xs[bounds[b]:bounds[b + 1]], OFF_EDGE)
    outv = np.maximum(lo[bb] - OFF_BEYOND - xx, xx - hi[bb] - OFF_BEYOND)
    pos = outv > 0
    laps, place = c.col('laps'), c.col('place')
    res = []
    for k in range(c.nc):
        m = pos & (ci == k)
        if not m.any():
            continue
        f = fi[m]
        xs_ = list(zip(c.et[f].tolist(), (outv[m] + OFF_BEYOND).tolist(),
                       (laps[f, k] + 1).tolist(), place[f, k].tolist()))
        _off_runs(c.ids[k], xs_, res)
    return sorted(res)


def _battle_samples_cols(c, gmax):
    """battles' samples -- (et, gap, chaser, car ahead, its place, its laps)
    for each pair of neighbours in the order under gmax -- from the cells."""
    import numpy as np
    L, n = c.L, c.n
    cells = c.cells
    laps, d, inp, fs, ids = cells['laps'], cells['lapDist'], cells['inPits'], cells['finishStatus'], cells['id']
    D = laps * L + d                                  # (n, nc), place order
    Dr = np.take_along_axis(D, c.inv_order, axis=1)   # racer-major
    Dprev = np.empty_like(D)
    Dprev[0] = 0.0
    Dprev[1:] = np.take_along_axis(Dr[:-1], c.order[1:], axis=1)     # the same car a frame before
    dt = np.zeros(n)
    dt[1:] = c.et[1:] - c.et[:-1]
    frame_ok = np.zeros(n, dtype=bool)
    frame_ok[1:] = (c.phase[1:] == 5) & (dt[1:] > 0)
    ok = (frame_ok[:, None] & (inp[:, :-1] == 0) & (inp[:, 1:] == 0)
          & (fs[:, :-1] == 0) & (fs[:, 1:] == 0))
    with np.errstate(divide='ignore', invalid='ignore'):
        v = (D[:, 1:] - Dprev[:, 1:]) / dt[:, None]
        gap_m = D[:, :-1] - D[:, 1:]
        ok &= (v >= 10) & (gap_m > 0) & (gap_m < L / 2)
        gap = gap_m / v
        ok &= gap <= gmax
    fi, k = np.nonzero(ok)
    return list(zip(c.et[fi].tolist(), gap[fi, k].tolist(), ids[fi, k].tolist(), ids[fi, k + 1].tolist(),
                    (k + 1).tolist(), laps[fi, k + 1].tolist()))


def _contacts_scan_cols(c, L, emit_from, last):
    """_contacts_scan over the arrays. None when two frames' times round
    to the same hundredth (the pass above keys its jolt lookups by that
    and would then find the later one): the dict pass then runs."""
    import numpy as np
    n, nc = c.n, c.nc
    et = c.et
    if n < 2 or np.diff(et).min() <= 0.0105:
        return None if n >= 2 else []
    ph5 = c.phase == 5
    inp, fs, laps, d, lat = c.col('inPits'), c.col('finishStatus'), c.col('laps'), c.col('lapDist'), c.col('lateral')
    valid = ph5[:, None] & (inp == 0) & (fs == 0)
    Dr = laps * L + d
    # The jolt either car would measure at each of its frames: the most
    # sideways acceleration and the hardest braking over the window of
    # steps round it (dt in (0.05, 0.5) s each), as jolt() above.
    jl = np.zeros((n, nc))
    jd = np.zeros((n, nc))
    from numpy.lib.stride_tricks import sliding_window_view
    for ci in range(nc):
        idx = np.flatnonzero(valid[:, ci])
        m = len(idx)
        if m < 3:
            continue
        t, D, la = et[idx], Dr[idx, ci], lat[idx, ci]
        dt1, dt0 = t[2:] - t[1:-1], t[1:-1] - t[:-2]
        okj = (0.05 < dt0) & (dt0 < 0.5) & (0.05 < dt1) & (dt1 < 0.5)
        with np.errstate(divide='ignore', invalid='ignore'):
            vl1, vl0 = (la[2:] - la[1:-1]) / dt1, (la[1:-1] - la[:-2]) / dt0
            v1, v0 = (D[2:] - D[1:-1]) / dt1, (D[1:-1] - D[:-2]) / dt0
            latj = np.abs(vl1 - vl0) / dt1
            decj = (v0 - v1) / dt1
        fl = np.full(m + 6, -np.inf)
        fd = np.full(m + 6, -np.inf)
        fl[5:m + 3] = np.where(okj, latj, -np.inf)
        fd[5:m + 3] = np.where(okj, decj, -np.inf)
        jl[idx, ci] = np.maximum(sliding_window_view(fl, 7).max(axis=1), 0.0)
        jd[idx, ci] = np.maximum(sliding_window_view(fd, 7).max(axis=1), 0.0)
    # Pairs close enough to touch, frame by frame, in the order's order.
    cells = c.cells
    Dp = cells['laps'] * L + cells['lapDist']
    latp = cells['lateral']
    vp = ph5[:, None] & (cells['inPits'] == 0) & (cells['finishStatus'] == 0)
    ids = cells['id']
    order = c.order
    upper = np.triu(np.ones((nc, nc), dtype=bool), 1)
    out = []
    CH = max(1, 2_000_000 // (nc * nc))
    etl = et.tolist()
    for f0 in range(0, n, CH):
        f1 = min(n, f0 + CH)
        Dc, lc, vc = Dp[f0:f1], latp[f0:f1], vp[f0:f1]
        cand = ((np.abs(Dc[:, :, None] - Dc[:, None, :]) < CONTACT_ALONG)
                & (np.abs(lc[:, :, None] - lc[:, None, :]) < CONTACT_SIDE)
                & vc[:, :, None] & vc[:, None, :] & upper[None, :, :])
        fis, ii, jj = np.nonzero(cand)
        if not len(fis):
            continue
        fis = fis + f0
        da = (Dp[fis, ii] - Dp[fis, jj]).tolist()
        sd = (latp[fis, ii] - latp[fis, jj]).tolist()
        ia, ib = ids[fis, ii].tolist(), ids[fis, jj].tolist()
        ca, cb = order[fis, ii], order[fis, jj]
        la_, lb_ = jl[fis, ca].tolist(), jl[fis, cb].tolist()
        da_, db_ = jd[fis, ca].tolist(), jd[fis, cb].tolist()
        lpa, lpb = cells['laps'][fis, ii].tolist(), cells['laps'][fis, jj].tolist()
        for q in range(len(fis)):
            fi = fis[q]
            t = etl[fi]
            if emit_from is not None and t < emit_from:
                continue
            dd, side = da[q], sd[q]
            key = tuple(sorted((ia[q], ib[q])))
            if key in last and t - last[key] < CONTACT_JOIN:
                last[key] = t
                continue
            hit = (max(la_[q], lb_[q]) >= CONTACT_LAT or abs(da_[q] - db_[q]) >= CONTACT_DECEL_DIFF
                   or (abs(dd) < CONTACT_OVERLAP[0] and abs(side) < CONTACT_OVERLAP[1]))
            if not hit:
                continue
            last[key] = t
            if abs(dd) < 3.0:
                first, other, how = ia[q], ib[q], 'side'
            else:
                first, other, how = (ib[q], ia[q], 'rear') if dd > 0 else (ia[q], ib[q], 'rear')
            out.append((t, first, other, int(ii[q]) + 1, max(lpa[q], lpb[q]) + 1, how))
    return out


def _race_scan_cols(c):
    """race_events' pass: the pit lane times, the frame-to-frame events in
    the order the pass above finds them (a frame's own first, then each
    car's in the running order), the raw passes, the green and the
    settling."""
    import numpy as np
    n, nc = c.n, c.nc
    et, ph, ll = c.et, c.phase, c.leader_laps
    ets = et.tolist()
    ids_p, order, inv = c.cells['id'], c.order, c.inv_order
    laps, inp, fs = c.col('laps'), c.col('inPits') != 0, c.col('finishStatus')
    pen, dmg, last_lap = c.col('penalties'), c.col('damage'), c.col('lastLap')
    pnote, place, invl = c.col('penNote'), c.col('place'), c.col('invalidLaps')
    ids = c.ids
    # A pit spell recorded far too long (the replay's way out a stint late,
    # Spa 24h): once the car has driven PIT_LANE_MAX m since going in, it is
    # out -- from where it had done 90 % of that (half cut Spa's long
    # lane before the stop had even ended). 2026-12-05.
    ldc = c.col('lapDist')
    inp = inp.copy()
    for ci in range(nc):
        col = inp[:, ci]
        if not col.any():
            continue
        edges = np.flatnonzero(np.diff(np.r_[0, col.astype(np.int8), 0]))
        for a, b in zip(edges[0::2], edges[1::2]):
            if b - a < 2:
                continue
            d = ldc[a:b, ci].astype(float)
            if PIT_SPAN:
                # The track's AIW knows the lane: out once on track beyond it.
                out = np.fromiter((outside_pit_lane(x) for x in d.tolist()), bool, len(d))
                if out.any():
                    col[a + int(np.argmax(out)):b] = False
                continue
            step = np.diff(d)
            step[(step <= 0) | (step >= 200)] = 0.0
            road = np.r_[0.0, np.cumsum(step)]
            if road[-1] > PIT_LANE_MAX:
                k = int(np.argmax(road > PIT_LANE_MAX * 0.9))
                col[a + k:b] = False
    in_pits = {}
    for ci in range(nc):
        xs = et[inp[:, ci]]
        if len(xs):
            in_pits[ids[ci]] = xs.tolist()
    is_race = bool(c.is_race)
    first = c.frame(0)
    best = min((cc['bestLap'] for cc in first['cars'] if cc.get('bestLap', 0) > 0), default=None)
    ev, passes = [], []
    if n < 2:
        green = float(et[0]) if len(et) and ph[0] >= 5 else None
        return in_pits, ev, passes, green, green, c.L / 2
    items = []

    def add(mask, typ):
        fi, ci = np.nonzero(mask)
        fi = fi + 1
        items.extend(zip(fi.tolist(), inv[fi, ci].tolist(), [typ] * len(fi), ci.tolist()))

    add(inp[1:] & ~inp[:-1] & (ph[1:] >= 5)[:, None] & (fs[1:] == 0), 0)       # pit
    add(pen[1:] > pen[:-1], 1)                                                    # pen
    add(((dmg[1:] & ~dmg[:-1]) != 0) & (ph[1:] == 5)[:, None] & ~inp[1:], 2)     # damage
    add(fs[1:] != fs[:-1], 3)                                                     # finish / dnf
    lapup = laps[1:] > laps[:-1]
    add(lapup, 4)                                                                 # fast (every lap: best)
    if invl is not None:
        add(lapup & (invl[1:] > invl[:-1]), 5)                                    # inv
    if is_race:
        add((place[1:] < place[:-1]) & np.isin(ph[1:], (5, 6))[:, None], 6)      # passes
        for fi in (np.flatnonzero((ph[:-1] < 5) & (ph[1:] >= 5)) + 1).tolist():
            items.append((fi, -1, 0, -1))
    for fi in (np.flatnonzero((ph[1:] == 6) & (ph[:-1] != 6)) + 1).tolist():
        items.append((fi, -1, 1, -1))
    for fi in (np.flatnonzero((ph[:-1] == 6) & (ph[1:] == 5)) + 1).tolist():
        items.append((fi, -1, 2, -1))
    items.sort()
    stops, winner = {}, False
    for fi, k, typ, ci in items:
        t = ets[fi]
        if k < 0:
            if typ == 0:
                ev.append([t, 'start', None, None, None, 1, None])
            elif typ == 1:
                ev.append([t, 'fcy', None, None, None, int(ll[fi]) + 1, None])
            else:
                ev.append([t, 'restart', int(ids_p[fi, 0]), None, 1, int(ll[fi]) + 1, None])
            continue
        cid = ids[ci]
        pl = int(place[fi, ci])
        lp = int(laps[fi, ci])
        lap = lp + 1
        if typ == 0:
            stops[cid] = stops.get(cid, 0) + 1
            ev.append([t, 'pit', cid, None, pl, lap, stops[cid]])
        elif typ == 1:
            j = int(pnote[fi, ci])
            note = c.notes[cid][j] if j >= 0 else ''
            ev.append([t, 'pen', cid, None, pl, lap, int(pen[fi, ci]), note or None])
        elif typ == 2:
            nb = int(dmg[fi, ci]) & ~int(dmg[fi - 1, ci])
            parts = [nm + ' broken' for i, nm in enumerate(DAMAGE_PARTS) if nb >> i & 1]
            ev.append([t, 'damage', cid, None, pl, lap, parts])
        elif typ == 3:
            f = int(fs[fi, ci])
            if f == 1 and not winner and is_race:
                winner = True
                ev.append([t, 'finish', cid, None, pl, lp, None])
            elif f in (2, 3):
                ev.append([t, 'dnf', cid, None, pl, lap, None])
        elif typ == 4:
            tl = float(last_lap[fi, ci])
            if tl > 0 and (best is None or tl < best):
                best = tl
                if lp > 1 or not is_race:
                    ev.append([t, 'fast', cid, None, pl, lp, round(tl, 3)])
        elif typ == 5:
            ev.append([t, 'inv', cid, None, pl, lp, None])
        else:
            p_place = place[fi - 1, ci]
            prev_pl = place[fi - 1][order[fi]]          # the previous places, in this frame's order
            for k2 in (np.flatnonzero(prev_pl[k + 1:] < p_place) + k + 1).tolist():
                passes.append((t, cid, int(ids_p[fi, k2]), lap))

    g = np.flatnonzero(ph >= 5)
    green = float(et[g[0]]) if len(g) else None
    settled = green
    half = c.L / 2
    if green is not None and half > 0:
        settled = green + 60.0
        stop = np.flatnonzero(et >= settled)
        upto = int(stop[0]) if len(stop) else n
        d = c.col('lapDist')[:upto]
        racing = (fs[:upto] == 0) & ~inp[:upto]
        allok = np.all(((d >= 0) & (d < half)) | ~racing, axis=1) & (et[:upto] >= green)
        hit = np.flatnonzero(allok)
        if len(hit):
            settled = float(et[hit[0]])
    return in_pits, ev, passes, green, settled, half


def _pack_frames_cols(c, skip):
    """payload's 'frames' rows for a Frames view (already thinned), from
    skip on: [et, endET, leaderLaps, [car row, ...]] with car() of each."""
    import numpy as np
    import vcrdecode
    s = c.store
    fis = c.fis[skip:]
    if s.invalid is None:
        raise KeyError('invalidLaps')
    end_et = round(s.end_et, 3)
    ets = vcrdecode.round_array(c.et[skip:], 3).tolist()
    lls = c.leader_laps[skip:].tolist()
    dt = np.dtype([(f, '<f8' if f in ('bestLap', 'lastLap', 'behindNext', 'behindLeader', 'lapDist', 'lateral')
                    else '<i8') for f in FIELDS] + [(f, 'O') for f in RADAR_FIELDS])
    out = []
    CH = 20000
    for i0 in range(0, len(fis), CH):
        fi = fis[i0:i0 + CH]
        cells = s.cells[fi]
        m = len(fi)
        packed = np.empty((m, s.nc), dtype=dt)
        for f in FIELDS:
            if f == 'invalidLaps':
                packed[f] = s.invalid[fi]
            elif f in ('behindNext', 'behindLeader'):
                packed[f] = vcrdecode.round_array(np.abs(cells[f]), 3)
            elif dt[f].kind == 'f':
                packed[f] = vcrdecode.round_array(cells[f], 3)
            else:
                packed[f] = cells[f]
        if s.radar is not None:
            rad = s.radar[fi]
            none = np.isnan(rad[:, :, 0])
            for k, f in enumerate(RADAR_FIELDS):
                col = rad[:, :, k]
                packed[f] = np.where(none | np.isnan(col), None, col.astype(object))
        else:
            for f in RADAR_FIELDS:
                packed[f] = None
        rows = packed.tolist()
        out.extend([[e, end_et, l, cars] for e, l, cars in zip(ets[i0:i0 + m], lls[i0:i0 + m], rows)])
    return out


def payload(rec, mapdata, svg, decimate, logo_svg, logo, battle=None, skip=0):
    """skip: pack only the frames from this one on (after decimating) --
    the live feed, which already holds the earlier ones. Packing every car of
    every frame was a third of a refresh's work late in a long race."""
    h = rec['header']
    count_invalid_laps(rec['frames'])       # before thinning: it counts laps
    global CAR_DIMS
    CAR_DIMS = car_dims(rec.get('roster'))
    # The pit lane's ends from the track's AIW, in the game's lap metres:
    # when a car has really left the lane (the replay's own flag can stay
    # on a stint too long). 2026-12-05.
    global PIT_SPAN
    PIT_SPAN = None
    try:
        am = aiw_map(rec)[0]
        if am and am.get('pit') and am['pit'].get('dist'):
            pd = am['pit']['dist']
            k = (am.get('gameLength') or am.get('length') or 1) / (am.get('length') or 1)
            PIT_SPAN = (pd[0] * k, pd[-1] * k)
    except Exception as ex:
        print('  ! pit lane from the AIW: %s' % ex)
    events = race_events(rec['frames'], battle)   # likewise: it needs every frame
    # Damage from the recorder's telemetry records (recorder 2026.12.01.2 on),
    # with the place and lap at that moment; racing only, not in the pits.
    tdmg = tele_damage_events(rec)
    if tdmg:
        ets = frame_ets(rec['frames'])
        for et, cid, what in tdmg:
            i = bisect.bisect_left(ets, et)
            if i >= len(ets):
                continue
            f = rec['frames'][i]
            c = next((c for c in f['cars'] if c['id'] == cid), None)
            if c and f['gamePhase'] == 5 and not c['inPits']:
                events.append([round(et, 3), 'damage', cid, None, c['place'], c['laps'] + 1, what])
        events.sort(key=lambda e: e[0])
    rec['events'] = events                  # for the highlights director
    # The stationary time onto each pit event (e[7]): the first stop that
    # starts after the car entered the lane, within two minutes. Only these
    # go to the page: a car waiting in the pits before the start, retired
    # there or parked after the flag is not a pit stop.
    stops = []
    allstops = pit_stops(rec['frames'])
    for e in events:
        if e[1] == 'pit':
            for s in allstops:
                if s[0] == e[2] and e[0] - 1 <= s[1] <= e[0] + 120:
                    e.append(round(s[2] - s[1], 1))
                    stops.append(s)
                    break
            # Position after: e[8], where the car stands when it next crosses
            # the line having done one whole lap since leaving the lane. The
            # position before is e[4], taken as it came into the pits.
            while len(e) < 8:
                e.append(None)
            place, exit_et = place_after_pit(rec['frames'], e[2], e[0])
            e.append(place)
            # For the highlights: e[9], e[10] the stop (stationary from, to)
            # and e[11] the moment the car leaves the pit lane.
            s = stops[-1] if stops and stops[-1][0] == e[2]                 and e[0] - 1 <= stops[-1][1] <= e[0] + 120 else None
            e += [s[1] if s else None, s[2] if s else None, exit_et]
            # e[12] the time in the pit lane, entry to exit; e[13], e[14]
            # the tyres before and after. The recording logs a compound
            # only when it changes, so no record during the stop means the
            # same compound went back on (new or not, it cannot say).
            out_at = exit_et if exit_et is not None else (s[2] + 8.0 if s else e[0] + 60.0)
            e.append(round(out_at - e[0], 1) if exit_et is not None else None)
            mine = [t for t in rec.get('tyres') or [] if t['id'] == e[2]]
            name = lambda t: t['front'] if t['front'] == t['rear'] else '%s/%s' % (t['front'], t['rear'])
            before = [t for t in mine if t['et'] < e[0] - 5]
            during = [t for t in mine if e[0] - 5 <= t['et'] <= out_at + 5]
            was = name(before[-1]) if before else None
            e += [was, name(during[-1]) if during else was]
            e[:] = e[:15] + [out_at]      # e[15] for now: where the lane ends (tyres.stops)
    # Tyres: e[15] to e[17], not known without tyre wear (see tyres.py).
    import tyres
    names = [((r or {}).get('driver') or '').strip() for r in (rec.get('roster') or {}).values()]
    server = None
    if SERVER_XML:
        try:
            server, why = tyres.check_server(SERVER_XML, h, names)
            if why:
                print('  ! server results file %s not used: %s' % (os.path.basename(SERVER_XML), why))
        except Exception as ex:             # never let a bad file stop the race loading
            print('  ! server results file: %s' % ex)
    if server:
        print('  compounds and finish from the server results file %s' % os.path.basename(server['path']))

    if '_vcrPens' not in rec and not rec.get('replay') and PAIRED_VCR and os.path.isfile(PAIRED_VCR):
        # Timing from the recording: the penalties' reasons from the replay.
        try:
            import vcrdecode
            rec['_vcrPens'] = replay_cached('pens', PAIRED_VCR, lambda: vcrdecode.replay_penalties(PAIRED_VCR))
        except Exception as ex:
            print('  ! penalties from the replay: %s' % ex)
    tyres.stops(events)
    # The pit lane on the map, when the map came without one: from the
    # recording's own positions (recorder 26.11.30.3 on), in the map's
    # coordinates -- a replay's map is world (x, z), the recording's (x, -z).
    if mapdata and isinstance(mapdata, dict) and not mapdata.get('pit'):
        sign = -1.0 if mapdata.get('source') in ('recording', 'aiw') else 1.0
        runs, cur = [], {}
        for f in rec['frames'] if _cols(rec['frames']) is None else ():   # no positions in a replay's
            for c in f['cars']:
                p = c.get('pos')
                if p is None:
                    continue
                _pit_collect(f['et'], c['id'], bool(c['inPits']),
                             (p[0], sign * p[1], c['lapDist']), cur, runs)
        mapdata['pit'] = pit_trace(_pit_runs_done(cur, runs), track=mapdata.get('points'))
    # A penalty's reason, where the recording has none: the server's
    # stream, else the replay's own record. Same car, within 5 s. (The
    # server's clock is its own -- a race run on a dedicated server is not
    # on the replay's -- so for it, the nearest by order is used: the n-th
    # penalty that car was given.)
    roster = rec.get('roster') or {}
    dname = lambda cid: ((roster.get(cid) or {}).get('driver') or '').strip()
    seen = {}
    for e in events:
        if e[1] != 'pen' or (len(e) > 7 and e[7]):
            continue
        while len(e) < 8:
            e.append(None)
        n = seen[e[2]] = seen.get(e[2], 0) + 1
        why = None
        if server:
            mine = [p for p in server.get('penalties', ()) if p[1] == dname(e[2])]
            if len(mine) >= n:
                why = mine[n - 1][3]
        if not why:
            near = [r for t, r in (rec.get('_vcrPens') or {}).get(e[2], ()) if abs(t - e[0]) <= 5 and r]
            why = near[0] if near else None
        e[7] = why
    # e[18]: the stop served a penalty -- the car's penalty count went down
    # between the pit lane entry and a few seconds after it left.
    for e in events:
        if e[1] != 'pit':
            continue
        out_at = e[11] if e[11] is not None else e[0] + 60
        a = b = None
        # only the frames of that spell: the first and the last with the car
        ets_all = frame_ets(rec['frames'])
        i0, i1 = bisect.bisect_left(ets_all, e[0] - 2), bisect.bisect_right(ets_all, out_at + 5)
        cols = _cols(rec['frames'])
        if cols is not None:
            ci = cols.index.get(e[2])
            if ci is not None and i1 > i0:
                pen = cols.col('penalties')
                a, b = int(pen[i0, ci]), int(pen[i1 - 1, ci])
        else:
            for f in rec['frames'][i0:i1]:
                for c in f['cars']:
                    if c['id'] == e[2]:
                        if a is None:
                            a = c['penalties']
                        b = c['penalties']
        e.append(bool(a is not None and b is not None and b < a))
    stint_sets = tyres.stints(events, rec['frames'], server, rec)
    server_tyres = tyres.server_compounds(rec['frames'], server, rec)
    for e in events:                     # e[19], the fuel put in: not known
        if e[1] == 'pit':
            e[:] = (e + [None] * 19)[:19] + [None]
    if server_tyres and not rec.get('tyres'):
        rec['tyres'] = server_tyres          # compounds for the TYR column
    frames = rec['frames'][::decimate] if decimate > 1 else rec['frames']

    # Some rF2 installs hand the plugin the two gap fields with the SIGN
    # INVERTED -- every car, the whole race. Measured against two recordings
    # of the SAME race made simultaneously on two machines: at et=400 one
    # file has car 10 at +13.191s behind the leader and the other at
    # -13.236s; at et=1500, +43.532 against -43.223. Same magnitudes, same
    # places, opposite signs -- 127594 positive / 405 negative samples in one
    # file, 0 positive / 124926 negative in the other.
    #
    # The HUD only draws a gap when it reads greater than zero, so on the
    # affected machine every gap fell through to "--" while lap times and
    # the separate whole-lap counters (lapsBehindLeader, integers the game
    # derives differently) kept working -- which is exactly how it was
    # reported: gaps dead, "+1L" fine, lap times fine.
    #
    # Taking the magnitude is safe rather than a guess: a car that is not
    # the leader cannot be a negative time BEHIND the leader, and the leader
    # itself never reaches this path (place 1 is drawn blank). It also
    # rescues the handful of transient negatives the good file carries.
    GAP_FIELDS = ('behindNext', 'behindLeader')

    def car(c):
        row = []
        for f in FIELDS:
            v = c[f]
            if isinstance(v, float):
                if f in GAP_FIELDS:
                    v = abs(v)
                v = round(v, 3)
            row.append(v)
        return row + list(c.get('_radar') or RADAR_NONE)

    radar_motion(rec['frames'], decimate, skip)
    cols = _cols(frames)
    if cols is not None:
        packed = _pack_frames_cols(cols, skip)
    else:
        packed = [[round(f['et'], 3), round(f['endET'], 3), f['leaderLaps'],
                   [car(c) for c in f['cars']]] for f in frames[skip:]]

    # Driver changes (2026-12-05: in no event before). One made at a pit
    # stop goes in that stop's caption (the page's pitSwap, the same window:
    # from a minute before the stop to 2.5 min after the lane exit, as the
    # replay logs the change 40-110 s after it). One with no stop found
    # there is an event of its own: [et, 'swap', car, None, place, lap,
    # new driver, old driver].
    roster_out = roster_with_entries(rec)
    try:
        f_ets = frame_ets(rec['frames'])
        pits_by = {}
        for e in events:
            if e[1] == 'pit':
                pits_by.setdefault(e[2], []).append(e)
        last_et = rec['frames'][-1]['et'] if rec['frames'] else 0
        for k, v in roster_out.items():
            st = v.get('drivers') or []
            cid = int(k) if str(k).isdigit() else k
            for j in range(1, len(st)):
                a, b = st[j - 1], st[j]
                at = b.get('enter') or 0.0
                if not b.get('name') or b['name'] == a.get('name') or at <= 0 or at > last_et:
                    continue
                def _out(e):
                    return e[11] if len(e) > 11 and e[11] is not None else (
                        e[10] if len(e) > 10 and e[10] is not None else e[0] + 120)
                if any(e[0] - 60 <= at <= _out(e) + 150 for e in pits_by.get(cid, ())):
                    continue
                i = min(len(f_ets) - 1, bisect.bisect_left(f_ets, at))
                c = next((c for c in rec['frames'][i]['cars'] if c['id'] == cid), None)
                if c is None:
                    continue
                events.append([round(at, 3), 'swap', cid, None, c['place'], c['laps'] + 1,
                               b['name'], a.get('name') or ''])
        events.sort(key=lambda e: e[0])
    except Exception as ex:                 # never let this stop the race loading
        print('  ! driver changes: %s' % ex)
    # The broadcast cards as picks (2026-12-05): 'splash' at the green flag
    # (its clip runs from the splash and the grid pages up to the green --
    # director._lead_at_least), 'endcard' at the winner's flag (the results
    # and the end card after it). Ticked in the events list like any other.
    st = next((e for e in events if e[1] == 'start'), None)
    fin = next((e for e in events if e[1] == 'finish'), None)
    if st is not None:
        events.append([st[0], 'splash', None, None, None, 1, None])
    if fin is not None:
        events.append([fin[0] + 0.001, 'endcard', None, None, None, fin[5], None])
    elif st is not None and events:
        # No finish in this recording (a 24 h's first part): the end card
        # near its end, e[6] 'nofinish' (2026-12-05: no closing card at all).
        try:
            end_et = rec['frames'][-1]['et']
        except Exception:
            end_et = max(e[0] for e in events)
        events.append([round(end_et - 15.0, 3), 'endcard', None, None, None, None, 'nofinish'])
    # the opening splash heads the list, ahead of the start and its battles
    events.sort(key=lambda e: (e[0], e[1] != 'splash'))

    out = {
        'meta': {
            'track': h['track'], 'sessionName': h['sessionName'],
            'session': h['session'], 'recorder': h['recorder'],
            'startUnix': h['startUnix'],
            # the page says which, since a replay has no tyres or penalties
            'source': 'replay' if h['recorder'] == 'vcrdecode' else 'recording',
            'isRace': bool(frames[0]['isRace']) if frames else False,
            'maxLaps': frames[0]['maxLaps'] if frames else 0,
            'trackLength': frames[0]['trackLength'] if frames else 0.0,
            # Did the race reach the flag inside this recording? Phase 8 is
            # rF2's "session over". Two thirds of the race recordings on the
            # machine this was built on end in phase 5 -- aborted starts and
            # restarts -- and following a full replay with one of those
            # freezes a green-flag tower over a race that finished. The page
            # uses this to say so. Read from the undecimated last frame, so
            # a thinned-out copy cannot land on an earlier phase.
            'finished': bool(rec['frames'][-1]['gamePhase'] >= 8)
                        if rec['frames'] else False,
        },
        'roster': roster_out,
        'tyres': rec['tyres'],
        'map': mapdata,
        'svg': svg,
        'logoSvg': logo_svg,
        'logo': logo,
        'fields': FIELDS + RADAR_FIELDS,
        'frames': packed,
        'events': events,
        'stints': {str(k): v for k, v in stint_sets.items()},
        'pitStops': [list(s[:3]) + [_next_line(rec['frames'], s[0], s[2])] for s in stops],
        'flags': flag_changes(rec['frames']),
        'lights': start_lights(rec),
        'damage': damage_changes(rec['frames']),
        # The recorder's own (telemetry) damage: {car: [[et, dent[8], flat,
        # off, flags]]} -- levels, not just broken bits. Live too.
        'damageTele': tele_damage(rec),
        'results': race_results(rec['frames'], events, rec['roster']),
        # The AI path's own sector lines (wp_score) beat the recording's.
        'sectors': (mapdata or {}).get('sectors') or sector_bounds(rec['frames']),
    }
    if cols is not None:
        cols.store.columns_drop()          # the racer-major copies: done with
    return out


# ------------------------------------------------------------ layout file
#
# SkrHudPlayer.ini, beside the exe. The page keeps its settings in the
# browser's localStorage, which is per browser PROFILE -- so the HUD laid out
# in Chrome was never the one OBS showed, OBS's own copy went with a cache
# clear, and there was nothing to hand to a friend. This file is the one
# copy: read here at startup and handed to the page as its starting point,
# written back by the page whenever anything in Options or the layout
# changes, and editable by hand in between.
#
# Units are a 1080p frame's pixels, 0,0 top left. The stage is laid out at
# exactly 1920x1080 (see #stage in the template), so nothing is converted on
# the way in or out beyond the fractions the page stores internally. w and h
# left blank mean the box is sized by its contents; text is the panel's type
# size in pixels.
import configparser

INI_NAME = 'SkrHudPlayer.ini'
INI_PATH = os.path.join(HERE, INI_NAME)
STAGE_W, STAGE_H = 1920, 1080
# page panel id, ini section, and the type size (px) that panel's zoom scales
INI_PANELS = [('standings', 'tower', 15.0),
              ('remaining', 'time_left', 71.25),
              ('focusbar', 'focus', 15.0),
              ('tele', 'telemetry', 15.0),
              ('trace', 'pedal_trace', 15.0),
              ('radar', 'radar', 15.0),
              ('carstat', 'car_status', 15.0),
              ('progress', 'progress_bar', 15.0),
              ('caption', 'caption', 15.0),
              ('flagbox', 'flag_box', 15.0),
              ('lights', 'start_lights', 15.0),
              ('evlog', 'event_log', 15.0),
              ('dmgbox', 'damage_panel', 15.0),
              ('stintbox', 'tyre_sets_panel', 15.0),
              ('stratbox', 'strategy_panel', 15.0)]
INI_COLS = [('colPos', 'pos'), ('colNum', 'num'), ('colDrv', 'drv'), ('colGap', 'gap'),
            ('colLast', 'last'), ('colTyr', 'tyr'), ('colDelta', 'delta'),
            ('colPen', 'pen'), ('colInv', 'inv'), ('colStops', 'stops')]
INI_SHOW = [('showFl', 'show_fastest_lap'), ('showRem', 'show_time_left'),
            ('showStandings', 'show_tower'), ('showFocus', 'show_focus'),
            ('showMap', 'show_map'), ('showTele', 'show_telemetry'),
            ('showTrace', 'show_pedal_trace'),
            ('showRadar', 'show_radar'),
            ('showCarStat', 'show_car_status'),
            ('showCaption', 'show_event_caption'),
            ('showProgress', 'show_progress_bar'),
            ('showFlags', 'show_flag_box'),
            ('showLights', 'show_start_lights'),
            ('showDamage', 'show_damage_panel'),
            ('showStints', 'show_tyre_sets'),
            ('tyreChange', 'report_tyre_changes'),
            ('witty', 'witty_comments'),
            ('showStrategy', 'show_strategy_panel'),
            ('showCards', 'show_broadcast_cards'),
            ('showEvLog', 'show_event_log'),
            ('cardCrew', 'cards_all_drivers'),
            ('capManual', 'captions_without_director'),
            ('jumpCard', 'cover_long_jumps'),
            ('tyreIcon', 'tyre_icon')]
# Text colour overrides: page pref, ini key. Blank in the ini means the
# HUD style's own colour, so a file nobody touched does not pin every
# style to one look.
INI_TEXT = [('textMain', 'text_color'), ('textNames', 'name_color'),
            ('textHighlight', 'highlight_color'), ('textGain', 'gain_color'),
            ('textLoss', 'loss_color'), ('textFastest', 'fastest_lap_color')]
LOGO_UNITS = 1280.0     # prefs.logoSize counts these per stage width


def ini_load():
    """The ini as a prefs dict in the page's own shape, or None without one."""
    if not os.path.isfile(INI_PATH):
        return None
    # ';' only: '#' would eat colours such as box_color = #ff0000.
    cp = configparser.ConfigParser(inline_comment_prefixes=(';',))
    try:
        cp.read(INI_PATH, encoding='utf-8')
    except configparser.Error as e:
        print('  ! %s could not be read (%s) -- ignoring it' % (INI_NAME, e))
        return None

    def num(sec, key):
        v = cp.get(sec, key, fallback='').strip()
        try:
            return float(v) if v else None
        except ValueError:
            return None

    def colour(sec, key):
        # '#rrggbb', or the same hand-edited without the '#'; else ''.
        v = cp.get(sec, key, fallback='').strip()
        if re.fullmatch(r'[0-9a-fA-F]{6}', v):
            v = '#' + v
        return v.lower() if re.fullmatch(r'#[0-9a-fA-F]{6}', v) else ''

    def flag(sec, key):
        v = cp.get(sec, key, fallback='').strip().lower()
        return None if not v else v in ('1', 'true', 'yes', 'on')

    p = {}
    if cp.has_section('hud'):
        theme = cp.get('hud', 'theme', fallback='').strip()
        if theme:
            p['theme'] = theme
        names = cp.get('hud', 'focus_names', fallback='').strip().lower()
        if names in ('full', 'initial', 'code'):
            p['focusNames'] = names
        rate = cp.get('hud', 'gap_update', fallback='').strip().lower()
        if rate in ('smooth', 'recorded', '0.5', '1', '2'):
            p['gapRate'] = rate
        for pk, ik in (('decimals', 'decimals'), ('rows', 'rows'),
                       ('flashSecs', 'flash_seconds'), ('penLaps', 'penalty_laps')):
            v = num('hud', ik)
            if v is not None:
                p[pk] = int(v)
        for pk, ik in [('obsTransparent', 'transparent')] + INI_SHOW:
            v = flag('hud', ik)
            if v is not None:
                p[pk] = v
        wl = cp.get('hud', 'witty_language', fallback='').strip().lower() if cp.has_section('hud') else ''
        if wl in ('random', 'fr', 'es', 'it', 'de', 'pt', 'none'):
            p['wittyLang'] = wl
        cw = cp.get('hud', 'car_status_when', fallback='').strip().lower() if cp.has_section('hud') else ''
        if cw in ('always', 'incar'):
            p['carStatWhen'] = cw
        cols = cp.get('hud', 'columns', fallback='').strip()
        if cols:
            on = set(c.strip().lower() for c in cols.split(','))
            for pk, name in INI_COLS:
                p[pk] = name in on
            # The pit stop column is newer than version 2 files: on for them.
            if (num('hud', 'version') or 1) < 3:
                p['colStops'] = True
        # Present at all means the override is on; absent means each HUD
        # style keeps its own box look.
        color = colour('hud', 'box_color')
        alpha = num('hud', 'box_transparency')
        if color or alpha is not None:
            p['panelCustom'] = True
            if color:
                p['panelColor'] = color
            if alpha is not None:
                p['panelAlpha'] = max(0, min(100, int(alpha)))
        for pk, ik in INI_TEXT:
            if cp.has_option('hud', ik):
                p[pk] = colour('hud', ik)

    # Layout files before version 2 stored a sized panel's box at 1/scale
    # of what was drawn: the page zoomed the whole panel, box included. The
    # three panels here are all text-fits-the-box panels, where the box is
    # the size and the scale was only ever a leftover -- so on reading an
    # old file, bake the scale into the box and drop it, and what is drawn
    # does not change.
    version = num('hud', 'version') or 1
    pos = {}
    for pid, sec, base in INI_PANELS:
        if not cp.has_section(sec):
            continue
        x, y = num(sec, 'x'), num(sec, 'y')
        if x is None or y is None:
            continue
        entry = {'x': x / STAGE_W, 'y': y / STAGE_H, 's': 1}
        w, h, text = num(sec, 'w'), num(sec, 'h'), num(sec, 'text')
        if w:
            entry['w'] = w / STAGE_W
        if h:
            entry['h'] = h / STAGE_H
        # The battle bar's width is always pinned by the page; only a height,
        # or a width on any other panel, means somebody sized the box.
        if h or (w and pid != 'focusbar'):
            entry['resized'] = True
        if entry.get('resized'):
            # Sized box: the box IS the type size. `text` is what the page
            # measured, kept for reading, not for setting.
            if version < 2 and text and text != base:
                k = text / base
                for key in ('x', 'y', 'w', 'h'):
                    if key in entry:
                        entry[key] *= k
        elif text:
            entry['s'] = text / base
        pos[pid] = entry
    if pos:
        p['pos'] = pos

    if cp.has_section('broadcast'):
        # Text, so read raw: a '%' in a title must not be taken as a
        # configparser substitution.
        for pk, ik in (('raceTitle', 'title'), ('endText', 'end_text')):
            if cp.has_option('broadcast', ik):
                p[pk] = cp.get('broadcast', ik, raw=True).strip()
    if cp.has_section('logo'):
        v = flag('logo', 'show')
        if v is not None:
            p['logoShow'] = v
        x, y, size = num('logo', 'x'), num('logo', 'y'), num('logo', 'size')
        if x is not None:
            p['logoX'] = x / STAGE_W
        if y is not None:
            p['logoY'] = y / STAGE_H
        if size:
            p['logoSize'] = size * LOGO_UNITS / STAGE_W

    # The map: a square, placed by its top-left, sized in 1080p pixels.
    if cp.has_section('map'):
        x, y, size = num('map', 'x'), num('map', 'y'), num('map', 'size')
        if x is not None and y is not None:
            e = {'x': x / STAGE_W, 'y': y / STAGE_H, 's': 1}
            # A box dragged to a size of its own, which the size slider no
            # longer governs. Without it OBS drew the slider's size instead.
            w, h = num('map', 'w'), num('map', 'h')
            if w and h:
                e.update(w=w / STAGE_W, h=h / STAGE_H, resized=True)
            p.setdefault('pos', {})['map'] = e
        if size:
            p['mapSize'] = int(size)
        dot = num('map', 'dot_size')
        if dot:
            p['mapDotSize'] = int(dot)
        if cp.has_option('map', 'track_color'):
            p['mapTrack'] = colour('map', 'track_color')
        # Left out of the file until 2026-10-29, so OBS kept its own copy of
        # these in its browser storage whatever had been set elsewhere.
        rot = num('map', 'rotation')
        if rot is not None:
            p['mapRot'] = int(max(-180, min(180, rot)))
        for pk, ik in (('mapMirror', 'mirror'), ('mapLabels', 'labels'),
                       ('mapFocusOnly', 'colour_focus_only')):
            v = flag('map', ik)
            if v is not None:
                p[pk] = v
        lk = cp.get('map', 'labels', fallback='').strip().lower() if cp.has_section('map') else ''
        if lk in ('positions', 'names', 'none'):
            p['mapLabelKind'] = {'positions': 'pos', 'names': 'name', 'none': 'off'}[lk]
        lsz = num('map', 'label_size')
        if lsz:
            p['mapLabelSize'] = int(max(40, min(300, lsz)))
    # Every other option the page has, from the full copy ini_save keeps
    # beside the ini: the OBS page gets ALL the control page's settings,
    # not only those the ini has a line for (2026-12-05). The ini wins
    # where it has the key, so hand edits to it still count.
    try:
        with open(INI_PATH + '.prefs.json', encoding='utf-8') as f:
            full = json.load(f)
        if isinstance(full, dict):
            # The ini is written from these same values, so the two agree;
            # where they differ the ini was edited by hand and wins.
            for k, v in full.items():
                if k not in p:
                    p[k] = v
                elif k == 'pos' and isinstance(v, dict) and isinstance(p[k], dict):
                    p[k] = dict(v, **p[k])
    except (OSError, ValueError):
        pass
    return p


# The player's own choices, in the ini's [player] section. The rest of the
# file belongs to the page, which rewrites all of it on every change -- so
# this section is carried through each of those rewrites, and written on
# its own (leaving every other line alone) when the picker changes it.
PLAYER = {'overlay': 'skr', 'open_browser': True}


def player_load():
    if not os.path.isfile(INI_PATH):
        return
    cp = configparser.ConfigParser(inline_comment_prefixes=(';',))
    try:
        cp.read(INI_PATH, encoding='utf-8')
        v = cp.get('player', 'overlay', fallback='').strip().lower()
        ob = cp.get('player', 'open_browser', fallback='1').strip().lower()
    except configparser.Error:
        return
    if v in ('skr', 'rf2', 'both'):
        PLAYER['overlay'] = v
    PLAYER['open_browser'] = ob not in ('0', 'off', 'no', 'false')


def player_lines():
    return ['[player]',
            '; which overlay to serve: skr (SkrHudPlayer\'s HUD), rf2 (rF2\'s own',
            '; broadcast overlay) or both -- set in the race picker',
            'overlay = %s' % PLAYER['overlay'],
            '; 1 opens the HUD page (and rF2\'s overlay pages) in the browser',
            '; when a race opens; 0 for an OBS dock or a tab kept open --',
            '; also set in the race picker',
            'open_browser = %d' % (1 if PLAYER['open_browser'] else 0),
            '']


def player_save(**kw):
    PLAYER.update(kw)
    try:
        with open(INI_PATH, encoding='utf-8') as f:
            text = f.read()
    except OSError:
        text = ''
    text = re.sub(r'(?ms)^\[player\]\n.*?(?=^\[|\Z)', '', text).rstrip('\n')
    text = (text + '\n\n' if text else '') + '\n'.join(player_lines())
    tmp = INI_PATH + '.tmp'
    try:
        with open(tmp, 'w', encoding='utf-8') as f:
            f.write(text)
        os.replace(tmp, INI_PATH)
    except OSError as e:
        print('  ! could not write %s: %s' % (INI_NAME, e))


def ini_save(prefs):
    """The page's prefs, written back as the ini. The whole file is rewritten
    from the whole prefs object every time, atomically, so a crash mid-write
    cannot leave half a file behind.

    The player is the one copy of every setting (2026-12-06): a page sends
    only what it changed ({'__patch__': {...}}), merged here into the
    player's full set, so a page holding old values can never push them
    back over newer ones. The full set goes to .prefs.json beside the ini
    (every key, the ini only has lines for some) -- before this it was
    never written, so picks and the like lived only in each browser."""
    if isinstance(prefs.get('__patch__'), dict):
        base = ini_load() or {}
        base.update(prefs['__patch__'])
        prefs = base
    prefs = {k: v for k, v in prefs.items() if not k.startswith('__')}
    try:
        with open(INI_PATH + '.prefs.json.tmp', 'w', encoding='utf-8') as f:
            json.dump(prefs, f)
        os.replace(INI_PATH + '.prefs.json.tmp', INI_PATH + '.prefs.json')
    except OSError as e:
        print('  ! could not write %s.prefs.json: %s' % (INI_NAME, e))
    pos = prefs.get('pos') or {}

    def px(v, full):
        return '' if v is None else str(int(round(float(v) * full)))

    def onoff(v):
        return '1' if v else '0'

    lines = [
        '; SkrHudPlayer layout and options.',
        '; Positions and sizes are 1080p pixels, 0,0 top left. A blank w or h',
        '; means the box is sized by its contents. text is type size in px.',
        '; SkrHudPlayer rewrites this whenever the HUD is changed in Options',
        '; or arranged in layout mode; edits by hand show on the next page load.',
        '',
        '[hud]',
        'version = 3',
        'theme = %s' % (prefs.get('theme') or 'modern'),
        'focus_names = %s' % (prefs.get('focusNames') or 'full'),
        # smooth, recorded, or a hold time in seconds: 0.5, 1, 2
        'gap_update = %s' % (prefs.get('gapRate') or 'smooth'),
        'transparent = %s' % onoff(prefs.get('obsTransparent')),
        'decimals = %d' % int(prefs.get('decimals', 3)),
        'rows = %d' % int(prefs.get('rows', 18)),
        'flash_seconds = %d' % int(prefs.get('flashSecs', 4)),
        '; laps a car has to serve a penalty in (fills the bar under PEN)',
        'penalty_laps = %d' % int(prefs.get('penLaps', 3) or 3),
    ]
    for pk, ik in INI_SHOW:
        lines.append('%s = %s' % (ik, onoff(prefs.get(pk, pk not in ('showProgress', 'witty')))))
    lines += ['; a joke\'s second language: random, fr, es, it, de, pt or none',
              'witty_language = %s' % (prefs.get('wittyLang') or 'random')]
    lines += ['; car status box: always (any camera) or incar (in-car cameras only)',
              'car_status_when = %s' % (prefs.get('carStatWhen') or 'always')]
    lines += ['columns = %s' % ', '.join(
                  n for pk, n in INI_COLS if prefs.get(pk, True) is not False)]
    # Written only once the override is on, so a file for an untouched HUD
    # does not pin every style to one box colour.
    if prefs.get('panelCustom'):
        lines += ['box_color = %s' % (prefs.get('panelColor') or '#14151a'),
                  'box_transparency = %d' % int(prefs.get('panelAlpha', 38))]
    lines += ["; Text colours as #rrggbb. Blank uses the HUD style's own colour.",
              '; text = main text and times, name = battle bar names,',
              '; highlight = followed driver, gain/loss = places won/lost,',
              '; fastest_lap = the fastest lap line.']
    for pk, ik in INI_TEXT:
        lines.append('%s = %s' % (ik, prefs.get(pk) or ''))
    lines += ['']
    for pid, sec, base in INI_PANELS:
        e = pos.get(pid) or {}
        resized = bool(e.get('resized'))
        lines += ['[%s]' % sec,
                  'x = %s' % px(e.get('x'), STAGE_W),
                  'y = %s' % px(e.get('y'), STAGE_H),
                  'w = %s' % (px(e.get('w'), STAGE_W)
                              if (resized or pid == 'focusbar') else ''),
                  'h = %s' % (px(e.get('h'), STAGE_H) if resized else ''),
                  # A sized box reports the type size the page measured
                  # inside it; otherwise the scale set on the panel.
                  'text = %g' % round(float(e.get('textPx'))
                                      if (resized and e.get('textPx'))
                                      else float(e.get('s') or 1) * base, 2),
                  '']
    mp = pos.get('map') or {}
    mres = bool(mp.get('resized'))
    lines += ['[map]',
              'x = %s' % px(mp.get('x'), STAGE_W),
              'y = %s' % px(mp.get('y'), STAGE_H),
              '; w and h: a box dragged to its own size (blank = set by size)',
              'w = %s' % (px(mp.get('w'), STAGE_W) if mres else ''),
              'h = %s' % (px(mp.get('h'), STAGE_H) if mres else ''),
              'size = %d' % int(round(float(prefs.get('mapSize') or 420)
                                      * float(mp.get('s') or 1))),
              'dot_size = %d' % int(prefs.get('mapDotSize') or 65),
              'rotation = %d' % int(prefs.get('mapRot') or 0),
              'mirror = %s' % onoff(prefs.get('mapMirror', True)),
              '; positions (place in each dot), names (leader + watched) or none',
              'labels = %s' % {'pos': 'positions', 'name': 'names', 'off': 'none'}.get(
                  prefs.get('mapLabelKind') or 'pos', 'positions'),
              '; on: grey dots, only the watched car in colour',
              'colour_focus_only = %s' % onoff(prefs.get('mapFocusOnly', True)),
              'label_size = %d' % int(prefs.get('mapLabelSize') or 100),
              '; the line the cars run on, #rrggbb; blank = the usual grey',
              'track_color = %s' % (prefs.get('mapTrack') or ''),
              '']
    lines += ['[broadcast]',
              '; the splash screen\'s title, and the end card\'s line',
              'title = %s' % (prefs.get('raceTitle') or '').replace('\n', ' '),
              'end_text = %s' % (prefs.get('endText') or '').replace('\n', ' '),
              '']
    lines += ['[logo]',
              'show = %s' % onoff(prefs.get('logoShow', True)),
              'x = %s' % px(prefs.get('logoX'), STAGE_W),
              'y = %s' % px(prefs.get('logoY'), STAGE_H),
              'size = %s' % px(float(prefs.get('logoSize') or 150) / LOGO_UNITS,
                               STAGE_W),
              '']
    lines += player_lines()
    tmp = INI_PATH + '.tmp'
    try:
        with open(tmp, 'w', encoding='utf-8') as f:
            f.write('\n'.join(lines))
        os.replace(tmp, INI_PATH)
    except OSError as e:
        print('  ! could not write %s: %s' % (INI_NAME, e))


def race_stamp():
    """'  race 12:34  lap 5' from the live recording's newest frame (the
    session clock and the leader's lap); empty when there is none."""
    try:
        fr = (getattr(sys.modules.get('exporter'), 'LIVE', None) or {}).get('frames')
        if not fr:
            return ''
        f = fr[-1]
        et = float(f['et'])
        laps = max((c.get('laps', 0) for c in f['cars']), default=0)
        return '  race %d:%02d  lap %d' % (et // 60, et % 60, laps + 1)
    except Exception:
        return ''


class LogTee:
    """Everything printed, kept for the player's own window (see
    control_window) and passed on to the console when there is one. The exe
    has no console: without this, print() would have nowhere to go."""
    def __init__(self, orig):
        self.orig = orig
        self.lines = []
        self.part = ''

    def write(self, text):
        if self.orig is not None:
            try:
                self.orig.write(text)
                self.orig.flush()
            except Exception:
                pass
        text = self.part + text
        *done, self.part = text.split('\n')
        stamp = time.strftime('%H:%M:%S') + race_stamp()
        self.lines.extend('%s  %s' % (stamp, l.strip()) if l.strip() else l for l in done)
        return len(text)

    def flush(self):
        pass

    def isatty(self):
        return False


LOG = LogTee(sys.stdout)
sys.stdout = LOG
sys.stderr = LogTee(sys.stderr)
sys.stderr.lines = LOG.lines        # one log, both streams


def relaunch(extra=()):
    """A fresh start of the player with these arguments, then this one goes:
    the cleanest way to leave a race behind, a live feed and its worker
    included. The open pages see the new race themselves (SKR_REOPENED)."""
    import subprocess
    cmd = [sys.executable] if FROZEN else [sys.executable, os.path.abspath(sys.argv[0])]
    subprocess.Popen(cmd + list(extra), cwd=HERE, close_fds=True,
                     # PYINSTALLER_RESET_ENVIRONMENT: the new exe starts as its
                     # own onefile app, not as a child of this one -- without it
                     # it fails "invalid originating onefile parent process"
                     # once this one exits.
                     env=dict(os.environ, SKR_REOPENED='1',
                              PYINSTALLER_RESET_ENVIRONMENT='1'))
    stop_workers()
    os._exit(0)


def _remote_open(job):
    """/control/open: another race without the start window. job is
    {path}, {live: true} or {newest: true}; a bare name is looked up among
    the recordings and replays."""
    args = ['--no-preflight', '--no-open']
    if job.get('live'):
        args.append('--live')
    elif job.get('newest'):
        args.append('--newest')
    else:
        want = str(job.get('path') or '').strip()
        if not want:
            return False, 'give path, live or newest'
        if not os.path.isfile(want):
            pool = list(recordings()) + list(replays())
            hits = [p for p in pool if os.path.basename(p).lower() == want.lower()] or                    [p for p in pool if want.lower() in os.path.basename(p).lower()]
            if not hits:
                return False, 'no recording or replay matches %r' % want
            if len(hits) > 1 and not job.get('first'):
                return False, '%d match %r: %s' % (len(hits), want,
                                                   '; '.join(os.path.basename(h) for h in hits[:8]))
            want = hits[0]
        args.append(want)
    if job.get('overlay') in ('skr', 'rf2', 'both'):
        args += ['--overlay', job['overlay']]
    threading.Timer(0.3, relaunch, args=(args,)).start()   # answer first
    return True, 'reopening with ' + ' '.join(args)


def _remote_quit():
    stop_workers()
    os._exit(0)


def control_window(title, pages, rf2_pages=()):
    """The player's window while it serves: the log, resizable, and buttons
    to open the pages again. Closing it stops the player. Falls back to
    waiting quietly when there is no desktop."""
    try:
        import tkinter as tk
        from tkinter import ttk
        root = tk.Tk()
        ui_style(root)
    except Exception:
        while True:
            time.sleep(1)
    root.title(title)
    root.geometry('900x520')
    root.minsize(520, 260)
    bar = tk.Frame(root, padx=10, pady=8)
    bar.pack(side='top', fill='x')
    for label, url in pages:
        ttk.Button(bar, text=label, command=lambda u=url: webbrowser.open(u)).pack(
            side='left', padx=(0, 8))
    for label, url in rf2_pages:
        ttk.Button(bar, text=label, command=lambda u=url: webbrowser.open(u)).pack(
            side='left', padx=(0, 8))
    def another():
        if not ui_ask(
                'SKR HUD Player', 'Open another race? This one stops (the live '
                'director too) and the start window comes up. The open pages '
                'load the new race by themselves.', parent=root, yes='OK', no='Cancel'):
            return
        try:
            relaunch()
        except OSError as e:
            ui_warn('SKR HUD Player', 'Could not start it again: %s' % e, parent=root)
    ttk.Button(bar, text='Open another race\u2026', command=another).pack(
        side='left', padx=(0, 8))
    ttk.Button(bar, text='Copy page links', command=lambda: (
        root.clipboard_clear(),
        root.clipboard_append('\n'.join(u for _, u in list(pages) + list(rf2_pages))))).pack(
        side='left', padx=(0, 8))
    tk.Label(bar, text='Close this window to stop.', fg=UI_MUTED).pack(side='right')
    # The player's own CPU and memory -- itself plus the live feed's worker
    # process -- in the window and in its title, so the taskbar shows it too.
    usage = tk.Label(bar, text='', fg=UI_TEXT, font=('Segoe UI', 9, 'bold'))
    usage.pack(side='right', padx=(0, 16))
    try:
        import psutil
        me = psutil.Process()
        procs = {}

        def measure():
            try:
                alive = [me] + me.children(recursive=True)
                cpu = mem = 0.0
                for p in alive:
                    q = procs.setdefault(p.pid, p)
                    try:
                        cpu += q.cpu_percent(None)
                        mem += q.memory_info().rss
                    except psutil.Error:
                        procs.pop(p.pid, None)
                for pid in list(procs):
                    if pid not in {p.pid for p in alive}:
                        procs.pop(pid)
                # cpu_percent counts one core as 100: shown as a share of
                # the whole machine, as Task Manager does.
                cpu /= psutil.cpu_count() or 1
                txt = 'CPU %.0f%%  \u00b7  RAM %.0f MB' % (cpu, mem / 1e6)
                usage.configure(text=txt)
                root.title('%s  [%s]' % (title, txt))
            except Exception:
                pass
            root.after(2000, measure)
        measure()
    except Exception:
        pass
    box = tk.Frame(root)
    box.pack(side='top', fill='both', expand=True, padx=10, pady=(0, 10))
    txt = tk.Text(box, wrap='word', font=('Consolas', 9), bg=UI_SOFT, fg=UI_TEXT,
                  insertbackground=UI_TEXT, relief='flat', padx=8, pady=6)
    sb = ttk.Scrollbar(box, command=txt.yview)
    txt.configure(yscrollcommand=sb.set)
    sb.pack(side='right', fill='y')
    txt.pack(side='left', fill='both', expand=True)
    shown = [0]

    def pump():
        n = len(LOG.lines)
        if n > shown[0]:
            at_end = txt.yview()[1] > 0.98
            txt.insert('end', '\n'.join(LOG.lines[shown[0]:n]) + '\n')
            shown[0] = n
            # Keep the window's log to its last few thousand lines.
            extra = int(txt.index('end-1c').split('.')[0]) - 5000
            if extra > 0:
                txt.delete('1.0', '%d.0' % (extra + 1))
            if at_end:
                txt.see('end')
        root.after(300, pump)

    def close():
        if ui_ask('SKR HUD Player', 'Stop the player? The HUD and director & commentator '
                  'pages stop updating.', parent=root, yes='Stop', no='Cancel'):
            root.destroy()
    root.protocol('WM_DELETE_WINDOW', close)
    pump()
    root.lift()
    root.mainloop()


def fatal_window(text):
    """The reason the player stopped, in a window: the exe has no console to
    leave it in."""
    try:
        import tkinter as tk
        from tkinter import ttk
        root = tk.Tk()
        root.title('SKR HUD Player ' + VERSION + ' -- stopped')
        root.geometry('820x420')
        t = tk.Text(root, wrap='word', font=('Consolas', 9))
        t.insert('end', text)
        t.pack(fill='both', expand=True, padx=10, pady=10)
        ttk.Button(root, text='Close', command=root.destroy).pack(pady=(0, 10))
        root.mainloop()
    except Exception:
        pass


# ---- test period and update notice (checked once, at startup only: never
# while a race is playing, and never stopping the player for want of the
# internet).
# A test build stops TEST_DAYS days after the date in its VERSION; 0 for a
# release with no end date. Only the built exe -- running from source is not
# limited.
TEST_DAYS = 30
# A small JSON file you host (e.g. raw.githubusercontent.com/.../update.json):
#   {"latest": "2026.12.05.1", "message": "...", "url": "https://...",
#    "block": ["2026.12.01.18"]}
# A newer "latest" shows a notice; a version listed in "block" (a build with
# a serious bug) will not start. Blank: no check.
UPDATE_URL = ''


def _version_date():
    try:
        y, m, d = (int(x) for x in VERSION.split('.')[:3])
        return datetime.date(y, m, d)
    except Exception:
        return None


def _vkey(v):
    try:
        return tuple(int(x) for x in str(v).split('.'))
    except ValueError:
        return ()


def _notice(title, text, error=False):
    print('  %s: %s' % (title, text))
    try:
        import tkinter as tk
        r = tk.Tk()
        r.withdraw()
        ui_style(r)
        (ui_warn if error else ui_info)(title, text)
        r.destroy()
    except Exception:
        pass


def startup_checks():
    """The test period, then the update notice. Fails open: no internet,
    no file, a bad file -- the player starts as usual."""
    built = _version_date()
    if FROZEN and TEST_DAYS and built:
        ends = built + datetime.timedelta(days=TEST_DAYS)
        if datetime.date.today() > ends:
            _notice('SKR HUD Player ' + VERSION,
                    'This test version ended on %s (%d days after it was built).\n\n'
                    'Please download the latest version.' % (ends.isoformat(), TEST_DAYS), True)
            raise SystemExit(0)
    if not UPDATE_URL:
        return
    try:
        import urllib.request
        with urllib.request.urlopen(UPDATE_URL, timeout=3) as r:
            info = json.loads(r.read().decode('utf-8'))
    except Exception:
        return
    if not isinstance(info, dict):
        return
    where = ('\n\n' + info['url']) if info.get('url') else ''
    if VERSION in (info.get('block') or []):
        _notice('SKR HUD Player ' + VERSION,
                'This version has a serious problem and has been withdrawn.\n\n%s'
                'Please download the latest version.%s' % (
                    (info['message'] + '\n\n') if info.get('message') else '', where), True)
        raise SystemExit(0)
    latest = info.get('latest')
    if latest and _vkey(latest) > _vkey(VERSION):
        _notice('SKR HUD Player -- update available',
                'Version %s is available (you have %s).%s%s' % (
                    latest, VERSION, ('\n\n' + info['message']) if info.get('message') else '', where))


class _Tee:
    """Everything the console shows, also into the run's log file."""
    def __init__(self, a, f):
        self.a, self.f = a, f
    def write(self, t):
        try:
            if self.a is not None:
                self.a.write(t)
        except Exception:
            pass
        try:
            if t:
                # each line stamped with the clock time, to match a stream
                ts = time.strftime('%H:%M:%S ')
                for part in t.splitlines(True):
                    if getattr(self, '_bol', True):
                        self.f.write(ts)
                    self.f.write(part)
                    self._bol = part.endswith(chr(10))
                self.f.flush()
        except Exception:
            pass
        return len(t)
    def flush(self):
        for x in (self.a, self.f):
            try:
                x.flush()
            except Exception:
                pass
    def __getattr__(self, k):
        return getattr(self.a, k)


def _log_everything():
    """Every run logged (2026-12-05: a stream's director stopped and the
    run had no log): work/logs/player-<date-time>.log, the last 30 kept."""
    try:
        base = os.path.dirname(sys.executable) if getattr(sys, 'frozen', False) else HERE
        d = os.path.join(base, 'work', 'logs')
        os.makedirs(d, exist_ok=True)
        old = sorted(x for x in os.listdir(d) if x.startswith('player-'))
        for x in old[:-29]:
            try:
                os.remove(os.path.join(d, x))
            except OSError:
                pass
        f = open(os.path.join(d, time.strftime('player-%Y%m%d-%H%M%S.log')), 'a',
                 encoding='utf-8', errors='replace')
        f.write('%s  SkrHudPlayer %s  %s\n' % (time.strftime('%Y-%m-%d %H:%M:%S'),
                                               VERSION, ' '.join(sys.argv[1:])))
        sys.stdout = _Tee(sys.stdout, f)
        sys.stderr = _Tee(sys.stderr, f)
    except Exception as e:
        print('  ! no log file this run: %s' % e)


def main():
    # Progress must appear as it happens. Python block-buffers stdout when it
    # is not a terminal (a shortcut, a redirect, a log), so without this the
    # window sits blank through a minute of work and then prints everything
    # at once -- indistinguishable from a hang.
    try:
        sys.stdout.reconfigure(line_buffering=True)
    except Exception:
        pass

    _log_everything()
    if ensure_admin(sys.argv[1:]):
        return

    startup_checks()

    global RECDIR, REPLAYDIR, SVGDIR
    RECDIR, REPLAYDIR, SVGDIR = rf2_dirs(status=lambda m: print('  %s' % m))
    # Either folder will do: without the plugin there are no recordings,
    # and a race can still be opened from its replay.
    if not os.path.isdir(RECDIR) and not os.path.isdir(REPLAYDIR):
        raise SystemExit('no rFactor 2 install found -- set SKR_RF2 to its folder')

    args = [a for a in sys.argv[1:]]
    out = ''
    if '--out' in args:
        i = args.index('--out')
        if i + 1 < len(args):
            out = args[i + 1]
            del args[i:i + 2]
        else:
            del args[i]
    if '--list' in args:
        for p in recordings():
            print('  %s' % p)
        return

    # Before anything else: the setting that decides whether the NEXT
    # recording is usable. Skipped for --no-preflight and for a run nobody is
    # watching, which must not stop to ask a question.
    if '--no-preflight' not in args:
        try:
            preflight_realtime_splits()
        except Exception as e:
            print('  (could not check Realtime Splits: %s)' % e)

    decimate = 1
    if '--decimate' in args:
        i = args.index('--decimate')
        decimate = max(1, int(args[i + 1]))
        del args[i:i + 2]
    logo = DEFAULT_LOGO
    if '--logo' in args:
        i = args.index('--logo')
        logo = args[i + 1]
        del args[i:i + 2]
    if '--no-logo' in args:
        logo = None
    no_serve = '--no-serve' in args
    port = 8749
    if '--port' in args:
        i = args.index('--port')
        port = int(args[i + 1])
        del args[i:i + 2]
    newest = '--newest' in args
    live = '--live' in args
    player_load()
    no_open = '--no-open' in args or not PLAYER['open_browser']
    overlay = PLAYER['overlay']
    if '--overlay' in args:
        i = args.index('--overlay')
        if i + 1 < len(args) and args[i + 1].lower() in ('skr', 'rf2', 'both'):
            overlay = args[i + 1].lower()
            del args[i:i + 2]
        else:
            del args[i]
    args = [a for a in args if not a.startswith('--')]

    path = args[0] if args else None
    vcr, source = None, 'recording'
    if path and path.lower().endswith('.vcr'):
        vcr, path, source = path, None, 'replay'
    elif path:
        pass
    elif newest or live:
        found = recordings()
        if not found:
            raise SystemExit('no recordings in %s' % RECDIR)
        path = found[0]
        print('newest recording: %s' % os.path.basename(path))
    else:
        entries = races()
        if not entries:
            raise SystemExit('no recordings in %s and no race replays in %s'
                             % (RECDIR, REPLAYDIR))
        picked = pick_race(entries, overlay, PLAYER['open_browser'])
        if not picked:
            return
        path, vcr, source, overlay, opening = picked
        if source == 'live':
            live, source = True, 'recording'
            found = recordings()
            if not found:
                raise SystemExit('no recordings in %s' % RECDIR)
            path = found[0]
        no_open = '--no-open' in args or not opening
        if (overlay, opening) != (PLAYER['overlay'], PLAYER['open_browser']):
            player_save(overlay=overlay, open_browser=opening)
        if source == 'replay':
            path = None
        print('  %s%s' % (os.path.basename(path or vcr),
                          '  (timing from the replay)' if source == 'replay' else ''))
    src_path = path or vcr

    def build(progress):
        """Everything slow, in the order it happens: read the timing, trace
        the map, build the page. Returns (rec, map, html)."""
        global IMPACTS, PAIRED_VCR
        if source == 'replay':
            progress.stage('Reading the timing from the replay', 0.0, 0.94)
            rec = read_replay(vcr, progress)
            IMPACTS = replay_impacts(vcr, rec['roster'])
            print('  impacts from the replay: %d' % len(IMPACTS))
            dur = skrrec.duration(rec)
            print('  %s -- %s, rebuilt from the replay: %d frames over %d:%02d, '
                  '%d cars' % (rec['header']['track'], rec['header']['sessionName'],
                               len(rec['frames']), int(dur // 60), int(dur % 60),
                               len(rec['roster'])))
            print('  no tyre compounds in this mode -- that column stays empty')
            mapdata, svg = rec.pop('map', None), None
            if mapdata:
                note = ('map traced from the same replay: %d samples, %.0fm lap'
                        % (mapdata['samples'], mapdata['length']))
            else:
                svg = tinypedal_svg(rec['header']['track'])
                note = ('too little of the lap was driven to trace a map; %s'
                        % ('using TinyPedal SVG' if svg else 'no map'))
        else:
            progress.stage('Reading the recording', 0.0, 0.05)
            try:
                rec = skrrec.read(path)
            except PermissionError:
                # The recorder plugin holds the file open until rF2 leaves
                # the session it is recording -- watching that session's
                # replay from inside it included.
                raise SystemExit('%s is still being recorded: rF2 is still in that '
                                 'session. Leave it (back to the main menu) or close '
                                 'rF2, then open it again.' % os.path.basename(path))
            while live and not rec['frames']:
                # The session has only just started: wait for the first frames.
                print('  live: waiting for the race to start recording...')
                time.sleep(5)
                rec = skrrec.read(path)
            if not rec['frames']:
                raise SystemExit('%s has no frames in it' % path)

            dur = skrrec.duration(rec)
            print('  %s -- %s, %d frames over %d:%02d, %d cars, stride %s'
                  % (rec['header']['track'], rec['header']['sessionName'],
                     len(rec['frames']), int(dur // 60), int(dur % 60),
                     len(rec['roster']), rec['strides']))
            if not rec['cleanEnd']:
                print('  ! no end marker -- the session was cut short, '
                      'everything up to the last frame is still good')

            mode, share = splits_mode(rec)
            if mode == 'off':
                print('  ! recorded with rFactor 2\'s "Realtime Splits" turned OFF')
                print('    Gaps in this recording refresh three times a lap, at the')
                print('    timing lines, instead of live -- they will step rather than')
                print('    count. They are shown correctly either way, but the detail')
                print('    in between was never recorded and cannot be recovered.')
                print('    For the next one: set "Realtime Splits" to true in')
                print('    UserData\\player\\player.JSON, with the game closed.')
                if find_replay(path):
                    print('    For this one: open it again and pick "Timing from:')
                    print('    Replay file" -- the replay has the gaps live.')
            elif mode == 'mixed':
                print('  ! "Realtime Splits" was toggled partway through this session '
                      '(%.0f%% of it recorded with it off)' % (share * 100))
                print('    Gaps update live for part of the recording and step three '
                      'times a lap for the rest.')

            if not live:
                imp_vcr = find_replay(path)
                # The race's replay, for the penalties' reasons and impacts:
                # paired here too when the start window did not pair it.
                if imp_vcr and not PAIRED_VCR:
                    PAIRED_VCR = imp_vcr
                if imp_vcr:
                    IMPACTS = replay_impacts(imp_vcr, rec['roster'])
                    if not rec.get('damage'):    # the recorder's own is better
                        apply_replay_damage(rec['frames'])
                    print('  impacts from %s: %d' % (os.path.basename(imp_vcr), len(IMPACTS)))
            progress.stage('Tracing the track map', 0.05, 0.94)
            if live:
                mapdata, svg, note = live_map(rec, path)
            else:
                mapdata, svg, note = track_map(rec, path, progress=progress)
        print('  %s' % note)

        progress.stage('Building the page', 0.94, 1.0)
        with open(TEMPLATE, encoding='utf-8') as f:
            html = f.read()
        # A logo picked on the page (logo\custom.*) is used,
        # but not one given with --logo or --no-logo.
        exporter.INI_FILE = INI_PATH
        if logo == DEFAULT_LOGO and exporter.custom_logo():
            logo_svg, uri = logo_asset(exporter.custom_logo())
        else:
            logo_svg, uri = logo_asset(logo)
        if logo and not (logo_svg or uri):
            print('  ! logo not found: %s' % logo)
        # The page holds every frame it is given, as script: past a budget
        # of car-frames the browser never gets through parsing it and the
        # page comes up empty (the 24 h Spa: 438k frames x 33 cars, a
        # 716 MB page, 2026-12-03). So the frames are thinned to fit --
        # the 24 h to every 10th, a step of 2 s, which the tower does not
        # miss. A --decimate on the command line is a floor, never thinned
        # back to.
        try:
            nc = max(1, len(rec['roster']))
            budget = 1_500_000
            auto = max(1, -(-len(rec['frames']) * nc // budget))
        except Exception:
            auto = 1
        dec = decimate
        if auto > dec:
            print('  %d frames x %d cars: the page keeps every %s frame (%.1f s steps)'
                  % (len(rec['frames']), nc, {2: '2nd', 3: '3rd'}.get(auto, '%dth' % auto), auto * 0.2))
            dec = auto
        pl = payload(rec, mapdata, svg, dec, logo_svg, uri,
                     (director.BATTLE['gap'], director.BATTLE['min'], director.BATTLE['join'])
                     if live else None)
        pl['meta']['live'] = bool(live)
        if not live:
            summary_save(src_path, pl, rec)
        if live:
            # Live: only the battles of the battle settings in use (see
            # _live_job) -- the page refreshes them if the settings change.
            g, mn, jn = director.BATTLE['gap'], director.BATTLE['min'], director.BATTLE['join']
            pl['events'] = [e for e in pl['events'] if e[1] != 'battle' or len(e) < 11 or (
                abs(e[8] - g) < 0.01 and abs(e[9] - mn) < 0.01 and abs(e[10] - jn) < 0.01)]
        data = json.dumps(pl, separators=(',', ':'))
        if len(data) > 60_000_000:
            print('  ! %d MB of data embedded -- if the page is slow, rerun with '
                  '--decimate 2' % (len(data) // 1_000_000))
        progress(1.0)
        return rec, mapdata, html.replace('/*__DATA__*/ null', data)

    try:
        rec, mapdata, html = with_progress(build)
        exporter.EVENTS = rec.get('events') or []
        if live:
            g, mn, jn = director.BATTLE['gap'], director.BATTLE['min'], director.BATTLE['join']
            exporter.EVENTS = [e for e in exporter.EVENTS if e[1] != 'battle' or len(e) < 11 or (
                abs(e[8] - g) < 0.01 and abs(e[9] - mn) < 0.01 and abs(e[10] - jn) < 0.01)]
        exporter.CUT_PATH = director.cut_path(src_path)
        exporter.DRIVERS = {i: r.get('driver') or '' for i, r in rec['roster'].items()}
        exporter.ROSTER = rec['roster']
        exporter.CAMERAS_PATH = os.path.join(HERE, 'cameras.json')
        exporter.INI_FILE = INI_PATH
        exporter.LOGO_DEFAULT = logo
        exporter.LOGO_BUNDLE_DIR = BUNDLE
        director.set_race(rec.get('frames') or [], rec['roster'],
                          (rec.get('header') or {}).get('track') or '',
                          exporter.load_cameras())
    except Cancelled:
        print('  cancelled')
        return
    # The /*__INI__*/ marker is deliberately left alone here: the server
    # fills it on every page load (see ini_provider in exporter), because the
    # page writes the file and a reload has to see what the last save put
    # there. Filling it once at startup baked in "no file yet" for the whole
    # session.

    # SERVED, not opened from disk. A page on file:// cannot ask anything to
    # render for it, so the Record button would have nothing to talk to --
    # and the exporter needs a URL it can point a headless browser at anyway.
    if not no_serve:
        # Exports go NEXT TO THE PLAYER, not into the rF2 install where the
        # recordings live -- a folder inside Program Files is not somewhere
        # anyone goes looking for a video they just made. --out overrides it,
        # and so does the folder box on the page.
        out_dir = out or os.path.join(HERE, 'Exports')
        try:
            os.makedirs(out_dir, exist_ok=True)
        except OSError:
            out_dir = os.path.dirname(src_path)
        # Lets follow mode notice if rF2 has a DIFFERENT race's replay loaded
        # than the recording being served -- see the guard in exporter.py.
        # A replay's track name taken from the mod's Layout line (a renamed
        # replay) is not always the name rF2 reports, so it is left out of
        # the check rather than trusted -- the roster and session still are.
        layout_name = rec.get('replay', {}).get('trackFrom') == 'layout'
        exporter.fingerprint = {
            'track': '' if layout_name else rec['header']['track'],
            'session': rec['header'].get('session'),
            'sessionName': rec['header'].get('sessionName'),
            'drivers': [c['driver'] for c in rec['roster'].values()],
        }
        # Every change the page makes to its options or layout comes back
        # through /prefs and lands in the ini beside the exe.
        exporter.on_prefs = ini_save
        control.PLAYER.update(version=VERSION, race=os.path.basename(src_path),
                              path=src_path, source=source, live=bool(live),
                              track=rec['header'].get('track'),
                              session=rec['header'].get('sessionName'),
                              cars=len(rec['roster']), started=time.time(),
                              pid=os.getpid(), frozen=FROZEN)
        control.on_open = _remote_open
        control.on_quit = _remote_quit
        exporter.ini_provider = ini_load
        if live:
            print('  LIVE: following %s as it is recorded' % os.path.basename(src_path))
            live_feed(src_path, decimate)
        url = exporter.serve(html, out_dir,
                             os.path.splitext(os.path.basename(src_path))[0],
                             port=port)
        print('  exports go to %s' % out_dir)
        # The HUD's server runs whichever overlay was picked: it is also
        # what tells the broadcast overlay which car the camera is on, and
        # its page is the replay remote and the events list either way.
        print('  SKR HUD          %s' % url)
        print('  Live director & commentator  %s' % url.rsplit('/', 1)[0] + '/commentator')
        # rF2's own broadcast overlay, following the same race on the same
        # clock: the game's pages, with the timing answered from here.
        rf2_pages = []
        if overlay in ('rf2', 'both'):
            bport = overlayfeed.start(rec, mapdata, exporter.focused_slot)
            if bport:
                # The control panel switches things on; the overlay page is
                # what they appear on -- both open, one each.
                rf2_pages = ['http://127.0.0.1:%d/overlays/controlpanel.html' % bport,
                             'http://127.0.0.1:%d/overlays/overlays.html' % bport]
                print('  rF2 overlay      %s' % rf2_pages[1])
                print('  control panel    %s' % rf2_pages[0])
                print('  (rF2\'s overlay pages come from the game: rFactor 2 has '
                      'to be running)')
            else:
                print('  ! no free port for rF2\'s broadcast overlay')
        # Restarted by Open another race...: the pages are open already and
        # load the new race themselves -- no second set of tabs.
        if not no_open and not os.environ.get('SKR_REOPENED'):
            webbrowser.open(url)
            # The live director & commentator page too: it is where the
            # director is run from, so it is wanted every time.
            webbrowser.open(url.rsplit('/', 1)[0] + '/commentator')
            for page in rf2_pages:
                webbrowser.open(page)
        comm = url.rsplit('/', 1)[0] + '/commentator'
        what = ('LIVE: ' if live else '') + os.path.splitext(os.path.basename(src_path))[0]
        try:
            control_window('SKR HUD Player %s -- %s' % (VERSION, what),
                           [('Open HUD page', url), ('Open live director & commentator page', comm)],
                           [('Open rF2 overlay', rf2_pages[1]),
                            ('Open rF2 control panel', rf2_pages[0])] if rf2_pages else [])
        except KeyboardInterrupt:
            pass
        print('  closed')
        stop_workers()
        os._exit(0)             # the server and live feed threads with it

    out = os.path.splitext(src_path)[0] + '.html'
    try:
        with open(out, 'w', encoding='utf-8') as f:
            f.write(html)
    except OSError:
        out = os.path.join(HERE, os.path.basename(out))
        with open(out, 'w', encoding='utf-8') as f:
            f.write(html)

    print('  wrote %s (%.1f MB)' % (out, os.path.getsize(out) / 1e6))
    if not no_open:
        webbrowser.open('file:///' + out.replace('\\', '/'))


if __name__ == '__main__':
    import multiprocessing
    multiprocessing.freeze_support()   # the live feed's worker, in the built exe
    try:
        main()
    except SystemExit as e:
        # A packed exe launched by double click closes the instant it stops,
        # taking the reason with it. Hold the window open so the message can
        # actually be read.
        if FROZEN and e.code not in (0, None):
            if isinstance(e.code, str):
                print(e.code)
            fatal_window('\n'.join(LOG.lines[-200:]))
        raise
    except Exception:
        if FROZEN:
            import traceback
            traceback.print_exc()
            fatal_window('\n'.join(LOG.lines[-200:]))
            sys.exit(1)
        raise
