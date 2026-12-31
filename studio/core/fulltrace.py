"""Every car record of a replay at its own time: position, speed, gear, pedals, steering, engine speed.

raceread keeps one record every 0.1 s, which is enough for the events and far too little for a pedal trace.
Here nothing is left out and nothing is smoothed. How often a car is recorded is up to rF2: the car of the PC
that saved the replay 100 times a second, the others about 44 times (every 0.01 s for a while, then about
0.07 s nothing).

    f = fulltrace.load(path, progress=None)
    f.cars                  the car ids, f.length the last time of the replay
    c = f.car(cid)          numpy arrays, all of the same length:
    c.t                     session clock, s (never goes back)
    c.x, c.y, c.z           m, the game's own axes (the maps use x, -z)
    c.speed                 km/h
    c.gear                  -1, 0, 1 ...
    c.throttle, c.brake     0 to 100 %
    c.steer                 -100 to 100 %, + = right
    c.rpm                   engine, 1/min; None if the replay has none for this car
    c.yaw                   rad, as in the file
    c.part(t0, t1)          the same, from t0 to t1

WHAT IT RESTS ON (28 Dec 2026, replays against rF2's own telemetry of the car of the PC that recorded them, 100 a second)
  time      the tick's time plus the record's fifth byte: each 10 is 2.5 ms, each 1 is 0.2 ms. PannoniaRing R1 1:
            place wrong by 0.094 m (rms) without the byte, 0.005 m with it; Castle Combe R1 1 0.095 and 0.004.
            Pedals, steering and engine speed follow the same clock. In Sachsenring R1 2 and Barbagallo R1 1 the byte
            is only 0 or 1: there it makes good what the f32 time has lost. rF2's telemetry gives the time of the same
            pedals, steering, speed and engine speed as 2.5 ms later, that of the same place not (0.1 ms).
  pedals    6 bits, so steps of 1.6 %. They are what the game drives with ("filtered" in the telemetry: with the
            automatic blip and lift), not what the foot does. Throttle is rounded to the nearest step, brake down:
            it reads up to 1.6 % too little, 0.7 % on average. 63 = 100 %.
  steering  bits 0-9, 1 to 1023, centre 512, 511 steps to each side: error 0.05 % on average. Bit 10 was 0 in all
            47 million records of 157 replays. + = right, as in rF2's telemetry; on a map of (x, -z) with y pointing DOWN the screen it is right too, with y up it is mirrored.
  engine    bits 18-31: rad/s times 7. Error 0.4 1/min on average in Sachsenring R1 2 and Barbagallo R1 1, 1 and 4 in the other two.
              Only the car of the recording PC could be compared; for the others it fits their speed in each gear.
  speed     three speeds along the car's axes, see raceread.drive: error 0.03 km/h on average.
Records of a car that has not been placed yet (x about 1e18) are left out, as everywhere else in the program.

THE FILE (made by rust/skrread, mode "full", or by the Python reader below: the same bytes)
  "SKRFULL1", f64 last time, u64 cars, u64 size of the whole file, then for each car u64 id, u64 records, u64 where
  its columns begin, f64 first time, f64 last time, u64 records not placed, u64 records not later than the one before.
  Then for each car its columns, each beginning at a multiple of 8: see COLS. Pedals, steering and engine speed are
  kept as in the replay (steering: bits 0-10) and made into % here.
  The file is not packed: numpy opens it as it lies on the disk (memmap) and only what is used is read. So every array of a Car
  is a piece of the file, not to be written to.

Used by teltrace.py (load, on its reading thread) and lapaxis.py."""
import ctypes
import hashlib
import os
import re
import struct
import subprocess
import sys
import threading
import time
import zlib

import numpy as np

import raceread
import vcrdecode

VERSION = 1               # of the file and of what is in it: a change here reads every replay again
LIMIT = 4 << 30           # bytes kept in all, the longest unused go first
HERE = os.path.dirname(sys.executable) if getattr(sys, 'frozen', False) else os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DIR = os.path.join(HERE, 'work', 'fulltrace')
MAGIC = b'SKRFULL1'
HEAD, CAR = struct.Struct('<8sdQQ'), struct.Struct('<3Q2d2Q')      # the head, and one car in it: see THE FILE
COLS = (('t', '<f8'), ('x', '<f4'), ('y', '<f4'), ('z', '<f4'), ('speed', '<f4'), ('yaw', '<f4'),
        ('steer', '<u2'), ('rpm', '<u2'), ('gear', 'i1'), ('throttle', 'u1'), ('brake', 'u1'))
ROW = np.dtype(list(COLS))                 # one record in the file on the way (35 bytes)
RPM = 60 / (2 * np.pi * 7)                 # rad/s times 7 -> 1/min
_LOCK = threading.Lock()                   # one replay at a time


