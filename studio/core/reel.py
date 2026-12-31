"""Clips of the reel that overlap, played as one.

Two events become one clip when their clips overlap in time AND their cars are
close: the same car is in both, or a car of one is within `near` metres of a
car of the other (straight line, from the replay's positions) at the moment of
either event.

What goes in and out (all times are seconds in the replay):
  groups()  events with their clips -> the clips of the video, in play order
  shots()   one clip -> its cameras, and which event is on screen from when
No clip and no event is ever dropped to save time: what does not fit in one clip plays in
its own, and the replay jumps back for it (user, 12 Dec 2026).
Used by app/main.py (_reel_groups, _clip_shots, _plan) and, for the merge rule, by
directing.py. Afterwards core/tvcuts.py moves starts, ends and changes of camera a little,
away from the moments at which rF2 changes its own TV camera."""
import math

# LEAST, LEAD and TAIL here are only the start values: main.py _read_style puts those of the filming style in
# use in their place ([highlights] shortest view, time before event, time after event). So read them as
# reel.LEAST when you need them, never with "from reel import LEAST" or as a default argument. HAND is fixed.
LEAST = 5.0               # s: nothing is on screen for less (user, 12 Dec 2026); what does not fit gets its own clip
HAND = 1.0                # s the same for a list of cameras: times set by hand are kept (user, 21 Dec 2026)
LEAD, TAIL = 1.5, 1.5     # s between the moment of an event and the change to or from its neighbour in the clip, at least.
                          # At the two ends of the clip turns() does not check this


def when(e):
    """The moment an event's clip is about: its own time, or for the second
    part of a pit stop (see main.py _parts) the car's return to the track."""
    return e.get('at', e['t'])


def _xz(race, cid, t):
    """(x, z) of a car: its last recorded position at or before t, or None when that is over 2 s old."""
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
    """May these two events share a clip? The same car in both, or two of their cars within `near`
    metres at the moment of either event. Two events without a car (lights, start): yes."""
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
    first one goes to the view after it). shots: [(from, slot, camera)] in time order, end: when
    the last one ends. The shortest goes first, then all lengths are looked at again. .02 s of
    room for rounding. One shot always stays, however short the clip is."""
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
    # lo: the event before has had its time and its moment is TAIL s ago. hi: LEAD s before the moment of this
    # one. The change is halfway between the two moments when that is allowed. So two events less than
    # LEAD + TAIL (3 s) apart never share a clip, also a contact and the pass that comes of it.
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
    and a copy repeats its original on purpose: both stay apart.
    start and end come from the filming style, the script or the user (main.py _parts).
    each: seconds the comment bar of the overlay keeps a comment, so that every event has time
    to be read. The clips are sorted by their start: one that begins earlier plays first, and
    for one that overlaps it the replay goes back."""
    out = []
    for e, a, b in sorted(items, key=lambda x: when(x[0])):
        # base: the event without its copy number, so that a copy never shares a clip with its original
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
    listed(event): its cameras are a list with times of their own.
    g: a clip of groups(). slot None = no car to go to. Two equal views in a row become one."""
    # a clip from groups() always has its turns; if a moved start or end ever broke them, only the first event is shown
    at = turns(g['ev'], g['a'], g['b'], each) or [g['a']]
    out = []
    for e, a, b in zip(g['ev'], at, at[1:] + [g['b']]):
        s = sorted(cams(e, a, b), key=lambda x: x[0])
        # the view that is on when this event's turn begins, then the ones that begin during it
        first = [x for x in s if x[0] <= a] or s[:1]
        out += steady([(a,) + tuple(first[-1][1:])] + [x for x in s if a < x[0] < b], b, HAND if listed(e) else None)
    return [x for i, x in enumerate(out) if not i or x[1:] != out[i - 1][1:]], list(zip(at, g['ev']))
