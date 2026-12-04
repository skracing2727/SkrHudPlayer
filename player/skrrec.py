"""Read a .skrrec recording into plain Python data.

This is the reader the HUD player is built on. It is deliberately separate
from the dumper in rF2SkrRecorder/tools: that one prints, this one returns,
and only this one is correct about strides -- see below.

THE STRIDE RULE, which is the whole reason this file exists.

RecordFormat.h says a reader must work out FrameCar's size FROM THE RECORD:

    stride = (record bytes - sizeof(FrameSession)) / numCars

and copy the min(stride, what-I-understand) prefix of each car. That is what
lets the car struct grow without invalidating old files. v1 cars are 108
bytes; v2 added pathLateral and made them 116. A reader that hardcodes either
number reads the other version as garbage -- silently, because every offset
still lands inside the file and still decodes to plausible-looking doubles.

Layouts here MUST match rF2SkrOverlay/src/RecordFormat.h.
"""
import os
import struct

MAGIC = b'SKRREC\x00\x00'

HDR = '<8sII64s64siidq16sIf56x'
HDR_SIZE = 248
REC = '<II'
REC_SIZE = 8
ROSTER = '<ii32s64s32s'
ROSTER_SIZE = 136
TYRE = '<dii20s20s'
TYRE_SIZE = 56
FSESSION = '<ddiiiidiBBBB'
FSESSION_SIZE = 48

# The v1 prefix every version shares, then the v2 addition. Cars are read as
# the prefix plus whatever of the tail the file's own stride provides.
FCAR_V1 = '<ihhhhhBBbBH10dii'
FCAR_V1_SIZE = 108
FCAR_TAIL = '<d'            # pathLateral, added in v2
FCAR_TAIL_SIZE = 8
FCAR_POS = '<ff'            # world x, z: recorder 26.11.30.3 on
FCAR_POS_SIZE = 8
FCAR_EDGE = '<f4B'          # rF2's track edge, wheel surfaces: 26.11.30.4 on
FCAR_EDGE_SIZE = 8
FCAR_IMPACT = '<ff'         # rF2's last impact: time, magnitude: 2026.12.01.1 on
FCAR_IMPACT_SIZE = 8
# Strides 144 and 152 add 12 more bytes, not read here.

FCAR_YAW = '<f'             # heading (where the car points), radians: 2026.12.04.3 on
FCAR_YAW_SIZE = 4

REC_ROSTER, REC_FRAME, REC_TYRE, REC_END, REC_DAMAGE = 1, 2, 3, 4, 5
DAMAGE = '<di8s4B'          # et, id, dent[8], wheelFlat, wheelOff, flags, -
DAMAGE_SIZE = 24
REC_LIGHTS = 6
LIGHTS = '<dBBB5x'          # et, mStartLight, mNumRedLights, gamePhase: 2026.12.04 on
LIGHTS_SIZE = 16

_checked = False


def _check_sizes():
    global _checked
    if _checked:
        return
    for fmt, size, name in ((HDR, HDR_SIZE, 'FileHeader'),
                            (REC, REC_SIZE, 'RecordHeader'),
                            (ROSTER, ROSTER_SIZE, 'Roster'),
                            (TYRE, TYRE_SIZE, 'Tyre'),
                            (FSESSION, FSESSION_SIZE, 'FrameSession'),
                            (FCAR_V1, FCAR_V1_SIZE, 'FrameCar v1')):
        actual = struct.calcsize(fmt)
        if actual != size:
            raise SystemExit('%s: format says %d bytes, constant says %d -- '
                             'the layout and the constant disagree'
                             % (name, actual, size))
    _checked = True


def text(raw):
    return raw.split(b'\x00', 1)[0].decode('latin-1', 'replace')


def read_header(path):
    """Just the 248-byte header. Cheap enough to call for every file in a
    folder, which is what makes a picker listing possible -- reading whole
    recordings to populate a menu would take seconds per race."""
    _check_sizes()
    with open(path, 'rb') as f:
        raw = f.read(HDR_SIZE)
    if len(raw) < HDR_SIZE or raw[:8] != MAGIC:
        return None
    f = struct.unpack_from(HDR, raw, 0)
    return {
        'version': f[1], 'track': text(f[3]), 'sessionName': text(f[4]),
        'session': f[5], 'startET': f[7], 'startUnix': f[8],
        'recorder': text(f[9]),
        # Zero on v1/v2 files and on anything the game was killed during.
        'frameCount': f[10], 'durationSeconds': f[11],
    }


