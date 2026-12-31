"""Telemetry files of the user's own car: .skrtel (SkrTelemetry plugin) and MoTeC .ld (MotecPlugin), and which
of them belong to a replay.

    tel = read(path)                      a TelFile on its own clock
    found = find(race, full)              [Match] of the files that belong to this replay; found.refused = the others
                                          of this track (and every picked one) with the reason
    t, v = found[0].tel.get('Brake Temp FL', t0, t1)          on the replay's clock

Which file belongs to which car is decided by what is IN the files, never by their names, folders or dates:
the car must have been at the same place at the same time. Checked 28 Dec 2026 with 159 replays against 766
.skrtel files: 178 belong together, none to two replays; the right car is 0.01 m away in the middle (0.09 m at
the worst, 0.002 m with the full-rate data), the next one 20 m or more. The names do not even agree: a replay
says "Wanneroo Park" where the plugin wrote "Barbagallo".
A MoTeC log has the places too, but no session time: that is found from its crossings of the line. There was no
replay with one, so 404 real logs were tried against stand-in races made of the .skrtel stints of their track:
197 placed, none on a wrong car, and all refused once the right car was taken out; 127 never cross the line and
cannot be placed.

Channels are handed out from a list (CHANNELS). What is not on it is only counted.

WORDS used below
  own clock   the time in the file: rF2's session time in a .skrtel, seconds since the log began in a .ld
  shift       replay time minus own clock: at most CLOCK for a .skrtel, anything for a .ld
  piece       a stretch of a file in which its clock only goes forward (a restarted session can begin a second one)
  part        a stretch in which the file and one car of the replay agree; a matched TelFile has values only there
  sketch      a file cut down to one place a second; the index on disk keeps it, so that hundreds of files can be compared
              with a race without opening them
  p           the rows of a sketch, n x 5: own time, x, z (m, the game's axes), km/h, number of the piece
  line        a crossing of the start/finish line
  cid         the car's number in the replay (its slot)

Used by teltrace.py: find() on its reading thread, get() also on the web server's threads; and by hotlaps.py. No Qt in here.
"""
import ctypes
import os
import pickle
import re
import struct
import sys
import threading
import time
from collections import OrderedDict, namedtuple
from concurrent.futures import ThreadPoolExecutor

import numpy as np

import ldfile
import skrtel

HERE = os.path.dirname(sys.executable) if getattr(sys, 'frozen', False) else os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
INDEX = os.path.join(HERE, 'work', 'telindex.pkl')      # what find() needs of every file; safe to delete
INDEX_VERSION = 1
WHEELS = ('FL', 'FR', 'RL', 'RR')

# ---- what may be shown -----------------------------------------------------------------------------------------

Kind = namedtuple('Kind', 'unit group range discrete')
CHANNELS = OrderedDict()            # name -> Kind. range: fixed ends for a graph's y axis, None = by the values


def _allow(group, *rows):
    """rows: (name, unit, range[, 1 = holds its value until the next one]). A name with ' *' at its end stands for four, one for each wheel."""
    for name, unit, rng, *step in rows:
        for w in WHEELS if name.endswith(' *') else ('',):
            CHANNELS[name[:-1] + w if w else name] = Kind(unit, group, rng, bool(step))


# The names and units are those of the .skrtel. The telemetry page takes only the range (0, 100), see teltrace.FIXED: every other
# scale is by the values, so the other ranges here have no effect now.
_allow('Driver', ('Speed', 'km/h', (0, 350)), ('Throttle', '%', (0, 100)), ('Brake', '%', (0, 100)), ('Clutch', '%', (0, 100)),
       ('Steering', '%', (-100, 100)), ('Gear', '', (-1, 8), 1), ('Throttle Filtered', '%', (0, 100)), ('Brake Filtered', '%', (0, 100)),
       ('Steering Filtered', '%', (-100, 100)), ('Steering Torque', 'Nm', None), ('Steering Range', 'deg', None),
       ('Speed Limiter', '', (0, 1), 1), ('Rear Flap', '', (0, 1), 1))
_allow('Engine', ('Engine RPM', 'rpm', None), ('Engine Max RPM', 'rpm', None), ('Engine Torque', 'Nm', None), ('Clutch RPM', 'rpm', None),
       ('Turbo Boost', 'kPa', None), ('Water Temp', 'C', None), ('Oil Temp', 'C', None), ('Overheating', '', (0, 1), 1))
_allow('Tyres', ('Tyre Temp Inner *', 'C', None), ('Tyre Temp Centre *', 'C', None), ('Tyre Temp Outer *', 'C', None), ('Tyre Carcass Temp *', 'C', None),
       ('Tyre Layer Temp Inner *', 'C', None), ('Tyre Layer Temp Centre *', 'C', None), ('Tyre Layer Temp Outer *', 'C', None),
       ('Tyre Pressure *', 'kPa', None), ('Tyre Load *', 'N', None), ('Tyre Deflection *', 'mm', None), ('Grip Fract *', '', (0, 1)), ('Wheel Speed *', 'rad/s', None),
       ('Lat Patch Vel *', 'm/s', None), ('Long Patch Vel *', 'm/s', None), ('Lat Ground Vel *', 'm/s', None), ('Long Ground Vel *', 'm/s', None),
       ('Surface *', '', None, 1), ('Flat *', '', (0, 1), 1))
_allow('Brakes', ('Brake Temp *', 'C', None), ('Brake Pressure *', '%', (0, 100)), ('Rear Brake Bias', '%', None))
_allow('Suspension', ('Susp Defl *', 'mm', None), ('Susp Force *', 'N', None), ('Ride Height *', 'mm', None), ('Front 3rd Defl', 'mm', None), ('Rear 3rd Defl', 'mm', None),
       ('Front Ride Height', 'mm', None), ('Rear Ride Height', 'mm', None), ('Front Wing Height', 'mm', None), ('Camber *', 'deg', None), ('Toe *', 'deg', None))
