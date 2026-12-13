"""Who directs the highlights: something outside Studio.

  a rule set    directors\\<name>.py: a program with one function, direct(r),
                for any race. r (class Race here) is everything it can ask.
  a script      JSON text for one race, for example written by an AI that has
                read the race report (report() here). Only data.

Both give the same: a list of cuts. Studio checks each one (check() here) and
plays them with its own rules: shortest view, TV while side by side, merging."""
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

import filming
import raceread
import radar
import reel

LIMIT = 60               # s a rule set may think
MAX = 512 * 1024
SHIPPED = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'directors')
PROMPTS = os.path.join(os.path.dirname(SHIPPED), 'prompts')
CAM_WORD = {v: k for k, v in filming.CAMERAS.items()}


class Bad(Exception):
    """Something in a rule set or direction that cannot be used."""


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
class Race:
    """What a rule set sees of the race. Times (t) are seconds in the replay;
    cars are slot numbers. Everything comes from the replay's own records."""

    def __init__(self, race, events, style, focus=(), plan=None, clip=None, own_camera=None, hidden=lambda e: False):
        self._race, self._plan, self._clip, self._own = race, plan, clip, own_camera
        self._all = dict(enumerate(e for e in events if e['kind'] != 'moment'))
        ev = [dict(e, id=i) for i, e in self._all.items()]
        self.style = dict(style)
        self.minutes = style['highlights', 'length']
        self.cameras = {k: style['camera mix', k] for k in filming.CAMERAS}        # weight per camera, from the style
        self.focus = set(focus)
        self.first_lap = next((e for e in ev if e['kind'] == 'first lap' and not e.get('copy')), None)
        self.events = [e for e in ev if not hidden(self._all[e['id']])]
        self._orders = race['raw']['order']
        self._order_t = [o[0] for o in self._orders]
        self.green = next((e['t'] for e in ev if e['kind'] == 'start'), 0.0)
        ran = {c for _, o in self._orders for c in o}
        self.cars = sorted(c for c in race['roster'] if c in ran and not race['roster'][c].get('safetyCar') and len(race['raw']['track'].get(c) or ()))
        self._ts, self._fights = {}, {}
        self.length = race['length']

    # who
    def name(self, car):
        """The driver's name."""
        return self._race['roster'].get(car, {}).get('driver', 'slot %s' % car)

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
        return [(x[0], x[3] if x[3] > 0 else None) for x in sorted(self._race['raw']['cross'].get(car, ())) if x[2] == 0 and x[0] > self.green + 5]

    def finish(self, car):
        """The last time it crossed the finish line, or None."""
        return max((t for t, _ in self.laps(car)), default=None)

    def winners(self):
        """[(car, class, time at the line, text)]: who wins the race, then who wins each other class, as they cross the line."""
        final = [c for c in self.order(self.length) if self.finish(c) is not None]
        several, out, seen = len({self.group(c) for c in self.cars}) > 1, [], set()
        for c in final:
            g, t = self.group(c), self.finish(c)
            if g in seen or (out and t < out[0][2]):         # its last crossing is from before the race was over: it did not finish
                continue
            seen.add(g)
            if not out:
                text = '%s wins the race%s' % (self.name(c), ' and the %s class' % g if several and g else '')
            else:
                text = '%s wins the %s class' % (self.name(c), g)
            out.append((c, g, t, text))
        return out

    def finishes(self):
        """Ready cuts of every winner crossing the line, by the style's [finish] settings ([] if it is switched off)."""
        f = lambda k: self.style['finish', k]
        return [dict(at=t, film=c, camera=CAM_WORD[f('camera')], before=min(f('before'), t), after=min(f('after'), self.length - t), title=x, comment=x, late=True)
                for c, _, t, x in self.winners()] if f('show') else []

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

    # the reel
    def _picks(self, cuts):
        return [check_one(self, c if 'event' in c or 'id' not in c else dict(event=c['id'])) for c in cuts]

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
KEYS = {'event', 'at', 'film', 'camera', 'before', 'after', 'comment', 'comment2', 'part', 'score', 'title', 'late'}


