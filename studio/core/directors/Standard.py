"""Standard: by event weight.

The first lap and the finish (the winner at the line) go in first. Winners of
the other classes follow as long as the finish stays within FINISH of the
length, the largest class first: with six classes in a short race they had
taken half of the video. Then the events with the highest weight in the
filming style, earliest first, until the reel is full. Cameras are shared out
by the style's camera mix, or are the ones set per kind of event."""

FINISH = .2          # of the length: the most that the winners at the line may take together. The winner of the race always goes in


def winners(r, limit):
    """The winner of the race, and those of the other classes that there is room for."""
    cuts = r.finishes()
    size = lambda c: sum(r.group(x) == r.group(c['film']) for x in r.cars)
    out = cuts[:1]
    for c in sorted(cuts[1:], key=lambda c: -size(c)):
        if r.seconds(out + [c]) <= FINISH * limit:
            out.append(c)
    return sorted(out, key=lambda c: c['at'])


def direct(r):
    s = r.style
    limit = r.minutes * 60
    chosen, used, opening = [], 0.0, None            # chosen: (event, (from, to), score)
    if s['first lap', 'show'] and r.first_lap:
        opening = r.clip(r.first_lap)
        chosen.append((r.first_lap, opening, None))
        used = opening[1] - opening[0]

    finish = winners(r, limit)
    end = [(c['at'] - c['before'], c['at'] + c['after']) for c in finish]
    used += r.seconds(finish)

    # every event that may go in, best first
    wanted = []
    for e in r.events:
        weight = s.get((e['kind'], 'weight'), 0)
        if weight <= 0 or e['t'] < r.green:              # nothing of the warm-up lap
            continue
        if e['kind'] == 'pass' and s['pass', 'not in the first'] and e['t'] < r.green + s['pass', 'not in the first']:
            continue
        if e['kind'] == 'close rejoin' and not e.get('fight') and not s.get(('close rejoin', 'lapped cars too')):
            continue
        mine = bool(r.focus & {e['car'], e['other']})
        if r.focus and s['highlights', 'focus drivers'] == 'only' and not mine:
            continue
        score = weight * (s['highlights', 'focus boost'] if mine and s['highlights', 'focus drivers'] == 'boost' else 1)
        clip = r.clip(e)
        if opening and clip[0] < opening[1] and clip[1] > opening[0]:
            continue                                 # inside the first lap clip already
        if any(clip[0] < b and clip[1] > a for a, b in end):
            continue                                 # the winners have that time
        wanted.append((-score, e['t'] + 0.001 * (e.get('copy') or 0), e, clip, score))
    wanted.sort(key=lambda x: x[:2])

    for _, _, e, clip, score in wanted:
        length = r.seconds([e])
        joins = any(clip[0] <= b and clip[1] >= a and x['kind'] != 'first lap' and not r.same(x, e) and r.close(x, e)
                    for x, (a, b), _ in chosen)
        if joins:                                    # shares a clip: only what it adds counts
            length = r.seconds([c[0] for c in chosen] + [e] + finish) - used
        if used + length > limit:
            continue
        if not joins and any(clip[0] < b - min(length, b - a) / 2 and clip[1] > a + min(length, b - a) / 2
                             for x, (a, b), _ in chosen if not r.same(x, e)):
            continue                                 # overlaps a chosen clip by more than half
        chosen.append((e, clip, score))
        used += length

    cams = share_cameras(r, chosen)
    return [dict(event=e, score=score, camera=cams.get(e['id'])) for e, _, score in chosen] + finish


def share_cameras(r, chosen):
    """Cameras in proportion to the camera mix, in play order. A camera you
    set on an event yourself stays, and so does the first lap's."""
    owed, out = {}, {}
    for e, clip, _ in sorted(chosen, key=lambda x: x[1][0]):
        if e['kind'] == 'first lap' or r.own_camera(e):
            continue
        ok = [k for k, w in r.cameras.items() if w > 0 and (k != 'always behind' or e['kind'] == 'pass')]
        if 'car behind' in ok and e['kind'] != 'contact' and r.behind(e['car'], clip[0]) is None:
            ok.remove('car behind')
        if not ok:
            continue
        for k in ok:
            owed[k] = owed.get(k, 0) + r.cameras[k]
        k = max(ok, key=lambda k: owed[k])
        owed[k] -= sum(r.cameras[x] for x in ok)
        out[e['id']] = k
    return out
