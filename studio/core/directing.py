"""Who directs the highlights: something outside Studio.

  a rule set    directors\\<name>.py: a program with one function, direct(r),
                for any race. r (class Race here) is everything it can ask.
  a script      JSON text for one race, for example written by an AI that has
                read the race report (report() here). Only data.

Both give the same: a list of cuts. Studio checks each one (check() here) and
plays them with its own rules: shortest view, TV while side by side, merging.

The way of the data:
  main.py _race_view()  makes a Race (r) of the race that is open
  report() and prompt_race()   r as text for an AI, which answers with a script
  run()                 a rule set's direct(r) in a thread of its own, at most LIMIT seconds
  check()               cuts -> [(event, pick)], or Bad with every mistake named
  remarks()             what is allowed but probably not meant (scripts only)
  main.py _set_reel()   the picks become the Reel ticks: checks/<race>.picks.json
  main.py _clip(), _parts(), _plan() and reel.py   picks -> clips with cameras

Words used here:
  car, slot    rF2's slot number of a car. It keeps it when the driver changes.
  t            seconds in the replay. Race time ("clock") is t - r.green.
  cut          what a script or a rule set gives: a dict with the KEYS below.
  pick         what is left of a cut after the check, with Studio's own names: cam, shots,
               before, after, film, part, say, say2 (comment, comment2), cards, scene,
               auto (the score), moment (an event made for this cut), moved.
  moment       an event of kind 'moment': a cut that names a time and a car, no event.
Used by app/main.py, script_tab.py, direction_tab.py and remote.py."""
import passinfo
import eventrules
import bisect
import collections
import ctypes
import datetime                      # noqa: F401  (these are here so that the exe has them for rule sets)
import functools                     # noqa: F401
import hashlib
import heapq                         # noqa: F401
import itertools                     # noqa: F401
import json
import math
import os
import random                        # noqa: F401
import re
import statistics                    # noqa: F401
import threading
import time
import traceback

import drivers
import filming
import moments
import raceread
import radar
import reel

LIMIT = 60               # s a rule set may think. The text for the AI says it too (prompt_rules)
MAX = 512 * 1024         # bytes of a file, and characters of pasted text, that are looked at. A script or rule set is far smaller
SHIPPED = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'directors')
PROMPTS = os.path.join(os.path.dirname(SHIPPED), 'prompts')
CAM_WORD = {v: k for k, v in filming.CAMERAS.items()}      # Studio's own camera name -> the word in scripts, rule sets and styles


class Bad(Exception):
    """Something in a rule set or direction that cannot be used. Its text is shown to the user
    and, with "Copy mistakes for AI", sent to the AI: write it so that both understand it."""


def seconds(clock):
    """'1:14.4', '1:02:03' or '74.4' -> seconds"""
    s = str(clock).strip()
    if not re.fullmatch(r'-?(\d+:){0,2}\d+(\.\d+)?', s):
        raise ValueError
    v = 0.0
    for x in s.lstrip('-').split(':'):
        v = v * 60 + float(x)
    return -v if s.startswith('-') else v


