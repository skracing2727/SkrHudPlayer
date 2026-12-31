"""Lossless reader/writer for rFactor 2 .Vcr replays.

Studio uses parse_header, TICK, TRAILER and RF2_GZIP_HEADER from here: vcrsplit (splitting), ghostvcr (the "best
laps" replay) and replayfiles (compressing). The other functions work on a whole replay in memory and are for trying
things by hand; nothing in Studio calls them. vcrdecode.parse_header reads the same header in another way: it looks
for the names instead of going from field to field.

Layout (all little-endian), measured on several replays 2026-11-30:

  .Vcr  = gzip( banner + IRSR header + roster + trailer + stream )   (Compress Replay >= 1; 0: the same, not packed)

  banner   "//[[gMb1.002f (c)2016    ]] [[        !   ]]\\n"
  header   b"IRSR", f32 version (1.1), u32 len + mod name, u32 0, u32 len + embedded .rfm text,
           u32 len + .SCN, u32 len + .AIW, track folder / version / hash / install path,
           session block (69 bytes; byte 1 & 15 = the session: 1-4 practice, 5-8 qualifying, 9 warm-up,
           10-13 race), i32 number of entries, then one entry per car, or per stint when drivers share a car.
           Each entry ends with two f32: when that driver got in and when he left. "Did not leave" is
           -1e32, the bytes AE C5 9D F4.
  trailer  (last 16 bytes before the stream)
           u32 tick count EXCLUDING tick 0
           u32 event count EXCLUDING tick 0's events
           f32 start time: the time of tick 0. Often 0.0, but not always (6226.5 in one practice replay;
           likely because the PC joined a session that was already running)
           f32 time of the last tick
           The two counts are not always right: in 5 of 133 replays rF2 wrote 6 to 163 ticks too few
           (30 Dec 2026, reason not found). Read to the end of the file, not up to the count.
  stream   ticks to EOF, no index:  f32 time, u16 n, then n events of
           u8 id (slot, 255 = session), u8 len lo, u8 (type hi << 1 | len bit 8), u8 type, u8 subtick, payload[len]
           The top bit of the third byte and the low 3 bits of the fourth are the session's number.
           Tick 0 is the initial snapshot (one state event per car plus session state).

  gzip     rF2 writes a bare 10-byte gzip header: 1F 8B 08 00 00000000 00 0B
           (no file name, mtime 0; all 174 replays looked at on 30 Dec 2026 begin like that). Write it
           exactly like that -- see gzip_like_rf2.

The stream is copied byte for byte; only the trailer is recomputed. That keeps
everything we do not understand yet (most payloads) exactly as rF2 wrote it.
"""
import gzip
import struct
import sys
import zlib

import drivers

TICK = struct.Struct('<fH')
TRAILER = struct.Struct('<IIff')       # ticks, events, start time, end time
CAR_END = b'\xae\xc5\x9d\xf4'          # not a real marker: f32 -1e32, the leaving time of a driver who did not leave
RF2_GZIP_HEADER = b'\x1f\x8b\x08\x00\x00\x00\x00\x00\x00\x0b'      # the last byte: made on Windows (NTFS)


def raw_bytes(path):
    """The whole replay, unpacked, in memory (a 24 h race: several GB)."""
    d = open(path, 'rb').read()
    return gzip.decompress(d) if d[:2] == b'\x1f\x8b' else d


def ticks(d, start):
    """Yield (offset, end, time, n_events) for every tick from `start` to EOF. A replay that stops in the
    middle of a tick gives ValueError or IndexError; fewer than 6 bytes left over are not noticed."""
    o, n_all = start, len(d)
    while o + 6 <= n_all:
        t, n = TICK.unpack_from(d, o)
        b = o
        o += 6
        for _ in range(n):
            o += 5 + (d[o + 1] | ((d[o + 2] & 1) << 8))
        if o > n_all:
            raise ValueError('truncated tick at %d' % b)
        yield b, o, t, n


def stream_start(d):
    """Offset of tick 0: right after the last car record's marker + 16-byte trailer.

    KNOWN PROBLEM: ValueError for a replay whose last entry has a real leaving time, because CAR_END is not
    there then (2 of 172 replays, 30 Dec 2026). parse_header(d)['stream'] is right for those too."""
    if d[45:49] != b'IRSR':
        return 45                       # no header
    last = d.rfind(CAR_END, 0, min(len(d), 1 << 20))
    cand = last + 4 + 16
    try:                                # check a few ticks parse cleanly
        # d may be only the beginning of the replay: long enough for 20 ticks
        for i, _ in zip(range(20), ticks(d, cand)):
            pass
        return cand
    except (ValueError, IndexError, struct.error):
        raise ValueError('stream start not found')


