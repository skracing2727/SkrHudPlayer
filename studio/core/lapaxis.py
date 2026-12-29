"""Where on the lap a car is, in metres: the one distance for every graph, whatever file its values come from.

    a = LapAxis(race, full)             race: raceread.read / racecache.load, full: fulltrace.load
    a.length                            the lap, m
    a.laps(cid)                         [dict(lap, t0, t1, time, whole, pit, valid, gap)]
    a.dist(cid, lap, t)                 metres for an array of times; NaN outside the lap
    a.at(cid, t)                        (lap, metres) at one time; None before the first lap, after the last record, and between two laps
                                        when the replay has the first one's number twice (Castle Combe R1 1, one car: 200 s)

THE DISTANCE is that of the track's own path (rF2's waypoints and their lap distance, trackaiw), at the car's place in
the replay: how far it is between the two waypoints it is between, each waypoint having its line across the track. The
path is followed from place to place, so another straight close by is never taken for this one. The small difference
at the line is spread over the lap: 0 at the exact time of the crossing that starts it, a.length at the one that ends it.
That difference is the same in every lap of a car, 1.8 to 2.9 m: it looks as if rF2 counts the crossing when the car's nose is there and
gives the place of its middle (a guess from the size; the value depends on the car model). So the distance here is that much more than the "Lap Dist" of rF2's own
telemetry; without it the two are 0.1 m apart (28 Dec 2026: four races, about 43 000 values; up to 7 m in the pit lane and on its way out).
Without a map: the car's speed added up, stretched to the length of the lap.
Two laps can be compared at the same distance because it is the same place on the track, not the same way driven.

THE LAPS come from the crossings the replay has with their exact times. rF2's number is the laps done before it.
Lap 1 begins at the green light, not at the line, and with the distance the car really has there: below 0 when it stands
before the line, more than 0 when the grid is past it (Sachsenring: 211 m). Its end is exact.
The line crossed from the grid is not the end of a lap (as directing.Race.laps).
  time    rF2's own lap time; where it gives none (a lap that does not count, valid False) the time between the
          crossings; None for a lap that was not finished
  whole   driven all around from one line to the other (lap 1: from the grid): good to compare with. Not whole: the last
          lap, one with a jump (back to the garage, towed), one whose start is not in the replay
  pit     in the pit lane at some moment of it
  gap     the longest time in it without a record of the car, s (28 Dec 2026: over 1 s in 54 of 4001 whole laps, once 8.55 s at 223 km/h):
          the distance goes on evenly there, nothing is known about the pedals
A lap that does not begin or end at the line (rF2 counts one also when a car goes back to its garage) keeps the
distance of its place there: nothing is pulled to 0 or to the end."""
import threading

import numpy as np

import pitstops
import raceread

KNOT = 1.0                # s: the path is followed in steps of this, then every record is placed
NEAR_LINE = 12.0          # m: a crossing this far from the path's 0 is one at the line (28 Dec 2026: the real ones within 3 m) ...
NEAR_LAG = 60.0           # ... and one in the pit lane, which may run at an angle to the path (EchoPark: 36 and 45 m), or with a lap
                          # time: a car with a bad connection is shown in the wrong place (Castle Combe R1 1: once, 17 m)


