"""What the telemetry page shows: the readings of one lap of one car, from the replay at its full rate and from the
telemetry files that belong to it, all over the one lap distance of lapaxis. No Qt in here.

    T = Telemetry(feed)                    feed: overlayserver.Feed, the telemetry page's own
    T.set_race(race, cars, corners)        nothing is read before somebody needs it: T.need(), called when a page
                                           connects or the tab is opened
    T.trace(rev, car, lap, names)          what /telemetry/trace answers (None: no such lap; Old: another race by now)
    T.tick(t, car, rate, play)             what the page gets ten times a second
    T.set_hot(ref)                         the hot lap to compare with: dict(car, lap) of this race, a hotlaps.Guest or None
    T.trace_hot(rev, id, names)            the same as trace for a hot lap of another session

WHERE A CHANNEL COMES FROM. The replay has six of them for EVERY car, 40 to 100 times a second. The plugin's own file
has the same pedals exactly instead of in 64 steps, so it goes first where it covers the whole lap; a MoTeC log has
them 10 times a second and is never used for these. Everything else only the files have.
"Throttle" and "Brake" are what the car gets, with rF2's own blips and lifts: that is what the replay has, so two cars can
be compared. What the foot does (28 Dec 2026: MoTeC's "Throttle Pos" is that too) is "Throttle Pedal" and "Brake Pedal".

Everything that belongs to one race is one Bundle, exchanged as a whole: a page never gets the readings of one race
under the laps of another.

THREADS. The window calls set_race, set_look, set_files, set_hot, need and stop. One reading thread does the slow work (_read),
another one the hot lap (_read_hot). The web server's threads call trace, trace_hot and tick. _lock guards what the window and the
reading threads share; trace and tick take self.b once and work with that one.

THE HOT LAP is one lap the user picked to compare with. A lap of the open replay is asked for like any other. One of another session
(a guest) has no car here: it is asked for by its id and never by a car, so that it cannot be mixed up with a lap of this race.

WHAT GOES TO THE PAGE (overlayserver sends it, telemetry.js reads it). All times are the replay's session time in s, all
distances are metres round the lap (lapaxis).
  static   dict(race, rev, track, length, corners [dict(name, d)], cars [see cars_of], rivals {car: [[from, to, other car]]},
           laps {car: [[lap, t0, t1]]}): sent when it changes. laps comes last, once every car is worked out.
           hot: None or dict(id, car (None: of another session), lap, name = who drove it, num, colour, time, whole,
           src 'this' 'replay' 'skrtel' 'motec', date (only of another session), state 'ok' 'load' 'gone', why = the reason of 'gone')
           shape: the road for the driving lines, see bends.shape; None without a map
  tick     dict(t, rate, focus, lap, best {car: lap}, play): the moment, how fast the replay runs, the car on camera
           play: None, or the hot lap that Studio plays: dict(car, lap, t0, t1, there = rF2 has made the jump to it,
           next = dict(car, lap) of the clip after it or None, best = as above, but as it was in that lap)
  trace    the answer to one question, see Bundle.trace. rev: a question with another rev than the present one gets Old (409).
"""
import os
import threading
import time
from collections import OrderedDict

import numpy as np

import bends
import drivers
import fulltrace
import hotlaps
import lapaxis
import moments
import telfiles

# channel -> (the name in fulltrace.Car, unit): what the replay has for every car
REPLAY = {'Speed': ('speed', 'km/h'), 'Gear': ('gear', ''), 'Throttle': ('throttle', '%'), 'Brake': ('brake', '%'), 'Steering': ('steer', '%'), 'Engine RPM': ('rpm', 'rpm')}
FILE_FIRST = ('Throttle', 'Brake', 'Steering', 'Engine RPM')      # Speed is only stored 25 times a second there, and Gear is the same
# The name shown -> the name in the files, where they differ. rF2 and the files call the foot "Throttle" and what the car gets
# "Throttle Filtered"; here "Throttle" is what the car gets, as in the replay. Do not "simplify" this: it looks swapped and is right.
IN_FILE = {'Throttle': 'Throttle Filtered', 'Brake': 'Brake Filtered', 'Steering': 'Steering Filtered', 'Throttle Pedal': 'Throttle', 'Brake Pedal': 'Brake'}


