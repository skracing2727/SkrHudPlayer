"""Timing straight out of an rFactor 2 .Vcr replay -- no recorder plugin.

WHAT STUDIO USES OF THIS FILE: unpacked, load_head, parse_header (with find_stream) and TICK,
by raceread.py and fulltrace.py, plus load in the tools. Studio's own reader of the records is
raceread.py. The timing code here (read_stream, decode and all it needs, Frames, compare) comes
from the older program SkrHudPlayer and nothing in Studio calls it (searched 30 Dec 2026). It also
looks for a program vcrfast.exe that Studio does not have; without it the Python code does the work.
racecache.py makes a checksum of this file: any change here, also in a comment, makes a Studio
that runs from source read every race again once (the built program goes by its own date).

WHY THIS EXISTS. The HUD's timing comes from a .skrrec, recorded live by the
rF2SkrRecorder plugin, because nothing in rF2 serves timing while a replay
plays back. But the replay FILE carries everything rF2 needs to redraw the
race, and that turns out to include the timing: every car's position 9 to
100 times a second (fewer with more cars), every sector and lap crossing to the millisecond, pit lane
entries and exits, and every few seconds rF2's own running order. This reads
all of that and rebuilds a recording-shaped dict from it, so a race nobody
recorded can still get a timing tower.

STATUS: validated against live recordings of three races -- Silverstone
2016 Endurance R1 1 (11 cars, 17 laps), Istanbul R1 25 and Hockenheim R1 13
(31 AI cars each). Run this file with --compare to repeat that check on any
replay that has a recording. Races only: the running order is built from
race distance, which means nothing in practice or qualifying.

THE FORMAT (measured)

  * gzip, or plain when rF2's "Compress Replay" is 0. Decompressed: a text-ish header (mod, track, scoring defaults),
    then one entry per car: slot id byte, name length byte, name, NUL,
    vehicle class as u16 length + text, a 64-hex hash glued to the .VEH file
    name. The header ends with the replay's last time (f32) and the event
    stream starts immediately after it. vcrformat.py has the exact layout.
  * The stream is TICKS: f32 time, u16 event count, then that many events.
  * Every event: id (car slot, or 255 for the session), a 9-bit payload
    length (byte 1, plus bit 0 of byte 2), byte 2 (type bits above the
    length bit), byte 3 (type), byte 4 (sub-tick), then the payload.
    Written as in the public description: class = byte 3 >> 5, type =
    (byte 2 & 0x7f) >> 1. "3-6" in comments means class 3, type 6.
  * The top bit of byte 2 and the low 3 bits of byte 3 are not part of the
    type: together they are the number of the session, (byte 3 & 7) << 1 |
    byte 2 >> 7: 1-4 practice, 5-8 qualifying, 9 warm-up, 10-13 race. Equal
    to the session in the header in all 174 replays looked at (their first
    MB, 30 Dec 2026), but for a few records of the session before or after
    at either end. Below, the values are those of a race (5 and 0).
  * Ticks are NOT in order of time: some are up to 1.5 s earlier than the
    one before. The records of one car are.
  * Byte 4 is a sub-tick: each 10 is a further 2.5 ms (a quarter of the
    100 Hz tick), each 1 a further 0.2 ms. Ignoring it makes cars jitter by
    up to 7.5 ms -- 0.6 m at speed.

  Events used here (len = payload bytes):

    car state     len 65, type 0x05        world x,y,z f32 at payload +41;
                                           driver inputs bit-packed at the
                                           start (see INPUTS below)
    crossing      len 16/19, type 0x7d,    f32 time-into-lap, f32 ET of the
                  byte2 0x0c               crossing, u8 lap, top 2 bits of the
                                           next byte = line (1 S1, 2 S2, 0 S/F)
    pit lane      len 4, type 0x25,        f32 ET; toggles in/out of the pit
                  byte2 0x0e               lane (incomplete -- see below). In 4
                                           races looked at it came before the
                                           green and once a car's race was over,
                                           never at a pit stop
    to garage     len 5, type 0x7d,        u8, f32 lap distance; a car leaving
                  byte2 0x1e               the session (retired, or parked)
    session state id 255, type 0x7d,       u8 n, 3 f32 session best lap and
                  byte2 0x60/0x61          S1 / S1+S2, i32 lap limit, f32 end
                                           ET (timed race), n slot ids: rF2's
                                           running order. Every ~4 s.
    session name  id 255, type 0x5d,       ASCII ("Race")
                  byte2 0x26
    player inputs len 40, type 0x2d,       only the recording PC's own car
                  byte2 0x30

INPUTS (car state, every car; matched 2026-11-03 against the
player's own logged pedals at Kyalami: brake p99 error 1.7 %, steering r 0.995)
    bits 0-10  of the payload   steering, 0..2047, centre 512 (+-512 = full lock)
                                (it is bits 0-9, 1..1023: bit 10 was 0 in all 47
                                million records of 157 replays, 28 Dec 2026)
    bits 11-16                  throttle, 0..63
    byte 36 & 63                brake, 0..63

KNOWN GAPS
  * Pit lane events: present for most transitions but not all (some
    pre-race exits are missing). Validated only on a race with no pit stops.
    The pit state record (5-2) is the one that comes at pit stops.
  * Tyre types: not read here. They are in record 2-16, see raceread.py.
  * The end of a race is not found when rF2 writes a new end time after the
    finish: _decode takes the last one in the file.
  * On some races laps are counted wrong (a race of 21 laps gave 19; another
    "ended" on lap 9 of 34, 1 Dec 2026). Cause not found.
  * Gaps are computed as "how long since the car ahead was exactly here",
    which is the broadcast definition. rF2's live figure is an estimate
    that wobbles about half a second around it through corners.
"""
import bisect
import gzip
import math
import os
import re
import struct
import sys
import zlib
from collections import defaultdict

import numpy as np

import drivers

F32 = struct.Struct('<f')
TICK = struct.Struct('<fH')
XYZ = struct.Struct('<3f')
INT_MAX = 2147483647                     # what rF2 writes as lap limit when there is none
# The session code rF2 puts in a replay's file name: "<track> R1 25.Vcr".
SESSION_IN_NAME = re.compile(r'\s+(P\d+|Q\d+|R\d+|WU)\s+\d+(\s.*)?$')


# ------------------------------------------------------------------ reading

def _part(progress, lo, hi):
    """A progress callback for one stage, mapped onto its share of the whole."""
    if not progress:
        return None
    return lambda f: progress(lo + (hi - lo) * min(max(f, 0.0), 1.0))


def unpacked(raw):
    """An open replay file, to read unpacked. With "Compress Replay" 0 rF2 writes it plain, starting with "//".
    raw: opened 'rb'; it stays the caller's to close, and its tell() is how far the file on disk has been read."""
    gz = raw.read(2) == b'\x1f\x8b'
    raw.seek(0)
    return gzip.GzipFile(fileobj=raw) if gz else raw


def load(path, progress=None):
    """The decompressed replay. Read in pieces so a progress bar can follow
    it: how far through the COMPRESSED file we are is always known, even
    though the size it inflates to is not."""
    size = max(1, os.path.getsize(path))
    parts = []
    with open(path, 'rb') as raw, unpacked(raw) as f:
        while True:
            b = f.read(8 << 20)
            if not b:
                break
            parts.append(b)
            if progress:
                progress(raw.tell() / size)
    return b''.join(parts)


def parse_header(d):
    """Roster and setup from the text-ish header. Returns (info, stream start).

    d: the first bytes of the unpacked replay (load_head) or all of it. info: mod, track (the text of "Layout",
    '' if there is none), safetyCar (its .veh, lower case), raceLaps and raceMinutes as the rules file has them,
    roster = {slot: id, driver, vehicle (.veh), carClass (the car's model, not its racing class), safetyCar}.
    When drivers share a car, or a driver takes another car, the header has an entry for each: the last one stays in the
    roster, drivers.stints and drivers.cars_in have them all. Stream start: the offset of the first tick in the unpacked bytes.
    ValueError if no start is found.

    This searches for text that looks like an entry; it was written before the exact layout was known
    (vcrformat.parse_header goes from field to field)."""
    head = d[:min(len(d), 200000)]          # the longest header seen has 73,110 bytes (24 h race, 332 stints)
    info = {'mod': '', 'track': '', 'safetyCar': '', 'raceLaps': None,
            'raceMinutes': None, 'roster': {}}
    m = re.search(rb'Mod Name = ([^\r\n\x00]+)', head)
    if m:
        info['mod'] = m.group(1).decode('latin-1').strip()
    m = re.search(rb'Layout = ([^\r\n\x00]+)', head)
    if m:
        info['track'] = m.group(1).decode('latin-1').strip()
    m = re.search(rb'SafetyCar = ([^\r\n\x00]+)', head)
    if m:
        info['safetyCar'] = m.group(1).decode('latin-1').strip().lower()
    for key, name in ((b'RaceLaps', 'raceLaps'), (b'RaceTime', 'raceMinutes')):
        m = re.search(key + rb' = (\d+)', head)
        if m:
            info[name] = int(m.group(1))

    # Driver entries: slot, length, name, NUL, u16 class length, class,
    # u16 length, version, u16 64, a 64-hex hash immediately followed by the
    # .VEH file name.
    # Names, classes and car files may have any letter (accents: one byte in
    # Windows' own alphabet, two or more as UTF-8), only no control bytes.
    last_end = 0                      # where the last car file name ends: the ticks begin somewhere after it
    vehs = list(re.finditer(rb'[0-9a-f]{64}([\x20-\x7e\x80-\xff]{1,200}?\.[Vv][Ee][Hh])', head))
    for exact in (True, False):       # False: a header laid out another way, the nearest entry before the car file
        for m in vehs:
            best = _entry(head, m.start(), exact)
            if best:
                slot, name, cls = best
                veh = _text(m.group(1))
                info['roster'][slot] = {'id': slot, 'driver': name, 'vehicle': veh,
                                        'carClass': cls,
                                        'safetyCar': veh.lower() == info['safetyCar']}
            last_end = m.end()
        if info['roster']:
            break

    try:
        start = find_stream(d, last_end, set(info['roster']) | {255})
    except ValueError:
        # a car the list above does not have (an entry that cannot be read):
        # the replay still opens, that one car is left out
        start = find_stream(d, last_end, None)
    return info, start


def _entry(head, end, exact):
    """(slot, driver, class) of the entry that ends at `end`, where its hash begins; None if there is none.
    Not exact: the last "slot, len, name, NUL, u16 len, class" in the 260 bytes before it.
    z: a zero byte that may be the one after the name; o: where that name would begin; cl, cls: the class text;
    e: the end of the class. Exact: a version text and the length of the hash (64, as u16) must fill the gap
    up to `end` completely. Where 260 and the longest name of 63 come from: reason not found."""
    lo = max(0, end - 260)
    best = None
    for z in range(lo + 3, end):
        if head[z]:
            continue
        for ln in range(1, min(63, z - lo - 2) + 1):          # the byte before the name is its length
            o = z - ln
            if head[o] < 32 or head[o] == 127:
                break
            if head[o - 1] != ln or z + 3 > len(head):
                continue
            cl = struct.unpack_from('<H', head, z + 1)[0]
            e = z + 3 + cl
            cls = head[z + 3:e]
            if not (0 < cl < 64 and len(cls) == cl and all(c >= 32 and c != 127 for c in cls)):
                continue
            if exact:
                if e + 4 > end or e + 4 + struct.unpack_from('<H', head, e)[0] != end or head[end - 2:end] != b'@\x00':
                    continue
            best = (head[o - 2], _text(head[o:z]), _text(cls))
            break
    return best


def _text(b):
    """Bytes of the header as text: UTF-8 when they are that, else latin-1 (drivers.header_text)."""
    return drivers.header_text(b)