_allow('Forces', ('G Lat', 'G', (-4, 4)), ('G Long', 'G', (-4, 4)), ('G Vert', 'G', (-4, 4)), ('Yaw Rate', 'deg/s', None), ('Pitch Rate', 'deg/s', None),
       ('Roll Rate', 'deg/s', None), ('Drag', 'N', None), ('Front Downforce', 'N', None), ('Rear Downforce', 'N', None), ('Lat Force *', 'N', None), ('Long Force *', 'N', None))
_allow('Position', ('Pos X', 'm', None), ('Pos Y', 'm', None), ('Pos Z', 'm', None), ('Lap Number', '', None, 1), ('Sector', '', (0, 2), 1), ('In Pit Lane', '', (0, 1), 1),
       ('Path Lateral', 'm', None), ('Track Edge', 'm', None), ('Place', '', None, 1))

# MoTeC's name -> ours. What is not here and not the same name is not handed out. (Its GPS channels are not degrees but the
# place in the game's metres, see ldfile.DEGREE.)
CANON = {'Ground Speed': 'Speed', 'Throttle Pos': 'Throttle', 'Brake Pos': 'Brake', 'Clutch Pos': 'Clutch', 'G Force Lat': 'G Lat', 'G Force Long': 'G Long',
         'G Force Vert': 'G Vert', 'Eng Oil Temp': 'Oil Temp', 'Eng Water Temp': 'Water Temp', 'Eng Overheating': 'Overheating', 'Steering Shaft Torque': 'Steering Torque',
         'Turbo Boost Pressure': 'Turbo Boost', 'Front 3rd Pos': 'Front 3rd Defl', 'Rear 3rd Pos': 'Rear 3rd Defl', 'GPS Longitude': 'Pos X', 'GPS Latitude': 'Pos Z'}
CANON_WHEEL = ((re.compile(r'^Tyre Temp (FL|FR|RL|RR) (Outer|Inner|Centre|Center)$'), lambda m: 'Tyre Temp %s %s' % (m[2].replace('Center', 'Centre'), m[1])),
               (re.compile(r'^Susp Pos (FL|FR|RL|RR)$'), lambda m: 'Susp Defl ' + m[1]),
               (re.compile(r'^Wheel Rot Speed (FL|FR|RL|RR)$'), lambda m: 'Wheel Speed ' + m[1]))
KELVIN_UP_TO = (26, 11, 13, 1)      # the plugin wrote brake temperatures in Kelvin up to this version, under the unit C:
                                    # 273.1 above MoTeC's log of the same stint on all four wheels


def canon(name):
    """The name used here for a channel of a MoTeC log; an unknown one stays as it is."""
    if name in CANON:
        return CANON[name]
    for rx, to in CANON_WHEEL:
        m = rx.match(name)
        if m:
            return to(m)
    return name


# One channel of one file. rate: values a second, over the whole file; empty: rF2 gives nothing for this car, see _nothing;
# discrete: the value holds until the next one (drawn in steps). The rest as in Kind.
Channel = namedtuple('Channel', 'name unit rate empty discrete group range')
ZERO = -273.0                       # C: absolute zero is not a temperature, rF2 gives it for a tyre the car does not model ...
WRAPPED = 1037.58                   # ... and MoTeC's log cannot hold it: (-273.15 - 594) * 50 runs over its 16 bits and comes out as this


def _nothing(name, k, v, kind):
    """Is this all a channel ever says, and does it mean that rF2 does not give it for the car? 0 is; the brake bias that
    nobody touched, 40 % in the whole race, is a reading."""
    return v != v or v == 0 or (k.unit == 'C' and (v < ZERO or kind == 'motec' and abs(v - WRAPPED) < .005)) or (name == 'Turbo Boost' and abs(v - 101.3) < .5)      # the air outside: no turbo


# ---- one file --------------------------------------------------------------------------------------------------

def _pieces(t):
    """[(first row, last row)]: where the clock runs on without stepping back (a restarted session)."""
    if not len(t):
        return []
    cut = np.flatnonzero(np.diff(t) < 0) + 1
    return list(zip([0, *cut.tolist()], [*(cut - 1).tolist(), len(t) - 1]))


HOLE = .5             # s without a row in the file: longer is a hole. Measured 29 Dec 2026: 2 of 178 matched files have one (up to 8.55 s)


# The two sources give TelFile the same things: kind, track, vehicle, driver, total (how many channels the file has), pieces and
# holes [(from, to)] on the own clock, names(), count(name), and column(name, piece) in the unit and with the sign of CHANNELS;
# for hotlaps.py also began() (when the file was begun, s since 1970, None = not known) and laps(piece).