# -------------------------------------------------------------------- the race
# ATTENTION: the docstrings of the methods of Race are not only for programmers. _help() puts the
# signature and docstring of every method without a leading _ into the text an AI gets to write a rule
# set with. A changed docstring is a changed program: explain things in # comments instead. A new
# public method is offered to every rule set at once; a removed one breaks the users' rule sets.
#
# The records it reads, race['raw'] (made by raceread.py):
#   order      [(t, [slot, first place first])], the running order, corrected by moments.py
#   order_rf2  the same as rF2 wrote it
#   cross      {slot: [(t, laps done before it, line, lap time; 0 or less = none)]}, line 0 = the finish line, 1 and 2 = the sectors
#   plan       [(from t, laps, end t)], the end of the race as rF2 planned it
#   track      {slot: table of t, x, z}
class Race:
    """What a rule set sees of the race. Times (t) are seconds in the replay;
    cars are slot numbers. Everything comes from the replay's own records."""

    # events: Studio's list, with the user's copies. style: {(section, setting): value} (filming.py).
    # focus: cars ticked in Auto highlights. The functions come from the main window, so that a rule
    # set gets the same answers as the video: plan(picks, with_shots) -> [(from, to, shots)],
    # clip(event, pick) -> dict(before, after, camera, film, shots), own_camera(event), hidden(event)
    # (True = the user hid it or marked it wrong). numbers: {slot: car number typed or recorded}.
    # stop_words(car, stop) -> the work done at a stop in words. main.py also makes a Race with only
    # the first three arguments, for the finish events.
    # Making one costs up to a second on a long race: it works out how each pass happened.
    def __init__(self, race, events, style, focus=(), plan=None, clip=None, own_camera=None, hidden=lambda e: False, numbers=None, stop_words=None, never=''):
        self._stop_words, self.never = stop_words, never       # never: what the AI must not write about
        self._numbers, self._codes = numbers or {}, {}
        self._race, self._plan, self._clip, self._own = race, plan, clip, own_camera
        # The number of an event in scripts and in the AI's text is its place in this list. So the numbers
        # move when the list changes: a copy the user makes, other event rules, a newer Studio. check_one()
        # therefore also looks at the time.
        self._all = dict(enumerate(e for e in events if e['kind'] != 'moment'))
        # copies: what a rule set changes in them does not reach Studio's own list
        ev = [dict(e, id=i) for i, e in self._all.items()]
        self.style = dict(style)
        self.minutes = style['highlights', 'length']
        self.cameras = {k: style['camera mix', k] for k in filming.CAMERAS}        # weight per camera, from the style
        self.focus = set(focus)
        self.first_lap = next((e for e in ev if e['kind'] == 'first lap' and not e.get('copy')), None)
        self.events = [e for e in ev if e['kind'] != 'finish' and not hidden(self._all[e['id']])]        # the finish: finishers()
        self._orders = race['raw']['order']
        self.drs = raceread.drs(race)          # {} = a race without DRS
        try:                                   # how each pass happened, and the busy spells (user 2026-12-18)
            self.passhow = eventrules.call('pass_how', race, self.events, default=passinfo.how) or {}
        except Exception:
            self.passhow = {}
        self.busy = eventrules.call('busy', self.events, default=passinfo.busy) or []
        self._busy_ids = {e['id'] for b in self.busy for e in b}
        self._order_t = [o[0] for o in self._orders]
        self._fresh_t = [o[0] for o in race['raw'].get('order_rf2', self._orders)]      # rF2's own records, without the rows moments.drop_out() adds
        self.green = next((e['t'] for e in ev if e['kind'] == 'start'), 0.0)
        # cars that raced: in the running order at least once, with positions, and not the safety car
        ran = {c for _, o in self._orders for c in o}
        self.cars = sorted(c for c in race['roster'] if c in ran and not race['roster'][c].get('safetyCar') and len(race['raw']['track'].get(c) or ()))
        self._ts, self._fights, self._laps = {}, {}, {}          # worked out once: times of the positions, battles(), laps()
        for e in self.events:                        # the lap as laps() counts it, the same everywhere
            if e['car'] is not None and e['lap']:
                e['lap'] = self.lap_at(e['car'], e['t'])
        self.length = race['length']
        # how many cars have a driver of this name: with more than one, name() adds the car's number
        self._called = collections.Counter(n for c in self.cars for n in drivers.names(race, c))

    # who
    def name(self, car, t=None):
        """The driver's name. In a shared car: who drives it at t, or without t the car itself, like "car 20".
        With the car's number when two cars have a driver of that name."""
        if t is None and self.shared(car):
            return 'car %s' % self.code(car)
        n = drivers.at(self._race, car, self.length if t is None else t)
        return '%s #%s' % (n, self.number(car) or 'slot %s' % car) if self._called.get(n, 0) > 1 else n

    def shared(self, car):
        """True when more than one driver drives this car in the race."""
        return len(self.drivers(car)) > 1

    def drivers(self, car):
        """Everyone who drives this car, in the order they first do."""
        return drivers.names(self._race, car)

    def stints(self, car):
        """[(from, name)]: who drives it from when."""
        return drivers.rows(self._race, car)

    def label(self, car):
        """The name; for a shared car its number and all its drivers."""
        return '%s: %s' % (self.name(car), ', '.join(self.drivers(car))) if self.shared(car) else self.name(car)

    def _with_number(self, n, car):
        return '%s #%s' % (n, self.number(car) or 'slot %s' % car) if self._called.get(n, 0) > 1 else n

    def file(self, car):
        """The car's own file, like 20_AMR_SPA26.VEH."""
        return self._race['roster'].get(car, {}).get('vehicle') or ''

    def number(self, car):
        """The car's number: typed in Cars, or from the recorder or the results file; else the
        number its car file begins with. '' = not known."""
        return str(self._numbers.get(car) or '') or (re.match(r'\d{1,3}(?=[_\W])', self.file(car)) or [''])[0]

    def code(self, car):
        """A short sign for the car, for a long text: its number, with a letter when more cars have it."""
        if not self._codes:
            by = collections.defaultdict(list)
            for c in self.cars:
                by[self.number(c)].append(c)
            for n, cars in by.items():
                for i, c in enumerate(cars):
                    self._codes[c] = 'slot%s' % c if not n else n if len(cars) == 1 else n + (chr(97 + i) if i < 26 else '_%d' % i)
        return self._codes.get(car, 'slot%s' % car)

    def _plan_row(self):
        """rF2's plan of the race (from, laps, end) in force at the last crossing of the line in this recording,
        or None. over(), planned() and final_t() all take this one row. Not the row in force at the green:
        EchoPark 16 Dec 2026 has rows from before the race too, (0.0, 90 laps, 35.0 s) among them."""
        line = [t for c in self.cars for t, _ in self.laps(c)]
        plan = self._race['raw'].get('plan') or []
        if not line or not plan:
            return None
        last = max(line)
        return ([p for p in plan if p[0] <= last] or plan[:1])[-1]

    def over(self):
        """Was the race over in this recording? By the end rF2 itself had planned (a time or a
        number of laps). None = the replay does not say."""
        row = self._plan_row()
        if row is None:
            return None
        line = [(t, n) for c in self.cars for n, (t, _) in enumerate(self.laps(c), 1)]
        last = max(line)[0]
        _, laps, end = row
        if 0 < end < 1e30:
            return last >= end
        return max(n for _, n in line) >= laps if 0 < laps < 2 ** 31 - 1 else None

    def planned(self):
        """The planned end as a time in the replay, or None."""
        row = self._plan_row()
        return row[2] if row and self.green <= row[2] < 1e30 else None

    def group(self, car):
        """The class it raced in: from the results file, else the car model."""
        r = (self._race.get('results') or {}).get(car) or {}
        return r.get('group') or self._race['roster'].get(car, {}).get('carClass') or ''

    # when
    def clock(self, t):
        """t as race time, like 1:14.4."""
        return raceread.clock(t - self.green)

    def order(self, t):
        """Running order at t: a list of cars, first place first."""
        i = bisect.bisect_right(self._order_t, t) - 1
        return [c for c in self._orders[max(0, i)][1] if c in self.cars] if self._orders else []

    def place(self, car, t):
        """Position at t (1 = first), or None."""
        o = self.order(t)
        return o.index(car) + 1 if car in o else None

    def behind(self, car, t):
        """The car right behind it in the running order, or None."""
        return raceread.behind(self._race, car, t)

    def laps(self, car):
        """[(time at the finish line, lap time or None)] of every lap."""
        if car not in self._laps:
            # each crossing in the replay has the number of laps done before it. The line crossed from the
            # grid has 0 and no sector before it: not a lap. A number that comes twice: the later one ends that lap.
            by, sector = {}, False
            for x in sorted(self._race['raw']['cross'].get(car, ())):
                if x[0] <= self.green:
                    continue
                if x[2]:
                    sector = True
                elif x[1] or sector:
                    by[x[1]] = (x[0], x[3] if x[3] > 0 else None)
            self._laps[car] = [by[n] for n in sorted(by)]
        return list(self._laps[car])

    def finish(self, car):
        """The last time it crossed the finish line, or None."""
        return max((t for t, _ in self.laps(car)), default=None)

    def final_t(self):
        """When to take the finishing order: just before the first car crosses the line once the planned
        race time is up. Not the end of the replay: cars that are back in the garage are gone from the order there."""
        row = self._plan_row()                                   # the plan in force at the last crossing, as over()
        if row is None:
            return self.length
        _, laps, end = row
        if 0 < end < 1e30:                                       # a race on time: the first car on the lead lap over the line once it is up
            done = {c: sum(t < end for t, _ in self.laps(c)) for c in self.cars}
            most = max(done.values(), default=0)
            line = sorted(t for c in self.cars if done[c] == most for t, _ in self.laps(c) if t >= end)
        elif 0 < laps < 2 ** 31 - 1:                             # a race on laps: the first car to complete them
            line = sorted(L[laps - 1][0] for L in map(self.laps, self.cars) if len(L) >= laps)
        else:
            line = []
        return line[0] - .01 if line else self.length

    # The docstring's last sentence means: cars that never took the flag come after the others, in the
    # running order of just before the first car finished.
    def final_order(self):
        """The finishing order as rF2's results have it: most laps first, then who crossed the line
        first; each car with its first crossing once the race time is up. Cars that never took the flag after it."""
        t0 = self.final_t() + .01
        done = []
        for c in self.cars:
            t = min((x for x, _ in self.laps(c) if x >= t0), default=None)
            if t is not None:
                done.append((-sum(x <= t for x, _ in self.laps(c)), t, c))
        if not done:
            return self.order(self.length)
        fin = [c for _, _, c in sorted(done)]
        return fin + [c for c in self.order(t0 - .01) if c not in fin]

    # The order of the list is the finishing order, not the order in which they cross the line (several
    # classes: the second in the list can cross after the third). The time is finish(), the car's LAST
    # crossing. Normally rF2 writes none after the flag: read from 19 finished races, it was the car's first
    # crossing after the flag for every winner but one class winner, 3.8 s later (30 Dec 2026).
    def winners(self):
        """[(car, class, time at the line, text)]: who wins the race, then who wins each other class, as they cross the line. [] while the race is not over."""
        if self.over() is False:
            return []
        final = [c for c in self.final_order() if self.finish(c) is not None]
        several, out, seen = len({self.group(c) for c in self.cars}) > 1, [], set()
        for c in final:
            g, t = self.group(c), self.finish(c)
            if g in seen or (out and t < out[0][2]):         # its last crossing is from before the race was over: it did not finish
                continue
            seen.add(g)
            if not out:
                text = '%s wins the race%s' % (self.name(c, t), ' and the %s class' % g if several and g else '')
            else:
                text = '%s wins the %s class' % (self.name(c, t), g)
            out.append((c, g, t, text))
        return out

    def finishers(self):
        """[(car, class, time at the line)] of every car that finished, as they crossed it: the first
        crossing once the race winner was home."""
        w = self.winners()
        out = [(c, self.group(c), min((t for t, _ in self.laps(c) if t >= w[0][2]), default=None)) for c in self.cars] if w else []
        return sorted((x for x in out if x[2] is not None), key=lambda x: x[2])

    def finish_events(self):
        """The finish for the Events list: one event for every car that finished."""
        fin, won = self.finishers(), {c: x for c, _, _, x in self.winners()}
        cars = {x[0] for x in fin}
        done = [c for c in self.final_order() if c in cars]
        out = []
        for c, g, t in fin:
            mates = [x for x in done if self.group(x) == g]
            text = '%s finishes%s%s' % (self.name(c, t), ' P%d' % (done.index(c) + 1) if c in done else '',
                                        ', P%d in the %s class' % (mates.index(c) + 1, g) if g and c in mates and len({x[1] for x in fin}) > 1 else '')
            out.append(dict(t=t, kind='finish', car=c, other=None, lap=sum(x[0] <= t for x in self.laps(c)), clock=self.clock(t), text=won.get(c, text), late=True,
                            raw='S/F crossing at %.2f' % t, proven=True))
        return out

    def finishes(self):
        """Ready cuts of every winner crossing the line, by the style's [finish] settings ([] if it is switched off)."""
        f = lambda k: self.style['finish', k]
        return [dict(at=t, film=c, camera=CAM_WORD[f('camera')], before=min(f('before'), t), after=min(f('after'), self.length - t), title=x, comment=x, late=True)
                for c, _, t, x in self.winners()] if f('show') else []

    # (x, z, heading, km/h) or None: radar.pose, with the car's list of times kept between calls
    def _pose(self, car, t):
        if car not in self._ts:
            tr = self._race['raw']['track'].get(car)
            self._ts[car] = tr.col(0) if tr and len(tr) else None
        return radar.pose(self._race, self._ts[car], car, t)

    def speed(self, car, t):
        """km/h, or None."""
        p = self._pose(car, t)
        return p and p[3]

    def distance(self, a, b, t):
        """Metres between two cars, straight line, or None."""
        p, q = self._pose(a, t), self._pose(b, t)
        return math.hypot(p[0] - q[0], p[1] - q[1]) if p and q else None

    # [dict(t_in, box, go, out, ...)] of pitstops.py: into the lane, stops in the box, drives off, out of
    # the lane, all times in the replay; one that is not known is None. race['pits'] can be a pair.
    def _stops(self, car):
        p = self._race.get('pits')
        return ((p[0] if isinstance(p, (tuple, list)) else p) or {}).get(car, ())

    def in_pits(self, car, t):
        """True while it is in the pit lane."""
        return any((s['t_in'] or s['box'] or 0) <= t <= (s['out'] or s['go'] or self.length) for s in self._stops(car))

    def battles(self, gap=1.0, laps=3):
        """[(car behind, car ahead, first lap, last lap, smallest gap in s)]: next to each other within `gap` s at the finish line, `laps` laps running or more."""
        if (gap, laps) not in self._fights:
            at = collections.defaultdict(dict)                      # car -> lap -> time
            for c in self.cars:
                for n, (t, _) in enumerate(self.laps(c), 1):
                    at[c][n] = t
            run, out = {}, []
            # lap by lap; run: {(behind, ahead): (first lap, smallest gap)} of the pairs that are close now. One lap
            # more than there are (+ 2), so that a fight that lasts to the end is closed too.
            for n in range(1, max((len(v) for v in at.values()), default=0) + 2):
                o = sorted((v[n], c) for c, v in at.items() if n in v)
                near = {(q, p): b - a for (a, p), (b, q) in zip(o, o[1:]) if b - a <= gap}
                for k in [k for k in run if k not in near]:
                    f, g = run.pop(k)
                    if n - f >= laps:
                        out.append(k + (f, n - 1, g))
                for k, g in near.items():
                    f, g0 = run.get(k, (n, g))
                    run[k] = f, min(g, g0)
            self._fights[gap, laps] = sorted(out, key=lambda x: x[2])
        return self._fights[gap, laps]

    def exchanges(self, gap=10.0):
        """[[event, ...]]: passes, contacts and times side by side of the same two cars, each within `gap` s of the one before
        (of the end of a time side by side): one fight, to be shown in one go. Two events or more."""
        out, open_ = [], {}
        for e in self.events:
            if e['kind'] not in ('pass', 'contact', 'side by side') or e.get('copy') or e.get('other') is None or e['car'] is None or e['t'] < self.green:
                continue
            # the same two cars, whoever is in front
            k = frozenset((e['car'], e['other']))
            if k in open_ and e['t'] - max(x.get('end', x['t']) for x in open_[k]) <= gap:
                open_[k].append(e)
            else:
                open_[k] = [e]
                out.append(open_[k])
        return [x for x in out if len(x) > 1]

    def decided(self):
        """[(time, car, class or '' for the whole race, the pass event or None)]: when the one who won (or leads at the end of the recording) took the lead for the last time. Not there if that car led from the green light."""
        groups = {self.group(c) for c in self.cars}
        won = {c: t for c, _, t, _ in self.winners()}
        out = []
        for g in [None] + (sorted(groups) if len(groups) > 1 else []):
            lead = lambda o: next((c for c in o if g is None or self.group(c) == g), None)
            car = next((c for c in won if g is None or self.group(c) == g), None)
            end = won.get(car, self.length)
            if car is None:
                car = lead(self.final_order())
            # who led at each record of the order; the last record in which it was somebody else is the one before
            # the winner took the lead for good
            rows = [(t, lead([c for c in o if c in self.cars])) for t, o in self._orders if self.green <= t <= end]
            lost = [i for i, (_, c) in enumerate(rows) if c != car]
            if car is None or not lost or lost[-1] + 1 >= len(rows):
                continue
            t = rows[lost[-1] + 1][0]
            if any(abs(t - x[0]) < .01 and x[1] == car for x in out):
                continue                             # the same moment as the lead of the race
            e = next((e for e in self.events if e['kind'] == 'pass' and not e.get('copy') and e['car'] == car and abs(e['t'] - t) < .01), None)
            out.append((t, car, g or '', e))
        return out

    def stop_places(self, car, s):
        """(place before the stop, place back on the track, cars that got ahead meanwhile); None where it cannot be told."""
        a, b = s['t_in'] or s['box'], s['out'] or s['go']
        if b is None:
            return self.place(car, a - .01), None, []
        # the first order rF2 itself wrote after the car was back: rows added by moments.py do not count here
        after = next((t for t in self._fresh_t if t >= b), b)      # rF2 writes the order every few seconds
        p, q, was = self.place(car, a - .01), self.place(car, after), self.order(a - .01)
        ahead = set(was[:p - 1]) if p else set()
        return p, q, [c for c in self.order(after)[:q - 1] if c not in ahead] if p and q else []

    def line_gap(self, a, b, t, later=False):
        """Seconds that car b was behind car a at the finish line: the last lap both had done at t (later: the first they both do after t). Below 0 = b was ahead. None = not known."""
        x, y = [v[0] for v in self.laps(a)], [v[0] for v in self.laps(b)]
        n = [i for i in range(min(len(x), len(y))) if (x[i] >= t and y[i] >= t if later else x[i] <= t and y[i] <= t)]
        return (lambda i: y[i] - x[i])(n[0] if later else n[-1]) if n else None

    def stop_swaps(self, near=30.0, laps=6):
        """[(car that gained, car that lost, its stop, the other's stop, gap before, gap after)]: two cars of one class within `near` s that both stopped within `laps` laps of each other and were the other way round after both stops."""
        S = [(s['t_in'] or s['box'], s['out'] or s['go'], c, s) for c in self.cars for s in self._stops(c) if (s['out'] or s['go'])]
        out, S = [], sorted(S, key=lambda x: x[:3])
        for i, (a, b, c, s) in enumerate(S):
            # the middle lap time of this car: stops more than `laps` of those apart are not compared
            lap = sorted(v for _, v in self.laps(c) if v)
            for a2, b2, d, s2 in S[i + 1:]:
                if not lap or a2 - a > laps * lap[len(lap) // 2]:
                    break
                if d == c or self.group(c) != self.group(d):
                    continue
                end = max(b, b2)
                g, h = self.line_gap(c, d, a), self.line_gap(c, d, end, True)       # + = c in front
                if g is None or h is None or abs(g) > near or g * h >= 0 or any(x[2] in (c, d) and x[3] is not s and x[3] is not s2 and a < x[0] < end for x in S):
                    continue
                out.append((c, d, s, s2, -g, h) if h > 0 else (d, c, s2, s, g, -h))
        return out

    def lead_changes(self):
        """[(time, class or '' for the whole race, new first car, the one before, the pass event or None)]: every change of the first place in the order records, from the green light to the finish."""
        groups, w = sorted({self.group(c) for c in self.cars}), self.winners()
        out = []
        for g in [None] + (groups if len(groups) > 1 else []):
            end = next((t for c, k, t, _ in w if g is None or k == g), self.length)
            last = next((c for c in self.order(self.green) if g is None or self.group(c) == g), None)
            for t, o in self._orders:
                if not self.green < t <= end:
                    continue
                c = next((c for c in o if c in self.cars and (g is None or self.group(c) == g)), None)
                if c is not None and c != last:
                    if last is not None and not (g is not None and any(abs(x[0] - t) < .01 and x[1] == '' and x[2:4] == (c, last) for x in out)):
                        e = next((e for e in self.events if e['kind'] == 'pass' and not e.get('copy') and e['car'] == c and e.get('other') == last and abs(e['t'] - t) < .01), None)
                        out.append((t, g or '', c, last, e))
                    last = c
        return sorted(out, key=lambda x: x[0])

    def pit_note(self, car, t, within=120.0):
        """'in the pit lane', 'left the pits 5 s before' (up to `within` s), or ''."""
        if self.in_pits(car, t):
            return 'in the pit lane'
        ago = [t - b for b in (s['out'] or s['go'] for s in self._stops(car)) if b and 0 <= t - b <= within]
        return 'left the pits %.0f s before' % min(ago) if ago else ''

    # KNOWN PROBLEM: the first opening that fits counts. A car that closed it less than `within` s ago and has
    # it open again gets "closed ... before" (seen with a made-up car, 30 Dec 2026). Not repaired.
    def drs_note(self, car, t, within=10.0):
        """'had DRS open', 'closed DRS 1.2 s before' (up to `within` s), or ''."""
        for a, b in self.drs.get(car, ()):
            if a <= t <= b + within:
                return 'had DRS open' if t < b else 'closed DRS %.1f s before' % (t - b)
        return ''

    def lap_at(self, car, t):
        """The lap it is on at t (1 = the first)."""
        return sum(x[0] <= t for x in self.laps(car)) + 1

    def leaders(self):
        """(times the lead of the race changed hands, {car: seconds it led}), from the green light to the winner's finish."""
        w = self.winners()
        end, out, n, last, since = w[0][2] if w else self.length, collections.Counter(), 0, None, self.green
        for t, o in [(self.green, self.order(self.green))] + [x for x in self._orders if self.green < x[0] <= end] + [(end, self.order(end))]:
            c = next((c for c in o if c in self.cars), None)
            if last is not None:
                out[last] += t - since
                n += c != last and c is not None
            last, since = c if c is not None else last, t
        return n, dict(out)

    # the reel
    # Cuts of a rule set -> [(event, pick)]. An event of r.events may be given as it is: it has an 'id' and
    # no 'event'. Numbers as "at" are allowed (True): only rule sets come here.
    def _picks(self, cuts):
        return [check_one(self, c if 'event' in c or 'id' not in c else dict(event=c['id']), True) for c in cuts]

    # One span, also for a pit stop that will play as two clips (main.py _parts): for the real length use
    # seconds() or screen().
    def clip(self, event):
        """(from, to) this event's clip has by the filming style, or as the user set it."""
        e = self._all[event['id']]
        c = self._clip(e, {})
        return e['t'] - c['before'], e['t'] + c['after']

    def own_camera(self, event):
        """The camera the user chose on this event, or None."""
        return CAM_WORD.get(self._own(self._all[event['id']]))

    def seconds(self, cuts):
        """How long the reel of these cuts (or events) is, after merging."""
        return sum(b - a for a, b, _ in self._plan(self._picks(cuts), False))

    def screen(self, cuts):
        """{car: seconds the camera is on it} for these cuts, as Studio will play them."""
        out = collections.Counter()
        for a, b, shots in self._plan(self._picks(cuts), True):
            for (t, car, _), end in zip(shots, [x[0] for x in shots[1:]] + [b]):
                out[car] += end - max(a, t)
        return dict(out)

    def close(self, e, f):
        """May these two events share a clip (the style's merge setting)?"""
        return bool(self.style['highlights', 'merge overlapping']) and reel.close(self._race, e, f, self.style['highlights', 'merge distance'])

    @staticmethod
    def same(e, f):
        """The same event, or a copy of it."""
        return (e['t'], e['kind'], e['car'], e.get('other')) == (f['t'], f['kind'], f['car'], f.get('other'))


# ------------------------------------------------------------- checking the cuts
# All a cut may have. A word that is not here refuses the cut, so that a typing error does not pass unseen.
# What is accepted but does nothing: "late" and "title" in a cut that has an "event" (only a moment uses them).
KEYS = {'event', 'at', 'film', 'camera', 'shots', 'before', 'after', 'comment', 'comment2', 'part', 'score', 'title', 'late', 'cards', 'scene'}
SCENES = ('start', 'race', 'finish')     # the overlay's scenes a cut may ask for
SHOTS = 12               # cameras in one cut's "shots", at most
MOVED = 8                # cuts that got another event than they name: this many are told in full, of the others only the time


def _fill(r, text, t):
    """{20} in a comment: the name of who drives car 20 at t."""
    by = {r.code(c).lower(): c for c in r.cars} if '{' in text else {}
    return re.sub(r'\{\s*(?:car\s*)?#?(\w+)\s*\}', lambda m: drivers.at(r._race, by[m[1].lower()], t) if m[1].lower() in by else m[0], text)


def _when(r, c, at):
    """The time of a cut: its "at", else that of its event."""
    if at is not None:
        return at
    # the same reading of "event" as in check_one: a number, "12", "#12" or an event of r.events
    n = c.get('event')
    n = n.get('id') if isinstance(n, dict) else n
    n = int(n.strip('# ')) if isinstance(n, str) and re.fullmatch(r'\s*#?\d{1,6}\s*', n) else n
    return r._all[n]['t'] if isinstance(n, int) and n in r._all else None


def _filmed(r, film, t):
    """The cars "film" may mean: a driver's name, "car 20", or "#20". With more than one
    car that has a driver of that name: the one that driver is in at t. Returns [slot]: none
    or several = the cut is refused, with a text that asks for the car."""
    w = ' '.join(film.lower().split())
    # tried in this order: the name Studio itself uses for the car, the car's number or code, any of its drivers
    for said in (lambda x: w in {r.name(x).lower(), r.name(x, t).lower() if t is not None else ''},
                 lambda x: re.sub(r'^(car\s*)?#?', '', w) == r.code(x).lower(),
                 lambda x: w in {n.lower() for n in r.drivers(x)} | {('%s #%s' % (n, r.number(x))).lower() for n in r.drivers(x)}):
        hit = [x for x in r.cars if said(x)]
        if len(hit) > 1 and t is not None:
            hit = [x for x in hit if drivers.at(r._race, x, t).lower() == w] or hit
        if hit:
            return hit
    return []


def _at(r, at, numbers):
    """An "at" -> time in the replay. Text is race time. A number is a time in the replay, and only
    a rule set (numbers=True) may use it: in a script nobody could tell which of the two it means."""
    if isinstance(at, (int, float)) and not isinstance(at, bool):
        if not numbers:
            raise Bad('"at": %s is a number. Write the race time in quotes, like "14:10.2"' % str(at)[:30])
        return float(at)
    return seconds(at) + r.green


def _cards(r, cards, a, b, numbers=False):
    """More cards in one cut: [[time in the replay, comment, comment2]]. a, b: the cut's start and
    end, times in the replay. KNOWN PROBLEM: a cut without "before" or "after" is taken as 900 s
    here, because the real length is only known later (main.py _clip). So a card can pass that is
    outside its clip: one after the end is never shown (remarks() then says "on screen for -25 s"),
    one from before the start is up from the first moment in place of the cut's own comment."""
    if not isinstance(cards, list) or len(cards) > 20:
        raise Bad('"cards" should be a list of at most 20')
    out = []
    for x in cards:
        if not isinstance(x, dict) or set(x) - {'at', 'comment', 'comment2'} or not x.get('comment'):
            raise Bad('each of "cards" needs "at" and "comment" (and "comment2", if wanted)')
        try:
            t = _at(r, x.get('at'), numbers)
        except (ValueError, TypeError, AttributeError):
            raise Bad('"at": "%s" in "cards" is not a race time like 1:02:03' % str(x.get('at'))[:30])
        if not a - .05 <= t <= b:                            # .05: times in a script are rounded to 0.1 s
            raise Bad('the card at %s is not inside its cut' % str(x['at'])[:30])
        out.append([round(t, 2)] + [_fill(r, ' '.join(str(x.get(k) or '').split()), t)[:160] for k in ('comment', 'comment2')])
    return sorted(out)


def _camera(word, e):
    """A camera word of a script or rule set -> Studio's own name for it."""
    w = ' '.join(str(word).lower().split())
    cam = filming.CAMERAS.get(w) or filming.ALSO.get(w)
    if not cam or (cam == 'pass_behind' and e['kind'] != 'pass') or (e['kind'] == 'first lap' and cam not in ('outside', 'onboard', 'swing')):
        raise Bad('camera "%s" cannot be used for this event' % w[:30])
    return cam


def _shots(r, shots, e, main):
    """A cut's own list of cameras, one after the other: [dict(cam, secs, car)]. The last
    one stays to the end of the clip. main: the car the cut films."""
    if not isinstance(shots, list) or not 1 <= len(shots) <= SHOTS:
        raise Bad('"shots" should be a list of 1 to %d cameras' % SHOTS)
    if e['kind'] == 'first lap':
        raise Bad('"shots" cannot be used for the first lap: it follows the battles by itself')
    out = []
    # "seconds" is needed for all but the last, and not under reel.HAND (1 s): times set by hand play as
    # written, without the 5 s rule for automatic views (user, 21 Dec 2026)
    for n, x in enumerate(shots):
        if not isinstance(x, dict) or set(x) - {'camera', 'seconds', 'film'} or x.get('camera') is None:
            raise Bad('each of "shots" needs "camera" (and "seconds", and "film" if wanted)')
        s = dict(cam=_camera(x['camera'], e))
        v = x.get('seconds')
        if n < len(shots) - 1:
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not reel.HAND <= v <= 900:
                raise Bad('"seconds" in "shots" should be %g to 900 (only the last camera can go without)' % reel.HAND)
            s['secs'] = float(v)
        film = x.get('film')
        if isinstance(film, str):
            hit = _filmed(r, film, e['t'])
            if len(hit) != 1:
                raise Bad(('more than one car has a driver called "%s": write the car, like "car 20"' if hit else 'no driver is called "%s"') % film[:40])
            film = hit[0]
        if film is not None and (isinstance(film, bool) or film not in r.cars):
            raise Bad('there is no car %s in this race' % str(film)[:20])
        if film is not None and film != main:
            s['car'] = 'other' if film == e.get('other') else film
        out.append(s)
    return out


def check_one(r, c, numbers=False):
    """One cut -> (event, pick). The event is Studio's own, or a new `moment`.
    numbers: "at" may be a number, a time in the replay (rule sets only).
    Raises Bad at the first mistake. Changes nothing outside itself.
    When "event" and "at" do not belong together the time counts, not the number: the
    numbers change with the event list (see Race.__init__), the times do not. The number is
    searched for in three steps, and pick['moved'] tells remarks() what happened."""
    if not isinstance(c, dict):
        raise Bad('a cut should be { ... }, not %s' % str(c)[:40])
    # --- "at" and "film". KNOWN PROBLEM: a number in "film" is a slot, also in a script. Whoever writes
    # "film": 20 there for car number 20 gets the car in slot 20, if there is one.
    odd = [k for k in c if k not in KEYS]
    if odd:
        raise Bad('"%s" is not something a cut can have' % str(odd[0])[:40])
    at = c.get('at')
    if at is not None:
        try:
            at = _at(r, at, numbers)
        except ValueError:
            raise Bad('"at": "%s" is not a race time like 1:02:03' % str(at)[:30])
        if not (math.isfinite(at) and 0 <= at <= r.length):
            raise Bad('"at": %s is outside the race' % str(c['at'])[:30])
    film = c.get('film')
    if isinstance(film, str):
        hit = _filmed(r, film, _when(r, c, at))
        if len(hit) != 1:
            raise Bad(('more than one car has a driver called "%s": write the car, like "car 20"' if hit else 'no driver is called "%s"') % film[:40])
        film = hit[0]
    if film is not None and (isinstance(film, bool) or film not in r.cars):
        raise Bad('there is no car %s in this race' % str(film)[:20])
    # --- the event. 1.1 s: how far "at" may be from the event's own time. The race text gives whole seconds in
    # the short code, so half a second off is normal; why exactly 1.1: reason not found.
    pick, n = {}, c.get('event')
    if n is not None:
        n = n.get('id') if isinstance(n, dict) else n
        if isinstance(n, str) and re.fullmatch(r'\s*#?\d{1,6}\s*', n):
            n = int(n.strip('# '))
        if isinstance(n, bool) or not isinstance(n, int) or n not in r._all:
            raise Bad('there is no event %s' % str(n)[:20])
        e = r._all[n]
        if at is not None and abs(at - e['t']) > 1.1:       # a script from before lost wings were in the list: its number counts without them
            for later in LATER[1:]:
                old = [k for k, x in r._all.items() if x['kind'] not in later]
                if n < len(old) and abs(at - r._all[old[n]]['t']) <= 1.1:
                    n = old[n]
                    e = r._all[n]
                    break
        if at is not None and abs(at - e['t']) > 1.1:         # a script from before 14 Dec 2026: other numbers; its time counts
            # kinds that did not exist before 14 Dec 2026 come last: an old script cannot have meant one of those
            fits = [k for k, x in r._all.items() if abs(at - x['t']) <= 1.1 and (film is None or film in (x['car'], x.get('other')))]
            asked = n                                          # remarks() tells the user
            if fits:
                n = min(fits, key=lambda k: (r._all[k]['kind'] in ('spin', 'slide', 'close rejoin', 'pit swap'), abs(at - r._all[k]['t'])))
                e = r._all[n]
            elif film is not None:
                n = None                                       # that event is gone (a pass that was none): show the car at that time
            if n != asked:
                pick['moved'] = [asked, n, round(at, 2)]
        if n is not None and at is not None and abs(at - e['t']) > 1.1:
            raise Bad('event %d is at %s, not at %s' % (n, e['clock'], r.clock(at)))
        if n is not None and film is not None and film != e['car']:
            pick['film'] = film
    # --- no event (or one that is gone): a moment is made, an event of this cut only
    if n is not None:
        pass
    elif at is not None:
        if film is None:
            raise Bad('a cut without an event needs "film": the driver to show')
        text = ' '.join(str(c.get('title') or c.get('comment') or r.name(film, at)).split())[:120]
        e = dict(t=round(at, 2), kind='moment', car=film, other=None, lap=None, clock=r.clock(at), text=text, raw='chosen by the script or the rules', proven=True, dist=None)
        if c.get('late') is True:
            e['late'] = True                          # the comment waits until about 5 s before the moment (overlay.js LATE)
        pick['moment'] = e
    else:
        raise Bad('a cut needs "event" or "at"')
    # --- the rest: each only if the cut has it. What is left out follows the filming style (main.py _clip)
    if c.get('camera') is not None:
        pick['cam'] = _camera(c['camera'], e)
    if c.get('shots') is not None:
        pick['shots'] = _shots(r, c['shots'], e, e['car'] if film is None else film)
    for k in ('before', 'after'):
        v = c.get(k)
        if v is not None:
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not 0 <= v <= 900:
                raise Bad('"%s" should be 0 to 900 seconds' % k)
            pick[k] = float(v)
    if c.get('part') is not None:
        if c['part'] not in ('in', 'out') or not e.get('stop'):
            raise Bad('"part" is only for pit stops: in or out')
        pick['part'] = c['part']
    # 160 characters at most, the rest is cut off without a word; remarks() speaks from 110 on
    for k, n in (('comment', 'say'), ('comment2', 'say2')):
        if c.get(k):
            pick[n] = _fill(r, ' '.join(str(c[k]).split()), e['t'])[:160]
    if c.get('cards') is not None:
        pick['cards'] = _cards(r, c['cards'], e['t'] - pick.get('before', 900), e['t'] + pick.get('after', 900), numbers)
        if pick['cards'] and not pick.get('say'):
            pick['say'], pick['say2'] = pick['cards'][0][1:]
    if c.get('scene') is not None:
        s = ' '.join(str(c['scene']).lower().split())
        if s not in SCENES:
            raise Bad('"scene" should be start, race or finish, not "%s"' % str(c['scene'])[:20])
        pick['scene'] = s                             # the overlay shows that scene's layout for the whole clip
    v = c.get('score')
    if isinstance(v, (int, float)) and math.isfinite(v):
        pick['auto'] = v
    return e, pick


SHIFT, OFF, FAR = 40, .6, 1.1      # _shifted: event numbers a script may be off by; s between "at" (whole seconds, or tenths) and the event; the most (check_one)
LATER = ((), ('finish',), ('finish', 'wing off'))      # kinds that came into the list later: an older script counts without them


def _shifted(r, cuts):
    """{place in cuts: the number its event has now, or None when it is gone}, of a script made when the list of events was longer or shorter.
    One event less in the list, and every number behind it is one too high: the script then names the event after the one it means, and
    that is often within a second too, so a cut alone cannot tell. All cuts together can: along the list the difference is the same for
    long stretches. Sought is the way through all differences with the fewest cuts that do not fit and the fewest changes, and of two that
    are as good the one nearer to the times and with the drivers that the cuts name. A script whose numbers all fit stays as it is, and so does a
    cut that fits nothing (check_one looks for it by its time). Only cuts with a number and an "at"."""
    rows = []
    for i, c in enumerate(cuts):
        try:
            n = c['event']
            n = int(n.strip('# ')) if isinstance(n, str) else n
            at = _at(r, c['at'], False)
            if isinstance(n, int) and not isinstance(n, bool) and math.isfinite(at):
                rows.append((n, i, at, _filmed(r, c['film'], at) if isinstance(c.get('film'), str) else []))
        except (Bad, KeyError, TypeError, ValueError, AttributeError):       # no number, no time, or a mistake that check_one names
            pass
    rows.sort(key=lambda x: x[:2])
    if all(n in r._all and abs(at - r._all[n]['t']) <= OFF for n, _, at, _ in rows):
        return {}
    lists = [[k for k, x in r._all.items() if x['kind'] not in kinds] for kinds in LATER]

    def number(way, n):
        """The number now of event n, in the list without the kinds way[0] and way[1] places on; None: there is none."""
        old = lists[way[0]]
        return old[n + way[1]] if 0 <= n + way[1] < len(old) else None

    def cost(k, at, film):
        if k is None or abs(at - r._all[k]['t']) > FAR:
            return 3
        e, dt = r._all[k], abs(at - r._all[k]['t'])
        return dt * .5 + (dt > OFF) * .5 + (.4 if film and not {e['car'], e.get('other')} & set(film) else 0)

    ways = {(v, d): (1.5 * bool(v or d), ()) for v in range(len(LATER)) for d in range(-SHIFT, SHIFT + 1)}       # (cost, the ways so far)
    best = lambda: min(ways, key=lambda w: (ways[w][0], w[0], abs(w[1])))
    before = None                                          # the cut before this one: its number, its time
    for n, _, at, film in rows:
        w0 = best()
        last = number(w0, before[0]) if before and before[0] != n else None
        if last is not None and abs(before[1] - r._all[last]['t']) > FAR:       # that cut fits nothing on the best way so far: it has no event to share
            last = None
        new = {}
        for w, (c, way) in ways.items():
            k = number(w, n)
            # another difference from here on. When two cuts get the same event by it, the event of one of them is gone: as dear as a cut that does not fit
            change = ways[w0][0] + (1.5 if last is None or k is None or k > last else 4.5)
            if change < c:
                c, way = change, ways[w0][1]
            new[w] = c + cost(k, at, film), way + (w,)
        ways, before = new, (n, at)
    out, taken, none = {}, {}, []
    for (n, i, at, film), w in reversed(list(zip(rows, ways[best()][1]))):
        k = number(w, n)
        if k is None or abs(at - r._all[k]['t']) > FAR:
            none.append((i, at))
        else:
            if taken.setdefault(k, n) != n:
                out[i] = None
            elif k != n:
                out[i] = k
    # one that fits nothing: check_one would take the event at that time, and refuse the whole script when another cut has it
    for i, at in none if out else ():
        if any(abs(at - r._all[k]['t']) <= FAR for k in taken):
            out[i] = None
    return out


def check(r, cuts, numbers=False):
    """[(event, pick)], or Bad with the mistakes named (30 at most). numbers: as in check_one.
    All or nothing: one wrong cut refuses the whole list, and the reel stays as it was. Every
    event only once: the ticks are kept per event, so a second cut of it would replace the
    first. To show it twice the user makes a copy in the Events tab."""
    if not isinstance(cuts, (list, tuple)):
        raise Bad('there should be a list of cuts')
    if len(cuts) > 2000:
        raise Bad('there are more than 2000 cuts')
    out, bad, seen, now = [], [], {}, {} if numbers else _shifted(r, cuts)
    for n, c in enumerate(cuts, 1):
        try:
            new = now.get(n - 1, -1)
            if new is None:                                    # its event is gone: the car at that time
                there = min(r._all.values(), key=lambda x: (x['car'] is None, abs(x['t'] - _at(r, c['at'], numbers))))
                c = {k: v for k, v in dict(c, film=c.get('film') or there['car']).items() if k != 'event'}
            e, p = check_one(r, c if new in (None, -1) else dict(c, event=new), numbers)
            if n - 1 in now:
                p['was'] = cuts[n - 1]['event']
            k = e['t'], e['kind'], e['car'], e.get('other'), e.get('copy')
            if k in seen:
                raise Bad('the same event as cut %d' % seen[k])
            seen[k] = n
            out.append((e, p))
        except Bad as x:
            bad.append('cut %d: %s' % (n, x))
    if bad:
        raise Bad('\n'.join(bad[:30]) + ('\n… and %d more' % (len(bad) - 30) if len(bad) > 30 else ''))
    if not out:
        raise Bad('there are no cuts in it')
    return out


# For _facts(), which reads the comments of a script. English words only.
# _HIT: speaks of a crash. _NUMBER: "event 61", a number that only Studio uses. _NOT: a word shortly before a
# hit that turns it round ("avoids a crash", "before the contact"). _LEADS: says that somebody leads.
_HIT = re.compile(r'(?i)\b(contact|collisions?|collid\w+|crash\w*)\b')
_NUMBER = re.compile(r'(?i)\bevents?\s*(?:#|no\.?|number|nr\.?)?\s*\d+(?:\s*(?:,|-|\u2013|and|to)\s*\d+)*\b')
_NOT = re.compile(r'(?i)\b(no|not|without|avoid\w*|nearly|almost|earlier|before the|after (?:the|that|their|his|an?|lap)|since)\b[^.!?;]{0,25}$')
_LEADS = re.compile(r'(?i)\b(?:leads|leading|in the lead|(?:defend|hold|keep|extend|control|protect)\w*(?: on to| onto)?(?: \w+)? lead|(?:race )?leader(?= [A-Z]))\b')


def _named(r, text, t):
    """{car: where its driver is named in the text}. By the whole name, or by the last word of it
    when no other driver has the same. In a shared car only the one who drives at t."""
    out, sure = {}, collections.Counter(n.split()[-1].lower() for c in r.cars for n in set(r.drivers(c)) if n.split())
    for c in r.cars:
        for n in {drivers.at(r._race, c, t)} if r.shared(c) else set(r.drivers(c)):
            for w in [n] + ([n.split()[-1]] if n.split() and sure[n.split()[-1].lower()] == 1 else []):
                m = re.search(r'(?i)(?<!\w)' + re.escape(w) + r'(?!\w)', text)
                if m:
                    out.setdefault(c, m.start())
    return out


def _facts(r, cuts, plan):
    """Comments that do not fit what their clip shows: [line]. English words only.
    plan: [(from, to, shots)] of the whole video. It only points things out: whether a sentence
    is true cannot be checked in general. The clip of a cut is the first one in the plan that
    has the event's time in it: with overlapping clips that can be another one."""
    out = []
    crashes = [e for e in r.events if e['kind'] in ('contact', 'wall') and e['t'] >= r.green]
    for e, p in cuts:
        a, b = next(((a, b) for a, b, _ in plan if a <= e['t'] <= b), (e['t'], e['t']))
        film = p.get('film', e['car'])
        for text in (p.get('say') or '', p.get('say2') or ''):
            who = _named(r, text, e['t'])
            # 1. a number of the EVENTS list in a comment: an AI once wrote "event 61" for the viewers (13 Dec 2026)
            m = _NUMBER.search(text)
            if m:
                out.append('The comment at %s says "%s": that is a number only Studio uses, and viewers would read it. Take it out.' % (e['clock'], m[0]))
            # 2. a contact that the clip does not show: the nearest one within 60 s is named, with the length that
            # would show it. 4 = seconds of the clip after (or before) that contact.
            m = _HIT.search(text)
            if m and not _NOT.search(text[:m.start()]):
                cars = set(who) or {film}
                near = [x for x in crashes if {x['car'], x.get('other')} & cars]
                if not any(a <= x['t'] <= b for x in near):
                    x = min(near, key=lambda x: max(a - x['t'], x['t'] - b), default=None)
                    far = x and max(a - x['t'], x['t'] - b)
                    if x and far <= 60:
                        way = '"after": %d would show it' % math.ceil(x['t'] - e['t'] + 4) if x['t'] > b else '"before": %d would show it' % math.ceil(e['t'] - x['t'] + 4)
                        out.append('The comment at %s speaks of a "%s", but that is at %s and the clip shows %s to %s. %s.' % (e['clock'], m[0], x['clock'], r.clock(a), r.clock(b), way))
                    else:
                        out.append('The comment at %s speaks of a "%s", but the race data has none there.' % (e['clock'], m[0]))
            # 3. "X leads": is X first, in the race or in its class, at any moment of the clip? Part by part of the
            # sentence, so that a word like "was" or "behind" in one part does not silence the others.
            for part in re.split(r'(?<=[.!?;])\s+|,\s+|\s(?:while|as|but|with|and)\s', text):
                m, named = _LEADS.search(part), _named(r, part, e['t'])
                if not m or len(named) != 1 or re.search(r'(?i)\b(no longer|not|after|was|had|behind|chas\w+|from|will|could|to|if)\b', part[:m.start()]):
                    # "X runs wide while defending the lead": the name is in the part before
                    if not m or named or len(who) != 1 or re.search(r'(?i)\b(no longer|not|after|was|had|behind|chas\w+|from|will|could|if)\b', part[:m.start()]):
                        continue
                    named = who
                c = next(iter(named))
                times = [a, b] + [t for t in r._order_t if a < t < b]
                first = lambda o: {next((x for x in o if r.group(x) == r.group(c)), None), o[0] if o else None}
                if not any(c in first(r.order(t)) for t in times):
                    out.append('The comment at %s says that %s leads, but that car is P%s there; %s leads.' % (
                        e['clock'], r.name(c, e['t']), r.place(c, e['t'] + .01) or '?', r.name(r.order(e['t'] + .01)[0], e['t'])))
                    break
    # 4. the last change of the lead, if it was a pass: in the video, with 3 s before and 2 s after it?
    for t, c, g, x in r.decided() if r.over() is not False else ():
        if x and not any(a <= t - 3 and b >= t + 2 for a, b, _ in plan):
            out.append('The last change of the lead of %s is %s: %s takes it at %s (event %d; %s).' % (
                'the %s class' % g if g else 'the race', 'cut off' if any(a <= t <= b for a, b, _ in plan) else 'not in the video', r.name(c, t), r.clock(t), x['id'], _how(r, x['car'], x['other'], t, r.name)))
    return out


def remarks(r, cuts):
    """What is allowed in a script, but probably not meant: [line]. Never refuses anything.
    cuts: from check(). Its lines go to the user and, copied, to the AI that wrote the script."""
    out, span = [], lambda e, p: r._clip(e, p)
    plan = r._plan(cuts)
    own = [p for e, p in cuts if e['kind'] == 'moment']                # cuts without an event (user 2026-12-20: a script of only those)
    if len(cuts) >= 6 and len(own) > len(cuts) / 2:
        out.append('%d of the %d cuts are not events of the list (only a time): the passes, contacts and spins of the race are hardly in it. Ask the AI to build the video from the EVENTS list.' % (len(own), len(cuts)))
    for c, _, t, x in r.winners():
        if not any((p.get('film', e['car'])) == c and e['t'] - span(e, p)['before'] <= t <= e['t'] + span(e, p)['after'] for e, p in cuts):
            out.append('The finish is missing: %s (at %s).' % (x, r.clock(t)))
    for e, p in cuts:
        if not p.get('say') and e['kind'] in ('moment', 'first lap'):
            out.append('The cut at %s has no comment, so no card.' % e['clock'])
        for k, n in (('say', 'comment'), ('say2', 'comment2')):
            # a rule for reading, not a limit of the program: the overlay makes the letters smaller until it fits
            if len(p.get(k, '')) > 110:
                out.append('The "%s" at %s has %d characters; 100 is the most that reads well.' % (n, e['clock'], len(p[k])))
        q = p.get('cards') or []
        for x, y in zip(q, q[1:] + [[e['t'] + span(e, p)['after']]]):
            if y[0] - x[0] < 3:
                out.append('The card at %s is on screen for %.1f s only: too short to read.' % (r.clock(x[0]), y[0] - x[0]))
    was = sum('was' in p for _, p in cuts)                             # _shifted
    if was:
        out.append('The event numbers of %d cuts are from an older list of events. Studio found the events they mean by the times in the script, or shows the car at that time if there is none any more.' % was)
    moved = [(e, p['moved']) for e, p in cuts if p.get('moved')]       # check_one took another event than the one named, or none
    for e, (old, new, at) in moved[:MOVED]:
        out.append('The cut at %s names event %d, but that event is at %s. %s' % (
            r.clock(at), old, r._all[old]['clock'], 'Studio uses event %d instead, which is at %s: %s' % (new, e['clock'], e['text']) if new is not None else
            'There is no event of %s at the time of the cut, so Studio just shows that car at that time.' % r.name(e['car'], e['t'])))
    if len(moved) > MOVED:
        out.append('The same goes for the cuts at %s: the time in the script counts, not the event number. An old script can have this, from before the event numbers changed.' % ', '.join(r.clock(at) for _, (_, _, at) in moved[MOVED:]))
    return out + _facts(r, cuts, plan)


# ------------------------------------------------------------------- rule sets
# Not an Exception: "except Exception" in a rule set must not catch it and go on.
class _TooLong(BaseException):
    pass


def run(source, name, r, idle=lambda: None):
    """Run a rule set's direct(r). Returns (checked cuts, what it printed). Raises Bad, with the
    line in the program when it can be told.
    source: the program's text, name: for the messages. idle: called every 0.03 s while it
    works; the window gives processEvents, so it stays alive and the user can click meanwhile.
    The program runs in a thread of its own but in this process, with all rights: there is no
    sandbox, asking the user first (direction_tab.may_run) is the only protection.
    r's plan and clip are functions of the main window, so they run in that thread too."""
    out, box = [], {}
    late = 'it was stopped: not ready after %d seconds' % LIMIT

    def say(*a, **k):
        if len(out) < 500:
            out.append(' '.join(str(x) for x in a)[:500])

    def work():
        try:
            env = {'__name__': 'director', 'print': say}
            exec(compile(source, name + '.py', 'exec'), env)
            if not callable(env.get('direct')):
                raise Bad('it has no function direct(r)')
            box['cuts'] = check(r, env['direct'](r), True)
        except _TooLong:
            box['bad'] = late
        except Bad as e:
            box['bad'] = str(e)
        except BaseException as e:
            at = [f for f in traceback.extract_tb(e.__traceback__) if f.filename == name + '.py']
            line = e.lineno if isinstance(e, SyntaxError) else at[-1].lineno if at else None
            box['bad'] = '%s%s: %s' % ('line %d: ' % line if line else '', type(e).__name__, e)
    th = threading.Thread(target=work, daemon=True)
    th.start()
    end = time.monotonic() + LIMIT
    while th.is_alive():
        th.join(.03)
        idle()
        if time.monotonic() > end:
            # Python has no way to end a thread. This raises _TooLong in it at its next step of Python code: a
            # long call inside a C library goes on until it returns, in the background.
            ctypes.pythonapi.PyThreadState_SetAsyncExc(ctypes.c_ulong(th.ident), ctypes.py_object(_TooLong))
            th.join(2)
            box = dict(bad=late)
            break
    if 'bad' in box:
        raise Bad(box['bad'])
    return box['cuts'], out


def mark(text):
    """The fingerprint of a program: which texts the user agreed to, and which came with Studio, is
    kept as this. The same for both kinds of line endings."""
    return hashlib.sha256(text.replace('\r\n', '\n').encode()).hexdigest()


class Folder:
    """directors\\*.py (or prompts\\*.txt) next to the app. The ones that come with Studio are put
    there; one that was changed there is never replaced.
    installed: {name: mark() of the shipped text put there last}, kept in settings.json by the
    caller. It tells a shipped file that is only old (replaced by the new one) from one the user
    changed (left alone). Also used for the event rules (main.py)."""

    def __init__(self, path, installed, came=SHIPPED, ext='.py'):
        self.path, self.installed, self.came, self.ext = path, dict(installed), came, ext
        os.makedirs(path, exist_ok=True)
        for f in sorted(os.listdir(came)):
            if f.endswith(ext):
                new, name = self._read(os.path.join(came, f)), f[:-len(ext)]
                try:
                    have = self.load(name) if os.path.isfile(self.file(name)) else None
                except OSError:
                    continue
                # missing, or still exactly what an older Studio put there
                if have is None or (have != new and mark(have) == self.installed.get(name)):
                    self.save(name, new)
                    have = new
                if have == new:
                    self.installed[name] = mark(new)

    @staticmethod
    def _read(p):
        """The text of a file from outside. OSError, with words for the user, when it is no text."""
        if os.path.getsize(p) > MAX:
            raise OSError('the file is too big')
        try:
            with open(p, encoding='utf-8-sig') as f:
                return f.read()
        except UnicodeDecodeError:
            raise OSError('the file is not plain text')

    def file(self, name):
        return os.path.join(self.path, name + self.ext)

    def names(self):
        n = sorted((f[:-len(self.ext)] for f in os.listdir(self.path) if f.lower().endswith(self.ext)), key=str.lower)
        return [x for x in n if x == 'Standard'] + [x for x in n if x != 'Standard']

    def shipped(self, name):
        """Did it come with Studio? Then the tabs never save over it or delete it."""
        return os.path.isfile(os.path.join(self.came, name + self.ext))

    def load(self, name):
        return self._read(self.file(name))

    def save(self, name, text):
        """Through a second file, so that a full disk never leaves half a file. Raises OSError."""
        with open(self.file(name) + '.tmp', 'w', encoding='utf-8') as f:
            f.write(text)
        os.replace(self.file(name) + '.tmp', self.file(name))

    def free(self, name):
        """A name no file has yet: name, name 2, name 3 ..."""
        have, n, k = {x.lower() for x in self.names()}, name, 2
        while n.lower() in have:
            n, k = '%s %d' % (name, k), k + 1
        return n


# ------------------------------------------------------------------- for an AI
LONG, SHORT = 60000, 36000       # characters: a longer race text is written in a short code (KEY) and cut down to about SHORT. An AI chat that gets too much forgets its orders.


# A car number in the user's wish, in the languages of the users: "car 20", "#20", "voiture 20" ...
NUMBER = r'(?:\b(?:car|cars|number|no\.|nr\.?|voiture|num[eé]ro|auto|wagen|coche|carro|n[uú]mero|vettura)\s*#?|[#№]|n[º°]\s*)\s*(\d{1,3})\b'


def _numbered(r, wish):
    """[(the words, the cars with that number)] for every car number in the wish."""
    return [(m[0].strip(), [c for c in r.cars if r.number(c) and r.number(c).lstrip('0') == m[1].lstrip('0')]) for m in re.finditer(NUMBER, ' %s ' % wish.lower())]


def unclear(r, wish):
    """[text]: car numbers in the wish that fit no car, or more than one that nothing else in the wish tells apart."""
    out, sure = [], meant(r, wish)
    for w, hit in _numbered(r, wish):
        if not hit:
            out.append('"%s" in my wish: no car has that number here.' % w)
        elif len(hit) > 1 and not any(c in sure for c in hit):
            out.append('"%s" in my wish fits more than one car: %s.' % (w, ', '.join(r.label(c) for c in hit)))
    return list(dict.fromkeys(out))


def meant(r, wish):
    """{car: the words in the wish}: cars the wish speaks of, by number ("car 20", "#20") or by the driver's name.
    Their events go into a text with a limit first. One word of the name is enough if it has five
    letters or more, so a driver called like an ordinary word is found by accident; the
    Scripted highlights tab shows what was found."""
    out, low = {}, ' %s ' % wish.lower()
    for w, hit in _numbered(r, wish):
        if len(hit) == 1:
            out.setdefault(hit[0], w)
    for c in r.cars:
        for n in r.drivers(c):
            n = n.lower()
            words = [n] + [x for x in re.findall(r'\w+', n) if len(x) >= 5]
            w = next((x for x in words if x and re.search(r'(?<!\w)' + re.escape(x) + r'(?!\w)', low)), None)
            if w:
                out.setdefault(c, w)
    return out


def _rank(r, e, follow):
    """How much a long race would miss this event in the text: 0 = always in it, 5 = the first
    to be left out. Only used when the text has a limit. follow: the cars of the wish.
    A kind made by the event rules file has its own 'rank' there."""
    k = e['kind']
    own = eventrules.kinds().get(k)
    if own and 'rank' in own and not (e['car'] in follow or e.get('other') in follow):
        return own['rank']                              # a kind of the event rules file
    if k in ('start', 'first lap') or e['car'] in follow or e.get('other') in follow:
        return 0
    if k in ('wall', 'contact', 'wheel off', 'wing off', 'pit swap') or k == 'close rejoin' and e.get('fight'):
        return 1
    if k == 'pass' and (e['id'] in getattr(r, '_busy_ids', ()) or (getattr(r, 'passhow', {}).get(e['id']) or {}).get('side') == 'outside'):
        return 1                                        # in a busy spell, or round the outside (user 2026-12-18)
    if k == 'pass':
        p = re.search(r'for P(\d+)', e['text'])
        o = r.order(e['t'] + 5)
        first = e['car'] in o and next(c for c in o if r.group(c) == r.group(e['car'])) == e['car']
        return 1 if first or p and int(p[1]) <= 3 else 2 if p and int(p[1]) <= 10 else 4
    if k == 'side by side':
        return 1 if (r.place(e['car'], e['t']) or 99) <= 3 else 3
    if k == 'retired':
        return 1
    if k == 'rejoined':
        return 2
    if k == 'spin':
        return 2
    if k in ('slide', 'close rejoin'):
        return 5
    if k == 'off track':
        s = re.search(r'for ([\d.]+) s', e['text'])
        return 2 if s and float(s[1]) >= 10 else 5
    return 3


# The short code of a long race, as the AI gets it explained. Written by _coded(): change both together.
# Why a code: the first part of a 24 hour race was 221,000 characters in full words, and an AI chat that got
# it wrote an article in place of a script (13 Dec 2026).
KEY = '''HOW TO READ THIS RACE (it is long, so it is written in a short code)
A car is written as its CODE, the first column of DRIVERS: 20 = car 20. In your questions, answers and comments write the name of the driver, never the code.
Each line of EVENTS is: event number, race time, L and the lap, then what happened:
P 20>13 p9 s1 4m = pass: car 20 passes car 13 for 9th place in sector 1, the cars 4 m apart. A pass is counted only when car 13 was clear in front before and car 20 is clear in front after (more than 1.2 car lengths between their middles); the changes of order while two cars are alongside are not passes
S 13|20 8.4s = side by side: car 13 and car 20 alongside for 8.4 s, and car 20 (the one after the |) is still in front after it: no pass
C 20+13 3m = contact between car 20 and car 13 (C? = it is not certain which cars)
W 20 = car 20 hits the wall (W? = not certain)
O 20 R15.5 = car 20 goes off the track on the right (L = on the left) for 15.5 s (stay = and stays there)
B 20 66/131 = pit stop: car 20 stands 66 s in its pit box, 131 s in the pit lane in all; p3>9 = it was 3rd before the stop and 9th back on the track (it can win places back when others stop)
D 20 Name in, Other out after 1:05:10 in 2 stints = driver change: Name takes over car 20 from Other, who drove it for 1:05:10 (from the green or from getting in) in 2 stints (a stint ends at a pit stop)
X 20 p3 = car 20 stops for good and drops out of 3rd place: every car behind it gains a place, and those are not passes
Y 20 3:40 = car 20, which had dropped out, has rejoined after a tow to the pits for repairs, 3:40 after it stopped; it had not retired
=3 at the end = the place of the first car in the race just after it (=3,5 = of both cars)
After a pass, how it happened: in = round the inside, out = round the outside, then L or R = a left or right bend; stL / stR = on a straight, the passer on the left / right; 4x = the two cars 4 m apart across the track; br = the passer was braking hard; pre = done before the braking zone, bz = in the braking zone, cn = in the corner after it, ex = on the exit, free = away from any braking zone; @4 = the nearest corner is number 4 of CORNERS; run6 = the passer was at the apex of the corner before 6 s earlier (start the cut there to show the run-up)'''


def _handover(r, car, t):
    """', Other out after 53:44 in 1 stint': who got out of the car at a driver
    change at t, how long they drove it and in how many stints (user, 21 Dec 2026).
    From the replay's own driver list and pit stops; '' when it is not known."""
    rows = [x for x in r.stints(car) if x[0] < t - 1]
    if not rows:
        return ''
    t0, name = rows[-1]
    t0 = max(t0, r.green or 0)
    ends = [s.get('out') or s.get('go') for s in r._stops(car) if (s.get('t_in') or s.get('box') or 0) > t0]
    n = 1 + sum(1 for x in ends if x is not None and x <= t - 2)       # stops before the one of this change
    d = int(round(t - t0))
    return ', %s out after %s in %d stint%s' % (name, '%d:%02d:%02d' % (d // 3600, d // 60 % 60, d % 60) if d >= 3600 else '%d:%02d' % (d // 60, d % 60), n, '' if n == 1 else 's')


def _clock(r, t):
    """Race time in whole seconds, for the short code."""
    return r.clock(round(t - r.green) + r.green).rsplit('.', 1)[0]


def _places(r, e):
    """[place in the race of each car of the event, just after it]; [] if one is not known.
    In the order the cars are named: for 'side by side' the car alongside comes first, then the one in front.
    A car that dropped out has none: its text says which place it lost."""
    if e['kind'] == 'retired':
        return []
    cars = [c for c in (e['car'], e.get('other')) if c is not None]
    if e['kind'] == 'side by side':
        cars.reverse()
    out = [r.place(c, e['t'] + .01) for c in cars]
    return out if out and None not in out else []


def _coded(r, e, ends):
    """An event in the short code (KEY). ends: {the rest of a pit stop's text: its letter}, filled here.
    It takes the event's own text apart: when the wording of an event changes (raceread.py,
    moments.py, the event rules), the patterns here no longer fit and the event is written in
    words instead. Nothing is lost then, but the text gets longer.
    Letters in use: P S C W O B D X Y (and drs, =, @). 'code' in the KINDS of the event rules is not read here; Standard
    gives 'slow down' an S there, which is taken by side by side."""
    a, b, text, k = r.code(e['car']), e.get('other'), e['text'], e['kind']
    d = r.distance(e['car'], b, e['t']) if b is not None and e['car'] is not None else None
    far, sure, what = ' %.0fm' % d if d is not None else '', '?' if '?' in text or 'no record' in text else '', None
    if k == 'pass':
        m = re.search(r' for P(\d+), sector (\d)$', text)
        what = m and 'P %s>%s p%s s%s%s' % (a, r.code(b), m[1], m[2], far)
    elif k == 'side by side' and b is not None:
        what = 'S %s|%s %.1fs' % (r.code(b), a, e.get('alongside') or 0)
    elif k == 'contact' and b is not None and 'from behind' not in text:
        what = 'C%s %s+%s%s' % (sure, a, r.code(b), far)
    elif k == 'wall' and text.endswith(' wall'):
        what = 'W%s %s' % (sure, a)
    elif k == 'off track':
        m = re.search(r' goes off on the (left|right), (?:for ([\d.]+) s|and stays there)$', text)
        what = m and 'O %s %s%s' % (a, m[1][0].upper(), m[2] or ' stay')
    elif k == 'retired':
        what = 'X %s p%s' % (a, e['place']) if e.get('place') else None
    elif k == 'rejoined':
        what = 'Y %s %d:%02d' % (a, *divmod(int(round(e['away'])), 60)) if e.get('away') else None
    elif k == 'driver change':
        what = 'D %s %s in' % (a, r.name(e['car'], e['t'])) + _handover(r, e['car'], e['t'])
    elif k == 'pit stop':
        m = re.search(r': ([\d.]+) s stopped, ([\d.]+) s in the pit lane(?:, (.+))?$', text)
        if m:
            what = 'B %s %.0f/%.0f' % (a, float(m[1]), float(m[2]))
            if m[3]:
                what += ' ' + ends.setdefault(m[3], 'abcdefghijklmnopqrstuvwxyz'[len(ends)] if len(ends) < 26 else m[3])
    if not what:                                     # something rare: in words
        what = _event(r, e).split(' | ', 3)[3]
        for c in (e['car'], b):
            if c is not None:
                what = what.replace(drivers.at(r._race, c, e['t']), r.code(c))
        what = re.sub(r' \| P\d+[^|]*', '', what)
    if k == 'pit stop' and e.get('stop'):
        what += ' p%s>%s' % tuple(x or '-' for x in r.stop_places(e['car'], e['stop'])[:2])
    if k == 'pass':
        what += ''.join(' drs%s' % r.code(c) for c in (e['car'], b) if c is not None and r.drs_note(c, e['t']))
        h = passinfo.code(getattr(r, 'passhow', {}).get(e['id']))
        what += ' ' + h if h else ''
    at = '' if k in ('pass', 'start', 'first lap', 'pit stop') else ','.join(map(str, _places(r, e)))
    return '%d %s%s %s%s' % (e['id'], _clock(r, e['t']), ' L%s' % e['lap'] if e['lap'] else '', what, ' =' + at if at else '')


def _some(r, events, follow, room, line):
    """The events that fit in `room` characters: the important ones first, and of the last kind that
    fits only in part, some from all through the race. follow: cars whose events go in first.
    line(e): the event as text, for its length."""
    by, out = collections.defaultdict(list), []
    for e in events:
        by[_rank(r, e, follow)].append(e)
    for k in sorted(by):
        size = sum(len(line(e)) + 1 for e in by[k])
        n = len(by[k]) if size <= room else int(len(by[k]) * max(0, room) / size)
        out += [by[k][int(i * len(by[k]) / n)] for i in range(n)] if n else []
        room -= size
        if room <= 0:
            break
    return sorted(out, key=lambda e: e['id'])


def _event(r, e):
    """An event in full words: number | race time | lap | kind | text | places after it | distance
    between the cars | who was in or just out of the pits | DRS | how the pass was done."""
    d = r.distance(e['car'], e['other'], e['t']) if e.get('other') is not None and e['car'] is not None else None
    text = e['text']
    for c in {e['car'], e.get('other')} - {None}:            # two cars with a driver of the same name
        n = drivers.at(r._race, c, e['t'])
        if n and r.name(c, e['t']) != n and text.count(n) == 1:
            text = text.replace(n, r.name(c, e['t']))
    at = [] if e['kind'] in ('start', 'first lap') else _places(r, e)
    return '%d | %s | %s | %s | %s%s%s%s' % (e['id'], e['clock'], e['lap'] or '', e['kind'], text, ' | ' + ', '.join('P%d' % p for p in at) if at else '', ' | %.0f m' % d if d is not None else '',
        ''.join(' | %s %s' % (r.name(c, e['t']), x) for c, x in ((c, r.pit_note(c, e['t'])) for c in (e['car'], e.get('other')) if c is not None) if x) +
        ''.join(' | %s %s' % (r.name(c, e['t']), x) for c, x in ((c, r.drs_note(c, e['t'])) for c in (e['car'], e.get('other')) if c is not None) if x) +
        (' | how: ' + passinfo.words(getattr(r, 'passhow', {}).get(e['id'])) if getattr(r, 'passhow', {}).get(e['id']) else '') if e['kind'] == 'pass' else '')


def _how(r, a, b, t, who):
    """How two cars were when their places changed: the distance, and who was in the pits or just out of them."""
    d = r.distance(a, b, t)
    return ', '.join(['%.0f m apart' % d if d is not None else 'distance not known'] + ['%s %s' % (who(c, t), x) for c, x in ((c, r.pit_note(c, t)) for c in (a, b)) if x])


# The lap table comes on top of the size the user chose, it takes no room from the events (report()): so "Small",
# 22,000 characters, can become nearly twice that.
TABLE = 20000            # characters the lap table may have in the short code; a longer one has fewer cars


def _lap_table(r, who, room, follow):
    """Every lap: who crossed the line in which order, the lap times and the gaps: [line].
    room: as in report(). With a limit the table has fewer cars, not fewer laps: the first ones
    of every class and the cars of the wish. The AI gets it because it does sums in its head
    badly and does not check them: numbers are worked out here."""
    last = r.final_order()
    cars = [c for c in last + [c for c in r.cars if c not in last] if r.laps(c)]
    rank, seen = {}, collections.Counter()
    for c in cars:
        rank[c] = seen[r.group(c)]
        seen[r.group(c)] += 1
    at = {c: r.laps(c) for c in cars}
    pit = {c: {r.lap_at(c, s['t_in'] or s['box'] or 0) for s in r._stops(c)} for c in cars}

    def rows(pick):
        out = []
        for n in range(max((len(at[c]) for c in pick), default=0)):
            o = sorted((at[c][n][0], c) for c in pick if n < len(at[c]))
            out.append('L%d %s  ' % (n + 1, _clock(r, o[0][0])) + ' | '.join('%s %s%s%s' % (
                who(c, t), raceread.clock(at[c][n][1]) if at[c][n][1] else '-', ' +%.1f/+%.1f' % (t - o[i - 1][0], t - o[0][0]) if i else '', ' pit' if n + 1 in pit[c] else '') for i, (t, c) in enumerate(o)))
        return out
    pick, L = cars, rows(cars)
    # one car per class less each time, until it fits. k is used again below, in the heading.
    if room and room < ALL:
        for k in range(max(seen.values(), default=0), 0, -1):
            pick = [c for c in cars if rank[c] < k or c in follow]
            L = rows(pick)
            if sum(map(len, L)) <= TABLE:
                break
    some = '' if len(pick) == len(cars) else ' Only the first %d of each class at the end%s.' % (k, ' and the cars I follow' if follow else '')
    return ['', 'EVERY LAP AT THE FINISH LINE (the cars in the order they finished that lap: driver, lap time, +seconds behind the car named before it / +seconds behind the first one named; "pit" = it went into the pit lane on this lap; the pit box can be past the finish line, then the stop itself is listed on the next lap. A gap that shrinks or grows from lap to lap shows who is faster.%s)' % some] + L if L else []


def _start(r, who):
    """What the recording shows of the start: the lights and how fast the first cars were."""
    red, o = raceread.reds(r._race['raw']), r.order(r.green)[:3]
    L = ['', 'THE START, AS RECORDED (what kind of start it was is not in the data: ask me)',
         'Red lights before the green: ' + (', '.join('%d at -%.1f s' % (n, r.green - t) for t, n in red) if red else 'none recorded') + '. Speed in km/h of the first cars, at so many seconds from the green light:']
    at = [x for x in range(-30, 31, 5) if r.green + x >= 0]
    for c in o:
        v = [(x, r.speed(c, r.green + x)) for x in at]
        L.append('%s: %s' % (who(c, r.green), ', '.join('%+d s %.0f' % (x, y) for x, y in v if y is not None)))
    return L


def _drs(r, who, room):
    """Who opened its DRS, and when: [line]. The times are left out of a text with a limit. The
    part "close enough to use it" is only there when the recorder plugin was running."""
    if not r.drs:
        return []
    L = ['', 'DRS (a flap in the rear wing that a driver may open on certain straights when close behind another car: less drag, more speed)',
         'This race had DRS. How often each driver opened it%s. A driver who is not here never opened it.' % ('' if room else ', and from when to when (race time)')]
    for c, v in sorted(r.drs.items(), key=lambda x: -len(x[1])):
        v = [x for x in v if x[0] >= r.green]
        if v:
            L.append('%s: %d times%s' % (who(c, v[0][0]), len(v), '' if room else ': ' + ', '.join('%s-%s' % (r.clock(a), r.clock(b)) for a, b in v)))
    near = raceread.drs_range(r._race)
    if near:
        L.append('Close enough to use it (from when to when), and what came of it:')
        for c, v in near.items():
            v = [x for x in v if x[0] >= r.green]
            used = [any(a < q and b > p for a, b in r.drs.get(c, ())) for p, q, _ in v]
            lost = ['%s-%s' % (r.clock(p), r.clock(q)) for (p, q, ok), u in zip(v, used) if not u and ok]
            if v:
                L.append('%s: in range %d times, opened it in %d of them%s' % (who(c, v[0][0]), len(v), sum(used), '; allowed but not opened: ' + ', '.join(lost) if lost else ''))
    return L


def _stints(r, stops, who):
    """Each car's stints in laps, and at each stop what was still to come, all from the race itself (user 2026-12-20:
    the AI could not work out the strategy). Only laps and stops."""
    by = collections.defaultdict(list)
    for e, _ in stops:
        by[e['car']].append(e)
    rows = []
    for c in r.final_order() + [c for c in r.cars if c not in r.final_order()]:
        lst, laps = by.get(c, []), len(r.laps(c))
        if not laps:
            continue
        at = [e['lap'] or 0 for e in lst]
        stint = [b - a for a, b in zip([0] + at, at + [laps])]
        lane = [(e['stop']['out'] - e['stop']['t_in']) if e['stop'].get('out') is not None and e['stop'].get('t_in') is not None else None for e in lst]
        tot = sum(x for x in lane if x is not None)
        rows.append('%s | %d | %d | %s | %d | %s' % (who(c, r.length), laps, len(lst), ', '.join(map(str, stint)), max(stint), '%.0f s' % tot if lst else '0 s'))
        run = 0.0
        for k, e in enumerate(lst):
            run += lane[k] or 0
            rows.append('   stop %d of %d on lap %d: %s in the pit lane (%.0f s in all so far); %d laps still to go, %d more stop%s after this one; stints so far %s laps' % (
                k + 1, len(lst), at[k], '%.1f s' % lane[k] if lane[k] is not None else '? s', run, laps - at[k], len(lst) - k - 1,
                '' if len(lst) - k - 1 == 1 else 's', ', '.join(map(str, stint[:k + 1]))))
    return ['', 'STRATEGY: STINTS AND STOPS OF EACH CAR (laps between its pit stops, counted from the race; the last stint ends at its last lap; at each stop: what was still to come, as it really happened)',
            'driver | laps | pit stops | stints in laps | longest stint | time in the pit lane in all (pit entry to pit exit, all stops added up)'] + rows


def _tactics(r, events, who, room, follow):
    """The race as a whole, and what the pit stops did: [line]. events: those of the text.
    who(car, t): the car's name or code. room, follow: as in report(). Only numbers and who was
    where, no conclusions: a sentence of Studio about what decided a race was wrong once, and the
    AI built its story on it (13 Dec 2026)."""
    n, led = r.leaders()
    kinds = collections.Counter(e['kind'] for e in events)
    few = sorted(led.items(), key=lambda x: -x[1])
    L = ['', 'THE RACE AS A WHOLE',
         'The lead changed hands %d times. In the lead: %s.' % (n, ', '.join('%s %s' % (who(c, r.length), raceread.clock(s).rsplit('.', 1)[0]) for c, s in few[:10] if s >= 1)),
         'In the events: ' + ', '.join('%d x %s' % (v, k) for k, v in kinds.most_common() if k not in ('start', 'first lap')) + '.']
    # --- who did not finish
    done = {x[0] for x in r.finishers()}
    out = [c for c in r.final_order() + [c for c in r.cars if c not in r.final_order()] if c not in done and r.laps(c)] if done else []
    if out:
        L += ['Did not finish (laps done, the last time over the line, the place it had there): ' + '; '.join(
            '%s %d laps, %s, P%s' % (who(c, r.laps(c)[-1][0]), len(r.laps(c)), _clock(r, r.laps(c)[-1][0]), r.place(c, r.laps(c)[-1][0] + .01) or '?') for c in out)]
    # --- each stop, one line (only without a limit; the short code has it in the events)
    stops = [(e, r.stop_places(e['car'], e['stop'])) for e in events if e['kind'] == 'pit stop' and e.get('stop')]
    if not stops:
        return L + ['Nobody stopped in the pits.']
    if not room:
        count = collections.Counter()
        L += ['', 'PIT STOPS AND THE PLACES THEY COST (a car can win places back when the others stop)',
              'event | into the pit lane | lap | driver, which stop | place before > place back on the track | got ahead of it meanwhile (do they still stop?) | the stop']
        for e, (p, q, past) in stops:
            c, s = e['car'], e['stop']
            count[c] += 1
            b = s['out'] or s['go'] or r.length
            more = lambda x: next((y['t_in'] or y['box'] for y in r._stops(x) if (y['t_in'] or y['box']) > b), None)
            words = (r._stop_words and r._stop_words(c, s)) or e['text'].split(': ', 1)[-1]
            L.append('%d | %s | %s | %s, stop %d of %d | %s > %s | %s | %s' % (
                e['id'], r.clock(s['t_in'] or s['box']), e['lap'] or '', who(c, b), count[c], len(r._stops(c)), 'P%d' % p if p else '?', 'P%d' % q if q else 'did not come back' if s['go'] is None else '?',
                ', '.join('%s (%s)' % (who(x, b), 'stops later, at ' + _clock(r, more(x)) if more(x) else 'does not stop again') for x in past) or '-', words))
    L += _stints(r, stops, who)
    # --- the cars round each car as it came back from a stop: within 10 s. With a limit: within 3 s, and only
    # stops of the followed cars or with a car on the same lap near
    back = moments.around(r._race)
    if back:
        rows = []
        for e, _ in stops:
            near = [x for x in back.get(id(e['stop']), ()) if abs(x[0]) <= (10 if not room else 3)]
            if near and (not room or e['car'] in follow or any(not x[2] for x in near)):
                t = e['stop']['out']
                rows.append('%s back at %s: %s' % (who(e['car'], t), r.clock(t), ', '.join('%s %.1f s %s%s' % (
                    who(d, t), abs(v), 'behind' if v > 0 else 'in front', (' (%d lap%s %s)' % (abs(k), '' if abs(k) == 1 else 's', 'ahead' if k > 0 else 'down') if k else '' if r.group(d) == r.group(e['car']) else ' (another class)')) for v, d, k in near)))
        if rows:
            L += ['', 'WHO WAS AROUND A CAR AS IT CAME BACK FROM ITS PIT STOP (cars within %d s of it at that place; nothing in brackets = same class and on the same lap, so they fight for the place)' % (10 if not room else 3)] + rows[:60]
    # --- pairs that changed places round their stops; with a limit the 25 most important
    swaps = r.stop_swaps()
    if room and len(swaps) > 25:
        best = sorted(swaps, key=lambda x: (not {x[0], x[1]} & follow, min(r.place(c, r.length) or 999 for c in x[:2])))[:25]
        swaps = [x for x in swaps if x in best]
    if swaps:
        L += ['', 'PLACES THAT CHANGED ROUND THE PIT STOPS (two cars of one class close to each other, both stopped, and the order was the other way round after it)']
        for a, b, s, s2, g, h in swaps:
            t, t2 = s['t_in'] or s['box'], s2['t_in'] or s2['box']
            lo, hi = min(t, t2), max(s['out'] or s['go'], s2['out'] or s2['go'])
            on = [e for e in r.events if e['kind'] == 'pass' and not e.get('copy') and {e['car'], e.get('other')} == {a, b} and lo <= e['t'] <= hi + 120]
            la, lb = r.lap_at(a, s['box'] or t), r.lap_at(b, s2['box'] or t2)
            took = lambda s: ', %.1f s in the pit lane' % s['lane'] if s['lane'] is not None else ''
            L.append('%s got ahead of %s: %.1f s behind at the finish line before the stops, %.1f s in front at the finish line after both stops (not at the pit exit). %s stopped first (%s at %s on lap %d%s; %s at %s on lap %d%s: %s)%s.' % (
                who(a, t), who(b, t2), g, h, who(a, t) if t < t2 else who(b, t2), who(a, t), _clock(r, t), la, took(s), who(b, t2), _clock(r, t2), lb, took(s2),
                'on the same lap' if la == lb else '%d lap%s apart' % (abs(la - lb), '' if abs(la - lb) == 1 else 's'),
                '. Their places in the order changed at: ' + '; '.join('event %d (%s)' % (e['id'], _how(r, e['car'], e['other'], e['t'], who)) for e in on) if on else ''))
    return L


def _behind(r, first, c, t):
    """How far a finisher was behind the winner. first: the winner's row of finishers()."""
    k = len(r.laps(first[0])) - len(r.laps(c))
    return '%.1f s, same lap' % (t - first[2]) if k == 0 else '%d lap%s' % (k, '' if k == 1 else 's')


def report(r, title='', follow=(), room=None):
    """The race as text, for an AI (or a person) to read. room: the most characters, for a long race.
    room 0 or None: everything, in full words. A number: in the short code, about that long, the
    lap table not counted. ALL: everything, in the short code. follow: cars of the wish.
    The headings in capitals are named in prompt_race: change both together. It has the
    drivers' names; the user gives it to an AI service."""
    last, first, n, over = r.final_order(), r.order(r.green), r.name, r.over()
    many = any(r.shared(c) for c in r.cars)
    who, ends = (lambda c, t: r.code(c)) if room else n, {}             # a long race: cars by their code
    line = (lambda e: _coded(r, e, ends)) if room else (lambda e: _event(r, e))
    L = ['RACE: %s' % title, 'Times are race time: 0:00.0 = green light. The recording ends at %s.' % r.clock(r.length)]
    if over is False:
        p = r.planned()
        L += ['THE RACE IS NOT OVER at the end of this recording%s. Nobody has won or finished yet: do not say so, and do not show a finish. The places below are those at the end of the recording.'
              % (': it was planned to last until %s' % r.clock(p) if p else '')]
    L += ['', KEY] + (['drs20 after a pass = car 20 had its DRS open at the pass, or closed it less than 10 s before'] if r.drs else []) if room else []
    if many:
        L += ['', 'SHARED CARS: in this race more than one driver drives the same car, one after the other. The car (its number) is the team, and it keeps its place in the race when the driver changes. '
              'DRIVERS says who drives from when. Name the driver who is in the car at that moment, and say "car 20" when you mean the team. In "film" write the car, like "car 20". In a comment you may write {20} for the driver of car 20: Studio then fills in the name of the one who drives at that moment. Use that whenever you are not sure. '
              'When you show or mention a driver change, say who gets out, how long they drove (the time and the number of stints, as the D line gives them) and who gets in.']
    # --- the drivers and the result
    L += ['', 'DRIVERS (these are all of them: nobody else is in this race)',
          ('code | ' if room else '') + '%s | start | number | driver | class | car file | laps | passes made | times passed | pit stops | last time at the finish line' % ('place at the end of the recording' if over is False else 'finish')]
    P = [e for e in r.events if e['kind'] == 'pass' and not e.get('copy')]
    for c in last + [c for c in r.cars if c not in last]:
        laps = r.laps(c)
        L.append((r.code(c) + ' | ' if room else '') + ' | '.join(str(x) for x in (last.index(c) + 1 if c in last else '-', first.index(c) + 1 if c in first else '-', r.number(c) or '-', ', '.join('%s from %s' % (r._with_number(x, c), _clock(r, max(t, r.green))) for t, x in r.stints(c)) if r.shared(c) else n(c), r.group(c), r.file(c).rsplit('.', 1)[0], len(laps),
                 sum(e['car'] == c for e in P), sum(e['other'] == c for e in P), len(r._stops(c)), r.clock(laps[-1][0]) if laps else '-')))
    if over is not False:
        L += ['', 'FINISH (the winner of each class at the line)'] + ['%s  %s' % (r.clock(t), x) for _, _, t, x in r.winners()]
        L += ['', 'FINISHERS (every car that finished, in the order they crossed the line)', 'race time | place | class and place in it | driver | laps done | seconds after the car before | behind the winner']
        fin = r.finishers()
        done = [c for c in last if c in {x[0] for x in fin}]
        for i, (c, g, t) in enumerate(fin):
            L.append('%s | %s | %s | %s | %s | %s | %s' % (r.clock(t), done.index(c) + 1 if c in done else '-', ('%s %d' % (g, [x for x in done if r.group(x) == g].index(c) + 1)).strip() if c in done else g,
                                                 n(c, t), len(r.laps(c)), '%.1f' % (t - fin[i - 1][2]) if i else '-', _behind(r, fin[0], c, t) if i else '-'))
    # --- the running order: every 2, 5 or 10 minutes, the shortest step that stays within 250 names. With a
    # limit: the first ten and the followed cars, and a step that gives about 16 rows
    step, top = 600, 999
    if not room:                                     # a short race: closer together
        step = next(x for x in (120, 300, 600) if (r.length - r.green) / x * len(r.cars) <= 250 or x == 600)
    if room and room < ALL:
        step, top = next(x for x in (600, 1200, 1800, 3600, 7200, 14400) if (r.length - r.green) / x <= 16), 10
    L += ['', 'RUNNING ORDER every %d minutes%s' % (step // 60, ' (the first 10%s)' % (', and the place of the cars I follow' if follow else '') if room and room < ALL else '')]
    t = r.green
    while t < r.length:
        o = r.order(t)
        L.append('%s  %s' % (_clock(r, t) if room else r.clock(t), (' ' if room else ', ').join([who(c, t) for c in o[:top]] + [('p%d=%s' if room else 'P%d %s') % (o.index(c) + 1, who(c, t)) for c in follow if c in o[top:]])))
        t += step
    # --- close fights, with a limit the 40 longest, those of the followed cars first
    fights = r.battles()
    if room and room < ALL and len(fights) > 40:
        keep = sorted(fights, key=lambda x: (not {x[0], x[1]} & set(follow), x[2] - x[3]))[:40]
        fights = [x for x in fights if x in keep]
    L += ['', 'CLOSE FIGHTS (next to each other within 1 s at the finish line, 3 laps or more)%s%s' % (': the longest' if len(fights) < len(r.battles()) else '', '. Laps, from-to, cars, smallest gap in s' if room else '')]
    for q, p, a, b, g in fights:
        L.append(('L%d-%d %s-%s %s behind %s %.2f' if room else 'laps %d-%d (%s to %s): %s behind %s, closest %.2f s') % (a, b, r.clock(r.laps(q)[a - 1][0]), r.clock(r.laps(q)[b - 1][0]), who(q, r.laps(q)[a - 1][0]), who(p, r.laps(q)[a - 1][0]), g))
    L += _start(r, who) + _drs(r, who, room)
    events = [e for e in r.events if not e.get('copy') and e['kind'] != 'lights' and e['t'] >= r.green]      # nothing of the warm-up lap
    L += _tactics(r, events, who, room, set(follow))
    # --- every change of the lead as data. Which one mattered is left to the AI and the user.
    key = r.lead_changes()
    if key:
        shown = key[-60:] if room and room < ALL else key
        L += ['', 'EVERY CHANGE OF THE LEAD%s' % (' (the last %d of %d)' % (len(shown), len(key)) if len(shown) < len(key) else ''),
              'These are all the changes in the running order, also while cars were in the pits or far apart. Judge yourself from the distance and the pit stops which of them was a pass on the track, and which one mattered most. The last one is not always the one that decided the race.%s' % (' The race goes on after this recording: nothing is decided yet.' if over is False else ''),
              'race time | lead of | new leader | leader before | event | how they were at that moment']
        for t, g, c, d, e in shown:
            L.append('%s | %s | %s | %s | %s | %s' % (r.clock(t), g or 'the race', who(c, t), who(d, t), e['id'] if e else '-', _how(r, c, d, t, who)))
    # --- fights of two cars, each with one cut that shows all of it
    go = r.exchanges()
    if room and room < ALL and len(go) > 30:
        best = sorted(go, key=lambda x: (min(_rank(r, e, set(follow)) for e in x), -len(x)))[:30]
        go = [x for x in go if x in best]
    if go:
        L += ['', 'FIGHTS IN ONE GO (passes, contacts and times side by side of the same two cars, close after each other: show them in one cut, or the end is missing)%s' % (': the most important' if len(go) < len(r.exchanges()) else ''),
              'events | from | to | cars | what | who is in front after it | one cut that shows it all']
        for x in go:
            a, b = x[0], x[-1]
            end = max(e.get('end', e['t']) for e in x)          # a time side by side can last past the events in it
            cars = sorted((a['car'], a['other']), key=lambda c: r.place(c, end + .01) or 999)
            m = collections.Counter(e['kind'] for e in x)
            L.append('%s | %s | %s | %s, %s | %s | %s | "event": %d, "before": 6, "after": %d' % (
                ', '.join(str(e['id']) for e in x), a['clock'], b['clock'] if end <= b['t'] else r.clock(end), who(a['car'], a['t']), who(a['other'], a['t']),
                ', '.join('%d %s' % (v, k if v == 1 or k == 'side by side' else k + ('es' if k == 'pass' else 's')) for k, v in m.items()), who(cars[0], b['t']), a['id'], math.ceil(end - a['t']) + 5))
    # --- busy spells, braking zones and corners (passinfo.py, event rules, corners.json)
    if getattr(r, 'busy', None):
        L += ['', 'BUSY SPELLS (several passes and contacts in a few seconds, each within %.0f s of the one before: a chain reaction, worth more than any single pass in it; show it in one cut, from the run-up of its first pass to its last event)' % passinfo.BUSY_GAP,
              'events | from | to | passes | contacts | cars | one cut that shows it all']
        for b in r.busy:
            a, z = b[0], b[-1]
            run = (r.passhow.get(a['id']) or {}).get('run') or 5
            cars = sorted({c for e in b for c in (e['car'], e.get('other')) if c is not None}, key=lambda c: r.place(c, z['t'] + .01) or 999)
            L.append('%s | %s | %s | %d | %d | %s | "event": %d, "before": %d, "after": %d' % (
                ', '.join(str(e['id']) for e in b), a['clock'], z['clock'], sum(e['kind'] == 'pass' for e in b), sum(e['kind'] == 'contact' for e in b),
                ', '.join(who(c, a['t']) for c in cars), a['id'], math.ceil(run) + 2, math.ceil(z['t'] - a['t']) + 5))
    zones = eventrules.call('braking_zones', r._race) or {}
    if zones:
        L += ['', 'BRAKING ZONES (worked out from this race: where the usual speed of the class, the median of all its cars, falls by %s km/h or more)' % (eventrules.active().get('ZONES') or {}).get('drop', '?'),
              'class | from m | to m (along the lap from the line) | km/h at the start | km/h at the end']
        for g, zs in zones.items():
            L += ['%s | %.0f | %.0f | %.0f | %.0f' % (((g or 'all cars'),) + tuple(z)) for z in zs]
    crn = passinfo.corners(r._race.get('track'))
    if crn:
        L += ['', 'CORNERS (distance along the lap in metres of the apex, then the number and name, as the user set them)'] + ['%g %s' % c for c in crn]
    # --- the events take what is left of the room; 600 characters are kept for the headings below
    some = _some(r, events, set(follow), room - sum(len(x) + 1 for x in L) - 600, line) if room else events
    L += _lap_table(r, who, room, set(follow))        # after the room for the events is known: it takes nothing from them
    L += ['', 'EVENTS']
    if len(some) < len(events):
        L.append('These are %d of the %d events of the race. %sThen the crashes, the passes for the lead of the race or of a class, and so on; small things are left out.' % (
            len(some), len(events), 'Everything that happened to %s is here. ' % ' and '.join(n(c) for c in follow) if follow else ''))
    if room:
        # _some() has already filled ends with the stops of all events: again, only with those that are told
        ends.clear()
        lines = [line(e) for e in some]
        L += ['After a pit stop: ' + ', '.join('%s = %s' % (b, a) for a, b in ends.items() if len(b) == 1)] if ends else []
        return '\n'.join(L + lines)
    L += ['number | race time | lap | kind | what happened | place in the race just after it (of the first driver named, then of the other) | distance between the two cars | for a pass: who was in the pit lane or had left it less than 2 minutes before'] + [_event(r, e) for e in some]
    return '\n'.join(L)


# how much of the race the AI gets: key -> (name, characters of race text in the short code; 0 = full words, None = automatic)
# no limit, but in the short code
ALL = 10 ** 9
SIZES = {'auto': ('Automatic', None), 'small': ('Small', 22000), 'medium': ('Medium', SHORT), 'large': ('Large', 60000), 'all': ('Everything, short code', ALL), 'words': ('Everything, full words', 0)}


def race_text(r, title='', follow=(), size='auto'):
    """The report in the size chosen. Automatic: full words, or Medium when that is too long for an AI chat
    (over LONG). size: a key of SIZES; an unknown one counts as Automatic."""
    room = SIZES.get(size, SIZES['auto'])[1]
    if room:
        return report(r, title, follow, room)
    t = report(r, title, follow)
    return t if room == 0 or len(t) <= LONG else report(r, title, follow, SHORT)


def told(text):
    """(characters, events in it) of a prompt for an AI."""
    i = text.find('\nEVENTS\n')
    return len(text), len(re.findall(r'(?m)^\d+ (?:\| )?\d+:\d\d', text[i:])) if i >= 0 else 0


# The fixed parts of the prompt. They are here, not in the prompt files, so that no change of a prompt can
# break a script. _WHAT is also used for rule sets (prompt_rules) and has one %s: the shortest view. What it
# says about Studio has to stay true: 80 m is SEEN_FROM_BEHIND in main.py, the 5 s are the filming style's.
_WHAT = '''SKR rF2 Studio plays a recorded rFactor 2 race again and makes a highlights video from it. It drives the game's replay: for each cut it jumps to the moment, puts a camera on a car and plays, with a TV overlay on top (positions, timing, and a comment card that speaks about the event on screen). It plays the cuts in race order, and goes back in time only when two cuts overlap (see THE SCRIPT).

CAMERAS: outside (TV cameras along the track), on board (from the car, looking forward), swing arm (chase camera on the car), car behind (from the car behind, looking forward), always behind (passes only: from the passing car until the pass, then from the car it passed). More than one camera in a cut: instead of "camera" write "shots", a list in the order they are shown, like "shots": [{"camera": "on board", "seconds": 6}, {"camera": "outside", "seconds": 8, "film": "car 20"}, {"camera": "swing arm"}]: each normally at least 5 seconds, the last one without "seconds" stays to the end of the cut, and "film" is only for a camera on another car than the cut's.

GOOD TO KNOW
- Nothing is on screen for less than %s. Cuts of 10 to 20 s work well.
- On a pass, when the two cars are side by side, Studio switches from an on board view to TV by itself.
- Car behind only works when another car is close behind (within 80 m). Otherwise Studio shows that cut from outside.
- A pit stop event is two short clips by itself: until the car stops, and as it rejoins.
- The first lap event is a longer clip that follows the closest battles by itself; "after" is how much of the lap is shown.
- In a pass, a large distance between the two cars means the place changed without a fight on the track (a pit stop, a spin).
- A cut shows only what happens from "at" minus "before" until "at" plus "after".
'''


# The start is always asked about (user, 13 Dec 2026): leagues have their own rules, for example rolling at a fixed
# speed until the first corner, and until then a change of place is not a pass.
_START_ASK = '''THE START: ALWAYS ASK
Leagues start their races in different ways, and the data does not tell which. Unless my wish already says it, ask me how the start of this race worked, also when HOW TO WORK says that you should not ask me anything (then it is your only question). Offer these answers: (A) a standing start at the lights; (B) a rolling start, racing from the green light or the line; (C) a rolling start at a fixed speed into the first corner, and the race only begins there; (D) something else: I explain it. Say what THE START, AS RECORDED below shows.
Then let the cards explain the start to the viewers while they watch it: show enough of the time before the race begins, and use "cards" in that cut, for example what the cars are doing now, what the rule is, and then the moment the race really begins. Until the race really begins, a change of place is not a pass and nobody is racing: do not tell it as a fight.

'''
_DRS_ASK = '''DRS
This race had DRS, and it adds to the action. Use it in the story and the comments: who was close enough to open it, who passed with it, who defended against it. Explain in one short card what it is, the first time it matters. Only say that somebody used it where the data shows it (the DRS part, and "DRS" behind a pass).

'''


# The user found the jokes of an AI too tame and wants to choose how far they go (13 Dec 2026).
_HUMOUR = '''HUMOUR
When the video may be funny, be really funny: no polite, harmless lines that could stand under any race. Unless my wish already says it, ask how far it may go: (A) dry and light; (B) cheeky: teasing like friends in the paddock; (C) edgy: roast the drivers hard for what they did on the track, black humour, no mercy for mistakes. Give two sample lines for each about a real moment of this race. Then stay at that level to the end: do not soften it, do not apologise for it, and do not explain the joke.
- Use the racing humour of the whole world, whatever the language of the comments: the sayings, running gags and paddock jokes that fans know from Formula 1, Le Mans, rallying, NASCAR, IndyCar, touring cars and sim racing, in Britain, Italy, Germany, France, Brazil, Argentina, the United States, Japan, Australia and elsewhere. A saying in its own language is fine when fans know it.
- Compare what happens with famous drivers, team bosses, radio messages and incidents, when it fits what is on screen: a late dive, a crash out of the lead, a botched stop, a team order, a place given away. They must be real and well known. If you are not sure that it happened like that, leave it out, and never invent a quote. It must be clear that it is a comparison: the famous name did not drive in this race.
- Spread them: a reference in about every third or fourth comment, each famous name or incident once, from different countries and decades. The best joke belongs to the biggest moment.
- The target is the driving: mistakes, bravery, stubbornness, bad luck, excuses. No jokes about deaths or serious injuries, and none about anybody's origin, religion, sex or looks: they are cheap, and the league has to be able to show the video.

'''


# User, 18 Dec 2026: a pass at an unusual place, or round the outside, is worth more than one at a usual place.
_PASSES = '''PASSES: WHERE AND HOW
Learn this track before you choose the passes: from what you know of it (its corners, its long straights, where it is known that drivers pass and where it is nearly impossible) and from CORNERS and the "how" of each pass in the data. Then judge every pass:
- A pass at a usual passing place (into a hairpin or a heavy braking zone at the end of a long straight) is a standard pass. Show the best of them, not all.
- A pass where passing is rare or known to be very hard is unusual and far more interesting: rank it higher, give it time, and let the comment say why it is special.
- A pass round the outside of a bend is brave and rare: rank it higher and say so in the comment.
- Say what kind of pass it was when it matters: under braking into a corner, side by side through a bend, round the outside, a run on a straight, on the inside.
- Several passes and contacts close together (BUSY SPELLS) are a chain reaction: keep them in one cut, they are worth more than a single pass.
- BRAKING ZONES says where this race's cars brake hard. A pass done before the braking zone (on the straight, the move finished before the braking point), under braking, in the corner, on the exit, or away from any braking zone is a different story: say which, from the data ("how").
- SLOW DOWN events: a car far slower than its class usually is at that place (a mistake, a moment, damage, being held up): look at what else happened there and then, and do not guess a reason the data does not show.
- Start the cut of a pass early enough to show the run-up: at the apex of the corner before (run in the data), where the car in front probably made its mistake. That is "before" = the run time + 2 s.
Only say where and how a pass happened when the data shows it.

'''


# code words for the end of the prompt: any word will do, as long as the AI cannot guess it
_CHECK_WORDS = ('apex', 'chicane', 'slipstream', 'hairpin', 'kerb', 'gravel', 'paddock', 'pitwall', 'podium', 'marbles', 'tifosi', 'eau-rouge',
                'parc-ferme', 'grid', 'pole', 'undercut', 'overcut', 'lockup', 'flatspot', 'splitter')


def prompt_race(r, wish, title='', how='', name='', size='auto'):
    """The prompt, with a check that the AI got all of it (user 2026-12-20: Gemini got it cut off and
    made a script without the events): a code word and the last event at the very end.
    r: the Race. wish: the user's words. title: the race's name, how: the text of the prompt file,
    name: its name (both names go into the script), size: a key of SIZES.
    The code word is random: two calls never give the same text."""
    import random
    text = _prompt_race(r, wish, title, how, name, size)
    ids = re.findall(r'(?m)^(\d+)(?: \||\s+\d)', text.split('\nEVENTS\n', 1)[-1])
    word = '%s-%d' % (random.choice(_CHECK_WORDS), random.randint(10, 99))
    first, rest = text.split('\n', 1)
    top = ('\nREAD ALL OF THIS MESSAGE FIRST. It is long (%d characters) and ends with a line "END OF THE MESSAGE" that has a code word. '
           'If you cannot see that line, the message was cut off on the way: say only "THE MESSAGE WAS CUT OFF" and how far you got, and wait. '
           'Never work with part of it. Begin your first answer with the line "Read it all: <the code word>, last event <its number>".\n' % len(text))
    end = ('\nEND OF THE MESSAGE. Code word: %s. The EVENTS list ends with event %s. Begin your first answer with "Read it all: %s, last event %s".\n'
           % (word, ids[-1] if ids else '-', word, ids[-1] if ids else '-'))
    return first + top + rest + end


def _prompt_race(r, wish, title='', how='', name='', size='auto'):
    """how: the prompt in use (prompts\\*.txt), the part people change. What is round
    it (cameras, how a script is written, the race) always comes from here.
    The settings of Auto highlights are not in it on purpose (user, 13 Dec 2026): the user's camera
    weights once made an AI film the start from inside a car, and nobody had told him.
    The orders are given before the race and again after it: with only the first, an AI wrote a
    race article in place of a script (13 Dec 2026).
    The long text from THE SCRIPT on is a % string with two %s: another % in it must be %%."""
    # who: the cars the wish means, told to the AI so that it does not have to guess what "car 20" is
    least = filming.KNOWN['highlights', 'shortest view'][0].show(r.style['highlights', 'shortest view'])
    who = meant(r, wish)
    return '''You are the director of a race highlights video. Read the whole race below, find its stories, and choose the cuts.

HOW IT WORKS
''' + _WHAT % least + '''
WHAT I WANT
''' + (wish.strip() or 'The best highlights of this race, with a story: the start, the fights that mattered, the turning points and the finish.') + '''
My settings for Studio's automatic highlights have nothing to do with this video, so you do not see them. Everything that is a matter of taste (length, cameras, pace, tone, whom to follow) comes from my wish and from my answers.
''' + ''.join('"%s" in my wish is %s%s.\n' % (w, r.label(c), ' (number %s, car file %s)' % (r.number(c), r.file(c)) if r.number(c) else '') for c, w in who.items()) + ''.join(x + ' Ask me which driver I mean.\n' for x in unclear(r, wish)) + '''
''' + (r.never + '\n\n' if r.never else '') + '''''' + _START_ASK + (_DRS_ASK if r.drs else '') + _HUMOUR + _PASSES + '''FIRST, UNDERSTAND THE RACE
Before you choose anything, think like a race director and a commentator who have seen the whole race. Work this out from the data, for yourself:
1. What kind of race was it? For example a duel from start to finish, a train of cars, one driver far ahead and the fights behind, a race of attrition, or one decided in the pits. How often did the lead change, who led and for how long, how close was it at the line?
2. What happened to each driver who matters? From the grid to the finish: who came forward and how (passes on the track, the pit stops, others dropping out), who fell back, and at which moment.
3. What were the tactics? Studio has already worked the strategy out for you from the race: do not count laps or stops yourself, and do not guess how many stops a car still needs. Think like a strategist: every stop costs the time in the pit lane, so what decides the race is the TOTAL time in the pit lane and the number of stops, not where a car comes out after one stop. Coming out behind somebody is not a loss when that car still has to stop (more often or longer) or when the stop put you ahead of others; a car with one stop fewer gains a whole stop's time. Compare the cars by their total pit time in STRATEGY, and say who won and who lost by their strategy only from those numbers. Use STRATEGY (each car's stints in laps, and at each stop how many laps and stops were still to come: who was on fewer stops, who had to stop once more near the end, who stretched a stint) and the PIT STOPS part: who stopped early, late, more often or not at all, how long it took, what was changed (the list of work is not complete: never say or joke that nothing was done at a stop, or that it was for nothing, and do not guess what else was done), how many places a stop cost, who won them back when the others stopped, and who got ahead of whom round the stops. A place that is won in the pits is not a pass on the track: say it as it was.
4. What led to what? A mistake, a contact or a stop that opened the door for somebody later. Only what the times and places in the data show: if the data does not say why, do not give a reason.
5. Where did it turn? Use EVERY CHANGE OF THE LEAD and EVERY LAP AT THE FINISH LINE. The two or three moments without which the result would have been different.
Then choose the story: one sentence that says what this race was about. Every cut should serve it: show who is involved and what is at stake, let it build up, show the turning points with enough time, and end with how it came out. A quiet event that explains the result (a pit stop, a small mistake) can be worth more than another pass for a low place. Use comments to connect the cuts: places, gaps, laps to go, what a stop cost.

CHECK YOURSELF before you send me anything about the race (your view of it, a question, the plan or the script): go back to the data for every sentence. For each place, number of laps, gap, time and "because", find the line it comes from. Correct what does not match and leave out what you cannot find. Do not do sums in your head when the table has the number. In your view, the questions and the plan, write the event number or the lap behind each fact, like (event 12) or (lap 8), so that I can check it too; never in the comments of the script.

HOW TO WORK
''' + how.strip() + '''

THE SCRIPT
Your answer is called a script: one JSON code block like this example, with nothing else in the block.
```json
{
  "race": %s,
  "prompt": %s,
  "cuts": [
    {"event": 12, "at": "1:14.4", "film": "Driver Name", "camera": "on board", "before": 6, "after": 8, "comment": "One line for the viewers"},
    {"at": "45:10", "film": "Driver Name", "camera": "outside", "before": 0, "after": 12, "comment": "A fight without an event in the list"}
  ]
}
```
- BUILD THE VIDEO FROM THE EVENTS: nearly every cut is an event of the EVENTS list (or of BUSY SPELLS, FIGHTS IN ONE GO), with its number in "event". The passes, contacts, spins and close rejoins are what the viewers came for. A cut without an event is only for something the list does not have (a fight that is close for a long time, a moment between two events). Never fill the video with cuts at round times (every 10 minutes) just to say where a driver is: tell that in the comments of the event cuts. To follow one driver, use the events of that driver: his passes, the passes on him, his stops, his mistakes.
- "event": the number from the EVENTS list, with its race time in "at" (Studio checks that they belong together).
- Without "event", "at" is any race time, and "film" is needed.
- Always write "at" in quotes, as a race time like "14:10.2" (also in "cards"), never as a plain number: Studio refuses a number.
- "film": the driver the camera is on, spelled exactly as in the list, or the car, like "car 20". Left out = the first driver of the event.
- Write "camera", "before" and "after" (seconds round the moment) in every cut: you are the director, do not leave them to Studio. The length of the video is the sum of before + after of all cuts.
- Write a "comment" for every cut: it is the card on screen during that clip. Without it, a cut without "event" and the first lap have no card at all.
- "cards", only if one comment is not enough (the start, a long fight): more cards in the same cut, each shown from its own race time until the next one, like "cards": [{"at": "-0:12", "comment": "..."}, {"at": "0:03", "comment": "..."}]. A time before the green light has a minus. Each "at" must be inside the cut, with at least 4 s for each card. The "comment" of the cut is shown until the first of them.
- "scene", only if needed: "start", "race" or "finish" shows that layout of the overlay for the whole cut (the starting grid is in "start"). Left out, the overlay goes by the time. Use "scene": "start" for a shot of the grid when the race has no time before the green light (a rolling start).
- The finish: unless I want something else (my wish and my answers count), show every winner in the FINISH list crossing the line, each with its own cut ("at" = the time in that list, "film" = the winner, before 8, after 7), a comment that says who wins what, and "late": true, so that the comment shows only about 5 s before the line, as the car comes down the main straight.
- More cars at the line, if I want them: take their times from the FINISHERS list, also with "late": true. Cars up to 5 s apart share one cut: film the first of them from outside, long enough to see the last one cross, and name them all in the comment. Cars further apart get a cut each, without overlap, so use a shorter before and after (together at least the shortest time above).
- "comment": at most 100 characters, in the language of my wish. "comment2", if wanted: a second, smaller line under it, also at most 100 characters, for a second commentator or a translation.
- The comments may be funny or serious, as I ask, but what they say happened must be in the data below. Do not invent causes, reasons or facts (on which side a car passed, how a driver felt, what broke). How far the jokes go: see HUMOUR.
- Never write an event number in a comment (not "event 61"): the numbers are only for Studio, viewers do not know them.
- What a comment says happens has to be inside its own cut: work it out ("at" + "after" must be later than the last thing you name, by 3 s or more). For fights with several passes or a contact, use the line in FIGHTS IN ONE GO.
- Who is in which place: take it from EVENTS (the place just after it) and EVERY CHANGE OF THE LEAD, never from memory. Only say that somebody leads, or defends the lead, when that driver is P1 at that moment.
- The pass that won the race, if there was one on the track, belongs in the video, with time before and after it, unless I ask for something else. Find it in EVERY CHANGE OF THE LEAD: the cars were close together and not just out of the pits.
- Use each event once.
- Two cuts may overlap when different things happen at the same time in different places and both are worth showing: Studio plays the cut whose "at" minus "before" is earlier, then goes back in time for the other. Let the comment of the second one say so, in the language of the comments, like "Meanwhile, further back...", or it looks like a mistake. Give both their full time. Do not do it for one fight: the same cars, or cars close together, belong in one cut. If I said that I do not want to go back in time, do not let cuts overlap.
- The start and the first lap are the same moment: use only the first lap.
- Write each cut on one single line, as in the example, so that a long script fits in one answer.
After the code block, tell me in a few sentences which stories you chose.

''' % (json.dumps(title, ensure_ascii=False), json.dumps(name, ensure_ascii=False)) + race_text(r, title, list(who), size) + '''

That was the race.
REMEMBER, also after my answers: the result is a script for SKR rF2 Studio, one JSON code block with "race", "prompt" and "cuts" as shown in THE SCRIPT. Never an article, a race report or a summary: a program reads your answer, and it can only read that. Use only the drivers in the DRIVERS list and only what is in the data.
End every question you ask me with this line, so that neither of us forgets: (After the questions and the plan: the script, as one JSON code block with "cuts": event, at, film, camera, before, after, comment.)
Now start with the first step of HOW TO WORK. If it tells you to ask me something, do only that, with your first question, and wait for my answer.
'''


def _help():
    """One line for each thing r can do: name, arguments with their defaults, docstring. For the AI
    that writes a rule set, so the docstrings of Race's public methods are part of a prompt."""
    out = []
    for k, v in vars(Race).items():
        f = v.__func__ if isinstance(v, staticmethod) else v
        if k.startswith('_') or not callable(f):
            continue
        args = [x for x in f.__code__.co_varnames[:f.__code__.co_argcount] if x != 'self']
        d = f.__defaults__ or ()
        args = args[:len(args) - len(d)] + ['%s=%r' % x for x in zip(args[len(args) - len(d):], d)]
        out.append('r.%s(%s)  %s' % (k, ', '.join(args), ' '.join((f.__doc__ or '').split())))
    return '\n'.join(out)


def prompt_better(text, wish):
    """The text that asks an AI to improve a prompt file. text: the prompt, wish: what should be better.
    It says that Studio adds the length. That is old: since 13 Dec 2026 the AI asks for the length."""
    return '''Below is a prompt. A program (SKR rF2 Studio) gives it to an AI together with the data of a car race, and the AI then writes the script of a highlights video. Make the prompt better in the way I ask, and keep what works.

WHAT SHOULD BE BETTER
''' + (wish.strip() or 'Find its weak points yourself, and tell me what you changed and why.') + '''

GOOD TO KNOW
- The program itself adds my wish, the length, the cameras, how a script is written and the race. Do not put those in the prompt.
- It must work for any race: no names of drivers or tracks.

YOUR ANSWER: the whole new prompt in one code block, then in a few sentences what you changed.

THE PROMPT
```
''' + text.strip() + '\n```\n'


def prompt_rules(source, wish):
    """The text that asks an AI to write or change a rule set. source: the one to start from. It is at the
    same time the full description of what a rule set gets and gives. The list of kinds of
    events in it is written by hand: add a new kind here too."""
    return '''You are writing a rule set for SKR rF2 Studio: a small Python program that directs the highlights of any race.

WHAT STUDIO DOES WITH IT
''' + _WHAT % 'the time set in the filming style (normally 5 s)' + '''
THE PROGRAM
One function, direct(r), returns a list of cuts. Each cut is a dictionary:
  event     an event from r.events (or its 'id')
  at        instead of an event: a time in the replay in seconds (then film is needed)
  film      the car the camera is on (slot number); left out = the event's own car
  camera    'outside', 'on board', 'swing arm', 'car behind' or 'always behind'
  shots     instead of camera, more than one: [dict(camera=, seconds=, film=)], at least 5 s each; the last stays to the end
  before, after   seconds round the moment
  comment   one line for the viewers (left out = Studio's own line for the event)
  title     with at: what Studio's list calls this moment
  late      with at: True = the comment shows only from about 5 s before that moment (who wins, for example)
  scene     'start', 'race' or 'finish': the overlay shows that scene's layout for the whole cut (left out = by the time; 'start' shows the starting grid)
  part      pit stops only: 'in' (until it stops) or 'out' (as it rejoins); left out = both
  score     any number, shown in Studio's list
Everything except event or at may be left out: the filming style then decides.

WHAT r GIVES
r.minutes  how long the reel may be, from the filming style
r.events   list of dictionaries: id, kind ('lights', 'start', 'first lap', 'pass', 'contact', 'wall', 'kerb' (a car hits a kerb, or touches the ground: small, it mostly drives on), 'wheel off', 'wheel back', 'wing off', 'pit stop', 'driver change', 'off track', 'spin', 'slide' (caught), 'close rejoin' (out of the pits within 3 s of another car), 'pit swap' (a place won through the stops), 'side by side' (two cars alongside that come out in the same order: car = the one still in front, other = the one alongside), 'retired' (a car stops for good and drops out: every car behind it gains a place, no passes; 'place' = the place it lost), 'rejoined' (it was towed to the pits after that, repaired, and is back in the race; 'away' = seconds since it stopped), 'slow down' (a car much slower than its class usually is there)), t (seconds in the replay), clock, lap, car, other (slot number or None), text; some have more: 'off' (metres off the track), 'copy' (a copy the user made), 'stop' (a pit stop: t_in, box, go, out = times in the replay or None), 'alongside' (side by side, and a pass that came out of it: seconds the two cars were alongside), 'end' (side by side: when they stopped being alongside, seconds in the replay), 'dur' (side by side: seconds from t to 3 s after the end; slow down: how many seconds the car was slow)
r.first_lap  the first lap event, or None
r.cars     slot numbers of all cars that raced
r.green, r.length  the green light and the end of the replay, seconds
r.focus    cars the user wants to see more of
r.cameras  {camera: weight} from the filming style, all 0 = no preference
r.style    {(section, setting): value} of the whole filming style
''' + _help() + '''

RULES FOR YOUR ANSWER
- Give the complete program in one Python code block. Start it with a docstring that says in plain words what it does.
- It must work for any race and any number of cars, also when there are no events of some kind. No driver names in it.
- Only use Python's bisect, collections, datetime, functools, heapq, itertools, json, math, random, re and statistics. No files, no internet. It must be ready within %d seconds.
- Always add r.finishes() to the cuts: every class winner crossing the line.
- print() shows lines to the user.
- Use r.seconds(cuts) for the real length of the reel, and stay within r.minutes.
- If something cannot be done with what r gives, say so. If my wish is unclear, ask me first.

A RULE SET THAT WORKS NOW
```python
%s
```

WHAT I WANT
%s
''' % (LIMIT, source.strip(), wish.strip() or '(First explain in plain words what this rule set does. Then ask me what I would like.)')


def from_answer(text):
    """('race', dict) or ('rules', program) from an AI's answer or a file. Bad when there is neither.
    Looks into the ``` code blocks, the longest first, then at the whole text. A script may be a
    bare list of cuts. A program is known by a line "def direct(". Nothing is run or checked here."""
    text = text.replace('\r\n', '\n').lstrip('﻿')
    for b in sorted(re.findall(r'```[^\n]*\n(.*?)```', text, re.S), key=len, reverse=True) + [text]:
        try:
            d = json.loads(b)
            if isinstance(d, list):
                d = dict(cuts=d)
            if isinstance(d, dict) and 'cuts' in d:
                return 'race', d
        except (ValueError, RecursionError):
            pass
        if re.search(r'^def direct\(', b, re.M):
            return 'rules', b.strip() + '\n'
    raise Bad('There is no script and there are no rules in it. Copy the AI\'s whole answer, or only its code block.')
