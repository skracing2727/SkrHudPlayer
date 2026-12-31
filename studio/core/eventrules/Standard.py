"""EVENT RULES: Standard (comes with SKR Studio, never changed by it once you edit it: make a copy to tinker).

How SKR Studio reads a race:
1. Studio itself decodes the replay's bytes (rF2's .Vcr format, the recorder's .skr2): race['raw'],
   the cars (race['roster']), the track map (race['tmap']), cars off the track (race['off']).
2. This file then decides WHAT IS AN EVENT and how it is told:
   - SETTINGS: the numbers of Studio's detectors (contacts, spins, off track, passes, ...).
   - events(race, studio): the list of events, each a dict(t, kind, car, other, text, raw, proven).
   - more(race, events, studio): add, change or take out events after that (new kinds go here).
   - pass_how(race, events, studio): how each pass happened (side, bend, braking, corner, run-up).
   - busy(events, studio): busy spells (several passes and contacts close together).
   - KINDS: for a new kind: rank (0 = always told to the AI ... 5 = small), code (short code for the AI), card (on screen).
Times (t) are seconds in the replay; cars are slot numbers. studio has the modules: raceread, moments,
pitstops, drivers, passinfo, offtrack, np (numpy), and say(text) to write to Studio's Log.
Change a number or a line, save, and open the replay again: Studio reads it with these rules.
If this file has an error, Studio says where in the Log and uses the Standard rules instead.
"""
from collections import defaultdict

import numpy as np

import drivers
import moments
import pitstops
import raceread
from raceread import OBJECTS, WHEELS, WHEEL_SEEN, clock, green, lap_at, past_edge, push, put_there, sector_at, where, _near

NAME = 'Standard'

# m between the middles of two cars whose contact records have the same time: closer = they hit each other, else each hit something of its own at that moment.
# In 195 replays such cars are at most 5.4 m apart or at least 7.5 m (31 Dec 2026).
SAME_HIT = 6.5

# The numbers of Studio's detectors. 'module': {'NAME': value}. Leave one out = Studio's own value.
SETTINGS = {
    'raceread': {
        'JOIN': 3.0,          # s: records of one hit within this time are one event
        'NEAR': 5.5,          # m: a contact record with no partner and another car this close = hit that car
        'KERB': 2.0,          # m: a push from below with the middle of the car this close to the edge of the road = a kerb, else the ground
    },
    'moments': {
        'LOOK': (20.0, 12.0), # s before and after a change in rF2's order in which the car must really get in front (else no pass)
        'NEAR': 3.0,          # s: out of the pits this close to another car = a close rejoin
        'ROUND': 90.0,        # degrees between the nose and the way the car goes: a spin
        'SLIDE': 45.0,        # degrees: a big slide that was caught
        'MOVING': 20.0,       # km/h: a car that turns round or backs up is slower
        'JOIN': 4.0,          # s: one spin, although the angle comes back in between
    },
    'offtrack': {
        'MIN_T': 0.3,         # s: a shorter time with 4 wheels off is noise
        'JOIN': 1.0,          # s: back on for less than this = the same off
        'GARAGE': 25.0,       # m from the pit lane: a car that stands there is in its garage, also while it drives out (0: list it too)
        'OUT_KMH': 60.0,      # km/h: faster than this it is no car on the way out of its garage
    },
    'passinfo': {
        'BEND': 12.0,         # degrees the track turns over 80 m that make a bend, not a straight
        'BRAKE': 4.0,         # m/s2 the passer slows down over the last 1.5 s that count as braking
        'RUN_MAX': 15.0,      # s: a corner before that is further back is no run-up
        'BUSY_GAP': 8.0,      # s between passes and contacts that make them one busy spell
        'BUSY_MIN': 3,        # events in a busy spell
    },
}