def check_one(r, c):
    """One cut -> (event, pick). The event is Studio's own, or a new `moment`."""
    if not isinstance(c, dict):
        raise Bad('a cut should be { ... }, not %s' % str(c)[:40])
    odd = [k for k in c if k not in KEYS]
    if odd:
        raise Bad('"%s" is not something a cut can have' % str(odd[0])[:40])
    at = c.get('at')
    if at is not None:
        try:
            # a number is a time in the replay (rule sets), text is race time (directions)
            at = float(at) if isinstance(at, (int, float)) and not isinstance(at, bool) else seconds(at) + r.green
        except ValueError:
            raise Bad('"at": "%s" is not a race time like 1:02:03' % str(at)[:30])
        if not (math.isfinite(at) and 0 <= at <= r.length):
            raise Bad('"at": %s is outside the race' % str(c['at'])[:30])
    film = c.get('film')
    if isinstance(film, str):
        hit = [x for x in r.cars if r.name(x).strip().lower() == film.strip().lower()]
        if len(hit) != 1:
            raise Bad('%s "%s"' % ('more than one driver is called' if hit else 'no driver is called', film[:40]))
        film = hit[0]
    if film is not None and (isinstance(film, bool) or film not in r.cars):
        raise Bad('there is no car %s in this race' % str(film)[:20])
    pick, n = {}, c.get('event')
    if n is not None:
        n = n.get('id') if isinstance(n, dict) else n
        if isinstance(n, str) and re.fullmatch(r'\s*#?\d{1,6}\s*', n):
            n = int(n.strip('# '))
        if isinstance(n, bool) or not isinstance(n, int) or n not in r._all:
            raise Bad('there is no event %s' % str(n)[:20])
        e = r._all[n]
        if at is not None and abs(at - e['t']) > 1.1:
            raise Bad('event %d is at %s, not at %s' % (n, e['clock'], r.clock(at)))
        if film is not None and film != e['car']:
            pick['film'] = film
    elif at is not None:
        if film is None:
            raise Bad('a cut without an event needs "film": the driver to show')
        text = ' '.join(str(c.get('title') or c.get('comment') or r.name(film)).split())[:120]
        e = dict(t=round(at, 2), kind='moment', car=film, other=None, lap=None, clock=r.clock(at), text=text, raw='chosen by the script or the rules', proven=True, dist=None)
        if c.get('late') is True:
            e['late'] = True                          # the comment waits for the moment itself
        pick['moment'] = e
    else:
        raise Bad('a cut needs "event" or "at"')
    if c.get('camera') is not None:
        w = ' '.join(str(c['camera']).lower().split())
        cam = filming.CAMERAS.get(w) or filming.ALSO.get(w)
        if not cam or (cam == 'pass_behind' and e['kind'] != 'pass') or (e['kind'] == 'first lap' and cam not in ('outside', 'onboard', 'swing')):
            raise Bad('camera "%s" cannot be used for this event' % w[:30])
        pick['cam'] = cam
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
    for k, n in (('comment', 'say'), ('comment2', 'say2')):
        if c.get(k):
            pick[n] = ' '.join(str(c[k]).split())[:160]
    v = c.get('score')
    if isinstance(v, (int, float)) and math.isfinite(v):
        pick['auto'] = v
    return e, pick


def check(r, cuts):
    """[(event, pick)], or Bad with the mistakes named."""
    if not isinstance(cuts, (list, tuple)):
        raise Bad('there should be a list of cuts')
    if len(cuts) > 2000:
        raise Bad('there are more than 2000 cuts')
    out, bad, seen = [], [], {}
    for n, c in enumerate(cuts, 1):
        try:
            e, p = check_one(r, c)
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


def remarks(r, cuts):
    """What is allowed in a script, but probably not meant: [line]."""
    out, span = [], lambda e, p: r._clip(e, p)
    total = sum(b - a for a, b, _ in r._plan(cuts))
    if abs(total - r.minutes * 60) > r.minutes * 6:
        out.append('It is %.1f minutes long; the length set in Auto highlights is %g minutes.' % (total / 60, r.minutes))
    for c, _, t, x in r.winners():
        if not any((p.get('film', e['car'])) == c and e['t'] - span(e, p)['before'] <= t <= e['t'] + span(e, p)['after'] for e, p in cuts):
            out.append('The finish is missing: %s (at %s).' % (x, r.clock(t)))
    for e, p in cuts:
        if not p.get('say') and e['kind'] in ('moment', 'first lap'):
            out.append('The cut at %s has no comment, so no card.' % e['clock'])
        for k, n in (('say', 'comment'), ('say2', 'comment2')):
            if len(p.get(k, '')) > 110:
                out.append('The "%s" at %s has %d characters; 100 is the most that reads well.' % (n, e['clock'], len(p[k])))
    return out


# ------------------------------------------------------------------- rule sets
class _TooLong(BaseException):
    pass