def _shown():
    """telfiles.CHANNELS under the names shown here: without the "Filtered" ones, and with the two of the foot after Brake."""
    out = OrderedDict()
    for n, k in telfiles.CHANNELS.items():
        if n in IN_FILE.values() and n not in IN_FILE:         # the "Filtered" names: shown under the plain one
            continue
        out[n] = k
        if n == 'Brake':
            out['Throttle Pedal'] = out['Brake Pedal'] = k
    return out


CHANNELS = _shown()                 # name -> Kind(unit, group, range, discrete): everything a page may ask for
FIXED = (0, 100)                     # this range is always shown whole (pedals); every other scale is by the values
HOLE = .5                           # s without a reading: the line is broken there (3 times the usual step for a slow channel)
ZERO, WRAPPED = telfiles.ZERO, telfiles.WRAPPED
PAL = ['#4fd3e0', '#e5484d', '#3b82f6', '#46c46a', '#f58a3c', '#b57bee', '#f2cf45', '#9aa7b8', '#1fb5a2', '#ff7eb6']      # as overlay.js


class Old(Exception):
    """The question is about a race that is no longer open."""


class Unknown(Exception):
    """A channel was asked for that is not in CHANNELS."""


def letters(name):
    """The three letters of a driver, as overlay.js makes them: a team tag like [ABC] is not a name."""
    import re
    whole = name.strip().split() or ['']
    own = [x for x in whole if re.sub(r'\[[^\]]*\]', '', x)] or whole
    return (re.sub(r'[\W_]', '', re.sub(r'\[[^\]]*\]', '', own[-1])) or own[-1])[:3].upper()


def cars_of(race, table=None, numbers=None):
    """The cars for the page. table: overlay_tab.car_table(), numbers: {car: number}. names: who drives from when."""
    out = []
    for c, r in race['roster'].items():
        k, rows = (table or {}).get(c) or {}, drivers.rows(race, c)
        tla = lambda n: ((k.get('tlas') or {}).get(n) or letters(n)).upper()
        out.append(dict(id=c, name=rows[0][1], tla=tla(rows[0][1]), num=str((numbers or {}).get(c) or k.get('num') or ''), colour=k.get('col') or PAL[c % len(PAL)],
                        names=[[t, n, tla(n)] for t, n in rows], safety=bool(r.get('safetyCar'))))
    return out


