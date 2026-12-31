"""The radar's cars, for the overlay. The drawing is the SKR race HUD's own
(rF2SkrOverlay, Overlay.cpp DrawRadar), done in overlay.js; here are only the
raw values it needs.

Position, heading and speed: each car's replay records (about 10 a second),
between the two nearest. Car size: the HUD's class table (CarState.cpp
kCarCategories), as the HUD itself uses for cars whose 3D model is packed.

The second half (beside, tv_while_beside, apart) is not the radar: the main window uses it to choose the camera
while two cars are side by side. pose() is used by both, and by directing.py.

race: the race as raceread made it. race['raw']['track'][car] has rows (t, x, z), ['drive'][car] the rows of the
same records (km/h, gear, throttle, brake, yaw). x, z: rF2's world, metres. t: seconds in the replay. Angles: radians."""
import math
from bisect import bisect_right

import drivers

NEAR = 45.0          # m: cars further away than this are never on the radar. The widest range the editor offers (overlay_tab.py)
# (word in the class or car name, half width, half length, corner), metres -- first match wins.
# A copy of the table in the HUD's own project. rF2 records no car sizes, these are typical ones per class.
SIZES = [('GTE', 1.02, 2.28, .45), ('GT3', 1.0, 2.3, .45), ('GT4', .95, 2.2, .4), ('TCR', .9, 2.15, .4), ('TOURING', .9, 2.15, .4),
         ('BTCC', .9, 2.15, .4), ('TRUCK', 1.0, 2.45, .45), ('NASCAR', 1.0, 2.45, .45), ('DPI', .95, 2.38, .4), ('LMP', .95, 2.37, .4),
         ('PROTOTYPE', .95, 2.37, .4), ('INDYCAR', 1.0, 2.54, .35), ('IR18', 1.0, 2.54, .35), ('FORMULA', .9, 2.5, .3)]
BOX = (1.0, 2.3, .45)      # no word fits: the HUD's own box


def size(cls, veh):
    s = ('%s %s' % (cls or '', veh or '')).upper()
    return next((x[1:] for x in SIZES if x[0] in s), BOX)


def pose(race, ts, cid, t):
    """(x, z, yaw, km/h) or None. The car points to (sin yaw, cos yaw);
    its right is (cos yaw, -sin yaw). ts: the times of the car's records, made once by the caller."""
    tr, dr = race['raw']['track'].get(cid), race['raw']['drive'].get(cid)
    if ts is None or not tr or not dr:
        return None
    i = bisect_right(ts, t) - 1
    # no record for 2 s: the car is not there
    if i < 0 or i >= len(dr) or t - ts[i] > 2:
        return None
    _, x, z = tr[i]
    v, yaw = dr[i][0], dr[i][4]
    if i + 1 < len(tr) and i + 1 < len(dr):
        t1, x1, z1 = tr[i + 1]
        # between two records only when they belong together: not across a hole, not across a jump back to the garage
        if 0 < t1 - ts[i] < 1.0 and abs(x1 - x) + abs(z1 - z) < 200:
            k = (t - ts[i]) / (t1 - ts[i])
            x, z, v = x + (x1 - x) * k, z + (z1 - z) * k, v + (dr[i + 1][0] - v) * k
            yaw += math.remainder(dr[i + 1][4] - yaw, 2 * math.pi) * k
    # the replay's yaw points out of the back of the car: half a turn on
    return float(x), float(z), float(math.remainder(yaw + math.pi, 2 * math.pi)), float(v)


def near(race, track_t, cars, focus, t, in_pit):
    """[[car, x, z, yaw, km/h, in the pit lane, half width, half length, corner]],
    the camera car first, or None. track_t: {car: times of its records}; cars: those in rF2's order now;
    in_pit(car). The page still leaves out what is outside the range chosen in the editor."""
    me = pose(race, track_t.get(focus), focus, t)
    if not me:
        return None
    out = []
    for c in [focus] + [c for c in cars if c != focus]:
        p = me if c == focus else pose(race, track_t.get(c), c, t)
        if p and math.hypot(p[0] - me[0], p[1] - me[1]) <= NEAR:
            out.append([c, round(p[0], 2), round(p[1], 2), round(p[2], 4), round(p[3], 1), bool(in_pit(c)), *size(*drivers.car_at(race, c, t))])
    return out


# main.py puts the values of the filming style in use here ("side by side along", "side by side across")
ALONG, ACROSS = 5.0, 15.0       # m: centres closer than this, along and across = side by side (a car is about 4.7 m long)


def beside(race, a, b, start, end):
    """(from, to) of the time cars a and b are side by side between start and
    end, gaps under a second joined; the last such time. None if they never are."""
    ts = {c: race['raw']['track'][c].col(0) for c in (a, b) if race['raw']['track'].get(c)}
    if len(ts) < 2:
        return None
    # looked at every 0.1 s, as often as positions are kept
    out, n = [], int((end - start) * 10)
    for i in range(n + 1):
        t = start + i / 10
        p, q = pose(race, ts[a], a, t), pose(race, ts[b], b, t)
        if not p or not q:
            continue
        # where b is, seen from a: along its nose and across
        dx, dz, s, c = q[0] - p[0], q[1] - p[1], math.sin(p[2]), math.cos(p[2])
        if abs(dx * s + dz * c) <= ALONG and abs(dx * c - dz * s) <= ACROSS:
            if out and t - out[-1][1] < 1.0:
                out[-1][1] = t
            else:
                out.append([t, t])
    return tuple(out[-1]) if out else None


def tv_while_beside(shots, span, car, tv, start, end, least):
    """The shots of a clip (or of an event's turn in it) from start to end,
    with the TV camera for the side by side part. Every view stays for `least`
    seconds: the TV part grows to that, and what is too short beside it goes.
    shots: [(from, car, camera)]; span: (from, to) from beside(); tv: the TV camera's name; least: reel.LEAST.
    The answer has the same form as shots."""
    more = max(0.0, least - (span[1] - span[0])) / 2
    # lo, hi: the TV part. A rest before or after it shorter than `least` is added to it
    lo, hi = span[0] - more, span[1] + more
    lo = start if lo - start < least else lo
    hi = end if end - hi < least else hi
    if hi - lo < least:
        lo, hi = start, end
    # the view (car, camera) that was chosen for t
    on = lambda t: ([x for x in shots if x[0] <= t] or shots[:1])[-1][1:]
    return ([(start,) + tuple(on(lo))] if lo > start else []) + [(lo, car, tv)] + ([(hi,) + tuple(on(end))] if hi < end else [])


def apart(race, a, b, t):
    """Metres between two cars at t, straight line, or None if not recorded."""
    p = []
    for car in (a, b):
        tr = race['raw']['track'].get(car)
        p.append(pose(race, tr.col(0), car, t) if tr and len(tr) else None)
    return math.hypot(p[0][0] - p[1][0], p[0][1] - p[1][1]) if p[0] and p[1] else None