class _SkrSource:
    kind = 'skrtel'

    def __init__(self, path):
        self.f = f = skrtel.SkrTel(path)
        self.track, self.vehicle, self.driver = f.track, f.vehicle, f.driver
        self.where = {n: g for g in (skrtel.SCORING, skrtel.CAR) for n, _ in f.names.get(g, ())}      # channel -> its group; the car's own wins if both have it
        self.total = sum(len(v) for v in f.names.values())
        self.units = {n: u for v in f.names.values() for n, u in v}
        t = f.times()
        if not len(t):
            raise ValueError('no telemetry in the file')
        self.pieces = [(float(t[a]), float(t[b])) for a, b in _pieces(t)]
        self.rows = _pieces(t)                       # the same pieces as row numbers
        self.holes = [(float(t[i]), float(t[i + 1])) for i in np.flatnonzero(np.diff(t) > HOLE)]      # nothing was written: a held value is not known there either
        self.kelvin = tuple(int(n) for n in re.findall(r'\d+', f.plugin)[:4]) <= KELVIN_UP_TO

    def names(self):
        return self.where

    def count(self, name):
        return self.f.count(name, self.where[name])

    def column(self, name, piece):
        """(times, values, holds) of one piece of the clock, every value at its own time."""
        g = self.where[name]
        row, v, holds = self.f.column(name, g)
        t = self.f.times(g)
        if g == skrtel.CAR:
            # row: at which rows of the group the channel has a value; only those of this piece
            a, b = self.rows[piece]
            i, j = np.searchsorted(row, (a, b + 1))
            if holds and i and (i == len(row) or row[i] > a):      # the value that holds as the piece begins
                t = np.r_[t[a], t[row[i:j]]]
                v = v[i - 1:j]
            else:
                t, v = t[row[i:j]], v[i:j]
        else:
            # Scoring runs over the same times again after a restart, the car's own rows only go on once the
            # clock is past where it had been: the scoring rows that belong to them are those that reach further.
            # (A car's clock that steps back itself, no plugin did so yet: then each piece has its own run of scoring.)
            runs = _pieces(t)
            t = t[row]
            if len(self.rows) > 1 and len(runs) == len(self.rows):
                i, j = np.searchsorted(row, (runs[piece][0], runs[piece][1] + 1))
                t, v = t[i:j], v[i:j]
            i = np.flatnonzero(np.r_[True, t[1:] > np.maximum.accumulate(t)[:-1]]) if len(t) else np.zeros(0, int)
            i = i[(t[i] >= self.pieces[piece][0]) & (t[i] <= self.pieces[piece][1])]
            t, v = t[i], v[i]
        if self.kelvin and name.startswith('Brake Temp '):
            v = v - 273.15
        elif name == 'Turbo Boost' and not self.units[name]:
            v = v / 1000.0                      # written in Pa, without a unit
        return t, v, holds

    def began(self):
        with open(self.f.path, 'rb') as f:
            return skrtel.HDR.unpack(f.read(skrtel.HDR.size))[8] or None

    def track_length(self):
        """rF2's own length of the lap, m, or None."""
        v = self.column('Track Length', 0)[1] if 'Track Length' in self.where else ()
        return float(np.median(v)) if len(v) and np.median(v) > 0 else None

    def laps(self, piece):
        """[dict(n, t0, t1, time, s1, s2, s3, valid, starts, ends, green)] of one piece: where rF2's "Lap Start ET" changes, a lap begins at
        the time it then has. n: "Lap Number" + 1, because that counts the laps done; read at the change, not before it. time: "Last Lap"
        in the second after the end (written 5 times a second), None = not counted; valid None: the file ends before it says so.
        starts, ends: at such a change; the first piece of a stint has no start, the last one no end. green: lap 1 of a race.
        A race has two rows with number 1, before the green light and after it: the first is no lap and is left out
        (Albi, 29 Dec 2026: at 168.61 s the start changes to 176.86, the number stays 0)."""
        a, b = self.pieces[piece]
        if not all(n in self.where for n in ('Lap Start ET', 'Lap Number')):
            return []
        (t, start, _), (tn, num, _) = self.column('Lap Start ET', piece), self.column('Lap Number', piece)
        if not len(t) or not len(tn):
            return []
        said = {n: self.column(n, piece)[:2] if n in self.where else (np.zeros(0),) * 2 for n in ('Last Lap', 'Cur S1', 'Cur S2')}

        def last(name, x, y):                       # the last thing the channel says after x, up to y
            q, v = said[name]
            i, j = np.searchsorted(q, (x, y), 'right')
            return float(v[j - 1]) if j > i else None
        i = np.flatnonzero(np.r_[True, np.diff(start) != 0])
        n = [int(num[max(np.searchsorted(tn, t[k], 'right') - 1, 0)]) + 1 for k in i]
        out = []
        for k, at in enumerate(i):
            ends = k + 1 < len(i)
            if ends and n[k] == n[k + 1] == 1:
                continue
            t0, t1 = float(start[at]) if k else a, float(start[i[k + 1]]) if ends else b
            time = last('Last Lap', t1, t1 + 1) if ends else None
            # rF2 writes it up to 0.2 s after the crossing: a file that ends just then can still have the time of the lap before
            if time and b < t1 + .5 and abs(time - (t1 - t0)) > .01:
                time = None
            # the two sectors as rF2 shows them in the lap: the time at the first line, and at the second (both from the start of the lap)
            s1, s2 = (last(x, t0 + 1, t1) for x in ('Cur S1', 'Cur S2'))
            s1, s2 = (x if x and x > 0 else None for x in (s1, s2))
            won = time is not None and time > 0
            out.append(dict(n=n[k], t0=t0, t1=t1, time=time if won else None, s1=s1, s2=s2 - s1 if s1 and s2 else None, s3=time - s2 if won and s2 else None,
                            valid=False if not ends else None if time is None else won, starts=k > 0, ends=ends, green=k > 0 and n[k] == n[k - 1] == 1))
        return out


class _LdSource:
    """One piece and no holes: a MoTeC log has a value at every step from its first to its last."""
    kind = 'motec'

    def __init__(self, path):
        self.f = f = ldfile.LdFile(path)
        self.track, self.vehicle, self.driver = f.track, f.vehicle, f.driver
        self.where = {canon(n): n for n in f.channels if n != 'Beacon'}
        self.total = len(self.where)
        if not self.where or f.duration <= 0:
            raise ValueError('no telemetry in the file')
        self.pieces, self.holes = [(0.0, f.duration)], []

    def names(self):
        return self.where

    def count(self, name):
        return self.f.channels[self.where[name]][2]

    def column(self, name, piece):
        n = self.where[name]
        v = self.f.values(n)
        # To the sign and unit of the .skrtel, checked on stints logged both ways.
        if name == 'G Long' or name.startswith('Wheel Speed '):
            v = -v
        elif name.startswith(('Camber ', 'Toe ')) and self.f.channels[n][0] == 'rad':
            v = np.degrees(v)
        elif n.startswith('GPS '):
            v = v * ldfile.DEGREE
        return np.arange(len(v)) / float(self.f.rate(n)), v, False

    def began(self):
        try:
            return time.mktime(time.strptime(self.f.date + ' ' + self.f.time, '%d/%m/%Y %H:%M:%S'))
        except (ValueError, OverflowError):
            return None

    def track_length(self):
        return None