class Bundle:
    """One race: race (racecache.load), full (fulltrace.Full), axis (lapaxis.LapAxis), and the telemetry files found for it.
    Not changed any more once it was handed over, but for what is worked out on demand (_best, _have)."""

    def __init__(self, race, full, axis):
        self.race, self.full, self.axis = race, full, axis
        self.id = '%s|%s' % (race.get('path'), race.get('length'))
        self.tel, self.found, self.refused = {}, (), ()      # car -> [TelFile]; the matches; those of this track that are not of this race
        self.rev, self.static, self.all_laps, self.files = 0, None, False, False      # files: they were looked for
        self._best, self._have = {}, {}      # car -> [(when it was driven, lap)], each better than the one before; car -> have()

    def lap(self, car, n):
        """The lap as lapaxis gives it, or None."""
        return next((x for x in self.axis.laps(car) if x['lap'] == n), None) if car in self.full else None

    def best(self, car, t):
        """The best lap this car had driven by then: never one that is still to come."""
        if car not in self._best:
            rows, low = [], None
            for x in sorted((x for x in self.axis.laps(car) if x['whole'] and x['valid']), key=lambda x: x['t1']) if car in self.full else ():
                if low is None or x['time'] < low[0]:
                    low = x['time'], x['lap']
                    rows.append((x['t1'], x['lap']))
            self._best[car] = rows
        return next((n for t1, n in reversed(self._best[car]) if t1 <= t), None)

    def have(self, car):
        """{channel: 'replay' | 'skrtel' | 'motec'}: what there is for this car. A value that is always 0 is not counted,
        but for one that is held (the speed limiter, the gear): there 0 says something."""
        if car not in self._have:
            out = {}
            for n, k in CHANNELS.items():
                for tel in self.tel.get(car, ()):
                    ch = tel.channels.get(IN_FILE.get(n, n))
                    if ch and (k.discrete or not ch.empty) and (n not in REPLAY or n in FILE_FIRST and tel.kind == 'skrtel'):
                        out.setdefault(n, tel.kind)
                if n in REPLAY and n not in out and car in self.full and getattr(self.full.car(car), REPLAY[n][0]) is not None:
                    out[n] = 'replay'
            self._have[car] = out
        return self._have[car]

    # ------------------------------------------------------------ one channel in one lap

    def _from_file(self, car, name, a, b, whole=False):
        """(t, v, Channel, kind, [(from, to)] with readings) of a..b, or the reason why there is none. From the
        .skrtel files, or from MoTeC's if they have clearly more of it (a tenth of a..b); the one with the most of a..b first, the others fill what it
        leaves free (a new file begins when the car comes out of its garage). whole: only one that has all of it."""
        tels = self.tel.get(car, ())
        if not tels:
            return 'no telemetry file for this car'
        src, use, why = IN_FILE.get(name, name), [], 'not in the telemetry file of this car'
        # 1. which files have the channel, and how much of a..b each has (its holes do not count)
        for tel in tels:
            if whole and tel.kind != 'skrtel':
                continue
            ch = tel.channels.get(src)
            if not ch:
                continue
            if ch.empty and not CHANNELS[name].discrete:
                why = 'always 0 in the file: rF2 does not give it for this car'
                continue
            inside = lambda rows: sum(max(0.0, min(b, q) - max(a, p)) for p, q in rows)
            cover = inside(tel.parts)
            if cover <= 0:
                why = 'the telemetry file does not cover this lap'
            elif not (whole and cover < b - a - .05):
                use.append((-round(cover - inside(tel.holes), 1), len(use), tel, ch))
        # 2. .skrtel or MoTeC, never both in one lap: their rates differ. MoTeC only with a tenth of a..b more: without
        # that a log with 0.05 s more of the lap took the place of a file with four times the readings (29 Dec 2026, a test)
        most = {k: min(b - a, -sum(u[0] for u in use if u[2].kind == k)) for k in ('skrtel', 'motec')}
        kind = 'motec' if most['motec'] > most['skrtel'] + (b - a) / 10 else 'skrtel'
        use = sorted((u for u in use if u[2].kind == kind), key=lambda u: u[:2])
        if use:
            why = 'the telemetry file does not cover this lap'
        # 3. fill a..b: free = what no file has given yet. Under 0.05 s nothing is looked for
        # (p, q) a part of the file, (x, y) a free stretch, (lo, hi) where both are: read, and what is left of (x, y) on either side stays
        # free. Lap 100 to 160, first file 120 to 200: read 120 to 160, free 100 to 120; the second file, 90 to 115, gives 100 to 115
        free, rows = [(a, b)], []
        for _, _, tel, ch in use:
            for p, q in tel.parts:
                for x, y in list(free):
                    lo, hi = max(p, x), min(q, y)
                    if hi - lo <= .05 and (lo, hi) != (x, y):
                        continue
                    try:
                        t, v = tel.get(src, lo, hi)
                    except (OSError, ValueError):          # moved or deleted since it was found, or on a drive that is gone
                        why = 'the telemetry file cannot be read any more'
                        continue
                    if ch.unit == 'C' and len(v):
                        v = np.where((v < ZERO) | (np.abs(v - WRAPPED) < .005 if kind == 'motec' else False), np.nan, v)
                        if np.isnan(v).all():
                            why = 'rF2 does not give it for this car'
                            continue
                    if len(t):
                        rows.append(((lo, hi), t, v, tel.kind, ch, [h for h in tel.holes if h[1] > lo and h[0] < hi]))
                        free.remove((x, y))
                        free += [(m, n) for m, n in ((x, lo), (hi, y)) if n - m > .05]
        if not rows:
            return why
        # 4. all of it in the order of time, and where there is nothing between two parts
        rows.sort(key=lambda r: r[0])
        parts = [r[0] for r in rows]
        gaps = [(p, q) for (_, p), (q, _) in zip(parts, parts[1:]) if q - p > .05] + [h for r in rows for h in r[5]]
        t, v = np.concatenate([r[1] for r in rows]), np.concatenate([r[2] for r in rows])
        once = np.r_[True, np.diff(t) > 0] if len(rows) > 1 else slice(None)       # two parts that touch both have the reading there
        return t[once], v[once], rows[0][4], rows[0][3], gaps

    def channel(self, car, lap, name):
        """dict(unit, src, step, t, d, v[, range]) or the reason why not. lap: from lapaxis. t: session time, d: metres round the
        lap, v: the values, all of one length, None = no value. src: 'replay' | 'skrtel' | 'motec'. step: holds until the next one.
        range: only for a scale that is always shown whole."""
        k = CHANNELS.get(name)
        if not k:
            return 'there is no such channel'
        a, b = lap['t0'], lap['t1']
        got = self._from_file(car, name, a, b, whole=name in REPLAY) if name not in REPLAY or name in FILE_FIRST else ''
        if isinstance(got, str):
            if name not in REPLAY:
                return got
            part = self.full.car(car).part(a, b)
            v = getattr(part, REPLAY[name][0])
            if v is None or not len(part.t):
                return 'not in this replay'
            t, v, unit, src, step, gaps, rate = np.asarray(part.t, float), np.asarray(v, float), REPLAY[name][1], 'replay', name == 'Gear', [], 0
        else:
            t, v, ch, src, gaps = got
            unit, step, rate = ch.unit, ch.discrete, ch.rate
        # the line is broken where the car was put somewhere else, and where there are no readings
        gaps = gaps + [j for j in self.axis.jumps(car) if a < j[1] and j[0] < b]
        t, v = _broken(t, v, step and src != 'replay', gaps, max(HOLE, 3 / rate if rate else 0))
        d = self.axis.dist(car, lap['lap'], t)
        ok = ~np.isnan(d)                                  # outside the lap: no place on it
        out = dict(unit=unit, src=src, step=bool(step), t=_nums(t[ok], 4), d=_nums(d[ok], 2), v=_nums(v[ok], 3))
        if k.range == FIXED:
            out['range'] = list(k.range)
        return out

    def trace(self, car, n, names):
        """The readings of lap n, None if the car has no such lap: dict(car, lap, t0, t1, time, whole, line, length, ch {name: channel()},
        missing {name: why not}, pos dict(t, d, x, z)). pos: the place at every record of the replay, for the time difference, the
        cursor and the driving lines (x, z: m, the game's axes); it is there also when no channel is. line: see lapaxis; without it the page gives no time difference."""
        lap = self.lap(car, n)
        if not lap:
            return None
        ch, missing = {}, {}
        for name in dict.fromkeys(names):
            got = self.channel(car, lap, name)
            if isinstance(got, str):
                missing[name] = got
            else:
                ch[name] = got
        t = np.asarray(self.full.car(car).part(lap['t0'], lap['t1']).t, float)
        d = self.axis.dist(car, n, t)
        ok = ~np.isnan(d)
        t, d = _broken(t[ok], d[ok], False, [j for j in self.axis.jumps(car) if lap['t0'] < j[1] and j[0] < lap['t1']], np.inf)      # only there: a hole says nothing against the place after it
        return dict(car=car, lap=n, t0=lap['t0'], t1=lap['t1'], time=lap['time'], whole=lap['whole'], line=lap['line'], length=self.axis.length, ch=ch, missing=missing,
                    pos=dict(t=_nums(t, 4), d=_nums(d, 2), **places(self.full.car(car), t, d)))


