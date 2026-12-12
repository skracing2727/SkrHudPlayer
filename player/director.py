# Plays a race in rF2's replay by itself, cutting from car to car and camera
# to camera, from one of two reels:
#
# HIGHLIGHTS, made here from the race events the page lists (see race_events
# in hudplayer.py), back to back, shot the way a TV director would:
#
#   no pass   from outside, on the trackside cameras, once.
#   a pass    from outside first; then again from the cockpit of the car
#             making the pass, cutting to the cockpit of the car being
#             passed the moment the two are alongside -- the attacker
#             filling its mirrors, then going by.
#
#   Moments that overlap play as one: a battle with three passes in it runs
#   once from outside, cutting from car to car, and once from the cockpits,
#   instead of jumping back for each.
#
# A DIRECTOR'S CUT, a file of shots written for one race -- by Claude from
# directorcut.py's summary of it, or by hand -- saved next to the recording
# (or replay) as <same name>.cut.json:
#
#   {"title": "...",
#    "shots": [{"from": 105.8, "to": 116.8, "note": "Driver A takes P4",
#               "slow": false,
#               "cuts": [{"at": 105.8, "camera": "trackside", "car": 9},
#                        {"at": 108.8, "camera": "cockpit", "car": "Tocino Veloz",
#                         "note": "..."}]}, ...]}
#
#   Times are the replay's own clock (session seconds, as the page's event
#   list and directorcut.py show them). A car is its slot number or its
#   driver's name; camera one of CAMERAS below; either left out stays as it
#   was. "slow" plays the shot at rF2's slow motion, an eighth of real time.
#
# Either way it runs HERE, in the player, not in the page. A page is a
# browser tab, and a browser slows the timers of a tab that is not in front
# to once a second, then once a minute: a director living in the Chrome tab
# would stall the moment you looked at OBS. The page only starts it, stops it
# and shows how far it has got (in /clock's answer).
#
# It drives the game through exporter.rf2_remote, the same calls the remote
# buttons make, and watches the game's clock to know when a shot is over. If
# the clock does something it did not ask for -- jumps, runs backwards --
# somebody took the controls, in the game or on the page, and it stops
# rather than fight them. A pause is waited out.
import json
import os
import sys
import threading
import time

# How long to stay on after each kind of moment, in seconds.
AFTER = {'pass': 6.0, 'drop': 12.0, 'slow': 10.0, 'pit': 18.0, 'pen': 6.0,
         'fast': 3.0, 'inv': 4.0, 'dnf': 8.0, 'start': 25.0, 'finish': 12.0,
         'fcy': 10.0, 'off': 6.0, 'battle': 20.0, 'contact': 8.0, 'wall': 8.0, 'damage': 8.0, 'restart': 15.0, 'touch': 6.0,
         'splash': 1.0, 'endcard': 80.0}   # endcard: set to the field's outro in set_race
# A fastest lap is logged as the car crosses the line, so start in time to
# see the end of the lap rather than five seconds of it.
# The start from 75 s before the green flag: the page's splash (15 s) and
# starting grid (30 s) cards, then the cars on the grid, then the lights.
LEAD_AT_LEAST = {'fast': 15.0, 'restart': 10.0, 'start': 75.0}
OUTRO = 80.0          # after the last car's flag: results and end card (see card_times)
# The page's cards (hud_template.html, CARD_*): the grid and the result are
# 10 cars a page, 20 s a page; the splash shows for 15 s before the grid,
# the cars on the grid for 30 s after it; the end card for 35 s after the
# result. So the start begins, and the outro lasts, as long as the field
# needs.
CARD_PER, CARD_PAGE_S, CARD_SPLASH_S, CARD_GRID_TO, CARD_END_S = 10, 20.0, 15.0, 30.0, 35.0


