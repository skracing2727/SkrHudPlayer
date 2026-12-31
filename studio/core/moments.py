"""Moments worked out from where the cars are on the track: which passes are
real, who a car comes out of the pits next to, who gained through the stops,
and spins.

Raw data: the cars' positions and headings in the replay (about 10 a second)
and the middle line of the track from its own AIW file. A car's way = metres
driven round the lap since the start, from the nearest point of that line.

Why (14 Dec 2026, Oschersleben): rF2's own running order is wrong for some
seconds after a pit stop: the car behind crosses the finish line and is put in
front, until the one that stopped reaches the next line. 10 "passes" of cars
that were 8 to 18 s apart all the time.

In:  the dictionary race after racecache.load(): the records,
     the track map, the cars, the results file.
Out: order() puts the running order in race['raw'] right, called once by
     racecache.load(). add() and once_out() work on the list of events, called
     by the event rules (eventrules/Standard.py).
Both run in the loading thread. way(), rivals() and around() are asked later
too, by the script and telemetry parts. What was worked out is kept in the race itself (_way,
_rejoins, _towed, _retired, drops, back): other numbers in the event rules
work only once the race is opened again.

Short names: t = s on the replay's clock; c, d = slot numbers of cars; w = the
Way of the race; "way" of a car = its metres since the start, laps included; a
lead (in m or s) above 0 = the first car named is in front.

Rows that are used by position, field by field (times in s, cars as slots):
  race['raw']['alongside']  (a0, a1, front, back, n, passed_, x): from, to; in front at the end; the other car; how
                            often rF2's order changed meanwhile; was it a pass; when that order put `front` in
                            front for the last time (the moment of the pass event)
  spells[{c, d}]            [a0, a1, f0, f1, n, went]: from, to; clear in front before, and after; n as above;
                            went = {car: when rF2's order last put it in front}. _put_right makes the rows above from it
  flips, race['order_fixed']  (a, b, c, d): from a to b car c has to stand behind car d
  open_                     {(c, d): t}: rF2 put c in front of d at t, wrongly, and has not taken it back yet
  deeds[car]                (t, a, b, d): moment of a pass or a time side by side; from, to; the other car
  spans                     [a, b, d, t]: the same four in another order, cut so that they do not overlap
  rows of rivals()          [a, b, d]: from, to, the rival
  near of rejoins()         (s, d, laps): s after (below 0: before) the car that rejoins; that car; laps it is ahead
The pass in the made-up race of the tests (slot 7 passes slot 5, level at 50 s) gives the alongside row
(48.8, 51.4, 7, 5, 1, True, 52.0) and the flip (48.8, 52.0, 7, 5): until rF2's record at 52 slot 7 stays behind."""
import math
import os
from concurrent.futures import ThreadPoolExecutor

import numpy as np

import pitstops
import raceread

# The event rules can set all of these (SETTINGS in eventrules/Standard.py). Where no source is given, here and at the
# numbers inside the functions: reason for the value not found.
LOOK = (20.0, 12.0)        # s before and after a change in rF2's order in which the car must really get in front
NEAR = 3.0                # s: a close rejoin (user, 14 Dec 2026)
ROUND, SLIDE = 90.0, 45.0 # degrees between the nose and the way the car goes: a spin; a big slide that was caught
MOVING = 20.0             # km/h at that moment: a car that turns round or backs up is slower
JOIN = 4.0                # s: one spin, although the angle comes back in between
CLEAR = 1.2 * 4.6         # m between the middles of two cars along the track: closer = alongside. TinyPedal's radar
                          # (vehicle_length 4.6, overlap within 1.2 lengths). A pass is real only when the car in front
                          # was clear before and the other one is clear after (user, 21 Dec 2026)
TOW = 30.0, 150.0, 5.0      # m, m/s, s: a car that is put this far away this fast, and then stands this long, was towed to
                          # its garage (28 Dec 2026). A car that jumps because its connection is bad drives on at once
FIGHT, APART = 1.0, 1.5    # s: a battle begins within the first (as directing.battles and the filming style), and is over beyond the second
STAY = 3.0                # s: so long another car must be the nearer one, or the rival too far away, before it changes: no flicker in a train of cars
ROUND_IT = 5.0, 3.0, 2.0  # s before and after a pass or a time side by side in which the other car of it is the rival; and the least between two changes for that
SPELL = 300.0             # s looked at either side for the end of a time alongside