def places(c, t, d):
    """dict(x, z) for the rows t, d of `pos`: where the car c (fulltrace.Car) was, null where d is. By the time and not by the row, as
    _broken puts in rows of its own."""
    none = np.isnan(np.asarray(d, float))
    return {k: _nums(np.where(none, np.nan, np.interp(np.asarray(t, float), c.t, getattr(c, k))), 2) for k in ('x', 'z')} if len(c.t) and len(t) else dict(x=[], z=[])


def _nums(a, digits):
    """Rounded, for JSON. NaN is null: the line breaks there."""
    out = np.round(a, digits).tolist()
    for i in np.flatnonzero(np.isnan(a)).tolist():
        out[i] = None
    return out


def _broken(t, v, held, gaps, most):
    """An empty reading just after the last one before every gap [(from, to)], so that no line is drawn across it and no
    old value stays up. held: a value that holds until the next one; it is known up to the gap and again from its end.
    Else also wherever there is no reading for longer than `most`."""
    at, new_t, new_v = [], [], []                          # row before which a new one goes, its time, its value

    def put(i, x, y):
        at.append(i), new_t.append(x), new_v.append(y)
    for p, q in sorted(gaps):
        i, j = int(np.searchsorted(t, p, 'right')), int(np.searchsorted(t, q, 'left'))
        if not i or (i == len(t) and not held) or (held and q > t[-1]):
            continue
        if held and t[i - 1] < p:
            put(i, p, v[i - 1])
        # 0.0001 s after the last reading, not in the middle of the gap: the page would show the old value for half the gap
        put(i, (p if held else t[i - 1]) + 1e-4, np.nan)
        if j > i:                                          # readings in the gap itself, by another clock of the same file: they stay, each on its own
            put(j, t[j - 1] + 1e-4, np.nan)
        if held and (j == len(t) or t[j] > q):
            put(j, q, v[j - 1])
    if not held and len(t) > 1:
        for i in (np.flatnonzero(np.diff(t) > most) + 1).tolist():
            if i not in at:
                put(i, t[i - 1] + 1e-4, np.nan)
    if not at:
        return t, v
    t, v = np.r_[t, new_t], np.r_[v, new_v]
    i = np.argsort(t, kind='stable')
    return t[i], v[i]


