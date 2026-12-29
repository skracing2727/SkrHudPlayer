"""What the telemetry page shows: the readings of one lap of one car, from the replay at its full rate and from the
telemetry files that belong to it, all over the one lap distance of lapaxis. No Qt in here.

    T = Telemetry(feed)                    feed: overlayserver.Feed, the telemetry page's own
    T.set_race(race, cars, corners)        nothing is read before somebody needs it: T.need(), called when a page
                                           connects or the tab is opened
    T.trace(rev, car, lap, names)          what /telemetry/trace answers (None: no such lap; Old: another race by now)
    T.tick(t, car, rate)                   what the page gets ten times a second

WHERE A CHANNEL COMES FROM. The replay has six of them for EVERY car, 40 to 100 times a second. The plugin's own file
has the same pedals exactly instead of in 64 steps, so it goes first where it covers the whole lap; a MoTeC log has
them 10 times a second and is never used for these. Everything else only the files have.
"Throttle" and "Brake" are what the car gets, with rF2's own blips and lifts: that is what the replay has, so two cars can
be compared. What the foot does (28 Dec 2026: MoTeC's "Throttle Pos" is that too) is "Throttle Pedal" and "Brake Pedal".

Everything that belongs to one race is one Bundle, exchanged as a whole: a page never gets the readings of one race
under the laps of another."""
import os
import threading
import time
from collections import OrderedDict

import numpy as np

import drivers
import fulltrace
import lapaxis
import moments
import telfiles

REPLAY = {'Speed': ('speed', 'km/h'), 'Gear': ('gear', ''), 'Throttle': ('throttle', '%'), 'Brake': ('brake', '%'), 'Steering': ('steer', '%'), 'Engine RPM': ('rpm', 'rpm')}
FILE_FIRST = ('Throttle', 'Brake', 'Steering', 'Engine RPM')      # Speed is only stored 25 times a second there, and Gear is the same
IN_FILE = {'Throttle': 'Throttle Filtered', 'Brake': 'Brake Filtered', 'Steering': 'Steering Filtered', 'Throttle Pedal': 'Throttle', 'Brake Pedal': 'Brake'}


def _shown():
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
    def __init__(self, race, full, axis):
        self.race, self.full, self.axis = race, full, axis
        self.id = '%s|%s' % (race.get('path'), race.get('length'))
        self.tel, self.found, self.refused = {}, (), ()      # car -> [TelFile]; the matches; those of this track that are not of this race
        self.rev, self.static, self.all_laps, self.files = 0, None, False, False      # files: they were looked for
        self._best, self._have = {}, {}

    def lap(self, car, n):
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
        """{channel: 'replay' | 'skrtel' | 'motec'}: what there is for this car. A value that is always 0 is not counted."""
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
        most = {k: min(b - a, -sum(u[0] for u in use if u[2].kind == k)) for k in ('skrtel', 'motec')}
        kind = 'motec' if most['motec'] > most['skrtel'] + (b - a) / 10 else 'skrtel'
        use = sorted((u for u in use if u[2].kind == kind), key=lambda u: u[:2])
        if use:
            why = 'the telemetry file does not cover this lap'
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
        rows.sort(key=lambda r: r[0])
        parts = [r[0] for r in rows]
        gaps = [(p, q) for (_, p), (q, _) in zip(parts, parts[1:]) if q - p > .05] + [h for r in rows for h in r[5]]
        t, v = np.concatenate([r[1] for r in rows]), np.concatenate([r[2] for r in rows])
        once = np.r_[True, np.diff(t) > 0] if len(rows) > 1 else slice(None)       # two parts that touch both have the reading there
        return t[once], v[once], rows[0][4], rows[0][3], gaps

    def channel(self, car, lap, name):
        """dict(unit, src, step, t, d, v[, range]) or the reason why not."""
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
        gaps = gaps + [j for j in self.axis.jumps(car) if a < j[1] and j[0] < b]
        t, v = _broken(t, v, step and src != 'replay', gaps, max(HOLE, 3 / rate if rate else 0))
        d = self.axis.dist(car, lap['lap'], t)
        ok = ~np.isnan(d)                                  # outside the lap: no place on it
        out = dict(unit=unit, src=src, step=bool(step), t=_nums(t[ok], 4), d=_nums(d[ok], 2), v=_nums(v[ok], 3))
        if k.range == FIXED:
            out['range'] = list(k.range)
        return out

    def trace(self, car, n, names):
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
        return dict(car=car, lap=n, t0=lap['t0'], t1=lap['t1'], time=lap['time'], whole=lap['whole'], length=self.axis.length, ch=ch, missing=missing,
                    pos=dict(t=_nums(t, 4), d=_nums(d, 2)))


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
    at, new_t, new_v = [], [], []

    def put(i, x, y):
        at.append(i), new_t.append(x), new_v.append(y)
    for p, q in sorted(gaps):
        i, j = int(np.searchsorted(t, p, 'right')), int(np.searchsorted(t, q, 'left'))
        if not i or (i == len(t) and not held) or (held and q > t[-1]):
            continue
        if held and t[i - 1] < p:
            put(i, p, v[i - 1])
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


