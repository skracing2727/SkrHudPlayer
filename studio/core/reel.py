"""Clips of the reel that overlap, played as one.

Two events become one clip when their clips overlap in time AND their cars are
close: the same car is in both, or a car of one is within `near` metres of a
car of the other (straight line, from the replay's positions) at the moment of
either event."""
import math

LEAST = 5.0               # s: nothing is on screen for less (user, 12 Dec 2026); what does not fit gets its own clip
HAND = 1.0                # s the same for a list of cameras: times set by hand are kept (user, 21 Dec 2026)
LEAD, TAIL = 1.5, 1.5     # s an event is on screen before and after its moment, at least


def when(e):
    """The moment an event's clip is about: its own time, or for the second
    part of a pit stop (see main.py _parts) the car's return to the track."""
    return e.get('at', e['t'])


def _xz(race, cid, t):
    tr = race['raw']['track'].get(cid)
    if not tr or not len(tr):
        return None
    i = int(tr.col(0).searchsorted(t, 'right')) - 1
    if i < 0 or t - tr.col(0)[i] > 2:
        return None
    return float(tr.col(1)[i]), float(tr.col(2)[i])


def _cars(e):
    return {c for c in (e['car'], e.get('other')) if c is not None}


def close(race, e, f, near):
    a, b = _cars(e), _cars(f)
    if not a or not b:
        return not a and not b            # lights and start: no car in either
    if a & b:
        return True
    for t in (when(e), when(f)):
        pa, pb = ([p for p in (_xz(race, c, t) for c in s) if p] for s in (a, b))
        if any(math.dist(p, q) <= near for p in pa for q in pb):
            return True
    return False


def steady(shots, end, least=None):
    """Shots without one shorter than `least` (LEAST): the view before it stays on (the
    first one goes to the view after it)."""
    out = list(shots)
    while len(out) > 1:
        d = [y - x[0] for x, y in zip(out, [x[0] for x in out[1:]] + [end])]
        i = min(range(len(d)), key=d.__getitem__)
        if d[i] >= (LEAST if least is None else least) - .02:
            break
        if i:
            del out[i]
        else:
            out[1] = (out[0][0],) + tuple(out[1][1:])
            del out[0]
    return out


def turns(ev, a, b, each):
    """[start of each event's turn] in a clip from a to b, or None if they do
    not fit: every event is on screen at its own moment, for `each` seconds or
    more, and one after the other. Camera and comment both follow this."""
    each = max(each, LEAST)
    s = [a]
    for p, e in zip(ev, ev[1:]):
        lo, hi = max(s[-1] + each, when(p) + TAIL), when(e) - LEAD
        if lo > hi + .01:
            return None
        s.append(max(lo, min(hi, (when(p) + when(e)) / 2)))
    return s if len(ev) == 1 or (b - s[-1] >= each - .01 and b >= when(ev[-1])) else None


def groups(race, items, near, each=5):
    """items: [(event, start, end)]. Returns [dict(a, b, ev=[events])] in play
    order. Events only share a clip if each can have its own turn in it (see
    turns): the rest get a clip of their own, and the replay goes back for it.
    near None: nothing is merged. The first lap follows its own battles
    and a copy repeats its original on purpose: both stay apart."""
    out = []
    for e, a, b in sorted(items, key=lambda x: when(x[0])):
        base = (e['t'], e['kind'], e['car'], e.get('other'))
        g = dict(a=a, b=b, ev=[e], base={base})
        for h in list(out) if near is not None and e['kind'] != 'first lap' else ():
            if (h['ev'][0]['kind'] != 'first lap' and g['a'] <= h['b'] and g['b'] >= h['a'] and not g['base'] & h['base']
                    and turns(sorted(g['ev'] + h['ev'], key=when), min(g['a'], h['a']), max(g['b'], h['b']), each)
                    and any(close(race, x, e, near) for x in h['ev'])):
                out.remove(h)                 # two clips can become one through this event
                g = dict(a=min(g['a'], h['a']), b=max(g['b'], h['b']), base=g['base'] | h['base'],
                         ev=sorted(g['ev'] + h['ev'], key=when))
        out.append(g)
    return sorted(out, key=lambda g: (g['a'], when(g['ev'][0])))


def shots(g, each, cams, listed=lambda e: False):
    """The cameras of a clip. cams(event, from, to) -> [(from, slot, camera)]. Also
    returns [(from, event)]: which event is on screen. Both change together.
    listed(event): its cameras are a list with times of their own."""
    at = turns(g['ev'], g['a'], g['b'], each) or [g['a']]
    out = []
    for e, a, b in zip(g['ev'], at, at[1:] + [g['b']]):
        s = sorted(cams(e, a, b), key=lambda x: x[0])
        first = [x for x in s if x[0] <= a] or s[:1]
        out += steady([(a,) + tuple(first[-1][1:])] + [x for x in s if a < x[0] < b], b, HAND if listed(e) else None)
    return [x for i, x in enumerate(out) if not i or x[1:] != out[i - 1][1:]], list(zip(at, g['ev']))