def source(path):
    """The file as one of the two. ValueError or OSError when it cannot be read."""
    return (_SkrSource if path.lower().endswith('.skrtel') else _LdSource)(path)


class TelFile:
    """kind 'skrtel' | 'motec', track, vehicle, driver as the file says; t0, t1 on the file's own clock; channels
    {name: Channel}; held_back = how many of its channels are not handed out. parts: [(from, to)], the times get()
    has values for (session time after matching; before that the file's own clock)."""

    def __init__(self, path, src=None, shift=0.0, parts=None):
        self.path, self.shift = path, shift
        self._src = s = src or source(path)
        self.kind, self.track, self.vehicle, self.driver = s.kind, s.track, s.vehicle, s.driver
        self.t0, self.t1 = min(a for a, _ in s.pieces), max(b for _, b in s.pieces)
        self._parts = sorted(parts if parts is not None else [(a, b, k) for k, (a, b) in enumerate(s.pieces)])      # own clock, and which piece
        self.parts = [(a + shift, b + shift) for a, b, _ in self._parts]
        self.holes = [(a + shift, b + shift) for a, b in s.holes]
        self.held_back = s.total - sum(n in CHANNELS for n in s.names())
        self.damaged = []
        self._lock, self._kept, self._channels = threading.Lock(), OrderedDict(), None      # _kept: (name, piece) -> column, the last used at the end

    def matched(self, shift, parts):
        """The same file on the replay's clock. parts: [(from, to, piece)] on the file's own clock."""
        t = TelFile(self.path, self._src, shift, parts)
        t._channels, t.damaged = self._channels, self.damaged
        return t

    def _column(self, name, piece):
        """The source's column, kept in memory up to 48 MB a file: a page asks for the same few channels lap after lap."""
        with self._lock:
            c = self._kept.get((name, piece))
            if c is None:
                c = self._kept[name, piece] = self._src.column(name, piece)
                while len(self._kept) > 1 and sum(t.nbytes + v.nbytes for t, v, _ in self._kept.values()) > 48 << 20:
                    self._kept.popitem(last=False)
            else:
                self._kept.move_to_end((name, piece))
            return c

    @property
    def channels(self):
        """Every channel that may be shown, in the order of CHANNELS. Reads each of them once (whether it ever
        changes is not in the file); after that it is kept. A damaged one is left out and named in `damaged`."""
        if self._channels is None:
            out, long = {}, max(sum(b - a for a, b in self._src.pieces), 1e-9)
            for name, k in CHANNELS.items():
                if name in self._src.names():
                    empty, holds, first = True, False, None
                    try:
                        for p in range(len(self._src.pieces)):
                            _, v, holds = self._src.column(name, p)
                            if len(v):
                                first = v[0] if first is None else first
                                empty = empty and bool(np.all((v == first) | np.isnan(v)))
                    except ValueError:
                        self.damaged.append(name)
                        continue
                    empty = empty and (first is None or _nothing(name, k, float(first), self.kind))
                    out[name] = Channel(name, k.unit, self._src.count(name) / long, empty, bool(holds or k.discrete), k.group, k.range)
            self._channels = out
        return self._channels

    def get(self, name, t0=None, t1=None):
        """(times, values), float64: every value the file has from t0 to t1, at its own time, nothing in between
        made up. A channel whose value HOLDS until the next one (Channel.discrete) also gets the value it had at
        t0 and at t1, at just those times: a full-throttle straight has no value of its own for seconds.
        Outside `parts` there is nothing."""
        if name not in CHANNELS or name not in self._src.names():
            raise KeyError(name)
        out = []
        for a, b, piece in self._parts:
            a = a if t0 is None else max(a, t0 - self.shift)
            b = b if t1 is None else min(b, t1 - self.shift)
            if b < a:
                continue
            t, v, holds = self._column(name, piece)
            i, j = np.searchsorted(t, a), np.searchsorted(t, b, side='right')
            x, y = t[i:j], v[i:j]
            if (holds or CHANNELS[name].discrete) and j:
                if i and (i == j or x[0] > a):
                    x, y = np.r_[a, x], np.r_[v[i - 1], y]
                if x[-1] < b:
                    x, y = np.r_[x, b], np.r_[y, y[-1]]
            out.append((x + self.shift, y))
        if not out:
            return np.zeros(0), np.zeros(0)
        return np.concatenate([x for x, _ in out]), np.concatenate([y for _, y in out])


def read(path):
    """A TelFile. ValueError (with a reason to show) or OSError when it cannot be read."""
    try:
        return TelFile(path)
    except (struct.error, IndexError, KeyError, ArithmeticError) as e:
        raise ValueError('the file is damaged') from e


# ---- the index -------------------------------------------------------------------------------------------------