def run(source, name, r, idle=lambda: None):
    """Run a rule set's direct(r). Returns (checked cuts, what it printed)."""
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
            box['cuts'] = check(r, env['direct'](r))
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
            ctypes.pythonapi.PyThreadState_SetAsyncExc(ctypes.c_ulong(th.ident), ctypes.py_object(_TooLong))
            th.join(2)
            box = dict(bad=late)
            break
    if 'bad' in box:
        raise Bad(box['bad'])
    return box['cuts'], out


def mark(text):
    return hashlib.sha256(text.replace('\r\n', '\n').encode()).hexdigest()


class Folder:
    """directors\\*.py (or prompts\\*.txt) next to the app. The ones that come with Studio are put
    there; one that was changed there is never replaced."""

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
                if have is None or (have != new and mark(have) == self.installed.get(name)):
                    self.save(name, new)
                    have = new
                if have == new:
                    self.installed[name] = mark(new)

    @staticmethod
    def _read(p):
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
        return os.path.isfile(os.path.join(self.came, name + self.ext))

    def load(self, name):
        return self._read(self.file(name))

    def save(self, name, text):
        with open(self.file(name) + '.tmp', 'w', encoding='utf-8') as f:
            f.write(text)
        os.replace(self.file(name) + '.tmp', self.file(name))

    def free(self, name):
        have, n, k = {x.lower() for x in self.names()}, name, 2
        while n.lower() in have:
            n, k = '%s %d' % (name, k), k + 1
        return n


# ------------------------------------------------------------------- for an AI
def report(r, title=''):
    """The race as text, for an AI (or a person) to read."""
    last, first, n = r.order(r.length), r.order(r.green), r.name
    L = ['RACE: %s' % title, 'Times are race time: 0:00.0 = green light. The recording ends at %s.' % r.clock(r.length), '',
         'DRIVERS', 'finish | start | driver | class | laps | passes made | times passed | pit stops | last time at the finish line']
    P = [e for e in r.events if e['kind'] == 'pass' and not e.get('copy')]
    for c in last + [c for c in r.cars if c not in last]:
        laps = r.laps(c)
        L.append(' | '.join(str(x) for x in (last.index(c) + 1 if c in last else '-', first.index(c) + 1 if c in first else '-', n(c), r.group(c), len(laps),
                 sum(e['car'] == c for e in P), sum(e['other'] == c for e in P), len(r._stops(c)), r.clock(laps[-1][0]) if laps else '-')))
    L += ['', 'FINISH (the winner of each class at the line)'] + ['%s  %s' % (r.clock(t), x) for _, _, t, x in r.winners()]
    L += ['', 'RUNNING ORDER every 10 minutes']
    t = r.green
    while t < r.length:
        L.append('%s  %s' % (r.clock(t), ', '.join(n(c) for c in r.order(t))))
        t += 600
    L += ['', 'CLOSE FIGHTS (next to each other within 1 s at the finish line, 3 laps or more)']
    for q, p, a, b, g in r.battles():
        L.append('laps %d-%d (%s to %s): %s behind %s, closest %.2f s' % (a, b, r.clock(r.laps(q)[a - 1][0]), r.clock(r.laps(q)[b - 1][0]), n(q), n(p), g))
    L += ['', 'EVENTS', 'number | race time | lap | kind | what happened | distance between the two cars']
    for e in r.events:
        if e.get('copy') or e['kind'] == 'lights':
            continue
        d = r.distance(e['car'], e['other'], e['t']) if e.get('other') is not None and e['car'] is not None else None
        L.append('%d | %s | %s | %s | %s%s' % (e['id'], e['clock'], e['lap'] or '', e['kind'], e['text'], ' | %.0f m' % d if d is not None else ''))
    return '\n'.join(L)


_WHAT = '''SKR Studio plays a recorded rFactor 2 race again and makes a highlights video from it. It drives the game's replay: for each cut it jumps to the moment, puts a camera on a car and plays, with a TV overlay on top (positions, timing, and a comment card that speaks about the event on screen). It always plays the cuts in race order.

CAMERAS: outside (TV cameras along the track), on board (from the car, looking forward), swing arm (chase camera on the car), car behind (from the car behind, looking forward), always behind (passes only: from the passing car until the pass, then from the car it passed).

GOOD TO KNOW
- Nothing is on screen for less than %s. Cuts of 10 to 20 s work well.
- On a pass, when the two cars are side by side, Studio switches from an on board view to TV by itself.
- Car behind only works when another car is close behind (within 80 m). Otherwise Studio shows that cut from outside.
- A pit stop event is two short clips by itself: until the car stops, and as it rejoins.
- The first lap event is a longer clip that follows the closest battles by itself; "after" is how much of the lap is shown.
- In a pass, a large distance between the two cars means the place changed without a fight on the track (a pit stop, a spin).
'''


