"""Hot laps: every lap of the open replay, laps of other sessions on the same track, and one of them read for the telemetry
overlay, on the open replay's track. No Qt in here.

    laps(race)                              [Lap] of every car, nothing left out
    best([Lap])                             each driver's best, the fastest first
    search(race, files, folders, tell, stop)    [Found]: one for every telemetry file and replay, with its laps [Guest] or why not
    open_file(race, path)                   Found of one file or replay, its laps too
    read(race, guest)                       GuestLap; trace(names) gives what teltrace.Bundle.trace gives. Raises Refused
    keep(guest), again(race, kept)          what is saved of a chosen lap, and the lap found again. Raises Refused
    own_replay(guest, stop)                 the replay a telemetry file was driven in, or None
    made_note(path, laps, pre), made_rows(path)     the laps of a replay that Studio made (ghostvcr.py)
    made_cars(race)                         puts the cars of those laps in its roster

race: raceread.read / racecache.load with its map (race['tmap']). All but laps(), best(), keep() and made_*() are slow: call them in a
thread. A race that is open is not changed.

A GUEST is a lap that is not in the open replay: of another replay, a .skrtel or a MoTeC .ld. It is laid on the open race's own path
(lapaxis), so that the same metre is the same place. Its times are its own file's.

THE LAP NUMBER of a .skrtel is the file's "Lap Number" + 1 (telfiles, _SkrSource.laps). A .ld has no lap number: its laps are counted from the
beginning of the log. Its beacon is up to 0.2 s late, so the crossing is taken where the car passes the line on the path, see _ld_laps.

THE SAME TRACK is decided by what is in the file, not by its name: _check. A file that is refused stays in the list with the reason."""
import hashlib
import json
import os
import pickle
import struct
import sys
import threading
import time
from collections import namedtuple

import numpy as np

import drivers
import findrf2
import fulltrace
import lapaxis
import pitstops
import raceread
import replayfiles
import telfiles
import trackaiw

HERE = os.path.dirname(sys.executable) if getattr(sys, 'frozen', False) else os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
INDEX = os.path.join(HERE, 'work', 'hotlaps.pkl')               # what was found in every file; safe to delete
INDEX_VERSION = 3                                                # another number: every file is looked at again. 3: the track of a mod with several, see _load
MADE = os.path.join(HERE, 'checks', 'made_replays.json')         # the laps of the replays Studio made
store = None                 # the window puts app/savefile.py here: core does not import app. Without it MADE is read and written plainly

# time: rF2's own, None = it gave none; s1 to s3: None = not known; t0, t1: on the replay's clock; valid: counted by rF2; whole: from line to
# line; pit: in the pit lane at some moment of it; start: 'line' | 'garage' | 'grid' | '' = somewhere else, or not in the replay;
# done False: not finished at the line; model: (class, car file) at the end of it, as driver is: a driver can take another car and keep his slot
Lap = namedtuple('Lap', 'car driver lap time s1 s2 s3 t0 t1 valid whole pit start done model')
# why: None = the same track, else the reason; laps: [Guest], None = a replay that was not read yet; date: 'YYYY-MM-DD hh:mm' or ''
Found = namedtuple('Found', 'path kind date track why laps')
# kind: 'replay' | 'skrtel' | 'motec'; piece: see telfiles; car: the slot in its replay, None in a telemetry file; valid None: not known;
# t0, t1: on the file's own clock; key: the lap's number in the LapAxis made for it (a file can have a lap number twice)
Guest = namedtuple('Guest', 'id path kind piece car driver lap time s1 s2 s3 valid whole date note t0 t1 key')


class Refused(Exception):
    """This lap cannot be used; the text says why."""


# ---- the laps of the open replay ---------------------------------------------------------------------------------