class Car:
    """One car's records as columns, see above. raw: the columns as they are in the replay."""

    def __init__(self, cid, raw):
        self.id, self.raw, self._made = cid, raw, {}

    def __len__(self):
        return len(self.raw['t'])

    t = property(lambda s: s.raw['t'])
    x = property(lambda s: s.raw['x'])
    y = property(lambda s: s.raw['y'])
    z = property(lambda s: s.raw['z'])
    speed = property(lambda s: s.raw['speed'])
    yaw = property(lambda s: s.raw['yaw'])
    gear = property(lambda s: s.raw['gear'])
    throttle = property(lambda s: s._once('throttle', lambda v: raceread.PEDAL[v]))
    brake = property(lambda s: s._once('brake', lambda v: raceread.PEDAL[v]))
    steer = property(lambda s: s._once('steer', lambda v: np.maximum(((v & 1023).astype(float) - 512) / 5.11, -100.0)))
    rpm = property(lambda s: s._once('rpm', lambda v: v * RPM if v.any() else None))

    def _once(self, name, make):
        """The column in its unit, worked out the first time it is asked for."""
        if name not in self._made:
            self._made[name] = make(self.raw[name])
        return self._made[name]

    def part(self, t0, t1):
        """A Car with only the records from t0 to t1, both included."""
        i, j = int(np.searchsorted(self.t, t0, 'left')), int(np.searchsorted(self.t, t1, 'right'))
        c = Car(self.id, {k: v[i:j] for k, v in self.raw.items()})
        c._made = {k: v if v is None else v[i:j] for k, v in list(self._made.items())}
        if 'rpm' not in c._made and self.raw['rpm'].any():      # a part in which the engine stands still has 0, not None
            c._made['rpm'] = c.raw['rpm'] * RPM
        return c


class Full:
    """An opened file. It stays open (the arrays are parts of it) as long as this or one of its cars is in use."""

    def __init__(self, file, path=None):
        """ValueError if the file is not whole."""
        self.file, self.path = file, path
        size = os.path.getsize(file)
        if size < HEAD.size:
            raise ValueError('not whole')
        m = self._m = np.memmap(file, np.uint8, 'r')
        magic, self.length, n, end = HEAD.unpack_from(m, 0)
        if magic != MAGIC or end != size or n > 256 or HEAD.size + n * CAR.size > size:
            raise ValueError('not whole')
        self._at = {}                      # car -> (its columns, records not placed, records not later than the one before)
        for i in range(n):
            cid, k, o, first, last, unplaced, back = CAR.unpack_from(m, HEAD.size + i * CAR.size)
            if not k or _columns(o, k)[1] > size:
                raise ValueError('not whole')
            c = {q: m[a:a + k * np.dtype(d).itemsize].view(d) for (q, d), a in zip(COLS, _columns(o, k)[0])}
            if c['t'][0] != first or c['t'][-1] != last:
                raise ValueError('not whole')
            self._at[cid] = c, unplaced, back
        self._cars = {}
        self.cars = list(self._at)

    def __contains__(self, cid):
        return cid in self._at

    def car(self, cid):
        """KeyError if the replay has no record of this car."""
        if cid not in self._cars:
            raw, _, back = self._at[cid]
            if back:                       # 47 million records of 155 replays: only equal times, in two replays made by Studio itself
                k = np.argsort(raw['t'], kind='stable')
                raw = {q: v[k] for q, v in raw.items()}
            self._cars[cid] = Car(cid, raw)
        return self._cars[cid]

    def unplaced(self, cid):
        """How many records of the car were left out because it had no place yet."""
        return self._at[cid][1]


def _columns(o, n):
    """([where each column of a car begins], where the next car begins): n records from o."""
    at = []
    for _, d in COLS:
        at.append(o)
        o = o + n * np.dtype(d).itemsize + 7 & ~7
    return at, o


def _start(path):
    """Where the records begin in the unpacked replay (as raceread.read)."""
    try:
        return vcrdecode.parse_header(vcrdecode.load_head(path))[1]
    except Exception:
        return vcrdecode.parse_header(vcrdecode.load_head(path, 64 << 20))[1]


