"""Read a .skrrec recording and print what is in it.

The point of this is verification without the game: after a race you can look
at a recording and know whether it captured what it should have, rather than
finding out later when playback draws nothing.

    python dumprec.py <file.skrrec>              summary only
    python dumprec.py <file.skrrec> --frames 5   plus the first 5 frames
    python dumprec.py <file.skrrec> --at 1234.5  the frame nearest that ET

The struct layouts here MUST match src/RecordFormat.h. If that header changes,
change this too -- a dumper that silently disagrees with the writer is worse
than no dumper, because it makes a good file look broken.
"""
import struct
import sys

MAGIC = b'SKRREC\x00\x00'

# '<' little-endian, no padding -- matches #pragma pack(1) on the C side.
HDR = '<8sII64s64siidq16s64x'
HDR_SIZE = 248
REC = '<II'
REC_SIZE = 8
ROSTER = '<ii32s64s32s'
ROSTER_SIZE = 136
TYRE = '<dii20s20s'
TYRE_SIZE = 56
FSESSION = '<ddiiiidiBBBB'
FSESSION_SIZE = 48
FCAR = '<ihhhhhBBbBH10dii'
FCAR_SIZE = 108

REC_ROSTER, REC_FRAME, REC_TYRE, REC_END = 1, 2, 3, 4


def text(raw):
    return raw.split(b'\x00', 1)[0].decode('latin-1', 'replace')


def read(path):
    with open(path, 'rb') as f:
        data = f.read()

    if len(data) < HDR_SIZE:
        raise SystemExit('file is too short to hold a header')
    if data[:8] != MAGIC:
        raise SystemExit('not a .skrrec file (bad magic: %r)' % data[:8])

    fields = struct.unpack_from(HDR, data, 0)
    header = {
        'version': fields[1],
        'headerBytes': fields[2],
        'track': text(fields[3]),
        'sessionName': text(fields[4]),
        'session': fields[5],
        'startET': fields[7],
        'startUnix': fields[8],
        'recorder': text(fields[9]),
    }

    # headerBytes rather than HDR_SIZE, so a file written by a later version
    # with a longer header still reads: skip forward by what it declares.
    pos = header['headerBytes']
    roster, tyres, frames = {}, [], []
    clean_end = False
    unknown = {}

    while pos + REC_SIZE <= len(data):
        rtype, nbytes = struct.unpack_from(REC, data, pos)
        pos += REC_SIZE
        if pos + nbytes > len(data):
            print('  ! truncated %d-byte record at offset %d -- file was cut short'
                  % (nbytes, pos))
            break
        body = data[pos:pos + nbytes]
        pos += nbytes

        if rtype == REC_ROSTER:
            r = struct.unpack(ROSTER, body[:ROSTER_SIZE])
            roster[r[0]] = {'startPlace': r[1], 'driver': text(r[2]),
                            'vehicle': text(r[3]), 'carClass': text(r[4])}
        elif rtype == REC_TYRE:
            t = struct.unpack(TYRE, body[:TYRE_SIZE])
            tyres.append({'et': t[0], 'id': t[1],
                          'front': text(t[3]), 'rear': text(t[4])})
        elif rtype == REC_FRAME:
            s = struct.unpack_from(FSESSION, body, 0)
            ncars = s[5]
            cars = []
            off = FSESSION_SIZE
            for _ in range(ncars):
                if off + FCAR_SIZE > len(body):
                    break
                c = struct.unpack_from(FCAR, body, off)
                off += FCAR_SIZE
                cars.append({
                    'id': c[0], 'place': c[1], 'laps': c[3],
                    'pits': c[4], 'inPits': c[6], 'isPlayer': c[7],
                    'lapDist': c[11], 'bestLap': c[12], 'lastLap': c[13],
                    'behindNext': c[19], 'behindLeader': c[20],
                    'lapsBehindNext': c[21], 'lapsBehindLeader': c[22],
                })
            frames.append({'et': s[0], 'endET': s[1], 'maxLaps': s[2],
                           'numVehicles': s[4], 'leaderLaps': s[7],
                           'isRace': s[8], 'gamePhase': s[9], 'cars': cars})
        elif rtype == REC_END:
            clean_end = True
        else:
            # Exactly the case the tagged-record format exists for.
            unknown[rtype] = unknown.get(rtype, 0) + 1

    return header, roster, tyres, frames, clean_end, unknown


