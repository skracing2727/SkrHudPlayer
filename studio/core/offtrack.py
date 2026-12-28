"""Off track: all 4 wheels past the edge of the road (the user's rule,
12 Dec 2026). The car's position and heading come from its replay record, the
road edges from the track's own AIW file. The wheel positions on the car are
ASSUMED (WHEELBASE, WIDTH below): neither file gives them.

Not counted: the pit lane, before the green, after the car's finish."""
import os
from concurrent.futures import ThreadPoolExecutor

import numpy as np

import pitstops
import raceread

WHEELBASE, WIDTH = 2.6, 1.6     # m, assumed: a GT car's wheel centres
MIN_T = 0.3                     # s: shorter is noise of 10 positions a second
JOIN = 1.0                      # s: back on for less than this = the same off


def _side(px, pz, road):
    """For points: metres past the edge of the nearest piece of road
    (negative = on the road), and which side (-1 left, 1 right)."""
    c, l, r = road[:, 0:2], road[:, 2:4], road[:, 4:6]
    out, side = np.empty(len(px)), np.empty(len(px))
    n, few = len(c), c[::4].astype(np.float32)          # every 4th point first, then its neighbours
    for a in range(0, len(px), 4000):
        q = np.stack([px[a:a + 4000], pz[a:a + 4000]], 1)
        f = q.astype(np.float32)
        i = 4 * ((f[:, None, 0] - few[None, :, 0]) ** 2 + (f[:, None, 1] - few[None, :, 1]) ** 2).argmin(1)
        near = (i[:, None] + np.arange(-4, 5)) % n
        i = near[np.arange(len(q)), ((q[:, None, :] - c[near]) ** 2).sum(2).argmin(1)]
        j = np.where(((q - c[(i + 1) % len(c)]) ** 2).sum(1) < ((q - c[i - 1]) ** 2).sum(1), (i + 1) % len(c), (i - 1) % len(c))
        seg = c[j] - c[i]
        k = np.clip(((q - c[i]) * seg).sum(1) / np.maximum((seg ** 2).sum(1), 1e-6), 0, 1)[:, None]
        cc, ll, rr = (v[i] + (v[j] - v[i]) * k for v in (c, l, r))
        ax = rr - ll
        ax /= np.maximum(np.hypot(ax[:, 0], ax[:, 1]), 1e-6)[:, None]
        lat = ((q - cc) * ax).sum(1)
        le, re = ((ll - cc) * ax).sum(1), ((rr - cc) * ax).sum(1)
        past_r, past_l = lat - re, le - lat
        out[a:a + 4000] = np.maximum(past_r, past_l)
        side[a:a + 4000] = np.where(past_r >= past_l, 1, -1)
    return out, side


def car(race, road, cid):
    """t, metres the LEAST far wheel is past the edge, side, for one car."""
    tr, dr = race['raw']['track'][cid], race['raw']['drive'][cid]
    t, x, z = (tr.col(k).astype(float) for k in range(3))
    yaw = dr.col(4).astype(float) + np.pi
    mid, side = _side(x, z, road)
    i = np.flatnonzero(mid > 0)              # all 4 wheels past the edge needs the middle past it
    out = np.full(len(t), -1.0)
    if not len(i):
        return t, out, side
    x, z, yaw = x[i], z[i], yaw[i]
    fx, fz = np.sin(yaw), np.cos(yaw)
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


def find(race, tmap, progress=None):
    """[(start, end, car, side, most metres)]. progress: called with the share of the cars done, 0 to 1."""
    if not tmap or not tmap.get('road'):
        return []
    road, pit = (np.array(tmap['road'][k], float) for k in ('loop', 'pit'))
    r = race['raw']
    green = raceread.green(r)
    done = [rows[-1][0] for rows in r['cross'].values() if rows]
    lead = max((x[1] for rows in r['cross'].values() for x in rows if x[2] == 0), default=0)
    flag = min((x[0] for rows in r['cross'].values() for x in rows if x[2] == 0 and x[1] == lead), default=race['length'])
    out = []
    ids = [c for c in r['track'] if c in race['roster'] and not race['roster'][c].get('safetyCar') and len(r['track'][c]) >= 10]
    with ThreadPoolExecutor(min(8, os.cpu_count() or 1)) as pool:
        cars = []
        for x in pool.map(lambda c: car(race, road, c), ids):
            cars.append(x)
            if progress:
                progress(len(cars) / len(ids))
    for cid, (t, m, side) in zip(ids, cars):
        end = next((x[0] for x in r['cross'].get(cid, ()) if x[2] == 0 and x[0] >= flag), race['length'] if not done else max(done))
        ok = (m > 0) & (t > green) & (t < end)
        if len(pit) > 1 and ok.any():
            i = np.flatnonzero(ok)
            inlane, _ = _side(*(r['track'][cid].col(k).astype(float)[i] for k in (1, 2)), pit)
            ok[i[inlane < 3.0]] = False         # and the tarmac where it joins the road
        for a, b in pitstops.lane(race).get(cid, ()):
            ok[(t >= a) & (t < b)] = False
        runs = []
        for i in np.flatnonzero(ok):
            if runs and t[i] - runs[-1][1] <= JOIN:
                runs[-1][1] = t[i]
                runs[-1][3] = max(runs[-1][3], m[i])
            else:
                runs.append([t[i], t[i], side[i], m[i]])
        out += [(float(a), float(b), cid, 'left' if s < 0 else 'right', float(d)) for a, b, s, d in runs if b - a >= MIN_T]
    return sorted(out)