class _Hot:
    """The hot lap that was chosen. Every choice makes a new one: an answer for an older choice is known by that (_read_hot)."""

    def __init__(self, ref):
        self.ref, self.state, self.why, self.readings = ref, 'load', '', None      # readings: hotlaps.GuestLap, once it is read
        self.here = isinstance(ref, dict) and 'path' not in ref                    # a lap of the open replay
        get = ref.get if isinstance(ref, dict) else lambda k: getattr(ref, k, None)
        self.info = dict(id='%s|%s' % (ref['car'], ref['lap']), car=ref['car'], lap=ref['lap'], name='', time=None, whole=True, src='this', date=None) if self.here else \
            dict(id=str(get('id')), car=None, lap=get('lap'), name=get('driver') or '', time=get('time'), whole=bool(get('whole')), src=get('kind'), date=_day(get('date')))

    def read(self, b, race):
        """The slow part. b: the Bundle, needed for a lap of the open replay only."""
        if not self.here:
            try:
                self.readings = hotlaps.read(race, self.ref)
            except hotlaps.Refused as e:
                return 'gone', str(e)
            self.info['time'] = self.info['time'] or self.readings.time      # rF2 gave none: from line to line, as for a lap of this race
            return 'ok', ''
        car, n = self.ref['car'], self.ref['lap']
        x = b.lap(car, n)
        if not x:
            return 'gone', 'this replay has no such lap'
        self.info.update(name=drivers.at(race, car, x['t1']), time=hotlaps.lap_time(x), whole=x['whole'])
        return 'ok', ''

    def static(self, cars):
        c = next((c for c in cars if c['id'] == self.info['car']), {})
        return dict(self.info, num=c.get('num') or '', colour=c.get('colour'), state=self.state, why=self.why)


