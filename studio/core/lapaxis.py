"""Where on the lap a car is, in metres: the one distance for every graph, whatever file its values come from.

    a = LapAxis(race, full)             race: raceread.read / racecache.load, full: fulltrace.load
    a.length                            the lap, m
    a.laps(cid)                         [dict(lap, t0, t1, time, whole, line, pit, valid, gap)]
    a.dist(cid, lap, t)                 metres for an array of times; NaN outside the lap
    a.at(cid, t)                        (lap, metres) at one time; None before the first lap, after the last record, and in a hole
                                        between two laps (rows, case 5)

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
  line    begun at the line, or from the grid at the green light: only then does the time since t0 say anything beside that of another lap. Not so
          for a lap out of the garage: it begins with the car's first record, standing
  pit     in the pit lane at some moment of it
  gap     the longest time in it without a record of the car, s (28 Dec 2026: over 1 s in 54 of 4001 whole laps, once 8.55 s at 223 km/h):
          the distance goes on evenly there, nothing is known about the pedals
A lap that does not begin or end at the line (rF2 counts one also when a car goes back to its garage) keeps the
distance of its place there: nothing is pulled to 0 or to the end.

WORDS. cid: the car's number in the replay. L: the length of the lap. s: the distance counted on from lap to lap (2.5 laps are
2.5 L), as _follow gives it; d: the distance in one lap. A jump: the car was put somewhere else (its garage), it did not drive.
Used by teltrace.py and hotlaps.py. Several threads: one lock for each car, see LapAxis.__init__. The laps of one car take 0.25 to 1 s
(28 Dec 2026, races of up to 65 minutes), after that they are kept."""
import threading

import numpy as np

import pitstops
import raceread

KNOT = 1.0                # s: the path is followed in steps of this, then every record is placed: following all of them one by one is slow
NEAR_LINE = 12.0          # m: a crossing this far from the path's 0 is one at the line (28 Dec 2026: the real ones within 3 m) ...
OFF_LANE = 4.0            # m: a crossing in the pit lane this much further from the path's 0 than the car's usual one moves only the way in the lane
NEAR_LAG = 60.0           # ... and one in the pit lane, which may run at an angle to the path (EchoPark: 36 and 45 m), or with a lap
                          # time: a car with a bad connection is shown in the wrong place (Castle Combe R1 1: once, 17 m)


class _Path:
    """The track's path: points, the direction at each, the lap distance of each."""

    def __init__(self, m):
        """m: the track map (raceread.track_map), its points as (x, -z). They are in the order of the lap already (trackaiw.in_order)."""
        p, d = np.asarray(m['points'], float).reshape(-1, 2), np.asarray(m['dist'], float)
        keep = np.r_[True, np.hypot(*np.diff(p, axis=0).T) > .05]          # the same place twice has no direction
        self.p, self.d, self.length = p[keep], d[keep], float(m['length'])
        way = np.roll(self.p, -1, 0) - np.roll(self.p, 1, 0)               # from the point before to the one after
        self.way = way / np.maximum(np.hypot(*way.T), 1e-9)[:, None]
        self.n = len(self.p)
        self.gap = np.diff(np.r_[self.d, self.d[0] + self.length])         # to the next point
        self.step = float(np.median(self.gap))

    def place(self, xy, i):
        """xy (n, 2), i (n, k) points where to look, counted on over the end of the lap: (distance, counted on too; how
        far from the path) at the best of them. i = 2 n + 5 is point 5 two laps on.
        a and b say how far the place is past the line across the track at one point and before the one at the next. Between the two
        lines the share a / (a + b) is the place on the path. That has no step from one stretch to the next; the nearest place on the
        path would stand still or jump in a bend."""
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