class Way:
    """way(car): (times, metres since the start), two arrays of the same length. None for a car with impossible positions.
    The metres are measured along the middle line of the road in the track's AIW file. Its first point is 0: that need not be
    the finish line (30 of 35 maps, 30 Dec 2026: 8 to 1030 m away from it), so compare cars with each other, and use the
    track map for a distance along the lap.
    Straight-line distance is no good for this: at Oschersleben two cars were 65 m apart across the infield and 13 s apart
    on the lap.
    loop: the points (x, z); seg: from each to the next; size: how long that is; at: metres before each; len: a whole lap."""

    def __init__(self, race):
        self.race, self.raw = race, race['raw']
        loop = np.array([x[:2] for x in race['tmap']['road']['loop']], float)
        seg = np.roll(loop, -1, 0) - loop
        size = np.hypot(seg[:, 0], seg[:, 1])
        self.loop, self.seg, self.size = loop, seg, np.maximum(size, 1e-6)
        self.at = np.r_[0, np.cumsum(size)[:-1]]
        self.len = float(size.sum())
        cars = [c for c in self.raw['track'] if c in race['roster']]
        with ThreadPoolExecutor(min(8, os.cpu_count() or 1)) as pool:
            self.got = dict(zip(cars, pool.map(self._of, cars)))

    def __call__(self, car):
        if car not in self.got:
            self.got[car] = self._of(car)
        return self.got[car]

    def _of(self, car):
        """The way of one car from its positions: the nearest place on the line for each, then added up over the laps."""
        tr = self.raw['track'].get(car)
        if tr is None or len(tr) < 50:
            return None
        t, x, z = (np.asarray(tr.col(k), float) for k in (0, 1, 2))
        n, s, out = len(self.loop), np.empty(len(t)), np.empty(len(t))
        # s: metres along the lap; out: metres from the line. In pieces of 4000 positions, for the memory:
        # the nearest of every 4th point first, then exactly among the 11 pieces of the line around that one
        few = self.loop[::4].astype(np.float32)
        for a in range(0, len(t), 4000):
            q = np.stack([x[a:a + 4000], z[a:a + 4000]], 1)
            f = q.astype(np.float32)
            i = 4 * ((f[:, None, 0] - few[None, :, 0]) ** 2 + (f[:, None, 1] - few[None, :, 1]) ** 2).argmin(1)
            near = (i[:, None] + np.arange(-5, 6)) % n
            k = np.clip(((q[:, None] - self.loop[near]) * self.seg[near]).sum(2) / self.size[near] ** 2, 0, 1)
            d = ((q[:, None] - self.loop[near] - self.seg[near] * k[..., None]) ** 2).sum(2)
            b = d.argmin(1)
            r = np.arange(len(q))
            s[a:a + 4000] = self.at[near[r, b]] + k[r, b] * self.size[near[r, b]]
            out[a:a + 4000] = np.sqrt(d[r, b])
        if (out <= 60).mean() < .1:                   # not on this track at all (the median was wrong for a car parked
                                                      # off the line after it retired: seen in EchoPark R1 1)
            return None
        # from one position to the next at most half a lap, forward or back: so a step over the end of the line is no lap lost
        step = np.diff(s)
        step -= self.len * np.round(step / self.len)
        w = np.r_[0, np.cumsum(step)] + s[0]
        # laps are counted from the start: at the green every car stands before the line or just past it
        i = min(len(t) - 1, int(t.searchsorted(raceread.green(self.raw))))
        return t, w - self.len * round(w[i] / self.len)

    def where(self, car, t):
        """The car's metres since the start at t, or None when it has no positions there (1 s of grace)."""
        w = self(car)
        return None if w is None or t < w[0][0] - 1 or t > w[0][-1] + 1 else float(np.interp(t, *w))

    def when(self, car, way, t, span=60.0):
        """The moment nearest to t, within span s, at which the car comes by this point, or None."""
        w = self(car)
        if w is None:
            return None
        i, j = w[0].searchsorted((t - span, t + span))
        d = w[1][i:j] - way
        k = np.flatnonzero((d[:-1] < 0) & (d[1:] >= 0))
        if not len(k):
            return None
        at = [w[0][i + x] + (w[0][i + x + 1] - w[0][i + x]) * -d[x] / max(d[x + 1] - d[x], 1e-9) for x in k]
        return float(min(at, key=lambda v: abs(v - t)))

    def lead(self, a, b, t0, t1):
        """Metres car a is in front of car b from t0 to t1, five times a second (whole laps count)."""
        p, q = self(a), self(b)
        if p is None or q is None:
            return None
        t = np.arange(max(t0, p[0][0], q[0][0]), min(t1, p[0][-1], q[0][-1]), .2)
        return np.interp(t, *p) - np.interp(t, *q) if len(t) else None


def way(race):
    """The Way of a race, or None without a track map."""
    if '_way' not in race:
        m = race.get('tmap')
        race['_way'] = Way(race) if m and m.get('road') and len(m['road']['loop']) > 20 else None
    return race['_way']


def passed(race, a, b, t):
    """Did car a really get in front of car b on the track round t? None = cannot be told.
    It asks only for level or behind first and in front later. That the car must be CLEAR in front is seen to by
    alongside() and _put_right(). The callers act on False only, so a pass that cannot be told stays in the list."""
    w = way(race)
    d = w.lead(a, b, t - LOOK[0], t + LOOK[1]) if w else None
    # True: at some moment b was level or in front, and later a was in front
    if d is None or len(d) < 10:
        return None
    d = d - w.len * np.round(np.median(d) / w.len)      # only the two on the road: a lap counted wrong does not matter
    return bool((d[:-1] <= 0).any() and (d > 0)[np.flatnonzero(d <= 0)[0]:].any()) if (d <= 0).any() else False


