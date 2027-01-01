"""Incidents between cars, for the Race director tab: finds them and measures them. No Qt in here.

    find(race, events, full, crn, progress)            [incident], in the order of the race
    Scene(race, full, cars, t0, t1, line)              the readings of these cars over a time, for the picture and the graphs
    use(source, name), settings()                      the limits file: core/stewardrules/Standard.py, or the user's own

What it is for: contacts, blocking and weaving, overtakes; the lines of the cars from above with throttle and brake. Judging is up to the race
director, so here are facts
about both cars in the same words, and nothing says who was right.

NOTHING HERE GOES INTO THE LIST OF EVENTS. The kinds of this file (weaving, possible contact, lapping) are only for this tab: in the events they would
turn up in the highlights, on the overlay and in the text for an AI.

WHERE IT ALL COMES FROM
  recorded     contacts (rF2's own records), positions, headings, speeds, pedals and steering of every car (fulltrace), wheels and wings lost
  from Studio  passes and times side by side: those of the events, so the owner's rule holds that a pass is one car fully ahead (moments.py)
  worked out   everything in measure() below: distance from the middle of the road, gap between the two cars, closing speed, overlap, turn-in
  assumed      the size of the cars. No file has it. Two boxes that overlap are therefore NO proof of a contact: at Albi and Barbagallo (Formula Fords)
               they overlap by up to 1.15 m where rF2 recorded none. So 'contact' is only what rF2 recorded; 'possible' needs a jolt as well

AXES. x and z are the game's own, in m. The nose of a car points to (sin, cos) of yaw + pi. To the right of a direction (ux, uz) is (uz, -ux). On a
picture with x to the right and -z DOWNWARDS (z up) right is right. "off" = metres to the right of the middle of the road, below 0 = to the left.
"s" = metres round the lap from the start line, as race['tmap']['dist']. That is not the way of moments.Way, which begins somewhere else.

AN INCIDENT is a dict: t (the moment), a, b (from, to), cars, kinds, parts [one dict of measure() for each pair and kind], lap, s, corner,
notes [dict(words, text, part)] = what is worth pointing out, unsure [what could not be told], after {car: [what became of it]}."""
import math
import os
import re
import sys
import traceback

import numpy as np

import bends
import drivers
import moments
import offtrack
import pitstops
import radar
import raceread

NAMES = dict(contact='Contact', possible='Possible contact', lapping='Lapping', weave='Changes of direction', offline='Off the racing line')
GUESS = 'no record for them'                  # in the text of a contact of which rF2 recorded one car only (raceread took the nearest other one)
NAMES.update({'pass': 'Overtake', 'side by side': 'Side by side'})
SHIPPED = next(p for p in (os.path.join(getattr(sys, '_MEIPASS', None) or os.path.dirname(os.path.abspath(__file__)), 'stewardrules'), os.path.join(os.path.dirname(os.path.abspath(__file__)), 'stewardrules')) if os.path.isdir(p))
STEP = .02            # s between two readings of a Scene: rF2 writes the car of this PC every 0.01 s, the others every 0.01 to 0.07 s
SCAN = .2             # s between two looks when the whole race is searched
HOLE = .4             # s without a record of a car: nothing is drawn or said across it. The usual pause of a remote car is 0.07 s, in a race of 24 cars over 12 hours 0.26 s
BACK = 12.0           # s before the moment that are read for measuring: a long bend begins well before the 5 s that are shown
FAR = 25.0            # m from the middle of the road: a car this far away has no place along the lap that means anything (it leaps by tens of metres)
ACROSS, STANDS = 45.0, 5.0      # degrees away from the road, m/s: a car like this just before a contact had no turn-in and could not give room
SLIDES = 15.0         # degrees between where a car points and where it goes: the same. MEASURED 31 Dec 2026, ten races: 95 % of cars that race are below 3.4
CHAIN = 3.0           # s: a car that another one hit so shortly before was not in control either
CELL = 10.0            # m of the lap for each number of a usual line and of the racing line
ALONE = 40.0           # m to the next car in front and behind: who has that much room drives the line they want
LIFT = .4              # s with the foot off the throttle
FEW = 12               # readings a piece of the racing line needs, about one for each time a car goes by
JUMP = 150.0          # m/s from one record to the next: rF2 put the car somewhere else, it did not drive there (moments.TOW has the same number)


# ------------------------------------------------------------------ the rules file
_rules, NAME, ERROR = None, 'Standard', ''


def standard_source():
    with open(os.path.join(SHIPPED, 'Standard.py'), encoding='utf-8-sig') as f:
        return f.read()


def use(source, name):
    """These rules from now on. Returns '' or what is wrong with them; the Standard rules are used then. As eventrules.use."""
    global _rules, NAME, ERROR
    std = {'__name__': 'stewardrules_Standard'}
    exec(compile(standard_source(), 'Standard.py', 'exec'), std)
    try:
        env = {'__name__': 'stewardrules_' + name}
        exec(compile(source, name + '.py', 'exec'), env)
        if not callable(env.get('notes')):
            raise ValueError('it has no function notes(part, incident, S)')
        extra = set(env.get('SETTINGS') or {}) - set(std['SETTINGS'])
        for k, v in (env.get('SETTINGS') or {}).items():
            if k in std['SETTINGS'] and isinstance(std['SETTINGS'][k], (int, float)) and (isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v)):
                raise ValueError('SETTINGS: %s has to be a number' % k)
            if k in ('BEFORE', 'AFTER') and v < 0:
                raise ValueError('SETTINGS: %s cannot be below 0' % k)
        # a number that the file does not have (made for an older Studio) is Studio's own
        env['SETTINGS'] = dict(std['SETTINGS'], **(env.get('SETTINGS') or {}))
        _rules, NAME, ERROR = env, name, ''
        return 'not known to Studio, only to this file: %s' % ', '.join(sorted(extra)) if extra and name == 'Standard' else ''
    except BaseException as e:             # also exit(): a rules file must not close Studio
        at = [f for f in traceback.extract_tb(e.__traceback__) if f.filename == name + '.py']
        line = e.lineno if isinstance(e, SyntaxError) else at[-1].lineno if at else None
        _rules, NAME = std, 'Standard'
        ERROR = '%s.py: %s%s: %s (the Standard limits are used)' % (name, 'line %d: ' % line if line else '', type(e).__name__, e)
        return ERROR


def _env():
    if _rules is None:
        use(standard_source(), 'Standard')
    return _rules


def settings():
    return _env()['SETTINGS']


# ------------------------------------------------------------------ the road
class Line:
    """The middle of the road and its edges, by the track's own file. None of it without a map: line(race) is None then."""

    def __init__(self, tmap):
        shape = bends.shape(tmap)
        w = np.array(shape['way'], float)
        self.length, self.d, self.p = float(tmap['length']), w[:, 0], w[:, 1:3]
        self.seg = np.roll(self.p, -1, 0) - self.p
        self.size = np.maximum(np.hypot(*self.seg.T), 1e-6)
        self.step = np.r_[np.diff(self.d), self.d[0] + self.length - self.d[-1]]         # metres of the lap in each piece
        self.road = np.array(shape['road'], float) if shape['road'] else None             # rows (d, left x, z, right x, z)
        self.edge = None
        if self.road is not None:
            u = self.seg / self.size[:, None]
            self.edge = np.array([(self.road[:, k] - self.p[:, 0]) * u[:, 1] - (self.road[:, k + 1] - self.p[:, 1]) * u[:, 0] for k in (1, 3)])   # off of the left and right edge
        self.bends = bends.bends(tmap)       # [from, to, degrees]: below 0 = to the right, see bend()
        self.flat = None                     # where everybody is flat out: True for each CELL m, see Field.flat_out
        self.guide = None                    # the racing line: metres to the right of the middle, one for every CELL m of the lap, see Field.racing_line

    def beside(self, s, off):
        """Metres to the right of the racing line, below 0 = to the left. Only with a guide."""
        n = len(self.guide)
        at = np.asarray(s, float) / self.length * n
        return off - np.interp(at - .5, np.arange(-1, n + 1), np.r_[self.guide[-1], self.guide, self.guide[0]])

    def guide_way(self):
        """The racing line as places, (n, 2), for the picture."""
        s, d = (np.arange(len(self.guide)) + .5) * self.length / len(self.guide), np.r_[self.d, self.d[0] + self.length]
        q = np.where(s < self.d[0], s + self.length, s)
        i = np.clip(np.searchsorted(d, q, 'right') - 1, 0, len(self.d) - 1)
        u = self.seg[i] / self.size[i, None]
        return self.p[i] + self.seg[i] * ((q - self.d[i]) / np.maximum(self.step[i], 1e-6))[:, None] + np.stack([u[:, 1], -u[:, 0]], 1) * self.guide[:, None]

    def put(self, x, z):
        """(s, off) of places: arrays of x and z. Beside a bend the nearest piece of the line counts."""
        x, z, n = np.asarray(x, float), np.asarray(z, float), len(self.p)
        s, off, few = np.full(len(x), np.nan), np.full(len(x), np.nan), self.p[::4].astype(np.float32)
        good = np.flatnonzero(np.isfinite(x) & np.isfinite(z))
        for a in range(0, len(good), 4000):
            g = good[a:a + 4000]
            q = np.stack([x[g], z[g]], 1)
            f = q.astype(np.float32)
            i = 4 * ((f[:, None, 0] - few[None, :, 0]) ** 2 + (f[:, None, 1] - few[None, :, 1]) ** 2).argmin(1)      # every 4th point, then its neighbours
            near = (i[:, None] + np.arange(-5, 6)) % n
            v, e = q[:, None] - self.p[near], self.seg[near]
            k = np.clip((v * e).sum(2) / self.size[near] ** 2, 0, 1)
            b = ((v - e * k[..., None]) ** 2).sum(2).argmin(1)
            r = np.arange(len(g))
            i, k = near[r, b], k[r, b]
            s[g] = (self.d[i] + k * self.step[i]) % self.length
            v, e = q - self.p[i], self.seg[i]
            off[g] = (v[:, 0] * e[:, 1] - v[:, 1] * e[:, 0]) / self.size[i]
        return s, off

    def edges(self, s):
        """(off of the left edge, off of the right edge) at s, or (None, None)."""
        if self.edge is None:
            return None, None
        d = np.r_[self.d, self.d[0] + self.length]
        return tuple(np.interp(np.asarray(s, float) % self.length, d, np.r_[e, e[0]]) for e in self.edge)

    def bend(self, s, ahead=0.0):
        """The bend that s is in, or the next one if it begins within `ahead` m: (metres from its start, its length, 'left' or 'right', a number for it). None = straight.
        The angle of a direction (x, z) falls when a car turns right."""
        best = None
        for n, (a, b, deg) in enumerate(self.bends):
            m, long = (s - a) % self.length, b - a if b > a else b - a + self.length
            if m > long:
                m -= self.length
            if 0 <= m <= long:                 # in a chicane the bend that it is in counts, also when the next one is nearer than the start of this one
                return m, long, 'right' if deg < 0 else 'left', n
            if -ahead <= m < 0 and (best is None or m > best[0]):
                best = m, long, 'right' if deg < 0 else 'left', n
        return best

    def turned(self, s, yaw):
        """How far a car at s that points to yaw is turned away from the way of the road, in degrees, 0 to 180."""
        i = (np.searchsorted(self.d, s % self.length, 'right') - 1) % len(self.d)
        d = yaw - math.atan2(self.seg[i, 0], self.seg[i, 1])
        return abs(math.degrees(math.remainder(d, 2 * math.pi)))


