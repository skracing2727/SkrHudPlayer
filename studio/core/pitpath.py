"""The pit lane's line from the cars' own positions in the replay.

Raw data: each car's positions while rF2's records have it in the pit lane
(pitstops.lane), and at both ends on to where it is within ON m of the middle of
the track (REACH s at most), for the roads in and out. One whole visit is the guide; at every STEP m of it the line is the
middle (median) of all visits there, so one car turning into its box does not
bend it once a few have stopped. None when nobody came through.

Why, next to the pit lane of the track's own file (trackaiw, branch 1): the overlay's map can
show either (Pit lane: from the track file, or from the cars' positions).
Used by overlaydata, once per race; the answer is kept in race['_pitpath'].
Positions are the replay's x and z in metres, times ET in s."""
import numpy as np

import pitstops

# STEP  m between two points of the line
# NEAR  m: a visit further than this from the guide at a point does not count there (it took another way)
# ON    m from the middle of the track: here the car is taken to be on the track itself
# REACH s before and after the time in the pit lane in which that is looked for
# How these were chosen: reason not found.
STEP, NEAR, ON, REACH = 5.0, 15.0, 5.0, 25.0


def _line(p):
    """A path with a point every STEP m, or None when it has under 5 points that move.
    p: rows of (x, z) in the order of time. Points less than 0.3 m from the one before are left out
    first: a car that stands in its box would put hundreds of points on one place."""
    p = p[np.r_[True, np.hypot(*np.diff(p, axis=0).T) > .3]]
    if len(p) < 5:
        return None
    s = np.r_[0, np.cumsum(np.hypot(*np.diff(p, axis=0).T))]
    n = max(2, int(s[-1] / STEP) + 1)
    at = np.linspace(0, s[-1], n)
    return np.stack([np.interp(at, s, p[:, k]) for k in (0, 1)], 1)


def trace(race, loop):
    """[[x, -z]], the way the map has its points, or None. loop: the
    map's points of the track, also (x, -z)."""
    if '_pitpath' in race:
        return race['_pitpath']
    # one line per visit; the map's points are turned back into the replay's (x, z) first
    got, loop = [], np.asarray(loop, float) * (1, -1)
    # far: the distance (m) of each point to the nearest map point
    far = lambda x, z: np.sqrt(((np.stack([x, z], 1)[:, None] - loop[None]) ** 2).sum(2).min(1))
    for c, visits in pitstops.lane(race).items():
        tr = race['raw']['track'].get(c)
        if tr is None or not len(tr):
            continue
        # tr: this car's positions, columns ET, x, z
        t, x, z = (np.asarray(tr.col(k), float) for k in (0, 1, 2))
        for a, b in visits:
            if b > t[-1] - 1 or b - a > 1800:           # never came out
                continue
            # o..i the way in, i..j in the pit lane, j..q the way out. It begins at the last point on the
            # track before the lane and ends at the first one on the track after it.
            o, i, j, q = np.searchsorted(t, (a - REACH, a, b, b + REACH))
            on = np.flatnonzero(far(x[o:i], z[o:i]) < ON)
            i = o + on[-1] if len(on) else i
            on = np.flatnonzero(far(x[j:q], z[j:q]) < ON)
            j = j + on[0] + 1 if len(on) else j
            p = np.stack([x[i:j], z[i:j]], 1)
            if len(p) < 20 or np.hypot(*np.diff(p, axis=0).T).max() > 60:      # a jump: back to the garage
                continue
            p = _line(p)
            if p is not None:
                got.append(p)
    out = None
    if got:
        # only visits of about the usual length (15 %), if there are any; the guide is the middle one by length
        size = np.median([len(p) for p in got])
        got = [p for p in got if abs(len(p) - size) <= .15 * size] or got
        guide = sorted(got, key=len)[len(got) // 2]
        # side: at each point of the guide the direction across it; off: how far each visit is to that side, NaN = not near
        d = np.gradient(guide, axis=0)
        d /= np.maximum(np.hypot(d[:, 0], d[:, 1]), 1e-6)[:, None]
        side = np.stack([-d[:, 1], d[:, 0]], 1)
        off = np.full((len(got), len(guide)), np.nan)
        for n, p in enumerate(got):
            v = p[None] - guide[:, None]
            k = (v ** 2).sum(2).argmin(1)
            w = v[np.arange(len(guide)), k]
            ok = np.hypot(w[:, 0], w[:, 1]) < NEAR
            off[n, ok] = (w * side).sum(1)[ok]
        line = guide + side * np.nanmedian(off, 0)[:, None]
        out = np.round(line * (1, -1), 2).tolist()
    race['_pitpath'] = out
    return out