def alongside(race, a, b, t):
    """The time two cars were alongside round a change of order at t: (from, to, before, after, last), before/after =
    +1 if a was clear in front then, -1 if b was; last = when their middles crossed for the last time in it.
    None = cannot be told."""
    w = way(race)
    d = w.lead(a, b, t - SPELL, t + SPELL) if w else None
    # d: metres a is in front, five times a second (as Way.lead); i: the sample at t
    if d is None or len(d) < 10:
        return None
    t0 = max(t - SPELL, w(a)[0][0], w(b)[0][0])
    i = min(len(d) - 1, max(0, int(round((t - t0) / .2))))
    d = d - w.len * np.round(d[i] / w.len)              # only the two on the road: a lap counted wrong does not matter
    lo, hi = max(0, i - int(LOOK[0] / .2)), min(len(d) - 1, i + int(LOOK[1] / .2))
    k = np.flatnonzero(np.sign(d[lo:hi]) != np.sign(d[lo + 1:hi + 1])) + lo
    if not len(k):
        return None
    k = int(k[np.abs(k - i).argmin()])                 # where the middles cross, nearest the change of order
    # from there out to both sides, to the first sample at which one of them is clear
    far = np.flatnonzero(np.abs(d) > CLEAR)
    s0, s1 = far[far < k], far[far > k]
    if not len(s1):
        return None                                    # alongside longer than looked at
    s1 = int(s1[0])
    cut, first = (race['raw'].get('before') or {}).get('t'), next((o for _, o in race['raw']['order']), [])
    if len(s0):
        s0 = int(s0[-1])
        before = int(np.sign(d[s0]))
    elif cut is not None and t0 - cut < 1 and a in first and b in first:
        # side by side already where a piece of a split replay begins: in front before is what rF2's order at the cut says
        s0, before = -1, 1 if first.index(a) < first.index(b) else -1
    else:
        return None
    i0 = max(s0, 0)
    x = np.flatnonzero(np.sign(d[i0:s1]) != np.sign(d[i0 + 1:s1 + 1]))
    last = t0 + (i0 + int(x[-1]) + 1) * .2 if len(x) else t0 + k * .2
    return t0 + (s0 + 1) * .2, t0 + s1 * .2, before, int(np.sign(d[s1])), last


def side_by_side(race, out, name):
    """Times two cars were alongside and came out in the same order: one 'side by side' event each. A pass that came
    out of a time alongside gets how long they were alongside. From race['raw']['alongside'], see the top of the file."""
    for a0, a1, front, back, n, passed_, x in race['raw'].get('alongside', ()):
        if passed_:
            # the pass event of these two at that moment. It can be gone: a pass of a car that is out of the race
            e = min((e for e in out if e['kind'] == 'pass' and e['car'] == front and e.get('other') == back and abs(e['t'] - x) < 5),
                    key=lambda e: abs(e['t'] - x), default=None)
            if e is not None:
                e['alongside'] = round(a1 - a0, 1)
                e['raw'] += '; alongside %.1f s before (%d change%s in rF2\'s order)' % (a1 - a0, n, '' if n == 1 else 's')
            continue
        out.append(dict(t=a0, end=a1, kind='side by side', car=front, other=back, alongside=round(a1 - a0, 1), dur=round(a1 - a0 + 3, 1),
                        text='%s and %s side by side for %.1f s, %s stays in front' % (name(back, a0), name(front, a0), a1 - a0, name(front, a0)),
                        raw='middles within %.2f m along the track; %d change%s in rF2\'s running order' % (CLEAR, n, '' if n == 1 else 's'),
                        proven=True))
    return out


def rejoins(race):
    """Every return to the track after a stop: [dict(t, car, stop, near)]. near: [(seconds, car, laps)]
    of the cars that come by the same place within 30 s: below 0 = it was there before (in front), and how many laps
    that car is ahead (above 0) or down."""
    if '_rejoins' in race:                             # worked out once per race: asked again for every report
        return race['_rejoins']
    w, out = way(race), []
    if not w:
        return out
    _, end = raceread.finish(race)
    for c, lst in pitstops.stops(race).items():
        # each stop: where the car is as it is back on the track, and when every other car comes by that same place
        for s in lst:
            t = s['out']
            me = w.where(c, t) if t is not None and t < end.get(c, race['length']) else None
            if me is None:
                continue
            near = []
            for d in race['raw']['track']:
                if d == c or d not in race['roster'] or race['roster'][d].get('safetyCar') or t > end.get(d, race['length']) or pitstops.in_lane(race, d, t):
                    continue
                v = w.where(d, t)
                if v is None:
                    continue
                laps = round((v - me) / w.len)
                at = w.when(d, me + laps * w.len, t, 30.0)
                if at is not None and not pitstops.in_lane(race, d, at):
                    near.append((at - t, d, laps))
            out.append(dict(t=t, car=c, stop=s, near=sorted(near)))
    race['_rejoins'] = out
    return out