def read(path, memo=None):
    """Returns a dict: header, roster, tyres, frames, cleanEnd, unknown.

    memo: a dict kept between calls for a recording that is still being
    written (the live feed). Only the bytes added since the last call are
    read and parsed; what was parsed before is reused. The lists in the
    result are the memo's own and grow on the next call."""
    _check_sizes()
    if memo is not None and memo.get('path') == path:
        try:
            size = os.path.getsize(path)
        except OSError:
            size = -1
        if size >= memo['pos']:
            with open(path, 'rb') as f:
                head = f.read(HDR_SIZE)
                if head == memo['head']:
                    f.seek(memo['pos'])
                    more = f.read()
                    r = memo['rec']
                    used, end = _records(more, 0, r['roster'], r['tyres'], r['frames'],
                                         r['unknown'], memo['strides'], r['damage'],
                                         r.setdefault('lights', []))
                    memo['pos'] += used
                    r['cleanEnd'] = r['cleanEnd'] or end
                    r['strides'] = sorted(memo['strides'])
                    return r
    with open(path, 'rb') as f:
        data = f.read()

    if len(data) < HDR_SIZE:
        raise SystemExit('file is too short to hold a header')
    if data[:8] != MAGIC:
        raise SystemExit('not a .skrrec file (bad magic: %r)' % data[:8])

    f = struct.unpack_from(HDR, data, 0)
    header = {
        'version': f[1], 'headerBytes': f[2],
        'track': text(f[3]), 'sessionName': text(f[4]), 'session': f[5],
        'startET': f[7], 'startUnix': f[8], 'recorder': text(f[9]),
        # Zero in v1/v2 files and in anything cut short by a crash. Callers
        # must treat zero as "unknown", never as "empty".
        'frameCount': f[10], 'durationSeconds': f[11],
    }

    pos = header['headerBytes']
    roster, tyres, frames = {}, [], []
    unknown = {}
    strides = set()
    damage, lights = [], []
    used, clean_end = _records(data, pos, roster, tyres, frames, unknown, strides, damage, lights)
    rec = {'header': header, 'roster': roster, 'tyres': tyres, 'damage': damage,
           # rF2's start lights at each change: frame 0 dark, 1..reds that
           # many reds lit, reds + 1 green. Empty before recorder 2026.12.04.
           'lights': lights,
           'frames': frames, 'cleanEnd': clean_end, 'unknown': unknown,
           'strides': sorted(strides)}
    if memo is not None:
        memo.clear()
        memo.update(path=path, head=data[:HDR_SIZE], pos=pos + used,
                    rec=rec, strides=strides)
    return rec