def _sketch(path):
    """What find() needs of a file: where the car was once a second. {kind, p (n x 5: own time, x, z, km/h, piece),
    pieces, lines (MoTeC: crossings of the line, own time), back (scoring stepped back: a restart), t0, t1, track} or {error},
    with now=True when it could only not be opened at this moment (another program has it)."""
    try:
        src = source(path)
        out = dict(kind=src.kind, pieces=src.pieces, track=src.track, lines=None, back=0)
        rows = []
        for k in range(len(src.pieces)):
            if not all(n in src.names() for n in ('Speed', 'Pos X', 'Pos Z')):
                raise ValueError('it does not say where the car was')
            t, v, _ = src.column('Speed', k)
            if not len(t):
                continue
            i = np.r_[0, np.flatnonzero(np.diff(np.floor(t))) + 1]
            t, v = t[i], v[i]
            x, z = (np.interp(t, *src.column(n, k)[:2]) for n in ('Pos X', 'Pos Z'))
            rows.append(np.c_[t, x, z, v, np.full(len(t), k)])
        out['p'] = np.concatenate(rows) if rows else np.zeros((0, 5))
        if src.kind == 'motec':
            out['lines'] = src.f.crossings()
        else:
            out['back'] = int((np.diff(src.f.times(skrtel.SCORING)) < 0).sum())
        return out
    except OSError as e:
        return dict(error=e.strerror or str(e), now=True)
    except (ValueError, struct.error, IndexError, KeyError, ArithmeticError) as e:
        return dict(error=str(e) if isinstance(e, ValueError) else 'the file is damaged')


def _files(folders):
    """{path: (size, mtime)} of every telemetry file in the folders and one folder below. A folder given twice counts once."""
    out, seen = {}, set()
    for top in folders:
        todo = [(top, 0)]
        while todo:
            d, deep = todo.pop()
            if os.path.normcase(os.path.abspath(d)) in seen:
                continue
            seen.add(os.path.normcase(os.path.abspath(d)))
            try:
                with os.scandir(d) as it:
                    for e in it:
                        if e.name.lower().endswith(('.skrtel', '.ld')) and e.is_file():
                            s = e.stat()
                            out[os.path.abspath(e.path)] = (s.st_size, s.st_mtime_ns)
                        elif deep < 1 and e.is_dir():
                            todo.append((e.path, deep + 1))
            except OSError:
                pass
    return out


def _index_load():
    """{path: ((size, mtime), sketch)}, empty if there is none, it is of another version or it cannot be read."""
    try:
        with open(INDEX, 'rb') as f:
            v, d = pickle.load(f)
        return d if v == INDEX_VERSION else {}
    except Exception:
        return {}


def _index_save(d):
    part = '%s.%d.part' % (INDEX, os.getpid())
    try:
        os.makedirs(os.path.dirname(INDEX), exist_ok=True)
        with open(part, 'wb') as f:
            pickle.dump((INDEX_VERSION, d), f, protocol=pickle.HIGHEST_PROTOCOL)
        os.replace(part, INDEX)
    except OSError:                                 # not kept: read again next time
        try:
            os.remove(part)
        except OSError:
            pass


_INDEX_LOCK = threading.Lock()


def index(files, progress=None, stop=None):
    """{path: sketch} of these files ({path: (size, mtime)}): new and changed ones are read, the others come from
    the index on disk. stop(): True ends it early, what was read is kept."""
    with _INDEX_LOCK:                                # a second search waits, and then finds it done
        return _index(files, progress, stop)


def _index(files, progress, stop):
    have, now = _index_load(), {}                    # now: those that only could not be opened at this moment
    todo = sorted((p for p, key in files.items() if have.get(p, (None,))[0] != key), key=lambda p: -files[p][1])
    if todo:
        done, lock = 0, threading.Lock()

        def one(p):
            return p, None if stop and stop() else _sketch(p)
        with ThreadPoolExecutor(4) as pool:
            for p, s in pool.map(one, todo):
                done += 1
                if s is not None and s.get('now'):      # not kept: tried again the next time
                    have.pop(p, None)
                    now[p] = s
                elif s is not None:
                    have[p] = (files[p], s)
                if progress:
                    progress(done, len(todo))
                if done % 200 == 0:                     # so that a program closed in between does not begin again
                    _index_save(have)
        for p in [p for p in have if p not in files and not os.path.exists(p)]:
            del have[p]
        _index_save(have)
    return {p: have[p][1] if p in have else now[p] for p in files if p in have or p in now}


def folders(root):
    """Where the two plugins write: the telemetry plugin's OutputFolder if it has one, its usual folder, and rF2's LOG."""
    if not root:
        return []
    # Read as the plugin itself reads it, so that quotes and letters like o-umlaut give the same folder.
    b = ctypes.create_unicode_buffer(512)
    ctypes.windll.kernel32.GetPrivateProfileStringW('Telemetry', 'OutputFolder', '', b, 512, os.path.abspath(os.path.join(root, 'Bin64', 'Plugins', 'rF2SkrTelemetry.ini')))
    own = [b.value.strip()] if b.value.strip() else []
    return own + [os.path.join(root, 'UserData', 'Log', 'SkrTelemetry'), os.path.join(root, 'LOG')]


# ---- which file belongs to which car -----------------------------------------------------------------------------

# tel: the TelFile on the replay's clock; how: in words, why it belongs to the car (or why it does not); error: why it cannot be read
Match = namedtuple('Match', 'path tel cid shift how error')

NEAR = 2.0            # m: the car is where the file says. Measured: see above. (Other modules have a NEAR of their own that means something else)
MOVING = 20.0         # km/h: only a moving car proves anything, places on the grid are the same in every race
SURE = 20             # s of driving at the right places, at the least
FEW = 8               # s: enough when the places are the same to EXACT, as in a replay of the user's own PC. Two races can
EXACT = .1            # m  begin alike from the same place on the grid, but not to the centimetre
LONG = 60             # s: this much is enough even if the rest of the file is of another run (a restart)
JOIN = 10.0           # s: a shorter stretch where they differ does not end a part
CLOCK = 0.2           # s: a .skrtel's clock is the replay's; more than this apart = another race
GAP = 1.0             # s without a record of the car: where it was is not known


