"""Pit stops: when a car was in the pit lane, and how long it stood still.

From the pit state record (see raceread): 2 = into the pit lane, 3 = stopped
in the box, 4 = leaving the box, 0 = back on the track. rF2 does not always
have all four for a car (12 Dec 2026, Silverstone endurance: 8 of 44 stops had
no 3, and rF2's own live pit stop count missed stops the same way). So:
  stopped   the car's own speed, below 1 km/h, not the 3 and 4 records
  in, out   the 2 and 0 records; without one, the moment the car passed the
            place where the other cars had theirs
Checked against the recorder plugin's file of that race: 44 of 44
stops, the time in the pit lane at most 0.30 s off, the time stopped at most
0.41 s off (12 Dec 2026).

In: race['raw']: pit, track, drive, cross. Out: race['pits'] = (stops, lane),
worked out at the first question and kept in the race. Used by the event rules,
moments.py, offtrack.py, directing.py and the overlay. No thread is started
here; the first question comes from the loading thread.
All times: s on the replay's clock. For the numbers 1, 3, 90, 150 and 180 s,
12 m and 1 km/h in this file: reason for the value not found."""
from bisect import bisect_left
from statistics import median

import numpy as np



def _near(tr, times, spot, a, b, reach=12.0):
    """When the car was closest to the spot between a and b, or None. tr: its positions (t, x, z), times: their t,
    spot: (x, z), reach: m, further away than this it did not pass there."""
    best = None
    for p in tr[bisect_left(times, a):bisect_left(times, b)]:
        d = (p[1] - spot[0]) ** 2 + (p[2] - spot[1]) ** 2
        if best is None or d < best[0]:
            best = d, p[0]
    return best[1] if best and best[0] <= reach ** 2 else None


def _still(times, drive, a, b, put=(), over=1e9):
    """The longest time standing between a and b: [from, to], or None. times: of the rows of drive (km/h, ...).
    A twitch of under 1 s does not end it; being put in the garage does (put: see _put_back): that is another place.
    over: no new standing is begun after this, one that has begun is followed to its end."""
    runs = []
    for i in range(bisect_left(times, a), min(bisect_left(times, b), len(drive))):
        if drive[i][0] < 1.0:
            t = float(times[i])
            if t >= over and not (runs and t - runs[-1][1] < 1.0):
                break
            if runs and t - runs[-1][1] < 1.0 and not any(runs[-1][1] <= p < t for p, _ in put):
                runs[-1][1] = t
            else:
                runs.append([t, t])
    return max(runs, key=lambda r: r[1] - r[0], default=None)


def _put_back(track, drive):
    """[(from, to)]: when rF2 put the car in its garage: between two readings it is somewhere else, further than it can have
    driven, and it stands there within 2 s."""
    t, x, z = (np.asarray(track.col(k), float) for k in range(3))
    v = np.asarray(drive.col(0), float)
    out = []
    for i in np.flatnonzero(np.hypot(np.diff(x), np.diff(z)) > 30 + 2 * np.maximum(v[1:], v[:-1]) / 3.6 * np.diff(t)):      # as in lapaxis._follow
        if (v[i + 1:np.searchsorted(t, t[i + 1] + 2)] < 1.0).any():
            out.append((float(t[i]), float(t[i + 1])))
    return out


