"""Copied from rF2SkrPlayer (2026-12-13).
Split an rF2 replay (.Vcr) -- and its rF2SkrRecorder timing file (.skrrec),
when there is one -- into standalone pieces that each stay under a size limit.

Proven in rF2 on 2026-11-30 (Lausitzring R1 1, 14 cars, 66 min, 3 pieces):
every piece loads and plays on its own, pieces after the first start mid-race.

HOW A PIECE IS BUILT
  * the original header (mod, track, roster) unchanged, with its own trailer
    (tick count, event count, start time, end time);
  * pieces after the first open with a SNAPSHOT tick: the latest event of
    every kind for every car and the session, as of the cut, so every car is
    placed and the running order known from the first frame;
  * then every tick from the cut on, byte for byte. Original race times are
    kept ("keep" mode) -- that is the variant that was tested.
  * gzip-compressed with rF2's own bare 10-byte gzip header.

The limit is on the UNCOMPRESSED size, because that is what rF2 handles
(the crash came past 2 GiB of it).

THE .skrrec PIECES
  A recording is found by the name of its replay (recinfo.recording; it also
  checks the track and the moment the session ends), so piece N gets
  "<name> part N.skrrec" next to the original recording. Each holds
  the original header (start time and length restamped), the full roster,
  every record of a change up to the piece's end, the frames inside the piece's time
  span, and an end record.

Replays are streamed: several GB are never held in memory. Recordings
(.skrrec) are read whole. Originals are only read, never changed.
Files of the newer recorder (.skr2) are not split: skr2.match finds the big
one again for each piece.

WORDS IN THIS FILE
  tick     one moment of the replay: f32 time, u16 number of events, the events
  t, et    seconds on the session's clock, as the replay and the recording store it
  cid, ev  car slot (255 = the session itself); one event with its 5-byte header
  b2, b3   bytes 2 and 3 of that header with the bits that differ from replay to
           replay made equal, as in vcrdecode ((byte 3 & 0xF8) | 5, byte 2 & 0x7F)
  raw      bytes as they are when unpacked

USED BY split_dialog (split_all, count_laps: each in a thread of its own),
replays_tab (update_rate, in its reading thread), and for opening a replay and
reading its header (_open_raw, _read_header, _ticks) by replayfiles, recinfo,
skr2 and ghostvcr. It also runs alone, see the end of the file.
"""
import gzip
import os
import struct
import sys
import tempfile
import zlib

import drivers
import vcrformat as vf

HDR = struct.Struct('<I')      # an event's first 4 bytes: car 8 bits, length 9, type 6, (6 not used here), class 3
CHUNK = 64 << 20               # bytes read at a time
# Unpacked MB (2^20) in one piece. rF2 crashed when its replay passed 2048 (2 GiB); 1900 leaves room.
# The largest piece seen to play in rF2 was 1709 MB (12 h, 34 cars, December 2026).
DEFAULT_LIMIT_MB = 1900


# ------------------------------------------------------------------ .Vcr

def _open_raw(path):
    """The replay as a file of unpacked bytes. rF2 packs with gzip (1F 8B), or not at all when
    its setting "Compress Replay" is 0."""
    with open(path, 'rb') as f:
        gz = f.read(2) == b'\x1f\x8b'
    return gzip.open(path, 'rb') if gz else open(path, 'rb')


def _read_header(f):
    """Read until the stream start; return (header prefix w/o trailer, parsed, leftover).
    prefix: the bytes before the 16-byte trailer, to begin a new file with. parsed: the dict of
    vcrformat.parse_header. leftover: bytes of the stream already read, for _ticks.
    ValueError when there is no replay header in the first 64 MB."""
    buf = b''
    while True:
        more = f.read(1 << 20)
        buf += more
        try:
            h = vf.parse_header(buf)
            if h['stream'] <= len(buf):
                return buf[:h['trailer_at']], h, buf[h['stream']:]
        except (struct.error, IndexError, ValueError):
            pass                                    # the header goes on after what is read so far
        if not more or len(buf) > 64 << 20:
            raise ValueError('could not read the replay header')