def _cameras(r):
    """The user's camera weights, for the AI."""
    w = {k: v for k, v in r.cameras.items() if v > 0}
    if not w:
        return ''
    return ('My usual cameras, as weights (6 is used twice as often as 3): ' + ', '.join('%s %g' % (k, v) for k, v in sorted(w.items(), key=lambda x: -x[1]))
            + '. Never use the others. Keep to this mix, unless I asked for other cameras above; always behind is for passes only.\n')


def prompt_race(r, wish, title='', how='', name=''):
    """how: the prompt in use (prompts\\*.txt), the part people change. What is round
    it (cameras, how a script is written, the race) always comes from here."""
    least = filming.KNOWN['highlights', 'shortest view'][0].show(r.style['highlights', 'shortest view'])
    return '''You are the director of a race highlights video. Read the whole race below, find its stories, and choose the cuts.

HOW IT WORKS
''' + _WHAT % least + '''
WHAT I WANT
''' + (wish.strip() or 'The best highlights of this race, with a story: the start, the fights that mattered, the turning points and the finish.') + '''
Total length: %g minutes, unless I asked for another length above (the sum of before + after of all cuts; stay just under it).
''' % r.minutes + _cameras(r) + '''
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
- "event": the number from the EVENTS list, with its race time in "at" (Studio checks that they belong together).
- Without "event", "at" is any race time, and "film" is needed.
- "film": the driver the camera is on, spelled exactly as in the list. Left out = the first driver of the event.
- "camera", "before" and "after" (seconds round the moment) may be left out: then Studio decides.
- Write a "comment" for every cut: it is the card on screen during that clip. Without it, a cut without "event" and the first lap have no card at all.
- The finish: show every winner in the FINISH list crossing the line, each with its own cut ("at" = the time in that list, "film" = the winner, before 8, after 7), a comment that says who wins what, and "late": true, so that the comment waits for the line.
- "comment": at most 100 characters, in the language of my wish. "comment2", if wanted: a second, smaller line under it, also at most 100 characters, for a second commentator or a translation.
- The comments may be funny or serious, as I ask, but what they say happened must be in the data below. Do not invent causes, reasons or facts (on which side a car passed, how a driver felt, what broke). Joke about what happened on the track, not about who the drivers are.
- Use each event once, and do not let cuts overlap. The start and the first lap are the same moment: use only the first lap.
- Write each cut on one single line, as in the example, so that a long script fits in one answer.
After the code block, tell me in a few sentences which stories you chose.

''' % (json.dumps(title, ensure_ascii=False), json.dumps(name, ensure_ascii=False)) + report(r, title) + '''

That was the race. Now start with the first step of HOW TO WORK. If it tells you to ask me something, ask only your first question and wait for my answer.
'''


def _help():
    """One line for each thing r can do."""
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
    return '''Below is a prompt. A program (SKR Studio) gives it to an AI together with the data of a car race, and the AI then writes the script of a highlights video. Make the prompt better in the way I ask, and keep what works.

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
    return '''You are writing a rule set for SKR Studio: a small Python program that directs the highlights of any race.

WHAT STUDIO DOES WITH IT
''' + _WHAT % 'the time set in the filming style (normally 5 s)' + '''
THE PROGRAM
One function, direct(r), returns a list of cuts. Each cut is a dictionary:
  event     an event from r.events (or its 'id')
  at        instead of an event: a time in the replay in seconds (then film is needed)
  film      the car the camera is on (slot number); left out = the event's own car
  camera    'outside', 'on board', 'swing arm', 'car behind' or 'always behind'
  before, after   seconds round the moment
  comment   one line for the viewers (left out = Studio's own line for the event)
  title     with at: what Studio's list calls this moment
  late      with at: True = the comment shows only from that moment on (who wins, for example)
  part      pit stops only: 'in' (until it stops) or 'out' (as it rejoins); left out = both
  score     any number, shown in Studio's list
Everything except event or at may be left out: the filming style then decides.

WHAT r GIVES
r.minutes  how long the reel may be, from the filming style
r.events   list of dictionaries: id, kind ('lights', 'start', 'first lap', 'pass', 'contact', 'wall', 'wheel off', 'wheel back', 'pit stop', 'off track'), t (seconds in the replay), clock, lap, car, other (slot number or None), text; some have more: 'off' (metres off the track), 'copy' (a copy the user made), 'stop' (a pit stop: t_in, box, go, out = times in the replay or None)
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
    """('race', dict) or ('rules', program) from an AI's answer or a file."""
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
