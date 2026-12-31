"""Where a track bends and where it is straight, from the shape of the road alone. For the red and blue track on the Corners tab
(app/main.py, TrackMapView) and for the element "Driving lines" of the telemetry page (overlay/telemetry.js). No Qt in here.

    sections(tmap)          [[from, to]]             the corners as Studio finds them, each with its way in and out; between two of them the
                                                     road counts as straight. The user can change them on the map: settings.json,
                                                     track_sections {track: [[from, to]]}, only for the tracks where he did
    usable(rows, length)    what can be used of a list from the settings
    shape(tmap, rows)       what the page gets as static.shape, or None without a map: dict
                            way     [[metres, x, z]]                    the middle of the road, in the order of the lap
                            road    [[metres, lx, lz, rx, rz]] or None  its two edges
                            scenes  [dict(a, b, up [ux, uz])]           the corners, and the direction of the way in: up in the still picture
    bends(tmap)             [[from, to, degrees]]    the bends alone; + and - are the two ways round

A SECTION [from, to] is in metres round the lap: 0 <= from < length, to > from; to is above length when the start line is inside. They are in
the order of the lap and do not overlap; two can touch.

WHY NOT THE CORNERS TAB. It has one place for each corner, no beginning and no end; many tracks have no names at all, and a name can stand
for a straight ("Ligne droite du Rajol"). The names are only written beside the road.

Red is what one still picture shows, so a chicane is one section and a corner begins where the braking does.

Metres are those of race['tmap'] (trackaiw.map_from_aiw), as for every graph. x and z are the game's own axes, in m. A direction is
(ux, uz); to its right is (uz, -ux), as in the radar (overlay.js, blips).

The numbers below were chosen on 30 December 2026 by looking at eight tracks: Brands Indy, Albi, Sachsenring, Oschersleben, Le Mans, Bathurst,
Silverstone and the oval of EchoPark. They are a choice of what is worth a picture, nothing that rF2 says."""
import numpy as np

STEP = 2.0            # m between two points of the evenly divided road
SMOOTH = 25           # m over which the direction is averaged: the points of a track file are 5 m apart
RADIUS = 220.0        # m: a wider arc than this counts as straight ...
WIDEST = 800.0        # ... unless the track then hardly turns at all (an oval): the limit is widened up to this
ROUND = 300           # degrees that all bends of a lap must have together; a closed lap turns by 360 at least
TURN = 22             # degrees: less is a kink, taken flat out
PAUSE = 45            # m of straight inside one bend the same way round
BEFORE, AFTER = 70, 50     # m of road shown before and after the bends: the braking and the way out
LINK = 110            # m between two bends that may still be in one picture
SHORT = 20            # m: no section is shorter
TALL, WIDE = 260, 210      # m: bends are only put together while the picture stays inside this, so that two lines can still be told apart