def _ticks(f, leftover):
    """Yield (time, raw tick bytes, [(key, event bytes)]) streaming from f.
    key says what kind of event it is, so that the newest of each kind can be kept for a snapshot:
    (car, class, type), but (car, 'car') for the car's place and motion: class 0 has the gear in its
    type (7 to 16), and one per car is wanted, not one per gear.
    A file that stops in the middle of a tick is an error here (ValueError; EOFError from gzip):
    a piece must be whole. Studio's own reader (raceread) shows such a file as far as it goes."""
    buf, o = leftover, 0
    eof = False
    while True:
        # make sure a whole tick is in the buffer
        need = None
        while True:
            if len(buf) - o >= 6:
                t, n = vf.TICK.unpack_from(buf, o)
                p = o + 6
                ok = True
                for _ in range(n):                  # only the lengths: is the tick whole?
                    if p + 5 > len(buf):
                        ok = False
                        break
                    p += 5 + (buf[p + 1] | ((buf[p + 2] & 1) << 8))
                if ok and p <= len(buf):
                    need = p
                    break
            if eof:
                if len(buf) - o:
                    raise ValueError('replay ends in the middle of a tick')
                return
            more = f.read(CHUNK)
            if not more:
                eof = True
            buf = buf[o:] + more
            o = 0
        evs = []                                    # now the events themselves
        p = o + 6
        for _ in range(n):
            q = p + 5 + (buf[p + 1] | ((buf[p + 2] & 1) << 8))
            h = HDR.unpack_from(buf, p)[0]
            cls, typ, cid = h >> 29, (h >> 17) & 0x3F, h & 0xFF
            key = (cid, 'car') if cls == 0 and 7 <= typ <= 16 else (cid, cls, typ)
            evs.append((key, buf[p:q]))
            p = q
        yield t, buf[o:need], evs
        o = need


class _Piece:
    """An uncompressed piece written to a temp file; trailer patched at the end.
    A temp file because the trailer stands before the stream but its counts are known only
    after it, and packed bytes cannot be changed afterwards. Also used by ghostvcr.
    The temp file (tmp*.raw) is removed by close(). After an error it stays: the caller
    removes its folder (split_dialog.work)."""

    def __init__(self, prefix, tmpdir, start):
        self.f = tempfile.NamedTemporaryFile(dir=tmpdir, delete=False, suffix='.raw')
        self.prefix_len = len(prefix)
        self.f.write(prefix)
        self.f.write(b'\0' * 16)                    # trailer, patched later
        self.size = len(prefix) + 16
        self.ticks = self.events = 0
        self.start = start                          # goes into the trailer; rF2 shows end - start as the length
        self.end = start

    def add(self, t, raw, n):
        """One tick: its time, its bytes, how many events are in it."""
        self.f.write(raw)
        self.size += len(raw)
        if self.ticks or self.events:               # rF2 counts exclude tick 0
            pass                                    # does nothing: close() takes tick 0 off
        self.ticks += 1
        self.events += n
        self.end = t
        self._first_n = getattr(self, '_first_n', n)        # events of tick 0

    def close(self, out_path, level, progress=None):
        """Write the counts, pack into out_path (first as out_path + '.part') and remove the temp
        file. level: of zlib. progress(0..1). Returns the unpacked size. Several run at once, each
        in its own thread (split_vcr)."""
        f = self.f
        f.seek(self.prefix_len)
        f.write(vf.TRAILER.pack(self.ticks - 1, self.events - self._first_n,
                                self.start, self.end))
        f.flush()
        f.seek(0)
        # gzip by hand (raw deflate, then CRC and size): the gzip module would write another header, see vcrformat
        crc, total = 0, 0
        c = zlib.compressobj(level, zlib.DEFLATED, -15)
        with open(out_path + '.part', 'wb') as out:
            out.write(vf.RF2_GZIP_HEADER)
            while True:
                b = f.read(CHUNK)
                if not b:
                    break
                crc = zlib.crc32(b, crc)
                total += len(b)
                out.write(c.compress(b))
                if progress:
                    progress(total / max(1, self.size))
            out.write(c.flush())
            out.write(struct.pack('<II', crc & 0xffffffff, total & 0xffffffff))
        f.close()
        os.remove(f.name)
        os.replace(out_path + '.part', out_path)
        return total


