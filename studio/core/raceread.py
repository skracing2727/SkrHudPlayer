"""One pass over an rF2 .Vcr replay, keeping only records that have been
checked. Every event the rebuild shows comes from here.

Each record type is listed with WHAT proved it (see
rF2SkrStudio/raw/STATUS_replay_decoding.md). Anything not on this list is
not read. Event header: cid=d[o], len=d[o+1]|((d[o+2]&1)<<8),
b2=d[o+2]&0x7F, b3=(d[o+3]&0xF8)|5, payload at o+5.

RECORDS USED
  car state     b3 0x05 len 65   x,y,z f32 at +41 (position);
                                 part-off bits (d[4]|d[5]<<8|d[6]<<16)&0x3FFFF:
                                 bit 0 FL, bit 1 FR watched (Spa 24h);
                                 bit 2 RL, bit 3 RR same record, not
                                 watched yet. Garage reset / pit repair clear it.
                                 bit 4 front wing: Pannonia 13 Dec 2026, set 0.1 s after a
                                 wall impact, cleared in the pit box; the user saw the wing
                                 gone. bit 5 rear wing: same record, not watched yet.
  contact       b3 0x25 b2 0x0c len 10   bytes 6-9 f32 time; same time on two
                                 cars = they hit each other. byte0 across the car
                                 (31-35 right, 52-64 centre, 75-87 left), byte2
                                 along (3-4 front, 50-60 side, 120-124 rear).
                                 Mount Panorama R1 1: 31/34 of the user's answers
                                 (other 3 after the flag).
  impact        b3 0x45 b2 0x22 len 33   last byte = other car slot or object
                                 (106 post, 107 sign, 112 immovable).
  pit state     b3 0xa5 (b2>>1)==2 len 1  low nibble 0 none 1 request 2 entering
                                 3 stopped 4 exiting. 6 Mount Panorama stops vs
                                 recorder mPitState within 0.25 s.
  start lights  id 255 b3 0x2d b2 0x14 len 3  byte0 frame 1-5 reds, 6 green.
                                 MP R1 1 vs recorder mStartLight: same seconds.
  running order id 255 b3 0x7d (b2>>1)==0x30 len>=21  rF2's own order: u8 n at
                                 +0, n slot ids at +21. Every ~4 s.
  planned end   the same record: i32 lap limit at +13, f32 end time at +17
                                 (replay clock). Compared with the last laps of
                                 finished and cut-off races, see STATUS.
  passes        from 'running order': two cars swap between records, after
                                 the green, neither in the pit lane. User watched
                                 a pass and the pass back (11:41.7, 11:47.8) in a test race:
                                 both real (12 Dec 2026).
  crossing      b3 0x7d b2 0x0c len 16/19   f32 lap time, f32 ET, u8 lap,
                                 line = top 2 bits of next byte (0 = S/F).

  speed, gear, pedals  the car state record, see drive().
  tyre type     b3 0x45 b2 0x20 len 4   front, front, rear, rear: index in the
                                 car's tyre list. Spa 24h: 1588 of 1588 records
                                 equal the recorder's tyre names, 33 cars.
  yellow posts  id 255 b3>>5==3 b2 0x10   byte, then pairs (post, bits). Both Mount
                                 Panorama races: 8 of 8 yellow periods the
                                 recorder saw, none extra.
  suspension    b3 0x45 b2 0x34   the spec's name "suspension damage"; not
                                 watched, kept in raw['susp'], not shown.

NOT USED (unproven): debris bits (6-17), finish, retirements.
"""
import sys
import math
import os
import struct
import subprocess
import sys
import tempfile
import zlib
from bisect import bisect_right
from collections import defaultdict

import numpy as np

import drivers
import pitstops
import vcrdecode

F32 = struct.Struct('<f')
XYZ = struct.Struct('<3f')
TRACK_STEP = 0.1    # s: each car's position kept this often (for lap distance)
JOIN = 3.0          # s: records of one hit, as the old player's CONTACT_JOIN/WALL_JOIN
NEAR = 5.5          # m: a contact record with no partner, another car this close = hit it

SIDE = ((31, 35, 'right'), (52, 64, 'centre'), (75, 87, 'left'))
ALONG = ((3, 4, 'front'), (50, 60, 'side'), (120, 124, 'rear'))
WHEELS = {0: 'front left', 1: 'front right', 2: 'rear left', 3: 'rear right'}
WHEEL_SEEN = {0: True, 1: True, 2: False, 3: False}      # watched by the user?
OBJECTS = {106: 'post', 107: 'sign', 112: 'wall'}