def _find(race):
    """(stops, lane) of all cars, as stops() and lane() give them."""
    raw = race['raw']
    import raceread                # here: it imports this file
    green = raceread.green(raw)
    flag = raceread.finish(race)[0]            # the winner's finish; the end of the recording when nobody finished in it
    # a piece of a split replay begins with the pit states of that moment (raceread._before): true, but such a car is
    # somewhere in the lane, not where one enters it
    old = raw.get('before') or dict(t=None, pit={})
    by = {}
    for t, c, v, _ in sorted(raw['pit']):
        by.setdefault(c, []).append((t, v))
    by = {c: rec for c, rec in by.items() if raw['track'].get(c)}
    T = {c: raw['track'][c].col(0) for c in by}
    ends, visits = {2: [], 0: []}, {}
    # visits: {car: [the records of one visit to the pit lane: {state: time, 'until': when it was over}]}
    # ends: where the cars were at their 2 and 0 records; spot, further down: the middle of those places
    for c, rec in by.items():
        cur, last = None, None
        for t, v in rec:
            if v in (2, 3, 4):
                # a new visit: also when a record comes a second time, or anything after a 4 (its 0 is missing then)
                if cur is None or v == 2 or v in cur or 4 in cur:
                    cur = dict(until=None)
                    if visits.get(c) and visits[c][-1]['until'] is None:
                        visits[c][-1]['until'] = t          # the next visit: the last one is over
                    visits.setdefault(c, []).append(cur)
                cur[v] = t
            elif cur is not None:
                cur['until'] = t
                if v == 0:
                    cur[0] = t
                cur = None
            if (v == 2 and not (t == old['t'] and old['pit'].get(c) == 2)) or v == 0 and last in (2, 3, 4):
                p = raw['track'][c][min(len(T[c]) - 1, bisect_left(T[c], t))]
                ends[v].append((p[1], p[2]))
            last = v
    # In practice and qualifying rF2 writes a 4 as it puts a car in its garage (0 to 3 s before it is there): the visit begins
    # then. Sometimes it writes nothing at all: such a visit is put in between here, if the car came out again. Not in a race:
    # there cars are also put on the grid that way, and most that are put in the garage are out.
    put = {c: _put_back(raw['track'][c], raw['drive'][c]) for c in by}
    begins = lambda x, p: 4 in x and not {2, 3} & set(x) and x[4] - 1.5 <= p[0] <= x[4] + 4
    for c, rec in by.items():
        vs = visits.setdefault(c, [])
        for p in () if raceread.is_race(race) else put[c]:      # not by the green light: a piece of a split race has none either
            if any(begins(x, p) for x in vs) or next((v for t, v in reversed(rec) if t <= p[0]), None) in (2, 3):
                continue                       # that visit is there already, or it drove into the pit lane and this is still that one
            s = _still(T[c], raw['drive'][c], p[1], p[1] + 180, put[c])
            if not s or s[1] - s[0] < 1.0 or not (np.asarray(raw['drive'][c].col(0), float)[np.searchsorted(T[c], s[1]):] > 20).any():
                continue                       # it did not drive again: out of the race, no stop
            n = sum(min(x[k] for k in (2, 3, 4, 'put') if k in x) < p[1] for x in vs)
            new = dict(put=p[1], until=min(x[k] for k in (2, 3, 4, 'put') if k in x) if (x := (vs[n:] or [None])[0]) else None)
            new[0] = next((t for t, v in rec if v == 0 and p[1] < t < (new['until'] or 1e9)), None)
            if new[0] is None:
                del new[0]
            else:
                new['until'] = new[0]
            if n and (vs[n - 1]['until'] or 1e9) > p[0]:      # the visit before was over by then, and a 0 that comes later is not its own
                vs[n - 1]['until'] = p[0]
                vs[n - 1].pop(0, None)
            vs.insert(n, new)
    spot = {k: (median(p[0] for p in v), median(p[1] for p in v)) for k, v in ends.items() if v}
    stops, lane = {}, {}
    for c, vs in visits.items():
        tr, tt, dr = raw['track'][c], T[c], raw['drive'][c]
        # over: this car's own finish
        over = min((x[0] for x in raw['cross'].get(c, ()) if x[2] == 0 and x[0] >= flag), default=1e9)
        gone, was, told = 0.0, None, None      # the visit before: its 0 record, or without one the end of its standing; that standing; its stop
        for x in vs:
            a, rec = x.get(2), [x[k] for k in (2, 3, 4, 'put') if k in x]
            back = x.get('put') or next((p[1] for p in put[c] if begins(x, p)), None)      # put in its garage, not driven in
            # a, b: into and out of the pit lane by their own records. A 0 that comes over 180 s after the last other
            # record is not this visit's
            first, last, until = min(rec), max(rec), x['until'] or 1e9
            b = x.get(0) if x.get(0, 1e9) < last + 180 else None
            # the standing: from just before the first record; with only a 4 the stop lies before it, so 150 s back
            # (never into the visit before: that standing is told there. rF2 can write a second 4 after the 0; nor to before
            # a 0 without a visit: then it came out of the garage in which the recording found it). Put in its garage: from then on
            gone = max([gone] + [t for t, v in by[c] if v == 0 and t < first])
            # until it stands no more: the 0 can come while it still stands there
            s = _still(tt, dr, back, last + 180, put[c], until) if back else _still(tt, dr, first - 1 if a else max(gone, first - (150 if 3 not in x else 3)), min(until, last + 180))
            if s and s[1] - s[0] < 1.0:
                s = None
            if back and s and b is not None and b < s[1]:
                b = None
            on = s and was and s[0] - was[1] < 1.0     # it stood on while the next visit began (a 0 is missing): one stop
            gone, was = x.get(0) or (s[1] if s else gone), s
            # a missing end: when the car passed the place where the others had that record. est tells which ones
            est = []
            if back:
                est.append('in')                       # it did not drive in
            elif a is None and 2 in spot:
                a = _near(tr, tt, spot[2], (s[0] if s else first) - 90, s[0] if s else first)
                est.append('in')
            parked = s and s[1] > tt[-1] - 1            # still there when the replay ends
            if b is None and 0 in spot and not parked:
                b = _near(tr, tt, spot[0], s[1] if s else last, min(until, (s[1] if s else last) + 90))
                est.append('out')
            lane.setdefault(c, []).append((a if a is not None else first, b if b is not None else s[1] if s and 'put' in x else until))
            if on and told:
                p, go = told, None if parked else s[1]
                p.update(go=go, out=b, rec3=p['rec3'] or x.get(3), est=[k for k in p['est'] if k == 'in'] + [k for k in est if k == 'out'],
                         lane=b - p['t_in'] if p['t_in'] is not None and b is not None else None, stopped=go and go - p['box'])
                continue
            told = None
            if s and green < first < over:
                told = dict(t_in=a, box=s[0], go=None if parked else s[1], out=b, rec3=x.get(3), est=est,
                            lane=b - a if a is not None and b is not None else None, stopped=None if parked else s[1] - s[0])
                stops.setdefault(c, []).append(told)
    return stops, lane