def rivals(race, events=()):
    """{car: [[from, to, the car it is battling], ...]} of a race, for the comparison in the telemetry graphs.

    A battle: the car right in front or right behind, on the same lap and of the same class (if the results file
    says it), not further than FIGHT s away. s = metres between them round the lap / the speed of the faster one, as TinyPedal's relative_time_gap.
    Where Studio found a pass or a time side by side the other car of that is the rival (ROUND_IT). No cars in the pit lane, out of the race, or past the flag.

    Example: A runs 0.8 s behind B, so B is its rival. At 100 s C comes to 0.5 s behind A and stays there: at 103 s (STAY)
    the row of B ends and one of C begins. Had C fallen back at 102 s, nothing would have changed. Later C is more than
    1.5 s away (APART) from 110 s on: at 113 s the row ends, and A has no rival until a car is within 1 s (FIGHT) again."""
    out, w = {}, way(race) if race.get('session') in (None, 'Race') else None
    # used by teltrace.py. Four times a second; a class at a time, as a table: cars down, moments across
    if not w:
        return out
    raw, ros, dt = race['raw'], race['roster'], .25
    start, (_, end) = raceread.green(raw), raceread.finish(race)
    T = np.arange(start, race['length'], dt)
    lane, gone, tow, classes = pitstops.lane(race), retired(race), towed(race), {}
    # the class it raced in is only in rF2's results file: carClass is the model of the car (a Ferrari and a Porsche of one class differ)
    known = {c: x['group'] for c, x in (race.get('results') or {}).items() if x.get('group')}
    model = {ros[c].get('carClass', ''): g for c, g in known.items() if c in ros}                 # a car that is not in that file: as another of its model,
    only = next(iter(known.values()), '') if len(set(known.values())) < 2 else ''                 # or the one class there is
    for c in raw['track']:
        if c in ros and not ros[c].get('safetyCar') and w(c) is not None and raw['drive'].get(c) is not None and len(raw['drive'][c]) == len(raw['track'][c]):
            classes.setdefault(known.get(c) or model.get(ros[c].get('carClass', ''), only), []).append(c)
    # deeds: the passes and the times side by side of each car
    deeds = {}
    for e in sorted((e for e in events if e['kind'] in ('pass', 'side by side') and e.get('other') is not None and e['t'] >= start), key=lambda e: e['t']):
        for x, y in ((e['car'], e['other']), (e['other'], e['car'])):
            deeds.setdefault(x, []).append((e['t'], e['t'] - ROUND_IT[0], max(e['t'], e.get('end') or 0) + ROUND_IT[1], y))
    for cars in classes.values():
        n = len(cars)
        # W: way of each car at each moment, nan while it does not race; V: its speed in m/s
        W, V = np.full((n, len(T)), np.nan, np.float32), np.zeros((n, len(T)), np.float32)
        for i, c in enumerate(cars):
            t, m = w(c)
            W[i] = np.interp(T, t, m, np.nan, np.nan)
            V[i] = np.interp(T, t, np.asarray(raw['drive'][c].col(0), float)) / 3.6
            W[i, T >= min(end.get(c, race['length']), gone.get(c, 1e18))] = np.nan
            for a, b in list(lane.get(c, ())) + list(tow.get(c, ())):
                W[i, (T >= a) & (T < b)] = np.nan
        gap = lambda i, j, k: abs(float(W[i, k] - W[j, k])) / max(float(V[i, k]), float(V[j, k]), 1.0)      # nan: one of them is not racing now
        # order: the cars at each moment from the front to the back; place: where each car is in that
        order = np.argsort(-np.nan_to_num(W, nan=-1e9), axis=0)
        place = np.argsort(order, axis=0)
        for i, c in enumerate(cars):
            # the nearer of the car in front and the one behind at each moment: near in s, who = its row
            near, who = np.full(len(T), np.inf), np.full(len(T), -1)
            for d in (-1, 1):
                p = place[i] + d
                ok = (p >= 0) & (p < n)
                j = order[np.clip(p, 0, n - 1), np.arange(len(T))]
                g = np.abs(W[i] - W[j, np.arange(len(T))]) / np.maximum(np.maximum(V[i], V[j, np.arange(len(T))]), 1)
                ok &= g < near                         # nan is not
                near[ok], who[ok] = g[ok], j[ok]
            # now: the rival; far: since when it is too far away; other, since: another car that is nearer, and since when
            rows, now, far, other, since = [], None, None, None, None
            busy = np.flatnonzero(near <= FIGHT)
            k = int(busy[0]) if len(busy) else len(T)
            while k < len(T):
                if now is None:                        # to where one begins
                    x = np.searchsorted(busy, k)
                    if x == len(busy):
                        break
                    k = int(busy[x])
                    now, far, other = int(who[k]), None, None
                    rows.append([float(T[k]), None, cars[now]])
                    k += 1
                    continue
                g = gap(i, now, k)
                far = (k if far is None else far) if g > APART else None
                if near[k] <= FIGHT and who[k] != now:
                    if other != who[k]:
                        other, since = who[k], k
                else:
                    other = None
                if other is not None and (g != g or (k - since) * dt >= STAY):
                    rows[-1][1] = float(T[k])
                    now, far, other = int(other), None, None
                    rows.append([float(T[k]), None, cars[now]])
                elif g != g or far is not None and (k - far) * dt >= STAY:
                    rows[-1][1] = float(T[k])
                    now = None
                    continue
                k += 1
            if rows and rows[-1][1] is None:
                rows[-1][1] = float(T[-1])
            rows = _with_events(rows, [e for e in deeds.get(c, ()) if e[3] in cars], start)
            if rows:
                out[c] = rows
    return out


def _with_events(rows, deeds, start):
    """The rows of one car with the passes and times side by side in them: in a train of cars the nearest one is not always
    the one it is fighting. deeds: by moment; fields of deeds and spans: top of the file.
    Two that overlap are cut halfway between their moments: a pass on B at 100 s (95 to 103) and one on C at 104 s (99 to
    107) give B until 102 s and C from there. In the end a row under 0.5 s that is left between two others goes to the one before it."""
    spans = []
    for t, a, b, d in deeds:
        a = max(a, start)
        if spans and a < spans[-1][1]:                 # two at once: from halfway between them
            if spans[-1][2] == d:
                spans[-1][1], spans[-1][3] = max(b, spans[-1][1]), t
                continue
            a = max(a, (t + spans[-1][3]) / 2, spans[-1][0] + ROUND_IT[2])
            if a >= b:
                continue
            spans[-1][1] = min(spans[-1][1], a)
        spans.append([a, b, d, t])
    out = [[a, b, d] for a, b, d, _ in spans]
    for a, b, d in rows:                               # what is left of the others
        for x, y, *_ in spans:
            if y <= a or x >= b:
                continue
            if x > a:
                out.append([a, x, d])
            a = max(a, y)
        if b > a:
            out.append([a, b, d])
    out.sort()
    n = 1
    while n < len(out):                                # one and the same car: one row
        if out[n][2] == out[n - 1][2] and out[n][0] - out[n - 1][1] < .01:
            out[n - 1][1] = out.pop(n)[1]
        elif out[n][1] - out[n][0] < .5 and out[n - 1][1] == out[n][0]:      # a scrap between two others
            out[n - 1][1] = out.pop(n)[1]
        else:
            n += 1
    return [[round(a, 3), round(b, 3), d] for a, b, d in out]