def where(b0, b2):
    a = next((n for lo, hi, n in SIDE if lo <= b0 <= hi), None)
    b = next((n for lo, hi, n in ALONG if lo <= b2 <= hi), None)
    return ' '.join(x for x in (a, b) if x) or ''


PEDAL = np.array([i / .63 for i in range(64)])       # 6 bits -> %


def drive(b, p, b2):
    """(km/h, gear, throttle %, brake %, yaw) from one car record. Speed: the
    three 14/12/14-bit velocities at byte 8 (1/32, 1/20, 1/32 m/s). Checked
    12 Dec 2026 on the user's own telemetry: median error 0.03 km/h."""
    v = int.from_bytes(b[p + 8:p + 13], 'little')
    x, y, z = v & 0x3fff, v >> 14 & 0xfff, v >> 26 & 0x3fff
    x, y, z = x - (x >> 13 << 14), y - (y >> 11 << 12), z - (z >> 13 << 14)
    i = int.from_bytes(b[p:p + 4], 'little')
    return (3.6 * math.sqrt((x / 32) ** 2 + (y / 20) ** 2 + (z / 32) ** 2), (b2 >> 1) - 8,
            (i >> 11 & 63) / .63, (b[p + 36] & 63) / .63, struct.unpack_from('<f', b, p + 57)[0])


class Rows:
    """A car's rows as columns (numpy), used like a list of tuples: r[i],
    r[a:b], len(r), for x in r. col(k) is one column as an array."""

    def __init__(self, *cols):
        self.cols = cols

    def __len__(self):
        return len(self.cols[0])

    def __getitem__(self, i):
        if isinstance(i, slice):
            return list(zip(*(c[i].tolist() for c in self.cols)))
        return tuple(c[i].item() for c in self.cols)

    def __iter__(self):
        for a in range(0, len(self), 50000):
            yield from self[a:a + 50000]

    def col(self, k):
        return self.cols[k]


class _State:
    """What is gathered while the records go by."""
    def __init__(self):
        self.raw = dict(lights=[], order=[], cross=defaultdict(list), parts=[], wing=[], drs=[],
                        contact=[], impact=[], pit=[], track={}, drive={},
                        plan=[], tyre=defaultdict(list), flags=[], susp=[])
        self.pos, self.bits, self.pit, self.drs = {}, {}, {}, {}


def _small(s, t, cid, b2, b3, ln, buf, p):
    """One record, its payload at buf[p]. The only place that says what a
    record means; rust/skrread picks the same records out of the file."""
    if b3 == 0x05 and ln == 65 and cid != 255:
        bits = (buf[p + 4] | (buf[p + 5] << 8) | (buf[p + 6] << 16)) & 0x3FFFF
        was = s.bits.get(cid, 0)
        if bits != was:
            for w in range(4):
                if (bits ^ was) >> w & 1:
                    s.raw['parts'].append((t, cid, w, bits >> w & 1, bits))
            for w in (4, 5):
                if (bits ^ was) >> w & 1:
                    s.raw['wing'].append((t, cid, w, bits >> w & 1, bits))
            s.bits[cid] = bits
        v = buf[p + 38] >> 4 & 1          # DRS open: Pannonia 13 Dec 2026, the recorder's mRearFlapActivated, 14 openings of 2 cars
        if v != s.drs.get(cid, 0):
            s.raw['drs'].append((t, cid, v))
            s.drs[cid] = v
    elif b3 == 0x25 and b2 == 0x0c and ln == 10 and cid != 255:
        s.raw['contact'].append((t, cid, bytes(buf[p:p + 10]), dict(s.pos)))
    elif b3 == 0x45 and b2 == 0x22 and ln == 33 and cid != 255:
        s.raw['impact'].append((t, cid, buf[p + 32]))
    elif b3 == 0xa5 and (b2 >> 1) == 2 and ln == 1 and cid != 255:
        v = buf[p] & 15
        if v != s.pit.get(cid):
            s.raw['pit'].append((t, cid, v, buf[p]))
            s.pit[cid] = v
    elif b3 == 0xa5 and (b2 >> 1) == 2 and ln == 6 and cid != 255:
        if s.pit.get(cid) != 4:
            s.raw['pit'].append((t, cid, buf[p] & 15, buf[p]))
            s.pit[cid] = buf[p] & 15
    elif b3 == 0x45 and b2 == 0x20 and ln == 4 and cid != 255:
        v, ty = (buf[p], buf[p + 2]), s.raw['tyre'][cid]
        if not ty or ty[-1][1] != v:
            ty.append((t, v))
    elif b3 == 0x45 and b2 == 0x34 and cid != 255:
        s.raw['susp'].append((t, cid))
    elif cid == 255 and b3 >> 5 == 3 and b2 == 0x10:
        v = bytes(buf[p:p + ln])
        if not s.raw['flags'] or s.raw['flags'][-1][1] != v:
            s.raw['flags'].append((t, v))
    elif cid == 255 and b3 == 0x2d and b2 == 0x14 and ln == 3:
        if not s.raw['lights'] or s.raw['lights'][-1][1] != buf[p]:
            s.raw['lights'].append((t, buf[p]))
    elif cid == 255 and b3 == 0x7d and (b2 >> 1) == 0x30 and ln >= 21:
        k = buf[p]
        s.raw['order'].append((t, list(buf[p + 21:p + 21 + k])))
        v = struct.unpack_from('<if', buf, p + 13)
        if not s.raw['plan'] or s.raw['plan'][-1][1:] != v:
            s.raw['plan'].append((t,) + v)
    elif b3 == 0x7d and b2 == 0x0c and ln in (16, 19) and cid != 255:
        el, et = struct.unpack_from('<2f', buf, p)
        s.raw['cross'][cid].append((et, buf[p + 8], buf[p + 9] >> 6, el))


