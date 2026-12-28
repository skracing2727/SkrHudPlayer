"""Everyone: each driver who raced gets the same share of the video.

The start, then the best moments of every driver, spread over the race, and
the winner of each class at the line. Between the events: close fights, where
two cars crossed the line right behind each other. The next clip always goes to the driver
with the least time on screen so far. A pass can be filmed from the car that
passes or from the car that is passed, so both get their share."""
import math

# How good a moment is for the video. Change these to taste.
VALUE = {'contact': 8, 'wheel off': 8, 'wing off': 7, 'wall': 7, 'pass': 5, 'close fight': 4, 'side by side': 4, 'spin': 5, 'close rejoin': 4, 'pit swap': 3, 'retired': 6, 'rejoined': 4, 'pit stop': 2, 'off track': 0, 'slide': 0}
FIRST_LAP = 45               # s of the first lap, if the style says "whole lap"
NEAR = 30                    # m: in a pass the cars are closer than this, else nobody sees a pass
APART = 300                  # s: a driver's own clips should be about this far apart
MIX = {'outside': 3, 'on board': 5, 'swing arm': 2, 'car behind': 3, 'always behind': 5}     # if the style has no camera mix


def direct(r):
    limit = r.minutes * 60
    least = r.style['highlights', 'shortest view']
    cuts, spans = [], []
    time = {c: 0.0 for c in r.cars}                  # on screen so far
    mine = {c: [] for c in r.cars}                   # what each driver has: (when, kind)
    cams, pairs = {}, {}

    def add(cut, a, b, screen=None):
        cuts.append(cut)
        spans.append((a, b))
        for c, s in (screen or r.screen([cut])).items():
            if c in time:
                time[c] += s

    if r.first_lap and r.style['first lap', 'show']:
        e, n = r.first_lap, r.style['first lap', 'length'] or min(FIRST_LAP, r.minutes * 6)
        add(dict(event=e, before=5, after=n), e['t'] - 5, e['t'] + n)

    for c in r.finishes():                           # every class winner at the line
        add(c, c['at'] - c['before'], c['at'] + c['after'])

    # every moment each driver can be shown in
    can = {c: [] for c in r.cars}
    fights = [({q, p}, a, b) for q, p, a, b, _ in r.battles()]
    for e in r.events:
        v = VALUE.get(e['kind'])
        if v is None or e.get('copy') or e['t'] < r.green:
            continue
        if e['kind'] == 'pass':
            d = r.distance(e['car'], e['other'], e['t'])
            if d is None or d > NEAR or r.in_pits(e['car'], e['t']) or r.in_pits(e['other'], e['t']):
                continue
            p = r.place(e['car'], e['t'] + 1) or 99
            v += 4 if p == 1 else 2 if p <= 3 else 0
            if any(two == {e['car'], e['other']} and a <= (e['lap'] or 0) <= b + 1 for two, a, b in fights):
                v += 1.5                             # part of a long fight
        if e['kind'] == 'off track':
            v += min(e.get('off') or 0, 8) / 3
        for c in {e['car'], e['other']} & set(can):
            can[c].append((v, e))

    for m in close_fights(r):
        for c in (m['car'], m['other']):
            can[c].append((VALUE['close fight'] + (2 if m['place'] <= 3 else 0), m))

    total = r.seconds(cuts)
    still = set(r.cars)
    while still:
        car = min(still, key=lambda c: (time[c], c))
        best = None
        for v, e in can[car]:
            stop = e.get('stop') or {}
            back = stop.get('out') or stop.get('go')
            part = 'out' if e['kind'] == 'pit stop' and back and r.style['pit stop', 'two clips'] else None
            if part:
                a, b = back - r.style['pit stop', 'rejoin before'], back + r.style['pit stop', 'rejoin after']
                b = max(b, a + least)
            elif e['kind'] == 'side by side':          # the whole time they are alongside, and a little after
                a, b = e['t'] - 5, max(e['t'] + 5, e.get('end', e['t']) + 3)
            else:
                a, b = e['t'] - 5, e['t'] + (7 if e['kind'] in ('contact', 'wall', 'wheel off', 'wing off') else 5)
            if b - a > limit - total or b > r.length or any(x < b and a < y for x, y in spans):
                continue
            v -= 4 * sum(math.exp(-abs(a - x) / APART) for x, _ in mine[car])           # not all at the same time
            v -= 1.5 * sum(k == e['kind'] for _, k in mine[car])                        # not always the same thing
            v -= pairs.get(frozenset((e['car'], e['other'])), 0)                        # nor the same two cars
            if best is None or v > best[0]:
                best = v, e, part, a, b
        if best is None:
            still.discard(car)                       # nothing left for this driver that fits
            continue
        v, e, part, a, b = best
        cut = dict(event=e, score=round(v, 1))
        if part:
            cut['part'] = part
        elif e['kind'] == 'close fight':             # from the car behind you see the other one; the car ahead is shown from outside
            cut = dict(at=e['t'], film=car, before=5, after=5, camera='on board' if car == e['car'] else 'swing arm' if len(cuts) % 2 else 'outside',
                       title=e['text'], comment=e['text'], score=round(v, 1))
        else:
            cut.update(before=e['t'] - a, after=b - e['t'], film=car, camera=camera(r, e, car, a, cams))
        screen = r.screen([cut])
        if not part and screen.get(car, 0) < least - .1:     # that camera shows somebody else: film this driver
            cut['camera'] = 'on board'
            screen = r.screen([cut])
        add(cut, a, b, screen)
        total += b - a
        mine[car].append((a, e['kind']))
        two = frozenset((e['car'], e['other']))
        pairs[two] = pairs.get(two, 0) + 1
        for c in can:
            can[c] = [x for x in can[c] if x[1]['id'] != e['id']]

    show = r.screen(cuts)
    print('%d clips, %.1f minutes. On screen:' % (len(cuts), r.seconds(cuts) / 60))
    for c in sorted(r.cars, key=lambda c: -show.get(c, 0)):
        print('%4.0f s  %s' % (show.get(c, 0), r.label(c)))
    return cuts


def close_fights(r):
    """Moments for the long fights: per fight the closest crossing of the finish
    line in every 5 laps, as the two cars cross it."""
    out = []
    for behind, ahead, first, last, _ in r.battles():
        p, q = r.laps(ahead), r.laps(behind)
        for n in range(first, last + 1, 5):
            near = [(q[k - 1][0] - p[k - 1][0], q[k - 1][0]) for k in range(n, min(n + 5, last + 1))]
            gap, t = min(near)
            d = r.distance(behind, ahead, t)
            if d is None or d > 80 or (r.speed(behind, t) or 0) < 60 or r.in_pits(behind, t) or r.in_pits(ahead, t):
                continue
            out.append(dict(id=('fight', behind, n), kind='close fight', t=t, car=behind, other=ahead, place=r.place(ahead, t) or 99,
                            text='%s, %.2f s behind %s' % (r.name(behind), gap, r.name(ahead))))
    return out


def camera(r, e, car, t, used):
    """The next camera by the mix, of those that can show this driver."""
    mix = r.cameras if any(r.cameras.values()) else MIX
    ok = [k for k, w in mix.items() if w > 0]
    if e['kind'] != 'pass' and 'always behind' in ok:
        ok.remove('always behind')
    if 'car behind' in ok:
        ok.remove('car behind')                      # it shows the name of the car behind, not this driver's
    if not ok:
        ok = ['outside']
    k = min(ok, key=lambda k: (used.get(k, 0) + 1) / (mix.get(k) or 1))
    used[k] = used.get(k, 0) + 1
    return k
