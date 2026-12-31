"""How a pass happened, from the recorded positions (raw['track'][car] = rows t, x, z)
and the track's AI path (race['tmap']): which side the passer was on, inside or
outside of the bend, on a straight or in a bend, braking or not, the nearest corner,
and when the passer was at the corner before (for the run-up). User 2026-12-18.

how() is called by the event rules (Standard.pass_how, for the text an AI gets)
and by the main window (for the cards); words(), code() and card() put its
answer in long, short and card words. busy() finds the busy spells.
Points in this file are map points: (x, -z) in m, as race['tmap']['points']
has them. Left is +, right is -."""
import json
import math
import os
import sys

import numpy as np

DATA = (os.path.dirname(sys.executable) if getattr(sys, 'frozen', False)
        else os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
CORNERS = os.path.join(DATA, 'corners.json')
MIRROR = 1           # rF2's world is left-handed: map points (x, -z) seen from above are mirrored, so left and right swap (checked
                     # 2026-12-18 on Mount Panorama: Hell Corner, The Cutting, Murray's = left, Griffins Bend = right)
BEND = 12.0          # degrees the path turns over 80 m (40 m each side) that make a bend, not a straight. Only for a word about a
                     # pass: it was never tried for finding where a straight begins and ends. Why 12 and 40: reason not found
BRAKE = 4.0          # m/s2 the passer slows down over the last 1.5 s that count as braking
BUSY_GAP = 8.0       # s between passes and contacts that make them one busy spell
RUN_MAX = 15.0       # s: a corner before that is further back is no run-up (a slow start, a pit exit)
BUSY_MIN = 3         # events in a busy spell


def usable(lst):
    """The corners of a track as Studio can use them, [(metres, name)]: what is no corner is left out (a file changed by hand)."""
    number = lambda x: isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)
    return [(x[0], str(x[1])) for x in lst if isinstance(x, list) and len(x) == 2 and number(x[0]) and (isinstance(x[1], str) or number(x[1]))] if isinstance(lst, list) else []


def corners(track):
    """[(metres along the lap, name)] of the track's corners as the user has them (corners.json), or []."""
    try:
        with open(CORNERS, encoding='utf-8') as f:
            return usable(json.load(f).get(track, []))
    except Exception:
        return []


class _Track:
    """The track and the cars' positions as arrays. P: map points of the AI path, D: the lap distance of each in m,
    L: a whole lap, rows: {car: rows of (t, x, z)}. Points are numbered k, distances are d."""
    def __init__(self, race):
        m = race.get('tmap') or {}
        self.P = np.array(m.get('points') or [], float)
        self.D = np.array(m.get('dist') or [], float)
        self.L = float(m.get('length') or 0)
        self.rows = {c: np.asarray(v, float) for c, v in (race['raw'].get('track') or {}).items() if len(v)}

    def pos(self, c, t):
        """The car's map point at t, or None when it has no positions there (1 s of grace)."""
        R = self.rows.get(c)
        if R is None or not len(R) or t < R[0, 0] - 1 or t > R[-1, 0] + 1:
            return None
        return float(np.interp(t, R[:, 0], R[:, 1])), -float(np.interp(t, R[:, 0], R[:, 2]))

    def speed(self, c, t, dt=.5):
        """m/s round t, from two positions dt seconds apart, or None."""
        a, b = self.pos(c, t - dt / 2), self.pos(c, t + dt / 2)
        return None if a is None or b is None else math.hypot(b[0] - a[0], b[1] - a[1]) / dt

    def near(self, x, y):
        """The number of the path point nearest to this map point."""
        return int(np.argmin(((self.P - (x, y)) ** 2).sum(1)))

    def at(self, d):
        """The number of the path point at lap distance d."""
        return int(np.argmin(np.abs(self.D - d % self.L))) if self.L else 0

    def across(self, x, y, k):
        """metres left (+) or right (-) of the path at point k."""
        a, b = self.P[k - 1], self.P[(k + 1) % len(self.P)]
        dx, dy = b - a
        n = math.hypot(dx, dy) or 1
        return -((x - self.P[k][0]) * -dy + (y - self.P[k][1]) * dx) / n * MIRROR

    def turn(self, k, span=40.0):
        """degrees the path turns round point k, + = to the left."""
        d = self.D[k]
        a, b, c = self.P[self.at(d - span)], self.P[k], self.P[self.at(d + span)]
        h1 = math.atan2(b[1] - a[1], b[0] - a[0])
        h2 = math.atan2(c[1] - b[1], c[0] - b[0])
        return -math.degrees((h2 - h1 + math.pi) % (2 * math.pi) - math.pi) * MIRROR