def update_rate(src, secs=120):
    """Replay fidelity: how many position updates a car gets per second (the
    median car, over the first couple of minutes with cars on track). rF2
    shares its recording budget, so more cars means fewer updates each.
    None when it cannot be told (less than 5 s with cars).
    Measured on one race (28 December 2026): the car of the PC that saved the replay has about
    100 a second, the others about 44. The median hides that: with three cars or more it is
    the number of the others."""
    import collections
    n, t0, t = collections.Counter(), None, None
    with _open_raw(src) as f:
        _, _, left = _read_header(f)
        for t, raw, evs in _ticks(f, left):
            cars = {k[0] for k, _ in evs if k[1] == 'car'}
            if cars and t0 is None:
                t0 = t
            for c in cars:                          # ticks in which the car has a place
                n[c] += 1
            if t0 is not None and t - t0 >= secs:
                break
    if t0 is None or t - t0 < 5:
        return None
    rs = sorted(v / (t - t0) for v in n.values())
    return rs[len(rs) // 2]


def count_laps(src, stop=None, progress=None):
    """Laps the leader completed, read the same way split_vcr counts them.
    stop(): return True to give up (returns None). progress(t): seconds on the session's clock.
    "Leader" = the car with the most laps counted.
    One lap too few: the lap byte says how many laps were done BEFORE this crossing, so the
    crossing that ends lap 1 has 0, the same as a crossing from the grid, and only later changes
    are counted. Seen on 5 races on 30 December 2026."""
    laps, last_b = {}, {}
    with _open_raw(src) as f:
        _, _, left = _read_header(f)
        for n, (t, raw, evs) in enumerate(_ticks(f, left)):
            if stop and n % 2000 == 0 and stop():
                return None
            if progress and n % 2000 == 0:
                progress(t)
            for _, ev in evs:
                # a line crossing (class 3 type 6, 16 or 19 bytes): ev[13] = the lap byte, top 2 bits of ev[14] = which line, 0 = the finish line
                b2, b3 = ev[2] & 0x7F, (ev[3] & 0xF8) | 5
                ln = ev[1] | ((ev[2] & 1) << 8)
                if b3 == 0x7d and b2 == 0x0c and ln in (16, 19) and ev[0] != 255 and ev[14] >> 6 == 0:
                    cid, lb = ev[0], ev[13]
                    if last_b.get(cid) != lb:
                        if cid in last_b:
                            laps[cid] = laps.get(cid, 0) + 1
                        last_b[cid] = lb
    return max(laps.values(), default=0)


def split_vcr(src, out_paths, limit_mb=DEFAULT_LIMIT_MB, level=3, log=print, tmpdir=None, every_s=None,
              every_laps=None, progress=None):
    """Split src. out_paths(i) -> output path for piece i (1-based).
    every_s: also start a new piece every so many seconds of race time
    (rF2SkrPlayer, 2026-12-03); the size limit still applies.
    every_laps: or every so many laps of the leader, cut as the leader
    crosses the line (laps counted per car from the lap-line crossings, as
    vcrdecode reads them; the lap byte there wraps at 256). In a replay with
    the start of the race the first piece is one lap longer (see count_laps).
    tmpdir: where the unpacked pieces wait, up to the unpacked size of the
    whole replay; default: beside the pieces.
    progress(0..1) is called every 5000 ticks and while the last pieces are
    packed. An exception raised in it ends the split: that is how split_dialog
    stops one. The packing threads then still finish their piece.
    Returns a list of (path, start time, end time, raw bytes).
    After an error the pieces that were written stay: the caller removes them.
    A start time of 0.0 is given to the first piece, also when the replay
    begins later (a piece that is split again): its length is then wrong."""
    limit = int(limit_mb * 1024 * 1024)
    tmpdir = tmpdir or os.path.dirname(out_paths(1))
    done = []
    # Speed (2026-12-03): each finished piece is compressed in its own thread
    # while the reading goes on (zlib lets go of the GIL), at level 3 --
    # about twice as fast as 6 for ~3% more disk. progress(0..1): reading
    # counts 40%, compressing 60%.
    import threading
    workers, comp, read_b, errs = [], {}, [0], []

    # comp: piece number -> bytes of it packed so far; read_b: bytes read so far (a list, so the threads share it)
    def report(t):
        if progress:
            rf = min(1.0, max(0.0, (t - h['start']) / max(1e-6, h['end'] - h['start'])))
            cf = sum(comp.values()) / max(1, read_b[0])
            progress(0.4 * rf + 0.6 * rf * min(1.0, cf))

    def close_bg(pc, path, i):
        # The name run matters: the thread is called "Thread-n (run)" after it, and
        # split_dialog.undo finds these threads by that name to wait for them.
        def run():
            try:
                pc.close(path, level, progress=lambda fr: comp.__setitem__(i, fr * pc.size))
            except Exception as e:           # disk full, file locked: raised below, after all pieces are done
                errs.append(e)
                comp[i] = pc.size
                return
            comp[i] = pc.size
            log('Piece %d written.' % i)
        th = threading.Thread(target=run, daemon=True)
        th.start()
        workers.append(th)
    with _open_raw(src) as f:
        prefix, h, left = _read_header(f)
        if len(prefix) + 16 + (1 << 20) > limit:
            raise ValueError('limit is smaller than the replay header')
        state = {}                                  # the newest event of every kind (key of _ticks): the snapshot
        piece = None
        idx = 0
        laps, last_b = {}, {}                       # car -> laps counted, last lap byte
        lead = 0
        for nt, (t, raw, evs) in enumerate(_ticks(f, left)):
            read_b[0] += len(raw)
            if nt % 5000 == 0:
                report(t)
            # Laps first: when the leader's crossing is in this tick, this tick begins the new piece.
            if every_laps:                          # the same test as in count_laps
                for _, ev in evs:
                    b2, b3 = ev[2] & 0x7F, (ev[3] & 0xF8) | 5
                    ln = ev[1] | ((ev[2] & 1) << 8)
                    if b3 == 0x7d and b2 == 0x0c and ln in (16, 19) and ev[0] != 255 and ev[14] >> 6 == 0:
                        cid, lb = ev[0], ev[13]
                        if last_b.get(cid) != lb:
                            if cid in last_b:
                                laps[cid] = laps.get(cid, 0) + 1
                            last_b[cid] = lb
                lead = max(laps.values(), default=0)
            # A cut is always between two ticks, before the one just read.
            if piece is not None and (piece.size + len(raw) > limit or (
                    every_s and t - piece.first_t >= every_s) or (
                    every_laps and lead - piece.first_lap >= every_laps)):
                idx += 1
                path = out_paths(idx)
                log('Compressing piece %d (%.0f MB uncompressed)...' % (idx, piece.size / 2**20))
                close_bg(piece, path, idx)
                done.append((path, piece.start, piece.end, piece.size))
                piece = None
            if piece is None:
                piece = _Piece(prefix, tmpdir, t if idx else 0.0)
                piece.first_t = t
                piece.first_lap = lead
                if idx:                               # snapshot tick
                    snap = list(state.values())
                    piece.add(t, struct.pack('<fH', t, len(snap)) + b''.join(snap), len(snap))
                    log('Piece %d starts at %s with a %d-event snapshot' % (idx + 1, clock(t), len(snap)))
            for k, ev in evs:                         # after the cut: a snapshot holds what was before this tick
                state[k] = ev
            piece.add(t, raw, len(evs))
        idx += 1                                    # the last piece
        path = out_paths(idx)
        log('Compressing piece %d (%.0f MB uncompressed)...' % (idx, piece.size / 2**20))
        close_bg(piece, path, idx)
        done.append((path, piece.start, piece.end, piece.size))
        end_t = t
    # all is read; wait for the packing, and go on telling how far it is (and asking whether to stop)
    while any(w.is_alive() for w in workers):
        for w in workers:
            w.join(0.5)
        report(end_t)
    if errs:                                    # a piece was not written: no "Done", the caller removes this try
        raise OSError('piece could not be written: %s' % errs[0])
    if progress:
        progress(1.0)
    return done


# ------------------------------------------------------------------ .skrrec

SKR_MAGIC = b'SKRREC\x00\x00'
SKR_REC = struct.Struct('<II')                  # before each record: its type, its length
REC_ROSTER, REC_FRAME, REC_END = 1, 2, 4
REC_CHANGE = (3, 5, 6)      # written at a change, its time first (RecordFormat.h): 5 = damage, 6 = start lights; the old player's split left those two out
# header field offsets (see rF2SkrPlayer/skrrec.py HDR '<8sII64s64siidq16sIf56x')
OFF_HEADER_BYTES, OFF_START_ET, OFF_START_UNIX, OFF_FRAMES, OFF_DURATION = 12, 152, 160, 184, 188


def _read_skrrec(src):
    """(header bytes, [(type, time or None, the whole record with its 8-byte head)])."""
    with open(src, 'rb') as f:
        data = f.read()
    if data[:8] != SKR_MAGIC:
        raise ValueError('not a .skrrec file: %s' % src)
    hb = struct.unpack_from('<I', data, OFF_HEADER_BYTES)[0]
    recs = []
    pos = hb
    while pos + 8 <= len(data):
        typ, n = SKR_REC.unpack_from(data, pos)
        if pos + 8 + n > len(data):
            break                                   # cut short by a crash
        body = data[pos + 8:pos + 8 + n]
        et = None
        if typ in (REC_FRAME,) + REC_CHANGE and n >= 8:
            et = struct.unpack_from('<d', body, 0)[0]
        recs.append((typ, et, data[pos:pos + 8 + n]))
        pos += 8 + n
    return data[:hb], recs


def skrrec_info(path):
    """(track, session name, start ET, duration) from the header -- cheap."""
    with open(path, 'rb') as f:
        h = f.read(248)
    if len(h) < 248 or h[:8] != SKR_MAGIC:
        return None
    txt = lambda b: drivers.header_text(b.split(b'\0', 1)[0])      # as the replay's header: UTF-8, else the western alphabet
    return (txt(h[16:80]), txt(h[80:144]),
            struct.unpack_from('<d', h, OFF_START_ET)[0],
            struct.unpack_from('<f', h, OFF_DURATION)[0])


def split_skrrec(srcs, spans, out_paths, log=print):
    """srcs: one or more recordings of the same session (the recorder can
    leave a race in two files -- 2026-11-29 Lausitz R1 1 was 0-3852 s in a
    timestamped file and 3852-3985 s under the replay's name). They are merged
    by time. spans: [(start ET, end ET)] of the replay pieces.
    Every piece has all changes from the beginning to its end, not only its own:
    the state of a car at the cut is the sum of the changes before it.
    out_paths(i) -> output path, 1-based. Returns the paths written."""
    if isinstance(srcs, str):
        srcs = [srcs]
    loaded = [_read_skrrec(s) for s in srcs]
    # header from the recording with the most frames
    header, _ = max(loaded, key=lambda x: sum(1 for t, _, _ in x[1] if t == REC_FRAME))
    header = bytearray(header)
    start_et0 = struct.unpack_from('<d', header, OFF_START_ET)[0]
    start_unix0 = struct.unpack_from('<q', header, OFF_START_UNIX)[0]
    recs, seen_roster, seen_et, seen_change = [], {}, set(), set()
    for _, rs in loaded:
        for typ, et, raw in rs:
            if typ == REC_ROSTER:
                seen_roster[struct.unpack_from('<i', raw, 8)[0]] = raw
            elif typ == REC_FRAME:                  # a frame that is in two recordings: once
                k = round(et, 4)                    # 0.1 ms
                if k not in seen_et:
                    seen_et.add(k)
                    recs.append((typ, et, raw))
            elif typ in REC_CHANGE and raw not in seen_change:
                seen_change.add(raw)
                recs.append((typ, et, raw))
    recs.sort(key=lambda r: r[1])
    roster = list(seen_roster.values())
    end_rec = SKR_REC.pack(REC_END, 0)
    out = []
    for i, (a, b) in enumerate(spans):
        last = i == len(spans) - 1                  # the last piece also takes what the recorder wrote after the replay's end
        # a frame between two pieces (after the last tick of one, before the first tick of the next: 0.01 s) is in neither
        frames = [(et, r) for t, et, r in recs if t == REC_FRAME
                  and et >= (a if i else -1e18) and (et <= b or last)]
        changes = [r for t, et, r in recs if t in REC_CHANGE and (et <= b or last)]
        h = bytearray(header)
        if frames:
            f0, f1 = frames[0][0], frames[-1][0]
            struct.pack_into('<d', h, OFF_START_ET, f0)
            struct.pack_into('<q', h, OFF_START_UNIX, start_unix0 + int(round(f0 - start_et0)))
            struct.pack_into('<I', h, OFF_FRAMES, len(frames))
            struct.pack_into('<f', h, OFF_DURATION, f1 - f0)
        path = out_paths(i + 1)
        with open(path + '.part', 'wb') as w:
            w.write(h)
            for r in roster:
                w.write(r)
            for r in changes:
                w.write(r)
            for _, r in frames:
                w.write(r)
            w.write(end_rec)
        os.replace(path + '.part', path)
        log('Timing piece %d: %d frames' % (i + 1, len(frames)))
        out.append(path)
    return out


# ------------------------------------------------------------------ helpers

def clock(s):
    s = int(s)
    return '%d:%02d:%02d' % (s // 3600, s // 60 % 60, s % 60)


def piece_name(base, i):
    """Other code looks for this name: skr2.match (" part 2" = a piece), replayfiles.recordings_to_split, split_dialog.pieces."""
    return '%s part %d' % (base, i)


def split_all(vcr, skrrec=None, limit_mb=DEFAULT_LIMIT_MB, vcr_out=None, rec_out=None, log=print, every_s=None,
              every_laps=None, progress=None, tmpdir=None):
    """Split a replay and, if given, its recording (a path or a list of paths). Refuses to overwrite:
    FileExistsError before anything is written, when one of the names up to part 999 is taken.
    vcr_out, rec_out: folders, default beside the original. The rest: see split_vcr, whose list it returns."""
    base = os.path.splitext(os.path.basename(vcr))[0]
    vcr_out = vcr_out or os.path.dirname(vcr)
    if isinstance(skrrec, str):
        skrrec = [skrrec]
    rec_out = rec_out or (os.path.dirname(skrrec[0]) if skrrec else None)
    vpath = lambda i: os.path.join(vcr_out, piece_name(base, i) + '.Vcr')
    rpath = lambda i: os.path.join(rec_out, piece_name(base, i) + '.skrrec')
    for i in range(1, 1000):     # time splits can make many pieces
        for p in [vpath(i)] + ([rpath(i)] if skrrec else []):
            if os.path.exists(p):
                raise FileExistsError('already exists, not overwriting: %s' % p)
    pieces = split_vcr(vcr, vpath, limit_mb, log=log, every_s=every_s, every_laps=every_laps,
                        progress=progress, tmpdir=tmpdir)
    if skrrec:
        split_skrrec(skrrec, [(a, b) for _, a, b, _ in pieces], rpath, log=log)
    return pieces


if __name__ == '__main__':
    import argparse
    ap = argparse.ArgumentParser(description='Split an rF2 replay (and its .skrrec) into pieces.')
    ap.add_argument('vcr')
    ap.add_argument('--skrrec', action='append', help='recording(s) of the same race; repeat to merge')
    ap.add_argument('--mb', type=float, default=DEFAULT_LIMIT_MB, help='max uncompressed MB per piece')
    ap.add_argument('--out', help='folder for the .Vcr pieces (default: next to the original)')
    ap.add_argument('--recout', help='folder for the .skrrec pieces (default: next to the original)')
    a = ap.parse_args()
    for p, s, e, n in split_all(a.vcr, a.skrrec, a.mb, a.out, a.recout):
        print('%s  %s - %s  %.0f MB raw' % (os.path.basename(p), clock(s), clock(e), n / 2**20))