def _records(data, pos, roster, tyres, frames, unknown, strides, damage=None, lights=None):
    """Parses the records in data from pos, appending to the lists given.
    Returns (bytes used -- up to the end of the last whole record, clean end
    seen). A record cut short (still being written) is left for next time."""
    start = pos
    clean_end = False
    while pos + REC_SIZE <= len(data):
        rtype, nbytes = struct.unpack_from(REC, data, pos)
        if pos + REC_SIZE + nbytes > len(data):
            # Not corruption: the game was killed mid-write (or, live, is
            # still writing it). Everything before this point is good.
            break
        pos += REC_SIZE
        body = data[pos:pos + nbytes]
        pos += nbytes

        if rtype == REC_ROSTER:
            r = struct.unpack(ROSTER, body[:ROSTER_SIZE])
            roster[r[0]] = {'id': r[0], 'startPlace': r[1],
                            'driver': text(r[2]), 'vehicle': text(r[3]),
                            'carClass': text(r[4])}

        elif rtype == REC_TYRE:
            t = struct.unpack(TYRE, body[:TYRE_SIZE])
            tyres.append({'et': t[0], 'id': t[1],
                          'front': text(t[3]), 'rear': text(t[4])})

        elif rtype == REC_FRAME:
            s = struct.unpack_from(FSESSION, body, 0)
            ncars = s[5]
            if ncars <= 0:
                continue

            stride = (len(body) - FSESSION_SIZE) // ncars
            if stride < FCAR_V1_SIZE:
                continue                      # older than we can read at all
            strides.add(stride)

            cars = []
            off = FSESSION_SIZE
            for _ in range(ncars):
                if off + stride > len(body):
                    break
                c = struct.unpack_from(FCAR_V1, body, off)
                lateral = 0.0
                if stride >= FCAR_V1_SIZE + FCAR_TAIL_SIZE:
                    lateral = struct.unpack_from(FCAR_TAIL, body,
                                                 off + FCAR_V1_SIZE)[0]
                wpos = None
                if stride >= FCAR_V1_SIZE + FCAR_TAIL_SIZE + FCAR_POS_SIZE:
                    wpos = struct.unpack_from(FCAR_POS, body,
                                             off + FCAR_V1_SIZE + FCAR_TAIL_SIZE)
                edge = surf = None
                base = FCAR_V1_SIZE + FCAR_TAIL_SIZE + FCAR_POS_SIZE
                if stride >= base + FCAR_EDGE_SIZE:
                    x = struct.unpack_from(FCAR_EDGE, body, off + base)
                    edge, surf = x[0], x[1:]
                imp = None
                if stride >= base + FCAR_EDGE_SIZE + FCAR_IMPACT_SIZE:
                    imp = struct.unpack_from(FCAR_IMPACT, body, off + base + FCAR_EDGE_SIZE)
                yaw = None
                yb = base + FCAR_EDGE_SIZE + FCAR_IMPACT_SIZE + 12   # past 12 blank bytes
                if stride >= yb + FCAR_YAW_SIZE:
                    yaw = struct.unpack_from(FCAR_YAW, body, off + yb)[0]
                off += stride                 # the file's stride, not ours
                cars.append({
                    'id': c[0], 'place': c[1], 'startPlace': c[2],
                    'laps': c[3], 'pits': c[4], 'penalties': c[5],
                    'inPits': c[6], 'isPlayer': c[7], 'finishStatus': c[8],
                    'lapDist': c[11], 'bestLap': c[12], 'lastLap': c[13],
                    'bestS1': c[14], 'bestS2': c[15],
                    'curS1': c[16], 'curS2': c[17], 'lapStartET': c[18],
                    'behindNext': c[19], 'behindLeader': c[20],
                    'lapsBehindNext': c[21], 'lapsBehindLeader': c[22],
                    'lateral': lateral,
                    'pos': wpos,
                    # rF2's track edge from the centre path on the car's
                    # side, and the surface under each wheel (FL FR RL RR:
                    # 0 dry 1 wet 2 grass 3 dirt 4 gravel 5 kerb, 255 none).
                    'edge': edge, 'surface': surf,
                    # rF2's last impact (time, magnitude); a new time is a
                    # new hit. None in recordings from before 2026.12.01.
                    'impact': imp,
                    # Where the car points, radians (rF2's own orientation);
                    # None before recorder 2026.12.04.3.
                    'yaw': yaw,
                })
            frames.append({
                'et': s[0], 'endET': s[1], 'maxLaps': s[2],
                'session': s[3], 'numVehicles': s[4], 'trackLength': s[6],
                'leaderLaps': s[7], 'isRace': s[8], 'gamePhase': s[9],
                'yellow': s[10], 'cars': cars,
                # bit 0/1/2 = local yellow in sector 1/2/3 (recorder 26.11.30+)
                'sectorYellow': s[11],
            })

        elif rtype == REC_DAMAGE and damage is not None and len(body) >= DAMAGE_SIZE:
            # A car's damage changed: telemetry's dent levels (0-2 at 8
            # points), flat / detached wheels (bits FL FR RL RR), bit 0 parts
            # detached, bit 1 overheating. Recorder 2026.12.01.2 on.
            x = struct.unpack(DAMAGE, body[:DAMAGE_SIZE])
            damage.append({'et': x[0], 'id': x[1], 'dent': list(x[2]),
                           'flat': x[3], 'off': x[4], 'flags': x[5]})

        elif rtype == REC_LIGHTS and lights is not None and len(body) >= LIGHTS_SIZE:
            x = struct.unpack(LIGHTS, body[:LIGHTS_SIZE])
            lights.append({'et': x[0], 'frame': x[1], 'reds': x[2], 'phase': x[3]})

        elif rtype == REC_END:
            clean_end = True
        else:
            unknown[rtype] = unknown.get(rtype, 0) + 1

    return pos - start, clean_end


def duration(rec):
    """Seconds from the first frame to the last. Measured, not the header's
    stamp -- the stamp is zero on anything written before v3 or cut short."""
    fr = rec['frames']
    if len(fr) < 2:
        return 0.0
    return fr[-1]['et'] - fr[0]['et']