ROW = np.dtype([('t', '<f4'), ('x', '<f4'), ('z', '<f4'), ('v', '<f8'), ('g', 'i1'), ('th', 'u1'), ('br', 'u1'), ('yaw', '<f4')])
EV = struct.Struct('<f3BH')


def _exe():
    for d in (getattr(sys, '_MEIPASS', None), os.path.dirname(os.path.dirname(os.path.abspath(__file__)))):
        p = d and os.path.join(d, 'bin', 'skrread.exe')
        if p and os.path.isfile(p):
            return p


def _read_fast(path, start, progress):
    """(_State, last time) by bin/skrread.exe (source: rust/skrread), or None
    when there is no such program or it fails: then Python reads the file."""
    exe = _exe()
    if not exe or os.environ.get('SKRREAD') == '0':
        return None
    fd, out = tempfile.mkstemp(prefix='skrread_')
    os.close(fd)
    try:
        pr = subprocess.Popen([exe, path, str(start), out], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
                              creationflags=0x08000000 if os.name == 'nt' else 0, text=True)
        ok = False
        for line in pr.stdout:
            if line.startswith('P ') and progress:
                progress(float(line[2:]))
            ok = ok or line.startswith('OK')
        if pr.wait() or not ok:
            return None
        with open(out, 'rb') as f:
            b = f.read()
        if b[:5] != b'SKRR1':
            return None
        total, n = struct.unpack_from('<dQ', b, 5)
        s, o, end = _State(), 21, 21 + n
        while o < end:
            t, cid, b2, b3, ln = EV.unpack_from(b, o)
            o += 9
            if b3 == 0xff:                         # where every car is, before a contact
                s.pos = {b[q]: struct.unpack_from('<2f', b, q + 1) for q in range(o, o + ln, 9)}
            else:
                _small(s, t, cid, b2, b3, ln, b, o)
            o += ln
        cars, o = b[o], o + 1
        for _ in range(cars):
            cid, k = struct.unpack_from('<BI', b, o)
            r = np.frombuffer(b, ROW, k, o + 5)
            o += 5 + k * ROW.itemsize
            if k:
                t = r['t'].astype(float)
                s.raw['track'][cid] = Rows(t, r['x'].copy(), r['z'].copy())
                s.raw['drive'][cid] = Rows(r['v'].copy(), r['g'].copy(), PEDAL[r['th']], PEDAL[r['br']], r['yaw'].copy())
        return s, total
    except (OSError, ValueError, struct.error, IndexError):
        return None
    finally:
        try:
            os.remove(out)
        except OSError:
            pass