def laps(race):
    """[Lap] of every car, car by car. The numbers are those of lapaxis. A lap that ends as the car is put back in its garage (rF2 writes a
    crossing then, wherever the car is) is not finished; one that begins so is 'out of the garage'."""
    out, made = [], made_rows(race.get('path'))
    if made is not None:
        return [Lap(c, x['driver'], x['lap'], x['time'], x['s1'], x['s2'], x['s3'], r['t0'], r['t1'], r['el'] > 0, x['start'] == 'line' and x['done'], x['pit'], x['start'], x['done'],
                    tuple(x.get('model') or drivers.car_at(race, c)))               # its clock is another one than that of the replay it was made from, so the time says nothing here
                for c, rows in sorted(made.items()) for r in rows for x in [r['made']]]
    raw, lane = race['raw'], pitstops.lane(race)
    green = raceread.green(raw)
    tracks = {c: tr for c, tr in raw['track'].items() if len(tr)}
    line = _line(raw, tracks)
    for c in sorted(tracks):
        t, x, z = (np.asarray(tracks[c].col(k), float) for k in range(3))
        v = np.asarray(raw['drive'][c].col(0), float)
        far = np.flatnonzero(np.hypot(np.diff(x), np.diff(z)) > 30 + 2 * np.maximum(v[1:], v[:-1]) / 3.6 * np.diff(t))      # as in lapaxis._follow
        jumps = [(t[i], t[i + 1]) for i in far]

        def at_line(et, el):
            """Is a crossing one at the line? One with a lap time is. rF2 also writes one, without a time, when a car gives up its lap, wherever it is
            then: it is put into its garage at that moment or up to 3 s later, or not at all (Castle Combe classic P1 3, 30 Dec 2026)."""
            if el > 0:
                return True
            if any(a <= et <= b for a, b in jumps):        # just then: where it was cannot be said
                return False
            return line is None or np.hypot(np.interp(et, t, x) - line[0], np.interp(et, t, z) - line[1]) < lapaxis.NEAR_LAG
        cross = sorted(raw['cross'].get(c, ()))
        for r in lapaxis.rows(raw, c, float(t[0]), float(t[-1])):
            t0, t1, el = r['t0'], r['t1'], r['el'] if r['el'] > 0 else None
            if r['starts']:
                start = 'line' if at_line(t0, r['el0']) else 'garage' if any(b > t0 - 1 and a < t1 for a, b in jumps) else ''
            elif r['lap'] == 1 and green and t0 == green:
                start = 'grid'
            else:                                      # the first record of the car: it stands in its garage, or it is on its way already
                start = 'garage' if t0 == t[0] and v[0] < 5 else ''
            done = r['ends'] and at_line(t1, r['el'])
            out.append(Lap(c, drivers.at(race, c, t1), r['lap'], el, *_sectors(cross, t0, t1, el, start, done), t0, t1, el is not None, start == 'line' and done
                           and not any(a < t1 and b > t0 for a, b in jumps), any(a < t1 and b > t0 for a, b in lane.get(c, ())), start, done, drivers.car_at(race, c, t1)))
    return out


def _line(raw, tracks):
    """(x, z) of the line: where the cars were at the crossings with a lap time, the middle of them. None if there is none."""
    at = [(np.interp(et, tr.col(0), tr.col(1)), np.interp(et, tr.col(0), tr.col(2))) for c, tr in tracks.items() for et, _, line, el in raw['cross'].get(c, ()) if not line and el > 0]
    return np.median(np.array(at, float), 0) if at else None


def _sectors(cross, t0, t1, time, start, done):
    """(s1, s2, s3) of a lap. rF2 writes the time since the start of the lap with each sector line, more exactly than the clock of a
    long race can be; where it does not, the clock is used."""
    a, b = (next((x for x in reversed(cross) if x[2] == k and t0 < x[0] < t1), None) for k in (1, 2))
    since = lambda x: x[3] if x[3] > 0 else x[0] - t0 if start in ('line', 'grid') else None
    if a and b and a[0] >= b[0]:
        return None, None, None
    s1 = since(a) if a else None
    s2 = b[3] - a[3] if a and b and a[3] > 0 and b[3] > 0 else b[0] - a[0] if a and b else None
    return s1, s2, None if not (b and done) else time - b[3] if time and b[3] > 0 else t1 - b[0]


def best(some):
    """The best lap of each driver among these, the fastest first. Drivers, not cars: two drivers of one car get one each."""
    out = {}
    for x in some:
        if x.time and (x.driver not in out or x.time < out[x.driver].time):
            out[x.driver] = x
    return sorted(out.values(), key=lambda x: x.time)


def note(x):
    """What is to be said of a Lap, '' if nothing."""
    return ', '.join(text for text, on in (('from the grid', x.start == 'grid'), ('out of the garage', x.start == 'garage'), ('not begun at the line', not x.start),
                                           ('pit lane', x.pit), ('not finished', not x.done), ('not counted by rF2', x.done and not x.valid)) if on)


# ---- a telemetry file on the open track --------------------------------------------------------------------------

class _Car:
    """One piece of a telemetry file as lapaxis wants a car: where it was, and how fast."""
    def __init__(self, src, piece):
        (tx, x, _), (tz, z, _), (tv, v, _) = (src.column(n, piece) for n in ('Pos X', 'Pos Z', 'Speed'))
        t = np.union1d(tx, tz)                                    # each channel can be written at its own times
        if len(t) < 2 or not len(tv):
            raise ValueError('it does not say where the car was')
        self.t, self.x, self.z, self.speed = t, np.interp(t, tx, x), np.interp(t, tz, z), np.interp(t, tv, v)


class _Full:
    """What lapaxis needs of a fulltrace.Full: the pieces of the file are its cars."""
    def __init__(self, cars):
        self._cars, self.cars = cars, list(cars)

    def __contains__(self, c):
        return c in self._cars

    def car(self, c):
        return self._cars[c]


def _stand_in(race, src):
    """(LapAxis of the file on the open race's path, {piece: rows}). A row has besides what lapaxis needs `it`: the lap as the file gives it."""
    if not all(n in src.names() for n in ('Speed', 'Pos X', 'Pos Z')):
        raise ValueError('it does not say where the car was')
    cars = {}
    for k in range(len(src.pieces)):
        try:
            cars[k] = _Car(src, k)
        except ValueError:
            if len(src.pieces) == 1:
                raise
    lane = {}
    if src.kind == 'skrtel' and 'In Pit Lane' in src.names():
        for k in cars:
            t, v, _ = src.column('In Pit Lane', k)
            lane[k] = [(float(a), float(b)) for a, b, on in zip(t, np.r_[t[1:], src.pieces[k][1]], v) if on]
    rows = {k: [] for k in cars}
    # 'pits' is there already: pitstops does not look for stops in a race that has nothing of the kind
    axis = lapaxis.LapAxis(dict(path=src.f.path, track=src.track, length=src.pieces[-1][1], tmap=race['tmap'], raw=dict(cross={}, lights=[]), pits=({}, lane)), _Full(cars), rows=rows)
    for k in cars:
        was = -1
        for i, x in enumerate(src.laps(k) if src.kind == 'skrtel' else _ld_laps(axis, src)):
            el = x['time'] or -1
            rows[k].append(dict(lap=i + 1, t0=x['t0'], t1=x['t1'], el=el, el0=was, starts=x['starts'], ends=x['ends'], it=x))
            was = el
    return axis, rows


