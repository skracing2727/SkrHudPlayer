"""The files of the second recorder plugin (UserData\\Log\\SkrRecordings2\\*.skr2,
format: rF2SkrRecorder2\\src\\Writer.h): everything rF2 gives a plugin, for every
car. Read here: when a car may open its DRS (mRearFlapLegalStatus, not found in
the replay), dents, flat tyres, lost wheels and parts, tyre names and
car names. The layout of the structures is in the file itself.

Which file belongs to a replay: the same track and session number, (nearly) the
same drivers, and both running at the same time of the same day. The recording
stops when the session does, the replay up to some minutes later.

Used by the loading of a race (read, in its own thread; the result is race['rec2']), the
Replays tab and replayfiles (recordings, match). overlaydata takes the damage, names and
tyres from it, raceread.drs_range the DRS. All times are the session's clock in seconds,
the same as in the replay. A new file is only read when the race had DRS or there is no
file of the first recorder (app/main.py), because it could be gigabytes at first.

Fields that the plugin does not write are 0 in the file: do not take a 0 for a measured value.

Not the same program as tools\\skr2.py of the plugin, which only has the name in common.

What Studio uses of a file is kept in KEEP (a small file each): it is read once,
and stays when the big file is deleted."""
import ctypes
import json
import os
import pickle
import re
import struct
import time

import numpy as np

import drivers
import findrf2
import raceread
import trackaiw
import vcrsplit

# Part of the key of everything in KEEP: raise it when _facts or _read gives something else for the same file,
# or the old answers stay in use.
VERSION = 4                # 3: driver names as UTF-8, as the recorder writes them (23 Dec 2026). 4: the number of each car a slot had
KEEP = os.path.join(findrf2.DATA, 'recorder')
BLK1, BLK2 = 0x314B4C42, 0x324B4C42         # 'BLK1', 'BLK2': the two kinds of block, see Writer.h


def folder(replay):
    """The folder of the .skr2 files that goes with the folder of this replay (both are in UserData)."""
    return os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(replay))), 'Log', 'SkrRecordings2')


class _Unpack:
    """Windows' own Xpress-Huffman, as the plugin packs it."""
    def __init__(self):
        self.cab, self.h = ctypes.WinDLL('cabinet'), ctypes.c_void_p()
        if not self.cab.CreateDecompressor(4, None, ctypes.byref(self.h)):
            raise OSError('CreateDecompressor failed')

    def __call__(self, data, size):
        out, got = ctypes.create_string_buffer(size), ctypes.c_size_t()
        if not self.cab.Decompress(self.h, data, ctypes.c_size_t(len(data)), out, ctypes.c_size_t(size), ctypes.byref(got)):
            raise OSError('Decompress failed')
        return out.raw[:got.value]

    def close(self):
        self.cab.CloseDecompressor(self.h)


def _layout(f):
    """{struct: {field: offset, 'size': bytes}} from the header of the open file, which then stands at
    the first block. None if it is not a .skr2."""
    h = f.read(16)
    if h[:8] != b'SKR2REC\0' or len(h) < 16:
        return None
    return {s['struct']: dict({x[0]: x[3] for x in s['fields']}, size=s['size']) for s in json.loads(f.read(struct.unpack_from('<I', h, 12)[0]))['schema']}


def _block(b, mark, watch=None):
    """(type, block, from, to) of every record in an unpacked block. Format 2: without
    the exact repeats; watch
    [(from, to)]: only the telemetry records where one of these bytes changes."""
    if mark == BLK1:
        q = 0                    # 13 bytes before each record: type, length, time (QPC, not used in Studio)
        while q + 13 <= len(b):
            n = struct.unpack_from('<I', b, q + 1)[0]
            if q + 13 + n > len(b):
                break
            yield b[q], b, q + 13, q + 13 + n
            q += 13 + n
        return
    # groups: (type, slot, bytes per record, how many, rows kept). A record that repeats the one before it is only in dup
    nrec, _, ng = struct.unpack_from('<III', b)
    groups = [struct.unpack_from('<BiIII', b, 12 + 17 * i) for i in range(ng)]
    o = 12 + 17 * ng
    # of: the group of each record, low bytes first, then the high ones. The times (8 bytes each) are skipped
    of, dup = np.frombuffer(b, np.uint8, 2 * nrec, o).reshape(2, nrec), np.frombuffer(b, np.uint8, nrec, o + 10 * nrec)
    of, o, out = of[0] + of[1].astype(int) * 256, o + 11 * nrec, []
    for g, (kind, _, n, _, rows) in enumerate(groups):
        # x: one line per byte of the record, one column per row, each row XOR the row before it
        x = np.frombuffer(b, np.uint8, n * rows, o).reshape(n, rows)
        o += n * rows
        if not n:
            continue
        a, keep = np.ascontiguousarray(np.bitwise_xor.accumulate(x, axis=1).T), range(rows)
        if kind == 1 and watch:
            new = np.zeros(rows, bool)
            # x is XOR: not 0 = changed. The first row of each block is always given: a block stands alone
            for p, q in watch:
                new |= x[p:q].any(0)
            new[0] = True
            keep = np.flatnonzero(new).tolist()
        at = np.flatnonzero((of == g) & (dup == 0))            # the place of each row among all records
        out += [(int(at[i]), kind, a, i, n) for i in keep]
    for _, kind, a, i, n in sorted(out, key=lambda x: x[0]):   # in the order written, not car by car: _green needs that
        yield kind, a[i].tobytes(), 0, n