def places(race):
    """at(car, t, else_): where the car was at t, (x, z) in m, worked out between its positions before and after t (they are 0.1 s apart).
    The positions kept with a contact record are the last ones before it: up to 10 m old at 300 km/h, too old to say who touched whom.
    else_ is given back when the car has no positions round t, and when it lost its connection or rF2 put it somewhere else between them: halfway it never was."""
    kept = {}

    def at(car, t, else_=None):
        if car not in kept:
            rows = race['raw']['track'].get(car)
            kept[car] = [rows.col(i).astype(float) for i in range(3)] if rows is not None and len(rows) > 1 else None
        p = kept[car]
        if p is None or not p[0][0] - .2 <= t <= p[0][-1] + .2:
            return else_ and tuple(else_[:2])
        T, X, Z = p
        i = min(max(int(np.searchsorted(T, t)), 1), len(T) - 1)          # between i - 1 and i; after the last one it goes on as it did
        dt, dx, dz = float(T[i] - T[i - 1]), float(X[i] - X[i - 1]), float(Z[i] - Z[i - 1])
        if dt <= 0 or dt > 1 or np.hypot(dx, dz) > 120 * dt:             # 120 m/s: no car is that fast
            return else_ and tuple(else_[:2])
        f = max((t - float(T[i - 1])) / dt, 0)
        return float(X[i - 1]) + f * dx, float(Z[i - 1]) + f * dz
    return at


def who_touched(cars, apart):
    """([(a, b), ...], [cars that touched none of them]) of the cars whose contact records have the same time. apart(a, b): m between them, None = not known.
    The two nearest each other first; a car that is left over but near one of them hit that one as well (three cars in a row are two contacts)."""
    d = {(a, b): apart(a, b) for i, a in enumerate(cars) for b in cars[i + 1:]}
    near = sorted((SAME_HIT if v is None else v, n, k) for n, (k, v) in enumerate(d.items()) if v is None or v <= SAME_HIT)
    pairs, used = [], set()
    for free in (2, 1):
        for _, _, k in near:
            if len(used.union(k)) == len(used) + free:
                pairs.append(k)
                used.update(k)
    return pairs, [c for c in cars if c not in used]