def _both(race):
    if 'pits' not in race:
        race['pits'] = _find(race)
        for t, c, w, on, _ in race['raw'].get('wing', ()):        # the part is back during a stop: a new one
            for s in race['pits'][0].get(c, ()) if not on else ():
                if (s['t_in'] or s['box']) <= t <= (s['out'] or s['go'] or t) + 1:
                    s.setdefault('wing', []).append('new %s wing' % ('front' if w == 4 else 'rear'))
    return race['pits']


def stops(race):
    """{car: [dict(t_in, box, go, out, lane, stopped, rec3, est)]} of the race
    itself: not before the green, not after the car's own finish. What cannot
    be told is None. est = ends that had no record of their own.
    t_in, out: into and out of the pit lane; box, go: it stands still from, to;
    lane, stopped: how long, in s; rec3: the time of rF2's "stopped" record;
    wing: ['new front wing'], only when one was put on. A drive-through is no
    stop: it is only in lane()."""
    return _both(race)[0]


def lane(race):
    """{car: [(from, to)]} in the pit lane, drive-throughs too, also before the green and after the finish.
    to = 1e9 when no end was found and no later visit began."""
    return _both(race)[1]


def in_lane(race, car, t):
    """Is the car in the pit lane at t? Only from rF2's record on: on the road that leads to the pit lane it is not yet."""
    return any(a <= t < b for a, b in lane(race).get(car, ()))


def text(s, short=False):
    """'24.0 s stopped, 45.9 s in the pit lane'."""
    out = []
    if s['stopped'] is not None:
        out.append(('stop %.1f s' if short else '%.1f s stopped') % s['stopped'])
    if s['lane'] is not None:
        out.append(('lane %.1f s' if short else '%.1f s in the pit lane') % s['lane'])
    return ', '.join(out + [x.replace('new ', '') if short else x for x in s.get('wing', [])])