# THE LIMITS in _follow and _steady. For none of the values was a reason or a measurement found. Tried on 30 Dec 2026, each one changed
# alone, with tests/test_laps_and_distance.py: only test_towed fails, and only when a jump must be over 300 m. So after a change here compare
# laps() and dist() of real races with those from before.
#   30 m + 2 x speed   a longer step from one record to the next is a jump
#   15 m back          how far behind the last mark, beyond the metres driven, the next one is looked for
#   1.2 x way + 25 m   how far ahead of it, way = the metres driven
#   50 m               the window grows by this while the best place is at its far end
#   30 m, 10 m         two marks in a row over 30 m from the path, and within 10 m of another place of it: the car is put there
#   15 m               a record that is not where it was guessed to be is looked for this far each way
#   1.5 x way + .5 m   going back further than this is a fault of the choice: _steady
#   5 m                _steady: only a stretch in which the car drove less than this is held
def _follow(path, t, xy, kmh):
    """(distance of every record, counted on from lap to lap; the records that begin after a jump). xy: (x, -z), m.
    In two steps: at marks one second apart the path is followed from the place before; then every record is placed close to
    where that says it is. Taking the nearest point of the whole path would put a car on the straight next to its own."""
    n, L = len(t), path.length
    step = np.hypot(*np.diff(xy, axis=0).T) if n > 1 else np.zeros(0)
    dt = np.diff(t)
    fast = np.maximum(kmh[1:], kmh[:-1]) / 3.6
    jump = np.flatnonzero(step > 30 + 2 * fast * dt) + 1                   # further than it can have driven
    step[jump - 1] = 0
    way = np.r_[0, np.cumsum(step)]                                        # metres driven since the first record, without the jumps
    marks = np.searchsorted(t, np.arange(t[0], t[-1], KNOT))
    marks = np.unique(np.r_[0, marks, jump - 1, jump, n - 1])
    marks = marks[marks < n]
    after = set(jump.tolist())
    # 1. the marks. In the first one a car just before the line is below 0, not almost a lap
    s = np.empty(len(marks))
    s[0] = path.nearest(xy[0])[0]
    if s[0] > L / 2:
        s[0] -= L
    lost = 0
    for q in range(1, len(marks)):
        k, was, p = marks[q], s[q - 1], xy[marks[q]]
        if k in after:                                                     # the nearest place anywhere, and the lap count that is closest
            to = path.nearest(p)[0]
            s[q] = was + (to - was + L / 2) % L - L / 2
            continue
        moved = way[k] - way[marks[q - 1]]
        lo, hi = was - moved - 15, was + moved * 1.2 + 25                  # it can have gone back too; on the inside of a bend the path is longer than its way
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
    # 2. every record: where it should be by the metres driven, then the best place among the points round that
    guess = np.interp(way, way[marks], s) if len(jump) == 0 else _between(way, marks, s, jump)
    out, k = np.empty(n), int(np.ceil(15 / path.step)) + 1
    for a in range(0, n, 20000):                                           # in pieces, for the memory
        g, p = guess[a:a + 20000], xy[a:a + 20000]
        i = path.index(g)[:, None]
        d = path.place(p, i + np.arange(-2, 3))[0]
        far = np.flatnonzero(abs(d - g) > path.step)                       # not where it was guessed to be: look 15 m each way
        if len(far):
            d[far] = path.place(p[far], i[far] + np.arange(-k, k + 1))[0]
        out[a:a + 20000] = d
    # 3. where the distance goes back more than the car can have: see _steady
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


