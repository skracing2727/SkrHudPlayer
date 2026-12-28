"""A replay file with everyone's best lap at the same time (user 2026-12-17: "take best laps of anyone
person from the quali session, and overlap the runs to be a replay"; "i want a replay file").

HOW IT IS BUILT (on vcrsplit's writer, whose pieces are proven in rF2)
  * the original header (mod, track, roster) unchanged, with a new trailer;
  * tick 0 = a snapshot: for each chosen car the latest event of every kind as of PRE seconds before
    its lap, and the latest event of every kind of the session (cars not chosen are left out);
  * then the chosen cars' own position/motion records (class 0, types 7-16) from `pre` seconds before
    their lap (chosen in Studio) to `post` seconds after it (both chosen in Studio), shifted in time so that every lap starts at `pre`;
    records of the same new time share a tick;
  * not taken: timing, scoring and every other event (they carry times of their own).
UNTESTED IN rF2 until the user loads one.
"""
import os
import struct
import tempfile

import vcrformat as vf
import vcrsplit

PRE, POST = 3.0, 3.0
HDR = struct.Struct('<I')


def _kind(ev):
    h = HDR.unpack_from(ev, 0)[0]
    cls, typ, cid = h >> 29, (h >> 17) & 0x3F, h & 0xFF
    return cid, cls == 0 and 7 <= typ <= 16


def write(src, laps, out, log=print, pre=PRE, post=POST):
    """pre: seconds before the line each car starts (all cross it at the same moment, pre).
    laps: [(car slot, lap start, lap end)] in the replay's time. Writes out (.Vcr); returns its length in s."""
    want = {c: (a - pre, b + post, a) for c, a, b in laps}
    first = min(w[0] for w in want.values())
    snap, session, moves = {}, None, []
    state = {}
    with vcrsplit._open_raw(src) as f:
        prefix, h, left = vcrsplit._read_header(f)
        last = max(w[1] for w in want.values())
        for t, raw, evs in vcrsplit._ticks(f, left):
            if session is None and t >= first:
                session = [ev for k, ev in state.items() if k[0] not in want and k[0] == 255]
            for c, (a, b, s) in want.items():
                if c not in snap and t >= a:
                    snap[c] = [ev for k, ev in state.items() if k[0] == c]
            for k, ev in evs:
                state[k] = ev
                cid, move = _kind(ev)
                if move and cid in want:
                    a, b, s = want[cid]
                    if a <= t <= b:
                        moves.append((round(t - s + pre, 3), ev))
            if t > last:
                break
    head = (session or []) + [ev for c in want for ev in snap.get(c, [])]
    moves.sort(key=lambda x: x[0])
    tmp = vcrsplit._Piece(prefix, tempfile.gettempdir() if not os.path.dirname(out) else os.path.dirname(out), 0.0)
    tmp.add(0.0, vf.TICK.pack(0.0, len(head)) + b''.join(head), len(head))
    i = 0
    while i < len(moves):
        j = i
        while j < len(moves) and moves[j][0] == moves[i][0]:
            j += 1
        evs = [ev for _, ev in moves[i:j]]
        tmp.add(moves[i][0], vf.TICK.pack(moves[i][0], len(evs)) + b''.join(evs), len(evs))
        i = j
    tmp.close(out, 6)
    log('Best laps replay: %d cars, %d records, %.1f s -> %s' % (len(want), len(moves), tmp.end, out))
    return tmp.end