def fmt_time(t):
    if t is None or t <= 0:
        return '--'
    return '%d:%06.3f' % (int(t // 60), t % 60)


def main():
    if len(sys.argv) < 2:
        raise SystemExit(__doc__)
    path = sys.argv[1]
    want_frames = 0
    at_et = None
    if '--frames' in sys.argv:
        want_frames = int(sys.argv[sys.argv.index('--frames') + 1])
    if '--at' in sys.argv:
        at_et = float(sys.argv[sys.argv.index('--at') + 1])

    header, roster, tyres, frames, clean_end, unknown = read(path)

    print('=== %s' % path)
    print('  format v%d, written by recorder %s' % (header['version'], header['recorder']))
    print('  track       %s' % header['track'])
    print('  session     %s (id %d)' % (header['sessionName'], header['session']))
    print('  frames      %d' % len(frames))
    if frames:
        span = frames[-1]['et'] - frames[0]['et']
        rate = (len(frames) - 1) / span if span > 0 else 0.0
        print('  ET range    %.1f .. %.1f  (%.0f seconds, %.1f frames/sec)'
              % (frames[0]['et'], frames[-1]['et'], span, rate))
        print('  cars        %d in roster, %d in the last frame'
              % (len(roster), len(frames[-1]['cars'])))
        print('  leader laps %d' % frames[-1]['leaderLaps'])
    print('  tyre events %d' % len(tyres))
    print('  ended       %s' % ('cleanly' if clean_end
                                else 'WITHOUT an end record (game crashed or was killed?)'))
    for t, n in unknown.items():
        print('  note        %d record(s) of unknown type %d were skipped' % (n, t))

    if roster:
        print('\n--- roster ---')
        for cid, r in sorted(roster.items(), key=lambda kv: kv[1]['startPlace']):
            print('  %3d  id=%-4d %-24s %-28s %s'
                  % (r['startPlace'], cid, r['driver'], r['vehicle'], r['carClass']))

    if tyres:
        print('\n--- tyre changes ---')
        for t in tyres[:40]:
            name = roster.get(t['id'], {}).get('driver', '?')
            print('  ET %8.1f  %-20s front=%-14s rear=%s'
                  % (t['et'], name, t['front'], t['rear']))
        if len(tyres) > 40:
            print('  ... and %d more' % (len(tyres) - 40))

    show = []
    if at_et is not None and frames:
        nearest = min(range(len(frames)), key=lambda i: abs(frames[i]['et'] - at_et))
        show = [frames[nearest]]
    elif want_frames:
        show = frames[:want_frames]

    for fr in show:
        print('\n--- frame ET %.2f  (phase %d, leader on lap %d) ---'
              % (fr['et'], fr['gamePhase'], fr['leaderLaps']))
        print('   P  driver                    lap   gap        best      last     pits')
        for c in sorted(fr['cars'], key=lambda x: x['place']):
            name = roster.get(c['id'], {}).get('driver', '?')
            if c['lapsBehindNext'] > 0:
                gap = '+%dL' % c['lapsBehindNext']
            elif c['place'] == 1:
                gap = '--'
            else:
                gap = '+%.3f' % c['behindNext']
            print('  %2d  %-24s %3d  %-9s  %-8s  %-8s  %d%s'
                  % (c['place'], name, c['laps'], gap,
                     fmt_time(c['bestLap']), fmt_time(c['lastLap']),
                     c['pits'], '  IN PITS' if c['inPits'] else ''))


if __name__ == '__main__':
    main()
