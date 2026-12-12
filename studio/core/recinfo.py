"""What the recorder plugin saved and the replay does not have: the car's full
name (with its race number) and the damage. Read from the
recording with the same name as the replay, if there is one."""
import os
import re
import struct


def _s(b):
    return b.split(b'\0')[0].decode('latin-1')


def read(replay):
    """{slot: dict(driver, num)},
    damage = {slot: [(t, dent levels 0-2 at 8 points, flat wheels, wheels off, part off)]},
    written at each change; None if that recorder did not save damage yet."""
    root = os.path.dirname(os.path.dirname(os.path.abspath(replay)))
    p = os.path.join(root, 'Log', 'SkrRecordings', os.path.splitext(os.path.basename(replay))[0] + '.skrrec')
    cars, dmg = {}, {}
    try:
        with open(p, 'rb') as f:
            d = f.read()
    except OSError:
        return cars, None
    if d[:8] != b'SKRREC\0\0':
        return cars, None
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
        elif kind == 5:
            t, i = struct.unpack_from('<di', d, o)
            dmg.setdefault(i, []).append((t, tuple(d[o + 12:o + 20]), d[o + 20], d[o + 21], d[o + 22] & 1))
        o += n
    return cars, dmg if ver >= [2026, 12, 1, 2] else None