NOSE = 2.3          # m: rF2 counts the line this much before the car's middle is at the path's 0. Measured 1.6 to 2.9 m, it depends on the car


def _ld_laps(axis, src):
    """As telfiles' laps(), for a MoTeC log. The beacon only says about when the line was crossed (up to 0.2 s late): the moment is that at which
    the followed distance is NOSE short of a whole number of laps. A beacon with no such place near it is left at its own time."""
    s, t, L = axis._follow(0)[0], axis.full.car(0).t, axis.length
    at = []
    for b in src.f.crossings():
        to = round((np.interp(b, t, s) + NOSE) / L) * L - NOSE
        i, j = np.searchsorted(t, (b - 1, b + .3))
        k = np.flatnonzero((s[i:j - 1] < to) & (s[i + 1:j] >= to))
        if len(k):
            k = i + k[-1]
            b = t[k] + (to - s[k]) / (s[k + 1] - s[k]) * (t[k + 1] - t[k])
        if not at or b > at[-1]:
            at.append(float(b))
    ends = [src.pieces[0][0], *at, src.pieces[0][1]]
    last = len(ends) - 2
    return [dict(n=i + 1, t0=a, t1=b, time=b - a if 0 < i < last else None, s1=None, s2=None, s3=None, valid=False if i == last else None, starts=i > 0, ends=i < last, green=False)
            for i, (a, b) in enumerate(zip(ends, ends[1:]))]


# ---- is it the same track? -----------------------------------------------------------------------------------------

# The numbers come from the files of one PC (30 Dec 2026: 789 .skrtel, 404 .ld)
BESIDE = 30.0           # m from the path: still this track ...
SHARE = .6              # ... and so much of the driving must be there, on so much of the lap. Right tracks: 0.97 and 1.0 as a rule, the lowest 0.74 and 0.68
LENGTH = 1.0            # m: two layouts have another length. The same one: within 0.01 m; the nearest two that differ: 4 m
OFF, STRETCH = 15.0, 50.0     # m: a stretch so far beside the path, and how long it may be where every lap has it. The right track: 0, the wrong one: 96 and more
UNSURE = 'same track not certain'