class _Path:
    """The track's path: points, the direction at each, the lap distance of each."""

    def __init__(self, m):
        p, d = np.asarray(m['points'], float).reshape(-1, 2), np.asarray(m['dist'], float)
        keep = np.r_[True, np.hypot(*np.diff(p, axis=0).T) > .05]          # the same place twice has no direction
        self.p, self.d, self.length = p[keep], d[keep], float(m['length'])
        way = np.roll(self.p, -1, 0) - np.roll(self.p, 1, 0)
        self.way = way / np.maximum(np.hypot(*way.T), 1e-9)[:, None]
        self.n = len(self.p)
        self.gap = np.diff(np.r_[self.d, self.d[0] + self.length])         # to the next point
        self.step = float(np.median(self.gap))

    def place(self, xy, i):
        """xy (n, 2), i (n, k) points where to look, counted on over the end of the lap: (distance, counted on too; how
        far from the path) at the best of them."""
        lap, j = np.divmod(i, self.n)
        k = (j + 1) % self.n
        px, py = self.p[:, 0], self.p[:, 1]
        x, y = xy[:, 0:1], xy[:, 1:2]
        ax, ay, bx, by = px[j], py[j], px[k], py[k]
        a = (x - ax) * self.way[j, 0] + (y - ay) * self.way[j, 1]          # past the line across at this point
        b = (bx - x) * self.way[k, 0] + (by - y) * self.way[k, 1]          # before the one at the next
        between = (a >= 0) & (b >= 0) & (a + b > 1e-9)
        dx, dy = bx - ax, by - ay
        near = np.clip(((x - ax) * dx + (y - ay) * dy) / np.maximum(dx * dx + dy * dy, 1e-9), 0, 1)
        u = np.where(between, a / np.where(between, a + b, 1), near)       # far inside a tight bend there may be no such pair: the nearest place
        off = np.hypot(x - ax - u * dx, y - ay - u * dy)
        best = np.where(between.any(1), np.where(between, off, np.inf).argmin(1), off.argmin(1))
        r = np.arange(len(xy))
        j, u, lap = j[r, best], u[r, best], lap[r, best]
        return lap * self.length + self.d[j] + u * self.gap[j], off[r, best]

    def index(self, s):
        """The point at or before the distance s, both counted on over the end of the lap."""
        lap, d = np.divmod(np.asarray(s, float) - self.d[0], self.length)
        return (lap * self.n).astype(np.int64) + np.searchsorted(self.d, d + self.d[0], 'right') - 1

    def nearest(self, xy):
        """(distance, how far from the path) of the nearest place of the whole lap."""
        i = int(((self.p - xy) ** 2).sum(1).argmin())
        s, off = self.place(xy[None], np.arange(i - 2, i + 2)[None])
        return s[0] % self.length, off[0]