def line(race, guide=None):
    m = race.get('tmap')
    ln = Line(m) if m and bends.shape(m) else None
    if ln:
        ln.guide = guide
    return ln


# ------------------------------------------------------------------ the readings
def size(race, cid):
    """(half the width, half the length) of a car, m: the rules file's own sizes first, then the radar's table. Typical for the class, never measured."""
    r = race['roster'].get(cid) or {}
    word = ('%s %s %s' % (r.get('carClass') or '', r.get('vehicle') or '', ((race.get('results') or {}).get(cid) or {}).get('group') or '')).upper().replace('_', ' ')
    for k, (w, l) in (settings().get('SIZES') or {}).items():
        if k.upper() in word:
            return w / 2, l / 2
    return radar.size(r.get('carClass'), r.get('vehicle'))[:2]


class Scene:
    """What some cars did from t0 to t1, at the same moments. t: the moments, every STEP s. cars: {car: dict} with arrays as long as t, nan where the
    replay has no record of the car near: x, z, yaw (rad, the way the nose points), v (m/s), throttle, brake (0 to 100), steer (-100 to 100, + = right), and with a
    map s and off (see the top), way (as s, but it goes on over the start line). raw: {car: fulltrace.Car}, the records themselves. jumps: {car: [moment]} at
    which rF2 put it somewhere else."""

    def __init__(self, race, full, cars, t0, t1, line_=None):
        self.line, self.size = line_, {c: size(race, c) for c in cars}
        self.t = np.arange(math.ceil(t0 / STEP), math.floor(t1 / STEP) + 1) * STEP
        self.cars, self.raw, self.jumps = {}, {}, {}
        for c in cars:
            if c not in full:
                continue
            r = full.car(c).part(t0 - 1, t1 + 1)
            if len(r) < 2:
                continue
            t, x, z = r.t, r.x.astype(float), r.z.astype(float)
            fast = np.hypot(np.diff(x), np.diff(z)) > np.maximum(JUMP * np.diff(t), 5)
            self.raw[c], self.jumps[c] = r, [float(v) for v in t[1:][fast] if t0 <= v <= t1]
            k = np.clip(np.searchsorted(t, self.t), 1, len(t) - 1)
            bad = (t[k] - t[k - 1] > HOLE) | fast[k - 1] | (self.t < t[0]) | (self.t > t[-1])
            of = lambda v: np.where(bad, np.nan, np.interp(self.t, t, v))
            d = dict(x=of(x), z=of(z), yaw=of(np.unwrap(r.yaw.astype(float)) + math.pi), v=of(r.speed.astype(float) / 3.6), throttle=of(r.throttle), brake=of(r.brake), steer=of(r.steer))
            if line_:
                d['s'], d['off'] = line_.put(d['x'], d['z'])
                d['way'] = _on(d['s'], line_.length)
                if line_.guide is not None:
                    d['beside'] = line_.beside(d['s'], d['off'])
            self.cars[c] = d

    def at(self, t):
        """The number of the moment nearest to t."""
        return int(min(max(round((t - self.t[0]) / STEP), 0), len(self.t) - 1)) if len(self.t) else 0

    def corners(self, c, i):
        """The four corners of the car's box at moment i: front right, front left, rear left, rear right, as (x, z)."""
        d = self.cars[c]
        return self.box(c, d['x'][i], d['z'][i], d['yaw'][i])

    def box(self, c, x, z, yaw):
        """The same for a car that stands there."""
        (w, l), ux, uz = self.size[c], math.sin(yaw), math.cos(yaw)
        return [(x + ux * l * a + uz * w * b, z + uz * l * a - ux * w * b) for a, b in ((1, 1), (1, -1), (-1, -1), (-1, 1))]

    def place(self, c, t):
        """(x, z, yaw) at any moment, for the pictures only: between two readings in proportion, so that a car does not hop from one to the next (1.2 m at
        220 km/h). Where one of the two is missing: the nearest reading, as everywhere else."""
        d, n = self.cars[c], min(max((t - self.t[0]) / STEP, 0), len(self.t) - 1)
        i = min(int(n), len(self.t) - 2)
        f, a, b = n - i, *((float(d['x'][k]), float(d['z'][k]), float(d['yaw'][k])) for k in (i, i + 1))
        if math.isfinite(a[0]) and math.isfinite(b[0]):
            return tuple(u + (v - u) * f for u, v in zip(a, b))
        return b if f > .5 else a

    def gap(self, a, b):
        """Metres between the boxes of two cars at every moment; below 0 = they overlap by that much. By the separating axes: beside a corner it reads a little too small."""
        p, q, best = self.cars[a], self.cars[b], None
        dx, dz = q['x'] - p['x'], q['z'] - p['z']
        for r in (p, q):
            for turn in (0, math.pi / 2):
                ux, uz = np.sin(r['yaw'] + turn), np.cos(r['yaw'] + turn)
                d = abs(dx * ux + dz * uz)
                for o, (w, l) in ((p, self.size[a]), (q, self.size[b])):
                    fx, fz = np.sin(o['yaw']), np.cos(o['yaw'])
                    d = d - l * abs(fx * ux + fz * uz) - w * abs(fz * ux - fx * uz)
                best = d if best is None else np.maximum(best, d)
        return best

    def ahead(self, a, b):
        """Metres a's middle is in front of b's along the road; without a map along b's own direction."""
        p, q = self.cars[a], self.cars[b]
        if self.line:
            d = p['way'] - q['way']
            m = np.nanmedian(d) if np.isfinite(d).any() else 0
            return d - self.line.length * round(m / self.line.length)
        return (p['x'] - q['x']) * np.sin(q['yaw']) + (p['z'] - q['z']) * np.cos(q['yaw'])


def _on(s, length):
    """Metres round the lap that go on over the start line. Moments without a reading stay nan."""
    out, k = np.full(len(s), np.nan), np.flatnonzero(np.isfinite(s))
    if len(k):
        d = np.diff(s[k])
        out[k] = s[k[0]] + np.r_[0, np.cumsum(d - length * np.round(d / length))]
    return out


def jolt(raw, t0, t1):
    """The most sudden change of a car between t0 and t1: (m/s2, degrees/s, moment). Each is the change over 0.1 s compared with the 0.2 s before it, so
    that steady braking (up to 18 m/s2) and steady turning count for nothing. Straight from the records, nothing is filled in. None = too few.
    MEASURED 31 Dec 2026, four races, all cars, away from every recorded hit: 99.9 % of the readings are below 12 to 18 m/s2 and 25 to 44 degrees/s; at
    the recorded contacts the middle value is 16 to 47 m/s2 and 19 to 74 degrees/s. So about half of the contacts cannot be seen in this."""
    r = raw.part(t0 - .4, t1)
    if len(r) < 4:
        return None
    t, v, yaw = r.t, r.speed.astype(float) / 3.6, np.unwrap(r.yaw.astype(float))
    a, p = np.searchsorted(t, t - .1), np.searchsorted(t, t - .3)
    d, e = t - t[a], t[a] - t[p]
    ok = (t >= t0) & (d > .05) & (d < .2) & (e > .1) & (e < .3)
    if not ok.any():
        return None
    d, e = np.where(ok, d, 1), np.where(ok, e, 1)
    dv = np.where(ok, abs((v - v[a]) / d - (v[a] - v[p]) / e), 0)
    dy = np.where(ok, np.degrees(abs((yaw - yaw[a]) / d - (yaw[a] - yaw[p]) / e)), 0)
    return float(dv.max()), float(dy.max()), float(t[(dv / 18 + dy / 44).argmax()])


# ------------------------------------------------------------------ measuring one pair
def _val(a, i):
    v = float(a[i])
    return v if math.isfinite(v) else None


def _runs(ok):
    """[(first, last)] of every stretch of True."""
    k = np.flatnonzero(np.diff(np.r_[0, np.asarray(ok, int), 0]))
    return [(int(a), int(b) - 1) for a, b in zip(k[::2], k[1::2])]


