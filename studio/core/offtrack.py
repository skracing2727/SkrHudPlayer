"""Off track: all 4 wheels past the edge of the road (the user's rule,
12 Dec 2026). The car's position and heading come from its replay record, the
road edges from the track's own AIW file. The wheel positions on the car are
ASSUMED (WHEELBASE, WIDTH below): neither file gives them.

Not counted: the pit lane, before the green, after the car's finish, and a car in its garage, also as it drives out (_in_garage).

Why not the surface under the wheels: rF2 gives it only for the car of this PC.
For all others it is a fixed value (measured 11 Dec 2026).

find() is called by racecache.load() in the loading thread, one car per thread
of a pool. Its result is race['off']. It is kept in the race cache together
with MIN_T, JOIN, GARAGE and OUT_KMH; WHEELBASE and WIDTH are not part of that key, so
other values from the event rules do nothing for a race that is in the cache."""
import os
from concurrent.futures import ThreadPoolExecutor

import numpy as np

import pitstops
import raceread

WHEELBASE, WIDTH = 2.6, 1.6     # m, assumed: a GT car's wheel centres
MIN_T = 0.3                     # s: shorter is noise of 10 positions a second (from the first to the last position outside)
JOIN = 1.0                      # s: back on for less than this = the same off
GARAGE = 25.0                   # m from the path of the pit lane: a car that stands there, and drives no further than that, is in its garage or on the way out of it. In 187 replays such cars stand 7 to 21 m from the path. 0 = list them too
OUT_KMH = 60.0                  # km/h: nobody drives out of his garage as fast as this. The fastest of 195 had 37


def _side(px, pz, road):
    """For points: metres past the edge of the nearest piece of road
    (negative = on the road), and which side (-1 left, 1 right).
    px, pz: arrays of x and z in m. road: rows [x, z, left edge x, z, right edge x, z], trackaiw.road_edges."""
    c, l, r = road[:, 0:2], road[:, 2:4], road[:, 4:6]
    out, side = np.empty(len(px)), np.empty(len(px))
    n, few = len(c), c[::4].astype(np.float32)          # every 4th point first, then its neighbours
    for a in range(0, len(px), 4000):
        q = np.stack([px[a:a + 4000], pz[a:a + 4000]], 1)
        f = q.astype(np.float32)
        # i: the nearest point of the road; j: its neighbour on the side the car is; k: how far it is from i to j (0 to 1)
        i = 4 * ((f[:, None, 0] - few[None, :, 0]) ** 2 + (f[:, None, 1] - few[None, :, 1]) ** 2).argmin(1)
        near = (i[:, None] + np.arange(-4, 5)) % n
        i = near[np.arange(len(q)), ((q[:, None, :] - c[near]) ** 2).sum(2).argmin(1)]
        j = np.where(((q - c[(i + 1) % len(c)]) ** 2).sum(1) < ((q - c[i - 1]) ** 2).sum(1), (i + 1) % len(c), (i - 1) % len(c))
        seg = c[j] - c[i]
        k = np.clip(((q - c[i]) * seg).sum(1) / np.maximum((seg ** 2).sum(1), 1e-6), 0, 1)[:, None]
        cc, ll, rr = (v[i] + (v[j] - v[i]) * k for v in (c, l, r))
        # ax: across the road, from the left edge to the right one. All widths are measured along it
        ax = rr - ll
        ax /= np.maximum(np.hypot(ax[:, 0], ax[:, 1]), 1e-6)[:, None]
        lat = ((q - cc) * ax).sum(1)
        le, re = ((ll - cc) * ax).sum(1), ((rr - cc) * ax).sum(1)
        past_r, past_l = lat - re, le - lat
        out[a:a + 4000] = np.maximum(past_r, past_l)
        side[a:a + 4000] = np.where(past_r >= past_l, 1, -1)
    return out, side


def car(race, road, cid):
    """t, metres the LEAST far wheel is past the edge, side, for one car: three arrays, one value per position.
    -1 m = not off: at least one wheel is still on the road, or the wheels are past different edges."""
    tr, dr = race['raw']['track'][cid], race['raw']['drive'][cid]
    # + pi: the record has the way the rear points (raceread.drive)
    t, x, z = (tr.col(k).astype(float) for k in range(3))
    yaw = dr.col(4).astype(float) + np.pi
    mid, side = _side(x, z, road)
    i = np.flatnonzero(mid > 0)              # all 4 wheels past the edge needs the middle past it
    out = np.full(len(t), -1.0)
    if not len(i):
        return t, out, side
    x, z, yaw = x[i], z[i], yaw[i]
    fx, fz = np.sin(yaw), np.cos(yaw)        # one metre forward; (fz, -fx) = one metre to the side
    d, s = [], []
    for a in (WHEELBASE / 2, -WHEELBASE / 2):
        for b in (WIDTH / 2, -WIDTH / 2):
            p, q = _side(x + fx * a + fz * b, z + fz * a - fx * b, road)
            d.append(p)
            s.append(q)
    d, s = np.array(d), np.array(s)
    least = d.min(0)
    out[i] = np.where(np.abs(s.sum(0)) == 4, least, -1.0)
    return t, out, side