def events(race, studio):
    """Events, each: dict(t, kind, car, other, text, raw, proven).
    raw = the record bytes / values the event was made from."""
    JOIN, NEAR = raceread.JOIN, raceread.NEAR
    r, ros = race['raw'], race['roster']
    name = lambda c, t: drivers.at(race, c, t)
    out = []

    # Start: the lights record.
    start = green(r)
    began = raceread.lap_clocks_begin(r)
    for t, fr in r['lights']:
        if t == start and fr:
            out.append(dict(t=t, kind='start', car=None, other=None, text='Lights out, green',
                            raw='frame %d%s' % (fr, '' if fr == 6 else ', and the lap clocks begin' if began and abs(began[len(began) // 2] - t) < .3 else
                                                ', held until the lights go dark; the last light before the lap clocks begin (%s to %s)' % (clock(began[0] - t), clock(began[-1] - t)) if began else ', held until the lights go dark'),
                            proven=True))
        elif 1 <= fr <= 5:
            out.append(dict(t=t, kind='lights', car=None, other=None,
                            text='%d red light%s' % (fr, 's' if fr > 1 else ''),
                            raw='frame %d' % fr, proven=True))

    # Contacts: cars with the same time bytes 6-9 that were beside each other then.
    at = places(race)
    by_ts = defaultdict(list)
    for t, cid, b, p in r['contact']:
        by_ts[b[6:10]].append((t, cid, b, p))
    for key, recs in by_ts.items():
        t = min(x[0] for x in recs)
        cars, all_of = {}, defaultdict(list)
        for _, cid, b, p in recs:
            cars.setdefault(cid, (b, p))
            all_of[cid].append(b)
        snap = {c: q for c, (_, p) in cars.items() for q in [(p or {}).get(c)] if q}

        def apart(a, b_):
            p, q = at(a, t, snap.get(a)), at(b_, t, snap.get(b_))
            return float(np.hypot(p[0] - q[0], p[1] - q[1])) if p and q else None
        pairs, alone = who_touched(list(cars), apart)
        for a, b_ in pairs:
            if ros.get(a, {}).get('safetyCar'):
                a, b_ = b_, a                            # a racing car and the safety car: the racing car's event
            # A car in the middle of three can have a record at each end: the two that fit each other, else the first of each.
            fits = [(x, y) for x in all_of[a] for y in all_of[b_] for u, v in [(where(x[0], x[2]), where(y[0], y[2]))] if 'front' in u and 'rear' in v or 'front' in v and 'rear' in u]
            ra, rb = fits[0] if fits and len(cars) > 2 else (cars[a][0], cars[b_][0])
            wa, wb = where(ra[0], ra[2]), where(rb[0], rb[2])
            # Who hit whom, only when the record says so: one car touched at
            # the front (byte2 3-4), the other at the rear (120-124).
            hitter = (a if 'front' in wa and 'rear' in wb else
                      b_ if 'front' in wb and 'rear' in wa else None)
            out.append(dict(t=t, kind='contact', car=a, other=b_, hitter=hitter,
                            text=('%s hits %s from behind  (%s / %s)' % (
                                      name(hitter, t), name(b_ if hitter == a else a, t),
                                      wa if hitter == a else wb, wb if hitter == a else wa)
                                  if hitter is not None else
                                  '%s (%s) and %s (%s)' % (name(a, t), wa or '?', name(b_, t), wb or '?')),
                            raw='%s %s | %s %s' % (a, ra.hex(), b_, rb.hex()), proven=True))
        for a in alone:
            if ros.get(a, {}).get('safetyCar'):          # the safety car alone: none of its own
                continue
            ra, p = cars[a]
            out.append(dict(t=t, kind='contact1', car=a, other=None, _snap=p, _push=[(t, push(x[2])) for x in recs if x[1] == a],
                            text='%s (%s)' % (name(a, t), where(ra[0], ra[2]) or '?'),
                            raw='%s %s' % (a, ra.hex()), proven=True))

    # Impacts with objects or cars (33-byte). The safety car is no racing car: none of its own.
    for t, cid, last in r['impact']:
        if ros.get(cid, {}).get('safetyCar'):
            continue
        if last in OBJECTS:
            out.append(dict(t=t, kind='wall', car=cid, other=None,
                            text='%s hits a %s' % (name(cid, t), OBJECTS[last]),
                            raw='33-byte last byte %d' % last, proven=True))
        elif last in ros and last != cid:
            out.append(dict(t=t, kind='contact', car=cid, other=last,
                            text='%s and %s' % (name(cid, t), name(last, t)),
                            raw='33-byte last byte %d' % last, proven=True))

    # Wheels.
    for t, cid, w, on, bits in r['parts']:
        out.append(dict(t=t, kind='wheel off' if on else 'wheel back', car=cid, other=None,
                        text='%s %s %s' % (name(cid, t), 'loses the' if on else 'gets back the', WHEELS[w])
                        + ('' if WHEEL_SEEN[w] else '  (not watched yet)'),
                        raw='part bits 0x%05x' % bits, proven=WHEEL_SEEN[w]))

    # Wings. A new one is told with the pit stop (pitstops.py).
    for t, cid, w, on, bits in r['wing']:
        if on:
            out.append(dict(t=t, kind='wing off', car=cid, other=None,
                            text='%s loses the %s wing%s' % (name(cid, t), 'front' if w == 4 else 'rear', '' if w == 4 else '  (not watched yet)'),
                            raw='part bits 0x%05x' % bits, proven=w == 4))

    # Pit stops: stopped (3) in the box, and the stops rF2 has no 3 for.
    have = []
    for t, cid, v, byte in r['pit']:
        if v == 3:
            s = min(pitstops.stops(race).get(cid, ()), key=lambda s: abs(t - s['box']), default=None)
            s = s if s and s['rec3'] is not None and abs(s['rec3'] - t) < .01 else None
            have.append(id(s))
            out.append(dict(t=t, kind='pit stop', car=cid, other=None, stop=s,
                            text='%s stops in the pit box' % name(cid, t) + (': ' + pitstops.text(s) if s else ''),
                            raw='pit state byte 0x%02x' % byte, proven=True))
    for cid, lst in pitstops.stops(race).items():
        for s in lst:
            if id(s) not in have:
                out.append(dict(t=s['box'], kind='pit stop', car=cid, other=None, stop=s,
                                text='%s stops in the pit box: %s' % (name(cid, s['box']), pitstops.text(s)),
                                raw='no "stopped" record; in the pit lane and below 1 km/h', proven=True))

    # Driver changes: the stints of the replay's header, see drivers.py.
    begin = max(start, r['order'][0][0] if r['order'] else 0.0)
    for cid in ros:
        st = drivers.rows(race, cid)
        for (_, old), (t, new) in zip(st, st[1:]):
            if t >= begin:
                out.append(dict(t=t, kind='driver change', car=cid, other=None, text='%s takes over from %s' % (new, old),
                                raw='replay header: a stint of %s begins at %.2f' % (new, t), proven=True))

    # Off track: all 4 wheels past the road edge, see offtrack.py.
    for a, b, cid, side, m in race.get('off') or ():
        out.append(dict(t=a, kind='off track', car=cid, other=None, off=b - a,
                        text='%s goes off on the %s, %s' % (name(cid, a), side, 'for %.1f s' % (b - a) if b - a < 60 else 'and stays there'),
                        raw='4 wheels past the edge, most %.1f m' % m, proven=True))

    # Passes: two cars swap places in rF2's own running
    # order between one ~4 s record and the next, after the start, neither in
    # the pit lane at that moment.
    def in_pits(cid, t):
        return pitstops.in_lane(race, cid, t)
    prev = None
    for t, order in r['order']:
        if t < start or not order:
            prev = None if t < start else order
            continue
        if prev and order != prev:              # the same order as before: no car went in front of another
            was = {c: i for i, c in enumerate(prev)}
            for i, c in enumerate(order):
                if c not in was:
                    continue
                for c2 in order[i + 1:]:
                    if c2 in was and was[c2] < was[c] and not in_pits(c, t) and not in_pits(c2, t):
                        out.append(dict(t=t, kind='pass', car=c, other=c2,
                                        text='%s passes %s for P%d, sector %d' % (name(c, t), name(c2, t), i + 1,
                                                                                 sector_at(race, c, t)),
                                        raw='order P%d->P%d' % (was[c] + 1, i + 1), proven=True))
        prev = order

    # Retired: a car that stops for good (moments.retired) drops out of its place, and everyone behind it moves up.
    # That is one event, and no pass of that car (user 2026-12-27).
    for t, c, p, up in race.get('drops') or ():
        out.append(dict(t=t, kind='retired', car=c, other=None, place=p, gained=up,
                        text='%s drops out of P%d%s' % (name(c, t), p, ', everyone behind gains a place' if up else ''),
                        raw='its own speed stays below 1 km/h from here on, and it never took the flag', proven=True))

    # Rejoined: it stopped, was towed to the pits and drove out again (user 2026-12-28).
    for t, c, away, p in race.get('back') or ():
        out.append(dict(t=t, kind='rejoined', car=c, other=None, place=p, away=away,
                        text='%s has rejoined after a tow to the pits for repairs, %d:%02d later' % (name(c, t), *divmod(int(round(away)), 60)),
                        raw='stood still, was put in its garage (a jump in its positions) and drove out again', proven=True))

    import moments                          # spins, close rejoins, places won in the pits; passes that were none go
    out = moments.add(race, out, name, lambda c: group(race, c))
    out.sort(key=lambda e: e['t'])
    # Single-car contact records: another car within NEAR m at that moment
    # (places) = hit it, else the wall (or a kerb, see below).
    paired = [e for e in out if e['kind'] == 'contact']
    for e in out:
        if e['kind'] == 'contact1':
            # Part of a paired contact of the same car within JOIN s: the
            # same hit, not a new one -- join it there (seen MP R1 2 105.06
            # a pair + one car alone at 105.08, with a third nearest).
            p = next((q for q in paired if e['car'] in (q['car'], q['other'])
                      and abs(q['t'] - e['t']) <= JOIN), None)
            if p is not None:
                p['raw'] += ' || ' + e['raw']
                e['kind'] = 'drop'
                continue
            snap = e.pop('_snap')
            now = {c: at(c, e['t'], p) for c, p in snap.items()}
            near = _near(now.get(e['car']), e['car'], now)
            e['kind'] = 'contact' if near is not None else 'wall'
            if near is not None:
                e['other'] = near
                e['text'] += ' and %s (no record for them)' % name(near, e['t'])
            else:
                e['text'] += ' hits the wall'
                e['_at'] = snap.get(e['car'])
    # One hit gives a burst of records: the same car (and partner) within
    # JOIN s is one event, keeping the first record's time and adding the
    # rest's raw bytes.
    joined, last, hard = [], {}, [(0, 'side')]      # hard: an impact record has no direction, but rF2 itself says that it was an object
    for e in out:
        if e['kind'] in ('contact', 'wall'):
            k = (e['kind'], frozenset((e['car'], e['other'])))
            j = last.get(k)
            if j is not None and e['t'] - j['_end'] <= JOIN:
                j['_end'] = e['t']
                j['n'] = j.get('n', 1) + 1
                j['raw'] += ' || ' + e['raw']
                j['_push'] = j.get('_push', hard) + e.get('_push', hard)
                continue
            e['_end'] = e['t']
            last[k] = e
        joined.append(e)
    # No wall: at least one record of it pushes the car up, and none sideways or lengthwise. It touched a kerb, or the ground where there is none.
    # And a car that rF2 put in its garage and that rests there has hit nothing.
    for e in joined:
        ps, at = e.pop('_push', hard), e.pop('_at', None)
        way = {p for _, p in ps}
        if e['kind'] != 'wall' or 'side' in way:
            continue
        if put_there(race, e['car'], ps[0][0]) and put_there(race, e['car'], ps[-1][0]):
            e['kind'] = 'drop'
        elif 'up' in way:
            m = past_edge(race, at)
            e['kind'] = 'kerb'
            e['text'] = e['text'].replace(' hits the wall', ' hits the kerb' if m is not None and abs(m) <= raceread.KERB else ' touches the ground')
    out = [e for e in joined if e['kind'] != 'drop']
    for e in out:
        e.pop('_end', None)
        e['lap'] = lap_at(race, e['car'], e['t']) if e['car'] is not None else None
        e['clock'] = clock(e['t'] - start) if e['t'] >= start else '-' + clock(start - e['t'])
    return out


# ---------------------------------------------------------------- braking zones, slow downs (user 2026-12-18)
ZONES = {
    'step': 10.0,          # m: the lap is cut in pieces this long
    'drop': 30.0,          # km/h the usual speed falls (the median of all cars of a class) that make a braking zone
    'before': 150.0,       # m before a braking zone: a pass there is done before braking
    'corner': 60.0,        # m after the end of a braking zone: in the corner; then up to 'exit' m: on the exit
    'exit': 150.0,
}
SLOW = {
    'slower': 25.0,        # % below the usual speed of the car's class at that place
    'for': 2.0,            # s at least
    'join': 3.0,           # s: back up to speed for less than this = the same slow down
    'skip laps': 1,
    'after pits': 15.0,    # s after leaving the pit lane that are not compared        # the first laps are not compared (the start: everyone is slow)
}

KINDS = {
    'kerb': dict(rank=5),                               # many in a race, and the car mostly drives on
    'slow down': dict(rank=5, code='S', card=True),     # small: in a long race only the room that is left (it pushed passes out)
}


def _speeds(race, studio):
    """{car: (t, lap distance m, km/h)}, after the green, out of the pit lane, every 0.2 s."""
    if '_speeds' in race:
        return race['_speeds']
    w, out = studio.moments.way(race), {}
    if not w:
        return out
    g = green(race['raw'])
    for c in race['roster']:
        if race['roster'][c].get('safetyCar'):         # the safety car is no racing car (as offtrack.py and moments.py)
            continue
        p = w(c)
        if p is None:
            continue
        t = np.arange(max(g, p[0][0]), p[0][-1], .2)
        if len(t) < 10:
            continue
        m = np.interp(t, *p)
        v = np.r_[np.diff(m) / .2, 0] * 3.6
        each, lane = t[::5], np.zeros(len(t[::5]), bool)         # once a second: in the pit lane?
        for a, b in pitstops.lane(race).get(c, ()):
            lane |= (each >= a) & (each < b)
        lane = lane.repeat(5)[:len(t)]
        ok = ~lane & (v > 1) & (v < 450)
        out[c] = (t[ok], (m[ok] % w.len), v[ok])
    race['_speeds'] = out
    return out


def group(race, c):
    """The class a car raced in: rF2's results file (e.g. GT3), else the car model (user 2026-12-20: Le Mans,
    every GT3 model is its own 'class' in the replay)."""
    r = (race.get('results') or {}).get(c) or {}
    return r.get('group') or race['roster'].get(c, {}).get('carClass') or ''


def _class(race, c):
    """The class a car is compared with: its class, or the whole field when a class has fewer than 3 cars."""
    cls = [group(race, k) for k, x in race['roster'].items() if not x.get('safetyCar')]
    g = group(race, c)
    return g if cls.count(g) >= 3 else ''


def usual(race, studio):
    """{class: array of the median km/h of its cars, per ZONES['step'] m of the lap}."""
    if '_usual' in race:
        return race['_usual']
    w, sp = studio.moments.way(race), _speeds(race, studio)
    out = {}
    if not w:
        return out
    n = int(w.len // ZONES['step']) + 1
    by = defaultdict(list)
    for c, (t, d, v) in sp.items():
        by[_class(race, c)].append((d, v))
    for g, lst in by.items():
        d = np.concatenate([x[0] for x in lst]); v = np.concatenate([x[1] for x in lst])
        k = (d // ZONES['step']).astype(int)
        ok = (k >= 0) & (k < n)
        k, v = k[ok], v[ok]
        by_piece = np.split(v[np.argsort(k, kind='stable')], np.cumsum(np.bincount(k, minlength=n))[:-1])      # sorted once, then cut per piece of the lap
        med = np.array([np.median(x) if len(x) else np.nan for x in by_piece])
        ok = ~np.isnan(med)
        med = np.interp(np.arange(n), np.flatnonzero(ok), med[ok], period=n) if ok.sum() > 2 else med
        out[g] = np.convolve(np.r_[med[-1:], med, med[:1]], np.ones(3) / 3, 'valid')
    race['_usual'] = out
    return out


def braking_zones(race, studio):
    """{class: [(from m, to m, km/h at the start, km/h at the end)]}, round the line too."""
    if '_zones' in race:                                # worked out once per race, as usual()
        return race['_zones']
    w, out = studio.moments.way(race), {}
    for g, med in usual(race, studio).items():
        n, st, zs = len(med), ZONES['step'], []
        top = int(np.argmax(med))                       # begin at the fastest place: no zone is cut by the line
        m = np.r_[med[top:], med[:top]]
        i = 0
        while i < n - 1:
            if m[i + 1] < m[i]:
                j = i
                while j < n - 1 and m[j + 1] <= m[j] + .5:
                    j += 1
                if m[i] - m[j] >= ZONES['drop']:
                    zs.append((((i + top) * st) % w.len, ((j + top) * st) % w.len, float(m[i]), float(m[j])))
                i = j + 1
            else:
                i += 1
        out[g] = sorted(zs)
    race['_zones'] = out
    return out


def phase(race, studio, car, d):
    """Where a pass at lap distance d is against the braking zones of the car's class."""
    w = studio.moments.way(race)
    zs = braking_zones(race, studio).get(_class(race, car), [])
    if not w or not zs:
        return None
    L = w.len
    for a, b, va, vb in zs:
        if (d - a) % L <= (b - a) % L:
            return 'in the braking zone (%.0f > %.0f km/h)' % (va, vb)
    for a, b, va, vb in zs:
        if (a - d) % L <= ZONES['before']:
            return 'done before the braking zone (%.0f m before it)' % ((a - d) % L)
    for a, b, va, vb in zs:
        if (d - b) % L <= ZONES['corner']:
            return 'in the corner after the braking zone'
    for a, b, va, vb in zs:
        if (d - b) % L <= ZONES['exit']:
            return 'on the exit of the corner'
    return 'away from the braking zones'


def slow_downs(race, events, studio):
    """'slow down': a car much slower than its class usually is at that place, for a while."""
    w, out, us = studio.moments.way(race), [], usual(race, studio)
    if not w:
        return out
    name = lambda c, t: drivers.at(race, c, t)
    for c, (t, d, v) in _speeds(race, studio).items():
        med = us.get(_class(race, c))
        if med is None:
            continue
        ref = med[np.clip((d // ZONES['step']).astype(int), 0, len(med) - 1)]
        slow = v < ref * (1 - SLOW['slower'] / 100)
        g = green(race['raw'])
        line = sorted(et for et, l, ln, el in race['raw']['cross'].get(c, ()) if ln == 0 and et > g)
        if SLOW['skip laps']:
            slow &= t > (line[SLOW['skip laps'] - 1] if len(line) >= SLOW['skip laps'] else 1e18)
        for e in events:                                  # leaving the pits: the pit lane speed and the exit are no slow down
            if e['kind'] == 'pit stop' and e['car'] == c and (e.get('stop') or {}).get('out'):
                o = e['stop']['out']
                slow &= ~((t >= o - 1) & (t <= o + SLOW['after pits']))
        idx = np.flatnonzero(slow)
        if not len(idx):
            continue
        runs, a = [], idx[0]
        for p, q in zip(idx, idx[1:]):
            if t[q] - t[p] > SLOW['join']:
                runs.append((a, p)); a = q
        runs.append((a, idx[-1]))
        for a, b in runs:
            if t[b] - t[a] < SLOW['for']:
                continue
            k = a + int(np.argmin(v[a:b + 1] / ref[a:b + 1]))
            out.append(dict(t=float(t[a]), kind='slow down', car=c, other=None, dur=float(t[b] - t[a]),
                            text='%s slows down: %.0f km/h where the class usually does %.0f, for %.1f s' % (name(c, t[a]), v[k], ref[k], t[b] - t[a]),
                            raw='speed from the positions; usual = median of the class at %.0f m of the lap' % d[k], proven=True))
    return out


REJOIN = {
    'then': 20.0,          # s after a close rejoin: a pass between the same two cars then is told with it
}


def rejoin_after(race, events):
    """A close rejoin, and what came of it: the other car passed him (or he passed it) within REJOIN['then'] s
    (user 2026-12-20: a car 'rejoined 1.1 s ahead' of another, which passed it 1.7 s later at the pit exit)."""
    name = lambda c, t: drivers.at(race, c, t)
    for e in events:
        if e['kind'] != 'close rejoin' or e.get('other') is None:
            continue
        p = next((q for q in events if q['kind'] == 'pass' and {q['car'], q.get('other')} == {e['car'], e['other']}
                  and e['t'] <= q['t'] <= e['t'] + REJOIN['then']), None)
        if p:
            e['then'] = dict(t=p['t'], car=p['car'])
            e['text'] += '; %s then passes %s %.1f s later, as %s' % (
                name(p['car'], p['t']), name(p['other'], p['t']), p['t'] - e['t'],
                'he comes out of the pits' if p['other'] == e['car'] else 'the other leaves the pits')
    return events


def more(race, events, studio):
    """Add, change or take out events after events(). Standard: what came of close rejoins, the slow downs;
    then the events of cars that are out of the race go."""
    events = rejoin_after(race, events)
    new = slow_downs(race, events, studio)
    for e in new:
        e['lap'] = lap_at(race, e['car'], e['t'])
        s = green(race['raw'])
        e['clock'] = clock(e['t'] - s) if e['t'] >= s else '-' + clock(s - e['t'])
    # No events of a car that is out of the race, until it is back (user 2026-12-27).
    return sorted(studio.moments.once_out(race, events + new), key=lambda e: e['t'])


def pass_how(race, events, studio):
    """How each pass happened (studio.passinfo.how), and where it was against the braking zones."""
    out = studio.passinfo.how(race, events)
    w = studio.moments.way(race)
    by = {e.get('id', n): e for n, e in enumerate(events)}
    for i, info in out.items():
        e = by.get(i)
        d = w.where(e['car'], info['at']) if e and w else None
        if d is not None:
            info['phase'] = phase(race, studio, e['car'], d % w.len)
    return out


def busy(events, studio):
    return studio.passinfo.busy(events)