class Found(list):
    """[Match], the sure ones. refused: [Match] without tel and car, `how` says why not."""
    def __init__(self, rows=(), refused=()):
        super().__init__(rows)
        self.refused = list(refused)


class _Car:
    """Where one car was, from the full-rate data or else from the race's 0.1 s rows."""
    def __init__(self, race, full, cid):
        self.t = None
        if full is not None:
            try:
                c = full.car(cid)
                if c is not None and len(c.t) > 1:
                    self.t, self.x, self.z, self.v = (np.asarray(a) for a in (c.t, c.x, c.z, c.speed))      # not copied: they can be on disk
            except (KeyError, IndexError):
                pass
        if self.t is None:
            self.t, self.x, self.z = (np.asarray(a, float) for a in race['raw']['track'][cid].cols)
            self.v = np.asarray(race['raw']['drive'][cid].col(0), float)
        self.lines = np.array(sorted(row[0] for row in race['raw']['cross'].get(cid, ()) if row[2] == 0), float)

    def at(self, t):
        """(x, z, km/h, m/s along x, along z) at these times; nan where there is no record."""
        # in a straight line between the record before and the one after
        n = len(self.t)
        k = np.clip(np.searchsorted(self.t, t), 1, n - 1)
        a, b = self.t[k - 1], self.t[k]
        d = np.where(b > a, b - a, 1.0)
        f = (t - a) / d
        ok = (t >= self.t[0]) & (t <= self.t[-1]) & (b - a <= GAP)
        f = np.where(ok, f, np.nan)
        dx, dz = self.x[k] - self.x[k - 1], self.z[k] - self.z[k - 1]
        return self.x[k - 1] + f * dx, self.z[k - 1] + f * dz, self.v[k - 1] + f * (self.v[k] - self.v[k - 1]), dx / d, dz / d


def _late(p, car, s):
    """How much later than s the car was where the file says, seconds, one per row; and the distance in m.
    The seconds are the part of the distance along the way the car goes, by its speed; nan below 5 m/s, where that says nothing."""
    x, z, _, vx, vz = car.at(p[:, 0] + s)
    dx, dz = p[:, 1] - x, p[:, 2] - z
    v2 = vx * vx + vz * vz
    with np.errstate(invalid='ignore', divide='ignore'):
        return np.where(v2 > 25, (dx * vx + dz * vz) / v2, np.nan), np.hypot(dx, dz)


def _parts(p, good, known):
    """Where the file and the car agree: [(first row, last row)]. Rows not known (no record of the car) end a
    part like rows that differ, when they last longer than JOIN. In a part nine of ten known rows must agree."""
    i = np.flatnonzero(good)
    if not len(i):
        return []
    cut = np.flatnonzero((np.diff(p[i, 0]) > JOIN) | (np.diff(p[i, 4]) != 0))
    out = []
    for a, b in zip([0, *(cut + 1).tolist()], [*cut.tolist(), len(i) - 1]):
        a, b = int(i[a]), int(i[b])
        if good[a:b + 1].sum() >= .9 * max(1, known[a:b + 1].sum()):
            out.append((a, b))
    return out


# A car and a clock that would fit. first, last: rows of p; middle: the median distance, m; seconds: of driving at the right places;
# share: of all the driving in the file; drift: how much the clock error changes from the first third to the last third, s
Try = namedtuple('Try', 'cid shift first last middle seconds share drift')