def parse_header(d):
    """Header fields, following rF2ReplayOffice's parser (decompiled 2026-11-30).
    Returns dict with roster entries carrying their byte offsets, and 'stream'.

    d: the unpacked replay, or as much of it as holds the header (73 KB for 332 stints of a 24 h race). When d
    is too short: struct.error or IndexError, or a 'stream' that lies past the end of d (vcrsplit._read_header
    then reads more and calls again).
    'rfm': the text of the rules file, with the lines "Layout = ..." and "Mod Name = ...".
    'cars': one per stint, so a slot can come more than once. In it 'vehicle' is the car's class text, 'uid' the
    version of the car and 'vehver' its 64-digit id: the names were taken over from that parser and do not fit."""
    o = d.index(b'\n') + 1 + 4                      # banner, 'IRSR'
    h = {'version': struct.unpack_from('<f', d, o)[0]}
    o += 4

    def s(n):                                       # the next text: its length in n bytes, then the text
        nonlocal o
        ln = int.from_bytes(d[o:o + n], 'little')
        v = d[o + n:o + n + ln]
        o += n + ln
        return drivers.header_text(v)     # names: UTF-8, else latin-1
    h['modname'] = s(4)
    s(4)                                            # 0 / unknown
    h['rfm'] = s(4)
    h['scn'] = s(4)
    h['aiw'] = s(4)
    h['trackdir'], h['trackver'], h['trackuid'], h['trackpath'] = s(2), s(2), s(2), s(2)
    h['session_block'] = (o, d[o:o + 69])           # byte 1 = session info (& 15: the session's number); the rest is not known
    o += 69
    n = struct.unpack_from('<i', d, o)[0]
    o += 4
    cars = []
    for _ in range(n):
        c = {'id': d[o]}
        o += 1
        c['name'], c['coname'] = s(1), s(1)
        c['vehicle'], c['uid'], c['vehver'] = s(2), s(2), s(2)
        c['veh'] = d[o:o + 32].split(b'\0')[0].decode('latin-1')
        o += 32
        # 56 bytes, enter@48 exit@52. They begin with a file name (.dds or .mas, the car's paint) or a zero; what
        # follows the zero is, at least in part, left-over memory of rF2 and not data.
        c['raw_at'] = o
        c['enter'], c['exit'] = struct.unpack_from('<ff', d, o + 48)
        o += 56
        cars.append(c)
    h['cars'] = cars
    h['trailer_at'] = o
    h['ticks'], h['events'], h['start'], h['end'] = TRAILER.unpack_from(d, o)
    h['stream'] = o + 16
    return h


def split(path):
    """(the whole replay unpacked, where its stream starts). Not the splitter of replays: that is vcrsplit."""
    d = raw_bytes(path)
    return d, stream_start(d)


def rebuild(header_prefix, stream):
    """header_prefix = everything before the trailer. stream = raw ticks.
    What it is for: the check at the end of this file and three tests; Studio does not call it.
    KNOWN PROBLEM: the start time is always written as 0, and the counts and the end time are made new. So a replay that
    began later, or one in which rF2's own counts are too low (5 of 133), does not come out the same. Whether rF2's wrong
    counts should be kept is not decided."""
    n_t = n_e = 0
    last = 0.0
    for i, (b, e, t, n) in enumerate(ticks(stream, 0)):
        if i:
            n_t += 1
            n_e += n
        last = t
    return header_prefix + TRAILER.pack(n_t, n_e, 0, last) + stream


def gzip_like_rf2(data, level=6):
    """gzip with exactly rF2's 10-byte header: no file name, mtime 0, OS 0x0b.
    Python's gzip module stores the file name (FLG.FNAME) and a timestamp;
    rF2 crashed loading a replay written that way (2026-11-30). Whether the header was the cause
    was never found out: another program's replays have a file name in it and do play. Every file
    written with rF2's own header that was tried in rF2 did load, so keep it."""
    c = zlib.compressobj(level, zlib.DEFLATED, -15)
    body = c.compress(data) + c.flush()
    return (RF2_GZIP_HEADER + body +
            struct.pack('<II', zlib.crc32(data) & 0xffffffff, len(data) & 0xffffffff))


def write_vcr(path, data, level=6):
    """data: the whole unpacked replay. level: 1 fast to 9 small, as in zlib."""
    with open(path, 'wb') as f:
        f.write(gzip_like_rf2(data, level))


if __name__ == '__main__':          # vcrformat.py REPLAY: does it come out the same after taking it apart and putting it together?
    d, s = split(sys.argv[1])
    out = rebuild(d[:s - 16], d[s:])
    print('stream at', s, 'raw', len(d), 'identical' if out == d else 'DIFFERENT')