def _fast(path, start, out, progress):
    """Written by bin/skrread.exe? False when there is no such program, an older one, or a replay that ends too early: then
    _python does it. SKRREAD=0 in the environment switches it off (for tests). The program writes 'P 0.42' lines for the
    progress and OK at the end. progress may raise an error to stop it."""
    exe = raceread._exe()
    if not exe or os.environ.get('SKRREAD') == '0':
        return False
    try:
        pr = subprocess.Popen([exe, 'full', path, str(start), out], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
                              # 0x08000000: no console window
                              creationflags=0x08000000 if os.name == 'nt' else 0, text=True)
    except OSError:
        return False
    ok = False
    try:
        with pr.stdout:
            for line in pr.stdout:
                if line.startswith('P ') and progress:
                    progress(float(line[2:]))
                ok = ok or line.startswith('OK')
        return pr.wait() == 0 and ok
    finally:
        if pr.poll() is None:              # progress raised an error, to stop: the program too, and what it left
            pr.kill()
            pr.wait()
        _remove(out + '.rows')


def _signed(v, bits):
    """The lowest `bits` bits of v as a number that can be below 0."""
    return v - (v >> bits - 1 << bits)


def _rows(b, at, t, b2, b4):
    """The records whose 65 bytes begin at `at` in b, as ROW. t: the time of their tick; b2, b4: bytes 3 and 5 of the event's
    head (the gear + 8, times 2; the time within the tick)."""
    p = np.frombuffer(b, np.uint8)[at[:, None] + np.arange(65)]
    r = np.empty(len(at), ROW)
    r['t'] = t.astype(float) + b4 // 10 * 0.0025 + b4 % 10 * 0.0002             # vcrdecode.read_stream
    xyz = np.frombuffer(p[:, 41:53].tobytes(), '<f4').reshape(-1, 3)
    r['x'], r['y'], r['z'] = xyz.T
    v = sum(p[:, 8 + i].astype(np.int64) << 8 * i for i in range(5))
    a, h, d = _signed(v & 0x3fff, 14) / 32, _signed(v >> 14 & 0xfff, 12) / 20, _signed(v >> 26 & 0x3fff, 14) / 32
    r['speed'] = 3.6 * np.sqrt(a * a + h * h + d * d)                           # raceread.drive
    r['yaw'] = np.frombuffer(p[:, 57:61].tobytes(), '<f4')
    i = np.frombuffer(p[:, :4].tobytes(), '<u4')
    r['steer'], r['rpm'], r['throttle'], r['brake'] = i & 0x7ff, i >> 18, i >> 11 & 63, p[:, 36] & 63
    r['gear'] = (b2.astype(int) >> 1) - 8
    return r


def _python(path, start, out, progress):
    """The same file, written without skrread.exe. A replay that ends too early is read as far as it goes."""
    # The records of all cars come mixed: each lot goes to a second file (out.rows), car by car, and from there into columns.
    # So a long replay does not have to fit in the memory.
    size, parts, info, total = max(1, os.path.getsize(path)), {}, {}, 0.0      # parts: car -> [(place in out.rows, records)]
    F32 = np.dtype('<f4')
    try:
        with open(path, 'rb') as file, vcrdecode.unpacked(file) as f, open(out + '.rows', 'w+b') as spool:
            def more(n):
                got, have = [], 0
                try:
                    while have < n:
                        b = f.read1(min(n - have, 4 << 20))
                        if not b:
                            break
                        got.append(b)
                        have += len(b)
                except (EOFError, zlib.error):
                    pass                                   # what came before is kept; the next read gives the same error
                return b''.join(got)

            more(start)
            buf, eof = b'', False
            while not eof:
                b = more(16 << 20)
                eof = not b
                if progress:
                    progress(min(1.0, file.tell() / size))
                buf, o, found = buf + b, 0, []
                while len(buf) - o >= 6:                   # whole ticks only
                    t, n = vcrdecode.TICK.unpack_from(buf, o)
                    q, mine = o + 6, []
                    # an event: car, length, more length and gear, kind, time within the tick, then its bytes. A car's record
                    # has 65; 255 is no car. q = None: the tick goes on in the next lot
                    for _ in range(n):
                        if len(buf) - q < 5:
                            q = None
                            break
                        ln = buf[q + 1] | (buf[q + 2] & 1) << 8
                        if ln == 65 and not buf[q + 3] & 0xf8 and buf[q] != 255:
                            mine.append((q + 5, t, buf[q], buf[q + 2] & 0x7f, buf[q + 4]))
                        q += 5 + ln
                        if q > len(buf):
                            q = None
                            break
                    if q is None:
                        break
                    found += mine
                    o, total = q, t
                # x about 1e18: the car has no place yet
                if found:
                    at, t, cid, b2, b4 = (np.array(v) for v in zip(*found))
                    rows = _rows(buf, at, t.astype(F32), b2, b4)
                    placed = (abs(rows['x'].astype(float)) < 1e5) & (abs(rows['z'].astype(float)) < 1e5)
                    for c in np.unique(cid).tolist():
                        r = rows[(cid == c) & placed]
                        i = info.setdefault(c, dict(n=0, first=0.0, last=0.0, unplaced=0, back=0))
                        i['unplaced'] += int(((cid == c) & ~placed).sum())
                        if not len(r):
                            continue
                        if not i['n']:
                            i['first'] = float(r['t'][0])
                        elif r['t'][0] <= i['last']:
                            i['back'] += 1
                        i['back'] += int((np.diff(r['t']) <= 0).sum())
                        i['n'] += len(r)
                        i['last'] = float(r['t'][-1])
                        parts.setdefault(c, []).append((spool.tell(), len(r)))
                        spool.write(r.tobytes())
                buf = buf[o:]
            ids = sorted(parts)
            head, where, end = [], {}, HEAD.size + CAR.size * len(ids)
            for c in ids:
                i = info[c]
                head.append(CAR.pack(c, i['n'], end, i['first'], i['last'], i['unplaced'], i['back']))
                where[c], end = _columns(end, i['n'])
            with open(out, 'wb') as g:
                g.truncate(end)
                g.write(HEAD.pack(MAGIC, total, len(ids), end) + b''.join(head))
                for c in ids:
                    at = where[c]
                    for a, n in parts[c]:
                        spool.seek(a)
                        r = np.frombuffer(spool.read(n * ROW.itemsize), ROW)
                        for k, (q, _) in enumerate(COLS):
                            g.seek(at[k])
                            v = r[q].tobytes()
                            g.write(v)
                            at[k] += len(v)
    finally:
        _remove(out + '.rows')