def _records(path, layout, progress=None, watch=None):
    """(type, block, from, to) of every record (see _block); layout gets the
    structures, watch(layout) tells what to look at. A block cut short (a crash) ends it."""
    size, un = max(1, os.path.getsize(path)), _Unpack()
    try:
        with open(path, 'rb') as f:
            got = _layout(f)
            if not got:
                return
            layout.update(got)
            look = watch and watch(layout)
            while True:
                h = f.read(16)
                if len(h) < 16:
                    return
                mark, raw, packed, flags = struct.unpack('<4I', h)
                b = f.read(packed)
                if mark not in (BLK1, BLK2) or len(b) < packed:
                    return
                yield from _block(un(b, raw) if flags & 1 else b, mark, look)
                if progress:
                    progress(f.tell() / size)
    finally:
        un.close()


def _s(b, o, n):
    return drivers.header_text(b[o:o + n].split(b'\0')[0])     # rF2 hands the plugin UTF-8 (EchoPark 16 Dec 2026: a name with an accent)


def _cars(b, o, L):
    """[(slot, driver, car name)] of a scoring record."""
    S, V = L['ScoringInfoV01'], L['VehicleScoringInfoV01']
    # behind the session's struct: how many cars, then their structs
    k = struct.unpack_from('<I', b, o + S['size'])[0]
    out = []
    for i in range(k):
        v = o + S['size'] + 4 + i * V['size']
        out.append((struct.unpack_from('<i', b, v + V['mID'])[0], _s(b, v + V['mDriverName'], 32), _s(b, v + V['mVehicleName'], 64)))
    return out


def _facts(path):
    """What the file itself says: dict(end: the session's clock at the last record,
    drivers), or None when nobody drove (rF2 also starts a session to play a replay).
    Fast: it steps from block to block and unpacks only the last ones and the first ones. end comes
    from the telemetry only, so a file with scoring alone also gives None (two of 164 files on
    30 Dec 2026, sessions of 4 s): Studio then calls it empty."""
    un = _Unpack()
    try:
        with open(path, 'rb') as f:
            L, at, size = _layout(f), [], os.path.getsize(path)
            if not L:
                return None
            while True:
                o, h = f.tell(), f.read(16)
                if len(h) < 16:
                    break
                mark, _, n, _ = struct.unpack('<4I', h)
                if mark not in (BLK1, BLK2) or o + 16 + n > size:
                    break
                at.append(o)
                f.seek(n, 1)

            def look(i):
                f.seek(at[i])
                mark, raw, n, flags = struct.unpack('<4I', f.read(16))
                b, t, who = f.read(n), None, set()
                for kind, b, o, _ in _block(un(b, raw) if flags & 1 else b, mark):
                    if kind == 1:
                        t = max(t or 0, struct.unpack_from('<d', b, o + L['TelemInfoV01']['mElapsedTime'])[0])
                    elif kind == 2:
                        who |= {n for _, n, _ in _cars(b, o, L)}
                return t, who
            end, who = None, set()
            # from the end back, until a clock and names are found (why at most 100 blocks: reason not found)
            for i in list(range(len(at) - 1, -1, -1))[:100]:
                t, w = look(i)
                who |= w
                end = t if end is None else end
                if end is not None and who:
                    break
            if end is None:
                return None
            for i in range(min(len(at), 100)):      # who drove at the beginning
                w = look(i)[1]
                who |= w
                if w:
                    break
            return dict(end=end, drivers=sorted(who))
    finally:
        un.close()


# KEEP: '<file name>.pkl' = (key, what _read gave), index.pkl = {file name: what _facts gave, with its key}.
# A file there that cannot be read counts as not there, and is made again.
def _small(name):
    return os.path.join(KEEP, name + '.pkl')


def _load(p):
    try:
        with open(p, 'rb') as f:
            return pickle.load(f)
    except Exception:
        return None


def _save(p, x):
    try:
        os.makedirs(KEEP, exist_ok=True)
        with open(p + '.part', 'wb') as f:
            pickle.dump(x, f)
        os.replace(p + '.part', p)
    except OSError:
        pass