def _in_garage(x, z, v, pit):
    """Is this the car in its garage? x, z, v: its positions and km/h from the first to the last one off the track; pit: the rows of the pit
    lane's path. It is when the car stands there as it begins (under 1 km/h) and is never further than GARAGE from that path: it stands the whole
    time, or it also drives out to the pit lane at the end. A car that drove off the road and stopped came with some speed, so it stays in the
    list (Spa 24 h, car 26 at 48645.9 s, 8 m from the way out of the pits). OUT_KMH: with a bad connection the speed can be 0 while the car goes on
    (Castle Combe classic R1 1, car 27 at 790.6 s: 57 m in 0.7 s, then 150 km/h).
    Bit 17 of the car record ("in the pit lane or garage"), which raceread does not keep, says the same but for cars put in
    their garage in a race: there it often comes on only as they drive out."""
    if len(pit) < 2 or v[0] >= 1 or v.max() >= OUT_KMH:
        return False
    # each place once, to the metre: a car can stand there for hours
    return all(np.hypot(pit[:, 0] - a, pit[:, 1] - b).min() < GARAGE for a, b in np.unique(np.round(np.c_[x, z]), axis=0))


def find(race, tmap, progress=None):
    """[(start, end, car, side, most metres)]. progress: called with the share of the cars done, 0 to 1.
    tmap: only its 'road' is used; [] without one. side: 'left' or 'right', where it went off.
    most metres: of the wheel that is the least far off."""
    if not tmap or not tmap.get('road'):
        return []
    road, pit = (np.array(tmap['road'][k], float) for k in ('loop', 'pit'))
    r = race['raw']
    green = raceread.green(r)
    # flag: the leader's finish. last: until when a car counts that never finishes: the last crossing of anybody after it, or,
    # when the race was not over in this recording, the end of the recording (flag is that then)
    done = [rows[-1][0] for rows in r['cross'].values() if rows]
    flag = raceread.finish(race)[0]
    last = max([flag] + done)
    out = []
    ids = [c for c in r['track'] if c in race['roster'] and not race['roster'][c].get('safetyCar') and len(r['track'][c]) >= 10]
    with ThreadPoolExecutor(min(8, os.cpu_count() or 1)) as pool:
        cars = []
        for x in pool.map(lambda c: car(race, road, c), ids):
            cars.append(x)
            if progress:
                progress(len(cars) / len(ids))
    for cid, (t, m, side) in zip(ids, cars):
        end = next((x[0] for x in r['cross'].get(cid, ()) if x[2] == 0 and x[0] >= flag), last)
        ok = (m > 0) & (t > green) & (t < end)
        # not in the pit lane: by the place (up to 3 m past its edges) and by the time (pitstops.lane)
        if len(pit) > 1 and ok.any():
            i = np.flatnonzero(ok)
            inlane, _ = _side(*(r['track'][cid].col(k).astype(float)[i] for k in (1, 2)), pit)
            ok[i[inlane < 3.0]] = False         # and the tarmac where it joins the road
        for a, b in pitstops.lane(race).get(cid, ()):
            ok[(t >= a) & (t < b)] = False
        if not ok.any():
            continue
        # positions that follow each other are one trip off the track; being put in the garage ends it: that is another place
        x, z, v = (rows.col(k).astype(float) for rows, k in ((r['track'][cid], 1), (r['track'][cid], 2), (r['drive'][cid], 0)))
        put = [b for _, b in pitstops._put_back(r['track'][cid], r['drive'][cid])]
        runs = []                               # [first, last position, side, most metres]
        for i in np.flatnonzero(ok):
            if runs and t[i] - t[runs[-1][1]] <= JOIN and not any(t[runs[-1][1]] < p <= t[i] for p in put):
                runs[-1][1] = i
                runs[-1][3] = max(runs[-1][3], m[i])
            else:
                runs.append([i, i, side[i], m[i]])
        out += [(float(t[i]), float(t[j]), cid, 'left' if s < 0 else 'right', float(d)) for i, j, s, d in runs
                if t[j] - t[i] >= MIN_T and not _in_garage(x[i:j + 1], z[i:j + 1], v[i:j + 1], pit)]
    return sorted(out)