def _plausible(d, o, ids, ticks=40):
    """Do `ticks` ticks in a row fit from offset o? ids: the slots that may occur, with 255.
    ids None: any slot will do; then more ticks must fit, and their times must not jump.
    A time may be up to 2 s before the last one: ticks are not in exact order (up to 1.5 s seen).
    The picture a later piece of a split replay begins with (picture()) may hold any slot and any number of events: it has
    number 103, which is in no driver list, and in a large field more than 400 events (24 h race, part 2: 688).
    raceread._before sees to it that what is old in it does not count as new.
    Where 40 ticks and 400 events come from: reason not found."""
    last, pic = None, picture(d, o)
    if pic:
        last, evs, o = pic
        ids = ids and ids | {e[0] for e in evs}
    for _ in range(ticks if ids is not None else 4 * ticks):
        if o + 6 > len(d):
            return False
        t, n = TICK.unpack_from(d, o)
        if not (t == t) or t < -1 or t > 1e6 or n == 0 or n > 400:
            return False
        if last is not None and (t < last - 2 or (ids is None and t > last + 60)):
            return False
        last = t
        o += 6
        for _ in range(n):
            if o + 5 > len(d) or (ids is not None and d[o] not in ids):
                return False
            o += 5 + (d[o + 1] | ((d[o + 2] & 1) << 8))
    return True


def picture(d, o):
    """The picture at the start of a piece that vcrsplit (or ghostvcr) made: (time, [(slot, b2, b3, payload)], offset of the
    tick after it), or None when the tick at o is no such picture. b2, b3: as raceread._small gets them.
    It is known by how it is made, not by how much is in it: the newest record of every kind, so no kind is there twice, with
    the time of the tick that follows, the same to the bit. None of the 171 replays by rF2 itself that were looked at begins
    with the same time twice (30 Dec 2026)."""
    if o + 6 > len(d):
        return None
    at = o
    t, n = TICK.unpack_from(d, o)
    if not -1 <= t <= 1e6 or n == 0:
        return None
    o += 6
    evs, kinds = [], set()
    for _ in range(n):
        if o + 5 > len(d):
            return None
        b2, b3 = d[o + 2] & 0x7F, (d[o + 3] & 0xF8) | 5
        typ, p = b2 >> 1, o + 5
        # the kind as vcrsplit._ticks has it: all gears of a car are one
        kind = (d[o], 'car') if b3 >> 5 == 0 and 7 <= typ <= 16 else (d[o], b3 >> 5, typ)
        if kind in kinds:
            return None
        kinds.add(kind)
        o = p + (d[o + 1] | ((b2 & 1) << 8))
        evs.append((kind[0], b2, b3, bytes(d[p:o])))
    return (t, evs, o) if o + 6 <= len(d) and d[o:o + 4] == d[at:at + 4] else None


def find_stream(d, after, ids):
    """First offset after the roster where the tick stream parses cleanly. after: the end of the last car's
    file name; the bytes between it and the first tick are searched one by one (at most 100,000).
    ids: see _plausible. ValueError when there is none."""
    for o in range(after, min(len(d), after + 100000)):
        if _plausible(d, o, ids):
            return o
    raise ValueError('event stream not found')