def recordings(d):
    """[dict(path, name, track, session, began, ended: time of day, end, drivers,
    size, here: the file is there, not only what Studio kept of it; small: what Studio
    uses is kept)] in folder d, also those nobody drove in (end None). Writes KEEP/index.pkl when
    there are new files. The start comes from the file's name, the end from its date: a copy that
    does not keep its date is not found any more. A .part (the session is running, or rF2 stopped
    without closing the file) is not listed."""
    index, new, out = _load(os.path.join(KEEP, 'index.pkl')) or {}, False, []
    try:
        names = {f for f in os.listdir(d) if f.lower().endswith('.skr2')}
    except OSError:
        names = set()
    for f in sorted(names | set(index)):
        m = re.fullmatch(r'(.*)_S(\d+)_(\d{8}-\d{6})\.skr2', f, re.I)
        if not m:
            continue
        p, x, small = os.path.join(d, f), index.get(f), os.path.exists(_small(f))
        if f in names:
            try:
                st = os.stat(p)
                if not x or x['key'] != (VERSION, st.st_size, int(st.st_mtime)):
                    x, new = dict(_facts(p) or dict(end=None, drivers=[]), key=(VERSION, st.st_size, int(st.st_mtime))), True
                    index[f] = x
            except (OSError, ValueError, KeyError, struct.error):
                continue
        elif not small:
            continue
        out.append(dict(path=p, name=f, track=m[1], session=int(m[2]), began=time.mktime(time.strptime(m[3], '%Y%m%d-%H%M%S')), ended=x['key'][2],
                        end=x['end'], drivers=x['drivers'], size=x['key'][1], here=f in names, small=small))
    if new:
        _save(os.path.join(KEEP, 'index.pkl'), index)
    return out


def _plain(s):
    """A name without everything but letters and digits: the plugin writes "_" for the rest."""
    return re.sub(r'[^a-z0-9]', '', s.lower())


def match(replay, recs=None, h=None):
    """The recording of this replay out of recs, or None. h: the header of the replay, if it was read
    already. All 28 recordings of 13 Dec 2026 found their own replay with the limits below; where the
    limits themselves (70 %, half, 60 s, 600 s) come from: reason not found."""
    recs = recordings(folder(replay)) if recs is None else recs
    if h is None:
        with vcrsplit._open_raw(replay) as f:
            h = vcrsplit._read_header(f)[1]
    layout = trackaiw.raced(replay, h['rfm'], h['aiw'], h['trackdir'], h['trackver'])[0]
    base = os.path.splitext(os.path.basename(replay))[0]
    # the track has other names in other places: that of the layout, of the folder, in the replay's file name
    mine = {_plain(x) for x in (layout, h.get('trackdir') or '', re.sub(r'\s+(P\d+|Q\d+|R\d+|WU)\s+\d+.*$', '', base, flags=re.I))} - {''}
    # n: rF2's number of the session (1-4 practice, 5-8 qualifying, 9 warm-up, 10-13 race)
    n, who = h['session_block'][1][1] & 15, {c['name'] for c in h['cars']}
    saved = os.path.getmtime(replay)
    began, good, fits = saved - (h['end'] - h['start']), [], []
    for r in recs:
        if r['end'] is None or r['session'] != n or _plain(r['track']) not in mine or len(who & set(r['drivers'])) < max(1, .7 * len(r['drivers'])):
            continue
        # both: how many seconds of the day the two files were being made at the same time. And the one that
        # ended later on the PC's clock must also have ended that much later on the session's clock
        both = min(saved, r['ended']) - max(began, r['began'])
        if both > .5 * min(saved - began, r['ended'] - r['began']) and abs((saved - r['ended']) - (h['end'] - r['end'])) < 60:
            good.append((-both, r))
        elif r['end'] > h['start'] and h['end'] < r['end'] + 600:
            fits.append(r)
    if good:
        return min(good, key=lambda x: x[0])[1]
    # a piece of a split replay, or a copy: its date says nothing. Only its name can tell that
    return fits[0] if len(fits) == 1 and re.search(r' part \d', base) else None


def find(race):
    """The recording of an open race, or None. Can take long: the last way reads files to their green light."""
    recs = recordings(folder(race['path']))
    r = match(race['path'], recs)
    if r:
        return r
    g = raceread.green(race['raw'])              # a race that was copied: its green light at the same moment
    who = {x.get('driver') for x in race['roster'].values()}
    for r in recs if g else ():
        if r['here'] and r['session'] >= 10 and r['end'] and _plain(r['track']) == _plain(race['track']) and len(who & set(r['drivers'])) >= .7 * len(r['drivers']):
            x = _green(r['path'])
            if x and abs(x - g) < .1:
                return r
    return None