def _even(tmap):
    """The road at even steps: metres from the first point, x, z, length of the drawn loop, and a function metres -> lap distance."""
    p, d = np.array(tmap['points'], float), np.array(tmap['dist'], float)
    p = np.c_[p[:, 0], -p[:, 1]]                       # the map has (x, -z)
    q = np.r_[p, p[:1]]
    s = np.r_[0, np.cumsum(np.hypot(*np.diff(q, axis=0).T))]
    n = int(s[-1] // STEP)
    g = np.arange(n) * (s[-1] / n)
    dd = np.r_[d, d[0] + tmap['length']]
    return g, np.interp(g, s, q[:, 0]), np.interp(g, s, q[:, 1]), s[-1] / n, lambda i: float(np.interp(g[i % n], s, dd))


def _curve(x, z, step):
    """How much the road turns at each point, in radians for a metre."""
    a = np.arctan2(np.roll(z, -1) - z, np.roll(x, -1) - x)
    da = np.roll(a, -1) - a
    da = np.arctan2(np.sin(da), np.cos(da))
    w = min(int(SMOOTH / step), len(da) // 2 - 1)
    k = np.hanning(2 * w + 3)[1:-1]
    return np.convolve(np.r_[da[-w:], da, da[:w]], k / k.sum(), 'valid') / step


def _runs(k, step, radius):
    """[[first point, point after the last, degrees]] of the bends tighter than radius. Points past the end belong to the next lap."""
    n, sign = len(k), np.sign(k) * (np.abs(k) > 1 / radius)
    free = np.flatnonzero(sign == 0)
    if not len(free):
        return []
    i, end, out = int(free[0]), int(free[0]) + n, []
    while i < end:
        j = i + 1
        while j < end and sign[j % n] == sign[i % n]:
            j += 1
        if sign[i % n]:
            turn = float(np.degrees(k[np.arange(i, j) % n].sum() * step))
            if out and out[-1][2] * turn > 0 and (i - out[-1][1]) * step < PAUSE:
                out[-1][1], out[-1][2] = j, out[-1][2] + turn
            else:
                out.append([i, j, turn])
        i = j
    return [r for r in out if abs(r[2]) >= TURN]


def _found(tmap):
    g, x, z, step, at = _even(tmap)
    k, radius = _curve(x, z, step), RADIUS
    out = _runs(k, step, radius)
    while sum(abs(r[2]) for r in out) < ROUND and radius < WIDEST:
        radius *= 1.25
        out = _runs(k, step, radius)
    return x, z, step, at, out


def bends(tmap):
    _, _, _, at, out = _found(tmap)
    return [[round(at(i), 1), round(at(j), 1), round(a)] for i, j, a in out]


def _picture(x, z, step, i, j):
    """The still picture of the road from point i to point j, the way in pointing up: that direction, and [left, right, bottom, top] in
    metres along the two directions of the picture."""
    n = len(x)
    r = np.arange(i, j + 1) % n
    far = (i + max(1, round(30 / step))) % n
    u = np.array([x[far] - x[i % n], z[far] - z[i % n]])
    u = u / (np.hypot(*u) or 1)
    side, up = x[r] * u[1] - z[r] * u[0], x[r] * u[0] + z[r] * u[1]
    return u, [side.min(), side.max(), up.min(), up.max()]


def sections(tmap):
    x, z, step, at, found = _found(tmap)
    length, before, after = tmap['length'], round(BEFORE / step), round(AFTER / step)
    groups = []
    for i, j, _ in found:
        i, j = i - before, j + after
        if groups and i - groups[-1][1] < (LINK - BEFORE - AFTER) / step:
            box = _picture(x, z, step, groups[-1][0], j)[1]
            if box[1] - box[0] <= WIDE and box[3] - box[2] <= TALL:
                groups[-1][1] = j
                continue
        groups.append([i, j])
    # two that overlap, or leave a straight too short to be one, meet in the middle; the last and the first of the lap as well
    n = len(x)
    for k in range(len(groups)):
        g, h, over = groups[k - 1], groups[k], n if k == 0 else 0
        if len(groups) > 1 and g[1] - over > h[0] - 2 * SHORT / step:
            m = (g[1] - over + h[0]) // 2
            g[1], h[0] = m + over, m
    out = []
    for i, j in groups:
        a, b = round(at(i)), round(at(j))
        out.append([a, b if b > a else b + round(length)])
    return usable(out, length)


def usable(rows, length):
    """The sections of rows that can be used, in the order of the lap. One that begins inside the one before it, or is too short, is left out."""
    good = []
    # The map gives whole metres, a lap is not one: an end may be this much over its neighbour. Before 31 Dec 2026 such a corner was left out, so it was
    # lost when a border on the start line was dragged
    near = 1.5
    for r in rows if isinstance(rows, list) else []:
        if isinstance(r, (list, tuple)) and len(r) == 2 and all(isinstance(v, (int, float)) and not isinstance(v, bool) and np.isfinite(v) for v in r) \
                and 0 <= r[0] < length and SHORT <= r[1] - r[0] <= length + near:
            good.append([r[0], min(r[1], r[0] + length)])
    good.sort()
    out = []
    for a, b in good:
        if out and out[-1][1] - near <= a < out[-1][1]:
            a = out[-1][1]
        if out and out[0][0] + length < b <= out[0][0] + length + near:
            b = out[0][0] + length
        if (not out or a >= out[-1][1]) and (not out or b <= out[0][0] + length):
            out.append([a, b])
    return out


def scenes(tmap, rows):
    x, z, step, at, _ = _found(tmap)
    d, n = np.array([at(i) for i in range(len(x))]), len(x)
    out = []
    for a, b in rows:
        i, j = int(np.searchsorted(d, a)), int(np.searchsorted(d, b)) if b < d[-1] else n + int(np.searchsorted(d, b - tmap['length']))
        out.append(dict(a=round(a, 1), b=round(b, 1), up=[round(float(v), 4) for v in _picture(x, z, step, i, max(j, i + 2))[0]]))
    return out


def shape(tmap, rows=None):
    """rows: the sections to use; None: those that are found."""
    if not tmap or len(tmap.get('points') or ()) < 20 or not tmap.get('dist') or not tmap.get('length'):
        return None
    way = [[d, x, -y] for d, (x, y) in zip(tmap['dist'], tmap['points'])]
    loop, road = (tmap.get('road') or {}).get('loop') or [], None
    if len(loop) == len(way):
        # the edges begin at the first point of the file and the map at the start line (trackaiw.map_from_aiw)
        k = min(range(len(loop)), key=lambda i: (loop[i][0] - way[0][1]) ** 2 + (loop[i][1] - way[0][2]) ** 2)
        loop = loop[k:] + loop[:k]
        if all(abs(p[0] - w[1]) + abs(p[1] - w[2]) < .1 for p, w in zip(loop, way)):
            road = [[w[0]] + list(p[2:6]) for p, w in zip(loop, way)]
    return dict(way=way, road=road, scenes=scenes(tmap, sections(tmap) if rows is None else usable(rows, tmap['length'])))