def _on_path(path, x, z):
    """(share of the places near the path, share of the path's 100 m pieces that have one of them). path: lapaxis._Path."""
    if not len(x):
        return 0.0, 0.0
    near, seen = 0, np.zeros(int(path.length // 100) + 1, bool)
    for a in range(0, len(x), 2000):
        d = (x[a:a + 2000, None] - path.p[None, :, 0]) ** 2 + (-z[a:a + 2000, None] - path.p[None, :, 1]) ** 2
        i = d.argmin(1)
        ok = d[np.arange(len(i)), i] < BESIDE ** 2
        near += int(ok.sum())
        seen[(np.clip(path.d[i[ok]], 0, path.length) // 100).astype(int)] = True
    return near / len(x), float(seen.mean())


def _places(path, x, z):
    """Why these places are not of this track, or None."""
    share, seen = _on_path(path, x, z)
    if share < .05:
        return 'another track'
    if share < SHARE:
        return 'another track or layout: %d %% of it is on this one' % round(100 * share)
    if seen < SHARE:
        return 'too little of this track in it: %d %% of the lap' % round(100 * seen)


def _beside(axis, cid, x):
    """Which of the lap's metres (of the path, one value for each) a lap drove further than OFF from the path. x: a lap of axis.laps(cid)."""
    c, p = axis.full.car(cid), axis.path
    i, j = np.searchsorted(c.t, (x['t0'], x['t1']))
    s = axis.dist(cid, x['lap'], c.t[i:j])
    at, px, py = np.r_[p.d, p.d[0] + p.length], np.r_[p.p[:, 0], p.p[0, 0]], np.r_[p.p[:, 1], p.p[0, 1]]
    d = np.where(s < p.d[0], s + p.length, s)
    x, y = c.x[i:j].astype(float), -c.z[i:j].astype(float)
    off = np.hypot(x - np.interp(d, at, px), y - np.interp(d, at, py)) > OFF
    out, edge = np.zeros(int(p.length) + 1, bool), np.flatnonzero(np.diff(np.r_[0, off, 0]))
    for a, b in zip(edge[::2], edge[1::2]):            # from its first to its last place: a MoTeC log has one only every 9 m
        out[int(max(0, s[a:b].min())):int(s[a:b].max()) + 1] = True
    return out


def _own_map(race, track, track_dir=None):
    """The map of the track that a file names: the open race's own when the name is the same; None if it is not installed."""
    if trackaiw._norm(track) == trackaiw._norm(race['track']) and (not track_dir or not race.get('track_dir') or tuple(track_dir) == tuple(race['track_dir'])):
        return race['tmap']
    return _installed(race.get('path'), track, track_dir)


def _installed(path, track, track_dir):
    """The map of the installed track of this name, or None. path: a replay, to find rF2 by."""
    root = findrf2.find(path, deep=False)
    return trackaiw.load(track, 0, root, os.path.join(HERE, 'work', 'aiwcache'), None, track_dir)[0] if root and track else None


def _check(axis, length, lap, whole):
    """(why not, or None; the note). The places were tested before. In this order: a whole lap on the open path, the length of the lap, the
    longest stretch that is beside the path in every lap. length: that of the file's own track, None = not known.
    whole: [(car of the axis, lap)] from line to line. Without a whole lap the length is told when that is the reason."""
    other = length is not None and abs(length - lap) > LENGTH and 'other layout: %.0f m, this track is %.0f m' % (length, lap)
    if not whole:
        return other or 'no whole lap of this track in it', ''
    if other:
        return other, ''
    # through the pit lane a lap is beside the path for hundreds of metres: such laps say nothing
    ways = [_beside(axis, c, x) for c, x in whole if not x['pit']]
    if len(ways) > 2:
        # another layout is beside it at the same place in every lap. A driver who runs wide is not, and one lap without it is proof of this track
        edge = np.flatnonzero(np.diff(np.r_[0, np.all(ways, 0), 0]))
        far = max(edge[1::2] - edge[::2], default=0)
        if far >= STRETCH:
            return 'other layout: %d m of the lap are beside this track in every lap' % far, ''
    return None, UNSURE if len(ways) < 3 or length is None else ''


# ---- one file --------------------------------------------------------------------------------------------------------

def _path_of(race):
    m = race.get('tmap')
    return lapaxis._Path(m) if m and len(m.get('points') or ()) > 10 and m.get('length') else None


NO_MAP = 'Studio has no map of this track'


def _stat(path):
    s = os.stat(path)
    return s.st_size, s.st_mtime_ns


def _date(s):
    return time.strftime('%Y-%m-%d %H:%M', time.localtime(s)) if s else ''


def _id(path, key, *what):
    return hashlib.sha1(repr((os.path.normcase(path), key) + what).encode('utf-8', 'replace')).hexdigest()[:12]


def _notes(*texts):
    return ', '.join(x for x in texts if x)


def _telemetry(race, path, key):
    """(Found, its LapAxis or None) of a .skrtel or .ld whose places are on this track."""
    src = telfiles.source(path)
    out = Found(path, src.kind, _date(src.began()), src.track, None, [])
    axis, rows = _stand_in(race, src)
    all_ = {(k, x['lap']): x for k in rows for x in axis.laps(k)}
    # line to line: a lap from the grid is whole for lapaxis, not here
    whole = [(k, x) for (k, i), x in all_.items() if x['whole'] and rows[k][i - 1]['starts'] and not rows[k][i - 1]['it']['green']]
    length = src.track_length()
    if length is None:
        m = _own_map(race, src.track)
        length = m and m['length']
    why, unsure = _check(axis, length, axis.length, whole)
    if why:
        return out._replace(why=why), None
    who = {(k, x['lap']) for k, x in whole}
    for k in rows:
        for r in rows[k]:
            i, it = r['lap'], r['it']
            garage = any(p <= it['t0'] <= q for p, q in axis.race['pits'][1].get(k, ()))
            # a lap that was given up on the way ends (and the next one begins) somewhere on the track, see laps(): then it is not at 0 or the whole length
            at0, at1 = (abs(float(axis.dist(k, i, it[x])) - d) < 1e-6 for x, d in (('t0', 0), ('t1', axis.length)))
            done = it['ends'] and (at1 or bool(it['time']))
            text = _notes('from the grid' if it['green'] else '' if it['starts'] and (at0 or it['time']) else 'out of the garage' if garage else 'not begun at the line' if it['starts'] else 'its start is not in the file',
                          'pit lane' if all_[k, i]['pit'] else '', '' if done else 'not finished', 'not counted by rF2' if done and it['valid'] is False else '',
                          'counted by rF2: not known' if it['valid'] is None else '', 'the number is counted in this log' if src.kind == 'motec' else '', unsure)
            out.laps.append(Guest(_id(path, key, k, None, it['n'], round(it['t0'], 3)), path, src.kind, k, None, src.driver, it['n'], it['time'], it['s1'], it['s2'], it['s3'],
                                  it['valid'], (k, i) in who, out.date, text, it['t0'], it['t1'], i))
    return out, axis


class _Rough:
    """The 0.1 s rows of one car of a replay as lapaxis wants a car: enough to tell the track, without reading the replay at its full rate."""
    def __init__(self, race, c):
        self.t, self.x, self.z = (np.asarray(race['raw']['track'][c].col(k), float) for k in range(3))
        self.speed = np.asarray(race['raw']['drive'][c].col(0), float)


ENOUGH = 20             # whole laps of a replay are looked at to tell the track; a race of 24 hours has thousands


def _replay(race, path, key):
    """(Found, the replay as raceread gives it, with the open race's map, or None)."""
    other = raceread.read(path)
    out = Found(path, 'replay', _date(key[1] / 1e9), other['track'], None, [])
    x, z = (np.concatenate([np.zeros(0)] + [np.asarray(tr.col(k), float)[np.asarray(other['raw']['drive'][c].col(0), float) > telfiles.MOVING][::10]
                                            for c, tr in other['raw']['track'].items()]) for k in (1, 2))
    why = _places(_path_of(race), x, z)
    if why:
        return out._replace(why=why), None
    own = _own_map(race, other['track'], other.get('track_dir'))
    other['tmap'] = race['tmap']
    mine = laps(other)
    rough = _Full({c: _Rough(other, c) for c, tr in other['raw']['track'].items() if len(tr) > 1})
    axis = lapaxis.LapAxis(other, rough, rows=made_rows(path))
    whole = []
    for c in dict.fromkeys(q.car for q in mine if q.whole):
        good = {q.lap for q in mine if q.car == c and q.whole}
        whole += [(c, q) for q in axis.laps(c) if q['whole'] and q['lap'] in good]
        if len(whole) >= ENOUGH:
            break
    why, unsure = _check(axis, own and own['length'], axis.length, whole)
    if why:
        return out._replace(why=why), None
    for q in mine:
        out.laps.append(Guest(_id(path, key, 0, q.car, q.lap, round(q.t0, 3)), path, 'replay', 0, q.car, q.driver, q.lap, q.time, q.s1, q.s2, q.s3, q.valid, q.whole, out.date,
                              _notes(note(q), unsure), q.t0, q.t1, q.lap))
    return out, other


BAD = (ValueError, struct.error, IndexError, KeyError, ArithmeticError, EOFError)       # what a damaged file can lead to


def _why(e):
    return 'it cannot be read (%s)' % (getattr(e, 'strerror', None) or (str(e) if isinstance(e, (ValueError, OSError)) else '') or 'the file is damaged')


def _kind(path):
    return {'.vcr': 'replay', '.skrtel': 'skrtel', '.ld': 'motec'}.get(os.path.splitext(path)[1].lower())


def _look(race, path):
    """(Found, what read() goes on with). Found says why when the file cannot be used; nothing is raised."""
    kind = _kind(path)
    none = Found(path, kind or '', _written(path), '', None, [])
    if not kind:
        return none._replace(why='not a replay, .skrtel or .ld'), None
    line = _path_of(race)
    if not line:
        return none._replace(why=NO_MAP), None
    try:
        key = _stat(path)
        if kind == 'replay':
            return _replay(race, path, key)
        s = next(iter(telfiles.index({path: key}).values()))
        if 'error' in s:
            return none._replace(why='it cannot be read (%s)' % s['error']), None
        why = _sketch(line, s)
        return (none._replace(track=s['track'], why=why), None) if why else _telemetry(race, path, key)
    except FileNotFoundError:
        return none._replace(why='the file is not there'), None
    except (OSError,) + BAD as e:
        return none._replace(why=_why(e)), None


def _sketch(line, s):
    """_places for a sketch of telfiles. Only the driving counts: a car can stand in its garage for longer than it drives."""
    p = s['p'][s['p'][:, 3] > telfiles.MOVING]
    return _places(line, p[:, 1], p[:, 2]) if len(p) else 'no driving in it'


def open_file(race, path):
    """Found of one file, a replay read whole. Never raises: Found.why says what is wrong."""
    return _look(race, os.path.abspath(path))[0]


# ---- all files -------------------------------------------------------------------------------------------------------

_LOCK = threading.Lock()                # for the index


def _load():
    try:
        with open(INDEX, 'rb') as f:
            v, d = pickle.load(f)
        if v == 2:                      # only the track of replays was wrong: those again, not the recordings
            return {p: x for p, x in d.items() if not p.lower().endswith('.vcr')}
        return d if v == INDEX_VERSION else {}
    except Exception:
        return {}


def _save(d):
    part = '%s.%d.part' % (INDEX, os.getpid())
    try:
        os.makedirs(os.path.dirname(INDEX), exist_ok=True)
        with open(part, 'wb') as f:
            pickle.dump((INDEX_VERSION, d), f, protocol=pickle.HIGHEST_PROTOCOL)
        os.replace(part, INDEX)
    except OSError:                         # not kept: looked at again next time
        fulltrace._remove(part)


def search(race, files=(), folders=None, tell=None, stop=None):
    """[Found] of all telemetry files and replays in the folders and of the files picked by hand: first those of this track, then those that
    are refused, with the reason; the newest first. Nothing is left out but the open replay itself. A replay in a folder is judged by the track
    its header names and has laps None: open_file() reads it. folders None: where the two plugins write, and rF2's replays.
    tell(done, all): counts the new telemetry files first, then all of them once more. stop(): True ends it, with what was found until then."""
    if folders is None:
        root = findrf2.find(race.get('path'), deep=False)
        folders = telfiles.folders(root) + [d for d in (os.path.dirname(os.path.abspath(race['path'])) if race.get('path') else '', replayfiles.folder()) if d]
    tell, stop = tell or (lambda done, all_: None), stop or (lambda: False)
    line, out = _path_of(race), []
    found = telfiles._files(folders)
    replays = {os.path.normcase(os.path.abspath(r['path'])): os.path.abspath(r['path']) for d in folders for r in replayfiles.listing(d)}
    picked = []
    for p in dict.fromkeys(os.path.abspath(p) for p in files):
        if _kind(p) in ('skrtel', 'motec') and os.path.isfile(p):
            if os.path.normcase(p) not in map(os.path.normcase, found):
                found[p] = _stat(p)
        else:                                                      # a replay, or something that cannot be used: the reason is in Found
            picked.append(p)
            replays.pop(os.path.normcase(p), None)
    replays.pop(os.path.normcase(os.path.abspath(race.get('path') or '')), None)
    if not line:
        return [Found(p, _kind(p) or '', '', '', NO_MAP, []) for p in [*picked, *replays.values(), *found]]
    sketches = telfiles.index(found, tell, stop)
    map_ = hashlib.sha1(line.p.tobytes() + line.d.tobytes()).hexdigest()       # another map of the track: another answer
    with _LOCK:
        have, new, count = _load(), 0, len(found) + len(replays) + len(picked)
        for n, (p, s) in enumerate(sketches.items()):
            if stop():
                break
            tell(n, count)
            why = 'it cannot be read (%s)' % s['error'] if 'error' in s else _sketch(line, s)
            if why:
                out.append(Found(p, _kind(p), _written(p), s.get('track', ''), why, []))
                continue
            was = have.get(p)
            if not was or was[:2] != (found[p], map_):
                try:
                    f = _telemetry(race, p, found[p])[0]
                except OSError as e:                               # another program has it: tried again the next time
                    out.append(Found(p, _kind(p), _written(p), s['track'], _why(e), []))
                    continue
                except BAD as e:
                    f = Found(p, _kind(p), _written(p), s['track'], _why(e), [])
                was, new = (found[p], map_, f), new + 1
                have[p] = was
                if not new % 50:                                   # so that a program closed in between does not begin again
                    _save(have)
                time.sleep(.005)                                   # the window's turn
            out.append(was[2])
        same = {}                                                  # (track, folder) of a replay -> why it is another track
        for n, p in enumerate(replays.values()):
            if stop():
                break
            tell(len(found) + n, count)
            try:
                key = _stat(p)
                was = have.get(p)
                if not was or was[0] != key:
                    h = replayfiles.header(p)
                    was, new = (key, None, (replayfiles.info(p)['track'], (h['trackdir'], h['trackver']))), new + 1
                    have[p] = was
                name, where = was[2]
                if (name, where) not in same:
                    same[name, where] = _by_name(race, line, name, where)
                out.append(Found(p, 'replay', _date(key[1] / 1e9), name, same[name, where], None))
            except (OSError,) + BAD as e:
                out.append(Found(p, 'replay', _written(p), '', _why(e), None))
        if new:
            for p in [p for p in have if not os.path.exists(p)]:
                del have[p]
            _save(have)
    for p in picked:
        if stop():
            break
        out.append(open_file(race, p))
    tell(count, count)
    out.sort(key=lambda f: f.date, reverse=True)
    return sorted(out, key=lambda f: f.why is not None)


def _written(path):
    try:
        return _date(os.path.getmtime(path))
    except OSError:
        return ''


def _by_name(race, line, name, where):
    """Why a replay whose header names this track is of another one, None = the same. Two names can be one track (Spa, Assen)."""
    m = _own_map(race, name, where)
    if m is race['tmap'] or trackaiw._norm(name) == trackaiw._norm(race['track']):       # another version of it: its laps will tell
        return None
    if not m:
        return 'another track by its name, and Studio has no map of that one'
    p = np.asarray(m['points'], float)
    why = _places(line, p[:, 0], -p[:, 1])
    return why or (abs(m['length'] - line.length) > LENGTH and 'other layout: %.0f m, this track is %.0f m' % (m['length'], line.length)) or None


# ---- one lap for the overlay ---------------------------------------------------------------------------------------

def lap_time(x):
    """The time of a lap of LapAxis.laps() if it is one: rF2's own, or from line to line. Not the time a car stood in its garage and then drove to the line."""
    return x['time'] if x['valid'] or x['whole'] else None


class GuestLap:
    """guest; name: its driver; lap, time (of an uncounted lap: from line to line), whole, kind, date; t0, t1: on its file's clock. Not changed any more:
    trace() may be called on several threads at once."""
    def __init__(self, guest, bundle, car):
        self.guest, self._b, self._car = guest, bundle, car
        self.id, self.name, self.lap, self.whole, self.kind, self.date, self.t0, self.t1 = (guest.id, guest.driver, guest.lap, guest.whole, guest.kind, guest.date, guest.t0, guest.t1)
        self.time = lap_time(bundle.lap(car, guest.key))

    def trace(self, names):
        """What teltrace.Bundle.trace gives, with car None and this lap's own number. In `pos` are also the two ends of the lap: between two readings of a
        MoTeC log a car goes up to 9 m, and the time difference at the line would be without its last tenth."""
        import teltrace                                 # not at the top: teltrace imports this module
        if self.kind == 'replay':
            out = self._b.trace(self._car, self.guest.key, names)
        else:
            out = self._file(names)
        out.update(car=None, lap=self.lap, whole=self.whole)
        t, d = out['pos']['t'], out['pos']['d']
        if t:
            a, b = (float(self._b.axis.dist(self._car, self.guest.key, x)) for x in (self.t0, self.t1))
            if a == a and t[0] > self.t0:
                t.insert(0, round(self.t0, 4)), d.insert(0, round(a, 2))
            if b == b and t[-1] < self.t1:
                t.append(round(self.t1, 4)), d.append(round(b, 2))
            out['pos'].update(teltrace.places(self._b.full.car(self._car), t, [np.nan if v is None else v for v in d]))      # for the two ends as well
        return out

    def _file(self, names):
        """As Bundle.trace, but every channel is the file's: a Bundle takes the speed and the gear from the replay."""
        import teltrace                                 # not at the top: teltrace imports this module
        b, c, n = self._b, self._car, self.guest.key
        lap, ch, missing = b.lap(c, n), {}, {}
        jumps = [j for j in b.axis.jumps(c) if lap['t0'] < j[1] and j[0] < lap['t1']]
        for name in dict.fromkeys(names):
            k = teltrace.CHANNELS.get(name)             # only the channels of the list
            got = b._from_file(c, name, lap['t0'], lap['t1']) if k else 'there is no such channel'
            if isinstance(got, str):
                missing[name] = 'MoTeC has only the pedal: choose %s Pedal' % name if self.kind == 'motec' and name in ('Throttle', 'Brake') else got
                continue
            t, v, q, src, gaps = got
            t, v = teltrace._broken(t, v, q.discrete, gaps + jumps, max(teltrace.HOLE, 3 / q.rate if q.rate else 0))
            d = b.axis.dist(c, n, t)
            ok = ~np.isnan(d)
            ch[name] = dict(unit=q.unit, src=src, step=bool(q.discrete), t=teltrace._nums(t[ok], 4), d=teltrace._nums(d[ok], 2), v=teltrace._nums(v[ok], 3))
            if k.range == teltrace.FIXED:
                ch[name]['range'] = list(k.range)
        t = b.full.car(c).t
        t = t[(t >= lap['t0']) & (t <= lap['t1'])]
        d = b.axis.dist(c, n, t)
        ok = ~np.isnan(d)
        t, d = teltrace._broken(t[ok], d[ok], False, jumps, np.inf)
        return dict(car=c, lap=n, t0=lap['t0'], t1=lap['t1'], time=lap['time'], whole=lap['whole'], line=lap['line'], length=b.axis.length, ch=ch, missing=missing,
                    pos=dict(t=teltrace._nums(t, 4), d=teltrace._nums(d, 2)))


def read(race, guest):
    """GuestLap of a lap that search() or open_file() gave for this race. The file is looked at once more, so one that was changed, or that is of another
    track than the race that is open now, is refused."""
    import teltrace
    path = guest.path
    found, got = _look(race, path)
    if found.why:
        raise Refused(found.why)
    g = next((x for x in found.laps if x.id == guest.id), None)
    if not g:
        raise Refused('the file has changed since its laps were listed')
    try:
        if g.kind == 'replay':
            full = fulltrace.load(path)
            # only what lapaxis asks for: the rest of a long race would stay in the memory as long as its lap is the hot lap
            slim = dict({k: got[k] for k in ('path', 'track', 'length', 'tmap', 'roster')}, raw={k: got['raw'][k] for k in ('cross', 'lights')}, pits=({}, pitstops.lane(got)))
            b, car = teltrace.Bundle(slim, full, lapaxis.LapAxis(slim, full, rows=made_rows(path))), g.car
        else:
            src = telfiles.source(path)
            if g.kind == 'motec' and 'Steering' in src.where:       # teltrace asks for the filtered steering; here there is only one
                src.where['Steering Filtered'] = src.where['Steering']
            b, car = teltrace.Bundle(got.race, got.full, got), g.piece
            b.tel = {car: [telfiles.TelFile(path, src, 0.0, [(*src.pieces[car], car)])]}
            b.tel[car][0].channels                                  # looks through the file once: here, and not while the page waits
        if not b.lap(car, g.key):
            raise Refused('the lap is not in the file any more')
        return GuestLap(g, b, car)
    except (OSError,) + BAD as e:
        raise Refused(_why(e)) from e


def keep(guest):
    """What is saved of a chosen lap of another session."""
    return dict(path=guest.path, kind=guest.kind, piece=guest.piece, car=guest.car, lap=guest.lap, t0=round(guest.t0, 3))


def again(race, kept):
    """The Guest of what keep() gave: the same car and piece, and the lap that begins at the same moment."""
    found = open_file(race, kept['path'])
    if found.why:
        raise Refused(found.why)
    for g in found.laps:
        if (g.piece, g.car) == (kept['piece'], kept['car']) and abs(g.t0 - kept['t0']) < .01:
            return g
    raise Refused('this lap is not in the file any more')


# ---- the replay a telemetry file was driven in ------------------------------------------------------------------------

def own_replay(guest, stop=lambda: False):
    """The replay of the session this lap was driven in, or None. Tried are the replays saved after the file was begun whose own time touches the
    file's, the nearest first; telfiles.find decides, by where the car was. rF2 saves a replay when the session ends, so its date less its length is about
    when it began. A replay that was copied without its date is not found. One whose header names a track that this file was not driven on is not read (a
    race of 24 hours has 2.5 GB and touches every file of that day); one whose track has no map here is tried last. stop(): True ends it before the next replay, with None. It depends on the file only, not on the lap."""
    if guest.kind == 'replay':
        return guest.path if os.path.isfile(guest.path) else None
    try:
        src = telfiles.source(guest.path)
        began, ended = src.began(), os.path.getmtime(guest.path)
        s = next(iter(telfiles.index({guest.path: _stat(guest.path)}).values()))
    except (OSError,) + BAD:
        return None
    if not began or 'error' in s:
        return None
    todo, other = [], {}                                # other: (track, folder) -> 0 the file's track, 1 not known, 2 another one
    for r in sorted((r for r in replayfiles.listing(replayfiles.folder()) if r['when'] >= began), key=lambda r: r['when']):
        if stop():
            return None
        try:
            i = replayfiles.info(r['path'])
            if r['when'] - i['length'] > ended + 60:
                continue
            h = replayfiles.header(r['path'])
            k = i['track'], (h['trackdir'], h['trackver'])
            if k not in other:
                line = _path_of(dict(tmap=_installed(r['path'], *k)))
                other[k] = 1 if not line else 2 if _sketch(line, s) else 0
            if other[k] < 2:
                todo.append((other[k], r['path']))
        except (OSError,) + BAD:
            continue
    for _, path in sorted(todo, key=lambda x: x[0]):
        if stop():
            return None
        try:
            if telfiles.find(raceread.read(path), None, folders=[], extra=[guest.path]):
                return path
        except (OSError,) + BAD:
            continue
    return None


# ---- the replays Studio made ------------------------------------------------------------------------------------------

def _made_key(path):
    """The replay by its contents, so that it is known under another name too: its size and the first and last 64 kB."""
    with open(path, 'rb') as f:
        a = f.read(65536)
        size = f.seek(0, 2)
        f.seek(max(0, size - 65536))
        return '%d-%s' % (size, hashlib.sha1(a + f.read(65536)).hexdigest()[:20])


def _made_all():
    if store:
        return store.read_json(MADE, {})
    try:
        with open(MADE, encoding='utf-8') as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def made_note(path, some, pre):
    """Keeps which laps a replay written by ghostvcr.write has: it has no crossings of the line itself. some: [Lap] of the replay it was made from,
    one for each car; pre: s before the line. True when it is saved."""
    d = dict(_made_all())
    d[_made_key(path)] = [dict(x._asdict(), t0=pre, t1=pre + x.t1 - x.t0) for x in some]
    if store:
        return store.write_json(MADE, d, ensure_ascii=False, indent=1)
    os.makedirs(os.path.dirname(MADE), exist_ok=True)
    with open(MADE + '.part', 'w', encoding='utf-8') as f:
        json.dump(d, f, ensure_ascii=False, indent=1)
    os.replace(MADE + '.part', MADE)
    return True


def _made_ok(x):
    number = lambda v: isinstance(v, (int, float)) and not isinstance(v, bool) and v == v
    m = isinstance(x, dict) and x.get('model')           # not in what was kept before 31 December 2026
    if m and not (isinstance(m, (list, tuple)) and len(m) == 2 and all(isinstance(v, str) for v in m)):
        return False
    return (isinstance(x, dict) and all(k in x for k in Lap._fields if k != 'model') and isinstance(x['car'], int) and isinstance(x['lap'], int) and isinstance(x['driver'], str) and
            number(x['t0']) and number(x['t1']) and all(x[k] is None or number(x[k]) for k in ('time', 's1', 's2', 's3')))


def made_rows(path):
    """{car: rows as lapaxis.rows gives them} of a replay Studio made, or None: any other replay, or one made before this was kept."""
    if not path or not (store or os.path.isfile(MADE)):
        return None
    try:
        d = _made_all()
        got = d.get(_made_key(path)) if d else None
    except OSError:
        return None
    if not isinstance(got, list):
        return None
    return {x['car']: [dict(lap=x['lap'], t0=x['t0'], t1=x['t1'], el=x['time'] or -1, el0=-1, starts=x['start'] == 'line', ends=bool(x['done']), made=x)] for x in got if _made_ok(x)} or None


def made_cars(race):
    """The cars in a replay Studio made, into race['roster']: the one each lap was driven in, for the whole replay. The header is the one of the
    session, and its times say nothing on the new clock: a driver who took another car would get the wrong one (drivers.car_at). A note kept
    before 31 December 2026 does not say which car: then the last one of the session. The driver is left as the header has him, the first
    of the slot: rF2 only tells the name of the one on camera (drivers.find), and which name it tells in such a replay was not looked at."""
    for c, rows in (made_rows(race.get('path')) or {}).items():
        r = race['roster'].get(c)
        if r and r.get('cars'):
            cls, file = rows[0]['made'].get('model') or r['cars'][-1][1:]
            race['roster'][c] = dict(r, cars=[(0.0, cls, file)], carClass=cls, vehicle=file)