def moment(race, a, b, t):
    """The time at which the middle of car a goes past the middle of car b on the road, nearest to t
    (the moment of the pass event: rF2's order record, a median of 0.14 s later, 30 Dec 2026, 799 passes
    of 7 races); None when it cannot be told."""
    import moments
    w = moments.way(race)
    if not w:
        return None
    t0 = t - moments.LOOK[0]
    d = w.lead(a, b, t0, t + moments.LOOK[1])
    if d is None or len(d) < 10:
        return None
    d = d - w.len * np.round(np.median(d) / w.len)
    # d: metres a is in front, every 0.2 s from base on; between two samples a straight line
    k = np.flatnonzero((d[:-1] <= 0) & (d[1:] > 0))
    if not len(k):
        return None
    base = max(t0, w(a)[0][0], w(b)[0][0])
    i = int(k[np.argmin(np.abs(base + .2 * k - t))])          # the crossing nearest to rF2's moment
    return float(base + .2 * (i - d[i] / (d[i + 1] - d[i])))


def how(race, events, crn=None):
    """{event id: dict} for every pass between two known cars: side, across (m), bend ('straight',
    'left bend', 'right bend'), turn (degrees), speeds (km/h, 1.5 s before and at the pass, passer),
    braking (bool), corner (nearest name, metres to it), run (s since the passer was at the apex of
    the corner before), run_corner; at: when it happened on the road. Standard.pass_how adds phase.
    crn: the corners, None = as in corners.json. A straight that CrewChief named is in that list like a corner, so corner and
    run_corner can be one ("at the apex of Main Straight"). {} without a track map. A pass whose moment cannot be
    told is left out.
    The place here is that of the moment the cars were level. The Events list and the cards take the place at the event's own
    time (main.py, e['dist']), a median of 0.14 s later, so near the middle between two corners the names can differ.
    1.5 s for the speed before, 60 m for the corner before, 15 m for "at the apex": reason not found."""
    T = _Track(race)
    if not len(T.P) or not T.L:
        return {}
    crn = sorted(crn if crn is not None else corners(race.get('track')))
    out = {}
    for n, e in enumerate(events):
        e = dict(e, id=e.get('id', n))
        if e.get('kind') != 'pass' or e.get('car') is None or e.get('other') is None:
            continue
        a, b, t = e['car'], e['other'], e['t']
        t = moment(race, a, b, t)                      # the real moment on the road, not that of rF2's order record
        if t is None:
            continue
        pa, pb = T.pos(a, t), T.pos(b, t)
        if pa is None or pb is None:
            continue
        k = T.near(*pa)
        la, lb = T.across(*pa, k), T.across(*pb, k)
        tv = T.turn(k)
        bend = 'straight' if abs(tv) < BEND else ('left bend' if tv > 0 else 'right bend')
        left = la > lb
        # inside = the side the path turns to. On a straight there is no inside
        side = ('on the left' if left else 'on the right') if bend == 'straight' else (
            'inside' if left == (tv > 0) else 'outside')
        v0, v1 = T.speed(a, t - 1.5), T.speed(a, t)
        info = dict(at=round(t, 2), side=side, across=round(abs(la - lb), 1), bend=bend, turn=round(tv),
                    kmh=(round(v0 * 3.6) if v0 else None, round(v1 * 3.6) if v1 else None),
                    braking=bool(v0 and v1 and (v0 - v1) / 1.5 >= BRAKE))
        d = float(T.D[k])
        if crn:
            gap = lambda cd: min(abs(cd - d), T.L - abs(cd - d))
            cd, name = min(crn, key=lambda c: gap(c[0]))
            info['corner'], info['corner_m'] = name, round(gap(cd))
            back = [c for c in crn if (d - c[0]) % T.L > 60 and c[0] != cd]   # the corner before the pass's corner, 60 m or more behind
            pc = min(back, key=lambda c: (d - c[0]) % T.L) if back else None
            if pc:
                R = T.rows[a]
                i0 = max(0, np.searchsorted(R[:, 0], t - 60))
                i1 = np.searchsorted(R[:, 0], t - 1)
                best = None
                for i in range(i1 - 1, i0 - 1, -1):                 # back in time until the car is at that apex
                    kk = T.near(R[i, 1], -R[i, 2])
                    if abs((T.D[kk] - pc[0] + T.L / 2) % T.L - T.L / 2) < 15:
                        best = R[i, 0]
                        break
                if best is not None and t - best <= RUN_MAX:
                    info['run'], info['run_corner'] = round(t - best, 1), pc[1]
        out[e['id']] = info
    return out