def swaps(race, group, near=30.0, laps=6):
    """[(car that gained, car that lost, its stop, the other's stop, seconds behind before, seconds in front after)]:
    two cars of one class that both stopped within `laps` laps, and were the other way round on the track after it."""
    w = way(race)
    if not w:
        return []
    S = sorted(((s['t_in'] if s['t_in'] is not None else s['box'], s['out'], c, s) for c, l in pitstops.stops(race).items() for s in l if s['out'] is not None), key=lambda x: x[:3])
    flag, _ = raceread.finish(race)
    lap = np.median([x[3] for rows in race['raw']['cross'].values() for x in rows if x[2] == 0 and x[3] > 0] or [100])
    # S: every stop as (into the pit lane, back on the track, car, stop), by time
    out, of = [], {}
    for x in S:                                        # each car's own stops: only these can lie in between
        of.setdefault(x[2], []).append(x)

    def gap(c, d, t):                                  # s that c is in front of d
        v = w.where(c, t)
        at = None if v is None else w.when(d, v, t, 120.0)
        return None if at is None else at - t
    # every pair of stops: the gap 1 s before the first car went in and 1 s after the last one came out. The sign must have
    # changed, with no other stop of these two in between
    for i, (a, b, c, s) in enumerate(S):
        for a2, b2, d, s2 in S[i + 1:]:
            if a2 - a > laps * lap:
                break
            end = max(b, b2)
            if d == c or group(c) != group(d) or end > flag or any(x[3] is not s and x[3] is not s2 and a < x[0] < end for x in of[c] + of[d]):
                continue
            g, h = gap(c, d, a - 1), gap(c, d, end + 1)
            if g is None or h is None or abs(g) > near or abs(h) > near or g * h >= 0:
                continue
            out.append((c, d, s, s2, -g, h) if h > 0 else (d, c, s2, s, g, -h))
    return out


def spins(race):
    """[dict(t, end, car, angle, before, slow)]: the nose more than SLIDE degrees off the way the car goes. angle: the
    most; from ROUND on it is a spin. before: km/h just before; slow: the slowest until it points forward again."""
    r, out = race['raw'], []
    start = raceread.green(r)
    _, end = raceread.finish(race)
    for c, tr in r['track'].items():
        dr = r['drive'].get(c)
        if c not in race['roster'] or race['roster'][c].get('safetyCar') or dr is None or len(tr) < 50 or len(dr) != len(tr):
            continue
        t, x, z = (np.asarray(tr.col(k), float) for k in (0, 1, 2))
        v, yaw = np.asarray(dr.col(0), float), np.asarray(dr.col(4), float) + math.pi
        # the way it goes: from two positions before to two after. yaw + pi is the nose (raceread.drive)
        dx, dz, dt = (np.zeros(len(t)) for _ in range(3))
        for q, p in ((dx, x), (dz, z), (dt, t)):
            q[2:-2] = p[4:] - p[:-4]
        real = np.hypot(dx, dz) / np.maximum(dt, .01) * 3.6         # km/h from the positions
        # only where the positions agree with the car's own speed, and above 8 km/h: below that the direction is noise.
        # With positions more than 0.25 s apart dt is over 1 s: no spin is seen there
        ok = (dt > 0) & (dt < 1) & (real > 8) & (np.abs(real - v) < .5 * np.maximum(v, real) + 15)
        ang = np.degrees(np.abs(np.remainder(yaw - np.arctan2(dx, dz) + math.pi, 2 * math.pi) - math.pi))
        ang[~ok] = 0
        big = np.flatnonzero((ang > SLIDE) & (t > start) & (t < end.get(c, race['length'])))
        if not len(big):
            continue
        # g: the samples of one spin
        for g in np.split(big, np.flatnonzero(np.diff(t[big]) > JOIN) + 1):
            i = g[0]
            if abs(np.degrees(np.unwrap(yaw[max(0, i - 10):g[-1] + 1])[-(len(range(i, g[-1] + 1))):] - yaw[max(0, i - 10)])).max() < SLIDE / 2:
                continue                               # the nose did not turn: only the position jumped
            lo = t.searchsorted(t[i] - 1.5)
            j = t.searchsorted(t[g[-1]] + 2.0)
            # it went forward at speed until then: not a car that backs up or turns round after a stop
            if real[i] < MOVING or not ((ang[lo:i] < SLIDE / 2) & ok[lo:i] & (v[lo:i] > MOVING)).any() or pitstops.in_lane(race, c, t[i]):
                continue
            fast = g[(real[g] > 12)]                   # below that the direction of travel says little
            out.append(dict(t=float(t[i]), end=float(t[g[-1]]), car=c, angle=float(ang[fast].max() if len(fast) else ang[i]),
                            before=float(v[lo:i + 1].max()), slow=float(v[i:j].min())))
    return sorted(out, key=lambda e: e['t'])


def _alongside_flip(race, spells, c, d, t):
    """c went in front of d at t in rF2's order: the time they were alongside round it, joined with the one seen
    already. spells: see the top of the file."""
    lst = spells.setdefault(frozenset((c, d)), [])
    sp = next((x for x in lst if x[0] - .5 <= t <= x[1] + .5), None)
    if sp is None:
        s = alongside(race, c, d, t)
        if not s:
            return
        a0, a1, before, after, _ = s
        sp = next((x for x in lst if a0 <= x[1] + .5 and x[0] <= a1 + .5), None)      # the same time alongside, seen from another change
        if sp is None:
            sp = [a0, a1, c if before > 0 else d, c if after > 0 else d, 0, {}]
            lst.append(sp)
        else:
            if a0 < sp[0]:
                sp[0], sp[2] = a0, c if before > 0 else d
            if a1 > sp[1]:
                sp[1], sp[3] = a1, c if after > 0 else d
    sp[4] += 1
    sp[5][c] = t