def _green(path):
    """The green light in a recording (session's clock), or None: read only that far. Phases of rF2: below 5
    before the start, 5 green, 6 full course yellow, 8 over."""
    L, red = {}, False                         # red: a phase before the green was seen
    for kind, b, o, _ in _records(path, L):
        if kind == 2:
            S = L['ScoringInfoV01']
            phase = b[o + S['mGamePhase']]
            if phase == 5 and red:
                return struct.unpack_from('<d', b, o + S['mCurrentET'])[0]
            if phase >= 5:
                return None                    # it was begun after the start
            red = True
    return None


def _watch(L):
    """The bytes of a telemetry record that _read looks at: [(from, to)]. What _read uses must be in here, or a
    change of it is missed in files of format 2."""
    T, W = L['TelemInfoV01'], L['TelemWheelV01']
    out = [(T['mDentSeverity'], T['mDentSeverity'] + 8), (T['mDetached'], T['mDetached'] + 1), (T['mRearFlapLegalStatus'], T['mRearFlapLegalStatus'] + 1),
           (T['mFrontTireCompoundName'], T['mFrontTireCompoundName'] + 18), (T['mRearTireCompoundName'], T['mRearTireCompoundName'] + 18)]
    for i in range(4):
        w = T['mWheel'] + i * W['size']
        out += [(w + W['mFlat'], w + W['mFlat'] + 1), (w + W['mDetached'], w + W['mDetached'] + 1)]
    return out


def _read(path, progress):
    """The whole file -> what read() returns. Everything is written down at each change only; a car's first
    record always counts as a change for damage and tyre names, and for DRS when it is not 0."""
    L, cars, tyres, dmg, drs, last, legal = {}, {}, {}, {}, {}, {}, {}
    T = W = None
    for kind, b, o, _ in _records(path, L, progress, _watch):
        if kind == 1:
            if T is None:
                T, W = L['TelemInfoV01'], L['TelemWheelV01']
                wheels = [T['mWheel'] + i * W['size'] for i in range(4)]
                et, dent, part, flap = T['mElapsedTime'], T['mDentSeverity'], T['mDetached'], T['mRearFlapLegalStatus']
                flat, off, front, rear = W['mFlat'], W['mDetached'], T['mFrontTireCompoundName'], T['mRearTireCompoundName']
            c, = struct.unpack_from('<i', b, o)
            # now = 8 dents, then flat and off for each wheel (FL FR RL RR), then a part lost
            now = b[o + dent:o + dent + 8], bytes(b[o + w + k] for w in wheels for k in (flat, off)), b[o + part]
            if last.get(c) != now:
                last[c] = now
                # bit 0 to 3 = FL FR RL RR; k = 0 flat, 1 off: as in the files of the first recorder
                bits = lambda k: sum(1 << i for i in range(4) if now[1][2 * i + k])
                dmg.setdefault(c, []).append((struct.unpack_from('<d', b, o + et)[0], tuple(now[0]), bits(0), bits(1), now[2] & 1))
            v = b[o + flap]
            if v != legal.get(c, 0):
                legal[c] = v
                drs.setdefault(c, []).append((struct.unpack_from('<d', b, o + et)[0], v))
            names = b[o + front:o + front + 18], b[o + rear:o + rear + 18]
            if last.get((c, 'ty')) != names:
                last[c, 'ty'] = names
                tyres.setdefault(c, []).append((struct.unpack_from('<d', b, o + et)[0], _s(names[0], 0, 18), _s(names[1], 0, 18)))
        elif kind == 2:
            for c, driver, veh in _cars(b, o, L):
                x = cars.setdefault(c, {})
                if x.get('veh') != veh:
                    m = re.search(r'#\s*(\d+)', veh)
                    x.update(veh=veh, num=m[1] if m else '')
                    x.setdefault('names', []).append(          # [(t, number)] of each car the slot had
                        (struct.unpack_from('<d', b, o + L['ScoringInfoV01']['mCurrentET'])[0], x['num']))
                x['driver'] = driver
    return dict(file=path, cars=cars, tyres=tyres, damage=dmg, drs=drs)


def read(race, progress=None):
    """dict(file, cars, tyres, damage: as recinfo.read; drs: {slot: [(t, 0 no /
    1 close enough, not yet / 2 may open)]} at each change), or None. rF2 also gives 1 and 2 to cars
    without DRS: raceread.drs_range looks if anybody opened it. progress(0 to 1) while reading."""
    r = find(race)
    if not r:
        return None
    key, x = (VERSION, r['ended']), _load(_small(r['name']))
    if x and (x[0] == key or not r['here']):
        return x[1]
    if not r['here']:
        return None
    out = _read(r['path'], progress)
    _save(_small(r['name']), (key, out))
    return out