def swings(v, least):
    """The moves to one side and the other in a row of metres: [(first, last, metres)], + = to the right. A move counts once it is `least` m long; what is
    less in between is part of the move it is in."""
    out, lo, hi, way = [], 0, 0, 0             # lo, hi: where the least and the most were since the last turn
    v = np.asarray(v, float)
    for i in range(1, len(v)):
        if not math.isfinite(v[i]):
            continue
        if way >= 0 and v[i] > v[hi] or way == 0 and v[i] >= v[hi]:
            hi = i
        if way <= 0 and v[i] < v[lo] or way == 0 and v[i] <= v[lo]:
            lo = i
        if way >= 0 and v[hi] - v[i] >= least:             # it goes left now
            if way:
                out.append((start, hi, float(v[hi] - v[start])))
            way, start, lo = -1, hi, i
        elif way <= 0 and v[i] - v[lo] >= least:
            if way:
                out.append((start, lo, float(v[lo] - v[start])))
            way, start, hi = 1, lo, i
    if way:
        end = hi if way > 0 else lo
        out.append((start, end, float(v[end] - v[start])))
    return out


def turn_in(sc, c, i):
    """When car c began to steer into the bend that it is in, or comes to, at moment i: (the number of the moment, the bend), or None.
    The first moment, from 100 m before the bend, at which its steering rises above TURN_IN % of the most it steers in that bend, for 0.1 s or longer.
    That is the driver's hand and not a place on the map: two cars turn in at two places. Steering that is left from the bend before, as the 100 m
    begin, is no turn-in; when it goes on into the bend, the turn-in cannot be told."""
    d = sc.cars[c]
    s = _val(d['s'], i) if sc.line else None
    b = sc.line.bend(s, 100) if s is not None else None
    if not b:
        return None
    into = d['way'] - (d['way'][i] - b[0])                       # metres from the start of the bend
    st = d['steer'] * (1 if b[2] == 'right' else -1)
    here = (into >= -100) & (into <= b[1])
    if not here.any() or np.nanmin(into) > -20:                  # the readings begin in the bend: its beginning is not there
        return None
    most = np.nanmax(np.where(here, st, np.nan))
    if not most > 3:
        return None
    n = round(.1 / STEP)
    first = int(np.flatnonzero(here)[0])
    for a, z in _runs(here & (st > most * settings()['TURN_IN'] / 100)):
        if a > first and z - a >= n:
            return a, b
        if a <= first and into[z] > 0:
            return None
    return None


def slip(sc, c, t):
    """Degrees between where car c points and where it goes, from 0.3 to 0.1 s before t. None = cannot be told, or it hardly moves."""
    d, i, j = sc.cars[c], sc.at(t - .3), sc.at(t - .1)
    x, z, yaw = d['x'][j] - d['x'][i], d['z'][j] - d['z'][i], (d['yaw'][i] + d['yaw'][j]) / 2
    if not math.isfinite(x + z + yaw) or math.hypot(x, z) < 1:
        return None
    return abs(math.degrees(math.remainder(yaw - math.atan2(x, z), 2 * math.pi)))


def pushes(race, a, b, t):
    """What rF2 itself recorded of the hit of a and b that began at t: (how, {car: dict(left, up, rear, t)}, how many records). The numbers are rF2's own:
    the push on the car to its left, up and to its rear, 127 at most, without a unit.
      how 'both'  the strongest record that has both cars at the same moment. Records belong to one contact as long as the next is within raceread.JOIN s, as in the
                  events. When a third car near the two is in it as well, its push may be in the numbers: such a record is only taken when there is no other
          'own'   no record has both: of each car its own strongest, from 0.1 s before to 0.3 s after. They need not be of one hit
          None    there is nothing
    MEASURED 31 Dec 2026, ten races, cars less than 8 m apart: with both pushes 20 or more (43 pairs) 38 are opposite on the road within 20 degrees and alike in
    size; with one of them 20 or more (61) 53 are opposite within 45 degrees, but the sizes often differ, once 14 against 127. How the size goes with the
    change of speed is not clear, so nothing is worked out from it."""
    size = lambda v: math.hypot(v['left'], v['rear'])
    same, snap = {}, {}
    for x in race['raw']['contact']:
        when, c, rec = x[0], x[1], x[2]
        if t - .1 <= when <= t + 60:
            same.setdefault(bytes(rec[6:10]), {}).setdefault(c, dict(zip(('left', 'up', 'rear'), (v - 256 if v > 127 else v for v in rec[3:6])), t=float(when)))
            snap[bytes(rec[6:10])] = (x[3] if len(x) > 3 else None) or {}
    both, last = [], t
    for q, at in sorted(((q, snap[k]) for k, q in same.items() if a in q and b in q and q[a]['t'] >= t - .05), key=lambda y: y[0][a]['t']):
        if q[a]['t'] - last > raceread.JOIN:
            break
        last = q[a]['t']
        third = [c for c in q if c not in (a, b) and c in at and any(o in at and math.dist(at[c][:2], at[o][:2]) < 10 for o in (a, b))]
        both.append((bool(third), {c: dict(q[c], third=third[0] if third else None) for c in (a, b)}))
    if both:
        good = [q for third, q in both if not third] or [q for _, q in both]
        return 'both', max(good, key=lambda q: max(size(v) for v in q.values())), len(both)
    own = {c: max((q[c] for q in same.values() if c in q and q[c]['t'] <= t + .3), key=size, default=None) for c in (a, b)}
    own = {c: v for c, v in own.items() if v}
    return ('own' if own else None), own, len(own)


def opposite(sc, push):
    """Degrees by which the two pushes miss being opposite on the road. None = not two of 5 or more (smaller whole numbers have no exact direction)."""
    out = []
    for c, v in push.items():
        yaw = _val(sc.cars[c]['yaw'], sc.at(v['t'])) if c in sc.cars else None
        if yaw is None or math.hypot(v['left'], v['rear']) < 5:
            return None
        s, k = math.sin(yaw), math.cos(yaw)
        out.append((-v['left'] * k - v['rear'] * s, v['left'] * s - v['rear'] * k))
    return abs(math.degrees(math.remainder(math.atan2(*out[0]) - math.atan2(-out[1][0], -out[1][1]), 2 * math.pi))) if len(out) == 2 else None


def closing(sc, a, b, t):
    """How fast two cars came together just before t, in m/s: by how much the distance of their middles fell from 0.5 to 0.1 s before. None without
    readings. Not at t itself: there the hit has already changed it."""
    i, j = sc.at(t - .5), sc.at(t - .1)
    p, q = sc.cars[a], sc.cars[b]
    d = np.hypot(p['x'][i:j + 1] - q['x'][i:j + 1], p['z'][i:j + 1] - q['z'][i:j + 1])
    ok = np.isfinite(d)
    return None if ok.sum() < 8 else float(-np.polyfit(sc.t[i:j + 1][ok], d[ok], 1)[0])