def _stood_from(t, v, k):
    """The first sample of the standing that sample k is in. A twitch of under 1 s while it stands does not end it
    (pitstops._still)."""
    go, still = np.flatnonzero(v >= 1), np.flatnonzero(v < 1)
    first = lambda k: int(go[go < k][-1]) + 1 if (go < k).any() else 0
    i = first(k)
    while i and (still < i).any() and t[i] - t[still[still < i][-1]] < 1.0:
        i = first(int(still[still < i][-1]))
    return i


def towed(race):
    """{car: [(when it stopped, when it was back in the race)]}: cars that stopped on the track, were towed to their
    garage and drove out again. The tow is a jump
    in the car's own positions (TOW). Back in the race = rF2's record that it left the pit lane; without one, when it
    drove off."""
    if '_towed' in race:
        return race['_towed']
    # races only, as retired()
    if race.get('session') not in (None, 'Race'):
        return race.setdefault('_towed', {})
    raw, out = race['raw'], {}
    start, flag = raceread.green(raw), raceread.flag(race)[1]
    for c, x in race['roster'].items():
        tr, dr = raw['track'].get(c), raw['drive'].get(c)
        if x.get('safetyCar') or not tr or not dr or len(tr) != len(dr) or len(tr) < 50:
            continue
        t, px, pz = (np.asarray(tr.col(k), float) for k in (0, 1, 2))
        v = np.asarray(dr.col(0), float)
        d, dt = np.hypot(np.diff(px), np.diff(pz)), np.maximum(np.diff(t), .01)
        go = np.flatnonzero(v >= 1)
        for j in np.flatnonzero((d > TOW[0]) & (d / dt > TOW[1])) + 1:         # j: the first sample at the new place
            # k: the samples from then on at which it moves; i: where its standing still began, before the jump
            k = go[go >= j]
            if v[j] >= 1 or not len(k) or t[k[0]] - t[j] < TOW[2] or t[k[0]] >= flag:
                continue                               # it drives on at once, or never again before the flag
            i = _stood_from(t, v, j)
            at, off = float(t[i]), float(t[k[0]])
            if at <= start or not (v[(t > start) & (t < at)] > MOVING).any() or pitstops.in_lane(race, c, at - .5):
                continue                               # it never raced before, or it was in the pits already
            back = min((r[0] for r in raw['pit'] if r[1] == c and r[2] == 0 and off < r[0] < off + 120), default=off)
            if back >= flag or out.get(c) and at < out[c][-1][1]:
                continue
            out.setdefault(c, []).append((at, float(back)))
    race['_towed'] = out
    return out


def is_out(race, car, t):
    """Is this car out of the race at t: stopped for good, or stopped and not back yet after a tow?"""
    return retired(race).get(car, 1e18) <= t or any(a <= t < b for a, b in towed(race).get(car, ()))


def once_out(race, events):
    """The events without those of a car that is out of the race (user, 27 Dec 2026): how it is put in its garage is no
    trip off the track, nobody gains a place on it through the stops. What stays: all until it stopped, its pit stop
    when it stopped in its box, what broke as it stopped, and another car that hits it."""
    def keep(e):
        k, t, cars = e['kind'], e['t'], [c for c in (e['car'], e.get('other')) if c is not None]
        if k == 'slow down' and any(b <= t < b + 15 for _, b in towed(race).get(e['car'], ())):
            return False                              # it drives out of its garage (as SLOW 'after pits' in the event rules)
        if k in ('retired', 'rejoined', 'contact') or not any(is_out(race, c, t) for c in cars):
            return not (k == 'close rejoin' and is_out(race, e['car'], t + 1))     # out of its box and into its garage
        if k == 'driver change':
            return retired(race).get(e['car'], 1e18) > t                          # while it is repaired
        return k in ('pit stop', 'wall', 'kerb', 'wheel off', 'wing off') and not is_out(race, e['car'], t - 1)
    return [e for e in events if keep(e)]


def retired(race):
    """{car: when it stopped for good}. A stopped car is a retired car (user, 27 Dec 2026): it stands still (its own
    speed below 1 km/h, as pitstops.py) until its data ends, and never took the flag. A car that drives on after a stop
    is still racing. In a recording that ends before the race does, a car still in the pit lane at its end may be at a pit stop: not told."""
    if '_retired' in race:
        return race['_retired']
    if race.get('session') not in (None, 'Race'):      # practice, qualifying: a car that parks has lost no place
        return race.setdefault('_retired', {})
    raw, out = race['raw'], {}
    start, (over, flag) = raceread.green(raw), raceread.flag(race)
    for c, x in race['roster'].items():
        tr, dr = raw['track'].get(c), raw['drive'].get(c)
        if x.get('safetyCar') or not tr or not dr or len(tr) != len(dr):
            continue
        t, v = np.asarray(tr.col(0), float), np.asarray(dr.col(0), float)
        if t[-1] <= start or v[-1] >= 1 or over is not False and any(y >= flag - .01 for y in raceread.line_rows(race, c)[0]):
            continue
        at = max(start, float(t[_stood_from(t, v, len(t))]))
        if over is not True and t[-1] > race['length'] - 5 and pitstops.in_lane(race, c, float(t[-1])):
            continue
        out[c] = at
    race['_retired'] = out
    return out