def card_times(cars):
    """(seconds before the green flag the start begins, outro length) for
    a field of `cars`."""
    pages = max(1, -(-int(cars or 0) // CARD_PER))
    return (CARD_SPLASH_S + pages * CARD_PAGE_S + CARD_GRID_TO,
            pages * CARD_PAGE_S + CARD_END_S)


def _start_for(e, lead, events):
    """When the shot of event e starts: lead s before it (more for some
    kinds) -- except a penalty for speeding in the pit lane, whose offence
    is the drive down the lane just before it: from where the car moved
    off its box (or, caught on the way in, from the lane entry)."""
    at = e[0] - max(lead, _lead_at_least(e[1]))
    if e[1] == 'endcard':
        if len(e) > 6 and e[6] == 'nofinish':
            return e[0]                  # no finish: the recording's last seconds
        # Straight on from the winner's finish clip, not back over it.
        return e[0] + AFTER['finish']
    if e[1] == 'finish' and e[2] is not None:
        at = min(at, e[0] - winner_before(e[2]))
    why = (e[7] or '') if e[1] == 'pen' and len(e) > 7 and isinstance(e[7], str) else ''
    if 'speed' in why.lower() and 'pit' in why.lower():
        for p in events:
            if p[1] != 'pit' or p[2] != e[2] or len(p) < 12:
                continue
            moved, out = p[10], p[11]
            if moved is not None and moved - 2 <= e[0] <= (out if out is not None else moved + 40) + 10:
                return min(at, moved - 1.0)
            if p[9] is not None and p[0] - 2 <= e[0] <= p[9] + 2:
                return min(at, p[0] - 3.0)
    return at


# The winner is seen from this part of their last lap before the flag
# (half a lap), or FINISH['before'] s if that is longer or the lap unknown.
FINISH_LAP_PART = 0.5


# Short bookends (the page's "Start & finish: short", set for reels of up to
# 10 minutes): the start from SHORT_LEAD s before the green flag to
# SHORT_START s after it (no grid cards), the winner's last SHORT_WIN s, the
# podium only over the line, and no results-card outro.
BOOKENDS = {'short': False}
# Every car over the line even when short (2026-12-06, user: "not everyone
# passing the line was shown"): the podium cap is off.
SHORT_LEAD, SHORT_START, SHORT_WIN, SHORT_PODIUM = 10.0, 60.0, 20.0, 999


def set_bookends(v):
    BOOKENDS['short'] = (v == 'short')


def winner_before(car):
    if BOOKENDS['short']:
        return max(FINISH['before'], SHORT_WIN)
    lap = (RACE.get('lastlap') or {}).get(car)
    return max(FINISH['before'], lap * FINISH_LAP_PART) if lap else FINISH['before']


def _lead_at_least(kind):
    # The opening splash pick: the whole run of cards before the green,
    # whatever the start-and-finish setting.
    if kind == 'splash':
        return card_times(RACE.get('cars'))[0]
    if kind == 'start' and BOOKENDS['short']:
        return SHORT_LEAD
    if kind == 'start':
        return card_times(RACE.get('cars'))[0]
    return LEAD_AT_LEAST.get(kind, 0.0)
# What each camera kind asks rF2 for: type, and "advance" -- as rF2's own
# control panel sends them. The cockpit is the driver's own view; advance
# on, the same type is the on-board camera instead. Trackside without
# advance is what the panel's per-driver Trackside button sends, the one a
# broadcaster cuts to a car with. A camera with advance on would step on to
# the next one if asked for again, so those are only sent on a change.
CAMERAS = {'trackside': ('SCV_TRACKSIDE', False),
           'cockpit': ('SCV_COCKPIT', False),
           'onboard': ('SCV_COCKPIT', True),
           'nose': ('SCV_NOSECAM', False),
           'swingman': ('SCV_SWINGMAN', True),
           'carcam': ('SCV_ONBOARD000', False)}
# The page's filter groups, as event kinds.
GROUPS = {'pass': ('pass',), 'drop': ('drop', 'slow'), 'pit': ('pit', 'swap'),
          'pen': ('pen',), 'fast': ('fast',), 'inv': ('inv',), 'off': ('off',), 'battle': ('battle',),
          'contact': ('contact', 'wall'), 'touch': ('touch',), 'damage': ('damage',),
          'flag': ('start', 'finish', 'fcy', 'dnf', 'restart', 'splash', 'endcard')}
MERGE_GAP = 2.0       # moments this close become one highlight, no jump back
MAX_HIGHLIGHT = 40.0  # ...up to this long: a busy first lap is several, not
                      # one that never ends
SETTLE = 3.0          # at least this long on one car before cutting away
SEEN = 2.0            # nor away from a moment until this long after it;
                      # and no attacker's cockpit for less than this
CUT_SUFFIX = '.cut.json'

# A reel is [(n, shot), ...]: n counts what the page shows ("3 of 12"), a
# shot is {'start', 'end', 'phase', 'slow', 'note', 'cuts'}, and a cut is
# (at, car, event index, camera kind, note) -- car and camera None for a cut
# that only moves the status on.


# ---------------------------------------------------------------- highlights

PIT_BEFORE_STOP = 5.0  # s of the car arriving at its box
PIT_STOPPED = 5.0      # s of the car standing still before cutting away
PIT_BEFORE_GO = 0.0    # s before it moves off that the second part starts
PIT_GOING = 15.0       # s from moving off: down the pit lane and back on track


# The finish, set from the page: every car taking the flag, each from
# 'before' s ahead of its line crossing to 'after' s past it.
FINISH = {'every': True, 'before': 5.0, 'after': 3.0, 'rewind': True}
# The page's battle gap: only the battles worked out for it count (e[8]).
BATTLE = {'gap': 0.3, 'min': 8.0, 'join': 10.0}


def set_battle_gap(v, least=None, join=None):
    for k, x in (('gap', v), ('min', least), ('join', join)):
        if x is None:
            continue
        try:
            BATTLE[k] = round(float(x), 1)
        except (TypeError, ValueError):
            pass


def _battle_ok(e):
    if e[1] != 'battle' or len(e) < 9:
        return True
    return (abs(e[8] - BATTLE['gap']) < 0.01
            and (len(e) < 11 or (abs(e[9] - BATTLE['min']) < 0.01 and abs(e[10] - BATTLE['join']) < 0.01)))


def set_finish(opts):
    if isinstance(opts, dict):
        FINISH['every'] = bool(opts.get('every', FINISH['every']))
        FINISH['rewind'] = bool(opts.get('rewind', FINISH['rewind']))
        for k in ('before', 'after'):
            try:
                FINISH[k] = max(0.0, min(30.0, float(opts.get(k, FINISH[k]))))
            except (TypeError, ValueError):
                pass


PIT_CUT_EARLY = 2.0   # s: cut away this long before a car shows as in the pits


def _other_on_track(t, car):
    """During the finish: the highest placed car other than car still out on
    track AND still racing to the line -- a car already on its slowing-down
    lap is only shown once everyone has crossed (the closing shot)."""
    done = {c for ft, c in RACE.get('finishes', []) if ft <= t}
    for c, _, out in _order_at(t):
        if not out and c != car and c not in done:
            return c
    return None


def _hold_until(car, crossed, after):
    """How long to stay on a car after its line: FINISH['after'] s, cut short
    the moment it is in the pits or the garage (a driver quitting straight
    after the flag) -- never a shot of a car in the pit lane."""
    t = crossed + 0.5
    while t < crossed + after:
        if any(c == car and out for c, _, out in _order_at(t)):
            # Well before it: the pit status is sampled once a second, and
            # a garage teleport must never reach the screen.
            return max(crossed + 0.2, t - PIT_CUT_EARLY)
        t += 0.5
    return crossed + after


# Cars crossing within this many seconds of the car ahead are filmed in one
# shot, on the first of them, held until the last is over (2026-12-04).
FINISH_GROUP = 3.0


def _finishers(et, car):
    """[(cut at, car, crossing)] for every car taking the flag from the
    winner (car, at et) on. Each from FINISH['before'] s ahead of its
    crossing, held FINISH['after'] s past it -- unless the next car is
    closer behind than that, when the cut to it comes as soon as the car
    on screen crosses. Cars within FINISH_GROUP s of the car ahead share
    the shot of the first of them."""
    before, after = FINISH['before'], FINISH['after']
    out = [(et - winner_before(car), car, et)]
    last = et                            # when the car on screen crossed
    prev = et                            # when the car just ahead crossed
    seen = 1
    for t, c in RACE.get('finishes', []):
        if t <= et or c == car:
            continue
        seen += 1
        if BOOKENDS['short'] and seen > SHORT_PODIUM:
            break
        if t - prev < FINISH_GROUP:
            # Within FINISH_GROUP s of the car ahead: in the same shot,
            # which stays on the group's leader until this one is over the
            # line too (a chain: each within 3 s of the one before). The
            # entry's crossing becomes this car's, so the shot runs on.
            prev = last = t
            out[-1] = (out[-1][0], out[-1][1], t)
            continue
        hold = _hold_until(out[-1][1], last, after) - last
        if t - last < hold:
            # Closer behind than the hold: straight to it as the car on
            # screen crosses -- its own line is what is left to see.
            at = last + 0.2
        else:
            at = max(t - before, last + hold)
            if hold < after and at > last + hold + 0.5:
                # The car on screen went into the pits and the next one
                # is still a way off: the highest placed car out on track
                # meanwhile, not the pit lane.
                fill = _other_on_track(last + hold + PIT_CUT_EARLY, out[-1][1])
                if fill is not None:
                    out.append((last + hold, fill, last + hold))
        out.append((at, c, t))
        prev = last = t
    # The last car over the line, likewise.
    hold = _hold_until(out[-1][1], last, after) - last
    if hold < after:
        fill = _other_on_track(last + hold + PIT_CUT_EARLY, out[-1][1])
        if fill is not None:
            out.append((last + hold, fill, last + hold))
    return out


def event_lengths(events, lead):
    """How long each event is on screen as the director plays it, in whole
    seconds, by index -- for the commentator: how long there is to talk."""
    out = [0] * len(events)
    first, last = {}, {}
    for i, a, b, _ in _spans(events, range(len(events)), lead):
        first[i] = min(first.get(i, a), a)
        last[i] = max(last.get(i, b), b)
    for i in first:
        out[i] = int(round(last[i] - first[i]))
    return out


LOSS_OFF_BEFORE = 20.0   # s: an off this long before a time loss caused it
LOSS_OFF_STAY = 10.0     # s on a car that went off and lost time, from the off


def _spans(events, picked, lead):
    """(event, from, to, moment) per picked event, in time order. A pit stop
    with its times known is only its rejoin: from moving off, out of the
    lane and back on track."""
    out = []
    # The passes, by pair of cars, looked up once: searching the whole list
    # for every battle was a list-squared job -- minutes, on a long race.
    passes, offs = {}, {}
    for x in events:
        if x[1] == 'pass':
            passes.setdefault(frozenset((x[2], x[3])), []).append(x[0])
        elif x[1] == 'off':
            offs.setdefault(x[2], []).append(x[0])
    for i in picked:
        e = events[i]
        et, kind = e[0], e[1]
        a = max(0.0, _start_for(e, lead, events))
        if kind == 'pit' and len(e) > 11 and e[9] is not None and e[10] is not None:
            # Only the rejoin: from moving off, down the lane and back on
            # track -- PIT_GOING s, and never cut before the lane exit.
            # Not to the lane exit any more: on Spa's long lane that held
            # one shot for 55-89 s (2026-12-05). The tyre panel shows the
            # stop's story from the moment the car stops.
            end = e[10] + PIT_GOING
            out.append((i, e[10] - PIT_BEFORE_GO, end, e[10]))
        elif kind in ('drop', 'slow') and any(
                et - LOSS_OFF_BEFORE <= t <= et + 5.0 for t in offs.get(e[2], ())):
            # Time lost going off: the shot starts before the car leaves
            # the track, so the off is seen, and stays LOSS_OFF_STAY s from
            # there -- a car crawling back or stopped on the grass is not
            # worth more than that.
            t = min(t for t in offs[e[2]] if et - LOSS_OFF_BEFORE <= t <= et + 5.0)
            out.append((i, max(0.0, t - lead), t + LOSS_OFF_STAY, t))
        elif kind == 'battle':
            # A fight that ends in a pass between the same two cars is told
            # to its end: up to and through the pass -- the last
            # MAX_HIGHLIGHT s of it when it ran longer. Cutting away from
            # side by side before the move is made is the worst cut there is.
            dur = e[6] if isinstance(e[6], (int, float)) else 0.0
            won = [t for t in passes.get(frozenset((e[2], e[3])), ())
                   if et <= t <= et + dur + 5.0]
            if won:
                end = max(won) + AFTER['pass']
                out.append((i, max(a, end - MAX_HIGHLIGHT), end, et))
            else:
                # As long as the fight, up to MAX_HIGHLIGHT.
                out.append((i, a, et + min(max(dur, 8.0), MAX_HIGHLIGHT - lead), et))
        elif kind == 'start' and first_lap_end(events) is not None:
            # The whole of the first lap, to the leader crossing the line.
            out.append((i, a, first_lap_end(events), et))
        else:
            # Never a clip shorter than the shortest shot.
            out.append((i, a, max(et + AFTER.get(kind, 6.0), a + MIN_SHOT), et))
    out.sort(key=lambda s: s[1])
    return out


# The start, in every race and every camera mode: the complete first lap,
# from the grid to the leader crossing the line FIRST_LAP_AFTER s later, the
# camera on whoever is running FIRST_LAP_PLACE -- a new car there is cut to
# once it has held the place FIRST_LAP_HOLD s (and the last car MIN_SHOT s).
FIRST_LAP_PLACE = 3
FIRST_LAP_AFTER = 5.0
FIRST_LAP_HOLD = 3.0


def first_lap_end(events):
    """When the first lap's highlight ends, or None when the recording does
    not have the leader completing lap 1 after the green flag."""
    start = next((e for e in events if e[1] == 'start'), None)
    t = RACE.get('lap1')
    if start is None or t is None or t <= start[0]:
        return None
    if BOOKENDS['short']:
        return min(t + FIRST_LAP_AFTER, start[0] + SHORT_START)
    return t + FIRST_LAP_AFTER


def first_lap_shot(h, events, cam):
    """The first lap as one shot on the car in FIRST_LAP_PLACE."""
    i = h['events'][0]
    s = _shot(h['start'], h['end'], 'outside')
    car = cand = None
    since = t = h['start']
    while t < h['end']:
        c = _by_place(t, FIRST_LAP_PLACE) or _by_place(t, 1)
        if c is not None and car is None:
            car = c
            s['cuts'].append((t, c, i, cam, None))
        elif c is not None and c != car:
            if c != cand:
                cand, since = c, t
            if t - since >= FIRST_LAP_HOLD and t - s['cuts'][-1][0] >= MIN_SHOT:
                car, cand = c, None
                s['cuts'].append((t, c, i, cam, None))
        else:
            cand = None
        t += 1.0
    if not s['cuts']:
        s['cuts'].append((h['start'], None, i, cam, None))
    return s


def _followed(shot, t):
    """The car on screen at t in a shot."""
    car = None
    for at, c, _, _, _ in shot['cuts']:
        if at > t:
            break
        car = c if c is not None else car
    return car


# Moments that concern the whole field: they join whatever overlaps them.
CONTEXT = ('start', 'fcy', 'restart')


def _stories(events, spans):
    """The spans as stories, in the order each starts: a story is one
    event, plus every overlapping event about the same car (a pass inside
    a battle, a spin after a contact, the two halves of a pit stop). Two
    things happening at once to different cars are two stories: the reel
    shows one to its end, then goes back in time for the other, rather
    than cutting between them halfway."""
    def cars(i):
        e = events[i]
        return {c for c in (e[2], e[3]) if c is not None}

    def yellow(i):
        # Pit stops under the same full-course yellow are ONE story, "the
        # field pits", told in time order -- not eight stops, eight rewinds.
        e = events[i]
        if e[1] != 'pit':
            return None
        for k, (a0, b0) in enumerate(RACE.get('fcy', [])):
            if a0 - 5.0 <= e[0] <= b0:
                return k
        return None
    stories = []                          # [{'spans', 'end', 'cars', 'ctx'}]
    for sp in spans:
        i, a, b, et = sp
        mine, ctx, yk = cars(i), events[i][1] in CONTEXT, yellow(i)
        # The other half of the same pit stop always belongs with it, and
        # so does every stop under the same yellow.
        # A pit stop is told on its own: nothing else joins it, and it joins
        # nothing (bar its own other half and stops under the same yellow).
        pit = events[i][1] == 'pit'
        hits = [st for st in stories if i in st['events']
                or (yk is not None and yk in st['yellow']) or (
                not pit and not st['pit'] and
                a <= st['end'] + MERGE_GAP and (ctx or st['ctx'] or (mine & st['cars'])))]
        if hits:
            st = hits[0]
            for o in hits[1:]:            # it ties two stories together
                st['spans'] += o['spans']
                st['cars'] |= o['cars']
                st['events'] |= o['events']
                st['ctx'] = st['ctx'] or o['ctx']
                st['yellow'] |= o['yellow']
                st['pit'] = st['pit'] or o['pit']
                st['end'] = max(st['end'], o['end'])
                stories.remove(o)
        else:
            st = {'spans': [], 'end': b, 'cars': set(), 'events': set(), 'ctx': False,
                  'yellow': set(), 'pit': False}
            stories.append(st)
        st['spans'].append(sp)
        st['cars'] |= mine
        st['events'].add(i)
        st['ctx'] = st['ctx'] or ctx
        if yk is not None:
            st['yellow'].add(yk)
        st['pit'] = st['pit'] or pit
        st['end'] = max(st['end'], b)
    stories.sort(key=lambda st: min(x[1] for x in st['spans']))
    return [sorted(st['spans'], key=lambda x: x[1]) for st in stories]


def highlights(events, picked, lead):
    """The picked events as highlights, [{'start', 'end', 'events':
    [index, ...]}]: each story (see _stories) told whole, its overlapping
    moments run together, before the next story starts -- which may mean
    going back in time."""
    res = []
    picked = _top_battles(events, picked)
    fl = None
    end = first_lap_end(events)
    st = next((i for i in picked if events[i][1] == 'start'), None)
    # The opening splash picked with the start: one clip, from the cards
    # straight on into the first lap (2026-12-05).
    sp = next((i for i in picked if events[i][1] == 'splash'), None)
    if st is not None and end is not None:
        a = max(0.0, _start_for(events[st], lead, events))
        if sp is not None:
            a = max(0.0, min(a, _start_for(events[sp], lead, events)))
            picked = [i for i in picked if i != sp]
        fl = {'start': a, 'end': end, 'events': [st], 'firstlap': True}
        seen = first_lap_shot(fl, events, 'trackside')
        # What happened to the car on screen during the lap was seen live;
        # the rest is shown after it, going back in time.
        picked = [i for i in picked if i != st and not (
            a <= events[i][0] <= end and _followed(seen, events[i][0]) in events[i][2:4])]
    for story in _stories(events, _spans(events, picked, lead)):
        res += _runs(story)
    if fl is not None:
        res.insert(0, fl)
    return _finish_last(events, res)


def _finish_last(events, res):
    """Nothing from before the flag after the finish (2026-12-06: an off
    at 32:11 played after the cars crossed the line). A highlight after
    the finish's that ends before the finish's own starts goes in ahead of
    it; one during the winner's last lap is dropped -- the finish shows it."""
    fi = next((k for k, h in enumerate(res)
               if any(events[i][1] == 'finish' for i in h['events'])), None)
    if fi is None:
        return res
    fin = res[fi]
    flag = min(events[i][0] for i in fin['events'] if events[i][1] == 'finish')
    before, after = res[:fi], []
    for h in res[fi + 1:]:
        if any(events[i][1] == 'endcard' for i in h['events']):
            after.append(h)
        elif max(events[i][0] for i in h['events']) < fin['start']:
            before.append(h)
        elif min(events[i][0] for i in h['events']) < flag:
            continue
        else:
            after.append(h)
    return before + [fin] + after


def _top_battles(events, picked):
    """Several battles at once: only the one highest up the order is
    kept. A battle overlapping one further up is dropped."""
    bs = [i for i in picked if events[i][1] == 'battle' and _battle_ok(events[i])]
    def span(e):
        return e[0], e[0] + (e[6] if isinstance(e[6], (int, float)) else 0.0)
    drop = set()
    for i in bs:
        a, b = span(events[i])
        pi = events[i][4] or 99
        for j in bs:
            if j == i:
                continue
            c, d = span(events[j])
            pj = events[j][4] or 99
            if c <= b and a <= d and (pj < pi or (pj == pi and j < i)):
                drop.add(i)
                break
    return [i for i in picked if i not in drop]


def _runs(spans):
    out = []
    for i, a, b, et in spans:
        if out and a <= out[-1]['end'] + MERGE_GAP:
            if b - out[-1]['start'] <= MAX_HIGHLIGHT:
                out[-1]['end'] = max(out[-1]['end'], b)
                out[-1]['events'].append(i)
                continue
            # Long enough already: the next one carries on from where it
            # ends, rather than going back over it for its lead-in.
            a = min(max(a, out[-1]['end']), et - 1.0)
            b = max(b, a + MIN_SHOT)
        out.append({'start': a, 'end': b, 'events': [i]})
    return out


def score(e, last_fast, late):
    """What a moment is worth showing, for choosing the best of a race to
    fill a reel of a given length. The start and the finish always go in;
    after them a pass for the lead, then for the podium, then the top six;
    a car losing places, more the more it loses and the higher it was; and
    so on down to a pit stop in the midfield."""
    kind, place, v = e[1], e[4] or 99, e[6] or 0
    if kind == 'start':
        return 1000
    if kind == 'finish':
        return 500
    if kind == 'pass':
        s = 30 if place == 1 else 20 if place <= 3 else 12 if place <= 6 else 6
        if e[6] and e[0] - e[6] >= 1.0:
            s += 4                        # side by side for a while first
        return s + (5 if e[0] >= late else 0)
    if kind == 'drop':
        return 8 + 3 * v + (10 if place - v <= 3 else 0)
    if kind == 'battle':
        return 4 + min(v or 0, 60) / 6 + (10 if place <= 3 else 4 if place <= 6 else 0)
    if kind == 'off':
        return 2 + min(v or 0, 10) / 2 + (6 if place <= 3 else 0)
    if kind == 'damage':
        if v == ['light damage']:            # a small knock, nothing more
            return 2 + (3 if place <= 3 else 0)
        return 6 + (10 if place <= 3 else 4 if place <= 6 else 0)
    if kind == 'wall':
        return 8 + (10 if place <= 3 else 4 if place <= 6 else 0)
    if kind == 'contact':
        return 10 + (10 if place <= 3 else 5 if place <= 6 else 0)
    if kind == 'touch':
        # A possible touch: close racing, but it may not have happened --
        # below every real incident, above a midfield pit stop.
        return 3 + (5 if place <= 3 else 2 if place <= 6 else 0)
    if kind == 'slow':
        return 3 + min(v, 10) + (8 if place <= 3 else 0)
    if kind == 'fast':
        return 12 if e is last_fast else 2  # the one that stood, not each on the way
    return {'fcy': 15, 'restart': 18, 'dnf': 10 + (10 if place <= 5 else 0), 'pen': 6,
            'pit': 3 + (8 if place <= 3 else 0)}.get(kind, 1)


def reel_length(events, picked, lead, mode):
    """How long the picked events take to watch, in real seconds -- the reel
    as played, the results-card outro included."""
    if not picked:
        return 0.0
    try:
        reel, _ = picked_reel(events, picked, lead, mode)
    except CutError:
        return 0.0
    return sum(shot_length(s) for _, s in reel)


def pick(events, groups, lead, mode, from_et, budget, among=None, drivers=None):
    """The ticked events from from_et on to show: all of them -- or, given a
    budget in seconds, the best that fit in it, best first until no more
    will, then put back in race order. among, if given, is the events to
    choose from in place of the ticked kinds: the page's list as it is
    filtered, by kind and by driver. drivers, the slots picked on the page,
    makes them take turns -- each one's best, then each one's next best --
    so a driver fighting for P12 gets as much of the reel as one fighting
    for P4, where best-first would fill it with the one nearer the front."""
    if among is not None:
        ticked = sorted(i for i in set(among)
                        if 0 <= i < len(events) and events[i][0] >= from_et)
    else:
        kinds = {k for g in groups for k in GROUPS.get(g, ())}
        ticked = [i for i, e in enumerate(events)
                  if e[1] in kinds and e[0] >= from_et and _battle_ok(e)]
    if not budget:
        return ticked
    fast = [events[i] for i in ticked if events[i][1] == 'fast']
    first = next((e[0] for e in events if e[1] == 'start'), 0.0)
    last = max((e[0] for e in events), default=first)
    late = last - 0.15 * (last - first)   # the last few laps count for more
    order = sorted(ticked, key=lambda i: -score(events[i], fast[-1] if fast else None, late))
    # The start and the finish always go in, whatever the length; then the
    # stops of cars running in the top PIT_TOP (up to PIT_KEEP of them), so
    # a short reel still has the pit stops in it; then the best of the rest.
    must = [i for i in order if events[i][1] in ('start', 'finish')]
    pits = [i for i in order if events[i][1] == 'pit' and (events[i][4] or 99) <= PIT_TOP][:PIT_KEEP]
    order = must + pits + [i for i in order if i not in must and i not in pits]
    if drivers:
        mine = lambda i, d: d in (events[i][2], events[i][3])
        queues = [[i for i in order if mine(i, d)] for d in drivers]
        turns = [i for i in order if not any(mine(i, d) for d in drivers)]   # start, finish
        for n in range(max(map(len, queues), default=0)):
            turns += [q[n] for q in queues if n < len(q)]
        order = list(dict.fromkeys(turns))  # a fight between two of them is in both
    chosen = sorted(i for i in order if i in must)
    for i in order:
        if i in chosen:
            continue
        trial = sorted(chosen + [i])
        if reel_length(events, trial, lead, mode) <= budget:
            chosen = trial
    return chosen


PIT_TOP, PIT_KEEP = 5, 4


def _on(shot):
    """(when, car, camera) of the last real cut in shot, or None."""
    for at, car, _, cam, _ in reversed(shot['cuts']):
        if car is not None or cam is not None:
            return at, car, cam
    return None


def _cut(shot, at, car, i, cam):
    """A cut to car on camera at time at, for event i. One to what is on
    screen already only moves the status on to the new moment."""
    on = _on(shot)
    if on and on[1:] == (car, cam):
        car = cam = None
    shot['cuts'].append((at, car, i, cam, None))


def _shot(start, end, phase):
    return {'start': start, 'end': end, 'phase': phase, 'slow': False,
            'note': None, 'cuts': []}


def _finish_rewound(et, car, i, cam):
    """The finish with the replay going back for each car: a shot of its
    own per car, FINISH['before'] s ahead of its crossing to
    FINISH['after'] s past it, however close the next car was -- so each
    is seen whole, even one right on another's tail."""
    before, after = FINISH['before'], FINISH['after']
    out = []
    order = [(et, car)] + [(t, c) for t, c in RACE.get('finishes', []) if t > et and c != car]
    if BOOKENDS['short']:
        order = order[:SHORT_PODIUM]
    groups = []
    for t, c in order:
        if groups and t - groups[-1][-1][0] < FINISH_GROUP:
            groups[-1].append((t, c))    # close behind: same shot
        else:
            groups.append([(t, c)])
    for g in groups:
        t, c = g[0]
        b = winner_before(c) if c == car else before
        tl, cl = g[-1]
        s = _shot(max(0.0, t - b), max(_hold_until(c, t, after), tl + after), 'outside')
        s['cuts'] = [(s['start'], c, i, cam, None)]
        out.append(s)
    return out


CARD_CYCLE = 8.0     # s on each car behind the grid and result cards


def _cycle_cuts(a, b, cars_at, cam):
    """Cuts from a to b, CARD_CYCLE s on each car in turn: cars_at(t) gives
    the cars to go through at t, in order."""
    cuts, k, t = [], 0, a
    while t < b - 2.0:
        cars = cars_at(t)
        if not cars:
            break
        cuts.append((t, cars[k % len(cars)], None, cam, None))
        k += 1
        t += CARD_CYCLE
    return cuts


def _card_cams(out, events, mode):
    """The camera behind the page's cards: the grid card before the start,
    the result and end cards after the flag. On the trackside set after the
    page's own ('trackside@alt'), going gently from car to car -- the grid in
    order, then the cars still out on track."""
    if mode == 'keep':
        return out
    cam = 'trackside@alt'
    start = next((e for e in events if e[1] == 'start'), None)
    green = start[0] if start else None
    for s in out:
        cuts = s.get('cuts') or []
        if green is not None and s['start'] < green - CARD_GRID_TO <= s['end'] + 1:
            # The grid card: from the shot's start to CARD_GRID_TO s before
            # the green flag; then back to what the shot had planned.
            b = green - CARD_GRID_TO
            # Every car in grid order: before the start rF2 counts the
            # whole field as in the pits, so no on-track filter here.
            grid = _cycle_cuts(s['start'], b, lambda t: [c for c, _, _ in _order_at(t)], cam)
            if grid:
                after = [c for c in cuts if c[0] >= b]
                before = [c for c in cuts if c[0] < b]
                back = before[-1] if before else (cuts[0] if cuts else None)
                if back is not None and not (after and after[0][0] <= b + 0.5):
                    pole = back[1] if back[1] is not None else next(iter(_order_at(b)), (None,))[0]
                    after = [(b, pole) + tuple(back[2:])] + after
                s['cuts'] = grid + after
        if s.get('closing'):
            # After the last car's flag: cars on their slowing-down lap, in
            # order, never one in the pits (on_track_car's rule).
            s['cuts'] = _cycle_cuts(
                s['start'], s['end'],
                lambda t: [c for c, _, out_ in _order_at(t) if not out_], cam) or cuts
    return out


def _onboard_car(e, t):
    """The car whose onboard tells event e at t: a battle's chasing car,
    else the car the event is about."""
    if e[1] == 'battle':
        return battle_chaser(e, t)
    return e[2]


def battle_chaser(e, t):
    """The car running behind of the two a battle event names, at time t:
    the one whose onboard looks at the other. Not the tail of the whole
    chain of cars within the battle gap (battle_group): with a third car
    glued to the pair that put the camera on a car the caption never
    mentioned. The event's own car when the other is unknown or not in
    the order."""
    pair = [c for c in (e[2], e[3]) if c is not None]
    if len(pair) < 2:
        return e[2]
    o = _order_at(t)
    pos = {c[0]: n for n, c in enumerate(o)}
    back = max(pair, key=lambda c: pos.get(c, -1))
    return back if back in pos else e[2]


def onboard_shots(h, events, lead):
    """Highlight h from onboard only: each pass as the TV scheme's cockpit
    replay (the attacker's until alongside, then the defender's); every
    other moment from the onboard of its car (_onboard_car) on the class's
    forward camera."""
    passes = _shots_plain(h, events, lead, 'replay')[1:]
    out = _shot(h['start'], h['end'], 'inside')
    for i in h['events']:
        e = events[i]
        if e[1] == 'pass':
            continue
        at = max(h['start'], _start_for(e, lead, events))
        if out['cuts']:
            at = max(at, out['cuts'][-1][0] + MIN_SHOT)
        if at >= h['end'] - 1.0:
            continue
        car = _onboard_car(e, at)
        if car is None:
            continue
        _cut(out, at, car, i, (_cams(car, 'forward') or ['cockpit'])[0])
    if out['cuts']:
        out['end'] = max(out['end'], out['cuts'][-1][0] + MIN_SHOT)
    res = ([out] if out['cuts'] else []) + passes
    res.sort(key=lambda s: s['start'])
    return res or _shots(h, events, lead, 'outside')


def view_shots(h, events, lead, mode, view):
    """A moment asked for from the page, from the view chosen there:
    'trackside' the whole of it from outside; 'onboard' from the cockpits
    (onboard_shots); 'both' outside, then again onboard, as TV does. None:
    the director's own way (shots)."""
    if view is None or mode == 'keep':
        return shots(h, events, lead, mode)
    if h.get('firstlap'):
        # The first lap once, on the car in P3: its cockpit for 'onboard'.
        return shots(h, events, lead, mode, 'cockpit' if view == 'onboard' else 'trackside')
    outside = shots(h, events, lead, 'outside')
    # Trackside throughout: not even the battles' onboard (_battle_onboards).
    outside = [dict(o, cuts=[c if c[3] is None or str(c[3]).startswith('trackside') else
                             c[:3] + ('trackside',) + c[4:] for c in o['cuts']])
               for o in outside]
    if view == 'trackside':
        return _pen_onboards(outside, h, events, lead)   # speeding: onboard even so
    if view == 'onboard':
        return onboard_shots(h, events, lead)
    return outside + onboard_shots(h, events, lead)


def _pit_speeding(e):
    why = e[7] if e[1] == 'pen' and len(e) > 7 and isinstance(e[7], str) else ''
    return 'speed' in why.lower() and 'pit' in why.lower()


def _pen_onboards(out, h, events, lead):
    """Pit lane speeding is always seen onboard: from where the offence
    starts (_start_for: moving off the box, or the lane entry) to 3 s
    after the penalty, the car's own forward camera; then back to what
    the shot had."""
    for i in h['events']:
        e = events[i]
        if not _pit_speeding(e):
            continue
        a, b = _start_for(e, lead, events), e[0] + 3.0
        cam = (_cams(e[2], 'forward') or ['cockpit'])[0]
        for s in out:
            if not (s['start'] - 1 <= a <= s['end'] or s['start'] <= b <= s['end'] + 1):
                continue
            cuts = s.get('cuts') or []
            before = [c for c in cuts if c[0] < a]
            after = [c for c in cuts if c[0] > b]
            back = before[-1] if before else (cuts[0] if cuts else None)
            mid = [(max(a, s['start']), e[2], i, cam, None)]
            if back is not None and not (after and after[0][0] <= b + 0.5) and b < s['end'] - 1:
                mid.append((b,) + tuple(back[1:]))
            s['cuts'] = before + mid + after
            s['end'] = max(s['end'], b)
            break
    return out


def shots(h, events, lead, mode, cam='trackside'):
    if h.get('firstlap'):
        return _card_cams([first_lap_shot(h, events, None if mode == 'keep' else cam)],
                          events, mode)
    out = _card_cams(_shots(h, events, lead, mode), events, mode)
    return out if mode == 'keep' else _pen_onboards(out, h, events, lead)


BATTLE_ONBOARD = True   # a battle: partway, the chasing car's onboard
BATTLE_OUT = None       # s outside before it, and on it: MIN_SHOT


def _battle_onboards(out, h, events):
    """A battle in the outside shot: after BATTLE_OUT s trackside, the
    onboard of the car at the tail of the fight (looking forward at the car
    it chases -- Directed mode's 'forward' camera, from the class's camera
    set-up), for BATTLE_OUT s, then trackside again. Only where the shot has
    room and nothing else is cut in."""
    for i in h['events']:
        e = events[i]
        if e[1] != 'battle':
            continue
        d = e[6] if isinstance(e[6], (int, float)) else 0.0
        a = e[0] + (BATTLE_OUT or MIN_SHOT)
        b = min(a + (BATTLE_OUT or MIN_SHOT), e[0] + d, out['end'] - MIN_SHOT)
        if b - a < MIN_SHOT:
            continue
        # Nothing else cut in from a to b
        if any(a - MIN_SHOT < c[0] < b + MIN_SHOT for c in out['cuts']):
            continue
        if len(battle_group(e[2], a)) < 2:
            continue
        tail = battle_chaser(e, a)
        cams = _cams(tail, 'forward') or ['cockpit']
        k = next((n for n, c in enumerate(out['cuts']) if c[0] > a), len(out['cuts']))
        # What was on screen before: the last car and camera actually set.
        car0 = next((c[1] for c in reversed(out['cuts'][:k]) if c[1] is not None), e[2])
        cam0 = next((c[3] for c in reversed(out['cuts'][:k]) if c[3] is not None), 'trackside')
        out['cuts'][k:k] = [(a, tail, i, cams[0], None), (b, car0, i, cam0, None)]


def _shots(h, events, lead, mode):
    fin = [i for i in h['events'] if events[i][1] == 'finish']
    if fin and FINISH['every'] and FINISH['rewind']:
        e = events[fin[0]]
        rest = [i for i in h['events'] if i != fin[0]]
        out = []
        cut_at = e[0] - winner_before(e[2])
        if rest and cut_at - h['start'] >= 2.0:
            out += _shots(dict(h, events=rest, end=min(h['end'], cut_at)), events, lead, mode)
        return out + _finish_rewound(e[0], e[2], fin[0], None if mode == 'keep' else 'trackside')
    return _shots_plain(h, events, lead, mode)


def _shots_plain(h, events, lead, mode):
    """The shots for one highlight. mode 'replay' is the TV scheme above;
    'outside' leaves out the cockpit replays; 'keep' never touches the
    camera type, only the car; 'directed' picks the camera for what is
    happening (see directed() below)."""
    if mode == 'directed':
        return directed(h, events, lead)
    cam = None if mode == 'keep' else 'trackside'
    out = _shot(h['start'], h['end'], 'outside')
    shown = None                          # when the last moment shown happened
    for i in h['events']:
        e = events[i]
        at = max(h['start'], _start_for(e, lead, events))
        on = _on(out)
        if on and on[1:] != (e[2], cam):
            # Another car: not before the last one has had its moment and
            # a few seconds on screen -- and not at all once this one's is
            # over, a cut to a car that has already spun or crossed the line.
            at = max(at, on[0] + max(SETTLE, MIN_SHOT), shown + SEEN)
            if at > e[0] + 0.5 or at >= h['end'] - 1.0:
                continue
        if out['cuts']:
            at = max(at, out['cuts'][-1][0])
        if e[1] == 'finish' and FINISH['every']:
            for k, (t, c, cross) in enumerate(_finishers(e[0], e[2])):
                t = max(t, at)
                if out['cuts']:
                    t = max(t, out['cuts'][-1][0])
                _cut(out, t, c, i, cam)
                out['end'] = max(out['end'], cross + FINISH['after'])
            shown = e[0]
            continue
        _cut(out, at, e[2], i, cam)
        shown = e[0]
    if cam is not None and BATTLE_ONBOARD:
        _battle_onboards(out, h, events)
    if out['cuts']:
        out['end'] = max(out['end'], out['cuts'][-1][0] + MIN_SHOT)   # the last shot too
    result = [out]
    if mode != 'replay':
        return result

    # Each pass again from the cockpits, passes close together in one go:
    # from the attacker's until the two are alongside, then from the car
    # being passed. And each crash -- contact, wall, spin -- from the
    # cockpit of the car it happened to, a few seconds before to the AFTER
    # of its kind: the onboard is where a crash is seen.
    for i in h['events']:
        et, kind, attacker, defender = events[i][:4]
        if kind in CRASH and attacker is not None:
            start, end = max(0.0, et - CRASH_LEAD), et + AFTER.get(kind, 8.0)
            shot = result[-1]
            if shot['phase'] == 'inside' and start <= shot['end'] + MERGE_GAP:
                shot['end'] = max(shot['end'], end)
                at = max(start, _on(shot)[0] + max(SETTLE, MIN_SHOT), shot['cuts'][-1][0])
            else:
                shot = _shot(start, end, 'inside')
                result.append(shot)
                at = start
            _cut(shot, at, attacker, i, 'cockpit')
            continue
        if kind != 'pass':
            continue
        side = events[i][6] if len(events[i]) > 6 and events[i][6] else et - 1.0
        shot = result[-1]
        if shot['phase'] == 'inside' and et - lead <= shot['end'] + MERGE_GAP:
            shot['end'] = max(et + AFTER['pass'], side + MIN_SHOT)
            at = max(et - lead, _on(shot)[0] + max(SETTLE, MIN_SHOT), shot['cuts'][-1][0])
        else:
            # Each cockpit on screen for the shortest shot at least.
            shot = _shot(max(0.0, min(et - lead, side - MIN_SHOT)),
                         max(et + AFTER['pass'], side + MIN_SHOT), 'inside')
            result.append(shot)
            at = shot['start']
        # Alongside already, or nearly: straight to the car ahead -- a flick
        # into one cockpit and out again tells nothing.
        if side - at >= max(SEEN, MIN_SHOT - 0.01):
            _cut(shot, at, attacker, i, 'cockpit')
            at = side
        _cut(shot, at, defender, i, 'cockpit')
    return result


def picked_reel(events, picked, lead, mode):
    """(reel, number of highlights) for the events picked, by index -- the
    ones ticked in the page's list."""
    picked = sorted({i for i in picked if 0 <= i < len(events)})
    # A car in its garage is told, never shown (2026-12-06: seven garage
    # moments at 0:01, one per car still in the garage when the recording
    # began, were played after lap 1 -- the reel jumped back to the grid).
    # Nor is anything else from before the start but the start's own.
    st = min((e[0] for e in events if e[1] == 'start'), default=None)
    picked = [i for i in picked if events[i][1] != 'garage' and not (
        st is not None and events[i][0] < st - 1.0 and events[i][1] not in ('splash', 'start'))]
    hs = highlights(events, picked, lead)
    if not hs:
        raise CutError('nothing ticked to play')
    reel = [(n, s) for n, h in enumerate(hs, 1) for s in shots(h, events, lead, mode)]
    # The finish in the reel: it ends on the page's results and end card,
    # over the cars on their slowing-down lap.
    fin = [i for i in picked if events[i][1] == 'finish']
    if fin and RACE.get('finishes') and not BOOKENDS['short']:
        last = RACE['finishes'][-1][0]
        s = _shot(last + 2.0, last + 2.0 + card_times(RACE.get('cars'))[1], 'outside')
        # On the winner -- until they turn into the pits; then the highest
        # placed car still out on track, and so on (see track_cuts).
        s['cuts'] = track_cuts(s['start'], s['end'], events[fin[0]][2],
                               None if mode == 'keep' else 'trackside')
        s['closing'] = True
        s = _card_cams([s], events, mode)[0]
        s['cuts'][0] = (s['cuts'][0][0], s['cuts'][0][1], fin[0]) + s['cuts'][0][3:]
        reel.append((len(hs), s))
    return reel, len(hs)


def highlight_reel(events, groups, lead, mode, from_et, budget=0):
    """(reel, number of highlights) for the ticked kinds from from_et on,
    the best of them that fit in budget seconds if there is one."""
    return picked_reel(events, pick(events, groups, lead, mode, from_et, budget),
                       lead, mode)


# ---------------------------------------------------------------- director's cut



# ---------------------------------------------------------------- directed
#
# The Cameras choice "Directed": one continuous shot per highlight, live --
# no jumping back for a cockpit replay -- with the camera picked for what is
# happening, the way a director cuts a race:
#
#   a battle   (cars within BATTLE_GAP of each other)  trackside, then a
#              camera LOOKING BACK from the car at the FRONT of the group,
#              then one LOOKING FORWARD from the car at its TAIL, round
#              again -- each always has the others in shot
#   a pass     as above while the attacker closes; its cockpit for the
#              last seconds; the cockpit of the car being passed once they
#              are alongside; trackside as it pulls away
#   alone      trackside, then a forward camera on the car
#   the start  trackside down the field: the leader, then the fights behind
#   the finish trackside on the car taking the flag, then the closest
#              fight behind it
#
# Which cameras count as forward and which look back is set per car class
# on the page (the "Director cameras" box) and saved in cameras.json beside
# the exe; so are the trackside sets worth using at each track. Shot lengths
# vary, the same camera is never used twice running, and trackside goes
# round the allowed sets so two trackside shots in a row do not look alike.

BATTLE_GAP = 1.0                         # seconds to the car ahead
# The page's "Shortest shot" sets all three (set_min_shot): no camera cut
# comes sooner than MIN_SHOT after the last, and the filler shots run a
# little longer, varied so they do not tick like a metronome. Only the
# finish, one car after another over the line, may cut faster.
SHOT_SPREAD = (1.0, 1.4, 1.1, 1.6, 1.2, 1.8)
MIN_SHOT = 10.0
SETTLE_D = 10.0
SHOT_LENGTHS = tuple(MIN_SHOT * k for k in SHOT_SPREAD)
FINISH_SPAN = 1e9                        # the finish runs until every car is home


def set_min_shot(v):
    global MIN_SHOT, SETTLE_D, SHOT_LENGTHS
    try:
        v = max(2.0, min(30.0, float(v)))
    except (TypeError, ValueError):
        return
    MIN_SHOT = SETTLE_D = v
    SHOT_LENGTHS = tuple(v * k for k in SHOT_SPREAD)
CAR_CAMS = 8                             # car cams offered per car
# rF2 has no name for each on-car view: only a camera TYPE, and "advance"
# to step to the next view of it -- what rF2's own control panel does (its
# On-board button is Cockpit with advance). SCV_ONBOARD001 and up answer
# 404; the car's own cameras are ONBOARD000 stepped. So a view here is a
# type selected plainly, then stepped n times: (type, steps).
TV_VIEWS, SWING_VIEWS = 6, 4
VIEWS = {'cockpit': ('SCV_COCKPIT', 0), 'nose': ('SCV_NOSECAM', 0)}
for _n in range(1, TV_VIEWS + 1):
    VIEWS['tv%d' % _n] = ('SCV_COCKPIT', _n)
for _n in range(1, SWING_VIEWS + 1):
    VIEWS['swing%d' % _n] = ('SCV_SWINGMAN', _n - 1)
for _n in range(1, CAR_CAMS + 1):
    VIEWS['car%d' % _n] = ('SCV_ONBOARD000', _n - 1)
# Older names, still accepted in director's cuts and cameras.json.
ALIASES = {'onboard': 'tv1', 'swingman': 'swing1'}
ALIASES.update({'carcam%d' % _n: 'car%d' % _n for _n in range(1, CAR_CAMS + 1)})
for _k in list(VIEWS) + list(ALIASES):
    CAMERAS.setdefault(_k, (VIEWS[ALIASES.get(_k, _k)][0], True))


def view_seq(cam):
    """The rF2 camera commands for a view: [(type, advance), ...], or None
    for a camera that is not an on-car view (trackside)."""
    v = VIEWS.get(ALIASES.get(cam, cam))
    if v is None:
        return None
    kind, steps = v
    return [(kind, False)] + [(kind, True)] * steps
# What a car class nobody has set up gets.
DEFAULT_USE = {'cockpit': 'forward', 'nose': 'forward', 'tv1': 'forward'}
CAMERA_ORDER = (['cockpit', 'nose'] + ['tv%d' % n for n in range(1, TV_VIEWS + 1)]
                + ['swing%d' % n for n in range(1, SWING_VIEWS + 1)]
                + ['car%d' % n for n in range(1, CAR_CAMS + 1)])

RACE = {'times': [], 'orders': [], 'classes': {}, 'track': '', 'config': {}}


def set_race(frames, roster, track, config):
    """What the directed mode knows of the race: every car's place, gap to
    the car ahead and whether it is out of the running, about once a
    second; each car's class; the track; and the camera set-up."""
    RACE.update(race_info(frames, roster, track, config))
    AFTER['endcard'] = card_times(RACE.get('cars'))[1]   # results pages + end card


GARAGE_JUMP = 50.0     # m in one step: a car put back in its garage (teleported)


def garage_spans(frames):
    """{car: [(from, to)]}: when each car was in its garage. rF2 puts a car
    back in its garage by moving it there at once, so: from a step where the
    car jumps GARAGE_JUMP m or more (well beyond driving speed) and is then
    in the pits, until it leaves the pits. Standing still is NOT it -- an
    endurance stop stands for minutes in its pit box."""
    out, last, since = {}, {}, {}
    if getattr(frames, 'columns', None):     # a replay's frames: no positions, nothing to find
        return out
    for f in frames:
        et = f['et']
        for c in f['cars']:
            cid, pos = c['id'], c.get('pos')
            p = last.get(cid)
            if cid in since and not c.get('inPits'):
                out.setdefault(cid, []).append((since.pop(cid), et))
            elif (cid not in since and pos and p and p[1] and et - p[0] < 1.5
                  and c.get('inPits')
                  and ((pos[0] - p[1][0]) ** 2 + (pos[1] - p[1][1]) ** 2) ** 0.5 >= GARAGE_JUMP):
                since[cid] = et
            last[cid] = (et, pos)
    end = frames[-1]['et'] if frames else 0.0
    for cid, a in since.items():
        out.setdefault(cid, []).append((a, end))
    return out


def in_garage(car, t):
    """Whether car is in its garage at race time t (see garage_spans)."""
    return any(a - 1.0 <= t <= b + 1.0 for a, b in (RACE.get('garage') or {}).get(car, ()))


def race_info(frames, roster, track, config):
    """set_race's work, returned rather than stored: the live feed's worker
    process works it out and hands the small result back."""
    import bisect as _b                    # noqa: F401  (kept local, like json)
    if getattr(frames, 'columns', None):
        return _race_info_cols(frames.columns(), roster, track, config)
    times, orders, last = [], [], -1e9
    finished = {}
    fcy, inside = [], None               # full-course yellow spells, (from, to)
    lap1, green0 = None, False           # the leader completing lap 1; seen lap 0 racing
    lsx, lastlap = {}, {}                # car -> its last two line times; last lap s
    for f in frames:
        if lap1 is None and (f.get('gamePhase') or 0) >= 5:
            if (f.get('leaderLaps') or 0) == 0:
                green0 = True
            elif green0:
                ld = next((c for c in f['cars'] if c.get('place') == 1), None)
                ls = (ld or {}).get('lapStartET') or 0
                lap1 = ls if f['et'] - 2.0 <= ls <= f['et'] else f['et']
        if f.get('gamePhase') == 6 and inside is None:
            inside = f['et']
        elif f.get('gamePhase') != 6 and inside is not None:
            fcy.append((inside, f['et']))
            inside = None
        for c in f['cars']:
            ls = c.get('lapStartET') or 0
            v = lsx.setdefault(c['id'], [0.0, 0.0])
            if ls and ls != v[1]:
                v[0], v[1] = v[1], ls
            if c.get('finishStatus') == 1 and c['id'] not in finished:
                # rF2's own line time (the lap that just began), exact --
                # the frame is up to a few tenths late; as race_results.
                t = finished[c['id']] = ls if f['et'] - 2.0 <= ls <= f['et'] else f['et']
                # and the lap that took it there: from the line before
                st = v[0] if abs(v[1] - t) < 0.5 else v[1]
                if st and 20.0 < t - st < 900.0:
                    lastlap[c['id']] = t - st
        if f['et'] - last < 1.0:
            continue
        last = f['et']
        cars = sorted((c for c in f['cars'] if c.get('place', 0) > 0),
                      key=lambda c: c['place'])
        orders.append([(c['id'],
                        c['behindNext'] if not c.get('lapsBehindNext') and c['place'] > 1 else None,
                        bool(c.get('inPits')) or c.get('finishStatus', 0) > 1)
                       for c in cars])
        times.append(f['et'])
    if inside is not None:
        fcy.append((inside, frames[-1]['et']))
    return dict(cars=sum(1 for r in roster.values() if (r.get('startPlace') or 0) > 0) or len(roster),
                finishes=sorted((t, car) for car, t in finished.items()), fcy=fcy, lap1=lap1, lastlap=lastlap,
                garage=garage_spans(frames),
                times=times, orders=orders, track=track or '', config=config or {},
                classes={int(i): (r.get('carClass') or '') for i, r in roster.items()})


def _race_info_cols(c, roster, track, config):
    """race_info over a long replay's frames as arrays (vcrdecode.Frames
    .columns()): the same figures from the same values, without building
    every frame's dicts -- see hudplayer's array passes."""
    import numpy as np
    n, nc = c.n, c.nc
    et, ph, ll = c.et, c.phase, c.leader_laps
    ls_all, fs = c.col('lapStartET'), c.col('finishStatus')
    # the leader completing lap 1: lap 0 seen racing, then the first frame racing with more
    lap1 = None
    g0 = np.flatnonzero((ph >= 5) & (ll == 0))
    if len(g0):
        g1 = np.flatnonzero((ph[g0[0]:] >= 5) & (ll[g0[0]:] != 0))
        if len(g1):
            fi = int(g0[0] + g1[0])
            ls = float(ls_all[fi, c.order[fi, 0]]) or 0
            t = float(et[fi])
            lap1 = ls if t - 2.0 <= ls <= t else t
    # full-course yellow spells
    m = ph == 6
    fcy = []
    if n:
        d = np.diff(m.astype(np.int8))
        starts = np.flatnonzero(d == 1) + 1
        ends = np.flatnonzero(d == -1) + 1
        if m[0]:
            starts = np.concatenate([[0], starts])
        fcy = [(float(et[a]), float(et[b])) for a, b in zip(starts.tolist(), ends.tolist())]
        if len(starts) > len(ends):
            fcy.append((float(et[starts[-1]]), float(et[-1])))
    # each finisher: rF2's line time, and the lap that took it there
    finished, lastlap = {}, {}
    f1 = fs == 1
    has = f1.any(axis=0)
    first = np.argmax(f1, axis=0)
    for fi, _, ci in sorted((int(first[ci]), int(c.inv_order[first[ci], ci]), ci) for ci in range(nc) if has[ci]):
        cid = c.ids[ci]
        t_et = float(et[fi])
        ls = float(ls_all[fi, ci]) or 0
        t = finished[cid] = ls if t_et - 2.0 <= ls <= t_et else t_et
        seq = ls_all[:fi + 1, ci]
        nz = seq[seq != 0]
        v0 = v1 = 0.0
        if len(nz):
            keep = np.ones(len(nz), dtype=bool)
            keep[1:] = nz[1:] != nz[:-1]
            dd = nz[keep]
            v1 = float(dd[-1])
            v0 = float(dd[-2]) if len(dd) > 1 else 0.0
        st = v0 if abs(v1 - t) < 0.5 else v1
        if st and 20.0 < t - st < 900.0:
            lastlap[cid] = t - st
    # the order about once a second
    sel, last = [], -1e9
    for i, t in enumerate(et.tolist()):
        if t - last < 1.0:
            continue
        last = t
        sel.append(i)
    cells = c.cells[sel]
    orders = []
    for ids_r, bn_r, lbn_r, inp_r, fs_r in zip(cells['id'].tolist(), cells['behindNext'].tolist(),
                                              cells['lapsBehindNext'].tolist(), cells['inPits'].tolist(),
                                              cells['finishStatus'].tolist()):
        orders.append([(i, g if not l and k > 0 else None, bool(p) or f > 1)
                       for k, (i, g, l, p, f) in enumerate(zip(ids_r, bn_r, lbn_r, inp_r, fs_r))])
    times = et[sel].tolist()
    return dict(cars=sum(1 for r in roster.values() if (r.get('startPlace') or 0) > 0) or len(roster),
                finishes=sorted((t, car) for car, t in finished.items()), fcy=fcy, lap1=lap1, lastlap=lastlap,
                garage={},
                times=times, orders=orders, track=track or '', config=config or {},
                classes={int(i): (r.get('carClass') or '') for i, r in roster.items()})


def set_config(config):
    RACE['config'] = config or {}


def _order_at(t):
    import bisect
    ts = RACE['times']
    if not ts:
        return []
    i = max(0, min(len(ts) - 1, bisect.bisect_right(ts, t) - 1))
    return RACE['orders'][i]


def on_track_car(t, prefer=None):
    """The car to show at race time t: `prefer` while it is still out on
    track, else the highest placed car that is -- finished and on its
    slowing-down lap counts, in the pits or retired does not."""
    o = _order_at(t)
    if prefer is not None and any(c == prefer and not out for c, _, out in o):
        return prefer
    for c, _, out in o:
        if not out:
            return c
    return prefer


def track_cuts(start, end, first, kind):
    """Cuts for a long shot that should stay on `first`: whenever the car on
    screen goes into the pits (or retires), to the highest placed car still
    out on track -- never left looking at a car in the pit lane."""
    car = on_track_car(start, first)
    cuts = [(start, car, None, kind, None)]
    t = start + 1.0
    while t < end:
        c = on_track_car(t, car)
        if c is not None and c != car:
            car = c
            at = max(cuts[-1][0] + 0.5, t - PIT_CUT_EARLY)
            cuts.append((at, car, None, kind, None))
        t += 1.0
    return cuts


def battle_group(car, t):
    """The cars fighting with `car` at time t, front to tail: everyone
    joined to it by gaps under BATTLE_GAP. Just [car] when it is alone."""
    o = _order_at(t)
    k = next((n for n, c in enumerate(o) if c[0] == car), None)
    if k is None or o[k][2]:
        return [car]
    i = j = k
    while i > 0 and o[i][1] is not None and o[i][1] < BATTLE_GAP and not o[i - 1][2]:
        i -= 1
    while j + 1 < len(o) and o[j + 1][1] is not None and o[j + 1][1] < BATTLE_GAP and not o[j + 1][2]:
        j += 1
    return [c[0] for c in o[i:j + 1]]


TAIL_CLOSE = 0.3     # s: a car behind this close looks forward at the fight


def forward_car(car, t):
    """The car whose forward camera shows car's fight at t: the car right
    behind it when that one is within TAIL_CLOSE s -- near enough that the
    fight fills its windscreen -- else car itself, looking at the car it is
    chasing. Not the tail of the whole battle group: a car a second back
    sees two dots."""
    o = _order_at(t)
    k = next((n for n, c in enumerate(o) if c[0] == car), None)
    if k is None or k + 1 >= len(o):
        return car
    nxt = o[k + 1]
    if nxt[1] is not None and nxt[1] < TAIL_CLOSE and not nxt[2]:
        return nxt[0]
    return car


def _by_place(t, place):
    o = _order_at(t)
    return o[place - 1][0] if 0 < place <= len(o) else None


def _cams(car, use):
    """The camera kinds `car`'s class may use as `use` ('forward', 'back')."""
    cls = RACE['classes'].get(car, '')
    conf = (RACE['config'].get('classes') or {}).get(cls) or DEFAULT_USE
    old = {v: k for k, v in ALIASES.items()}
    return [k for k in CAMERA_ORDER if (conf.get(k) or conf.get(old.get(k))) == use]


def _sets():
    sets = (RACE['config'].get('tracks') or {}).get(RACE['track'])
    sets = [int(s) for s in (sets or [1, 2, 3, 4]) if 1 <= int(s) <= 4]
    return sets or [1]


def _logged(send):
    """send, with each command the director gives rF2 written to the window."""
    if send is None or getattr(send, '_logged', False):
        return send

    def name(slot):
        ex = sys.modules.get('exporter')
        n = (getattr(ex, 'DRIVERS', None) or {}).get(slot) if ex else None
        # The driver in the car at the replay time, not the roster's first.
        try:
            st = ((getattr(ex, 'ROSTER', None) or {}).get(slot) or {}).get('drivers') or []
            t = getattr(globals().get('DIRECTOR'), '_last', None)
            if st and t is not None:
                for d in st:
                    if d.get('name') and (d.get('enter') or 0) <= t:
                        n = d['name']
        except Exception:
            pass
        return '%s (car %s)' % (n, slot) if n else 'car %s' % slot

    def go(msg):
        op = msg.get('op')
        if op == 'focus':
            what = 'car -> %s' % name(msg.get('slot'))
        elif op == 'camera':
            what = 'camera -> %s set %s' % (msg.get('type'), msg.get('group'))
        elif op == 'time':
            et = float(msg.get('et') or 0)
            what = 'replay time -> %d:%04.1f' % (et // 60, et % 60)
        elif op == 'cmd':
            what = 'replay %s' % str(msg.get('cmd')).lower()
        else:
            what = str(msg)
        r = send(msg)
        bad = isinstance(r, tuple) and r and r[0] is False
        print('  director: %s%s' % (what, ('  (refused: %s)' % r[1]) if bad and len(r) > 1 else ''))
        return r
    go._logged = True
    return go


def _clock_txt(t):
    """Replay seconds as m:ss.s (h:mm:ss over an hour)."""
    t = max(0.0, float(t))
    if t >= 3600:
        return '%d:%02d:%02d' % (t // 3600, t % 3600 // 60, t % 60)
    return '%d:%04.1f' % (t // 60, t % 60)


JUMP_AVG_DEFAULT = 3.0


def _jump_file():
    base = os.path.dirname(sys.executable) if getattr(sys, 'frozen', False)         else os.path.dirname(os.path.abspath(__file__))
    return os.path.join(base, 'work', 'jumpstats.json')


def jump_avg():
    """Seconds a jump costs on average (landing time), from the last reels."""
    try:
        with open(_jump_file(), encoding='utf-8') as f:
            v = float(json.load(f).get('avg'))
        return round(v, 2) if v > 0 else JUMP_AVG_DEFAULT
    except (OSError, ValueError, TypeError, AttributeError):
        return JUMP_AVG_DEFAULT


def jump_avg_save(n, total):
    """Blend a reel's measured jumps into the kept average."""
    if n < 3:
        return
    try:
        old = jump_avg()
        new = total / n
        v = new if old == JUMP_AVG_DEFAULT else 0.5 * old + 0.5 * new
        os.makedirs(os.path.dirname(_jump_file()), exist_ok=True)
        with open(_jump_file(), 'w', encoding='utf-8') as f:
            json.dump({'avg': round(v, 2), 'last': round(new, 2), 'n': n}, f)
    except Exception:
        pass


def dlog(msg):
    """Director activity to work/director.log, however the player was
    started (2026-12-05: a stream lost its director with no log to read)."""
    try:
        import os, sys
        base = os.path.dirname(sys.executable) if getattr(sys, 'frozen', False)             else os.path.dirname(os.path.abspath(__file__))
        d = os.path.join(base, 'work')
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, 'director.log'), 'a', encoding='utf-8') as f:
            f.write(time.strftime('%Y-%m-%d %H:%M:%S ') + str(msg) + chr(10))
    except Exception:
        pass


class _Plan:
    """The cuts of one directed shot as it is built, with what the director
    remembers along the way: the last camera, where each rotation is."""

    def __init__(self, shot, seed):
        self.shot, self.n = shot, seed
        self.last = None

    def length(self):
        self.n += 1
        return SHOT_LENGTHS[self.n % len(SHOT_LENGTHS)]

    def trackside(self, first=False):
        sets = _sets()
        if first and 1 in sets:
            return 'trackside@1'
        self.n += 1
        cam = 'trackside@%d' % sets[self.n % len(sets)]
        if cam == self.last and len(sets) > 1:
            cam = 'trackside@%d' % sets[(self.n + 1) % len(sets)]
        return cam

    def pick(self, car, use):
        cams = [c for c in _cams(car, use) if c != self.last]
        if not cams:
            return None
        self.n += 1
        return cams[self.n % len(cams)]

    def cut(self, at, car, i, cam, quick=False, exact=False):
        if self.shot['cuts'] and not exact:
            at = max(at, self.shot['cuts'][-1][0] + (MIN_SHOT if quick else SETTLE_D))
        if cam == self.last and cam.startswith('trackside'):
            cam = self.trackside()               # never the same set twice running
        if at > self.shot['end'] - MIN_SHOT and self.shot['cuts']:
            return False
        on = _on(self.shot)
        if on and on[1:] == (car, cam):
            return True
        self.shot['cuts'].append((at, car, i, cam, None))
        self.last = cam
        return True

    def fill(self, car, a, b, i, lead_with_trackside=True):
        """Cover a to b on car's fight: round trackside, a look back from
        the front car, a look forward from the tail car; or, alone,
        trackside and a forward camera."""
        t, step = a, 0 if lead_with_trackside else 1
        while t < b - MIN_SHOT + 0.01:
            group = battle_group(car, t)
            if len(group) > 1:
                order = ['trackside', 'back', 'forward']
            else:
                order = ['trackside', 'forward']
            kind = order[step % len(order)]
            step += 1
            if kind == 'trackside':
                who, cam = car, self.trackside()
            elif kind == 'back':
                who = group[0]
                cam = self.pick(who, 'back')
                if cam is None:          # this class has no camera looking back
                    continue
            else:
                who = forward_car(car, t)
                cam = self.pick(who, 'forward')
                if cam is None:
                    continue
            # A filler shot that cannot start in time is left out, not
            # pushed into the moment that follows it.
            if self.shot['cuts'] and self.shot['cuts'][-1][0] + SETTLE_D > b - MIN_SHOT:
                return
            if not self.cut(t, who, i, cam):
                return
            t = self.shot['cuts'][-1][0] + self.length()
            if step > 12:
                return


def directed(h, events, lead):
    """The one shot of a highlight in the directed mode."""
    shot = _shot(h['start'], h['end'], 'directed')
    p = _Plan(shot, int(h['start']))
    evs = sorted(h['events'], key=lambda i: events[i][0])
    seg = h['start']
    started = None
    missed = []                          # moments worth going back for
    for k, i in enumerate(evs):
        e = events[i]
        et, kind, car, other = e[0], e[1], e[2], e[3]
        if kind == 'pit' and et < seg:
            et = seg                     # a pit stop's second part: the car moving off
        nxt = events[evs[k + 1]][0] - lead if k + 1 < len(evs) else h['end']
        end = max(seg + MIN_SHOT, min(h['end'], nxt))
        # On time or not at all: with every cut a few seconds long, a run of
        # events close together pushed each one's shots later than the
        # last, until the camera was showing cars after their moment had
        # passed. An event whose moment is gone by the time the camera is
        # free is left out; so is a penalty handed out on the grid.
        free = shot['cuts'][-1][0] + MIN_SHOT if shot['cuts'] else seg
        if kind == 'start':
            started = et
        elif kind != 'finish':
            if kind == 'pen' and started is not None and et - started < 15.0:
                continue
            moment = (e[6] if kind == 'pass' and len(e) > 6 and e[6] else et) + 0.5
            if free > moment:
                if kind == 'pass' or kind in CRASH or _lost(e) >= REWIND_LOSS:
                    missed.append(i)
                continue
            if kind in CRASH and car is not None:
                missed.append(i)             # seen live from outside, then again onboard
        if kind == 'start':
            p.cut(seg, _by_place(et, 1) or car, i, p.trackside(first=True))
            t = max(seg, et) + 4.0
            for place in (2, 4, 6, 9):
                who = _by_place(t, place)
                if who is None or t > end - MIN_SHOT:
                    break
                p.cut(t, who, i, p.trackside())
                t += p.length()
        elif kind == 'finish':
            # The winner, then each car after it as it takes the flag, in
            # the order they cross; cars too close behind the one before
            # are seen in the same shot, so skipped.
            if FINISH['every']:
                fins = _finishers(et, car)
                shot['end'] = max(shot['end'], fins[-1][2] + FINISH['after'])
                for k, (t, c, cross) in enumerate(fins):
                    # exact: a car crossing right behind is cut to as the
                    # one ahead crosses, however short that shot was.
                    p.cut(max(seg, t), c, i, p.trackside(first=(k == 0)), exact=True)
                end = max(end, shot['end'])
                seg = max(seg, shot['cuts'][-1][0] + MIN_SHOT)
                continue
            p.cut(max(seg, et - max(6.0, winner_before(car))), car, i, p.trackside(first=True))
            later = [(t, c) for t, c in RACE.get('finishes', []) if t > et and c != car]
            if later:
                shot['end'] = max(shot['end'], min(et + FINISH_SPAN, later[-1][0] + 4.0))
            # Cars crossing within SETTLE_D of each other share one shot,
            # on the best placed of them -- not a lapped car that happens
            # to cross the line just ahead of the fight for P3.
            def place(t, c):
                o = _order_at(t + 1.0)
                return next((n for n, x in enumerate(o) if x[0] == c), 99)
            groups = []
            for t, c in later:
                if t > et + FINISH_SPAN:
                    break
                if groups and t - groups[-1][0][0] < SETTLE_D:
                    groups[-1].append((t, c))
                else:
                    groups.append([(t, c)])
            for g in groups:
                t, c = min(g, key=lambda x: place(*x))
                p.cut(max(g[0][0], t) - 3.0, c, i, p.trackside())
            end = max(end, shot['end'])
        elif kind == 'pass' and other is not None:
            side = e[6] if len(e) > 6 and e[6] else et - 1.0
            closing = max(seg, side - 3.0)
            if closing - seg >= MIN_SHOT:
                p.fill(car, seg, closing, i)
            elif not shot['cuts']:
                p.cut(seg, car, i, p.trackside())
            # The attacker's cockpit only if there is time for it before
            # they are alongside; else straight to the car being passed.
            free = shot['cuts'][-1][0] + MIN_SHOT if shot['cuts'] else seg
            if free <= side - MIN_SHOT + 0.01:
                p.cut(closing, car, i, 'cockpit', quick=True)
            p.cut(side, other, i, 'cockpit', quick=True)
            p.cut(et + 2.5, car, i, p.trackside(), quick=True)
            p.fill(car, shot['cuts'][-1][0] + p.length(), end, i, lead_with_trackside=False)
        else:
            # A spin, a time loss, a stop, a retirement, a yellow: see it
            # happen from outside, then the fight it leaves.
            moment = max(seg, et - 2.0) if shot['cuts'] else seg
            last = shot['cuts'][-1] if shot['cuts'] else None
            if last and last[1] == car:
                pass                             # on it already
            elif last and last[0] + SETTLE_D > et + 1.0:
                continue                         # too soon after the last cut: let it run
            else:
                if moment - seg >= SETTLE_D:
                    p.fill(car, seg, moment, i)
                p.cut(moment, car, i, p.trackside())
            p.fill(car, moment + p.length(), end, i, lead_with_trackside=False)
        seg = max(seg, min(end, shot['cuts'][-1][0] + MIN_SHOT if shot['cuts'] else seg))
    if not shot['cuts']:
        shot['cuts'].append((h['start'], events[evs[0]][2], evs[0], p.trackside(), None))
    return [shot] + [_rewind(events[i], i, p) for i in missed]


REWIND_LOSS = 2.0      # seconds off the driver's own pace worth a replay
CRASH = ('contact', 'wall', 'drop')   # moments always worth the onboard
CRASH_LEAD = 4.0       # seconds of the cockpit before the moment


def _lost(e):
    """Seconds a 'slow' or 'drop' event lost against the driver's own
    normal pace (0 when it does not say)."""
    if e[1] == 'slow' and len(e) > 6:
        return e[6] or 0.0
    if e[1] == 'drop' and len(e) > 7:
        return e[7] or 0.0
    return 0.0


def _rewind(e, i, p):
    """An action replay of a moment the live shot had no time for: the
    replay goes back and plays it again. A pass from the attacker's
    cockpit, then the cockpit of the car being passed as they come
    alongside; a big loss from trackside, then the car's own forward view
    as it recovers."""
    et, kind, car, other = e[0], e[1], e[2], e[3]
    if kind == 'pass' and other is not None:
        side = e[6] if len(e) > 6 and e[6] else et - 1.0
        shot = _shot(max(0.0, side - max(4.0, MIN_SHOT)), max(et + 3.0, side + MIN_SHOT), 'replay')
        shot['cuts'] = [(shot['start'], car, i, 'cockpit', None),
                        (side, other, i, 'cockpit', None)]
    elif kind in CRASH:
        # The crash from inside the car: the cockpit from a few seconds
        # before, through the moment, to the AFTER of its kind.
        start = max(0.0, et - CRASH_LEAD)
        shot = _shot(start, max(et + AFTER.get(kind, 8.0), start + MIN_SHOT), 'replay')
        shot['cuts'] = [(shot['start'], car, i, 'cockpit', None)]
    else:
        start = max(0.0, et - 3.0)
        turn = max(et + 2.5, start + MIN_SHOT)
        shot = _shot(start, max(et + 7.0, turn + MIN_SHOT), 'replay')
        fwd = [c for c in _cams(car, 'forward') if c != 'cockpit'] or ['cockpit']
        shot['cuts'] = [(shot['start'], car, i, p.trackside(), None),
                        (turn, car, i, fwd[0], None)]
    shot['note'] = 'Replay'
    return shot


class CutError(ValueError):
    pass


def cut_path(source):
    """Where the director's cut for a recording or replay file lives."""
    return os.path.splitext(source)[0] + CUT_SUFFIX if source else None


def read_cut(path, drivers):
    """A director's cut file as (title, [shot, ...]), checked: every problem
    is a CutError naming the shot. drivers is {slot: driver name}."""
    if not path or not os.path.exists(path):
        raise CutError("no director's cut for this race yet (it would be %s)"
                       % (os.path.basename(path) if path else 'next to the recording'))
    try:
        with open(path, encoding='utf-8-sig') as f:
            cut = json.load(f)
    except (OSError, ValueError) as e:
        raise CutError("can't read %s: %s" % (os.path.basename(path), e))
    by_name = {str(n).strip().lower(): slot for slot, n in drivers.items()}
    raw = cut.get('shots') if isinstance(cut, dict) else None
    if not raw:
        raise CutError('%s has no shots in it' % os.path.basename(path))
    out = []
    for n, s in enumerate(raw, 1):
        def bad(msg):
            return CutError('shot %d: %s' % (n, msg))
        try:
            a, b = float(s['from']), float(s['to'])
        except (KeyError, TypeError, ValueError):
            raise bad('needs "from" and "to", in seconds')
        if b <= a:
            raise bad('"to" is not after "from"')
        shot = _shot(a, b, 'cut')
        shot['slow'] = bool(s.get('slow'))
        shot['note'] = s.get('note') or None
        for c in s.get('cuts') or []:
            try:
                at = min(b, max(a, float(c.get('at', a))))
            except (TypeError, ValueError):
                raise bad('a cut\'s "at" is not a time')
            cam = c.get('camera')
            if cam is not None and cam not in CAMERAS:
                raise bad('no camera called "%s" (there are %s)'
                          % (cam, ', '.join(CAMERAS)))
            car = c.get('car')
            if isinstance(car, str) and not car.strip().isdigit():
                if car.strip().lower() not in by_name:
                    raise bad('no driver called "%s"' % car)
                car = by_name[car.strip().lower()]
            elif car is not None:
                try:
                    car = int(car)
                except (TypeError, ValueError):
                    raise bad('"%s" is not a car' % car)
                if drivers and car not in drivers:
                    raise bad('no car in slot %d' % car)
            shot['cuts'].append((at, car, None, cam, c.get('note') or None))
        shot['cuts'].sort(key=lambda c: c[0])
        out.append(shot)
    return (cut.get('title') or None), out


def cut_reel(path, drivers):
    """(reel, number of shots, title) for a director's cut file."""
    title, cut = read_cut(path, drivers)
    return list(enumerate(cut, 1)), len(cut), title


def first_shot(reel, et):
    """Where in the reel to start for the moment at et: the first shot of
    the first highlight still going on then -- or the beginning, if the
    whole reel is over by then."""
    for n, s in reel:
        if s['end'] >= et:
            return next(k for k, (m, _) in enumerate(reel) if m == n)
    return 0


# ---------------------------------------------------------------- playing

def shot_length(shot):
    """How long a shot takes to watch, in real seconds."""
    return (shot['end'] - shot['start']) * (8.0 if shot['slow'] else 1.0)


class Director:
    """The reel, played on a thread of its own. The page asks for it to be
    started, stopped, paused and resumed, and for a jump to highlight n;
    status says where it is -- including the whole reel's layout, for the
    page's highlights bar, and how far into it the replay is."""

    def __init__(self):
        self.status = {'on': False}
        self._stop = threading.Event()
        self._thread = None
        self._why = None
        self._last = 0.0
        self._sent = None
        # Pause, resume and the reel's own commands come from two threads;
        # one at a time, so a pause can never land between a jump and the
        # PLAY that goes with it.
        self._lock = threading.Lock()
        self._send = None
        self._paused = False
        self._slow = False
        self._jump = None
        self._firsts = {}
        self._hold_until = None
        self._hold_next = None          # (seconds, call at its start): before the next moment
        self._prev_n = None

    def start(self, reel, total, group, read, send, title=None, first=0):
        dlog('start: %d shots, %s, from shot %d' % (len(reel), title or 'highlights', first + 1))
        self.stop()
        send = _logged(send)
        self._stop = threading.Event()
        self._send, self._paused, self._jump = send, False, None
        lengths = [shot_length(s) for _, s in reel]
        self._firsts = {}
        for k, (n, _) in enumerate(reel):
            self._firsts.setdefault(n, k)
        # Per shot: highlight number, real seconds, the event it is about
        # (highlights) and its note (a director's cut).
        layout = [[n, round(d, 2),
                   next((c[2] for c in s['cuts'] if c[2] is not None), None),
                   s['note']] for (n, s), d in zip(reel, lengths)]
        first = first if 0 <= first < len(reel) else 0
        self.status = {'on': True, 'n': 0, 'total': total, 'title': title,
                       'event': None, 'note': None, 'phase': None, 'error': None,
                       'paused': False, 'k': first,
                       'into': round(sum(lengths[:first]), 2),
                       'length': round(sum(lengths), 2), 'reel': layout}
        self._thread = threading.Thread(
            target=self._run, args=(reel, lengths, group, read, send, self._stop,
                                    first),
            daemon=True)
        self._thread.start()
        return True, ''

    def stop(self, why=None):
        if self.status.get('on'):
            dlog('stopped: %s' % (why or 'by a new start'))
        self._stop.set()
        if self.status.get('on'):
            self.status = dict(self.status, on=False, error=why, paused=False)

    def pause(self, hold=None):
        # hold: seconds after which the reel resumes by itself (a summary
        # card's pause, in case its page never says "resume"; 2026-12-05).
        with self._lock:
            try:
                self._hold_until = time.monotonic() + float(hold) if hold else None
            except (TypeError, ValueError):
                self._hold_until = None
            if self.status.get('on') and not self._paused:
                self._paused = True
                dlog('paused%s' % (' (resumes by itself in %.0f s)' % float(hold) if self._hold_until else ''))
                self._send({'op': 'cmd', 'cmd': 'STOP'})
                self.status = dict(self.status, paused=True)

    def resume(self):
        with self._lock:
            self._hold_until = None
            if self.status.get('on') and self._paused:
                self._paused = False
                dlog('resumed')
                self._send({'op': 'cmd', 'cmd': 'SLOW' if self._slow else 'PLAY'})
                self.status = dict(self.status, paused=False)

    def hold_next(self, secs, on_start=None):
        # Summary cards: held at the next moment's start, not mid-story.
        self._hold_next = (float(secs), on_start)

    def goto(self, n):
        """On to highlight n (the page's bar numbers them from 1)."""
        if self.status.get('on') and n in self._firsts:
            self._jump = self._firsts[n]

    def _run(self, reel, lengths, group, read, send, stop, first=0):
        why = None
        self._sent = None
        starts = [sum(lengths[:k]) for k in range(len(lengths))]
        self._jstats = {'n': 0, 'sum': 0.0, 'max': (0.0, ''), 'miss': 0, 'skip': 0}
        self._hold_next, self._prev_n = None, None
        k = first
        try:
            while k < len(reel):
                got = self._play(k, reel[k], starts[k], lengths[k], group,
                                 read, send, stop)
                if got == 'jump':
                    k, self._jump = self._jump, None
                    continue
                if not got:
                    why = self._why
                    break
                k += 1
        except Exception as e:               # never leave it showing "on"
            why = 'stopped: %s' % e
            dlog('error: %r' % e)
        # Paused at the end of the reel -- but only at the END: stopped from
        # the page, or taken over in the game, the replay is somebody
        # else's again and is left exactly as they have it.
        if why is None and not stop.is_set():
            with self._lock:
                send({'op': 'cmd', 'cmd': 'STOP'})
        # Only if still the current run: a run stopped by a new start ends a
        # moment later, and must not mark the new one off.
        dlog('reel ended at shot %d of %d: %s' % (k + 1, len(reel), why or 'finished or stopped'))
        js = self._jstats
        line = 'jumps: %d landed, average %.1f s, slowest %.1f s (to %s), %d missed tries, %d clips skipped' % (
            js['n'], js['sum'] / js['n'] if js['n'] else 0.0, js['max'][0], js['max'][1] or '-',
            js['miss'], js['skip'])
        dlog(line)
        print('  director: ' + line)
        jump_avg_save(js['n'], js['sum'])
        if stop is self._stop:
            self.status = dict(self.status, on=False, error=why, paused=False)

    def _play(self, k, item, start, length, group, read, send, stop):
        """One shot. True when it has played out; False, with _why set, when
        it was stopped or taken over; 'jump' for a jump from the page."""
        n, shot = item
        # Cards waiting (a summary): at a new moment, never between the
        # shots of one (2026-12-05: one cut the last story in two).
        hn = self._hold_next
        if hn is not None and n != self._prev_n and not stop.is_set():
            self._hold_next = None
            secs, cb = hn
            dlog('holding %.0f s for the summary before moment %s' % (secs, n))
            with self._lock:
                send({'op': 'cmd', 'cmd': 'STOP'})
            if cb:
                try:
                    cb()
                except Exception:
                    pass
            end = time.monotonic() + secs
            while time.monotonic() < end and not stop.is_set() and self._jump is None:
                time.sleep(0.1)
        self._prev_n = n
        # The closing card with no finish in the recording: a still frame,
        # no PLAY into the replay's end (2026-12-05: a 30 s stall there).
        evs = getattr(self, '_evs', None)
        idx = next((c[2] for c in shot['cuts'] if c[2] is not None), None)
        ev = evs[idx] if evs is not None and idx is not None and 0 <= idx < len(evs) else None
        if ev is not None and ev[1] == 'endcard' and len(ev) > 6 and ev[6] == 'nofinish':
            with self._lock:
                send({'op': 'time', 'et': shot['start']})
                send({'op': 'cmd', 'cmd': 'STOP'})
            self.status = dict(self.status, n=n, k=k, phase=shot['phase'], event=idx, ev=list(ev),
                               note=shot['note'], into=round(start, 2), shotAt=round(start, 2),
                               shotLen=round(length, 2))
            dlog('closing card on a still frame, %.0f s' % length)
            end = time.monotonic() + length
            while time.monotonic() < end and not stop.is_set():
                if self._jump is not None:
                    return 'jump'
                time.sleep(0.1)
            return True if not stop.is_set() else False
        # Where the replay is, as a time into the whole reel.
        factor = 8.0 if shot['slow'] else 1.0
        into = lambda now: start + min(length, max(0.0, (now - shot['start']) * factor))
        self._try = 1
        # The pages cover a long jump with a card until it lands (2026-12-05).
        self.status = dict(self.status, jump={'to': round(shot['start'], 1),
                                              'note': shot.get('note') or ''})
        got = self._goto(shot['start'], shot['slow'], read, send, stop)
        for _ in range(2):
            self._try += 1
            # A jump that did not land (rF2 busy loading the spot): ask again
            # before giving up on the shot (2026-12-05: it stopped a stream).
            if got is not False or stop.is_set() or self._why != 'rFactor 2 did not go to the replay time':
                break
            dlog('rF2 missed the jump, again'); print('  director: rF2 missed the jump to %.1f, asking again' % shot['start'])
            got = self._goto(shot['start'], shot['slow'], read, send, stop)
        self.status = dict(self.status, jump=None)
        if got is False and not stop.is_set() and self._why == 'rFactor 2 did not go to the replay time':
            # Still not there: skip this shot, keep the show going.
            dlog('skipped a shot, rF2 never got there')
            if getattr(self, '_jstats', None) is not None: self._jstats['skip'] += 1
            print('  director: skipped the shot at %.1f, rF2 never got there' % shot['start'])
            self._why = None
            return True
        if got is not True:
            return got
        self.status = dict(self.status, n=n, k=k, phase=shot['phase'], event=None,
                           note=shot['note'], into=round(start, 2),
                           shotAt=round(start, 2), shotLen=round(length, 2))
        for at, car, idx, cam, note in shot['cuts']:
            got = self._wait(at, read, stop, into)
            if got is not True:
                return got
            # Camera, then car: the order rF2's panel cuts in.
            with self._lock:
                base, _, setno = (cam or '').partition('@')
                seq = view_seq(base)
                if seq is not None:
                    # A view: its type, then stepped to it. Sent again on
                    # every cut -- a step on from where rF2 is would land
                    # on the wrong one.
                    if cam != self._sent or len(seq) == 1:
                        for kind, adv in seq:
                            send({'op': 'camera', 'type': kind, 'group': group,
                                  'advance': adv})
                        self._sent = cam
                elif base in CAMERAS:
                    kind, advance = CAMERAS[base]
                    if cam != self._sent or not advance:
                        send({'op': 'camera', 'type': kind,
                              'group': int(setno) if setno.isdigit()
                              else (group % 4) + 1 if setno == 'alt' else group,
                              'advance': advance})
                        self._sent = cam
                if car is not None and in_garage(car, at):
                    # Never a car parked in its garage: the race instead.
                    car = on_track_car(at)
                if car is not None:
                    send({'op': 'focus', 'slot': car})
            if not stop.is_set():
                # The event itself too, not only its place in the list: in
                # live mode the list is rebuilt every few seconds, and each
                # page holds its own copy -- an index meant a different
                # event on each.
                evs = getattr(self, '_evs', None)
                ev = list(evs[idx]) if evs is not None and idx is not None                     and 0 <= idx < len(evs) else None
                self.status = dict(self.status, event=idx, ev=ev,
                                   note=note or shot['note'])
        return self._wait(shot['end'], read, stop, into)

    def _goto(self, et, slow, read, send, stop):
        with self._lock:
            self._slow = slow
            r = send({'op': 'time', 'et': et})
            if isinstance(r, tuple) and not r[0]:
                # Refused -- someone is driving, or a different session: say
                # so, rather than "could not take the replay off LIVE".
                self._why = r[1] or 'rFactor 2 refused the replay time'
                return False
            # Paused from the page, it stays paused: the jump is made, the
            # picture waits there.
            send({'op': 'cmd', 'cmd': 'STOP' if self._paused
                  else 'SLOW' if slow else 'PLAY'})
        # Until the game is there: a jump takes it a moment.
        # A long jump takes rF2 longer (it replays up to the spot): 8 min
        # took over 5 s on Spa (2026-12-05). A second per minute, at most 30.
        try:
            last = getattr(self, '_last', None); dist = abs(et - (last if last is not None else et))
        except TypeError:
            dist = 0.0
        limit = 5.0 + min(25.0, dist / 60.0)
        t_send = time.monotonic()
        deadline = t_send + limit
        frm = last if last is not None else et
        tr = getattr(self, '_try', 1)
        def note(what):
            # Every jump, landed or not, with how long it took (2026-12-05:
            # to tune the timeout from real data).
            took = time.monotonic() - t_send
            line = 'jump %s -> %s (%s%s) %s in %.1f s (timeout %.0f s, try %d)' % (
                _clock_txt(frm), _clock_txt(et), '+' if et >= frm else '-',
                _clock_txt(abs(et - frm)), what, took, limit, tr)
            dlog(line)
            print('  director: ' + line)
            st = getattr(self, '_jstats', None)
            if st is not None:
                if what == 'landed':
                    st['n'] += 1; st['sum'] += took
                    if took > st['max'][0]:
                        st['max'] = (took, _clock_txt(et))
                else:
                    st['miss'] += 1
        while time.monotonic() < deadline:
            if stop.is_set():
                self._why = None
                return False
            if self._jump is not None:
                return 'jump'
            now = read()
            if now is not None and abs(now - et) < 1.5:
                self._last = now
                note('landed')
                return True
            time.sleep(0.1)
        note('missed')
        self._why = 'rFactor 2 did not go to the replay time'
        return False

    def _wait(self, target, read, stop, into):
        lost_since = None
        still_since, still_at, kicked = None, None, False
        while not stop.is_set():
            if self._jump is not None:
                return 'jump'
            hu = getattr(self, '_hold_until', None)
            if self._paused and hu is not None and time.monotonic() > hu:
                dlog('pause hold ran out, no resume from the page: resuming')
                print('  director: pause hold ran out, resuming')
                self.resume()
            now = read()
            # Stall watchdog (2026-12-05: froze 90 min after a STOP): playing,
            # not paused, and the clock has not moved -- PLAY again, then skip.
            if now is not None and not self._paused:
                if still_at is None or abs(now - still_at) > 0.2:
                    still_since, still_at, kicked = time.monotonic(), now, False
                elif time.monotonic() - still_since > (20.0 if kicked else 10.0):
                    if not kicked:
                        dlog('stalled at %s: PLAY again' % _clock_txt(now))
                        print('  director: replay stalled, PLAY again')
                        with self._lock:
                            self._send({'op': 'cmd', 'cmd': 'SLOW' if self._slow else 'PLAY'})
                        kicked, still_since = True, time.monotonic()
                    else:
                        dlog('stalled at %s: skipped the shot' % _clock_txt(now))
                        print('  director: replay still stalled, skipping the shot')
                        if getattr(self, '_jstats', None) is not None: self._jstats['skip'] += 1
                        return True
            elif self._paused:
                still_since, still_at, kicked = None, None, False
            if now is None:
                lost_since = lost_since or time.monotonic()
                if time.monotonic() - lost_since > 5.0:
                    self._why = 'lost the replay clock'
                    return False
                time.sleep(0.1)
                continue
            lost_since = None
            # Playing, it moves about a second a second; paused, not at all.
            # Anything else was somebody else's doing.
            if now > self._last + 4.0 or now < self._last - 1.5:
                self._why = 'stopped: the replay was moved by hand'
                return False
            self._last = now
            self.status = dict(self.status, into=round(into(now), 2))
            if now >= target:
                return True
            time.sleep(0.1)
        self._why = None
        return False


DIRECTOR = Director()


# ---------------------------------------------------------------- live mode
#
# A race still running. rF2's replay of the session can be moved while the
# race goes on (tested 30 Nov 2026: jumps, pause, cars, cameras all work --
# once the replay is OFF its "LIVE" end; at "LIVE" it takes no commands and
# END sends it back there). The broadcast is that replay, LIVE_TARGET s
# behind the race: everything up to the race's "now" is already known, so
# each story is shown whole, as in the highlights. When nothing is waiting,
# it jumps forward to LIVE_TARGET behind again; if it ever falls more than
# LIVE_MAX behind, the backlog is dropped and it catches up.
LIVE_TARGET = 120.0
LIVE_MAX = 240.0
LIVE_REACH = 30.0       # how far back a story may start, from where the replay is
LIVE_AHEAD = 25.0       # and how far ahead: later ones come into reach as it plays
LIVE_SETTLE = 8.0       # an event this fresh may still grow (a battle): wait
LIVE_FILLER = 20.0      # with nothing to show, a new car this often
LIVE_MIN_LAG = 95.0   # s: never pick a story closer to live than this (keeps the buffer)
LIVE_BACKLOG = 600.0  # s: a skipped story older than this is not shown later


class LiveDirector:
    """Runs inside a Director: start_live() below."""


INCIDENT_GAP = 10.0   # s: same cars this close in time -> one incident
INCIDENT_CARS = 3     # cars in one incident at most: a group, not the whole field
NO_INCIDENT = ('pit', 'start', 'fcy', 'restart', 'finish', 'fast', 'inv', 'pen')


def incidents(events):
    """Events that are one incident: the cars overlap (A-B battle, A-B
    contact, A-B pass, then B-C pass...) and they happen within
    INCIDENT_GAP s of each other, or during the same battle. Returns a list,
    by event index, of an incident number (shared by its events), or None
    for an event on its own. Pit stops and race-wide moments stay apart.
    The page uses the same rule (incidentsOf) to show one row per incident."""
    n = len(events)
    parent = list(range(n))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    span = []
    for i, e in enumerate(events):
        if e[1] in NO_INCIDENT:
            span.append(None)
            continue
        cars = {c for c in (e[2], e[3]) if c is not None}
        end = e[0] + (e[6] if e[1] == 'battle' and isinstance(e[6], (int, float)) else 0.0)
        span.append((e[0], end, cars))
    order = sorted((i for i in range(n) if span[i]), key=lambda i: span[i][0])
    active = []                         # (end, i) still open
    gcars = {}                          # incident root -> its cars
    for i in order:
        a, b, cars = span[i]
        active = [(x, j) for x, j in active if x + INCIDENT_GAP >= a]
        for _, j in active:
            if span[j][2] & cars:
                # A group of cars, not a chain through the field: never
                # more than INCIDENT_CARS in one incident.
                if len(gcars.get(find(j), span[j][2]) | gcars.get(find(i), cars)) > INCIDENT_CARS:
                    continue
                merged = gcars.get(find(j), span[j][2]) | gcars.get(find(i), cars)
                parent[find(i)] = find(j)
                gcars[find(j)] = merged
        active.append((b, i))
    out = [None] * n
    size = {}
    for i in range(n):
        if span[i]:
            size[find(i)] = size.get(find(i), 0) + 1
    for i in range(n):
        if span[i] and size[find(i)] > 1:
            out[i] = find(i)
    return out


def _whole(evs, idx, groups, ok):
    """idx plus every other event of the same incidents, that passes ok."""
    want = {groups[i] for i in idx if groups[i] is not None}
    if not want:
        return list(idx)
    more = [j for j, g in enumerate(groups) if g in want and j not in idx and ok(j)]
    return sorted(set(idx) | set(more))


def _moment(e):
    """When an event is shown from, for the live director's reach: a pit
    stop by its rejoin (that is the part shown), anything else by itself."""
    if e[1] == 'pit' and len(e) > 10 and e[10] is not None:
        return e[10]
    return e[0]


def _pick(hs, evs):
    """Of the stories ready to show, the one highest up the order (then the
    earliest): the leader's pit stop before a fight for P31."""
    def best(h):
        ps = [evs[i][4] for i in h['events'] if evs[i][4]]
        whole = any(evs[i][1] in CONTEXT for i in h['events'])  # the start, a yellow
        return (0 if whole else 1, min(ps) if ps else 99, h['start'])
    return min(hs, key=best)


def _plan_ahead(evs, kinds, shown, P, L, lead, horizon=150.0, first=None):
    """What the live director will do over the next `horizon` seconds of
    race, worked out the way it actually picks (the loop in _live_run): one
    story at a time, each played whole, whatever happens meanwhile skipped.
    [[et, kind, car, 'show', s from now until on screen] or
     [et, kind, car, 'skip', None], ...] -- for the commentator page."""
    key = lambda i: (round(evs[i][0], 1), evs[i][1], evs[i][2])
    done = set(shown)
    pool = [i for i, e in enumerate(evs)
            if e[1] in kinds and _battle_ok(e) and _live_done(e, L)
            and P - LIVE_REACH <= _moment(e) <= P + horizon and key(i) not in done]
    out = []
    groups = incidents(evs)
    t, wall = P, 0.0                    # replay position; seconds from now
    forced = [i for i, e in enumerate(evs) if key(i) in first] if first else []
    if forced:
        pool += [i for i in forced if i not in pool]
    for _ in range(200):
        left = [i for i in pool if key(i) not in done]
        if not left or t > P + horizon:
            break
        if forced:
            # The story already committed to comes next, whatever else.
            cand, forced = forced, None
            m = min(_moment(evs[i]) for i in cand)
            if m - LIVE_AHEAD > t:
                wall += m - LIVE_AHEAD - t
                t = m - LIVE_AHEAD
        else:
            cand = [i for i in left if t - LIVE_REACH <= _moment(evs[i])
                    <= min(t + LIVE_AHEAD, L + wall - LIVE_MIN_LAG)]
        if not cand:
            # Quiet: the replay plays on until the next one comes in reach.
            nxt = min(_moment(evs[i]) for i in left if _moment(evs[i]) > t) if any(
                _moment(evs[i]) > t for i in left) else None
            if nxt is None:
                break
            wall += max(0.0, nxt - LIVE_AHEAD - t)
            t = max(t, nxt - LIVE_AHEAD)
            continue
        cand = _whole(evs, cand, groups, lambda j: key(j) not in done and evs[j][1] in kinds and _battle_ok(evs[j]))
        h = _pick(highlights(evs, cand, lead), evs)
        for i in h['events']:
            done.add(key(i))
            e = evs[i]
            out.append([e[0], e[1], e[2], 'show',
                        round(wall + max(0.0, e[0] - lead - h['start']), 1)])
        wall += max(1.0, h['end'] - h['start'])
        t = max(t + 1.0, h['end'])
        for i in left:                  # gone by while that one played
            if key(i) not in done and _moment(evs[i]) < t - LIVE_REACH:
                done.add(key(i))
                e = evs[i]
                out.append([e[0], e[1], e[2], 'skip', None])
    return out


def _live_done(e, L):
    """Whether an event's whole story has happened by race time L: a pit
    stop is shown by its rejoin, so not before the car has moved off."""
    if e[1] == 'pit' and len(e) > 10 and e[9] is not None:
        return e[10] is not None and e[10] + PIT_GOING <= L - LIVE_SETTLE
    return True


def _live_filler(t):
    """The car worth watching at race time t when no story is on: the
    closest fight on the road, else the leader."""
    # The fight highest up the order, not the tightest one.
    o = _order_at(t)
    for k, (cid, gap, out) in enumerate(o):
        if k and gap is not None and gap < 1.5 and not out and not o[k - 1][2]:
            return cid
    # Else the highest placed car still out on track -- not a leader who has
    # turned into the pits (after the flag, or mid-race).
    return on_track_car(t)


LIVE_GO_BACK = True     # replay a story that overlapped the one just shown


def _live_go_back(self, evs, h, kinds, shown, L, lead, mode, group, read, send, stop, k,
                  live_fn):
    """After story h: every story that happened while it played and was not
    shown, each told whole and marked REPLAY on screen -- as the highlights'
    Directed mode does (highlights(): each story whole, the next one after
    it, going back in time) -- then back to where the replay was, which the
    live loop then catches up from. Returns the shot counter."""
    key = lambda i: (round(evs[i][0], 1), evs[i][1], evs[i][2])
    a, b = h['start'], h['end']
    ok = lambda j: evs[j][1] in kinds and _battle_ok(evs[j]) and key(j) not in shown
    over = [i for i, e in enumerate(evs)
            if ok(i) and _live_done(e, L) and a - 2.0 <= _moment(e) <= b]
    if not over:
        return k
    over = _whole(evs, over, incidents(evs), ok)
    resume = read()
    if resume is None:
        return k
    for h2 in highlights(evs, over, lead):
        if stop.is_set() or getattr(self, '_replay', None) is not None:
            break
        if not any(key(j) not in shown for j in h2['events']):
            continue
        # Not if it would leave the replay too far behind the race.
        L2 = live_fn()
        if L2 is not None and (L2 - resume) + (h2['end'] - h2['start']) > LIVE_MAX - 20.0:
            break
        for j in h2['events']:
            shown.add(key(j))
        first = min(h2['events'], key=lambda n: (evs[n][4] or 99, evs[n][0]))
        self.status = dict(self.status, note='Replay: ' + evs[first][1])
        print('  director: REPLAY of %s at %d:%02d (overlapped the last story)'
              % (evs[first][1], h2['start'] // 60, h2['start'] % 60))
        done = True
        for s in shots(h2, evs, lead, mode):
            s = dict(s, phase='replay')        # the page shows REPLAY over it
            k += 1
            got = self._play(k, (k, s), 0.0, shot_length(s), group, read, send, stop)
            if got is not True or getattr(self, '_replay', None) is not None or stop.is_set():
                done = False
                break
        if not done:
            break
    if not stop.is_set() and getattr(self, '_replay', None) is None:
        self._goto(resume, False, read, send, stop)
    return k


LIVE_WAIT = 2.0          # s between tries while rF2 is not in a session yet


def _live_run(self, events_fn, live_fn, groups, lead, mode, group, read, send, stop):
    kinds = {k for g in groups for k in GROUPS.get(g, ())}
    shown = set()                      # (et, kind, car) of every event shown
    k = 0
    filler_at = 0.0
    live_from = None                   # replay time when the director began
    self._sent = None
    why = None
    try:
        # First, off the LIVE end: a jump puts the replay under control.
        # rF2 not in a session yet, or only just (exporter.rf2_ready): the
        # director stays on and tries again every LIVE_WAIT s. Driving, a
        # different session, your own car online, the 2 GB limit: off.
        while not stop.is_set():
            L = live_fn()
            if L is not None:
                if self._goto(max(0.0, L - LIVE_TARGET), False, read, send, stop) is True:
                    if self.status.get('phase') == 'waiting':
                        self.status = dict(self.status, note=None, phase='live')
                    break
                w = self._why or ''
                if 'not in a session' not in w and 'not ready' not in w:
                    raise RuntimeError(w or 'could not take the replay off LIVE')
            self.status = dict(self.status, phase='waiting',
                               note='Waiting for rFactor 2 to be in a session')
            stop.wait(LIVE_WAIT)
        while not stop.is_set():
            # Settings changed on the page while running: taken up here,
            # without a restart (which would jump back to LIVE_TARGET).
            cfg, self._live_cfg = getattr(self, '_live_cfg', None), None
            if cfg is not None:
                groups, lead, mode, group = cfg
                kinds = {k for g in groups for k in GROUPS.get(g, ())}
            L, P = live_fn(), read()
            if L is None or P is None:
                time.sleep(0.5)
                continue
            lag = L - P
            self.status = dict(self.status, lag=round(lag, 1), live=round(L, 1),
                               phase='live')
            if lag > LIVE_MAX:
                # Fallen too far behind: drop the backlog, catch up.
                self._goto(L - LIVE_TARGET, False, read, send, stop)
                continue
            evs = events_fn()
            self._evs = evs
            want, self._replay = getattr(self, '_replay', None), None
            if want is not None:
                # The commentator asked for an earlier moment: that story,
                # whole, then on with the race (catching up if far behind).
                i = next((n for n, e in enumerate(evs) if abs(e[0] - want[0]) < 0.05
                          and e[1] == want[1] and e[2] == want[2]), None)
                if i is not None:
                    h = highlights(evs, [i], lead)[0]
                    for j in h['events']:
                        shown.add((round(evs[j][0], 1), evs[j][1], evs[j][2]))
                    print('  director: REPLAY of %s at %d:%02d (earlier moment)'
                          % (evs[i][1], h['start'] // 60, h['start'] % 60))
                    view, self._replay_view = getattr(self, '_replay_view', None), None
                    for s in view_shots(h, evs, lead, mode, view):
                        s = dict(s, phase='replay')    # back in time: REPLAY on screen
                        k += 1
                        got = self._play(k, (k, s), 0.0, shot_length(s), group, read,
                                         send, stop)
                        if got is not True or self._replay is not None:
                            break
                    filler_at = time.monotonic()
                    # Back to where the race is, not on from the past.
                    L2 = live_fn()
                    if L2 is not None and self._replay is None and not stop.is_set():
                        self._goto(max(0.0, L2 - LIVE_TARGET), False, read, send, stop)
                    continue
            # What comes next is decided once and kept to: the story
            # committed to (self._next) is played next, whatever turns up
            # meanwhile -- only a replay asked for from the page goes first.
            # Not yet in reach: wait for it (filler) rather than slip in another.
            ekey = lambda i: (round(evs[i][0], 1), evs[i][1], evs[i][2])
            nxt = getattr(self, '_next', None)
            if nxt:
                idx = [i for i in range(len(evs)) if ekey(i) in nxt and _battle_ok(evs[i])]
                if not idx:
                    self._next = nxt = None     # gone from the list (re-worked): decide again
            if not nxt:
                cand0 = [i for i, e in enumerate(evs)
                         if e[1] in kinds and _battle_ok(e) and _live_done(e, L)
                         and ekey(i) not in shown
                         and P - LIVE_REACH <= _moment(e) <= min(L - LIVE_MIN_LAG, P + LIVE_AHEAD)]
                if cand0:
                    groups = incidents(evs)
                    cand0 = _whole(evs, cand0, groups, lambda j: (
                        evs[j][1] in kinds and _battle_ok(evs[j]) and _live_done(evs[j], L) and ekey(j) not in shown))
                    h0 = _pick(highlights(evs, cand0, lead), evs)
                    self._next = nxt = {ekey(i) for i in h0['events']}
                else:
                    # Nothing in reach: commit to the first the plan would show.
                    try:
                        items = _plan_ahead(evs, kinds, shown, P, L, lead)
                        first = next((it for it in items if it[3] == 'show'), None)
                        if first is not None:
                            k0 = (round(first[0], 1), first[1], first[2])
                            self._next = nxt = {k0}
                    except Exception:
                        pass
            try:
                self._plan = {'at': P, 'items': _plan_ahead(evs, kinds, shown, P, L, lead,
                                                             first=nxt)}
            except Exception:
                self._plan = None
            cand = []
            if nxt:
                idx = [i for i in range(len(evs)) if ekey(i) in nxt and _battle_ok(evs[i])]
                if idx:
                    groups = incidents(evs)
                    idx = _whole(evs, idx, groups, lambda j: (
                        evs[j][1] in kinds and _battle_ok(evs[j]) and _live_done(evs[j], L) and ekey(j) not in shown))
                if idx and min(_moment(evs[i]) for i in idx) <= min(L - LIVE_MIN_LAG,
                                                                     P + LIVE_AHEAD) \
                        and all(_live_done(evs[i], L) for i in idx):
                    cand = idx
            if cand:
                self._next = None
                hs = highlights(evs, cand, lead)
                h = _pick(hs, evs)
                for i in h['events']:
                    shown.add((round(evs[i][0], 1), evs[i][1], evs[i][2]))
                done_ok = True
                for s in shots(h, evs, lead, mode):
                    k += 1
                    length = shot_length(s)
                    got = self._play(k, (k, s), 0.0, length, group, read, send, stop)
                    if got is not True or getattr(self, '_replay', None) is not None:
                        done_ok = False
                        break
                    filler_at = time.monotonic()
                if stop.is_set():
                    break
                # Something else happened while that story played: go back
                # for it straight away, marked REPLAY on screen, then on from
                # where the race was -- as a TV director does. Every one
                # that overlapped, each whole, in the highlights' order.
                if done_ok and LIVE_GO_BACK:
                    k = _live_go_back(self, evs, h, kinds, shown, L, lead, mode, group,
                                      read, send, stop, k, live_fn)
                    filler_at = time.monotonic()
                continue
            # Nothing waiting. A quiet spell, and on schedule: a story that
            # was skipped while another one played, shown now as a replay --
            # the highest placed first, then the most recent. Only ones from
            # since the director started, and not older than LIVE_BACKLOG.
            if lag <= LIVE_TARGET + 15.0:
                if live_from is None:
                    live_from = P
                missed = [i for i, e in enumerate(evs)
                          if e[1] in kinds and _battle_ok(e) and _live_done(e, L)
                          and (round(e[0], 1), e[1], e[2]) not in shown
                          and max(live_from, P - LIVE_BACKLOG) <= _moment(e) < P - LIVE_REACH]
                missed = _top_battles(evs, missed)
                if missed:
                    i = min(missed, key=lambda n: (evs[n][4] or 99, -evs[n][0]))
                    self.status = dict(self.status, note='Earlier: ' + evs[i][1])
                    self._replay = (evs[i][0], evs[i][1], evs[i][2])
                    continue
            # Nothing waiting. Too far behind: forward to LIVE_TARGET.
            # Forward only, never past LIVE_TARGET: the buffer is what lets
            # every story be seen coming.
            if lag > LIVE_TARGET + 15.0:
                self._goto(max(P, L - LIVE_TARGET), False, read, send, stop)
                filler_at = 0.0
            # The car being followed has gone into the pits (or retired):
            # pick another now, not at the next LIVE_FILLER.
            fc = getattr(self, '_filler_car', None)
            if fc is not None and on_track_car(P, fc) != fc:
                filler_at = 0.0
            if time.monotonic() - filler_at > LIVE_FILLER:
                car = _live_filler(P)
                self._filler_car = car
                if car is not None:
                    # Mostly trackside; every other filler on a car in a
                    # fight (the chasing one, see _live_filler), its onboard
                    # -- and now and then (one in three) a lone car's.
                    self._fill_n = getattr(self, '_fill_n', 0) + 1
                    fight = len(battle_group(car, P)) > 1
                    onb = mode != 'keep' and (self._fill_n % 2 == 0 if fight
                                              else self._fill_n % 3 == 0)
                    cam = ((_cams(car, 'forward') or ['cockpit'])[0]) if onb else 'trackside'
                    base = cam.partition('@')[0]
                    with self._lock:
                        if mode != 'keep':
                            seq = view_seq(base)
                            if seq is not None:
                                for kind, adv in seq:
                                    send({'op': 'camera', 'type': kind, 'group': group,
                                          'advance': adv})
                            else:
                                kind, adv = CAMERAS.get(base, CAMERAS['trackside'])
                                send({'op': 'camera', 'type': kind, 'group': group,
                                      'advance': adv})
                            self._sent = cam
                        send({'op': 'focus', 'slot': car})
                filler_at = time.monotonic()
            self.status = dict(self.status, event=None, note='Following Race')
            self._last = read() or self._last
            time.sleep(1.0)
    except Exception as e:
        why = str(e)
    if stop is not self._stop:
        return                         # replaced by a new start: not ours to mark off
    self.status = dict(self.status, on=False, error=why or self.status.get('error'),
                       paused=False)


def _start_live(self, events_fn, live_fn, groups, lead, mode, group, read, send):
    self.stop()
    send = _logged(send)
    self._next = None                  # nothing committed from an earlier run
    self._stop = threading.Event()
    self._send, self._paused, self._jump = send, False, None
    self._last = 0.0
    self.status = {'on': True, 'n': 0, 'total': 0, 'title': 'Live', 'event': None,
                   'note': 'Live: going to %d s behind' % LIVE_TARGET, 'phase': 'live',
                   'error': None, 'paused': False, 'k': 0, 'into': 0.0, 'length': 0.0,
                   'reel': [], 'live': None, 'lag': None}
    self._thread = threading.Thread(
        target=_live_run, args=(self, events_fn, live_fn, groups, lead, mode, group,
                                read, send, self._stop), daemon=True)
    self._thread.start()
    return True, ''


Director.start_live = _start_live


def _replay_event(self, et, kind, car, view=None):
    """Live director: show this earlier event next (after the shot on screen),
    from view: 'trackside', 'onboard' or 'both' (see view_shots); None, the
    director's own choice."""
    if not self.status.get('on') or self.status.get('title') != 'Live':
        return False, 'the live director is not running'
    self._replay_view = view if view in ('trackside', 'onboard', 'both') else None
    self._replay = (float(et), kind, car)
    return True, ''


Director.replay_event = _replay_event


def _live_settings(self, groups, lead, mode, group):
    """Live director: new settings from the page, used from the next story."""
    if not self.status.get('on') or self.status.get('title') != 'Live':
        return False, 'the live director is not running'
    self._live_cfg = (list(groups), float(lead), mode, int(group))
    return True, ''


Director.live_settings = _live_settings