def _remove(p):
    try:
        os.remove(p)
        return True
    except OSError:                        # not there, or in use
        return False


def _names(path):
    """(the kept file of this replay as it is now, what the names of all its files begin with)."""
    st = os.stat(path)
    a = hashlib.sha1(os.path.abspath(path).lower().encode('utf-8', 'replace')).hexdigest()[:20]
    b = hashlib.sha1(repr((st.st_size, st.st_mtime_ns, VERSION)).encode()).hexdigest()[:12]
    return os.path.join(DIR, '%s-%s.full' % (a, b)), a


def _open(p, path):
    """The kept file as a Full, or None if there is none or it is not whole."""
    try:
        f = Full(p, path)
        os.utime(p)                        # used now
        return f
    except (OSError, ValueError, struct.error):
        return None


def _runs(name):
    """Does the program that writes this .part file still run? Its number is in the name."""
    m = re.search(r'\.(\d+)\.part', name)
    if not m or int(m[1]) == os.getpid() or os.name != 'nt':
        return True
    # 0x1000: may ask about it; error 5: access denied; 259: still running
    k = ctypes.windll.kernel32
    h = k.OpenProcess(0x1000, False, int(m[1]))
    if not h:
        return k.GetLastError() == 5                   # it is there, but not ours to ask
    code = ctypes.c_ulong()
    k.GetExitCodeProcess(ctypes.c_void_p(h), ctypes.byref(code))
    k.CloseHandle(ctypes.c_void_p(h))
    return code.value == 259


def _tidy(keep, mine):
    """Files of this replay as it was before, what a stopped program left, and the longest unused above the limit."""
    old = []
    for e in os.scandir(DIR):
        try:
            st = e.stat()
        except OSError:
            continue
        if e.path == keep:
            old.append((float('inf'), st.st_size, e.path))
        elif e.name.endswith('.full'):
            if not (e.name.startswith(mine) and _remove(e.path)):
                old.append((st.st_mtime, st.st_size, e.path))
        elif '.part' in e.name and (time.time() - st.st_mtime > 86400 or not _runs(e.name)):
            _remove(e.path)
    total = 0
    for _, size, p in sorted(old, reverse=True):
        total += size
        if total > LIMIT and p != keep and _remove(p):
            total -= size


def ready(path):
    """Is this replay kept already, so that load() is fast?"""
    try:
        return os.path.isfile(_names(path)[0])
    except OSError:
        return False


def load(path, progress=None):
    """The replay's Full. progress: called with the share of the replay read, 0 to 1. OSError or ValueError if
    the replay cannot be read or there is no room for the file."""
    with _LOCK:
        p, mine = _names(path)
        f = _open(p, path)
        if f:
            return f
        os.makedirs(DIR, exist_ok=True)
        part = '%s.%d.part' % (p, os.getpid())            # another program may be making the same file
        try:
            start = _start(path)
            if not _fast(path, start, part, progress):
                _python(path, start, part, progress)
            Full(part)                                     # is it whole?
            try:
                os.replace(part, p)
            except OSError:                                # another program was faster and has its file open
                if not _open(p, path):
                    raise
        finally:
            _remove(part)
        f = _open(p, path)
        if not f:
            raise OSError('the file made from the replay cannot be opened: %s' % p)
        _tidy(p, mine)
        return f