def read_stream(d, start, roster_ids, progress=None):
    """One pass over the ticks, keeping only what the timing needs. NOT used by Studio (see the top of the file).

    d: the whole unpacked replay; start: offset of the first tick; roster_ids is not used.
    Times: t is the tick's time (f32, s); positions and pedals get the sub-tick added (ts).
    In the loop: o = offset of the record, cid = car slot (255 = session), b1..b4 = the rest of its header,
    ln = payload length, p = offset of the payload. ValueError or IndexError when the replay is cut short."""
    pos = defaultdict(list)             # slot -> [(t, x, y, z)]
    cross = defaultdict(list)           # slot -> [dict]
    pit = defaultdict(list)             # slot -> [et]
    garage = defaultdict(list)          # slot -> [(t, lapDist)]
    states = []                         # session state snapshots
    inputs = defaultdict(int)
    drive = defaultdict(list)           # slot -> [(t, throttle, brake, steering)] raw codes
    # Penalties (lordp.github.io/rFactor2-VCR-format: class 2 type 5 given,
    # with its reason as text after 3 bytes; type 7 served): slot ->
    # [(t, +1 or -1, reason)]. Damage: the car state's detachable-part bits
    # (info2, bits 0-17: FL FR RL RR, front wing, rear wing, debris 0-11),
    # slot -> [(t, bits)] at each change.
    pens = defaultdict(list)
    damage = defaultdict(list)
    dmg_now = {}
    # The car's pit state (same class and type, 1 byte; found the same
    # day): 0x21 stop asked for, 0x22 into the pit lane, 0x23 stopped in the
    # box, 0x20 back out on track. slot -> [(t, state)]. The low 4 bits are
    # rF2's mPitState.
    pit_state = defaultdict(list)
    session_name = ''
    names = []                 # every one: a race replay can end on the next session's
    o, n_all = start, len(d)
    ticks = 0
    while o + 6 <= n_all:
        t, cnt = TICK.unpack_from(d, o)
        o += 6
        ticks += 1
        if progress and not ticks & 0xfff:
            progress(o / n_all)
        for _ in range(cnt):
            cid, b1, b2, b3, b4 = d[o], d[o + 1], d[o + 2], d[o + 3], d[o + 4]
            # The low 3 bits of the type byte and the top bit of b2 are the
            # number of the session (see the top of the file), 5 and 0 in a race:
            # set to that everywhere, so the values below fit every session.
            b3 = (b3 & 0xF8) | 5
            b2 &= 0x7F
            ln = b1 | ((b2 & 1) << 8)
            p = o + 5
            # Car state, about 50 a second for each car
            if b3 == 0x05 and ln == 65:
                x, y, z = XYZ.unpack_from(d, p + 41)
                if abs(x) < 1e5 and abs(z) < 1e5:      # 1e18 = not placed yet
                    ts = t + (b4 // 10) * 0.0025 + (b4 % 10) * 0.0002
                    pos[cid].append((ts, x, y, z))
                    # w: bits 0-10 steering, 11-16 throttle; brake is in byte 36
                    w = d[p] | (d[p + 1] << 8) | (d[p + 2] << 16)
                    drive[cid].append((ts, (w >> 11) & 63, d[p + 36] & 63, w & 2047))
                bits = (d[p + 4] | (d[p + 5] << 8) | (d[p + 6] << 16)) & 0x3FFFF
                if bits != dmg_now.get(cid, 0):
                    damage[cid].append((t, bits))
                dmg_now[cid] = bits
            elif b3 == 0x7d:                           # class 3
                # line crossing; el = -1: rF2 took the lap away (track limits)
                if b2 == 0x0c and ln in (16, 19):
                    el, et = struct.unpack_from('<2f', d, p)
                    cross[cid].append({'et': et, 'el': el, 'lap': d[p + 8],
                                       'line': d[p + 9] >> 6})
                elif (b2 >> 1) == 49 and ln == 1 and d[p] == 3 and cid != 255:
                    # Comes with every pit lane entry, also where the 0x22
                    # state record is missing: taken as one.
                    pit_state[cid].append((t, 0x22))
                # to the garage
                elif b2 == 0x1e and ln == 5:
                    garage[cid].append((t, F32.unpack_from(d, p + 1)[0]))
                # rF2's running order and the plan of the session, about every 4 s
                elif cid == 255 and (b2 >> 1) == 0x30 and ln >= 21:
                    k = d[p]
                    best = struct.unpack_from('<3f', d, p + 1)
                    laps = struct.unpack_from('<i', d, p + 13)[0]
                    end = F32.unpack_from(d, p + 17)[0]
                    states.append({'t': t, 'best': best, 'maxLaps': laps,
                                   'endET': end,
                                   'order': list(d[p + 21:p + 21 + k])})
            # Penalty given (its reason as text from byte 3) and penalty served
            elif (b3 >> 5) == 2 and (b2 >> 1) == 5 and 3 <= ln < 120 and cid != 255:
                pens[cid].append((t, 1, d[p + 3:p + ln].split(bytes(1))[0].decode('latin-1').strip()))
            elif (b3 >> 5) == 2 and (b2 >> 1) == 7 and ln >= 1 and cid != 255:
                pens[cid].append((t, -1, ''))
            # Pit state
            elif b3 == 0xa5 and (b2 >> 1) == 2 and ln == 1 and cid != 255:
                pit_state[cid].append((t, d[p]))
            # Edge of the pit lane
            elif b3 == 0x25 and b2 == 0x0e and ln == 4:
                pit[cid].append(F32.unpack_from(d, p)[0])
            # Only the car of the PC that saved the replay has these: counted, to find that car
            elif b3 == 0x2d and b2 == 0x30 and ln == 40:
                inputs[cid] += 1
            elif cid == 255 and b3 == 0x5d and b2 == 0x26 and 0 < ln < 40:
                session_name = d[p:p + ln].decode('latin-1')
                names.append(session_name)
            o = p + ln
    player = max(inputs, key=inputs.get) if inputs else None
    return {'pos': pos, 'drive': drive, 'cross': cross, 'pit': pit, 'garage': garage,
            'pens': pens, 'damage': damage, 'pitState': pit_state,
            'states': states, 'player': player, 'session': session_name,
            'sessions': names}


# ------------------------------------------------------------------ fast path
#
# read_stream's loop, done by the older program's vcrfast.exe (Rust; its source is there too, not in Studio).
# It writes the small records in stream order to events.bin and each car's
# positions to pos_<slot>.bin, which are read here back into exactly what
# read_stream returns -- except that pos and drive are numpy arrays per car,
# loaded only when asked for. Anything wrong and the Python reader is used.
# NOT IN STUDIO: vcrfast.exe belongs to the older program. Studio's fast
# reader is bin/skrread.exe (rust/skrread), used by raceread.py and fulltrace.py.
# (decode() goes further: "vcrfast decode" does all of _decode too -- see
# the fast decode section below. This reader alone serves replay_penalties and
# the Python fallback.)

# One record of a car in pos_<slot>.bin: time with sub-tick, place, raw pedal and steering codes
_POS_ROW = np.dtype([('t', '<f8'), ('x', '<f4'), ('y', '<f4'), ('z', '<f4'),
                     ('thr', 'u1'), ('brk', 'u1'), ('steer', '<u2')])


class _CarFiles(dict):
    """slot -> (N, 4) array, read from the car's file each time it is asked
    for (not kept: one car at a time in memory)."""
    def __init__(self, files, cols):
        super().__init__()
        self._files, self._cols = files, cols

    def __getitem__(self, cid):
        rows = np.fromfile(self._files[cid], dtype=_POS_ROW)
        a = np.empty((len(rows), 4))
        a[:, 0] = rows['t']
        for i, c in enumerate(self._cols, 1):
            a[:, i] = rows[c]
        return a

    def get(self, cid, default=None):
        return self[cid] if cid in self._files else default

    def __contains__(self, cid):
        return cid in self._files

    def __iter__(self):
        return iter(self._files)

    def __len__(self):
        return len(self._files)

    def keys(self):
        return self._files.keys()

    def items(self):
        return ((c, self[c]) for c in self._files)

    def values(self):
        return (self[c] for c in self._files)


def _fast_exe():
    """Path of vcrfast.exe, or None (always None in Studio, which does not have it)."""
    here = os.path.dirname(os.path.abspath(__file__))
    name = 'vcrfast.exe' if os.name == 'nt' else 'vcrfast'
    for d in (getattr(sys, '_MEIPASS', None), here, os.path.join(here, 'bin'),
              os.path.join(here, 'rust', 'vcrfast', 'target', 'release')):
        if d and os.path.isfile(os.path.join(d, name)):
            return os.path.join(d, name)
    return None


def load_head(path, n=4 << 20):
    """The first n decompressed bytes: enough for parse_header. Fewer if the file is shorter or cut short.
    4 MB hold the header and the first ticks; raceread and fulltrace try again with 64 MB when that fails."""
    parts, have = [], 0
    with open(path, 'rb') as raw, unpacked(raw) as f:
        try:
            while have < n:
                b = f.read1(min(1 << 20, n - have))
                if not b:
                    break
                parts.append(b)
                have += len(b)
        except (EOFError, zlib.error):        # the file was cut short: what is there
            pass
    return b''.join(parts)


def _events(buf, outdir):
    """read_stream's result from vcrfast's files. buf: events.bin, records of a tag byte, a slot byte and the
    fields read below; o: how far it has been read. ValueError if it is not whole."""
    pos_files = {}
    cross, pit, garage = defaultdict(list), defaultdict(list), defaultdict(list)
    pens, damage = defaultdict(list), defaultdict(list)
    pit_state = defaultdict(list)
    states, names, inputs = [], [], {}
    session_name = ''
    f32, u32 = F32.unpack_from, struct.Struct('<I').unpack_from
    o, n, ended = 0, len(buf), False
    while o < n:
        tag, cid = buf[o], buf[o + 1]
        o += 2
        if tag == 0x43:                       # C crossing
            t = f32(buf, o)[0]
            el, et = struct.unpack_from('<2f', buf, o + 4)
            cross[cid].append({'et': et, 'el': el, 'lap': buf[o + 12], 'line': buf[o + 13] >> 6})
            o += 20
        elif tag == 0x4f:                     # O a car's first position
            pos_files[cid] = os.path.join(outdir, 'pos_%d.bin' % cid)
        elif tag == 0x44:                     # D damage
            damage[cid].append((f32(buf, o)[0], u32(buf, o + 4)[0]))
            o += 8
        elif tag == 0x53:                     # S pit state
            pit_state[cid].append((f32(buf, o)[0], buf[o + 4]))
            o += 5
        elif tag == 0x47:                     # G garage
            garage[cid].append((f32(buf, o)[0], f32(buf, o + 4)[0]))
            o += 8
        elif tag == 0x54:                     # T session state
            t = f32(buf, o)[0]
            best = struct.unpack_from('<3f', buf, o + 4)
            laps = struct.unpack_from('<i', buf, o + 16)[0]
            end = f32(buf, o + 20)[0]
            k = buf[o + 24]
            states.append({'t': t, 'best': best, 'maxLaps': laps, 'endET': end,
                           'order': list(buf[o + 25:o + 25 + k])})
            o += 25 + k
        elif tag == 0x58:                     # X penalty given
            k = buf[o + 4]
            pens[cid].append((f32(buf, o)[0], 1,
                              buf[o + 5:o + 5 + k].split(bytes(1))[0].decode('latin-1').strip()))
            o += 5 + k
        elif tag == 0x51:                     # Q penalty served
            pens[cid].append((f32(buf, o)[0], -1, ''))
            o += 4
        elif tag == 0x59:                     # Y: not used here
            o += 9
        elif tag == 0x49:                     # I pit lane
            pit[cid].append(f32(buf, o)[0])
            o += 4
        elif tag == 0x4e:                     # N session name (cid = length)
            session_name = buf[o:o + cid].decode('latin-1')
            names.append(session_name)
            o += cid
        elif tag == 0x55:                     # U player input count
            inputs[cid] = u32(buf, o)[0]
            o += 4
        elif tag == 0x45:                     # E end
            ended = o + 8 == n
            break
        else:
            raise ValueError('bad record %r' % tag)
    if not ended:
        raise ValueError('events file incomplete')
    for p in pos_files.values():
        if os.path.getsize(p) % _POS_ROW.itemsize:
            raise ValueError('bad position file')
    player = max(inputs, key=inputs.get) if inputs else None
    return {'pos': _CarFiles(pos_files, ('x', 'y', 'z')),
            'drive': _CarFiles(pos_files, ('thr', 'brk', 'steer')),
            'cross': cross, 'pit': pit, 'garage': garage,
            'pens': pens, 'damage': damage,
            'pitState': pit_state, 'states': states, 'player': player,
            'session': session_name, 'sessions': names}


def read_fast(path, start, outdir, progress=None):
    """read_stream's result via vcrfast, or None (and a log line) if that
    cannot be had. outdir: an empty folder the caller removes afterwards."""
    import subprocess
    exe = _fast_exe()
    if not exe:
        print('  vcrfast not found: reading the replay in Python')
        return None
    try:
        flags = 0x08000000 if os.name == 'nt' else 0       # CREATE_NO_WINDOW
        pr = subprocess.Popen([exe, path, str(start), outdir], stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, stdin=subprocess.DEVNULL,
                              creationflags=flags, text=True)
        ok = False
        for line in pr.stdout:
            if line.startswith('P ') and progress:
                try:
                    progress(float(line[2:]))
                except ValueError:
                    pass
            elif line.startswith('OK '):
                ok = True
        err = pr.stderr.read()
        if pr.wait() != 0 or not ok:
            raise RuntimeError(err.strip() or 'exit code %d' % pr.returncode)
        with open(os.path.join(outdir, 'events.bin'), 'rb') as f:
            return _events(f.read(), outdir)
    except Exception as e:
        print('  vcrfast failed (%s): reading the replay in Python' % e)
        return None


class _Stream:
    """(info, S) for a replay: vcrfast when it works, else load + read_stream.
    A context manager: vcrfast's temporary files go when it closes.
    VCRFAST=0 in the environment forces the Python reader."""
    def __init__(self, path, progress=None):
        self.path, self.progress, self.tmp = path, progress, None

    def __enter__(self):
        import tempfile
        if os.environ.get('VCRFAST', '1') != '0':
            info, start = parse_header(load_head(self.path))
            self.tmp = tempfile.mkdtemp(prefix='vcrfast_')
            S = read_fast(self.path, start, self.tmp, _part(self.progress, 0.0, 0.5))
            if S is not None:
                return info, S
        d = load(self.path, _part(self.progress, 0.0, 0.2))
        info, start = parse_header(d)
        S = read_stream(d, start, set(info['roster']), _part(self.progress, 0.2, 0.5))
        return info, S

    def __exit__(self, *exc):
        if self.tmp:
            import shutil
            shutil.rmtree(self.tmp, ignore_errors=True)
        return False


# ------------------------------------------------------------------ geometry

def reference_lap(pos, cross):
    """The cleanest single lap in the replay, as a 1 m resampled path that
    starts on the start/finish line: the fastest S/F-to-S/F lap. How dense
    its position samples are is not checked.
    pos, cross: as read_stream returns them. Returns (ref, L, info): ref the
    path as (n, 3) x, y, z in m, one point per metre, L its length in m, info
    the car and the lap time. ValueError if no car drove a whole timed lap."""
    best = None
    for cid, cs in cross.items():
        sf = sorted(c['et'] for c in cs if c['line'] == 0)
        laps = {c['et']: c['el'] for c in cs if c['line'] == 0}
        for a, b in zip(sf, sf[1:]):
            lt = laps[b]
            # rF2's own lap time must agree with the two crossings: leaves out
            # laps it took away (-1) and pairs with a crossing missing between
            if abs((b - a) - lt) > 0.05 or lt < 10:
                continue
            if best is None or lt < best[0]:
                best = (lt, cid, a, b)
    if best is None:
        raise ValueError('no complete lap to trace the track from')
    _, cid, a, b = best
    P = np.array(pos[cid])
    P = P[np.argsort(P[:, 0])]
    k = (P[:, 0] >= a) & (P[:, 0] <= b)
    def at(t):                    # the place at exactly t, between two records
        return np.array([np.interp(t, P[:, 0], P[:, i]) for i in (1, 2, 3)])
    seg = np.vstack([at(a), P[k, 1:4], at(b)])
    step = np.linalg.norm(np.diff(seg[:, [0, 2]], axis=0), axis=1)
    keep = np.r_[True, step > 1e-3]       # np.interp needs a distance that grows
    seg = seg[keep]
    dd = np.r_[0, np.cumsum(np.linalg.norm(np.diff(seg[:, [0, 2]], axis=0), axis=1))]
    L = float(dd[-1])
    s = np.arange(0, L, 1.0)
    ref = np.stack([np.interp(s, dd, seg[:, i]) for i in range(3)], axis=1)
    return ref, L, {'car': cid, 'lapTime': best[0]}


try:                    # exact nearest neighbour, much faster; optional
    from scipy.spatial import cKDTree as _cKDTree
except Exception:
    _cKDTree = None

_NEAREST_EXE = None     # vcrfast's path once looked for; False once it has failed


def _nearest_fast(ref, pts):
    """_nearest's answer from vcrfast's k-d tree ("vcrfast nearest"), or None
    if that cannot be had. The points go through temporary files as float64
    (n, 3) arrays and come back as int64 indices; ties (two path points at
    exactly the same distance) go to the lower index, like numpy's argmin."""
    global _NEAREST_EXE
    if _NEAREST_EXE is None:
        _NEAREST_EXE = _fast_exe() or False
    if not _NEAREST_EXE:
        return None
    import subprocess
    import tempfile
    import shutil
    tmp = tempfile.mkdtemp(prefix='vcrnear_')
    try:
        rp, pp, op = (os.path.join(tmp, n) for n in ('ref.bin', 'pts.bin', 'idx.bin'))
        np.ascontiguousarray(ref, dtype='<f8').tofile(rp)
        np.ascontiguousarray(pts, dtype='<f8').tofile(pp)
        flags = 0x08000000 if os.name == 'nt' else 0       # CREATE_NO_WINDOW
        r = subprocess.run([_NEAREST_EXE, 'nearest', rp, pp, op], stdin=subprocess.DEVNULL,
                           capture_output=True, creationflags=flags)
        if r.returncode != 0 or not r.stdout.startswith(b'OK '):
            err = ' '.join(r.stderr.decode('utf-8', 'replace').split())[:200]
            raise RuntimeError(err or 'exit code %d' % r.returncode)
        idx = np.fromfile(op, dtype='<i8')
        if idx.shape != (len(pts),) or (len(idx) and not (0 <= idx.min() and idx.max() < len(ref))):
            raise RuntimeError('bad result')
        return idx.astype(np.int64, copy=False)
    except Exception as e:
        print('  vcrfast nearest failed (%s): searching in Python' % e)
        _NEAREST_EXE = False
        return None
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _nearest(ref, pts, cells=(16.0, 128.0, 1024.0), budget=2000000):
    """Index of the path point nearest each point, in 3-D.

    Three ways, tried in turn, all giving the same index: vcrfast's k-d tree
    (only in the older program: Studio has no vcrfast.exe), scipy's cKDTree if that is
    installed, and the numpy grid below. VCR_NEAREST=rust|scipy|grid in the
    environment forces one; VCRFAST=0 leaves vcrfast out.

    The grid: the path is binned on a flat grid and each point is compared
    only with the path points in its own cell and the eight around it. A
    match within one cell's width is certain to be the nearest overall,
    because anything outside that block is further than a cell away; what is
    left (pit lane, garage) goes round again on a coarser grid, and anything
    still left after that is done the slow way. 3-D rather than flat so a
    track that crosses over itself does not put a car on the wrong level.
    cells: the grid's cell sizes in m. budget: how many distances are worked
    out at once, which limits the memory used.
    """
    how = os.environ.get('VCR_NEAREST', '')
    if len(ref) and how in ('', 'rust') and os.environ.get('VCRFAST', '1') != '0':
        idx = _nearest_fast(ref, pts)
        if idx is not None:
            return idx
    if _cKDTree is not None and len(ref) and how != 'grid':
        return _cKDTree(ref).query(pts)[1].astype(np.int64)
    idx = np.zeros(len(pts), dtype=np.int64)
    todo = np.arange(len(pts))
    for cell in cells:
        if not len(todo):
            break
        buckets = defaultdict(list)
        for i, (a, b) in enumerate(np.floor(ref[:, [0, 2]] / cell).astype(np.int64)):
            buckets[(int(a), int(b))].append(i)
        q = pts[todo]
        cells_q, inv = np.unique(np.floor(q[:, [0, 2]] / cell).astype(np.int64),
                                 axis=0, return_inverse=True)
        inv = inv.ravel()
        order = np.argsort(inv, kind='stable')
        edges = np.searchsorted(inv[order], np.arange(len(cells_q) + 1))
        left = []
        for u, (a, b) in enumerate(cells_q):
            members = order[edges[u]:edges[u + 1]]
            cand = [i for da in (-1, 0, 1) for db in (-1, 0, 1)
                    for i in buckets.get((int(a) + da, int(b) + db), ())]
            if not cand:
                left.append(members)
                continue
            cand = np.array(cand)
            R = ref[cand]
            step = max(1, budget // len(cand))
            for k in range(0, len(members), step):
                m = members[k:k + step]
                d2 = ((q[m, None, :] - R[None, :, :]) ** 2).sum(axis=2)
                j = d2.argmin(axis=1)
                ok = d2[np.arange(len(m)), j] <= cell * cell
                idx[todo[m[ok]]] = cand[j[ok]]
                left.append(m[~ok])
        todo = todo[np.concatenate(left)] if left else todo[:0]
    step = max(1, budget // len(ref))
    for k in range(0, len(todo), step):         # far from the track entirely
        m = todo[k:k + step]
        idx[m] = ((pts[m, None, :] - ref[None, :, :]) ** 2).sum(axis=2).argmin(axis=1)
    return idx


def project(ref, pts):
    """Lap distance and signed lateral offset of each point on the path, both in m.
    ref: a closed path with a point every metre (reference_lap). Lateral is measured flat (x, z);
    for a path that goes towards +z, a point at a larger x has a negative offset."""
    idx = _nearest(ref, pts)
    nxt = ref[(idx + 1) % len(ref)]
    tang = nxt[:, [0, 2]] - ref[idx][:, [0, 2]]
    tang /= np.maximum(np.linalg.norm(tang, axis=1, keepdims=True), 1e-6)
    off = pts[:, [0, 2]] - ref[idx][:, [0, 2]]
    along = (off * tang).sum(axis=1)
    lateral = tang[:, 0] * off[:, 1] - tang[:, 1] * off[:, 0]
    s = (idx + along) % len(ref)
    return s, lateral


PIT_ROAD = 20.0     # s collected either side of a pit visit: the roads in and out (trimmed to the track after)
PIT_JOIN = 10.0     # m from the racing line: where a pit road meets the track


def pit_trace(runs, min_len=120.0, track=None):
    """The pit lane for the map, from cars driving through it: runs is a
    list of [(x, y, lapDist)] in time order, each one car's visit -- from
    PIT_ROAD s before rF2 says it is in the pits to PIT_ROAD s after, so the
    road in from the track and the road back out are in it too. The fullest
    visit with no jump (a jump is a car sent to its garage) is used, a point
    every 2 m; then, given the track's own points, its ends are cut back to
    where it leaves and rejoins the racing line (PIT_JOIN m from it).
    {'points': [[x, y]], 'dist': [lapDist], 'length': m} or None."""
    best = None
    for run in runs:
        pts, last, length, ok = [], None, 0.0, True
        for x, y, d in run:
            if last is not None:
                step = ((x - last[0]) ** 2 + (y - last[1]) ** 2) ** 0.5
                if step > 50.0:
                    ok = False
                    break
                if step < 2.0:
                    continue
                length += step
            pts.append((x, y, d))
            last = (x, y)
        if ok and length >= min_len and (best is None or length > best[0]):
            best = (length, pts)
    if best is None:
        return None
    pts = best[1]
    if track:
        tp = [(p[0], p[1]) for p in track]

        def near(q):
            return min((q[0] - a) ** 2 + (q[1] - b) ** 2 for a, b in tp) <= PIT_JOIN ** 2
        # From each end, the last point still on the racing line is the
        # junction: keep it, drop what came before (the car on the track).
        i = 0
        while i + 1 < len(pts) and near(pts[i + 1]):
            i += 1
        j = len(pts) - 1
        while j - 1 > i and near(pts[j - 1]):
            j -= 1
        pts = pts[i:j + 1]
    length = sum(((pts[k][0] - pts[k - 1][0]) ** 2 + (pts[k][1] - pts[k - 1][1]) ** 2) ** 0.5
                 for k in range(1, len(pts)))
    if length < min_len:
        return None
    return {'points': [[round(x, 2), round(y, 2)] for x, y, _ in pts],
            'dist': [round(d, 1) for _, _, d in pts],
            'length': round(length, 1)}


def _pit_collect(et, cid, in_pits, sample, cur, runs):
    """Gathers each car's pit visits for pit_trace, with the PIT_ROAD s
    before it (a rolling buffer while out on track) and after it -- the
    roads in and out. cur: car -> state; runs: the finished visits.
    Not called in this file: the older program does, for its recordings."""
    road = PIT_ROAD
    st = cur.setdefault(cid, {'buf': [], 'run': None, 'left': None})
    if in_pits:
        if st['run'] is None:
            st['run'] = [q for t, q in st['buf'] if et - t <= road]
        st['run'].append(sample)
        st['left'] = None
        return
    if st['run'] is not None:
        if st['left'] is None:
            st['left'] = et
        if et - st['left'] <= road:
            st['run'].append(sample)
        else:
            runs.append(st['run'])
            st['run'], st['left'], st['buf'] = None, None, []
    st['buf'].append((et, sample))
    while st['buf'] and et - st['buf'][0][0] > road:
        st['buf'].pop(0)


def _pit_runs_done(cur, runs):
    """runs, plus any visit still open (the race ended with the car out of
    the lane less than PIT_ROAD s)."""
    return runs + [st['run'] for st in cur.values() if st.get('run')]


def _with_pit(m, track, pit_race):
    """The map with its pit lane (pit_trace), from the race's pit visits."""
    if not m:
        return m
    runs = []
    for cid, ev in pit_race.items():
        tr = track.get(cid)
        if tr is None:
            continue
        for a, b in zip(ev[0::2], ev[1::2]):
            k = (tr['t'] >= a - PIT_ROAD) & (tr['t'] <= b + PIT_ROAD)
            runs.append(list(zip(tr['xz'][k, 0].tolist(), tr['xz'][k, 1].tolist(), tr['s'][k].tolist())))
    m['pit'] = pit_trace(runs, track=m['points'])
    return m


def outline(track, L, green, bins=720):
    """The track map, as the whole field drove it: every racing sample binned
    by lap distance, the median position of each bin. The median, not the
    mean -- cars side by side take different lines, and the average of two
    lines through a corner sits off the inside of it where no car went.
    Points are world x, z, the same as vcrmap's, so a map rotation saved for
    a track still fits. None when too little of the lap was driven.
    track: {slot: t, s, lat, xz} as _decode makes it; L: lap length in m;
    green: start of the race. Samples 12 m or more off the path are left out."""
    S_, X, Z = [], [], []
    for tr in track.values():
        k = (tr['t'] >= green) & (np.abs(tr['lat']) < 12.0)
        S_.append(tr['s'][k])
        X.append(tr['xz'][k, 0])
        Z.append(tr['xz'][k, 1])
    s = np.concatenate(S_) if S_ else np.zeros(0)
    if len(s) < bins:
        return None
    x, z = np.concatenate(X), np.concatenate(Z)
    step = L / bins
    b = np.rint(s / step).astype(np.int64) % bins     # bin i is centred on i*step
    order = np.argsort(b, kind='stable')
    b, x, z = b[order], x[order], z[order]
    edges = np.searchsorted(b, np.arange(bins + 1))
    pts = np.full((bins, 2), np.nan)
    for i in range(bins):
        lo, hi = edges[i], edges[i + 1]
        if hi > lo:
            pts[i] = (np.median(x[lo:hi]), np.median(z[lo:hi]))
    have = ~np.isnan(pts[:, 0])
    if have.sum() < bins // 2:
        return None
    ii = np.arange(bins)
    for c in (0, 1):            # bridge anything nobody drove past
        pts[:, c] = np.interp(ii, ii[have], pts[have, c], period=bins)
    pts = sum(np.roll(pts, k, axis=0) for k in (-2, -1, 0, 1, 2)) / 5.0      # smoothed: the mean of 5 neighbours
    return {
        'points': [[round(float(a), 2), round(float(c), 2)] for a, c in pts],
        'dist': [round(i * step, 2) for i in range(bins)],
        'length': round(L, 2),
        'offset': 0.0,          # measured on the same lap distance as the cars
        'closed': True,
        'source': 'replay',
        'samples': int(len(s)),
        'coverage': round(float(have.mean()) * 100.0, 1),
        'extent': [round(float(pts[:, 0].min()), 1), round(float(pts[:, 1].min()), 1),
                   round(float(pts[:, 0].max()), 1), round(float(pts[:, 1].max()), 1)],
    }


# ------------------------------------------------------------------ timing

def replay_penalties(path):
    """The replay's penalties given, with their reason, {slot: [(t, reason)]}:
    for a race whose timing comes from the recording, which has none."""
    with _Stream(path) as (info, S):
        pass
    return {cid: [(t, r) for t, k, r in v if k > 0] for cid, v in S['pens'].items()}


def decode(path, rate=5.0, progress=None):
    """A dict shaped like skrrec.read(): header, roster, tyres, frames -- plus
    'map', the track outline traced from the same replay. `progress`, when
    given, is called with 0..1 as the work goes.

    NOT used by Studio. In the older program vcrfast.exe does it ("vcrfast decode",
    the whole of _decode in Rust: minutes and gigabytes less on a long race, the
    same numbers); without that program, or with VCRFAST=0, it is done here in Python.

    rate: frames per second of the result. ValueError for anything but a race."""
    if os.environ.get('VCRFAST', '1') != '0':
        rec = _decode_fast(path, rate, progress)
        if rec is not None:
            return rec
    with _Stream(path, progress) as (info, S):
        return _decode(path, rate, progress, info, S)


def _check_session(path, info, S):
    """The racers (slot -> roster entry) of a race replay; ValueError for
    anything else. Settles S['session'] and info's track name on the way."""
    racers = {k: v for k, v in info['roster'].items() if not v['safetyCar']}
    sess = S['session'].strip()
    # The server can move on to the next session before the file is
    # closed, leaving e.g. 'Practice1' as the last name in a race replay.
    # A race named anywhere in it, with R in rF2's file name, is a race.
    fm = SESSION_IN_NAME.search(os.path.splitext(os.path.basename(path))[0])
    if fm and fm.group(1).upper().startswith('R') and any(
            n.strip().lower().startswith('race') for n in S.get('sessions', [])):
        sess = next(n.strip() for n in S['sessions'] if n.strip().lower().startswith('race'))
        S['session'] = sess
    if not sess:
        # Not every replay has the session's name in it (Paul Ricard R1 2
        # did not). rF2's file name has it as a code instead -- R1, Q1, P2,
        # WU -- and the picker only offers races, so a renamed one with no
        # code is taken as a race too. Left blank, the whole race was read
        # as practice: no start, no passes, no drops.
        m = SESSION_IN_NAME.search(os.path.splitext(os.path.basename(path))[0])
        code = m.group(1).upper() if m else 'R'
        sess = {'R': 'Race', 'Q': 'Qualify', 'P': 'Practice', 'W': 'Warmup'}[code[0]]
        S['session'] = sess
    if sess and not sess.lower().startswith('race'):
        raise ValueError('this is a %s replay -- only races can be read for '
                         'timing so far' % sess)
    if not racers:
        raise ValueError('no drivers found in the replay header')
    # rF2 names every replay "<track> <session><n>.Vcr" -- "Istanbul Grand
    # Prix Circuit R1 25" -- using the same track name it reports live, which
    # is what the recorder stores and what follow mode checks against. The
    # mod's Layout line is not always that name ("Istanbul Grand Prix"), and
    # some mods have none, so it only stands in for a replay that was renamed.
    m = SESSION_IN_NAME.search(os.path.splitext(os.path.basename(path))[0])
    if m:
        info['track'], info['trackFrom'] = m.string[:m.start()], 'filename'
    else:
        info['trackFrom'] = 'layout' if info['track'] else ''
    return racers


def _decode(path, rate, progress, info, S):
    """The timing, in Python. info: parse_header's, S: read_stream's result. Names: cid = car slot, L = lap
    length in m, s = distance round the lap, D = distance since the start (laps * L + s), et = session time in s,
    line 0 = start/finish. The steps: a reference lap, every car's D, the finish and who retired, one row per
    car and frame, the running order (by D), the gaps, the map."""
    racers = _check_session(path, info, S)

    ref, L, ref_info = reference_lap(S['pos'], S['cross'])

    # Green flag: lap 0 of the race starts there.
    starts = [c['et'] - c['el'] for cs in S['cross'].values() for c in cs
              if c['line'] == 0 and c['lap'] == 0]
    green = min(starts) if starts else 0.0

    # The planned end. KNOWN PROBLEM: this takes the LAST end time in the file, and rF2 can write another one
    # after the finish (Mount Panorama R1 2: 1268.8, later 3630): then no finish is found. The one in force
    # at the last line crossing is right.
    states = S['states']
    end_et = next((st['endET'] for st in reversed(states)
                   if 0 < st['endET'] < 1e30), 0.0)
    max_laps = next((st['maxLaps'] for st in reversed(states)), INT_MAX)

    # Per car: time, race distance, lap distance, lateral.
    track = {}
    prog = _part(progress, 0.5, 0.65)
    for k, cid in enumerate(racers):
        P = S['pos'].get(cid)
        P = np.array(P if P is not None and len(P) else [(0.0, 0, 0, 0)])
        P = P[np.argsort(P[:, 0], kind='stable')]
        s, lat = project(ref, P[:, 1:4])
        sf = np.array(sorted(c['et'] for c in S['cross'].get(cid, [])
                             if c['line'] == 0))
        # contiguous: np.interp copies a strided column on EVERY call, and
        # that copy was most of the time this used to take
        t = np.ascontiguousarray(P[:, 0])
        n = np.searchsorted(sf, t, side='right')
        dist = n * L + s
        # Near the line the counted laps and the distance round the lap can
        # disagree by a moment: just after a crossing s may still be nearly a
        # whole lap, just before one it may already be small. Within 20 s of a
        # crossing that is put right by one lap.
        if len(sf):
            last = np.where(n > 0, sf[np.maximum(n - 1, 0)], -1e9)
            nxt = np.where(n < len(sf), sf[np.minimum(n, len(sf) - 1)], 1e9)
            dist = np.where((s > L / 2) & (t - last < 20), dist - L, dist)
            dist = np.where((s < L / 2) & (nxt - t < 20), dist + L, dist)
        track[cid] = {'t': t, 'D': dist, 's': s, 'lat': lat, 'sf': sf,
                      'xz': P[:, [1, 3]]}
        if prog:
            prog((k + 1) / len(racers))

    # Finish: a timed race ends on the leader's first S/F crossing at or
    # after the end time (or on the lap limit); every car then finishes on
    # its own next crossing.
    sf_all = sorted((c['et'], cid, c['lap']) for cid in racers
                    for c in S['cross'].get(cid, []) if c['line'] == 0)
    flag = None
    for et, cid, lap in sf_all:
        if not ((end_et and et >= end_et) or
                (max_laps < INT_MAX and lap + 1 >= max_laps)):
            continue
        # only the LEADER's crossing shows the flag -- a lapped car crossing
        # just after time runs out is still racing
        here = float(np.interp(et, track[cid]['t'], track[cid]['D']))
        if all(float(np.interp(et, track[o]['t'], track[o]['D'])) <= here + 1.0
               for o in racers if o != cid):
            flag = et
            break
    finish = {}
    if flag is not None:
        for et, cid, lap in sf_all:
            if et >= flag and cid not in finish:
                finish[cid] = (et, lap + 1)
    last_finish = max((f[0] for f in finish.values()), default=None)
    # Retired: the first garage visit after the car's last lap-line crossing
    # (one that came back out after a repair is still racing).
    last_sf = {}
    for et, cid, lap in sf_all:
        last_sf[cid] = max(et, last_sf.get(cid, -1e18))
    retired = {}
    for cid, g in S['garage'].items():
        g0 = next((x[0] for x in g if x[0] > last_sf.get(cid, -1e18)), None) if g else None
        if cid in racers and g0 is not None and (cid not in finish or g0 < finish[cid][0]):
            retired[cid] = g0

    grid = next((st['order'] for st in states if st['order']), sorted(racers))
    start_place = {cid: grid.index(cid) + 1 if cid in grid else 0 for cid in racers}

    t0 = min(float(tr['t'][0]) for tr in track.values())
    t1 = max(float(tr['t'][-1]) for tr in track.values())
    ets = np.arange(math.ceil(t0 * rate) / rate, t1, 1.0 / rate)

    # Everything that is a plain function of time, for every frame at once.
    # Lap distance is race distance modulo a lap rather than interpolated on
    # its own: interpolating straight across the line, where it drops from a
    # full lap to nothing, put a car halfway round the lap for one frame.
    per = {}
    for cid in racers:
        tr = track[cid]
        gone = retired.get(cid)
        tt = np.minimum(ets, gone) if gone is not None else ets
        D = np.interp(tt, tr['t'], tr['D'])
        per[cid] = (D.tolist(), np.mod(D, L).tolist(),
                    np.interp(tt, tr['t'], tr['lat']).tolist(),
                    np.searchsorted(tr['sf'], ets, side='right').tolist(),
                    # world (x, z) at the frame, like the recorder's 'pos' but
                    # named apart so nothing else changes (the HUD's radar)
                    np.interp(tt, tr['t'], tr['xz'][:, 0]).tolist(),
                    np.interp(tt, tr['t'], tr['xz'][:, 1]).tolist())

    cross_sorted = {cid: sorted(S['cross'].get(cid, []), key=lambda c: c['et'])
                    for cid in racers}
    # Lap and sector times so far, carried forward frame by frame.
    times = {cid: {'i': 0, 'best': -1.0, 'last': 0.0, 'bestS1': -1.0,
                   'bestS2': -1.0, 'curS1': -1.0, 'curS2': -1.0, 'lapStart': None}
             for cid in racers}

    # Pit lane. The events mark crossing the lane boundary, either way, so
    # the state toggles on each one. Some pre-race exits are simply missing,
    # which would leave a plain toggle inverted for the whole race -- but at
    # the green every car is on the grid, so the count restarts there.
    pit_ev = {cid: sorted(set(round(p, 3) for p in S['pit'].get(cid, [])))
              for cid in racers}
    pit_pre = {cid: [p for p in ev if p < green] for cid, ev in pit_ev.items()}
    pit_race = {cid: [p for p in ev if p >= green] for cid, ev in pit_ev.items()}
    PIT_GUESS = 40.0            # s in the pit lane when the way out was not recorded
    def stop_end_at(cid):
        return min([x for x in (finish[cid][0] if cid in finish else None,
                                retired.get(cid)) if x is not None], default=1e18)
    # The pit-state record, where the replay has it, is the better measure
    # in the race: the lane boundary events can miss the race stops
    # altogether (Indianapolis R1 8 had none). In at 0x22, out at the next
    # 0x20 -- the boundary events after the flag are kept.
    for cid in racers:
        seq = sorted(S['pitState'].get(cid, ()))
        pairs, inside = [], None
        for t, st in seq:
            if t < green:
                continue
            if inside is not None and st == 0x22 and t - inside > 60:
                # In again with no way out recorded: the last one ends at
                # PIT_GUESS s, about a stop's length.
                pairs += [round(inside, 3), round(inside + PIT_GUESS, 3)]
                inside = None
            if st == 0x22 and inside is None:
                inside = t
            elif st == 0x20 and inside is not None:
                pairs += [round(inside, 3), round(t, 3)]
                inside = None
        if inside is not None and inside + PIT_GUESS < stop_end_at(cid):
            pairs += [round(inside, 3), round(inside + PIT_GUESS, 3)]
        if pairs:
            after = [p for p in pit_race.get(cid, []) if p > pairs[-1]]
            pit_race[cid] = pairs + after
    # stops only count until the car's race is over
    stop_end = {cid: min([x for x in (finish[cid][0] if cid in finish else None,
                                      retired.get(cid)) if x is not None],
                         default=1e18)
                for cid in racers}

    prog = _part(progress, 0.65, 1.0)
    frames = []
    # Per car, per frame, all at once (searchsorted on the frame times):
    # penalties so far, the latest penalty's reason, damage bits, stops.
    et_list = [round(e, 4) for e in ets.tolist()]
    etr = np.array(et_list, dtype=float)
    nfr = len(et_list)
    # A pit spell with its way out recorded far too late (the Spa 24h had
    # stops "2000 s in the pit lane": the car back racing for a stint while
    # still counted in the lane). No pit lane is PIT_LANE_MAX metres long,
    # so once the car has covered that much road since going in, it is out
    # -- ended there. A car stood in its garage covers none: kept. 2026-12-05.
    PIT_LANE_MAX = 1500.0
    for cid in racers:
        race = pit_race.get(cid) or []
        if len(race) < 2:
            continue
        D = np.asarray(per[cid][0], dtype=float)
        fixed = list(race)
        for j in range(0, len(fixed) - 1, 2):
            a, b = fixed[j], fixed[j + 1]
            if b - a < 120:
                continue
            i0 = int(np.searchsorted(etr, a))
            i1 = int(np.searchsorted(etr, b))
            if i0 >= i1 or i0 >= len(D):
                continue
            far = np.nonzero(D[i0:i1] - D[i0] > PIT_LANE_MAX)[0]
            if far.size:
                # back to where it had covered a lane's length, roughly the exit
                k = i0 + int(far[0])
                near = np.nonzero(D[i0:k] - D[i0] > PIT_LANE_MAX * 0.5)[0]
                cut = et_list[i0 + int(near[0])] if near.size else et_list[k]
                nxt = fixed[j + 2] if j + 2 < len(fixed) else 1e18
                fixed[j + 1] = round(min(cut, nxt - 0.001), 3)
        pit_race[cid] = fixed
    ev_frames = {}
    for cid in racers:
        pens = S['pens'].get(cid, ())
        if pens:
            pt = np.array([p[0] for p in pens], dtype=float)
            pk = np.array([p[1] for p in pens], dtype=np.int64)
            o = np.argsort(pt, kind='stable')
            cnt = np.r_[0, np.cumsum(pk[o])]
            pcount = np.maximum(0, cnt[np.searchsorted(pt[o], etr, side='right')]).tolist()
            # reason of the last entry (in list order) with k > 0 and t <= et
            pos = [i for i, p in enumerate(pens) if p[1] > 0]
            if pos:
                qt = pt[pos]
                o2 = np.argsort(qt, kind='stable')
                best = np.maximum.accumulate(np.array(pos)[o2])
                n = np.searchsorted(qt[o2], etr, side='right')
                reasons = [''] + [pens[i][2] for i in best.tolist()]
                pnote = [reasons[j] for j in n.tolist()]
            else:
                pnote = [''] * nfr
        else:
            pcount, pnote = [0] * nfr, [''] * nfr
        dmg = S['damage'].get(cid, ())
        if dmg:
            # first entry (list order) with t > et ends the scan
            dt_ = np.maximum.accumulate(np.array([d[0] for d in dmg], dtype=float))
            n = np.searchsorted(dt_, etr, side='right')
            bits = [0] + [d[1] for d in dmg]
            dmgv = [bits[j] for j in n.tolist()]
        else:
            dmgv = [0] * nfr
        race = pit_race[cid]
        se = stop_end[cid]
        # cumulative count of in-events (even positions) before stop_end
        cum = [0]
        for j, p in enumerate(race):
            cum.append(cum[-1] + (1 if j % 2 == 0 and p < se else 0))
        ev_frames[cid] = (pcount, pnote, dmgv, cum)
    player = S['player']
    is_race_sess = S['session'].lower().startswith('race')
    pending = defaultdict(list)     # ahead -> [(row, key, t, d_me, d_ahead)]

    # One frame after the other: each car's row, then the order, then who is
    # behind whom. The gaps in seconds are filled in after the loop.
    for fi, et in enumerate(et_list):
        rows = {}
        for cid in racers:
            D, s, lat, nlaps, wx, wz = per[cid]
            pcount, pnote, dmgv, cum = ev_frames[cid]
            done = finish.get(cid)
            gone = retired.get(cid)
            laps = nlaps[fi]
            if done and et >= done[0]:
                laps = done[1]
            c, cs = times[cid], cross_sorted[cid]
            while c['i'] < len(cs) and cs[c['i']]['et'] <= et:
                x = cs[c['i']]
                c['i'] += 1
                el = x['el']
                if x['line'] == 0:
                    if el > 0 and (c['best'] < 0 or el < c['best']):
                        c['best'] = el
                    # -1 when the lap was invalidated (track limits), as rF2 has it
                    c['last'] = el
                    c['lapStart'] = x['et']
                    c['curS1'] = c['curS2'] = -1.0
                elif x['line'] == 1:
                    c['curS1'] = el
                    if el > 0 and (c['bestS1'] < 0 or el < c['bestS1']):
                        c['bestS1'] = el
                else:
                    # cumulative (S1 + S2), as rF2 keeps sector 2
                    c['curS2'] = el
                    if el > 0 and (c['bestS2'] < 0 or el < c['bestS2']):
                        c['bestS2'] = el
            if et < green:
                pre = pit_pre[cid]
                in_pits = bool(pre) and et < pre[0]     # until it drove out
                stops = 0
            else:
                race = pit_race[cid]
                n = bisect.bisect_right(race, et)
                in_pits = n % 2 == 1
                stops = cum[n]
            status = 0
            if done and et >= done[0]:
                status = 1
            elif gone is not None and et >= gone:
                status = 2
            rows[cid] = {
                'id': cid, 'laps': laps, 'D': D[fi], 'lapDist': s[fi],
                'lateral': lat[fi],
                'radarPos': (wx[fi], wz[fi]),
                'pits': stops, 'penalties': pcount[fi], 'penNote': pnote[fi],
                'damage': dmgv[fi], 'inPits': int(in_pits),
                'isPlayer': int(cid == player), 'finishStatus': status,
                'startPlace': start_place[cid],
                'bestLap': c['best'], 'lastLap': c['last'],
                'bestS1': c['bestS1'], 'bestS2': c['bestS2'],
                'curS1': c['curS1'], 'curS2': c['curS2'],
                'lapStartET': (c['lapStart'] if c['lapStart'] is not None
                               else (green if et >= green else 0.0)),
            }

        # Sorted from high to low: before the green the grid, then the cars still racing or finished by
        # distance, the retired ones last
        def key(cid):
            r = rows[cid]
            if et < green:
                return (0, -start_place[cid])
            if r['finishStatus'] == 2:
                return (-1, r['D'], 0)
            if r['finishStatus'] == 1:
                # parked exactly on the line it finished on; a car still
                # running on the same lap count is past it, so ahead
                return (1, r['laps'] * L, -finish[cid][0])
            return (1, r['D'], 0)
        order = sorted(rows, key=key, reverse=True)
        lead = order[0]
        for i, cid in enumerate(order):
            r = rows[cid]
            r['place'] = i + 1
            if i == 0 or et < green:
                r['behindLeader'] = r['behindNext'] = 0.0
                r['lapsBehindLeader'] = r['lapsBehindNext'] = 0
                continue
            ahead = order[i - 1]
            if r['finishStatus'] == 2:
                r['behindLeader'] = r['behindNext'] = 0.0
                r['lapsBehindLeader'] = max(0, int((rows[lead]['D'] - r['D']) // L))
                r['lapsBehindNext'] = max(0, int((rows[ahead]['D'] - r['D']) // L))
                continue
            for who, gk, lk in ((lead, 'behindLeader', 'lapsBehindLeader'),
                                (ahead, 'behindNext', 'lapsBehindNext')):
                if (cid in finish and et >= finish[cid][0] and who in finish
                        and finish[who][1] == finish[cid][1]):
                    r[gk] = finish[cid][0] - finish[who][0]     # the classified gap
                else:
                    r[gk] = None
                    pending[who].append((r, gk, et, r['D'], rows[who]['D']))
                r[lk] = max(0, int((rows[who]['D'] - r['D']) // L))
        cars = []
        for cid in order:
            r = rows[cid]
            r.pop('D')
            cars.append(r)
        frames.append({
            'et': et, 'endET': end_et, 'maxLaps': max_laps,
            'session': 10 if is_race_sess else 0,
            'numVehicles': len(racers), 'trackLength': L,
            'leaderLaps': rows[lead]['laps'],
            'isRace': int(is_race_sess),
            'gamePhase': 4 if et < green else
                         (8 if last_finish is not None and et > last_finish else 5),
            'yellow': 0, 'cars': cars,
        })
        if prog and not fi % 250:
            prog(fi / max(1, len(ets)))

    # The time gaps, one interpolation per car ahead: when that car was
    # last at this car's race distance (its distance made monotonic).
    for who, items in pending.items():
        tr = track[who]
        k = tr['t'] >= green
        tt, dd = tr['t'][k], np.maximum.accumulate(tr['D'][k])
        dme = np.array([x[3] for x in items], dtype=float)
        if len(dd):
            when = np.interp(dme, dd, tt).tolist()
            lo = dd[0]
        for (r, gk, t, d_me, d_ahead), w in zip(items, when if len(dd) else [None] * len(items)):
            # The car ahead was never at this distance since the green: its
            # lead in metres at 40 m/s instead. Why 40: reason not found.
            if w is None or d_me < lo:
                r[gk] = max(0.0, (d_ahead - d_me) / 40.0)
            else:
                r[gk] = max(0.0, t - w)
    del pending

    roster = {cid: {'id': cid, 'startPlace': start_place[cid],
                    'driver': v['driver'], 'vehicle': v['vehicle'],
                    'carClass': v['carClass']} for cid, v in racers.items()}
    header = {'version': 0, 'track': info['track'], 'sessionName': S['session'],
              'session': frames[0]['session'] if frames else 0,
              'startET': frames[0]['et'] if frames else 0.0,
              'recorder': 'vcrdecode', 'frameCount': len(frames),
              # the replay is written when the session ends
              'startUnix': int(os.path.getmtime(path) - (frames[-1]['et'] if frames else 0)),
              'durationSeconds': (frames[-1]['et'] - frames[0]['et']) if frames else 0}
    if progress:
        progress(1.0)
    return {'header': header, 'roster': roster, 'tyres': [], 'frames': frames,
            'cleanEnd': True, 'unknown': {}, 'strides': set(),
            'map': _with_pit(outline(track, L, green), track, pit_race),
            'replay': {'green': green, 'endET': end_et, 'trackLength': L,
                       'reference': ref_info, 'player': S['player'],
                       'finish': finish, 'retired': retired,
                       'mod': info['mod'], 'trackFrom': info['trackFrom']}}


# ------------------------------------------------------------------ frames
#
# The frames of a replay decoded by vcrfast, as arrays rather than dicts: a
# 24 h race is 440,000 frames of 33 cars, and 14 million car dicts were 15
# GB that took longer to build than the timing took to compute. Frames is a
# sequence (len, index, slice, iterate, pickle) whose frames[i] builds THE
# SAME dict _decode would have made -- same keys in the same order, same
# values -- from one row of a structured array, each time it is asked for,
# so nothing that reads frames has to know. What the HUD writes onto car
# dicts (hudplayer.count_invalid_laps's 'invalidLaps', radar_motion's
# '_radar') is kept here as arrays instead, by methods of the same names.

_CELL = np.dtype([
    ('id', '<i2'), ('laps', '<i2'), ('lapDist', '<f8'), ('lateral', '<f8'),
    ('radarPos', '<f8'), ('_wz', '<f8'),      # world x, z: one tuple in the dict
    ('pits', '<i2'), ('penalties', '<i2'), ('penNote', '<i2'),
    ('damage', '<u4'), ('inPits', 'u1'), ('isPlayer', 'u1'), ('finishStatus', 'u1'),
    ('startPlace', 'u1'),
    # lap and sector times are the replay's own f32 values (or -1, 0): exact in f4
    ('bestLap', '<f4'), ('lastLap', '<f4'), ('bestS1', '<f4'), ('bestS2', '<f4'),
    ('curS1', '<f4'), ('curS2', '<f4'), ('lapStartET', '<f8'), ('place', 'u1'),
    ('behindLeader', '<f8'), ('lapsBehindLeader', '<i2'), ('behindNext', '<f8'),
    ('lapsBehindNext', '<i2')])
FRAMES_AS_DICTS = 1_000_000      # car-frames; about 2.5 GB of dicts, 3 h of a 30-car race
_KEYS = _CELL.names
_KEYS_C = tuple(k for k in _KEYS if k != '_wz')
# the leader, pre-green and retired rows have the gap keys in another order
_KEYS_A = _KEYS_C[:-4] + ('behindLeader', 'behindNext', 'lapsBehindLeader', 'lapsBehindNext')


class _FrameStore:
    """The arrays behind Frames. cells[fi, k]: the car in place k + 1 of
    frame fi; order[fi, k]: its index in `racers`; inv_order[fi, ci]: the
    place index of racer ci."""
    def __init__(self, cells, et, phase, leader_laps, order, racers, notes,
                 end_et, max_laps, length, green, is_race):
        self.cells, self.et, self.phase, self.leader_laps = cells, et, phase, leader_laps
        self.order, self.racers, self.notes = order, racers, notes
        self.end_et, self.max_laps, self.length, self.green, self.is_race = end_et, max_laps, length, green, is_race
        self.nfr, self.nc = cells.shape
        self.inv_order = np.empty_like(order)
        np.put_along_axis(self.inv_order, order,
                          np.broadcast_to(np.arange(self.nc, dtype=order.dtype), order.shape), axis=1)
        self.invalid = None          # (nfr, nc) i2 in place order, once counted
        self.radar = None            # (nfr, nc, 4) f8 in place order, NaN = none

    def frame(self, fi):
        """Frame fi as the dict _decode would have made, car dicts in order of place."""
        rows = self.cells[fi].tolist()
        et = float(self.et[fi])
        pre = et < self.green
        notes = self.notes
        inv = self.invalid[fi].tolist() if self.invalid is not None else None
        rad = self.radar[fi].tolist() if self.radar is not None else None
        cars = []
        for k, row in enumerate(rows):
            d = dict(zip(_KEYS, row))
            d['radarPos'] = (d['radarPos'], d.pop('_wz'))
            j = d['penNote']
            d['penNote'] = notes[d['id']][j] if j >= 0 else ''
            if k == 0 or pre or d['finishStatus'] == 2:
                d = {key: d[key] for key in _KEYS_A}
            if inv is not None:
                d['invalidLaps'] = inv[k]
            if rad is not None:
                r = rad[k]
                d['_radar'] = None if r[0] != r[0] else (r[0], r[1], None if r[2] != r[2] else r[2], r[3])
            cars.append(d)
        return {'et': et, 'endET': self.end_et, 'maxLaps': self.max_laps,
                'session': 10 if self.is_race else 0, 'numVehicles': self.nc,
                'trackLength': self.length, 'leaderLaps': int(self.leader_laps[fi]),
                'isRace': int(self.is_race), 'gamePhase': int(self.phase[fi]), 'yellow': 0,
                'cars': cars}

    def by_car(self, name):
        """The field as (nfr, nc), racer-major. Kept once asked for (a
        page build asks for each a dozen times); columns_drop lets go."""
        cache = self.__dict__.setdefault('_bycar', {})
        a = cache.get(name)
        if a is None:
            if name == 'place':
                a = self.inv_order.astype(np.int16) + 1
            elif name == 'invalidLaps':
                if self.invalid is None:
                    return None
                a = np.take_along_axis(self.invalid, self.inv_order, axis=1)
            else:
                a = np.take_along_axis(self.cells[name], self.inv_order, axis=1)
            cache[name] = a
        return a

    def columns_drop(self):
        self.__dict__.pop('_bycar', None)

    def __getstate__(self):
        d = dict(self.__dict__)
        d.pop('_bycar', None)
        d.pop('_etl', None)
        return d


def round_array(a, n):
    """[round(x, n) for x in a], bit for bit, as an array: numpy's round
    works on the product x * 10**n, whose own rounding error can land it
    on the other side of a half; Python's rounds the exact value. Where
    the product is within a few ulps of a half the Python one is used, so
    the answer is Python's answer at numpy's speed (the ties are a handful)."""
    a = np.asarray(a, dtype=np.float64)
    p = 10.0 ** n
    y = a * p
    out = np.rint(y) / p
    with np.errstate(invalid='ignore'):
        near = np.abs(y - np.floor(y) - 0.5) <= 4.0 * np.spacing(np.abs(y))
    near &= np.isfinite(y)
    idx = np.nonzero(near)
    if len(idx[0]):
        out[idx] = [round(v, n) for v in a[idx].tolist()]
    return out


class _Columns:
    """A Frames object's arrays, for the HUD's passes over a long replay:
    col(name)[i, ci] is racer ci's field (racer-major, ids[ci] its id) in
    the i-th of these frames, cells[i, k] the car in place k + 1, order /
    inv_order map between the two, et / phase / leader_laps are the frame's
    own. A pass reading these gets the very values frames[i] would have put
    in its dicts, without the dicts."""
    def __init__(self, frames):
        s = self.store = frames._s
        r = frames._r
        self.n, self.nc = len(r), s.nc
        self.full = len(r) == s.nfr and r.step == 1 and r.start == 0
        if r.step > 0:
            self.sel = slice(r.start, r.stop, r.step)
        else:
            self.sel = np.fromiter(r, dtype=np.int64, count=len(r))
        self.ids = list(s.racers)
        self.index = {cid: ci for ci, cid in enumerate(self.ids)}
        self.et, self.phase, self.leader_laps = s.et[self.sel], s.phase[self.sel], s.leader_laps[self.sel]
        self.order, self.inv_order = s.order[self.sel], s.inv_order[self.sel]
        self.L, self.is_race, self.end_et, self.green = s.length, s.is_race, s.end_et, s.green
        self.notes, self.range = s.notes, r

    @property
    def fis(self):
        """The frame index of each of these frames."""
        return np.arange(self.store.nfr)[self.sel]

    @property
    def cells(self):
        return self.store.cells[self.sel]

    @property
    def ets(self):
        """et as a list (the whole replay's is kept on the store)."""
        return Frames(self.store, self.range)._ets

    def col(self, name):
        """(n, nc) racer-major; 'place' and 'invalidLaps' too (the latter
        None until count_invalid_laps)."""
        a = self.store.by_car(name)
        return None if a is None else (a if self.full else a[self.sel])

    def frame(self, i):
        return self.store.frame(self.range[i])


class Frames:
    """A sequence of frame dicts over a _FrameStore; slices are views."""
    def __init__(self, store, rng=None):
        self._s = store
        self._r = range(store.nfr) if rng is None else rng

    def __len__(self):
        return len(self._r)

    def __getitem__(self, i):
        if isinstance(i, slice):
            return Frames(self._s, self._r[i])
        return self._s.frame(self._r[i])

    def __iter__(self):
        s = self._s
        for fi in self._r:
            yield s.frame(fi)

    def __reversed__(self):
        s = self._s
        for fi in reversed(self._r):
            yield s.frame(fi)

    def __bool__(self):
        return len(self._r) > 0

    def __repr__(self):
        return '<Frames %d of %d>' % (len(self._r), self._s.nfr)

    def columns(self):
        return _Columns(self)

    @property
    def _ets(self):
        s, r = self._s, self._r
        if len(r) == s.nfr and r.step == 1:          # the whole replay: kept, asked for often
            ets = s.__dict__.get('_etl')
            if ets is None:
                ets = s.__dict__['_etl'] = s.et.tolist()
            return ets
        return s.et[np.fromiter(r, dtype=np.int64, count=len(r))].tolist()

    def count_invalid_laps(self):
        """hudplayer.count_invalid_laps over these frames, into the store:
        a lap that got no time (lastLap <= 0 when laps goes up) and did not
        touch the pit lane counts; a lap count going down starts over."""
        s = self._s
        idx = np.fromiter(self._r, dtype=np.int64, count=len(self._r))
        if s.invalid is None:
            s.invalid = np.zeros((s.nfr, s.nc), dtype='<i2')
        if not len(idx):
            return
        laps = s.by_car('laps')[idx]
        inp = s.by_car('inPits')[idx] != 0
        last = s.by_car('lastLap')[idx]
        out = np.zeros((len(idx), s.nc), dtype='<i2')
        for ci in range(s.nc):
            lp = laps[:, ci]
            d = np.diff(lp.astype(np.int64))
            chg = (np.nonzero(d != 0)[0] + 1).tolist()
            if not chg:
                continue
            cum = np.cumsum(inp[:, ci]).tolist()
            lastc = last[:, ci]
            count, k0 = 0, 0
            starts, counts = [], []
            for i in chg:
                if d[i - 1] < 0:
                    count = 0
                else:
                    pitted = (cum[i] - (cum[k0 - 1] if k0 > 0 else 0)) > 0
                    if lastc[i] <= 0 and not pitted:
                        count += 1
                    k0 = i
                starts.append(i)
                counts.append(count)
            col = out[:, ci]
            for j, i in enumerate(starts):
                col[i:(starts[j + 1] if j + 1 < len(starts) else len(idx))] = counts[j]
        s.invalid[idx] = np.take_along_axis(out, s.order[idx], axis=1)

    def radar_motion(self, decimate=1, skip=0):
        """hudplayer.radar_motion over these frames, into the store: the
        same sums, by the frame rather than by the car (the distance and
        heading by math.hypot / math.atan2 as there -- numpy's hypot is
        another algorithm and differs in the last bit one time in six)."""
        import math
        s = self._s
        step = max(1, decimate)
        n = len(self._r)
        if s.radar is None:
            s.radar = np.full((s.nfr, s.nc, 4), np.nan)
        if skip * step >= n:
            return
        r = self._r
        wx, wz = s.cells['radarPos'], s.cells['_wz']
        last_h = np.full(s.nc, np.nan)           # each racer's held heading
        CH = 20000
        for i0 in range(skip * step, n, CH * step):
            sel = np.arange(i0, min(n, i0 + CH * step), step)
            fis = r.start + sel * r.step
            fa = r.start + np.maximum(sel - 1, 0) * r.step
            fb = r.start + np.minimum(sel + 1, n - 1) * r.step
            ta, tb = s.et[fa], s.et[fb]
            ord_ = s.order[fis]
            # the same car's position a frame before and after, in this
            # frame's place order
            ia = np.take_along_axis(s.inv_order[fa], ord_, axis=1)
            ib = np.take_along_axis(s.inv_order[fb], ord_, axis=1)
            dx = np.take_along_axis(wx[fb], ib, axis=1) - np.take_along_axis(wx[fa], ia, axis=1)
            dz = np.take_along_axis(wz[fb], ib, axis=1) - np.take_along_axis(wz[fa], ia, axis=1)
            m = len(sel)
            dist = np.array([math.hypot(x, z) for x, z in zip(dx.ravel().tolist(), dz.ravel().tolist())]).reshape(m, s.nc)
            dt = tb - ta
            with np.errstate(divide='ignore', invalid='ignore'):
                spd = np.where(dt[:, None] > 0, dist / dt[:, None], 0.0)
            upd = (dist >= 0.3) & (spd < 150.0)
            spd = np.where(spd >= 150.0, 0.0, spd)
            hd = np.full((m, s.nc), np.nan)
            ui = np.nonzero(upd)
            if len(ui[0]):
                hd[ui] = [math.atan2(x, -z) for x, z in zip(dx[ui].tolist(), dz[ui].tolist())]
            # held per racer: the last heading set, carried across frames
            inv = s.inv_order[fis]
            hdr = np.take_along_axis(hd, inv, axis=1)
            updr = np.take_along_axis(upd, inv, axis=1)
            idx = np.where(updr, np.arange(m)[:, None], -1)
            idx = np.maximum.accumulate(idx, axis=0)
            held = np.where(idx >= 0, np.take_along_axis(hdr, np.maximum(idx, 0), axis=0), last_h[None, :])
            last_h = held[-1].copy()
            h = np.take_along_axis(held, ord_, axis=1)
            out = np.stack([round_array(wx[fis], 2), round_array(wz[fis], 2),
                            round_array(h, 4), round_array(spd, 1)], axis=2)
            s.radar[fis] = out


# ------------------------------------------------------------------ fast decode
#
# NOT IN STUDIO, which has no vcrfast.exe: _decode_fast always gives None there.
# _decode, done by the older program's "vcrfast decode". The exe reads
# the replay (events.bin and pos_<slot>.bin as above), says READ and waits;
# the session and roster checks run here on events.bin, exactly as in the
# Python path, and GO sends it on through the reference lap, every car's
# race distance, the frames, the gaps and the map. It writes flat arrays
# (one per field, frame-major, racers in roster order) that _rebuild turns
# into the very dict _decode builds: same keys in the same order, same
# values. Anything wrong and _decode runs in Python.

def _decode_fast(path, rate, progress):
    """The dict of _decode by vcrfast.exe, or None when there is no such program or it fails (then Python does
    it). ValueError, as from _decode, when the replay is not a race."""
    import shutil
    import subprocess
    import tempfile
    exe = _fast_exe()
    if not exe:
        print('  vcrfast not found: decoding the replay in Python')
        return None
    info, start = parse_header(load_head(path))
    racers = [k for k, v in info['roster'].items() if not v['safetyCar']]
    tmp = tempfile.mkdtemp(prefix='vcrfast_')
    pr = None
    try:
        flags = 0x08000000 if os.name == 'nt' else 0       # CREATE_NO_WINDOW
        pr = subprocess.Popen([exe, 'decode', path, str(start), tmp, repr(float(rate)),
                               ','.join(str(c) for c in racers)],
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, creationflags=flags, text=True)

        def follow(until):
            for line in pr.stdout:
                if line.startswith('P ') and progress:
                    try:
                        progress(float(line[2:]))
                    except ValueError:
                        pass
                elif line.startswith(until):
                    return line
            return None

        if not follow('READ '):
            raise RuntimeError(pr.stderr.read().strip() or 'exit code %s' % pr.poll())
        with open(os.path.join(tmp, 'events.bin'), 'rb') as f:
            S = _events(f.read(), tmp)
        try:
            got = _check_session(path, info, S)
        except ValueError:
            pr.stdin.write('STOP\n')
            pr.stdin.close()
            pr.wait()
            raise
        if list(got) != racers:
            raise RuntimeError('roster changed')
        pr.stdin.write('GO\n')
        pr.stdin.flush()
        ok = follow('OK ')
        err = pr.stderr.read()
        if pr.wait() != 0 or not ok:
            raise RuntimeError(err.strip() or 'exit code %d' % pr.returncode)
        return _rebuild(tmp, path, info, S, racers, rate, progress)
    except ValueError:
        raise
    except Exception as e:
        if type(e).__name__ == 'Cancelled':     # the caller's progress callback stopping it
            raise
        print('  vcrfast decode failed (%s): decoding the replay in Python' % e)
        return None
    finally:
        if pr is not None and pr.poll() is None:
            pr.kill()
            pr.wait()
        shutil.rmtree(tmp, ignore_errors=True)


def _rebuild(tmp, path, info, S, racers, rate, progress):
    """_decode's dict from vcrfast decode's files."""
    meta = {}
    with open(os.path.join(tmp, 'meta.txt'), encoding='ascii') as f:
        for line in f:
            k, _, v = line.rstrip('\n').partition('=')
            meta[k] = v
    nfr, nc = int(meta['nfr']), int(meta['ncars'])
    if nc != len(racers):
        raise ValueError('car count')
    L = float(meta['L'])
    green = float(meta['green'])
    end_et = float(meta['endET'])
    max_laps = int(meta['maxLaps'])
    player = None if meta['player'] == '-' else int(meta['player'])
    start_place = [int(x) for x in meta['startPlace'].split()]
    is_player = [int(x) for x in meta['isPlayer'].split()]
    finish = {}
    for item in meta['finish'].split():
        c, et, laps = item.split(':')
        finish[int(c)] = (float(et), int(laps))
    retired = {}
    for item in meta['retired'].split():
        c, t = item.split(':')
        retired[int(c)] = float(t)

    def arr(name, dt, n):
        a = np.fromfile(os.path.join(tmp, name + '.bin'), dtype=dt)
        if len(a) != n:
            raise ValueError('%s: %d values, %d expected' % (name, len(a), n))
        return a

    cell = nfr * nc
    ets = arr('f_et', '<f8', nfr)
    phase = arr('f_phase', 'u1', nfr)
    leader_laps = arr('f_leaderlaps', '<i4', nfr)
    order = arr('c_order', 'u1', cell).reshape(nfr, nc)
    if nc > 255 or order.max() >= nc:
        raise ValueError('bad car order')
    # Every field into place order, one at a time (a long race is large).
    cells = np.empty((nfr, nc), dtype=_CELL)

    def gather(a):
        return np.take_along_axis(a, order, axis=1)

    for key, name, dt in (('laps', 'laps', '<i4'), ('pits', 'pits', '<i4'), ('penalties', 'pen', '<i4'),
                          ('penNote', 'pnote', '<i4'), ('damage', 'damage', '<u4'),
                          ('inPits', 'inpits', 'u1'), ('finishStatus', 'status', 'u1'),
                          ('bestLap', 'bestlap', '<f8'), ('lastLap', 'lastlap', '<f8'),
                          ('bestS1', 'bests1', '<f8'), ('bestS2', 'bests2', '<f8'),
                          ('curS1', 'curs1', '<f8'), ('curS2', 'curs2', '<f8'),
                          ('lapStartET', 'lapstart', '<f8'),
                          ('lapsBehindLeader', 'lapsleader', '<i4'), ('lapsBehindNext', 'lapsnext', '<i4'),
                          ('behindLeader', 'behindleader', '<f8'), ('behindNext', 'behindnext', '<f8')):
        a = gather(arr('c_' + name, dt, cell).reshape(nfr, nc))
        if _CELL[key].kind in 'iu' and (a.min() < np.iinfo(_CELL[key]).min or a.max() > np.iinfo(_CELL[key]).max):
            raise ValueError('%s out of range' % key)
        if _CELL[key] == np.dtype('<f4') and not np.array_equal(a.astype('<f4').astype('<f8'), a):
            raise ValueError('%s not exact in f32' % key)
        cells[key] = a
        del a
    for key, name in (('lapDist', 'lapdist'), ('lateral', 'lateral')):
        cells[key] = gather(np.stack([arr('c%d_%s' % (ci, name), '<f8', nfr) for ci in range(nc)], axis=1))
    for key, name in (('radarPos', 'wx'), ('_wz', 'wz')):
        cells[key] = gather(np.stack([arr('c%d_%s' % (ci, name), '<f8', nfr) for ci in range(nc)], axis=1))
    cells['id'] = np.array(racers, dtype='<i2')[order]
    cells['isPlayer'] = np.array(is_player, dtype='u1')[order]
    cells['startPlace'] = np.array(start_place, dtype='u1')[order]
    cells['place'] = np.arange(1, nc + 1, dtype='u1')[None, :]
    notes = {cid: [p[2] for p in S['pens'].get(cid, ())] for cid in racers}
    is_race_sess = S['session'].lower().startswith('race')
    store = _FrameStore(cells, ets, phase, leader_laps, order, list(racers), notes,
                        end_et, max_laps, L, green, is_race_sess)
    frames = Frames(store)
    # A race the HUD can hold as dicts (today's shape, and quicker for every
    # pass the page build makes over it) is given as one; past FRAMES_AS_DICTS
    # car-frames -- a 24 h race is 14 million -- the arrays stay.
    # VCRFRAMES=lazy / dicts in the environment forces either way.
    how = os.environ.get('VCRFRAMES', '')
    if how == 'dicts' or (how != 'lazy' and nfr * nc <= FRAMES_AS_DICTS):
        frames = list(frames)

    m = None
    if meta.get('map') == '1':
        pts = arr('map_pts', '<f8', 2 * 720).reshape(720, 2)
        have = int(meta['mapHave'])
        step = L / 720
        m = {
            'points': [[round(float(a), 2), round(float(c), 2)] for a, c in pts],
            'dist': [round(i * step, 2) for i in range(720)],
            'length': round(L, 2),
            'offset': 0.0,
            'closed': True,
            'source': 'replay',
            'samples': int(meta['mapSamples']),
            'coverage': round(float(have / 720) * 100.0, 1),
            'extent': [round(float(pts[:, 0].min()), 1), round(float(pts[:, 1].min()), 1),
                       round(float(pts[:, 0].max()), 1), round(float(pts[:, 1].max()), 1)],
        }
        if meta.get('pit') == '1':
            pp = np.fromfile(os.path.join(tmp, 'pit_pts.bin'), dtype='<f8').reshape(-1, 3)
            m['pit'] = {'points': [[round(x, 2), round(y, 2)] for x, y, _ in pp.tolist()],
                        'dist': [round(d, 1) for _, _, d in pp.tolist()],
                        'length': round(float(meta['pitLength']), 1)}
        else:
            m['pit'] = None

    rinfo = info['roster']
    roster = {cid: {'id': cid, 'startPlace': start_place[ci],
                    'driver': rinfo[cid]['driver'], 'vehicle': rinfo[cid]['vehicle'],
                    'carClass': rinfo[cid]['carClass']} for ci, cid in enumerate(racers)}
    header = {'version': 0, 'track': info['track'], 'sessionName': S['session'],
              'session': frames[0]['session'] if frames else 0,
              'startET': frames[0]['et'] if frames else 0.0,
              'recorder': 'vcrdecode', 'frameCount': len(frames),
              'startUnix': int(os.path.getmtime(path) - (frames[-1]['et'] if frames else 0)),
              'durationSeconds': (frames[-1]['et'] - frames[0]['et']) if frames else 0}
    if progress:
        progress(1.0)
    return {'header': header, 'roster': roster, 'tyres': [], 'frames': frames,
            'cleanEnd': True, 'unknown': {}, 'strides': set(),
            'map': m,
            'replay': {'green': green, 'endET': end_et, 'trackLength': L,
                       'reference': {'car': int(meta['refCar']), 'lapTime': float(meta['refLapTime'])},
                       'player': player, 'finish': finish, 'retired': retired,
                       'mod': info['mod'], 'trackFrom': info['trackFrom']}}


# ------------------------------------------------------------------ checking

def compare(rec, dec, skip_start=30.0):
    """How closely the replay-derived timing matches a live recording. rec: the recording as skrrec.read gives
    it, dec: decode's result. Frames of the same time (to 0.1 s) are compared while the race is on, from
    skip_start s after the green. Returns the share of equal places and laps, and how far the gaps in seconds
    differ (p50 = middle value, p90 = 90 % are below it)."""
    green = dec['replay']['green']
    by_et = {round(f['et'], 1): f for f in dec['frames']}
    n = place = laps = 0
    gl, gn = [], []
    for f in rec['frames']:
        if f['gamePhase'] != 5 or f['et'] < green + skip_start:
            continue
        g = by_et.get(round(f['et'], 1))
        if not g:
            continue
        mine = {c['id']: c for c in g['cars']}
        for c in f['cars']:
            m = mine.get(c['id'])
            if not m or c['finishStatus'] or m['finishStatus']:
                continue
            n += 1
            place += m['place'] == c['place']
            laps += m['laps'] == c['laps']
            if c['place'] > 1 and c['lapsBehindLeader'] == 0:
                gl.append(m['behindLeader'] - c['behindLeader'])
            if c['place'] > 1 and c['lapsBehindNext'] == 0:
                gn.append(m['behindNext'] - c['behindNext'])
    gl, gn = np.abs(gl), np.abs(gn)
    return {'samples': n, 'place': place / max(n, 1), 'laps': laps / max(n, 1),
            'leader_p50': float(np.median(gl)) if len(gl) else None,
            'leader_p90': float(np.percentile(gl, 90)) if len(gl) else None,
            'next_p50': float(np.median(gn)) if len(gn) else None,
            'next_p90': float(np.percentile(gn, 90)) if len(gn) else None}


if __name__ == '__main__':
    import time
    args = sys.argv[1:]
    if not args:
        raise SystemExit('usage: vcrdecode.py REPLAY.Vcr [--compare RECORDING.skrrec]')
    t = time.time()
    dec = decode(args[0])
    rp = dec['replay']
    print('%s -- %s, %d cars, %d frames, decoded in %.0f s'
          % (dec['header']['track'], dec['header']['sessionName'],
             len(dec['roster']), len(dec['frames']), time.time() - t))
    print('  green %.3f  end %.3f  reference lap %.1f m (car %d, %.3f s)'
          % (rp['green'], rp['endET'], rp['trackLength'],
             rp['reference']['car'], rp['reference']['lapTime']))
    last = dec['frames'][-1]
    for c in last['cars']:
        print('  P%-2d %-20s laps %2d  best %8.3f  %s'
              % (c['place'], dec['roster'][c['id']]['driver'], c['laps'],
                 c['bestLap'], {0: '', 1: 'finished', 2: 'retired'}[c['finishStatus']]))
    if '--compare' in args:
        import skrrec            # in the older program's folder only: --compare cannot run in Studio's
        rec = skrrec.read(args[args.index('--compare') + 1])
        print('  vs recording:', compare(rec, dec))