def drop_out(race):
    """The retired cars out of the running order: from the moment it stops for good a car is behind every car that still
    races, and all of those behind it gain a place at once (user, 27 Dec 2026). The retired ones keep rF2's order among
    themselves. race['drops'] = [(t, car, its place just before, cars that gained a place)].
    A car that was towed and drives again gets the place rF2 has it in: race['back'] = [(t, car, s it was out, its place)]."""
    raw, gone, tow = race['raw'], retired(race), towed(race)
    race['drops'], race['back'] = [], []
    if not (gone or tow) or not raw['order']:
        return
    rows, out, done = raw['order'], [], set()
    # done: the cars that are out now. A row is added to the order at the moment itself, between two of rF2's records
    # (when, which car, None = out, else the seconds it was out: back)
    left = sorted([(t, c, None) for c, t in gone.items()] + [y for c, l in tow.items() for a, b in l for y in ((a, c, None), (b, c, b - a))], key=lambda y: y[:2])
    raw.setdefault('order_rf2', rows)

    def back(o):
        """The order o with the cars that are out put behind all others."""
        return [c for c in o if c not in done] + [c for c in o if c in done]

    def fall(until, before, now):
        """The cars that stop or come back up to `until`, one at a time. before: rF2's order until then, now: its order at `until`."""
        while left and left[0][0] <= until:
            at, c, away = left.pop(0)
            o = now if before is None or at == until else before
            was = back(o)
            if away is not None:
                done.discard(c)
                if c in o:
                    race['back'].append((at, c, away, back(o).index(c) + 1))
                    if o is before and back(o) != was:
                        out.append((at, back(o)))
                continue
            done.add(c)
            if c not in was:                           # rF2 did not have it in its order any more
                continue
            race['drops'].append((at, c, was.index(c) + 1, sum(d not in done for d in was[was.index(c) + 1:])))
            if o is before and back(o) != was:
                out.append((at, back(o)))
    before = None
    for t, o in rows:
        fall(t, before, o)
        out.append((t, back(o)))
        before = o
    fall(1e18, before, before)
    raw['order'] = out


def order(race):
    """The running order of the race: rF2's, put right (_put_right), and the cars that stopped for good out of it.
    Once per race: race['raw']['order'] is replaced. racecache.load() saves the race before this, so the file on disk
    has rF2's own order. A change here needs no new reading of the replays."""
    if 'drops' not in race:
        _put_right(race)
        drop_out(race)


def _put_right(race):
    """rF2's running order with the wrong seconds taken out: where a car was put in front of one that stayed ahead of it
    on the track, and put back behind it later, it stays behind it all the time. race['raw']['order_rf2'] keeps
    what the replay says.
    Note: this also runs for practice and qualifying, where rF2's order is by lap time and the place on the road says nothing
    about it. Leaving it out there is more than one line: Standard.events makes the passes
    from changes in this same order, so the events of such a session change too."""
    raw = race['raw']
    if 'order_rf2' in raw or not way(race):
        return
    rows, start, flips, open_, spells = raw['order'], raceread.green(raw), [], {}, {}
    # the fields of flips, open_ and spells: top of the file
    prev = None
    for t, o in rows:
        if prev and t >= start and o != prev:         # the same order as before: nobody went in front of anybody
            was = {c: i for i, c in enumerate(prev)}
            for i, c in enumerate(o):
                for d in o[i + 1:]:
                    if is_out(race, c, t) or is_out(race, d, t):          # nobody passes a car that is out
                        continue
                    if c in was and d in was and was[d] < was[c]:                 # c went in front of d
                        if (d, c) in open_:
                            a = open_.pop((d, c))
                            if passed(race, c, d, t) is False:
                                flips.append((a, t, d, c))
                        elif passed(race, c, d, t) is False and not any(pitstops.in_lane(race, x, t) for x in (c, d)):
                            open_[c, d] = t
                        if not any(pitstops.in_lane(race, x, t) for x in (c, d)):
                            _alongside_flip(race, spells, c, d, t)
        prev = o
    raw['order_rf2'] = rows
    # Two cars alongside: in front is who was clear in front before, until the other one is clear in front
    # (user, 21 Dec 2026). The changes of rF2's order while they are alongside are not passes.
    # Nothing before the green: a time alongside that began on the grid or the formation lap (a two-wide grid)
    # begins at the green, and who was in front then is rF2's own order at the green.
    grid = next((o for t, o in reversed(rows) if t <= start), None)
    raw['alongside'] = []
    for k, lst in spells.items():
        for a0, a1, f0, f1, n, went in lst:
            if a1 < start:
                continue
            if a0 < start:
                a0 = start
                if grid and all(y in grid for y in k):
                    f0 = min(k, key=grid.index)
            x = went.get(f1, a1)
            raw['alongside'].append((a0, a1, f1, next(y for y in k if y != f1), n, f0 != f1, x))
            # in the order they went in: all the time alongside, or, if the other one came out clear in front, until
            # rF2's order last put it in front (the pass keeps its moment)
            flips.append((a0, a1 if f0 == f1 else x, next(y for y in k if y != f0), f0))
    if flips:
        out = []
        for t, o in rows:
            for a, b, c, d in flips:
                # moved to just behind the other car: the cars between them move up
                if start < t and a <= t < b and c in o and d in o and o.index(c) < o.index(d):      # the order at the green stays rF2's
                    o = [x for x in o if x != c]
                    o.insert(o.index(d) + 1, c)
            out.append((t, o))
        raw['order'] = out
    race['order_fixed'] = flips