def _follow(path, t, xy, kmh):
    """(distance of every record, counted on from lap to lap; the records that begin after a jump)."""
    n, L = len(t), path.length
    step = np.hypot(*np.diff(xy, axis=0).T) if n > 1 else np.zeros(0)
    dt = np.diff(t)
    fast = np.maximum(kmh[1:], kmh[:-1]) / 3.6
    jump = np.flatnonzero(step > 30 + 2 * fast * dt) + 1                   # further than it can have driven
    step[jump - 1] = 0
    way = np.r_[0, np.cumsum(step)]
    marks = np.searchsorted(t, np.arange(t[0], t[-1], KNOT))
    marks = np.unique(np.r_[0, marks, jump - 1, jump, n - 1])
    marks = marks[marks < n]
    after = set(jump.tolist())
    s = np.empty(len(marks))
    s[0] = path.nearest(xy[0])[0]
    if s[0] > L / 2:
        s[0] -= L
    lost = 0
    for q in range(1, len(marks)):
        k, was, p = marks[q], s[q - 1], xy[marks[q]]
        if k in after:
            to = path.nearest(p)[0]
            s[q] = was + (to - was + L / 2) % L - L / 2
            continue
        moved = way[k] - way[marks[q - 1]]
        lo, hi = was - moved - 15, was + moved * 1.2 + 25
        i = np.arange(path.index(lo), path.index(hi) + 1)
        while True:
            to, off = path.place(p[None], i[None])
            if to[0] < path.length * (i[-1] // path.n) + path.d[i[-1] % path.n] or len(i) > path.n / 3:
                break
            i = np.arange(i[0], i[-1] + 1 + int(50 / path.step) + 1)       # at the far end of the window: a corner was cut
        s[q] = to[0]
        lost = lost + 1 if off[0] > 30 else 0
        if lost >= 2:                                                      # 30 m from its place for two steps, and right on another one: it is there
            to, off = path.nearest(p)
            if off < 10:
                s[q], lost = was + (to - was + L / 2) % L - L / 2, 0
    guess = np.interp(way, way[marks], s) if len(jump) == 0 else _between(way, marks, s, jump)
    out, k = np.empty(n), int(np.ceil(15 / path.step)) + 1
    for a in range(0, n, 20000):
        g, p = guess[a:a + 20000], xy[a:a + 20000]
        i = path.index(g)[:, None]
        d = path.place(p, i + np.arange(-2, 3))[0]
        far = np.flatnonzero(abs(d - g) > path.step)                       # not where it was guessed to be: look 15 m each way
        if len(far):
            d[far] = path.place(p[far], i[far] + np.arange(-k, k + 1))[0]
        out[a:a + 20000] = d
    after = np.zeros(n, bool)
    after[jump] = True
    for i in np.flatnonzero(np.diff(out) < -1.5 * step - .5):
        if after[i + 1]:
            continue
        _steady(out, way, jump, i)
    return out, jump


def _steady(out, way, jump, i):
    """Record i + 1 lies further back than the car went since record i: far inside a corner two places of the path are about
    as good, and the choice went to and fro. The shorter of the two stretches is held at the other's distance. Only one of a
    few metres: a car that cut across to an earlier part of the track (Oran Park Q1 1) is really back there."""
    a, b = out[i], out[i + 1]
    if b >= a:                                                             # put right already with the one before
        return
    q = np.searchsorted(jump, i, 'right')
    first, end = jump[q - 1] if q else 0, jump[q] if q < len(jump) else len(out)
    low, high = np.flatnonzero(out[first:i + 1] <= b), np.flatnonzero(out[i + 1:end] >= a)
    ways = []
    if len(low):
        j = first + low[-1] + 1
        ways.append((way[i] - way[j], j, i + 1, b))
    if len(high):
        k = i + 1 + high[0]
        ways.append((way[k - 1] - way[i + 1], i + 1, k, a))
    if ways and min(ways)[0] < 5:
        _, j, k, d = min(ways)
        out[j:k] = d


def _between(way, marks, s, jump):
    """The followed distance for every record, each stretch between two jumps for itself."""
    out, edges = np.empty(len(way)), np.r_[0, jump, len(way)]
    for a, b in zip(edges, edges[1:]):
        m = (marks >= a) & (marks < b)
        out[a:b] = np.interp(way[a:b], way[marks[m]], s[m])
    return out


class LapAxis:
    def __init__(self, race, full, length=None):
        """length: the length of the lap if it is known from elsewhere, used only when there is no map."""
        self.race, self.full = race, full
        m = race.get('tmap')
        self.path = _Path(m) if m and len(m.get('points') or ()) > 10 and m.get('length') else None
        self.how = 'map' if self.path else 'speed'
        self._s, self._laps, self._kept = {}, {}, {}
        self._locks = {c: threading.RLock() for c in full.cars}      # one per car: the page gets its own while the others are worked out
        pitstops.lane(race)                                # worked out here, once: later several threads ask for it
        self._few = threading.Lock()                       # for _kept, which all cars share
        self._length = self.path.length if self.path else length
        self._measured = self._length is not None

    @property
    def length(self):
        """The lap in m. Without a map and without a given length: what the cars drove, the middle one of all laps rF2 gives
        a time for; None if there is none."""
        if not self._measured:                             # nobody waits for a car's lock in here
            ways = [s1 - s0 for c in self.race['raw']['cross'] if c in self.full for r in self._rows(c) if r['starts'] and r['el'] > 0
                    for s0, s1 in [np.interp((r['t0'], r['t1']), self.full.car(c).t, self._follow(c)[0])]]
            self._length, self._measured = float(np.median(ways)) if ways else None, True
        return self._length

    # ------------------------------------------------------------ the laps

    def _rows(self, cid):
        """The laps by the crossings alone: [dict(lap, t0, t1, el, el0, starts, ends)], el: rF2's time, el0: that of the lap
        before, starts / ends: at a crossing."""
        if cid not in self.full:
            return []
        t = self.full.car(cid).t
        green, by, sector, off, last = raceread.green(self.race['raw']), {}, False, 0, -1
        for et, done, line, el in sorted(self.race['raw']['cross'].get(cid, ())):
            if et <= green or et > t[-1] + 1:              # rF2 writes one more for every car as a session ends, long after some have left
                continue
            if line:
                sector = True
            elif done or sector:
                if by and done + off < last:                               # it left and came back, and rF2 counts from 0 again: counted on
                    off = last + 1 - done
                last = done + off
                by[last] = et, el                                          # a number that comes twice: the later one ends the lap
        out, begin = [], max(green, float(t[0]))
        for done in sorted(by):
            et, el = by[done]
            if out and et <= out[-1]['t1']:
                continue
            if done - 1 in by:
                t0, starts = by[done - 1][0], True
            elif el > 0 and done and et - el >= begin:
                t0, starts = et - el, True                                 # the crossing before it is missing, rF2's lap time says when it was
            else:
                t0, starts = (out[-1]['t1'] if out else begin), False
            if done and 0 < el < et - t0 - 1:                              # the number came twice: it is the later of the two laps
                t0, starts = et - el, True
            out.append(dict(lap=done + 1, t0=t0, t1=et, el=el, el0=by.get(done - 1, (0, -1))[1], starts=starts, ends=True))
        t0 = out[-1]['t1'] if out else begin
        if t[-1] > t0:
            out.append(dict(lap=out[-1]['lap'] + 1 if out else 1, t0=t0, t1=float(t[-1]), el=-1, el0=out[-1]['el'] if out else -1, starts=bool(out), ends=False))
        return out

    def _follow(self, cid):
        if cid not in self._s:
            c = self.full.car(cid)
            if self.path:
                xy = np.column_stack((c.x, -c.z.astype(float))).astype(float)
                self._s[cid] = _follow(self.path, c.t, xy, c.speed.astype(float))
            else:
                v = c.speed.astype(float) / 3.6
                self._s[cid] = np.r_[0, np.cumsum(np.diff(c.t) * (v[1:] + v[:-1]) / 2)], np.zeros(0, int)
        return self._s[cid]

    def _at_line(self, cid, t, off, el):
        """Is a crossing `off` m from the path's 0 one of the line? el: the lap time rF2 gave there. Not one further off
        when the car went back to its garage: a jump follows."""
        if abs(off) < NEAR_LINE:
            return True
        jumps = self.full.car(cid).t[self._follow(cid)[1]]
        return abs(off) < NEAR_LAG and (el > 0 or pitstops.in_lane(self.race, cid, t)) and not ((jumps > t - .5) & (jumps < t + 1)).any()

    def _first(self, r):
        """Lap 1 of a race, from the grid?"""
        g = raceread.green(self.race['raw'])
        return r['lap'] == 1 and g > 0 and r['t0'] == g and r['ends']

    def _lap(self, cid, r):
        """(times, metres, driven all around?) of one lap: its records and its two ends."""
        c, L = self.full.car(cid), self.length
        s, jump = self._follow(cid)
        i, j = np.searchsorted(c.t, r['t0'], 'right'), np.searchsorted(c.t, r['t1'], 'left')
        t = np.r_[r['t0'], c.t[i:j], r['t1']]
        d = np.r_[np.interp(r['t0'], c.t, s), s[i:j], np.interp(r['t1'], c.t, s)]
        if L is None:
            return t, d - d[0], False
        if not self.path:
            way = d[-1] - d[0]
            whole = r['starts'] and r['ends'] and .9 * L < way < 1.1 * L
            if whole:
                d = (d - d[0]) * (L / way)
                d[-1] = L
            elif r['starts'] or not r['ends']:
                d = d - d[0]
            else:
                d = d - d[-1] + L
            return t, d, whole or (self._first(r) and .8 * L < way < 1.2 * L)
        jumps = jump[(jump >= i) & (jump < j)]
        k0, k1 = round(d[0] / L), round(d[-1] / L)
        e0, e1 = d[0] - k0 * L, d[-1] - k1 * L
        at0, at1 = r['starts'] and self._at_line(cid, r['t0'], e0, r['el0']), r['ends'] and self._at_line(cid, r['t1'], e1, r['el'])
        if len(jumps) and at0 and at1:
            d[jumps[-1] - i + 1:] += (1 - (k1 - k0)) * L                   # after a jump nobody knows how often it went round: once
            k1 = k0 + 1
        if at0 and at1 and k1 - k0 == 1:
            d -= k0 * L
            d -= e0 + (e1 - e0) * np.clip((d - e0) / (L + e1 - e0), 0, 1)
            d[0], d[-1] = 0.0, L
            return t, d, not len(jumps)
        if at0:
            d -= k0 * L + e0
            if len(jumps):
                d[jumps[-1] - i + 1:] %= L                                 # back in the garage: the distance of that place
            return t, d, False
        if at1:
            d += L - d[-1]
            d[-1] = L
            return t, d, self._first(r) and not len(jumps) and .8 * L < L - d[0] < 1.2 * L
        return t, d - np.floor(d[0] / L) * L, False

    def _get(self, cid, r):
        """_lap, the last 60 kept."""
        k = cid, r['lap']
        got = self._kept.get(k)
        if got is None:
            got = self._lap(cid, r)
            with self._few:
                while len(self._kept) >= 60:
                    self._kept.pop(next(iter(self._kept)))
                self._kept[k] = got
        return got

    def jumps(self, cid):
        """[(last record before, first record after)] of every place where the car did not drive: back to its garage."""
        if cid not in self.full:
            return []
        with self._locks[cid]:
            t = self.full.car(cid).t
            return [(float(t[i - 1]), float(t[i])) for i in self._follow(cid)[1]]

    def laps(self, cid):
        if cid not in self.full:
            return []
        with self._locks[cid]:
            if cid not in self._laps:
                lane = pitstops.lane(self.race).get(cid, ())
                self._laps[cid] = [dict(lap=r['lap'], t0=r['t0'], t1=r['t1'], time=None if not r['ends'] else r['el'] if r['el'] > 0 else r['t1'] - r['t0'],
                                        whole=bool(self._get(cid, r)[2]), pit=any(a < r['t1'] and b > r['t0'] for a, b in lane), valid=r['el'] > 0,
                                        gap=float(np.diff(self._get(cid, r)[0]).max()))
                                   for r in self._rows(cid)]
            return [dict(x) for x in self._laps[cid]]

    # ------------------------------------------------------------ the distance

    def dist(self, cid, lap, t):
        """KeyError if the car has no such lap."""
        if cid not in self.full:
            raise KeyError((cid, lap))
        with self._locks[cid]:
            r = next((r for r in self._rows(cid) if r['lap'] == lap), None)
            if r is None:
                raise KeyError((cid, lap))
            at, d, _ = self._get(cid, r)
            jumps = self.jumps(cid)
        t = np.asarray(t, float)
        out = np.interp(t, at, d, np.nan, np.nan)
        for a, b in jumps:                                 # in the step back to its garage: still where it was
            if at[0] < b and a < at[-1]:
                out = np.where((t > a) & (t < b), np.interp(a, at, d), out)
        return out

    def ready(self, cid):
        """Are the laps of this car worked out? The first time takes seconds in a long race."""
        return cid in self._laps

    def lap_at(self, cid, t):
        """The lap the car is in, by the crossings alone: nothing to wait for."""
        return next((r['lap'] if t <= r['t1'] else None for r in reversed(self._rows(cid)) if r['t0'] <= t), None)

    def at(self, cid, t):
        for r in reversed(self._rows(cid)):
            if r['t0'] <= t:
                return (r['lap'], float(self.dist(cid, r['lap'], t))) if t <= r['t1'] else None
        return None
