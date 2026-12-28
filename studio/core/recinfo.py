"""What the recorder plugin saved and the replay does not have: the car's full
name (with its race number), the tyre names and the damage. Read from the
recording with the same name as the replay, if there is one and it is of the same race."""
import os
import re
import struct

import drivers
import vcrsplit


def _s(b):
    return drivers.header_text(b.split(b'\0')[0])          # UTF-8 as rF2 hands it to the plugin, else the western alphabet


def recording(replay, track=None, end=None):
    """The recording of this replay, or None. rF2 uses a name again after a replay
    is deleted, and the recorder then calls its new file "name (2)": so every file
    with this name is looked at, and the track must be the same and both must stop
    at the same moment of the session (within 1 s in all pairs looked at)."""
    root = os.path.dirname(os.path.dirname(os.path.abspath(replay)))
    d, base = os.path.join(root, 'Log', 'SkrRecordings'), os.path.splitext(os.path.basename(replay))[0]
    try:
        files = [f for f in os.listdir(d) if f.lower().endswith('.skrrec') and re.fullmatch(re.escape(base) + r'( \(\d+\))?', f[:-7], re.I)]
        if not files:
            return None
        if end is None:
            with vcrsplit._open_raw(replay) as f:
                h = vcrsplit._read_header(f)[1]
            m = re.search(r'Layout\s*=\s*"?([^"\r\n]+)', h['rfm'])
            track, end = m.group(1).strip() if m else None, h['end']
    except Exception:
        return None
    best = None
    for f in files:
        p = os.path.join(d, f)
        try:
            r = vcrsplit.skrrec_info(p)
            # the replay tells the layout's name, the recorder the track's (Fuji Speedway Endurance, Fuji International Speedway)
            if not r or track and r[0] and track.lower() != r[0].lower() and not base.lower().startswith(r[0].lower() + ' '):
                continue
            if r[3] > 0:                         # its length is written when it is closed
                far = abs(r[2] + r[3] - end)
                ok = far <= 5
            else:                                # not closed well: at least not older than the replay
                far, ok = 5, os.path.getmtime(p) > os.path.getmtime(replay) - 600
        except (OSError, ValueError):
            continue
        if ok and (best is None or far < best[0]):
            best = far, p
    return best and best[1]


def read(replay):
    """{slot: dict(driver, num)}, tyres = {slot: [(t, front, rear)]},
    damage = {slot: [(t, dent levels 0-2 at 8 points, flat wheels, wheels off, part off)]},
    written at each change; None if that recorder did not save damage yet."""
    p = recording(replay)
    cars, tyres, dmg = {}, {}, {}
    if not p:
        return cars, tyres, None
    try:
        with open(p, 'rb') as f:
            d = f.read()
    except OSError:
        return cars, tyres, None
    if d[:8] != b'SKRREC\0\0':
        return cars, tyres, None
    ver = [int(x) for x in re.findall(r'\d+', _s(d[168:184]))]
    o = struct.unpack_from('<I', d, 12)[0]
    while o + 8 <= len(d):
        kind, n = struct.unpack_from('<II', d, o)
        o += 8
        if o + n > len(d):
            break
        if kind == 1:
            i = struct.unpack_from('<i', d, o)[0]
            veh = _s(d[o + 40:o + 104])
            m = re.search(r'#\s*(\d+)', veh)
            cars.setdefault(i, {}).update(driver=_s(d[o + 8:o + 40]), num=m.group(1) if m else '')
        elif kind == 3:
            t, i = struct.unpack_from('<di', d, o)
            tyres.setdefault(i, []).append((t, _s(d[o + 16:o + 36]), _s(d[o + 36:o + 56])))
        elif kind == 5:
            t, i = struct.unpack_from('<di', d, o)
            dmg.setdefault(i, []).append((t, tuple(d[o + 12:o + 20]), d[o + 20], d[o + 21], d[o + 22] & 1))
        o += n
    return cars, tyres, dmg if ver >= [2026, 12, 1, 2] else None