def words(i):
    """'round the outside of a right bend, 4.1 m apart across the track, braking 182>141 km/h, nearest corner 2 Griffins Bend (20 m)'"""
    if not i:
        return ''
    s = ('round the %s of a %s' % (i['side'], i['bend']) if i['bend'] != 'straight'
         else 'on a straight, passer %s' % i['side'])
    s += ', %.1f m apart across the track' % i['across']
    v = i['kmh']
    if v[0] and v[1]:
        s += ', %s %d>%d km/h' % ('braking' if i['braking'] else 'speed', v[0], v[1])
    if i.get('phase'):
        s += ', ' + i['phase']
    if i.get('corner'):
        s += ', nearest corner %s (%d m)' % (i['corner'], i['corner_m'])
    if i.get('run') is not None:
        s += ', run-up: passer was at the apex of %s %.0f s before' % (i['run_corner'], i['run'])
    return s


def code(i):
    """short code: 'outR 4x br @2 run6': the side and the bend, metres apart, br = braking, the place against the braking
    zone, @ the first word of the corner's name (its number only when the name begins with one: 'Turn 3' gives '@Turn'),
    run = seconds since the corner before. The key for it is in directing.py."""
    if not i:
        return ''
    s = {'inside': 'in', 'outside': 'out', 'on the left': 'stL', 'on the right': 'stR'}[i['side']]
    if i['bend'] != 'straight':
        s += i['bend'][0].upper()
    s += ' %.0fx' % i['across']
    if i['braking']:
        s += ' br'
    # the phase by how its text begins (Standard.phase writes it). 'in the c' (corner) must be tried before 'in the'
    # (braking zone). Other words there = no sign here
    ph = i.get('phase') or ''
    s += {'in the': ' bz', 'done be': ' pre', 'in the c': ' cn', 'on the e': ' ex', 'away fr': ' free'}.get(next((k for k in ('in the c', 'in the', 'done be', 'on the e', 'away fr') if ph.startswith(k)), ''), '')
    if i.get('corner'):
        s += ' @' + i['corner'].split()[0]
    if i.get('run') is not None:
        s += ' run%.0f' % i['run']
    return s


def busy(events):
    """Busy spells: lists of passes and contacts, each within BUSY_GAP s of the one before, at least BUSY_MIN of them."""
    ev = sorted((e for e in events if e.get('kind') in ('pass', 'contact') and not e.get('copy')), key=lambda e: e['t'])
    out, cur = [], []
    for e in ev:
        if cur and e['t'] - cur[-1]['t'] > BUSY_GAP:
            if len(cur) >= BUSY_MIN:
                out.append(cur)
            cur = []
        cur.append(e)
    if len(cur) >= BUSY_MIN:
        out.append(cur)
    return out


def card(i):
    """a few words for a comment card: 'round the outside', 'under braking', 'on the straight', or ''.
    phase is only there when the event rules made i (Standard.pass_how). The one caller, Main.loaded, asks how() itself, so
    the two lines that look at the phase never apply to a card of today."""
    if not i:
        return ''
    ph = i.get('phase') or ''
    if i['side'] == 'outside':
        return 'round the outside'
    if ph.startswith('done before'):
        return 'before the braking zone'
    if ph.startswith('in the braking'):
        return 'under braking'
    if i['braking']:
        return 'under braking'
    if i['bend'] == 'straight':
        return 'on the straight'
    return 'on the inside'