def rows(raw, cid, first, last):
    """first, last: the times of the car's first and last record. hotlaps.laps() lists the same laps with the same numbers.
    The laps by the crossings alone: [dict(lap, t0, t1, el, el0, starts, ends)], el: rF2's time, el0: that of the lap
    before, starts / ends: at a crossing. A crossing of the replay: (time, laps done, 0 = the start/finish line, lap time or
    below 0). by: laps done -> (time, lap time). starts False: where the lap began is not known from a crossing.

    THE EXCEPTIONS. n@t: the finish line crossed at t s with n laps done, (60) = with that lap time, none written = rF2 gives
    none; S = a sector line. Green light at 5 s; "ends": the car's last record. Laps out: number from-to. The numbers are made up
    and were run through this function; the cases are real ones unless it says so.

    case  crossings in                     laps out                       seen
    1     0@8 S 0@68 1@128(60), ends 150   1 5-68, 2 68-128, 3 128-150    the line crossed before the first lap: a rolling start
          (0@8 is no lap)                                                 (Spa 24 h, 33 cars; EchoPark, 12). Not seen from a grid
    2     the same and 0@3662              the same                       rF2 writes one more as the session ends, long after the car
                                                                          left (Oschersleben_2023_GP Q1 1 car 18, MountPanorama Q1 7
                                                                          car 12)
    3     S 0@68 1@128(60) S 0@240         1 5-68, 2 68-128, 3 128-240,   the car left, came back and is counted from 0 again
          1@300(60), ends 320              4 240-300, 5 300-320           (MountPanorama P1 9 car 7, Castle Combe classic P1 3
                                                                          car 17). From there the numbers are not rF2's
    4     S 0@68 1@128 1@188, 2@248(60)    1 5-68, 2 68-188, 3 188-248    a number twice, the later one without a lap time: two laps
                                                                          become one (MountPanorama P1 13 car 30; a safety car,
                                                                          always 0: EchoPark R1 1)
    5     S 0@68 1@128 1@188(60) 2@248(60) 1 5-68, 2 128-188, 3 188-248   the same with a lap time: 68-128 is in no lap (Castle
                                                                          Combe classic R1 1 car 27, 1427-1629 s; Silverstone
                                                                          Endurance R1 1 car 10, 7855-8135 s)
    6     S 0@68 2@188(60)                 1 5-68, 3 128-188              a crossing is missing. Never seen: 0 of the 347 cars
          S 0@68 2@188                     1 5-68, 3 68-188, starts False
    7     no green; first record at 0:     8 0-40, starts False,          the replay begins in the race: 24 cars (Le Mans 2022,
          7@40(60) 8@100(60)               9 40-100                       Silverstone International). That the first lap is whole
                                                                          after all (7@70(60): 8 10-70) was never seen
    8     none, or sector lines only       1, all of it                   the replay begins in the race and the car never gets to the
                                                                          finish line: wrong number (Le Mans 2022
                                                                          R1 2: 7 cars, one in lap 33). Also a safety car that never
                                                                          comes out (Spa 24 h)
    9     0@68 S 1@128 2@188(60)           2 5-128, starts False,         practice and qualifying: the 0 and both sectors come at the
                                           3 128-188                      same moment, the 0 first. So it is left out as in case 1 and
                                                                          there is no lap 1 (MountPanorama Q1 9 car 23, Silverstone
                                                                          Endurance P1 3 cars 8 and 10)
    The counts: the 34 replays kept on 30 Dec 2026, 347 cars (Spa 24 h is among them twice, counted once in case 1);
    cases 2, 3 and MountPanorama in 4: 29 Dec 2026, 161 replays. No kept test has cases 2 to 9."""
    green, by, sector, off, most = raceread.green(raw), {}, False, 0, -1       # most: the highest number until now
    for et, done, line, el in sorted(raw['cross'].get(cid, ())):
        if et <= green or et > last + 1:              # case 2
            continue
        if line:                                       # a sector line: from here on a crossing with 0 laps done is not the one from the grid (case 1)
            sector = True
        elif done or sector:
            if by and done + off < most:                               # case 3: counted on
                off = most + 1 - done
            most = done + off
            by[most] = et, el                                          # cases 4 and 5, a number that comes twice: the later one ends the lap
    # each crossing ends a lap; where that lap began: at the crossing before, else by rF2's lap time, else where the last one ended
    out, begin = [], max(green, first)
    for done in sorted(by):
        et, el = by[done]
        if out and et <= out[-1]['t1']:                                # only two crossings at the very same time: by rises with the time
            continue
        if done - 1 in by:
            t0, starts = by[done - 1][0], True
        elif el > 0 and done and et - el >= begin:
            t0, starts = et - el, True                                 # cases 6 and 7: rF2's lap time says when it began
        else:
            t0, starts = (out[-1]['t1'] if out else begin), False      # lap 1, and cases 6 and 7 without such a time
        if done and 0 < el < et - t0 - 1:                              # case 5: it is the later of the two laps
            t0, starts = et - el, True
        out.append(dict(lap=done + 1, t0=t0, t1=et, el=el, el0=by.get(done - 1, (0, -1))[1], starts=starts, ends=True))
    t0 = out[-1]['t1'] if out else begin               # and the one it was in when the replay ended
    if last > t0:
        out.append(dict(lap=out[-1]['lap'] + 1 if out else 1, t0=t0, t1=last, el=-1, el0=out[-1]['el'] if out else -1, starts=bool(out), ends=False))
    return out