def not_new(race, events):
    """The events without those that only repeat how things stood where a piece of a split replay begins (raceread._before):
    a part that was off already, a stop in the pits that had begun, a car that had dropped out. They happened in the piece
    before. The state itself stays: such a car is in the pit lane, or behind all others in the order."""
    b = race['raw'].get('before')
    if not b:
        return events
    parts = {(c, 'part bits 0x%05x' % bits) for _, c, _, _, bits in b['parts']}      # with the bits: another part can go at that same moment
    old = lambda e: (e['kind'] in ('wheel off', 'wing off') and (e['car'], e['raw']) in parts or e['kind'] == 'retired' or
                     e['kind'] == 'pit stop' and e['car'] in b['pit'] and race['raw']['drive'][e['car']][0][0] < 1)      # it stood already
    return [e for e in events if e['t'] != b['t'] or not old(e)]


def add(race, out, name, group):
    """The events of this file into the list `out` (made by events() of the event rules), and the passes and cars off the track that
    they replace taken out. No pass of a car that is out of the race: it dropped out
    (retired(), towed()), and none by its getting its place back after a tow.
    name(car, t): the driver at that moment; group(car): the class it raced in. Without a track map only the first of
    these is done. Take care with the words of a text: directing._coded and _rank read them again, and this file looks for
    'on the left' in the text of an off track event."""
    back = {(c, t) for t, c, _, _ in race.get('back') or ()}
    out = not_new(race, out)
    out = [e for e in out if e['kind'] != 'pass' or not any(is_out(race, c, e['t']) or (c, e['t']) in back for c in (e['car'], e.get('other')))]
    if not way(race):
        return out
    out = [e for e in out if e['kind'] != 'pass' or passed(race, e['car'], e['other'], e['t']) is not False]
    out = side_by_side(race, out, name)
    # spins and slides. A spin takes the place of the off track event with it; a slide is left out when the car also went
    # off or hit something then
    for s in spins(race):
        a, b, c = s['t'], s['end'], s['car']
        near = [e for e in out if c in (e['car'], e.get('other')) and a - 5 < e['t'] < b + 3 and e['kind'] in ('off track', 'contact', 'wall')]
        what = '%.0f degrees, %.0f to %.0f km/h' % (s['angle'], s['before'], s['slow'])
        if s['angle'] < ROUND:
            if not near:
                out.append(dict(t=a, kind='slide', car=c, other=None, angle=s['angle'], text='%s slides (%s)' % (name(c, a), what), raw='nose %.0f degrees off the way it goes' % s['angle'], proven=True))
            continue
        off = next((e for e in near if e['kind'] == 'off track'), None)
        text = '%s spins' % name(c, a)
        if off:
            out.remove(off)
            side = 'left' if 'on the left' in off['text'] else 'right'
            text = text + ' and goes off on the %s' % side if off['t'] >= a else '%s goes off on the %s and spins' % (name(c, a), side)
        out.append(dict(t=min(a, off['t']) if off else a, kind='spin', car=c, other=None, angle=s['angle'], text='%s (%s)' % (text, what),
                        raw='nose %.0f degrees off the way it goes%s' % (s['angle'], '; ' + off['raw'] if off else ''), proven=True, **({'off': off['off']} if off else {})))
    # close rejoins: the nearest car within NEAR s; one it fights for the place with (same lap and class) goes first
    for x in rejoins(race):
        close = [n for n in x['near'] if abs(n[0]) <= NEAR]
        if not close:
            continue
        fight = [n for n in close if not n[2] and group(n[1]) == group(x['car'])]
        s, d, laps = min(fight or close, key=lambda n: abs(n[0]))
        t, c = x['t'], x['car']
        text = '%s comes out of the pits %s %s' % (name(c, t), 'right beside' if abs(s) < .1 else '%.1f s %s' % (abs(s), 'in front of' if s > 0 else 'behind'), name(d, t))
        if fight:
            w = way(race)
            all_ = [v for v in (w.where(k, t) for k in race['roster'] if k in race['raw']['track'] and not race['roster'][k].get('safetyCar') and not is_out(race, k, t)) if v is not None]
            text += ', for P%d' % (1 + sum(v > max(w.where(c, t), w.where(d, t)) for v in all_))
        elif laps:
            text += ', who is %d lap%s %s' % (abs(laps), '' if abs(laps) == 1 else 's', 'ahead' if laps > 0 else 'down')
        else:
            text += ', of another class'
        out.append(dict(t=t, kind='close rejoin', car=c, other=d, fight=bool(fight), text=text, raw='%.1f s at the place where rF2 has the car back on the track' % s, proven=True))
    into = lambda x: x['t_in'] if x['t_in'] is not None else x['box']      # when a car went into the pit lane
    # 'stopped first' below goes by who came out first, as the lists always had it (the events must stay the
    # same). By who went in first it would be into(s) < into(s2): that changes the text of two Le Mans events.
    for a, b, s, s2, g, h in swaps(race, group):
        t, lo = max(s['out'], s2['out']), min(into(s), into(s2))
        if any(e['kind'] == 'pass' and {e['car'], e['other']} == {a, b} and lo < e['t'] < t + 5 for e in out):
            continue                                   # done on the track
        out.append(dict(t=t + .01, kind='pit swap', car=a, other=b, text='%s gets ahead of %s through the pit stops (%s: %.1f s behind before, %.1f s in front after)' % (
            name(a, t), name(b, t), 'stopped first' if s['out'] < s2['out'] else 'stopped later', g, h), raw='the way round the track of both cars before and after their stops', proven=True))
    return out


def around(race):
    """{id of a stop: near} for the text an AI gets: who was round a car as it came back."""
    return {id(x['stop']): x['near'] for x in rejoins(race)}