def measure(race, sc, kind, a, b, t, events=(), **more):
    """Everything about cars a and b round t, as the rules get it. None = cannot be told, and `unsure` says why. Lengths in m, speeds in km/h.
      kind, t, a, b       b is None where the other car is not known
      attacker, defender  the car that was behind 1.5 s before (a pass: the passer), and the other
      hitter              only where rF2's record says it: one car touched at its front, the other at its rear
      closing             how fast their middles came together just before t; for a pass the passer's speed less the other's when they were level
      gap                 least distance of the two boxes round t, below 0 = overlap; gap_t when. The sizes are assumed
      where               'straight' | 'braking' (the defender brakes before a bend) | 'bend'; bend 'left' | 'right'
      side                'inside' | 'outside' of the bend, or 'left' | 'right': where the attacker was beside the defender
      turn_t, overlap     when the defender turned in, and how much of its length the attacker was alongside then: 0 = nose not at its tail, 1 = nose at its nose, more = in front
      best                the most of that in the BEST_SECS before the turn-in: it had been alongside and fell back
      along, clear        from when to when they were alongside: front axle past the other's rear axle
      shift               {car: most it moved sideways on the road in the 3 s before t}
      room                {car: least road the other left it: from the other's side to the edge. A contact: in the 0.3 s before it. Else: while they were
                          alongside, and before it went off the track itself. room_t when. Below 0 = the other was past the edge itself}
      width               {car: its assumed width}
      trouble             the defender was not racing any more, in words: it had spun, was off the track, or was much slower. At a contact: just
                          before it slid, was turned across the road or nearly stood. Then its turn-in says nothing
      wild                a pass: the attacker had itself spun or hit something just before, in words
      lead, share         a contact: metres the attacker's middle was in front of the defender's 0.1 s before (below 0 = behind), and that as overlap is counted
      tail                a contact: the attacker was in line behind the defender just before it, by the positions
      pit                 one of them was in the pit lane: nothing about the road then
      names               {car: driver}
      skip                why nothing is pointed out in this finding, in words: the two were nowhere near each other, or too far from the road. It is in `unsure`
      back                a pass: s until the other had the place back, within 10 s
      touched             a pass: s since the last recorded contact of these two, within 10 s; touched_guess: rF2 recorded only one of them
      off                 {car: (from, to, metres)} all 4 wheels past the edge meanwhile
      push, how, records  a contact: what rF2 recorded of the push on each car, see pushes(). askew: degrees by which the two miss being opposite
      metres, secs        off the racing line: how far at most, + = to its right, and for how long; behind, ahead, towards, left: see off_line
      lift                off the racing line on a straight: when the car behind took its foot off the throttle, see lifted
      state               a contact: [(car, a few words, a sentence)]: what was special about one of the two just before: it slid, stood ...
      jolt                {car: (m/s2, degrees/s)} round t: how suddenly its speed and its turning changed. Only used to find contacts that rF2 did not record"""
    S = settings()
    p = dict(kind=kind, t=t, a=a, b=b, attacker=None, defender=None, hitter=None, closing=None, gap=None, gap_t=None, where=None, bend=None, side=None, turn_t=None,
             overlap=None, best=None, along=None, clear=None, shift={}, room={}, width={}, off={}, trouble=None, wild=None, lead=None, share=None, tail=False, pit=False, skip=None, back=None, touched=None,
             lift=None, push={}, how=None, records=0, askew=None, state=[], room_t={}, touched_guess=False, jolt={}, unsure=[])
    p.update(more)
    i = sc.at(t)
    name = lambda c: drivers.at(race, c, t)
    two = [c for c in (a, b) if c is not None]
    p['names'] = {c: name(c) for c in two}
    if kind == 'contact':
        p['how'], p['push'], p['records'] = pushes(race, a, b, t)
        p['askew'] = opposite(sc, p['push']) if p['how'] == 'both' else None
    for c in two:
        if c not in sc.cars:
            p['unsure'].append('the replay has no readings of %s here' % name(c))
            continue
        near = [x for x in sc.jumps[c] if abs(x - t) < 3]
        if near:
            p['unsure'].append('%s jumps to another place at %+.1f s: the connection, or rF2 moved the car' % (name(c), near[0] - t))
        d = sc.cars[c]
        if not np.isfinite(d['x'][max(0, i - 25):i + 26]).all() and not near:
            p['unsure'].append('the replay has a hole in the readings of %s' % name(c))
        p['width'][c] = 2 * sc.size[c][0]
        p['jolt'][c] = (jolt(sc.raw[c], t - .15, t + .4) or (None, None))[:2]
        if sc.line:
            w = d['off'][sc.at(t - 3):i + 1]
            if np.isfinite(w).any():
                p['shift'][c] = float(np.nanmax(w) - np.nanmin(w))
    if not sc.line:
        p['unsure'].append('no map of this track: nothing about its edges, its bends and the turn-in')
    if b is None or any(c not in sc.cars for c in two):
        return p
    P, Q = sc.cars[a], sc.cars[b]
    ahead, gap = sc.ahead(a, b), sc.gap(a, b)
    j0, j1 = sc.at(t - .3), sc.at(t + .3) if kind in ('contact', 'possible') else sc.at(t + 1.5)
    if kind not in ('contact', 'possible'):
        j0 = sc.at(t - 1.5)
    if np.isfinite(gap[j0:j1 + 1]).any():
        k = j0 + int(np.nanargmin(gap[j0:j1 + 1]))
        p['gap'], p['gap_t'] = float(gap[k]), float(sc.t[k])
    hard = kind in ('contact', 'possible')
    if kind == 'contact' and p['gap'] is not None and p['gap'] > S['APART']:
        p['skip'] = '%s and %s were %.1f m apart (limit %.1f): the record may be of two separate hits, or of another car' % (name(a), name(b), p['gap'], S['APART'])
    elif p.get('nearer') is not None:
        p['skip'] = '%s was nearer to %s than %s was: the record may be of that car' % (name(p['nearer']), name(a), name(b))
    p['pit'] = any(f <= t <= to for c in two for f, to in pitstops.lane(race).get(c, ()))
    far = [(c, abs(_val(sc.cars[c]['off'], i) or 0)) for c in two] if sc.line and not p['pit'] else []
    far = [x for x in far if x[1] > FAR]
    gone = kind in ('pass', 'lapping') and [c for c, _ in far] == [b]       # only the car that is passed: it was not racing, see below
    if far and not hard and not gone:                          # still in the list: only what the road says about it is worth nothing
        p['skip'] = '%s was %.0f m from the middle of the road: its place along the lap cannot be told' % (name(far[0][0]), far[0][1])
    if p['skip']:
        p['unsure'].append(p['skip'])
    was = _val(ahead, sc.at(t - 1.5))
    if kind in ('pass', 'lapping'):
        p['attacker'], p['defender'] = a, b
    elif kind in ('weave', 'offline'):
        p['attacker'], p['defender'] = b, a                    # a weaves or is off the line, b is behind it
    elif was is not None:
        p['attacker'], p['defender'] = (b, a) if was > 0 else (a, b)
    att, dfn = p['attacker'], p['defender']
    if kind in ('contact', 'possible'):
        v = closing(sc, a, b, t)
        p['closing'] = None if v is None else 3.6 * v
    elif att is not None:
        x, y = _val(sc.cars[att]['v'], i), _val(sc.cars[dfn]['v'], i)
        p['closing'] = None if x is None or y is None else 3.6 * (x - y)
    if att is None:
        return p
    A, D = sc.cars[att], sc.cars[dfn]
    lead = ahead if att == a else -ahead                       # metres the attacker is in front
    half = sc.size[att][1] + sc.size[dfn][1]
    share = (lead + half) / (2 * sc.size[dfn][1])              # how far its nose is up the other car, from its tail
    axle = settings()['WHEELBASE']
    beside = abs(lead) < axle                                  # its front axle is past the other's rear axle, and not yet the other way round
    if np.isfinite(lead[i]):
        run = min(_runs(beside), key=lambda r: 0 if r[0] <= i <= r[1] else min(abs(r[0] - i), abs(r[1] - i)), default=None)
        if run and min(abs(run[0] - i), abs(run[1] - i)) * STEP < 1.5 or run and run[0] <= i <= run[1]:
            p['along'], p['clear'] = float(sc.t[run[0]]), float(sc.t[run[1]])
    if kind in ('pass', 'lapping'):
        p['trouble'], p['wild'] = trouble(race, events, dfn, t, p['closing'], p['along']), trouble(race, events, att, t, None, None)
        p['back'] = min((e['t'] - t for e in events if e['kind'] == 'pass' and (e['car'], e.get('other')) == (b, a) and t < e['t'] <= t + 10), default=None)
        p['touched'], p['touched_guess'] = min(((t - e['t'], GUESS in (e.get('text') or '')) for e in events if e['kind'] == 'contact' and {e['car'], e.get('other')} == {a, b} and t - 10 <= e['t'] < t), default=(None, False))
        if gone:
            p['trouble'] = 'it was %.0f m from the middle of the road' % far[0][1]
    if not sc.line or p['pit'] or far:
        return p
    if hard:
        h = sc.at(t - .1)                                      # before the hit: afterwards the hit itself has turned the car
        for c in (dfn, att):                                   # both in the same way
            q = sc.cars[c]
            v, turned, slides = _val(q['v'], h), ln_turned(sc.line, _val(q['s'], h), _val(q['yaw'], h)), slip(sc, c, t)
            say = lambda words, text: p['state'].append((c, words, '%s %s' % (name(c), text)))
            at_ = '' if v is None else ', at %.0f km/h' % (3.6 * v)
            if v is not None and v < STANDS:
                say('Nearly standing still', 'was doing %.0f km/h just before' % (3.6 * v))
            if turned is not None and turned > ACROSS:
                say('Turned across the road', 'was turned %.0f degrees from the way of the road just before%s' % (turned, at_))
            elif slides is not None and slides > SLIDES:
                say('Sliding', 'was sliding by %.0f degrees just before%s' % (slides, at_))
            if c == dfn and p['state']:
                p['trouble'] = p['state'][0][2]
            last = max((e for e in events if e['kind'] == 'contact' and e.get('other') is not None and t - CHAIN < e['t'] < t - .05 and c in (e['car'], e['other'])
                        and {e['car'], e['other']} != {a, b}), key=lambda e: e['t'], default=None)
            if last:
                say('Contact shortly before', '%s a contact with %s %.1f s before' % ('probably had' if GUESS in (last.get('text') or '') else 'had', name(last['other'] if last['car'] == c else last['car']), t - last['t']))
        x, y = _val(lead, h), _val(A['off'] - D['off'], h)
        p['lead'], p['share'] = x, _val(share, h)
        p['tail'] = x is not None and y is not None and x < -.75 * half and abs(y) < sc.size[att][0] + sc.size[dfn][0]
    s, b_ = _val(D['s'], i), None
    if s is not None:
        b_ = sc.line.bend(s)
        p['where'] = 'bend' if b_ else 'braking' if (_val(D['brake'], i) or 0) > 10 and sc.line.bend(s, 150) else 'straight'
    if kind == 'offline' and p['where'] == 'straight':
        p['lift'] = lifted(sc, att, more['left'], more['until'] + .5)
    turn = turn_in(sc, dfn, i)
    if turn:
        k, b_ = turn
        p['bend'], p['turn_t'] = b_[2], float(sc.t[k])
        x = _val(share, k)
        p['overlap'] = None if x is None else max(0.0, x)
        w = share[max(0, k - round(S['BEST_SECS'] / STEP)):k + 1]
        p['best'] = max(0.0, float(np.nanmax(w))) if np.isfinite(w).any() else None
    elif b_:
        p['bend'] = b_[2]
        if p['where'] == 'bend' and not p['trouble'] and kind not in ('weave', 'offline'):
            p['unsure'].append('when %s turned in cannot be read' % name(dfn))
    for f, to, c, _, m in race.get('off') or ():
        if c in two and f < max(p['clear'] or t, t) + 1 and to > min(p['along'] or t, t) - .5:
            p['off'][c] = f, to, m
    # beside each other: just before a hit; else while they were alongside, or at the moment itself
    n0, n1 = (sc.at(t - .3), i) if hard else (sc.at(p['along']), sc.at(p['clear'])) if p['along'] is not None else (i, i)
    x, level = A['off'][n0:n1 + 1] - D['off'][n0:n1 + 1], beside[n0:n1 + 1]
    if np.isfinite(x).any() and abs(np.nanmedian(x)) > .5:
        right = np.nanmedian(x) > 0
        p['side'] = ('inside' if right == (p['bend'] == 'right') else 'outside') if p['bend'] else 'right' if right else 'left'
        el, er = sc.line.edges(D['s'][n0:n1 + 1])
        if el is not None and level.any():
            R, L = (att, dfn) if right else (dfn, att)
            for c, room in ((R, er - (sc.cars[L]['off'][n0:n1 + 1] + sc.size[L][0])), (L, sc.cars[R]['off'][n0:n1 + 1] - sc.size[R][0] - el)):
                here = level & np.isfinite(room)
                if not hard and c in p['off'] and p['along'] is not None and p['off'][c][0] >= p['along']:
                    here &= sc.t[n0:n1 + 1] <= p['off'][c][0]                    # what was left when it was out there already pushed nobody out
                if here.any():
                    k = int(np.where(here, room, np.inf).argmin())
                    p['room'][c], p['room_t'][c] = float(room[k]), float(sc.t[n0 + k])
    return p