class LapAxis:
    # _s: car -> _follow of it; _laps: car -> laps(); _kept: (car, lap) -> _lap(), the last 60
    def __init__(self, race, full, length=None, rows=None):
        """length: the length of the lap if it is known from elsewhere, used only when there is no map.
        rows: {car: laps in the form rows() gives} when they are not in the replay's crossings: a lap of a telemetry file, a replay
        made by Studio (hotlaps.py). Made-up crossings would not do: rows() drops a first one with 0 laps done, and a lap with it."""
        self.race, self.full, self._given = race, full, rows
        m = race.get('tmap')
        self.path = _Path(m) if m and len(m.get('points') or ()) > 10 and m.get('length') else None
        self.how = 'map' if self.path else 'speed'
        self._off = {}                                     # {car: see _usual}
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
            ways = [s1 - s0 for c in (self.race['raw']['cross'] if self._given is None else self._given) for r in self._rows(c) if r['starts'] and r['el'] > 0
                    for s0, s1 in [np.interp((r['t0'], r['t1']), self.full.car(c).t, self._follow(c)[0])]]
            self._length, self._measured = float(np.median(ways)) if ways else None, True
        return self._length

    # ------------------------------------------------------------ the laps

    def _rows(self, cid):
        """The laps of one car, see rows(); those that were given to __init__ when there are any."""
        if cid not in self.full:
            return []
        if self._given is not None:
            return self._given.get(cid, [])
        t = self.full.car(cid).t
        return rows(self.race['raw'], cid, float(t[0]), float(t[-1]))

    def _follow(self, cid):
        """_follow() of the car, kept. Without a map: the speed added up, no jumps. Call it with the car's lock held."""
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

    def _begun(self, cid, r):
        """See `line` at the top. _lap puts a lap that begins at the line at exactly 0. it: a lap of a telemetry file (hotlaps.py) knows its green light."""
        g, (_, d, whole) = raceread.green(self.race['raw']), self._get(cid, r)
        return bool(whole or r['starts'] and d[0] == 0 or r['lap'] == 1 and g > 0 and r['t0'] == g or r.get('it', {}).get('green'))

    def _lap(self, cid, r):
        """(times, metres, driven all around?) of one lap: its records and its two ends. r: a row of _rows."""
        c, L = self.full.car(cid), self.length
        s, jump = self._follow(cid)
        i, j = np.searchsorted(c.t, r['t0'], 'right'), np.searchsorted(c.t, r['t1'], 'left')
        t = np.r_[r['t0'], c.t[i:j], r['t1']]
        d = np.r_[np.interp(r['t0'], c.t, s), s[i:j], np.interp(r['t1'], c.t, s)]
        if L is None:
            return t, d - d[0], False
        # Without a map: from the line, stretched to L if it is about one lap; a lap of which only the end is known is counted from there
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
        # With a map: k0, k1 = at which passing of the path's 0 the lap begins and ends, e0, e1 = how far from it, m
        jumps = jump[(jump >= i) & (jump < j)]
        k0, k1 = round(d[0] / L), round(d[-1] / L)
        e0, e1 = d[0] - k0 * L, d[-1] - k1 * L
        at0, at1 = r['starts'] and self._at_line(cid, r['t0'], e0, r['el0']), r['ends'] and self._at_line(cid, r['t1'], e1, r['el'])
        if len(jumps) and at0 and at1:
            d[jumps[-1] - i + 1:] += (1 - (k1 - k0)) * L                   # after a jump nobody knows how often it went round: once
            k1 = k0 + 1
        # From line to line: the small differences at both ends are spread evenly, so that it is exactly 0 and L there. Not one from the pit lane: that
        # is up to 34 m (Brands), and the whole lap was read at the wrong place: 0.8 s of the time gained or lost, up to 34 km/h of the speed
        # difference (31 Dec 2026, against the raw positions). It belongs to the way in the lane alone
        if at0 and at1 and k1 - k0 == 1:
            d -= k0 * L
            off = self._lane_off(cid, r, t, d, e0, e1)
            if off is not None:
                d -= off
            else:
                d -= e0 + (e1 - e0) * np.clip((d - e0) / (L + e1 - e0), 0, 1)
            d[0], d[-1] = 0.0, L
            return t, d, not len(jumps)
        # only one end is at the line: the lap is moved so that this end is exact. Neither: the place itself
        if at0:
            off = self._lane_off(cid, r, t, d - k0 * L, e0, None)
            d -= k0 * L + (e0 if off is None else off)
            d[0] = 0.0
            if len(jumps):
                d[jumps[-1] - i + 1:] %= L                                 # back in the garage: the distance of that place
            return t, d, False
        if at1:
            off = self._lane_off(cid, r, t, d - (k1 - 1) * L, None, e1)
            d -= (k1 - 1) * L + (e1 if off is None else off)
            d[-1] = L
            return t, d, self._first(r) and not len(jumps) and .8 * L < L - d[0] < 1.2 * L
        return t, d - np.floor(d[0] / L) * L, False

    def _lane_off(self, cid, r, t, d, e0, e1):
        """How much each reading has to be moved back when an end of the lap is crossed in the pit lane, beside the path's 0: the way in the lane by
        that much, the way on the track by what is usual. None: no end is. t, d: its readings, d from 0 to L; e0, e1: how far the ends are from the
        path's 0, None for an end that is not at the line."""
        usual, lane = self._usual(cid), pitstops.lane(self.race).get(cid, ())
        far0, far1 = e0 is not None and abs(e0 - usual) > OFF_LANE, e1 is not None and abs(e1 - usual) > OFF_LANE
        out, into = next((b for a, b in lane if a <= r['t0'] < b), None), next((a for a, b in lane if a < r['t1'] <= b), None)
        if not (far0 or far1) or far0 and out is None or far1 and into is None or far0 and far1 and out >= into:
            return None
        off = np.full(len(d), usual)
        if e0 is not None:
            m = t <= min(out, r['t1']) if far0 else d < e0 + 50
            off[m] = e0 + (usual - e0) * np.clip((d[m] - d[0]) / max(1.0, d[m][-1] - d[0]), 0, 1)
        if e1 is not None:
            m = t >= max(into, r['t0']) if far1 else d > self.length + e1 - 50
            off[m] = usual + (e1 - usual) * np.clip((d[m] - d[m][0]) / max(1.0, d[-1] - d[m][0]), 0, 1)
        return off

    def _usual(self, cid):
        """How far from the path's 0 this car is at a crossing on the track, m (the median)."""
        if cid not in self._off:
            T, s, L = self.full.car(cid).t, self._follow(cid)[0], self.length
            e = [(np.interp(r['t1'], T, s) + L / 2) % L - L / 2 for r in self._rows(cid) if r['ends'] and not pitstops.in_lane(self.race, cid, r['t1'])]
            e = [x for x in e if abs(x) < NEAR_LINE]
            self._off[cid] = float(np.median(e)) if e else 0.0
        return self._off[cid]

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
        """See the top of the file. A copy: the caller can do with it what he wants."""
        if cid not in self.full:
            return []
        with self._locks[cid]:
            if cid not in self._laps:
                lane = pitstops.lane(self.race).get(cid, ())
                self._laps[cid] = [dict(lap=r['lap'], t0=r['t0'], t1=r['t1'], time=None if not r['ends'] else r['el'] if r['el'] > 0 else r['t1'] - r['t0'],
                                        whole=bool(self._get(cid, r)[2]), line=self._begun(cid, r), pit=any(a < r['t1'] and b > r['t0'] for a, b in lane), valid=r['el'] > 0,
                                        gap=float(np.diff(self._get(cid, r)[0]).max()))
                                   for r in self._rows(cid)]
            return [dict(x) for x in self._laps[cid]]

    # ------------------------------------------------------------ the distance

    def dist(self, cid, lap, t):
        """Metres round the lap at the times t (s, one or many), NaN outside the lap. KeyError if the car has no such lap."""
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
        """(lap, metres) at one time, or None. Not used by Studio now, for tests."""
        for r in reversed(self._rows(cid)):
            if r['t0'] <= t:
                return (r['lap'], float(self.dist(cid, r['lap'], t))) if t <= r['t1'] else None
        return None