def _read_python(path, start, progress):
    """(_State, last time, was the file cut short). A file that ends too early (disk full, a copy
    that was stopped) is read as far as it goes."""
    s, cut = _State(), False
    pos, track, drv = s.pos, defaultdict(list), defaultdict(list)
    total, size = 0, max(1, os.path.getsize(path))
    with open(path, 'rb') as file, vcrdecode.unpacked(file) as f:
        def more(n):                               # n unpacked bytes, fewer at the end
            nonlocal cut
            out, have = [], 0
            try:
                while have < n:
                    b = f.read1(min(n - have, 4 << 20))
                    if not b:
                        break
                    out.append(b)
                    have += len(b)
            except (EOFError, zlib.error):         # the packed file itself stops early: what came before it is kept
                cut = True
            return b''.join(out)
        more(start)
        buf, o, eof = b'', 0, False
        while True:
            if len(buf) - o < 1 << 20 and not eof:
                b = more(16 << 20) if not cut else b''
                eof = not b or cut
                if progress:
                    progress(file.tell() / size)
                buf, o = buf[o:] + b, 0
            if len(buf) - o < 6:
                break
            t, cnt = vcrdecode.TICK.unpack_from(buf, o)
            o += 6
            ok = True
            for _ in range(cnt):
                if len(buf) - o < 5:
                    ok = False
                    break
                cid, b1, b2, b3 = buf[o], buf[o + 1], buf[o + 2] & 0x7F, (buf[o + 3] & 0xF8) | 5
                ln = b1 | ((b2 & 1) << 8)
                p = o + 5
                if len(buf) - p < ln:
                    ok = False
                    break
                o = p + ln
                if b3 == 0x05 and ln == 65 and cid != 255:
                    x, y, z = XYZ.unpack_from(buf, p + 41)
                    if abs(x) < 1e5 and abs(z) < 1e5:
                        pos[cid] = (x, z)
                        tr = track[cid]
                        if not tr or t - tr[-1][0] >= TRACK_STEP:
                            tr.append((t, x, z))
                            drv[cid].append(drive(buf, p, b2))
                _small(s, t, cid, b2, b3, ln, buf, p)
            if not ok:
                cut = cut or f is file             # a plain file that stops in the middle of a moment
                break
            total = t
    for c in track:
        s.raw['track'][c] = Rows(*(np.array(v) for v in zip(*track[c])))
        s.raw['drive'][c] = Rows(*(np.array(v) for v in zip(*drv[c])))
    return s, total, cut


def read(path, progress=None):
    """progress: called with the share of the file read, 0 to 1."""
    try:
        head = vcrdecode.load_head(path)
        info, start = vcrdecode.parse_header(head)
    except Exception:
        head = vcrdecode.load_head(path, 64 << 20)
        info, start = vcrdecode.parse_header(head)
    for c, rows in drivers.stints(head).items():
        if c in info['roster']:
            info['roster'][c]['stints'] = rows
    s, total, cut = _both(path, start, progress)
    raw = s.raw
    raw['cross'] = dict(raw['cross'])
    for rows in raw['cross'].values():      # the lap is one byte: after 255 comes 0 again
        add = 0
        for i, (et, l, line, el) in enumerate(rows):
            if i and l + add < rows[i - 1][1] - 128:
                add += 256
            rows[i] = (et, l + add, line, el)
    out = {'path': path, 'track': info['track'], 'mod': info['mod'],
           'roster': {k: v for k, v in info['roster'].items()}, 'length': total, 'raw': raw,
           'track_dir': _track_dir(head)}
    if cut:
        out['cut'] = True                   # the file ends too early: read as far as it goes
    return out


def _both(path, start, progress):
    """(_State, last time, cut short) by the fast reader, else by Python."""
    got = _read_fast(path, start, progress)
    return got + (False,) if got else _read_python(path, start, progress)


def _track_dir(d):
    """(folder, version) of the track as the replay's header names them, e.g. ('LeMans_2018', '2.83'):
    the one of several installed tracks with the same layout name that was raced. None if not readable."""
    try:
        o = d.index(b'\n') + 1 + 4 + 4                      # banner, 'IRSR', version (as drivers.stints)
        out = []
        for n in (4, 4, 4, 4, 4, 2, 2):                     # mod, ?, rules, scene, AI line, track folder, version
            ln = int.from_bytes(d[o:o + n], 'little')
            v = d[o + n:o + n + ln]
            if len(v) != ln:
                return None
            out.append(drivers.header_text(v))
            o += n + ln
        return (out[5], out[6]) if out[5] and out[6] else None
    except (ValueError, IndexError):
        return None


def _near(p, cid, positions):
    if not p:
        return None
    best = None
    for other, q in positions.items():
        if other != cid and q:
            d = ((p[0] - q[0]) ** 2 + (p[1] - q[1]) ** 2) ** 0.5
            if d <= NEAR and (best is None or d < best[0]):
                best = (d, other)
    return best and best[1]