def _day(d):
    """A date for the label: '2026-12-29'. d: seconds since 1970, a datetime, or a text that begins with it."""
    if d is None or d == '':
        return None
    return time.strftime('%Y-%m-%d', time.localtime(d)) if isinstance(d, (int, float)) else str(d)[:10]


class Telemetry:
    """Keeps the Bundle of the open race. Reads in a thread of its own and hands over in steps, see _read."""

    def __init__(self, feed, say=lambda s: None, changed=lambda: None):
        self.feed, self.say, self.changed = feed, say, changed      # say and changed are called on the reading thread
        self.b = None
        self.note = ''                                     # what it is doing, for the tab
        self._lock = threading.RLock()
        # _want: the race to read; _gen: goes up with every new wish, a reading thread of an older one ends itself;
        # _running: the _gen that is being read, or None; _needed: has anybody looked yet
        self._want, self._gen, self._running, self._needed = None, 0, None, False
        self._look, self._extra, self._thread = ([], [], None), [], None      # _look: (cars, corners, sections) for the page; _extra: files picked by hand
        self._car = None                                   # the one on camera, from the last tick
        self._events, self._rivals = [], None              # the passes and times side by side; who battles whom, once it is worked out
        # the hot lap, or None. Here and not in the Bundle: that one is replaced up to three times while a race is read
        self._hot, self._hot_thread = None, None

    # ------------------------------------------------------------ from the window

    def set_race(self, race, cars, corners, extra=(), events=(), sections=None):
        """Another replay was opened. cars: cars_of(), corners: [(metres, name)], extra: files picked by hand, events: Studio's
        list, for the car it is battling. sections: where the track's corners are, see bends; None: as they are found."""
        with self._lock:
            self._gen += 1
            self._events, self._rivals = list(events), None
            self._want, self._look, self._extra = race, (cars, corners, sections), list(extra)
            self.b, self.note, self._hot = None, '', None      # a hot lap was laid on the track of the race before
        self._start()

    def need(self):
        """Somebody looks at it: from now on every race that is opened is read."""
        self._needed = True
        self._start()
        self._start_hot()

    def set_hot(self, ref):
        """The lap to compare with: None, dict(car, lap) of the open race, or a hotlaps.Guest. The page is told at once that the old
        one is gone, and again when the new one is read. The next race begins without one."""
        with self._lock:
            self._hot = _Hot(ref) if ref is not None else None
            if self.b:
                self._publish(self.b)
        self._start_hot()

    def hot(self):
        """What static.hot says, for the tab. None: none chosen."""
        with self._lock:
            return self._hot and self._hot.static(self._look[0])

    def state(self):
        """For the helper: 'bad' = the readings cannot be had, 'read' = they are on their way (or nobody asked for them yet), 'ok'. Not
        whether every car's laps are worked out: that can take minutes, and the graphs do not wait for it."""
        with self._lock:
            return 'bad' if self.note.startswith('the telemetry could not') else 'read' if not self.b or (self._hot and self._hot.state == 'load') else 'ok'

    def set_look(self, cars, corners, sections=None):
        """Other numbers, colours, corner names or sections: the readings stay."""
        with self._lock:
            if (cars, corners, sections) == self._look:
                return
            self._look = cars, corners, sections
            if self.b:
                self._publish(self.b)

    def set_files(self, extra):
        """Files the user picked himself, besides the ones where the plugins write. Also looks again for new ones."""
        with self._lock:
            self._gen += 1
            self._extra = list(extra)
        self._start(again=True)

    def _start(self, again=False):
        with self._lock:
            if not self._needed or not self._want or self._running == self._gen or (self.b and not again):
                return
            self._running = self._gen
            args = self._gen, self._want, list(self._extra), self.b
            self._thread = threading.Thread(target=self._read, args=args, daemon=True)
            self._thread.start()                           # in here: two callers must not start the same one

    def stop(self):
        """The program closes: end what is being read, and wait a moment so that no half-made file stays behind."""
        with self._lock:
            self._gen += 1
            self._want = self._hot = None
        for x in (self._thread, self._hot_thread):
            if x:
                x.join(3)

    # ------------------------------------------------------------ the reading thread

    def _read(self, gen, race, extra, b):
        """b: the Bundle there is when only the files are looked for again, else None. Hands over up to three times: the replay's
        readings, then with the files, then with the laps of every car, so that nobody waits for the slowest part."""
        gone = lambda: gen != self._gen
        try:
            if not b:
                self._note(gen, 'reading the replay at its full rate…')

                def progress(x):
                    if gone():
                        raise Old()
                full = fulltrace.load(race['path'], progress)
                b = Bundle(race, full, lapaxis.LapAxis(race, full, rows=hotlaps.made_rows(race['path'])))      # rows: a replay Studio made has no crossings
                b.axis.length                              # worked out here: later nobody has to wait for it
                with self._lock:
                    events = self._events
                try:
                    who = moments.rivals(race, events)
                except Exception as e:                     # only this choice is lost, not the graphs
                    who = {}
                    self.say('telemetry: which cars battle could not be worked out (%s: %s)' % (type(e).__name__, e))
                with self._lock:
                    if gone():
                        return
                    self._rivals = who
                if not self._hand_over(gen, b):
                    return
            self._note(gen, 'looking for telemetry files of this race…')
            found = telfiles.find(race, b.full, extra=extra, stop=gone)
            if gone():
                return
            n = Bundle(race, b.full, b.axis)
            n.files, n.all_laps, n.refused, n.found = True, b.all_laps, list(found.refused), []
            for m in found:
                try:
                    m.tel.channels                         # looks through the file once, here and not while somebody waits
                except (OSError, ValueError) as e:         # gone since it was found: only this one
                    n.refused.append(m._replace(tel=None, cid=None, how='it cannot be read any more (%s)' % (getattr(e, 'strerror', None) or e)))
                    continue
                n.found.append(m)
                n.tel.setdefault(m.cid, []).append(m.tel)
            if not self._hand_over(gen, n):                # in a race of many hours the laps take minutes: the files are there before them
                return
            if not n.all_laps:                             # else only the files were looked for again
                self._note(gen, 'working out the laps of every car…')
                todo = list(n.full.cars)
                while todo:                                    # the one on camera first
                    if gone():
                        return
                    c = self._car if self._car in todo else todo[0]
                    todo.remove(c)
                    n.axis.laps(c)
                    time.sleep(.005)                       # lets the window and the overlay's clock have their turn
                b, n = n, Bundle(race, n.full, n.axis)
                n.tel, n.found, n.refused, n.files, n.all_laps, n._have = b.tel, b.found, b.refused, True, True, b._have
                if not self._hand_over(gen, n):
                    return
            self._note(gen, '')
            k = len({m.path for m in n.found})
            self.say('telemetry: %d cars at full rate from the replay, %s' % (len(n.full.cars), '%d telemetry file%s of this race' % (k, '' if k == 1 else 's') if k else 'no telemetry file of this race'))
        except Old:
            pass
        except Exception as e:                             # a replay that cannot be read must not leave "reading" up for good
            self._note(gen, 'the telemetry could not be read: %s' % (e or type(e).__name__))
            self.say('telemetry: %s: %s' % (type(e).__name__, e))
        finally:
            with self._lock:
                if self._running == gen:
                    self._running = None

    def _start_hot(self):
        with self._lock:
            if self._needed and not self._hot_thread and self._hot_due():
                self._hot_thread = threading.Thread(target=self._read_hot, daemon=True)
                self._hot_thread.start()

    def _hot_due(self):
        """Is there a hot lap to read, and can it be read now? With _lock held."""
        h = self._hot
        return bool(h and h.state == 'load' and self._want and (self.b or not h.here))

    def _read_hot(self):
        """Reads the hot lap, on a thread of its own: a file takes up to some seconds, and _read may be busy for minutes. One at a time:
        of several quick choices only the last one is read once the first is done."""
        while True:
            with self._lock:
                if not self._hot_due():
                    self._hot_thread = None                # under the lock: a choice that comes now starts a new one
                    return
                h, b, race = self._hot, self.b, self._want
            try:
                state = h.read(b, race)
            except Exception as e:                         # a file that is gone or damaged: only the hot lap is lost
                state = 'gone', 'it could not be read (%s)' % (getattr(e, 'strerror', None) or e or type(e).__name__)
                self.say('telemetry: the hot lap: %s: %s' % (type(e).__name__, e))
            with self._lock:
                if self._hot is not h:                     # another choice or another race meanwhile
                    continue
                h.state, h.why = state
                if self.b:
                    self._publish(self.b)
            self.changed()

    def _note(self, gen, text):
        with self._lock:
            if gen != self._gen:
                return
            self.note = text
        self.changed()

    def _hand_over(self, gen, b):
        with self._lock:
            if gen != self._gen:
                return False
            self._publish(b)
        self._start_hot()                                  # one of this race waited for its laps
        self.changed()
        return True

    def _publish(self, b):
        """Puts b in place and tells the page. With _lock held."""
        cars, corners, sections = self._look
        s = dict(race=b.id, track=b.race['track'], length=b.axis.length, corners=[dict(name=n, d=d) for d, n in corners],
                 cars=[c for c in cars if c['id'] in b.full])
        s['rivals'] = {str(c): rows for c, rows in (self._rivals or {}).items() if c in b.full}
        if b.all_laps:
            s['laps'] = {str(c): [[x['lap'], x['t0'], x['t1']] for x in b.axis.laps(c)] for c in b.full.cars}
        s['hot'] = self._hot.static(cars) if self._hot else None
        s['shape'] = bends.shape(b.race.get('tmap'), sections)
        b.rev, b.static = self.feed.static_pair[0] + 1, s
        self.b = b                                         # first the readings, then the page is told of them
        self.feed.static_pair = b.rev, dict(s, rev=b.rev)

    # ------------------------------------------------------------ from the server's threads

    def trace(self, rev, car, lap, names):
        """Raises Old when the question is about another race or an older Bundle: the page asks again."""
        b = self.b
        if not b or rev != b.rev:
            raise Old()
        return b.trace(car, lap, names)

    def trace_hot(self, rev, id_, names):
        """The readings of the hot lap of another session. None: that is not the hot lap (any more). There is no way from here to a
        lap of the open race: the thin line would be the lap that is played, and nobody would see it."""
        if any(n not in CHANNELS for n in names):          # only the channels of the list
            raise Unknown()
        with self._lock:
            b, h = self.b, self._hot
        if not b or rev != b.rev:
            raise Old()
        if not h or h.here or h.info['id'] != id_ or h.state == 'gone':
            return None
        if h.state == 'load':
            raise Old()                                    # asked again
        x = h.readings.trace(list(dict.fromkeys(names)))
        return dict(x, car=None, ch={n: c for n, c in x['ch'].items() if n in names}, missing={n: w for n, w in x['missing'].items() if n in names})

    def tick(self, t, car, rate, play=None):
        """None while nothing is read yet. car: the one on camera or None, rate: 1 = the replay runs at normal speed. play: the hot
        lap that Studio plays, see the top; it is not changed."""
        b = self.b
        if not b:
            return None
        self._car = car
        lap = b.axis.lap_at(car, t) if car is not None and car in b.full else None
        # what still has to be worked out is left out: a tick that waits for it would stop the page's clock
        cars = b.full.cars if b.all_laps else [car] if lap and b.axis.ready(car) else []
        best = lambda t: {str(c): n for c in cars for n in [b.best(c, t)] if n}
        if play:
            # the best laps as they were in that lap: after the line it may be the best itself, and the difference would go (.05: also when t1 is rounded)
            play = dict(play, best=best(min(max(t, play['t0']), play['t1'] - .05) if play['there'] else play['t0']))
        return dict(t=round(t, 3), rate=rate, focus=car, lap=lap, best=best(t), play=play)


def file_line(m):
    """One line about a file for the list in the tab."""
    kind = 'MoTeC' if m.path.lower().endswith('.ld') else 'SkrTelemetry'
    return '%s  (%s)' % (os.path.basename(m.path), kind)
