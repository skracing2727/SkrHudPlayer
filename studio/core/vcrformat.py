"""Lossless reader/writer for rFactor 2 .Vcr replays (and in-progress .tmp files).

Layout (all little-endian), measured on several replays 2026-11-30:

  .Vcr  = gzip( banner + IRSR header + roster + trailer + stream )   (Compress Replay >= 1)
  .tmp  = banner + stream                                             (rF2's live file, never compressed)

  banner   "//[[gMb1.002f (c)2016    ]] [[        !   ]]\\n"  (.tmp: spaces instead of '!')
  header   b"IRSR", f32 version (1.1), u32 len + mod name, u32 0, u32 len + embedded .rfm text,
           u32 len + .SCN, u32 len + .AIW, track folder / version / hash / install path,
           session block, then one record per car, each ending in the marker AE C5 9D F4.
  trailer  (last 16 bytes before the stream)
           u32 tick count EXCLUDING tick 0
           u32 event count EXCLUDING tick 0's events
           f32 start time (0.0 in rF2's own replays)
           f32 time of the last tick
  stream   ticks to EOF, no index:  f32 time, u16 n, then n events of
           u8 id (slot, 255 = session), u8 len lo, u8 (type hi << 1 | len bit 8), u8 type, u8 subtick, payload[len]
           Tick 0 is the initial snapshot (one state event per car plus session state).

  gzip     rF2 writes a bare 10-byte gzip header: 1F 8B 08 00 00000000 00 0B
           (no file name, mtime 0). Write it exactly like that -- see gzip_like_rf2.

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
CAR_END = b'\xae\xc5\x9d\xf4'
RF2_GZIP_HEADER = b'\x1f\x8b\x08\x00\x00\x00\x00\x00\x00\x0b'


def raw_bytes(path):
    d = open(path, 'rb').read()
    return gzip.decompress(d) if d[:2] == b'\x1f\x8b' else d


def ticks(d, start):
    """Yield (offset, end, time, n_events) for every tick from `start` to EOF."""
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
    """Offset of tick 0: right after the last car record's marker + 16-byte trailer."""
    if d[45:49] != b'IRSR':
        return 45                       # a .tmp: banner, then the stream
    last = d.rfind(CAR_END, 0, min(len(d), 1 << 20))
    cand = last + 4 + 16
    try:                                # check a few ticks parse cleanly
        for i, _ in zip(range(20), ticks(d, cand)):
            pass
        return cand
    except (ValueError, IndexError, struct.error):
        raise ValueError('stream start not found')


def parse_header(d):
    """Header fields, following rF2ReplayOffice's parser (decompiled 2026-11-30).
    Returns dict with roster entries carrying their byte offsets, and 'stream'."""
    o = d.index(b'\n') + 1 + 4                      # banner, 'IRSR'
    h = {'version': struct.unpack_from('<f', d, o)[0]}
    o += 4

    def s(n):
        nonlocal o
        ln = int.from_bytes(d[o:o + n], 'little')
        v = d[o + n:o + n + ln]
        o += n + ln
        return drivers.header_text(v)     # names: UTF-8, else the western alphabet
    h['modname'] = s(4)
    s(4)                                            # 0 / unknown
    h['rfm'] = s(4)
    h['scn'] = s(4)
    h['aiw'] = s(4)
    h['trackdir'], h['trackver'], h['trackuid'], h['trackpath'] = s(2), s(2), s(2), s(2)
    h['session_block'] = (o, d[o:o + 69])           # byte 1 = session info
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
        c['raw_at'] = o                             # 56 bytes, enter@48 exit@52
        c['enter'], c['exit'] = struct.unpack_from('<ff', d, o + 48)
        o += 56
        cars.append(c)
    h['cars'] = cars
    h['trailer_at'] = o
    h['ticks'], h['events'], h['start'], h['end'] = TRAILER.unpack_from(d, o)
    h['stream'] = o + 16
    return h


def split(path):
    d = raw_bytes(path)
    return d, stream_start(d)


def rebuild(header_prefix, stream):
    """header_prefix = everything before the trailer. stream = raw ticks."""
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
    rF2 crashed loading a replay written that way (2026-11-30)."""
    c = zlib.compressobj(level, zlib.DEFLATED, -15)
    body = c.compress(data) + c.flush()
    return (RF2_GZIP_HEADER + body +
            struct.pack('<II', zlib.crc32(data) & 0xffffffff, len(data) & 0xffffffff))


def write_vcr(path, data, level=6):
    with open(path, 'wb') as f:
        f.write(gzip_like_rf2(data, level))


if __name__ == '__main__':
    d, s = split(sys.argv[1])
    out = rebuild(d[:s - 16], d[s:])
    print('stream at', s, 'raw', len(d), 'identical' if out == d else 'DIFFERENT')