def lap_clocks_begin(raw):
    """When rF2's own lap clock began for each car, sorted: its first timed crossing minus its time there."""
    first = [next((x for x in sorted(rows) if x[3] > 0), None) for rows in raw['cross'].values()]
    return sorted(x[0] - x[3] for x in first if x)


def green(raw):
    """The start of the race, seconds in the replay; 0.0 if there is none.
    Light frame 6 = green. Some tracks never send a 6 (Fuji: 1 2 3 4 5, and 5 is
    the green). Then it is the light change at which rF2's own lap clocks began:
    a car's first timed crossing minus its time there. Checked 13 Dec 2026:
    Silverstone 128.93 both ways; Fuji 254.77 for all six cars, and they stand
    until then and drive off after it.
    A rolling start has no light change there: the cars' lap clocks begin one
    after another as they cross the line. Then it is the last lit light change
    before the first lap clock begins, if the lights go dark within 12 s after
    it (the green is held, then the lights go dark). Checked 23 Dec 2026:
    EchoPark lights (225.24, 1), (235.24, 0), lap clocks began 229.33 to 232.03,
    rF2's plan of the race has a row from 225.25 and the first passes are at
    225-227 s: green 225.24. Fuji holds its green the same way (254.77 5,
    264.77 0). Silverstone International (a recording that starts in the race:
    lights only (799.16, 0), lap clocks began 733 to 797): none, 0.0."""
    six = next((t for t, fr in raw['lights'] if fr == 6), None)
    if six is not None:
        return six
    began = lap_clocks_begin(raw)
    if not began:
        return 0.0
    mid = began[len(began) // 2]
    at = next((t for t, fr in raw['lights'] if fr and abs(t - mid) < .3), None)
    if at is not None:
        return at
    lit = [(i, t) for i, (t, fr) in enumerate(raw['lights']) if fr and t <= began[0]]
    if not lit:
        return 0.0
    i, t = lit[-1]
    dark = next((u for u, fr in raw['lights'][i + 1:] if not fr), None)
    return t if dark is not None and dark - t <= 12 else 0.0


def drs(race):
    """{car: [(opened, closed)]}: when its DRS was open. {} if nobody opened
    it: such a race is taken as one without DRS."""
    out, since = {}, {}
    for t, cid, on in race['raw'].get('drs', ()):
        if on:
            since[cid] = t
        elif cid in since:
            out.setdefault(cid, []).append((since.pop(cid), t))
    for cid, a in since.items():
        out.setdefault(cid, []).append((a, race['length']))
    return out


def drs_range(race):
    """{car: [(from, to, from when it was allowed or None)]}: how long rF2 had the car as close
    enough for DRS (the second recorder's mRearFlapLegalStatus 1 and 2). {} without
    such a recording, or if nobody opened DRS in the race: rF2 counts the distance
    also for cars that have none (Oschersleben, GTE)."""
    out = {}
    for cid, rows in ((race.get('rec2') or {}).get('drs', {}) if drs(race) else {}).items():
        a = ok = None
        for t, v in list(rows) + [(race['length'], 0)]:
            if v and a is None:
                a = t
            if v == 2 and ok is None:
                ok = t
            if not v and a is not None:
                out.setdefault(cid, []).append((a, t, ok))
                a = ok = None
    return out


def reds(raw):
    """[(time, red lights on)] of the countdown that ends at the green; [] if
    there was none (a rolling start). As recorded: Fuji shows four reds, its
    fifth step is the green."""
    g, out = green(raw), []
    i = next((i for i, (t, fr) in enumerate(raw['lights']) if fr and t == g), 0)
    for t, fr in reversed(raw['lights'][:i]):
        if fr < 1 or (out and fr != out[0][1] - 1) or (out[0][0] if out else g) - t > 10:
            break
        out.insert(0, (t, fr))
    return out


def events(race):
    """Events, each: dict(t, kind, car, other, text, raw, proven).
    raw = the record bytes / values the event was made from."""
    r, ros = race['raw'], race['roster']
    name = lambda c, t: drivers.at(race, c, t)
    out = []

    # Start: the lights record.
    start = green(r)
    began = lap_clocks_begin(r)
    for t, fr in r['lights']:
        if t == start and fr:
            out.append(dict(t=t, kind='start', car=None, other=None, text='Lights out, green',
                            raw='frame %d%s' % (fr, '' if fr == 6 else ', and the lap clocks begin' if began and abs(began[len(began) // 2] - t) < .3 else
                                                ', held until the lights go dark; the last light before the lap clocks begin (%s to %s)' % (clock(began[0] - t), clock(began[-1] - t))),
                            proven=True))
        elif 1 <= fr <= 5:
            out.append(dict(t=t, kind='lights', car=None, other=None,
                            text='%d red light%s' % (fr, 's' if fr > 1 else ''),
                            raw='frame %d' % fr, proven=True))

    # Contacts: pair by the shared time bytes 6-9.
    by_ts = defaultdict(list)
    for t, cid, b, p in r['contact']:
        by_ts[b[6:10]].append((t, cid, b, p))
    for key, recs in by_ts.items():
        t = min(x[0] for x in recs)
        cars = {}
        for _, cid, b, p in recs:
            cars.setdefault(cid, (b, p))
        ids = list(cars)
        if len(ids) >= 2 and ros.get(ids[0], {}).get('safetyCar'):
            ids[:2] = ids[1], ids[0]                     # a racing car and the safety car: the racing car's event
        if len(ids) >= 2:
            a, b_ = ids[0], ids[1]
            ra, rb = cars[a][0], cars[b_][0]
            wa, wb = where(ra[0], ra[2]), where(rb[0], rb[2])
            # Who hit whom, only when the record says so: one car touched at
            # the front (byte2 3-4), the other at the rear (120-124).
            hitter = (a if 'front' in wa and 'rear' in wb else
                      b_ if 'front' in wb and 'rear' in wa else None)
            out.append(dict(t=t, kind='contact', car=a, other=b_, hitter=hitter,
                            text=('%s hits %s from behind  (%s / %s)' % (
                                      name(hitter, t), name(b_ if hitter == a else a, t),
                                      wa if hitter == a else wb, wb if hitter == a else wa)
                                  if hitter is not None else
                                  '%s (%s) and %s (%s)' % (name(a, t), wa or '?', name(b_, t), wb or '?')),
                            raw='%s %s | %s %s' % (a, ra.hex(), b_, rb.hex()), proven=True))
        elif not ros.get(ids[0], {}).get('safetyCar'):        # the safety car alone: none of its own
            a = ids[0]
            ra, p = cars[a]
            out.append(dict(t=t, kind='contact1', car=a, other=None, _snap=p,
                            text='%s (%s)' % (name(a, t), where(ra[0], ra[2]) or '?'),
                            raw='%s %s' % (a, ra.hex()), proven=True))

    # Impacts with objects or cars (33-byte). The safety car is no racing car: none of its own.
    for t, cid, last in r['impact']:
        if ros.get(cid, {}).get('safetyCar'):
            continue
        if last in OBJECTS:
            out.append(dict(t=t, kind='wall', car=cid, other=None,
                            text='%s hits a %s' % (name(cid, t), OBJECTS[last]),
                            raw='33-byte last byte %d' % last, proven=True))
        elif last in ros and last != cid:
            out.append(dict(t=t, kind='contact', car=cid, other=last,
                            text='%s and %s' % (name(cid, t), name(last, t)),
                            raw='33-byte last byte %d' % last, proven=True))

    # Wheels.
    for t, cid, w, on, bits in r['parts']:
        out.append(dict(t=t, kind='wheel off' if on else 'wheel back', car=cid, other=None,
                        text='%s %s %s' % (name(cid, t), 'loses the' if on else 'gets back the', WHEELS[w])
                        + ('' if WHEEL_SEEN[w] else '  (not watched yet)'),
                        raw='part bits 0x%05x' % bits, proven=WHEEL_SEEN[w]))

    # Wings. A new one is told with the pit stop (pitstops.py).
    for t, cid, w, on, bits in r['wing']:
        if on:
            out.append(dict(t=t, kind='wing off', car=cid, other=None,
                            text='%s loses the %s wing%s' % (name(cid, t), 'front' if w == 4 else 'rear', '' if w == 4 else '  (not watched yet)'),
                            raw='part bits 0x%05x' % bits, proven=w == 4))

    # Pit stops: stopped (3) in the box, and the stops rF2 has no 3 for.
    have = []
    for t, cid, v, byte in r['pit']:
        if v == 3:
            s = min(pitstops.stops(race).get(cid, ()), key=lambda s: abs(t - s['box']), default=None)
            s = s if s and s['rec3'] is not None and abs(s['rec3'] - t) < .01 else None
            have.append(id(s))
            out.append(dict(t=t, kind='pit stop', car=cid, other=None, stop=s,
                            text='%s stops in the pit box' % name(cid, t) + (': ' + pitstops.text(s) if s else ''),
                            raw='pit state byte 0x%02x' % byte, proven=True))
    for cid, lst in pitstops.stops(race).items():
        for s in lst:
            if id(s) not in have:
                out.append(dict(t=s['box'], kind='pit stop', car=cid, other=None, stop=s,
                                text='%s stops in the pit box: %s' % (name(cid, s['box']), pitstops.text(s)),
                                raw='no "stopped" record; in the pit lane and below 1 km/h', proven=True))

    # Driver changes: the stints of the replay's header, see drivers.py.
    begin = max(start, r['order'][0][0] if r['order'] else 0.0)
    for cid in ros:
        st = drivers.rows(race, cid)
        for (_, old), (t, new) in zip(st, st[1:]):
            if t >= begin:
                out.append(dict(t=t, kind='driver change', car=cid, other=None, text='%s takes over from %s' % (new, old),
                                raw='replay header: a stint of %s begins at %.2f' % (new, t), proven=True))

    # Off track: all 4 wheels past the road edge, see offtrack.py.
    for a, b, cid, side, m in race.get('off') or ():
        out.append(dict(t=a, kind='off track', car=cid, other=None, off=b - a,
                        text='%s goes off on the %s, %s' % (name(cid, a), side, 'for %.1f s' % (b - a) if b - a < 60 else 'and stays there'),
                        raw='4 wheels past the edge, most %.1f m' % m, proven=True))

    # Passes: two cars swap places in rF2's own running
    # order between one ~4 s record and the next, after the start, neither in
    # the pit lane at that moment.
    def in_pits(cid, t):
        return pitstops.in_lane(race, cid, t)
    prev = None
    for t, order in r['order']:
        if t < start or not order:
            prev = None if t < start else order
            continue
        if prev:
            was = {c: i for i, c in enumerate(prev)}
            for i, c in enumerate(order):
                if c not in was:
                    continue
                for c2 in order[i + 1:]:
                    if c2 in was and was[c2] < was[c] and not in_pits(c, t) and not in_pits(c2, t):
                        out.append(dict(t=t, kind='pass', car=c, other=c2,
                                        text='%s passes %s for P%d, sector %d' % (name(c, t), name(c2, t), i + 1,
                                                                                 sector_at(race, c, t)),
                                        raw='order P%d->P%d' % (was[c] + 1, i + 1), proven=True))
        prev = order

    import moments                          # spins, close rejoins, places won in the pits; passes that were none go
    out = moments.add(race, out, name, lambda c: ((race.get('results') or {}).get(c) or {}).get('group') or ros[c].get('carClass', ''))      # the class it raced in; carClass is the model
    out.sort(key=lambda e: e['t'])
    # Single-car contact records: another car within NEAR m at that moment
    # (positions snapshotted with the record) = hit it, else the wall.
    paired = [e for e in out if e['kind'] == 'contact']
    for e in out:
        if e['kind'] == 'contact1':
            # Part of a paired contact of the same car within JOIN s: the
            # same hit, not a new one -- join it there (seen MP R1 2 105.06
            # a pair + one car alone at 105.08, with a third nearest).
            p = next((q for q in paired if e['car'] in (q['car'], q['other'])
                      and abs(q['t'] - e['t']) <= JOIN), None)
            if p is not None:
                p['raw'] += ' || ' + e['raw']
                e['kind'] = 'drop'
                continue
            snap = e.pop('_snap')
            near = _near(snap.get(e['car']), e['car'], snap)
            e['kind'] = 'contact' if near is not None else 'wall'
            if near is not None:
                e['other'] = near
                e['text'] += ' and %s (no record for them)' % name(near, e['t'])
            else:
                e['text'] += ' hits the wall'
    # One hit gives a burst of records: the same car (and partner) within
    # JOIN s is one event, keeping the first record's time and adding the
    # rest's raw bytes.
    joined, last = [], {}
    for e in out:
        if e['kind'] in ('contact', 'wall'):
            k = (e['kind'], frozenset((e['car'], e['other'])))
            j = last.get(k)
            if j is not None and e['t'] - j['_end'] <= JOIN:
                j['_end'] = e['t']
                j['n'] = j.get('n', 1) + 1
                j['raw'] += ' || ' + e['raw']
                continue
            e['_end'] = e['t']
            last[k] = e
        joined.append(e)
    out = [e for e in joined if e['kind'] != 'drop']
    for e in out:
        e.pop('_end', None)
        e['lap'] = lap_at(race, e['car'], e['t']) if e['car'] is not None else None
        e['clock'] = clock(e['t'] - start) if e['t'] >= start else '-' + clock(start - e['t'])
    return out


def lap_at(race, cid, t):
    """The lap the car is on: 1 until its first S/F crossing; after a S/F
    crossing whose byte 8 is L (laps done before it, 0 at the first), L + 2.
    Crossings of the warm-up lap do not count (they have L = 0 too).
    Checked 12 Dec 2026: one car at 816.9 s, this gives 6, rF2's
    replaymetrics lapNumber 6."""
    ets, rows = line_rows(race, cid)
    i = bisect_right(ets, t)
    return rows[i - 1][1] + 2 if i else 1


def line_rows(race, cid):
    """([time], [(time, laps done before, lap time)]) of the car's finish line crossings after the
    green, in the order of the replay. A number that comes twice: only the later crossing counts, it
    ends that lap (as directing.Race.laps). Seen at a rolling start (the roll over the line and the end
    of lap 1 both have 0: Spa 24 h) and after a long stop out on the track (Castle Combe, car 27)."""
    kept = race.setdefault('_line', {})
    if cid not in kept:
        start = green(race['raw'])
        rows = [(et, l, el) for et, l, line, el in race['raw']['cross'].get(cid, ()) if line == 0 and et > start]
        last = {x[1]: i for i, x in enumerate(rows)}
        rows = [x for i, x in enumerate(rows) if last[x[1]] == i]
        kept[cid] = [x[0] for x in rows], rows
    return kept[cid]


def clock(s):
    s = round(max(0.0, s), 1)
    h, m = int(s // 3600), int(s % 3600 // 60)
    return ('%d:%02d:%04.1f' % (h, m, s % 60)) if h else ('%d:%04.1f' % (m, s % 60))


def behind(race, car, t):
    """The car right behind `car` in rF2's own running order at time t
    (the last order record at or before t), or None."""
    last = None
    for tt, order in race['raw']['order']:
        if tt > t:
            break
        last = order
    if not last or car not in last:
        return None
    i = last.index(car)
    return last[i + 1] if i + 1 < len(last) else None


def sector_at(race, cid, t):
    """The sector the car is in at t, from its own crossing records: after
    the S1 line (line 1) sector 2, after S2 (line 2) sector 3, after S/F
    (line 0) or before any crossing sector 1."""
    sec = 1
    for et, l, line, el in race['raw']['cross'].get(cid, ()):
        if et > t:
            break
        sec = {1: 2, 2: 3, 0: 1}.get(line, sec)
    return sec


def track_map(race, progress=None):
    """The track's AI path (rF2's own waypoints with their lap distance,
    wp_score), via the old project's trackaiw. None if not found."""
    import os, trackaiw, findrf2
    root = findrf2.find(race['path'], deep=False)      # the loader has already done the slow search
    if not root:
        race['map_note'] = 'rF2 was not found on this PC: no track map, corners or lap distances'
        return None
    cache = os.path.join((os.path.dirname(sys.executable) if getattr(sys, 'frozen', False) else os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), 'work', 'aiwcache')
    m, note = trackaiw.load(race['track'], 0, root, cache, progress, race.get('track_dir'))
    race['map_note'] = note
    return m


def lap_dist(race, m, cid, t):
    """The car's distance along the lap at t (m): its position at t from the
    replay, then the nearest AI path point's lap distance (rF2's wp_score).
    Map points are (x, -z)."""
    import bisect
    tr = race['raw']['track'].get(cid)
    if not tr or not m:
        return None
    i = int(np.searchsorted(tr.col(0), t, 'right')) - 1
    if i < 0:
        return None
    _, x, z = tr[i]
    pts, dist = m['points'], m['dist']
    if not len(pts):
        return None
    if _PTS.get('of') is not pts or _PTS['n'] != len(pts):       # the map's points as one array, made once
        _PTS.update(of=pts, n=len(pts), xy=np.asarray(pts, float).reshape(-1, 2))
    p = _PTS['xy']
    return dist[int(((p[:, 0] - x) ** 2 + (p[:, 1] + z) ** 2).argmin())]


_PTS = {}