class Telemetry:
    """Keeps the Bundle of the open race. Reads in a thread of its own and hands over in two steps: first what the replay
    has, then the laps of every car and the telemetry files."""

    def __init__(self, feed, say=lambda s: None, changed=lambda: None):
        self.feed, self.say, self.changed = feed, say, changed      # say and changed are called on the reading thread
        self.b = None
        self.note = ''                                     # what it is doing, for the tab
        self._lock = threading.RLock()
        self._want, self._gen, self._running, self._needed = None, 0, None, False
        self._look, self._extra, self._thread = ([], []), [], None
        self._car = None                                   # the one on camera, from the last tick
        self._events, self._rivals = [], None              # the passes and times side by side; who battles whom, once it is worked out

    # ------------------------------------------------------------ from the window

    def set_race(self, race, cars, corners, extra=(), events=()):
        with self._lock:
            self._gen += 1
            self._events, self._rivals = list(events), None
            self._want, self._look, self._extra = race, (cars, corners), list(extra)
            self.b, self.note = None, ''
        self._start()

    def need(self):
        """Somebody looks at it: from now on every race that is opened is read."""
        self._needed = True
        self._start()

    def set_look(self, cars, corners):
        """Other numbers, colours or corner names: the readings stay."""
        with self._lock:
            if (cars, corners) == self._look:
                return
            self._look = cars, corners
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
            self._want = None
        if self._thread:
            self._thread.join(3)

    # ------------------------------------------------------------ the reading thread

    def _read(self, gen, race, extra, b):
        gone = lambda: gen != self._gen
        try:
            if not b:
                self._note(gen, 'reading the replay at its full rate…')

                def progress(x):
                    if gone():
                        raise Old()
                full = fulltrace.load(race['path'], progress)
                b = Bundle(race, full, lapaxis.LapAxis(race, full))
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
                    time.sleep(.005)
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
        self.changed()
        return True

    def _publish(self, b):
        cars, corners = self._look
        s = dict(race=b.id, track=b.race['track'], length=b.axis.length, corners=[dict(name=n, d=d) for d, n in corners],
                 cars=[c for c in cars if c['id'] in b.full])
        s['rivals'] = {str(c): rows for c, rows in (self._rivals or {}).items() if c in b.full}
        if b.all_laps:
            s['laps'] = {str(c): [[x['lap'], x['t0'], x['t1']] for x in b.axis.laps(c)] for c in b.full.cars}
        b.rev, b.static = self.feed.static_pair[0] + 1, s
        self.b = b                                         # first the readings, then the page is told of them
        self.feed.static_pair = b.rev, dict(s, rev=b.rev)

    # ------------------------------------------------------------ from the server's threads

    def trace(self, rev, car, lap, names):
        b = self.b
        if not b or rev != b.rev:
            raise Old()
        return b.trace(car, lap, names)

    def tick(self, t, car, rate):
        b = self.b
        if not b:
            return None
        self._car = car
        lap = b.axis.lap_at(car, t) if car is not None and car in b.full else None
        # what still has to be worked out is left out: a tick that waits for it would stop the page's clock
        cars = b.full.cars if b.all_laps else [car] if lap and b.axis.ready(car) else []
        best = {str(c): n for c in cars for n in [b.best(c, t)] if n}
        return dict(t=round(t, 3), rate=rate, focus=car, lap=lap, best=best)


def file_line(m):
    """One line about a file for the list in the tab."""
    kind = 'MoTeC' if m.path.lower().endswith('.ld') else 'SkrTelemetry'
    return '%s  (%s)' % (os.path.basename(m.path), kind)