def ln_turned(ln, s, yaw):
    return None if s is None or yaw is None else ln.turned(s, yaw)


def trouble(race, events, car, t, faster, along):
    """Why this car could not fight at t, in words, or None: it had spun, hit something or left the road in the 8 s before, or was off it still, or the other
    was SLOW km/h faster. along: when the other came alongside. Off the road counts only when it went off before that: one that is squeezed off by the car
    beside it was racing. car = the one that goes by: along None and faster None, and nothing about the road: that is said by itself."""
    for e in events:
        if e.get('car') == car and t - 8 < e['t'] < t - .3 and e['kind'] in ('spin', 'wall', 'wheel off'):
            return 'it %s %.1f s before' % ({'spin': 'spun', 'wall': 'hit the wall', 'wheel off': 'lost a wheel'}[e['kind']], t - e['t'])
    since = None if along is None and faster is None else min(t, along if along is not None else t - 1.5)
    for a, b, c, _, _ in race.get('off') or () if since is not None else ():
        if c == car and a < since and (b > t or t - 8 < a and b > t - 4):
            return 'it had left the track %.1f s before' % (t - a)
    return 'it was %.0f km/h slower' % faster if faster is not None and faster >= settings()['SLOW'] else None


# ------------------------------------------------------------------ searching the race
class Field:
    """All racing cars at the same moments, every SCAN s, from the positions that the race itself has (10 a second): for the search. s, off, x, z, v, brake: arrays
    [car, moment], nan where a car has no place, is in the pit lane or is out of the race. usual: how far from the middle each car usually is, for every 10 m."""

    def __init__(self, race, ln, events=(), progress=None):
        raw = race['raw']
        self.line, start = ln, raceread.green(raw)
        self.ids = [c for c in raw['track'] if c in race['roster'] and not race['roster'][c].get('safetyCar') and len(raw['track'][c]) > 50]
        self.t = np.arange(start, race['length'], SCAN)
        n, m = len(self.ids), len(self.t)
        self.x, self.z, self.v, self.brake, self.gas, self.s, self.off = (np.full((n, m), np.nan, np.float32) for _ in range(7))
        _, ends = raceread.finish(race)
        gone = {}
        for e in events:
            if e['kind'] == 'retired':
                gone[e['car']] = e['t']
        for k, c in enumerate(self.ids):
            tr, dr = raw['track'][c], raw['drive'][c]
            t, h = np.asarray(tr.col(0), float), min(len(tr), len(dr))
            i = np.clip(np.searchsorted(t, self.t), 1, len(t) - 1)
            ok = (t[i] - t[i - 1] < 1) & (self.t >= t[0]) & (self.t <= min(t[-1], ends.get(c) or t[-1], gone.get(c, t[-1])))
            for a, b in pitstops.lane(race).get(c, ()):
                ok &= ~((self.t >= a) & (self.t <= b))
            of = lambda v: np.where(ok, np.interp(self.t, t[:h], np.asarray(v[:h], float)), np.nan)
            x, z = of(tr.col(1)), of(tr.col(2))
            self.x[k], self.z[k], self.v[k], self.brake[k], self.gas[k] = x, z, of(dr.col(0)) / 3.6, of(dr.col(3)), of(dr.col(2))
            if ln:
                self.s[k], self.off[k] = ln.put(x, z)
            if progress:
                progress((k + 1) / n)
        self.usual = self._usual() if ln else None
        # calm: False from 1 s before to 10 s after a car spun, left the road or hit something: how it gets back is no weaving
        self.calm = np.ones((n, m), bool)
        shaken = [(e['t'], e['t'], c) for e in events if e['kind'] in ('spin', 'slide', 'contact', 'wall', 'wheel off') for c in (e['car'], e.get('other'))] + [(a, b, c) for a, b, c, _, _ in race.get('off') or ()]
        for a, b, c in shaken:
            if c in self.ids:
                self.calm[self.ids.index(c)] &= (self.t < a - 1) | (self.t > b + 10)
        self._near = None

    def near(self):
        """(back, who, front): for each car and moment the metres to the next car behind it on the lap, its number, and the metres to the next one in front. inf = none."""
        if self._near is None:
            n, L = len(self.ids), self.line.length
            back, who, front = np.full(self.s.shape, np.inf, np.float32), np.full(self.s.shape, -1, np.int16), np.full(self.s.shape, np.inf, np.float32)
            for a in range(n):
                for b in range(n):
                    if a != b:
                        d = (self.s[a] - self.s[b]) % L
                        ok = np.isfinite(d)
                        k = ok & (d < back[a])
                        back[a][k], who[a][k] = d[k], b
                        k = ok & (L - d < front[a])
                        front[a][k] = (L - d)[k]
            self._near = back, who, front
        return self._near

    def racing_line(self):
        """The line that the cars of this race drive when they have room: for every CELL m the middle value of all cars, metres to the right of the middle of the road.
        Only readings with ALONE m of room in front and behind, not in the first minute, not after a spin or a hit. None: too few to tell.
        MEASURED 1 Jan 2027, six races: half of all readings with that room are within 0.3 to 0.7 m of it, 90 % within 1.3 to 2.4 m."""
        out = self._alone(self.off, np.median)
        if out is None:
            return None
        n, ok = len(out), np.isfinite(out)
        if ok.mean() < .9:
            return None
        k = np.arange(n)
        out = np.interp(k, k[ok], out[ok], period=n)
        return (np.roll(out, 1) + 2 * out + np.roll(out, -1)) / 4

    def flat_out(self):
        """For every CELL m: do nine of ten cars with room keep the throttle down there and on the next 50 m? None: too few to tell."""
        v = self._alone(self.gas, lambda x: np.percentile(x, 10))
        if v is None:
            return None
        with np.errstate(invalid='ignore'):
            return np.all([np.roll(v, -k) >= 90 for k in range(6)], 0)

    def _alone(self, v, what):
        """what(readings) of v for every CELL m, of all cars that had room there; nan where there are less than FEW."""
        if not self.line or not len(self.ids):
            return None
        back, _, front = self.near()
        n = max(1, int(self.line.length // CELL))
        good = np.isfinite(self.s) & np.isfinite(v) & (self.v > 15) & self.calm & (back > ALONE) & (front > ALONE) & (self.t > self.t[0] + 60)
        cell, v = (self.s[good] / self.line.length * n).astype(int) % n, v[good]
        o = np.argsort(cell, kind='stable')
        return np.array([what(x) if len(x) >= FEW else np.nan for x in np.split(v[o], np.searchsorted(cell[o], np.arange(1, n)))])

    def _usual(self):
        """The middle value of each car's distance from the middle of the road, for every 10 m of the lap; where it has fewer than 4 readings that of all cars."""
        n = max(1, int(self.line.length // 10))
        out = np.full((len(self.ids), n), np.nan)
        cell = np.where(np.isfinite(self.s), self.s / self.line.length * n, -1).astype(int) % n
        good = np.isfinite(self.off) & (self.v > 15)
        for k in range(len(self.ids)):
            g = np.flatnonzero(good[k])
            o = g[np.argsort(cell[k, g], kind='stable')]
            c = cell[k, o]
            for part in np.split(o, np.flatnonzero(np.diff(c)) + 1):
                if len(part) >= 4:
                    out[k, cell[k, part[0]]] = np.median(self.off[k, part])
        many = np.isfinite(out).any(0)
        every = np.full(n, np.nan)
        every[many] = np.nanmedian(out[:, many], 0)
        return np.where(np.isfinite(out), out, every)

    def beside_usual(self, k, i, j):
        """How far car number k was to the right of where it usually is, from moment i to j."""
        n = self.usual.shape[1]
        at = np.where(np.isfinite(self.s[k, i:j]), self.s[k, i:j] / self.line.length * n, 0)
        return self.off[k, i:j] - np.interp(at - .5, np.arange(-1, n + 1), np.r_[self.usual[k, -1], self.usual[k], self.usual[k, 0]])

    def straight(self, s):
        """Is s on a straight or in the way in to a bend, not in the bend itself?"""
        ok = np.isfinite(s)
        for a, b, _ in self.line.bends:
            m = (s - a) % self.line.length
            ok &= ~(m <= (b - a) % self.line.length)
        return ok


def _weaves(F, k, i, j):
    """[[(from, to, metres), ...]]: the weaving of car number k between the moments i and j: moves to one side and the other, WEAVE_TURNS changes of
    direction or more, all within WEAVE_SECS. They have to be there twice: measured from its own usual line, and on the road itself, whose metres are
    given. The usual line is made of few readings in a short race and jumps by metres from one 10 m to the next: alone it made cars weave that drove
    straight on (Mount Panorama, 31 Dec 2026)."""
    S = settings()
    m, need, out, n = [(a, b, v) for a, b, v in swings(F.beside_usual(k, i, j + 1), S['WEAVE_MOVE'])], int(S['WEAVE_TURNS']) + 1, [], 0
    while n + need <= len(m):
        z = n + need
        if (m[z - 1][1] - m[n][0]) * SCAN > S['WEAVE_SECS']:
            n += 1
            continue
        while z < len(m) and (m[z][1] - m[z - need + 1][0]) * SCAN <= S['WEAVE_SECS']:        # it goes on
            z += 1
        real = swings(F.off[k, i + m[n][0]:i + m[z - 1][1] + 1], S['WEAVE_MOVE'])
        if len(real) >= need:
            out.append([(i + m[n][0] + a, i + m[n][0] + b, v) for a, b, v in real])
        n = z
    return out


def weaving(F):
    """[dict(a, b, t, start, end, moves, behind, alone)]: a car that goes to one side and the other on a straight, with another close behind it. Its moves are
    measured from its own usual line, so a car that crosses the road for the next corner as on every lap has not moved.
    alone = how often in an hour this car does the same with nobody within 100 m behind it. Without that number the finding says little: measured 31 Dec
    2026 in 10 races, it is 0 to 4 on most tracks, but far more on an oval: there it is how they drive. The car's own number counts when it did it 3 times,
    or drove alone so long that 3 would be expected at the limit WEAVE_ALONE; else that of all cars together: one wobble in 5 minutes is no habit.
    alone_all: it is that of all cars. alone_n, alone_secs: what it was worked out from."""
    S, out = settings(), []
    if not F.line or not len(F.ids):
        return out
    n = len(F.ids)
    free = np.stack([F.straight(F.s[k]) for k in range(n)]) & (F.v > S['WEAVE_KMH'] / 3.6) & F.calm
    alone, late = [], []                                       # (how often, s) of each car
    for a in range(n):
        back, who = F.near()[0][a], F.near()[1][a]             # metres to the next car behind a, and its number
        num = secs = 0
        for i, j in _runs(free[a] & (back > 100)):
            if (j - i) * SCAN >= 1:
                secs, num = secs + (j - i) * SCAN, num + len(_weaves(F, a, i, j))
        alone.append((num, secs))
        for i, j in _runs(free[a] & (back < S['WEAVE_BEHIND']) & (back > moments.CLEAR)):
            for m in _weaves(F, a, i, j) if (j - i) * SCAN >= 1 else ():
                i0, i1 = m[0][0], m[-1][1]
                w = who[i0:i1 + 1]
                late.append((a, dict(a=F.ids[a], b=F.ids[int(np.bincount(w).argmax())], t=float(F.t[m[1][0]]), start=float(F.t[i0]), end=float(F.t[i1]),
                                     moves=[round(x[2], 1) for x in m], behind=float(back[i0:i1 + 1].min()))))
    all_ = sum(x[0] for x in alone), sum(x[1] for x in alone)
    for a, w in late:
        own = alone[a][0] >= 3 or alone[a][1] >= 3 * 3600 / max(S['WEAVE_ALONE'], .1)
        num, secs = alone[a] if own else all_
        out.append(dict(w, alone=num / secs * 3600 if secs >= 180 else None, alone_all=not own, alone_n=num, alone_secs=secs))
    return out


def off_line(race, F, limit):
    """[dict(a, b, t, start, end, metres, behind, ahead, towards, left, until, secs)]: a car is `limit` m or more beside the racing line for LINE_SECS, with another one at most LINE_BEHIND m
    behind it. t: when it was furthest off. metres: + = to the right of the line. towards: it left the line to the side on which the other was then. ahead: metres to the
    next car in front, None = more than LINE_BEHIND: who tries to go by that one leaves the line as well.
    Not on the first lap, where nobody has room to drive the line. With nobody near it is no finding: that is a mistake, or a driver's own way."""
    S, out = settings(), []
    if not F.line or F.line.guide is None:
        return out
    back, who, front = F.near()
    for a in range(len(F.ids)):
        r = F.line.beside(F.s[a], F.off[a])
        with np.errstate(invalid='ignore'):
            ok = (abs(r) >= limit) & (back[a] <= S['LINE_BEHIND']) & (back[a] > moments.CLEAR) & (F.v[a] > 15) & F.calm[a]
        for i, j in _runs(ok):
            k = i + int(abs(r[i:j + 1]).argmax())
            side = np.sign(r[k])
            if (j - i + 1) * SCAN < S['LINE_SECS'] or (np.sign(r[i:j + 1]) != side).any() or raceread.lap_at(race, F.ids[a], float(F.t[k])) == 1:
                continue
            b = int(np.bincount(who[a, i:j + 1]).argmax())
            n = i
            while n > max(0, i - 15) and side * r[n] > 1:              # where it left the line: at most 3 s before
                n -= 1
            x = float(F.off[b, n] - F.off[a, n])
            out.append(dict(a=F.ids[a], b=F.ids[b], t=float(F.t[k]), start=float(F.t[i]), end=float(F.t[j]), metres=float(r[k]), behind=float(back[a, i:j + 1].min()),
                            ahead=float(front[a, k]) if front[a, k] <= S['LINE_BEHIND'] else None, towards=bool(math.isfinite(x) and abs(x) > .7 and np.sign(x) == side), left=float(F.t[n]), until=float(F.t[j]), secs=(j - i + 1) * SCAN))
    return out


def lifted(sc, c, t0, t1):
    """(moment, % before, % after) when car c takes its foot off the throttle between t0 and t1: from 80 % or more to less than half within 0.5 s, for LIFT s or
    longer (a change of gear is a dip of 0.1 to 0.2 s), at a place where drivers with room stay flat out: else it is only the next bend. None = it does not."""
    v, i, j, flat = sc.cars[c]['throttle'], sc.at(t0), sc.at(t1), sc.line.flat
    if flat is None:
        return None
    w, long = round(.5 / STEP), round(LIFT / STEP)
    for n in range(i, j + 1):
        s = sc.cars[c]['s'][n]
        if (v[n:n + long] < 50).all() and math.isfinite(s) and flat[int(s / sc.line.length * len(flat)) % len(flat)] and np.isfinite(v[max(0, n - w):n + 1]).all() and v[max(0, n - w):n].max(initial=0) >= 80:
            return float(sc.t[n]), float(v[max(0, n - w):n].max()), float(np.nanmin(v[n:n + w]))
    return None


def brake_moves(F):
    """[dict(a, b, t, start, end, metres)]: a car moves over in front of the one behind it while it brakes for a bend."""
    S, out = settings(), []
    if not F.line:
        return out
    for a in range(len(F.ids)):
        with np.errstate(invalid='ignore'):
            ok = (F.brake[a] > S['BRAKE_PCT']) & F.straight(F.s[a]) & (F.v[a] > S['WEAVE_KMH'] / 3.6) & F.calm[a]
        for i, j in _runs(ok):
            if j - i < 2:
                continue
            mine = F.beside_usual(a, i, j + 1)
            real = float(F.off[a, j] - F.off[a, i])                  # on the road itself as well, see _weaves
            if not np.isfinite(mine).all() or abs(mine[-1] - mine[0]) < S['BRAKE_MOVE'] or abs(real) < S['BRAKE_MOVE'] or np.sign(real) != np.sign(mine[-1] - mine[0]):
                continue
            for b in range(len(F.ids)):
                d = (F.s[a, i:j + 1] - F.s[b, i:j + 1]) % F.line.length
                if b == a or not np.isfinite(d).all() or d.max() > S['BRAKE_BEHIND'] or d.min() < moments.CLEAR:
                    continue
                side = F.off[b, i:j + 1] - F.off[a, i:j + 1]             # where the other is: + = to the right of a
                if abs(side[0]) > .7 and np.sign(side[0]) == np.sign(mine[-1] - mine[0]) and abs(side[-1]) < abs(side[0]):
                    out.append(dict(a=F.ids[a], b=F.ids[b], t=float(F.t[j]), start=float(F.t[i]), end=float(F.t[j]), metres=abs(real)))
                    break
    return out


def meetings(F, near=8.0):
    """[(a, b, from, to)]: every time two cars are within `near` m of each other at more than 36 km/h."""
    out = []
    for a in range(len(F.ids)):
        for b in range(a + 1, len(F.ids)):
            with np.errstate(invalid='ignore'):
                ok = ((F.x[a] - F.x[b]) ** 2 + (F.z[a] - F.z[b]) ** 2 < near * near) & (F.v[a] > 10) & (F.v[b] > 10)
            out += [(F.ids[a], F.ids[b], float(F.t[i]), float(F.t[j])) for i, j in _runs(ok)]
    return out


def possible(race, full, F, contacts):
    """[(a, b, t)]: two boxes overlap by OVERLAP_M or more AND one of the cars has a jolt at that moment, and rF2 has no record of a contact of the two."""
    S, out = settings(), []
    for a, b, t0, t1 in meetings(F):
        if any({a, b} == {e['car'], e['other']} and t0 - 2 < e['t'] < t1 + 2 for e in contacts):
            continue
        sc = Scene(race, full, (a, b), t0 - .3, t1 + .3)
        if a not in sc.cars or b not in sc.cars:
            continue
        g, best = sc.gap(a, b), None
        with np.errstate(invalid='ignore'):
            runs = _runs(g <= -S['OVERLAP_M'])
        for i, j in runs:
            for c in (a, b):
                k = jolt(sc.raw[c], sc.t[i] - .1, sc.t[j] + .2)
                if k and (k[0] >= S['JOLT_SPEED'] or k[1] >= S['JOLT_TURN']) and (best is None or k[0] / S['JOLT_SPEED'] + k[1] / S['JOLT_TURN'] > best[0]):
                    best = k[0] / S['JOLT_SPEED'] + k[1] / S['JOLT_TURN'], k[2]
        if best and not any(abs(x - best[1]) < .5 for q in (a, b) for x in sc.jumps[q]):
            out.append((a, b, best[1]))
    return out


def lapping(race, F, events):
    """[(a, b, t)]: a goes by b on the road and is a lap or more ahead of it. The events only have passes for a place."""
    w, out = moments.way(race), []
    if not w or not F.line or not raceread.is_race(race):
        return out
    ways = []
    for k, c in enumerate(F.ids):
        q = w(c)
        ways.append(None if q is None else np.where(np.isfinite(F.x[k]), np.interp(F.t, *q), np.nan))
    n = round(5 / SCAN)
    for a in range(len(F.ids)):
        for b in range(a + 1, len(F.ids)):
            if ways[a] is None or ways[b] is None:
                continue
            d = (ways[a] - ways[b]) / w.len
            lap = np.floor(d)                                   # changes where they are level on the road
            with np.errstate(invalid='ignore'):
                at = np.flatnonzero((np.diff(lap) != 0) & np.isfinite(lap[1:]) & np.isfinite(lap[:-1]) & (np.maximum(abs(lap[1:]), abs(lap[:-1] + 1)) >= 1) & (abs(np.diff(d)) < .1))
            for g in np.split(at, np.flatnonzero(np.diff(at) > 2 * n) + 1) if len(at) else ():
                i, j = max(0, g[0] - n), min(len(d) - 1, g[-1] + 1 + n)
                r = round(float(d[g[-1]]))
                if r == 0 or not math.isfinite(d[i]) or not math.isfinite(d[j]) or np.sign(d[i] - r) == np.sign(d[j] - r):
                    continue                                    # they are level for a place, or came out as they went in
                p, q = (a, b) if d[j] > r else (b, a)
                if (r > 0) == (p == a):                         # the one that goes by is ahead in the race, else it un-laps itself: told the same way
                    out.append((F.ids[p], F.ids[q], float(F.t[g[-1]]), abs(r)))
                else:
                    out.append((F.ids[p], F.ids[q], float(F.t[g[-1]]), -abs(r)))
    return out


# ------------------------------------------------------------------ all of it
AFTER = {'spin': 'spins', 'wheel off': 'loses a wheel', 'wing off': 'loses a wing', 'wall': 'hits the wall', 'retired': 'is out of the race', 'off track': 'goes off the track'}


def aftermath(events, cars, t, secs=10.0):
    """{car: [(s from t, what became of it)]} by the events, from 0.5 s before to 10 s after t. Of each kind the first before t and the first from t on: a car that
    hit the wall before the contact was not sent there by it. 0.1 s before is still the same moment."""
    out = {}
    for e in events:
        if e['kind'] in AFTER and e['car'] in cars and t - .5 <= e['t'] <= t + secs:
            have, new = out.setdefault(e['car'], []), (e['t'] - t, AFTER[e['kind']])
            if not any(w == new[1] and (x < -.1) == (new[0] < -.1) for x, w in have):
                have.append(new)
    return out


def title(i):
    """What it was, in a few words."""
    move = [p for p in i['parts'] if p['kind'] == 'weave']
    return ' + '.join('Move while braking' if k == 'weave' and move and not any(p.get('moves') for p in move) else NAMES[k] for k in i['kinds'])


def _join(found):
    """Puts together what belongs together: contacts that share a car within JOIN s of each other, and a pass, a lapping, weaving or a time side by side of
    two cars of it. found: [dict(kind, a, b, t, start, end, ...)], in the order of the race. At Brands (30 Dec 2026) three cars hit each other within
    0.3 s: two by two that would be three incidents that explain nothing."""
    S, out = settings(), []
    hard = ('contact', 'possible')
    for f in sorted(found, key=lambda f: (f['kind'] not in hard, f['t'])):
        cars = {f['a'], f['b']} - {None}
        for g in out:
            near = f['start'] - S['JOIN'] <= g['b'] and f['end'] + S['JOIN'] >= g['a']
            if near and (cars & g['cars'] if f['kind'] in hard and g['kinds'] & set(hard) else cars <= g['cars'] and (g['kinds'] & set(hard) or f['kind'] == 'weave' or 'weave' in g['kinds'])):
                g['a'], g['b'] = min(g['a'], f['start']), max(g['b'], f['end'])
                g['cars'] |= cars
                g['kinds'].add(f['kind'])
                g['found'].append(f)
                break
        else:
            out.append(dict(a=f['start'], b=f['end'], cars=cars, kinds={f['kind']}, found=[f]))
    return out


def find(race, events, full, crn=(), progress=None, off=None):
    """The incidents of a race. events: the list as the Events page has it, without the user's copies. full: fulltrace.load(path). crn: the corners,
    [(m along the lap, name)]. progress(share, words) may raise an error to stop it. off: metres off the racing line, None = LINE_OFF of the limits file. Gives a Found."""
    say = progress or (lambda share, words: None)
    S, ln = settings(), line(race)
    safe = {c for c, r in race['roster'].items() if r.get('safetyCar')}
    start = raceread.green(race['raw'])
    say(0, 'Where every car was')
    F = Field(race, ln, events, lambda x: say(.4 * x, 'Where every car was'))
    evs = [e for e in events if not e.get('copy') and e['t'] >= start and e.get('car') not in safe and e.get('other') not in safe]
    found = []
    add = lambda kind, a, b, t, start=None, end=None, **k: found.append(dict(kind=kind, a=a, b=b, t=t, start=t if start is None else start, end=t if end is None else end, more=k))
    contacts = [e for e in evs if e['kind'] == 'contact' and e.get('other') is not None]
    aside = set()                                               # contacts of two that were not together: no later finding may go by them
    for e in contacts:
        guess = GUESS in (e.get('text') or '')           # rF2 wrote one car only; raceread took the nearest other one
        near = nearer(race, full, F.ids, e['car'], e['other'], e['t']) if guess else None
        add('contact', e['car'], e['other'], e['t'], hitter=e.get('hitter'), record=e.get('text'), guess=guess, nearer=near)
        if near is not None or not together(race, full, e):
            aside.add(id(e))
    import passinfo
    for e in evs:
        if e['kind'] == 'pass' and e.get('other') is not None:
            t = passinfo.moment(race, e['car'], e['other'], e['t']) if ln else None        # when they were level; the event is rF2's record of it
            add('pass', e['car'], e['other'], e['t'] if t is None else t, record=e.get('text'), event_t=e['t'])
        elif e['kind'] == 'side by side':
            add('side by side', e['other'], e['car'], (e['t'] + e.get('end', e['t'])) / 2, e['t'], e.get('end', e['t']), record=e.get('text'))
    say(.42, 'Looking for the racing line')
    if ln:
        ln.guide, ln.flat = F.racing_line(), F.flat_out()
    say(.45, 'Looking for weaving')
    for w in weaving(F):
        add('weave', w['a'], w['b'], w['t'], w['start'], w['end'], moves=w['moves'], behind=w['behind'], **{k: w[k] for k in ('alone', 'alone_all', 'alone_n', 'alone_secs')})
    for w in brake_moves(F):
        add('weave', w['a'], w['b'], w['t'], w['start'], w['end'], braking=w['metres'])
    say(.55, 'Looking for lapped cars')
    for a, b, t, laps in lapping(race, F, evs):
        add('lapping', a, b, t, laps=laps)
    say(.6, 'Looking for contacts that rF2 did not record')
    for a, b, t in possible(race, full, F, contacts):
        add('possible', a, b, t)
    told = [e for e in evs if id(e) not in aside]
    out, groups = [], sorted(_join(found), key=lambda g: g['a'])
    for n, g in enumerate(groups):
        if not n % 10:
            say(.75 + .2 * n / len(groups), 'Measuring %d incidents' % len(groups))
        out.append(build(race, told, full, ln, g, crn))

    def lines(limit, say=lambda share, words: None):
        """All incidents, with those off the racing line by `limit` m. Each is an incident of its own: another limit then changes nothing else on the page."""
        got = []
        for n, w in enumerate(todo := off_line(race, F, limit)):
            if not n % 10:
                say(n / len(todo), 'Off the racing line')
            f = dict(kind='offline', a=w['a'], b=w['b'], t=w['t'], start=w['start'], end=w['end'], more={k: w[k] for k in ('metres', 'secs', 'behind', 'ahead', 'towards', 'left', 'until')})
            got.append(build(race, told, full, ln, dict(a=w['start'], b=w['end'], cars={w['a'], w['b']}, kinds={'offline'}, found=[f]), crn))
        return Found(sorted(out + got, key=lambda i: i['t']), lines, ln.guide if ln else None)
    return lines(S['LINE_OFF'] if off is None else off, lambda share, words: say(.95 + .05 * share, words))


class Found(list):
    """The incidents. lines(limit, say): the same with another number of metres off the racing line, without going through the whole race again."""

    def __init__(self, got, lines, guide=None):
        super().__init__(got)
        self.lines, self.guide = lines, guide


def together(race, full, e):
    """Were the two cars of a contact within APART of each other? True when it cannot be told."""
    a, b = e['car'], e['other']
    sc = Scene(race, full, (a, b), e['t'] - .3, e['t'] + .3)
    g = sc.gap(a, b) if a in sc.cars and b in sc.cars else np.array([np.nan])
    return not np.isfinite(g).any() or np.nanmin(g) <= settings()['APART']


def nearer(race, full, ids, a, b, t):
    """The car whose box was clearly nearer to a's at t than b's was, or None. For contacts of which rF2 recorded only a."""
    sc = Scene(race, full, sorted({*ids, a, b}), t - .3, t + .3)
    if a not in sc.cars or b not in sc.cars:
        return None
    d = {}
    for c in sc.cars:
        g = sc.gap(a, c) if c != a else np.array([np.nan])
        if np.isfinite(g).any():
            d[c] = float(np.nanmin(g))
    c = min(d, key=d.get, default=None)
    return c if c is not None and c != b and d[c] < min(d.get(b, 1e9) - .2, .1) else None


def build(race, events, full, ln, g, crn=()):
    """One incident, measured."""
    S = settings()
    hard = [f for f in g['found'] if f['kind'] in ('contact', 'possible')]
    lead = min(hard or g['found'], key=lambda f: f['t'])
    t = lead['t']
    sc = Scene(race, full, sorted(g['cars']), g['a'] - BACK, g['b'] + S['AFTER'], ln)
    parts = [measure(race, sc, f['kind'], f['a'], f['b'], f['t'], events, **f['more']) for f in sorted(g['found'], key=lambda f: f['t'])]
    s = raceread.lap_dist(race, race.get('tmap'), lead['a'], t) if ln else None
    i = dict(t=t, a=g['a'], b=g['b'], cars=sorted(g['cars'], key=lambda c: (c not in (lead['a'], lead['b']), c != lead['a'], c)), kinds=[k for k in NAMES if k in g['kinds']], parts=parts,
             lap=raceread.lap_at(race, lead['a'], t), s=s, corner=min(crn, key=lambda c: min(abs(c[0] - s), ln.length - abs(c[0] - s)))[1] if crn and s is not None else None,
             after=aftermath(events, g['cars'], t), first_lap=raceread.lap_at(race, lead['a'], t) == 1, guide=ln.guide if ln else None)
    return note(i)


def note(i):
    """Puts what is worth pointing out (notes) and what could not be told (unsure) into an incident. A mistake in the limits file is said."""
    env, out, unsure = _env(), [], []
    for p in i['parts']:
        unsure += [x for x in p['unsure'] if x not in unsure]
        if p['skip']:
            continue
        try:
            out += [dict(words=str(words), text=str(text), part=p) for words, text in env['notes'](p, i, env['SETTINGS']) or ()]
        except BaseException as e:                         # also exit(), as in use()
            unsure.append('the limits file %s.py made a mistake here: %s: %s' % (NAME, type(e).__name__, e))
    i['notes'], i['unsure'] = out, unsure
    return i


# ------------------------------------------------------------------ in words
def summary(race, i):
    """The incident in plain words: [(heading, [line])]."""
    name = lambda c: drivers.at(race, c, i['t']) if c is not None else 'a car that is not known'
    out = []
    kmh = lambda v: '%.0f km/h' % v
    for p in i['parts']:
        k, a, b, at, df = p['kind'], p['a'], p['b'], p['attacker'], p['defender']
        rows = []
        if k == 'contact':
            said = p.get('record') or ''
            at_ = re.search(r'\(([^()/]*) / ([^()/]*)\)\s*$', said)
            if p['hitter'] is not None and at_:                # the events say "X hits Y from behind": here where each was touched, no more
                said = '%s (%s) and %s (%s)' % (name(p['hitter']), at_[1], name(b if p['hitter'] == a else a), at_[2])
            said = said.replace(' (?)', ' (place on the car not known)')
            if p.get('guess'):
                said = said.split(' and %s (no record' % name(b))[0].split(' (no record')[0]
                rows.append('rF2 recorded a contact of one car: %s. No other car has a record of the same moment: %s was the nearest' % (said, name(b)))
            else:
                rows.append('rF2 recorded this contact: ' + said)
            for c, v in p['push'].items():
                way = ['%d %s' % (abs(v[k]), plus if v[k] > 0 else minus) for k, plus, minus in (('rear', 'backwards', 'forwards'), ('left', 'to its left', 'to its right'), ('up', 'up', 'down')) if v[k]]
                rows.append('Push on %s, as rF2 recorded it at %+.2f s: %s' % (name(c), v['t'] - i['t'], ', '.join(way) or '0'))
            if p['how'] == 'both':
                third = next(iter(p['push'].values())).get('third')
                rows.append('(%s; rF2\'s own number, 127 at most, it has no unit%s)' % ('one record has both cars' if p['records'] == 1 else 'the strongest of %d records that have both cars' % p['records'],
                                                                                    '. %s is in the same record' % name(third) if third is not None else ''))
                if p['askew'] is not None and p['askew'] > 45:
                    rows.append('The two pushes are not opposite on the road (%.0f degrees off): another car or the wall may be in them' % p['askew'])
            elif p['how'] == 'own':
                rows.append('(no record has both cars at the same moment, so these need not be of one hit; rF2\'s own number, 127 at most, it has no unit)')
            else:
                rows.append('rF2 recorded no push for this contact')
            if p['skip']:
                rows.append(p['skip'])
            if p['pit']:
                rows.append('In the pit lane: nothing about the road')
        elif k == 'possible':
            rows.append('rF2 recorded NO contact here. The two boxes overlap and a car jolts: look at the replay')
            rows += ['Jolt of %s: %.0f m/s2, %.0f degrees/s' % (name(c), *v) for c, v in p['jolt'].items() if v[0] is not None]
        elif k == 'pass':
            rows.append('%s goes by %s for the place' % (name(a), name(b)))
        elif k == 'lapping':
            rows.append('%s goes by %s, %s' % (name(a), name(b), 'a lap or more ahead of it' if p.get('laps', 1) > 0 else 'which is a lap or more ahead (it un-laps itself)'))
        elif k == 'weave' and p.get('moves'):
            rows.append('%s moves %s with %s %.0f m behind' % (name(a), ', '.join('%.1f m %s' % (abs(m), 'right' if m > 0 else 'left') for m in p['moves']), name(b), p.get('behind', 0)))
            who = 'all cars together' if p.get('alone_all') else name(a)
            rows.append('With nobody behind: nobody drove alone long enough to say how often they do the same' if p.get('alone') is None else
                        'With nobody behind, on the straights: %s did the same %s in %.0f minutes, that is about %.0f an hour' % (who, 'once' if p.get('alone_n') == 1 else '%d times' % p.get('alone_n', 0), p.get('alone_secs', 0) / 60, p['alone']))
        elif k == 'weave':
            rows.append('%s moves %.1f m over in front of %s while it brakes' % (name(a), p['braking'], name(b)))
        elif k == 'offline':
            rows.append('%s is up to %.1f m to the %s of the racing line for %.1f s, with %s %.0f m behind' % (name(a), abs(p['metres']), 'right' if p['metres'] > 0 else 'left', p['secs'], name(b), p['behind']))
            rows.append('It left the line at %+.1f s%s' % (p['left'] - i['t'], ', to the side on which %s was' % name(b) if p['towards'] else ''))
            if p['ahead'] is not None:
                rows.append('Another car was %.0f m in front of it' % p['ahead'])
            if p['lift'] and not any(n['words'] == 'Lift behind' for n in i['notes']):
                rows.append('%s went from %.0f to %.0f %% throttle at %+.1f s' % (name(b), p['lift'][1], p['lift'][2], p['lift'][0] - i['t']))
            rows.append('(the racing line: where the cars of this race drive when they have room)')
        elif k == 'side by side':
            rows.append('%s and %s run side by side and come out in the same order' % (name(a), name(b)))
        if p['closing'] is not None:
            v = round(p['closing']) + 0
            if k in ('contact', 'possible'):
                rows.append('Closing speed: %d km/h just before' % v if v >= 0 else 'They were not closing just before: %d km/h apart' % -v)
            elif k in ('weave', 'offline'):
                rows.append('The car behind was %s' % ('as fast' if not v else '%d km/h %s' % (abs(v), 'faster' if v > 0 else 'slower')))
            else:
                rows.append('Closing speed: %d km/h (%s was %s when they were level)' % (v, name(at), 'faster' if v > 0 else 'slower' if v < 0 else 'as fast'))
        if p['where']:
            side = p['side']
            if p['where'] == 'straight' and side in ('inside', 'outside') and p['bend']:       # a straight has no outside: it is the next bend's
                side = '%s, the %s of the next bend' % ('right' if (side == 'inside') == (p['bend'] == 'right') else 'left', side)
            rows.append('Where: %s' % {'straight': 'on a straight', 'braking': 'braking for a bend', 'bend': 'in a %s-hand bend' % p['bend'] if p['bend'] else 'in a bend'}[p['where']]
                        + (', %s %s %s' % (name(at), 'on the', side) if side else ''))
        if p['overlap'] is not None and k not in ('weave', 'offline'):
            how = lambda x: 'none' if x <= 0 else '%.0f %% of the car' % (100 * x) if x <= 1 else '%s was in front' % name(at)
            if k == 'contact' and p['turn_t'] > p['t']:
                rows.append('The contact was before %s turned in' % name(df))
            else:
                rows.append('Overlap when %s turned in (%+.1f s): %s' % (name(df), p['turn_t'] - i['t'], how(p['overlap']))
                            + (', the most shortly before: %s' % how(p['best']) if p['best'] is not None and p['best'] > p['overlap'] + .1 and how(p['best']) != how(p['overlap']) else ''))
        elif p['turn_t'] is None and k not in ('weave', 'offline') and p['where'] == 'straight':
            rows.append('Overlap before turn-in: no bend here')
        if p['trouble'] and k not in ('contact', 'possible'):
            rows.append('About %s: %s' % (name(df), p['trouble']))
        rows += [text for _, _, text in p['state']]
        if p['wild']:
            rows.append('About %s: %s' % (name(at), p['wild']))
        if p['touched'] is not None:
            rows.append('These two %s a contact %.1f s before' % ('probably had' if p['touched_guess'] else 'had', p['touched']))
        if p['back'] is not None:
            rows.append('%s had the place back %.1f s later' % (name(b), p['back']))
        if p['along'] is not None:
            rows.append('Alongside from %+.1f to %+.1f s (front axle past the rear axle of the other)' % (p['along'] - i['t'], p['clear'] - i['t']))
        if p['shift']:
            rows.append('Most sideways movement in the 3 s before: ' + ', '.join('%s %.1f m' % (name(c), v) for c, v in p['shift'].items()))
        if p['gap'] is not None:
            rows.append(('Least distance: %.1f m' % p['gap'] if p['gap'] >= 0 else 'The boxes overlap by %.1f m' % -p['gap']) + ' at %+.1f s (the size of the cars is assumed)' % (p['gap_t'] - i['t']))
        for c, r in p['room'].items():
            rows.append('Room left for %s at %+.1f s: %s, its width is about %.1f m' % (name(c), p['room_t'][c] - i['t'], '%.1f m' % r if r >= 0 else 'none, the other car was %.1f m past the edge itself' % -r, p['width'][c]))
        for c, (f, to, m) in p['off'].items():
            rows.append('%s has all four wheels off the track from %+.1f to %+.1f s, by up to %.1f m' % (name(c), f - i['t'], to - i['t'], m))
        told = {n['text'].lower() for n in i['notes']}                 # not a second time on the same page
        rows = [r for r in rows if r.lower() not in told]
        out.append((title(dict(parts=[p], kinds=[k])) + (': %s and %s' % (name(a), name(b)) if len(i['parts']) > 1 else ''), rows))
    if i['after']:
        for head, ok in (('Just before', lambda x: x < -.1), ('Afterwards', lambda x: x >= -.1)):
            rows = ['%s %s' % (name(c), ', '.join('%s (%+.1f s)' % (w, x + 0.0 if abs(x) >= .05 else 0) for x, w in v if ok(x))) for c, v in i['after'].items() if any(ok(x) for x, _ in v)]
            if rows:
                out.append((head, rows))
    return out
