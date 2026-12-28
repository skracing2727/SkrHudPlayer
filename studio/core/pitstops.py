"""Pit stops: when a car was in the pit lane, and how long it stood still.

From the pit state record (see raceread): 2 = into the pit lane, 3 = stopped
in the box, 4 = leaving the box, 0 = back on the track. rF2 does not always
have all four for a car (12 Dec 2026, Silverstone endurance: 8 of 44 stops had
no 3, and rF2's own live pit stop count missed stops the same way). So:
  stopped   the car's own speed, below 1 km/h, not the 3 and 4 records
  in, out   the 2 and 0 records; without one, the moment the car passed the
            place where the other cars had theirs
Checked against the recorder plugin's file of that race, see STATUS."""
from bisect import bisect_left
from statistics import median


def _near(tr, times, spot, a, b, reach=12.0):
    """When the car was closest to the spot between a and b, or None."""
    best = None
    for p in tr[bisect_left(times, a):bisect_left(times, b)]:
        d = (p[1] - spot[0]) ** 2 + (p[2] - spot[1]) ** 2
        if best is None or d < best[0]:
            best = d, p[0]
    return best[1] if best and best[0] <= reach ** 2 else None


def _still(times, drive, a, b):
    """The longest time standing between a and b: [from, to], or None."""
    runs = []
    for i in range(bisect_left(times, a), min(bisect_left(times, b), len(drive))):
        if drive[i][0] < 1.0:
            t = float(times[i])
            if runs and t - runs[-1][1] < 1.0:
                runs[-1][1] = t
            else:
                runs.append([t, t])
    return max(runs, key=lambda r: r[1] - r[0], default=None)


def _find(race):
    raw = race['raw']
    import raceread                # here: it imports this file
    green = raceread.green(raw)
    fin = [(x[1], -x[0]) for rows in raw['cross'].values() for x in rows if x[2] == 0 and x[0] > green]
    flag = -max(fin)[1] if fin else race['length']
    by = {}
    for t, c, v, _ in sorted(raw['pit']):
        by.setdefault(c, []).append((t, v))
    by = {c: rec for c, rec in by.items() if raw['track'].get(c)}
    T = {c: raw['track'][c].col(0) for c in by}
    ends, visits = {2: [], 0: []}, {}
    for c, rec in by.items():
        cur, last = None, None
        for t, v in rec:
            if v in (2, 3, 4):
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
            if v == 2 or v == 0 and last in (2, 3, 4):
                p = raw['track'][c][min(len(T[c]) - 1, bisect_left(T[c], t))]
                ends[v].append((p[1], p[2]))
            last = v
    spot = {k: (median(p[0] for p in v), median(p[1] for p in v)) for k, v in ends.items() if v}
    stops, lane = {}, {}
    for c, vs in visits.items():
        tr, tt, dr = raw['track'][c], T[c], raw['drive'][c]
        over = min((x[0] for x in raw['cross'].get(c, ()) if x[2] == 0 and x[0] >= flag), default=1e9)
        for x in vs:
            a, rec = x.get(2), [x[k] for k in (2, 3, 4) if k in x]
            first, last, until = min(rec), max(rec), x['until'] or 1e9
            b = x.get(0) if x.get(0, 1e9) < last + 180 else None
            s = _still(tt, dr, first - (1 if a else 150 if 3 not in x else 3), min(until, last + 180))
            if s and s[1] - s[0] < 1.0:
                s = None
            est = []
            if a is None and 2 in spot:
                a = _near(tr, tt, spot[2], (s[0] if s else first) - 90, s[0] if s else first)
                est.append('in')
            parked = s and s[1] > tt[-1] - 1            # still there when the replay ends
            if b is None and 0 in spot and not parked:
                b = _near(tr, tt, spot[0], s[1] if s else last, min(until, (s[1] if s else last) + 90))
                est.append('out')
            lane.setdefault(c, []).append((a if a is not None else first, b if b is not None else until))
            if s and green < first < over:
                stops.setdefault(c, []).append(dict(
                    t_in=a, box=s[0], go=None if parked else s[1], out=b, rec3=x.get(3), est=est,
                    lane=b - a if a is not None and b is not None else None, stopped=None if parked else s[1] - s[0]))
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
    be told is None. est = ends that had no record of their own."""
    return _both(race)[0]


def lane(race):
    """{car: [(from, to)]} in the pit lane, drive-throughs too."""
    return _both(race)[1]


def in_lane(race, car, t):
    return any(a <= t < b for a, b in lane(race).get(car, ()))


def text(s, short=False):
    """'24.0 s stopped, 45.9 s in the pit lane'."""
    out = []
    if s['stopped'] is not None:
        out.append(('stop %.1f s' if short else '%.1f s stopped') % s['stopped'])
    if s['lane'] is not None:
        out.append(('lane %.1f s' if short else '%.1f s in the pit lane') % s['lane'])
    return ', '.join(out + [x.replace('new ', '') if short else x for x in s.get('wing', [])])