def _judge(p, cid, car, s, free=False):
    """[Try]: the parts of the file in which this car was where the file says, with the file's clock moved by s.
    free: the clock was looked for. Then the same driver on another lap can be within 2 m for a minute or two
    (measured: 120 s, 0.7 m in the middle), so only the exact places or five minutes prove it."""
    late, e = _late(p, car, s)
    known, moving = ~np.isnan(e), p[:, 3] > MOVING
    good = known & (e < NEAR)
    if (good & moving).sum() < FEW:
        return []
    allm, out = (known & moving).sum(), []
    for a, b in _parts(p, good, known):
        i = np.arange(a, b + 1)
        i = i[(moving & known)[a:b + 1]]
        n = int((good[i]).sum())                       # one row a second, so this is seconds
        if n < FEW or n < LONG and n < .8 * allm:
            continue
        middle = float(np.median(e[i]))
        if n < SURE and middle > EXACT:                # little driving proves it only when the places are the same to the centimetre
            continue
        if free and middle > 2 * EXACT and (n < 5 * LONG or n < .8 * allm):
            continue
        third = max(1, len(i) // 3)
        drift = float(abs(np.nanmedian(late[i[:third]]) - np.nanmedian(late[i[-third:]])))
        out.append(Try(cid, s, a, b, middle, n, n / max(1, allm), drift))
    return out


def _by_clock(p, cars):
    """A .skrtel: same time, same place."""
    out = []
    for cid, car in cars.items():
        late, e = _late(p, car, 0.0)
        # as near as CLOCK allows, before the small rest of the clock is known
        ok = (e < NEAR + CLOCK * np.maximum(p[:, 3], 0) / 3.6) & (p[:, 3] > MOVING)
        if ok.sum() < FEW:
            continue
        s = float(np.nanmedian(late[ok])) if np.isfinite(late[ok]).any() else 0.0
        if abs(s) <= CLOCK:                            # less than 0.01 s is taken as none: the clocks are the same
            out += _judge(p, cid, car, s if abs(s) >= .01 else 0.0)
    return out


def _by_lines(p, lines, cars):
    """A MoTeC log knows no session time: every crossing of the line in the file against every crossing of
    every car gives a clock to try, and the place says whether it is the one.

    A clock is tried in three steps, each with fewer left: 12 places roughly, the clock put right, then _judge with the whole file.
    The limits are for speed and for the late beacon; no reason for their values was found, and test_motec, the only test of this, did
    not notice when any one of them was changed (30 Dec 2026). After a change try real logs, as at the top of the file.
      24 crossings of the file      so many are tried, spread over it
      10 rows                       a minute with less driving than that many seconds is left out
      12 places, 9 of them known    of that minute; the car may have no record at 3 of them
      .8 of the known ones          must be within NEAR and half a second of driving
      4 rounds                      the clock moved by the middle of what the places say; .5 s: moved further, it is not this crossing.
                                    It is also how near two clocks may be to count as the same one
      .7 of the 12                  must then be within NEAR"""
    out = []
    lines = lines[(lines >= p[0, 0]) & (lines <= p[-1, 0])] if len(p) else lines[:0]
    if len(lines) > 24:                                # enough to find the clock, spread over the log: each costs a try with every car
        lines = lines[np.unique(np.linspace(0, len(lines) - 1, 24).astype(int))]
    for cid, car in cars.items():
        done = []
        # The minute before a crossing and the minute after it, each on its own: a restart can be in between.
        for b, lo, hi in [(b, lo, hi) for b in lines for lo, hi in ((-60, 0), (0, 60))]:
            near = np.flatnonzero((p[:, 0] - b > lo) & (p[:, 0] - b < hi) & (p[:, 3] > MOVING))
            if len(near) < 10:
                continue
            # 12 places of that minute, against the same minute of every crossing of the car: within 2 m and half a second of driving
            q = p[near[np.unique(np.linspace(0, len(near) - 1, 12).astype(int))]]
            if not len(car.lines):
                break
            x, z = car.at((q[:, 0] + (car.lines - b)[:, None]).ravel())[:2]       # every crossing of the car at once
            n = len(car.lines)
            e = np.hypot(np.tile(q[:, 1], n) - x, np.tile(q[:, 2], n) - z) / (NEAR + .5 * np.tile(q[:, 3], n) / 3.6)
            e = e.reshape(n, -1)
            known = (~np.isnan(e)).sum(1)
            for c in car.lines[(known >= len(q) - 3) & ((e < 1).sum(1) >= .8 * known)]:
                s = float(c - b)
                if any(abs(s - d) < .5 for d in done):      # this clock was tried from another crossing
                    continue
                for _ in range(4):                  # the beacon is up to 0.2 s late: how much, the places say
                    d = _late(q, car, s)[0]
                    s += float(np.nanmedian(d)) if np.isfinite(d).any() else 0.0
                if abs(s - (c - b)) > .5:
                    continue
                done.append(s)
                if (_late(q, car, s)[1] < NEAR).sum() >= .7 * len(q):
                    out += _judge(p, cid, car, s, True)
    return out


def _choose(p, tries):
    """The sure ones among these, and why not if there is none."""
    out, why = [], None
    for t in sorted(tries, key=lambda t: (-t.seconds, t.middle)):
        # another car, or the same car at another time, in the same stretch: it must be five times further off
        rivals = [u for u in tries if (u.cid != t.cid or abs(u.shift - t.shift) > .05) and min(u.last, t.last) > max(u.first, t.first)]
        if any(u.middle < 5 * max(t.middle, .02) for u in rivals):
            why = 'two cars or two times fit it about as well'
        elif t.drift > .05:                            # the clock error changes in the course of the file
            why = 'its clock does not run like the replay\'s'
        elif not any(o.first <= t.last and t.first <= o.last for o in out):
            out.append(t)
    return out, why


def _next(p, t, cars):
    """The middle distance of the next nearest car in the same part."""
    q = p[t.first:t.last + 1]
    q = q[q[:, 3] > MOVING]
    best = None
    for cid, car in cars.items():
        if cid != t.cid:
            e = _late(q, car, t.shift)[1]
            if np.isfinite(e).sum() >= .3 * len(e):
                m = float(np.nanmedian(e))
                best = m if best is None else min(best, m)
    return best


def _same_track(p, cells):
    """Share of the file's places where any car of the replay ever was, within about 20 m."""
    if not len(p):
        return 0.0
    return float(np.isin(_cell(p[:, 1], p[:, 2]), cells).mean())


def _same_line(p, lines, line):
    """Does the log ever cross the start/finish line where a car of the replay did? True too if it has no crossing.
    lines: the log's crossings (own time), line: places where the replay's cars crossed. Within 60 m (reason for this number not found)."""
    if not len(line) or not len(lines) or not len(p):
        return True
    x, z = (np.interp(lines, p[:, 0], p[:, k]) for k in (1, 2))
    return bool((np.hypot(x[:, None] - line[:, 0], z[:, None] - line[:, 1]) < 60).any())


def _cells(race):
    """The 20 m squares the cars were in, and those around them: a cheap test for the same track, before any car is looked at."""
    out = [np.zeros(0, np.int64)]
    for rows in race['raw']['track'].values():
        x, z = (np.asarray(rows.col(k), float) for k in (1, 2))
        x, z = np.unique(np.c_[np.floor(x / 20), np.floor(z / 20)], axis=0).T * 20 + 10
        out += [_cell(x + i, z + j) for i in (-20, 0, 20) for j in (-20, 0, 20)]
    return np.unique(np.concatenate(out))


def _cell(x, z):
    """One whole number for the 20 m square of a place, so that places can be looked up with np.isin."""
    return np.floor(np.nan_to_num(x) / 20).astype(np.int64) * 1000003 + np.floor(np.nan_to_num(z) / 20).astype(np.int64)


def find(race, full=None, folders=None, extra=(), progress=None, stop=None):
    """Which telemetry files belong to this replay, and to which car: Found, a list of Match sorted by car and time.
    race: from raceread/racecache; full: fulltrace's, or None. folders: None = where the plugins write. extra: files
    the user picked himself; they are tested just as strictly, and a refused one always gives its reason.
    progress(done, all): files read for the index (the first time). One file can give two matches (a restart)."""
    # 1. the files: those in the folders and those picked, each as its sketch
    if folders is None:
        import findrf2
        folders = _default_folders(findrf2.find(race.get('path'), deep=False))
    files = _files(folders)
    known = {os.path.normcase(p): p for p in files}         # the same file spelt with other capitals is not another one
    picked = [known.setdefault(os.path.normcase(os.path.abspath(p)), os.path.abspath(p)) for p in extra or ()]
    errors = {}
    for p in picked:
        try:
            s = os.stat(p)
            files[p] = (s.st_size, s.st_mtime_ns)
        except OSError as e:
            errors[p] = e.strerror or str(e)
    sketches = index(files, progress, stop)
    # 2. the race: where every car was, which 20 m squares were driven on, where the line is (rounded to 10 m), first and last time
    cars = {}
    for cid in race['raw']['track']:
        if len(race['raw']['track'][cid]) > 1:
            cars[cid] = _Car(race, full, cid)
    cells = _cells(race)
    line = np.concatenate([np.zeros((0, 2))] + [np.c_[c.at(c.lines)[:2]] for c in cars.values()])
    line = np.unique(np.round(line[~np.isnan(line[:, 0])] / 10), axis=0) * 10
    ends = min((c.t[0] for c in cars.values()), default=0.0), max((c.t[-1] for c in cars.values()), default=0.0)
    rows, refused = [], [Match(p, None, None, None, 'it cannot be read', e) for p, e in errors.items()]
    # 3. each file against it: the cheap tests first
    for path, s in sketches.items():
        mine = path in picked
        # Told, not only left out: a picked file, one of a track of this name, one that drove on this track.
        # (The name only decides about the telling.)
        tell = mine or s.get('track') == race.get('track')
        # `tell` is looked up when no() is called, so what is set further down counts too
        no = lambda why, err=None: refused.append(Match(path, None, None, None, why, err)) if tell else None
        if 'error' in s:
            no('it cannot be read', s['error'])
            continue
        p = s['p']
        here = _same_track(p, cells)
        tell = tell or here > .95 and (p[:, 3] > MOVING).sum() >= SURE
        far = here < (.05 if s['kind'] == 'skrtel' else .5)      # a log without a clock costs more to try
        if far or s['kind'] == 'motec' and not _same_line(p, s['lines'], line):
            no('it is of another track' if here < .05 else 'the cars of the replay were not where this file says' if far else
               'its crossings of the start/finish line are not where the cars of the replay cross it')
            continue
        if s['kind'] == 'skrtel':
            if not len(p) or p[:, 0].max() < ends[0] or p[:, 0].min() > ends[1]:
                no('its times are not in the replay')
                continue
            tries = _by_clock(p, cars)
        else:
            if not len(s['lines']):
                no('the car never crosses the start/finish line in it, so its time in the session is not known')
                continue
            tries = _by_lines(p, s['lines'], cars)
        # 4. what fits is checked once more with the speed, 3 km/h (measured: right ones are 0.03 to 0.04 km/h apart)
        good, why = _choose(p, tries)
        if good and max(_speed(p, [h], cars) for h in good) > 3:
            good, why = [], 'the place fits, the speed does not'
        if not good:
            no(why or ('too little driving in it to be sure (%d s)' % (p[:, 3] > MOVING).sum() if (p[:, 3] > MOVING).sum() < SURE else
                       'no car of the replay was where this file says'))
            continue
        try:
            tel = read(path)
        except (ValueError, OSError) as e:
            no('it cannot be read', str(e))
            continue
        # 5. a Match for each car and clock found; more than one only after a restart
        for g in {(g.cid, g.shift): g for g in good}.values():
            same = [h for h in good if (h.cid, h.shift) == (g.cid, g.shift)]
            parts = []
            for h in same:
                k = int(p[h.first, 4])
                lo, hi = s['pieces'][k]
                # the file's own ends, when the part reaches to them (a sketch has one row a second, so 1.5 s)
                parts.append((lo if p[h.first, 0] - lo < 1.5 else p[h.first, 0], hi if hi - p[h.last, 0] < 1.5 else p[h.last, 0], k))
            how = _how(p, s, g, same, cars)
            rows.append(Match(path, tel.matched(g.shift, parts), g.cid, g.shift, how, None))
    rows.sort(key=lambda m: (m.cid, m.tel.kind != 'skrtel', m.tel.parts[0][0]))
    return Found(rows, refused)


def _speed(p, same, cars):
    """How far the speeds of the file and the car are apart in these parts, the middle of them, km/h."""
    i = np.concatenate([np.arange(h.first, h.last + 1) for h in same])
    i = i[p[i, 3] > MOVING]
    return float(np.nanmedian(np.abs(cars[same[0].cid].at(p[i, 0] + same[0].shift)[2] - p[i, 3])))


def _how(p, s, g, same, cars):
    """The proof in words, for the tooltip in the tab's list of files."""
    n = sum(h.seconds for h in same)
    nxt = _next(p, g, cars)
    how = 'same place at the same time for %d s of driving, middle distance %.3f m' % (n, g.middle)
    how += ', the next car %.0f m' % nxt if nxt is not None else ', no other car to compare'
    how += '; speed %.2f km/h apart' % _speed(p, same, cars)
    if s['kind'] == 'motec':
        how += '; clock found from the crossings of the line'
    if sum(h.share for h in same) < .9:
        how += '; the rest of the file is not in this replay'
    return how


_default_folders = folders            # find() has an argument of that name
