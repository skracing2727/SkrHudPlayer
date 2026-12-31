"""A replay file with chosen laps, one of each car, driven at the same time. First made for everyone's best lap.

Made for videos of qualifying. rF2 loads and plays it (the owner, 2026-12-17: the cars overlap like
ghosts). Called by the tab, in a thread of its own. The new file has no line crossings of these laps: the
caller keeps them with hotlaps.made_note(), or nobody can find them in it again.

HOW IT IS BUILT (on vcrsplit's writer, whose pieces are proven in rF2)
  * the original header (mod, track, roster) unchanged, with a new trailer;
  * tick 0 = a snapshot: for each chosen car the latest event of every kind as of `pre` seconds before
    its lap, and the latest event of every kind of the session (cars not chosen are left out);
  * then the chosen cars' own position/motion records (class 0, types 7-16) from `pre` seconds before
    their lap to `post` seconds after it (both chosen in Studio), shifted in time so that every lap starts at `pre`;
    records of the same new time share a tick;
  * not taken: timing, scoring and every other event (they carry times of their own). What rF2's own
    timing screen shows in such a replay means nothing.
"""
import os
import struct
import tempfile

import vcrformat as vf
import vcrsplit

PRE, POST = 3.0, 3.0            # s; only when the caller gives none (the tab gives its own: 3 and 10 to begin with)
HDR = struct.Struct('<I')      # as in vcrsplit


def _kind(ev):
    """(car slot, is it the car's place and motion record) of one event."""
    h = HDR.unpack_from(ev, 0)[0]
    cls, typ, cid = h >> 29, (h >> 17) & 0x3F, h & 0xFF
    return cid, cls == 0 and 7 <= typ <= 16


class Stopped(Exception):
    """stop() said so: nothing was written."""


def write(src, laps, out, log=print, pre=PRE, post=POST, stop=lambda: False):
    """pre: seconds before the line each car starts (all cross it at the same moment, pre).
    laps: [(car slot, lap start, lap end)] in the replay's time, one for each car (a car can only be in one place):
    ValueError when there are two of one. Writes out (.Vcr); returns its length in s.
    src is read from its start to the end of the last of these laps. After an error nothing of the new file is left.
    stop(): asked often; True ends it with Stopped, as an error does.
    A car whose records stop before `post` is over stands still where they stop."""
    twice = sorted({c for i, (c, _, _) in enumerate(laps) if c in [x[0] for x in laps[:i]]})
    if twice or not laps:
        raise ValueError('two laps of one car cannot be driven together (car %s)' % ', '.join(map(str, twice)) if twice else 'no lap was chosen')
    # want: slot -> (from, to, lap start); state: the newest event of every kind, as in vcrsplit.split_vcr;
    # snap: slot -> its part of the snapshot; session: the session's part; moves: [(new time, event)]
    def go_on(*_):
        if stop():
            raise Stopped('stopped')
    want = {c: (a - pre, b + post, a) for c, a, b in laps}
    first = min(w[0] for w in want.values())
    snap, session, moves = {}, None, []
    state = {}
    with vcrsplit._open_raw(src) as f:
        prefix, h, left = vcrsplit._read_header(f)
        last = max(w[1] for w in want.values())
        for t, raw, evs in vcrsplit._ticks(f, left):
            go_on()
            # before the events of this moment are taken in: a snapshot is what was known until now
            if session is None and t >= first and state:
                session = [ev for k, ev in state.items() if k[0] not in want and k[0] == 255]
            for c, (a, b, s) in want.items():
                if c not in snap and t >= a and state:      # a lap that begins with the replay: its first moment is taken in before
                    snap[c] = [ev for k, ev in state.items() if k[0] == c]
            for k, ev in evs:
                state[k] = ev
                cid, move = _kind(ev)
                if move and cid in want:
                    a, b, s = want[cid]
                    if a <= t <= b:
                        moves.append((round(t - s + pre, 3), ev))       # to 1 ms, so that cars can share a tick
            if t > last:
                break
    head = (session or []) + [ev for c in want for ev in snap.get(c, [])]
    moves.sort(key=lambda x: x[0])          # only by time: records of one time keep the order of the replay
    tmp = vcrsplit._Piece(prefix, tempfile.gettempdir() if not os.path.dirname(out) else os.path.dirname(out), 0.0)
    try:
        _fill(tmp, head, moves, go_on)
        tmp.close(out, 6, go_on)            # better packed than the pieces of a split (3): the file is small
    except BaseException:                   # disk full, a folder that is gone: nothing of it stays in rF2's folder
        tmp.f.close()                       # Windows does not delete an open file
        for p in (tmp.f.name, out + '.part'):
            if os.path.exists(p):
                os.remove(p)
        raise
    log('Laps driven together: %d cars, %d records, %.1f s -> %s' % (len(want), len(moves), tmp.end, out))
    return tmp.end


def _fill(tmp, head, moves, go_on):
    """The snapshot, then one tick for all records of the same new time."""
    tmp.add(0.0, vf.TICK.pack(0.0, len(head)) + b''.join(head), len(head))
    i = 0
    while i < len(moves):
        go_on()
        j = i
        while j < len(moves) and moves[j][0] == moves[i][0]:
            j += 1
        evs = [ev for _, ev in moves[i:j]]
        tmp.add(moves[i][0], vf.TICK.pack(moves[i][0], len(evs)) + b''.join(evs), len(evs))
        i = j
