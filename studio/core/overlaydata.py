"""What the overlay shows at replay time t, from raceread's checked records.

  position      the running order records (race['raw']['order']): rF2's, put
                right by moments.order.
  lap, gaps     line crossing records. A gap is the difference between two
                cars' crossing times of the SAME line on the SAME lap, so it
                is exact there and is held until the next line.
  live gaps     the time since the car ahead was at the same place, from the
                recorded positions (about 9 a second). See _live.
  last, best    the lap time in the S/F crossing record (line 0). The value at
                S1/S2 is time into the lap, and -1 means no time: not used.
  pit           pitstops.py: the pit state records, and the car standing still.
  wheel         part-off bits 0 and 1 (front wheels, the ones watched).
A car that rF2 drops from its running order is kept, marked 'gone': the
replay does not say why it left.

OverlayData is made on the window's thread when a race is opened. static() is what the page gets once, at() what
it gets ten times a second: that one is called on server threads, for the editor and for OBS at the same time, so
it only reads the race. What it keeps for speed (_seen_live, _ts, _tc, _path) can be made anew at any moment.
Used by app/overlay_tab.py only.

A driver can take another car in practice and keep his slot: class and number are those of the car at t
(model, number, group); without t they are those of the last one.

Names: r = race['raw'] (raceread.py); c, cid = a car's slot number in rF2; t, et = seconds in the replay (rF2's
session clock), not seconds since the green light; cls = the car model as the replay has it; group = the racing
class; line 0, 1, 2 = finish line, end of sector 1, end of sector 2."""
import re
from bisect import bisect_right

import numpy as np

import pitpath
import pitstops
import drivers
import raceread
import radar
import recinfo

SEQ = {1: 0, 2: 1, 0: 2}        # S1, S2, S/F within a lap
# laps done * 3 + SEQ[line] numbers every line a car crosses, one after the other round the race ("seq" below):
# two cars crossed the same line on the same lap when their seq is the same


NEAR = 40.0                     # m: the same place on the track, also seen from the pit lane. For _place_gap only; other modules have other NEARs
# GROUP_COLS: class colours the user has not picked, in alphabetical order of the class names
# TYRE_COLS: a word in the tyre's name and its usual colour (the user's rule: soft red, medium yellow, hard white, intermediate green, wet blue)
GROUP_COLS = ['#e5484d', '#3b9bff', '#46c46a', '#f2cf45', '#b57bee', '#f58a3c']
TYRE_COLS = [('soft', '#ff4b4b'), ('medium', '#f6c343'), ('hard', '#f1f3f6'), ('inter', '#2ed573'), ('wet', '#3b9bff'), ('rain', '#3b9bff')]


def tyre_colour(name):
    """The usual colour for a tyre name, '' when no word fits."""
    return next((c for k, c in TYRE_COLS if k in name.lower()), '')


class OverlayData:
    def __init__(self, race, tmap):
        """tmap: the track's map (trackaiw.py: points (x, -z), dist, length, sectors, pit, road), or None."""
        # --- what the replay has not: numbers, tyre names, damage
        r = race['raw']
        self.race = race
        # slot -> its cars here [(from, model, car file)], only where the one in the roster (the last of the session) is not the only one
        self.many = {c: rows for c, x in race['roster'].items() for rows in [drivers.cars(race, c)] if len(rows) > 1 or rows[0][1:] != (x.get('carClass', ''), x.get('vehicle', ''))}
        self.rec, self.rec_tyres, self.rec_dmg = recinfo.read(race['path'])
        two = race.get('rec2')              # the second recorder, where the first one has nothing
        if two and self.rec_dmg is None:
            self.rec, self.rec_tyres, self.rec_dmg = self.rec or two['cars'], self.rec_tyres or two['tyres'], two['damage']
        self.cls = {}                       # class -> dict(group, ty), typed by the user
        self.results = race.get('results') or {}       # rF2's results file, see results.py
        # the number: recorder, else rF2's results file, else the digits the car file's name begins with (20_AMR.VEH). Of the last car, see number()
        self.nums = {c: m[0] for c, x in race['roster'].items() if (m := re.match(r'\d{1,3}(?=[_\W])', x.get('vehicle') or ''))}
        self.nums.update((c, x['num']) for c, x in self.results.items() if x['num'])
        self.nums.update((c, x['num']) for c, x in self.rec.items() if x.get('num'))
        for c in self.many:
            self.nums[c] = self.number(c)
        self.grp = {}                       # class name -> colour, picked by the user
        # {class: {index in the car's tyre list: name}}
        self.tyre_names = self._names(race)
        for c, x in self.results.items():
            d = self.tyre_names.setdefault(race['roster'].get(c, {}).get('carClass', ''), {})
            d.update(x['tyres'])                # number and name side by side in the file: these win
        # --- records as the replay has them, with their times beside them for bisect
        self.drive_t = None
        self.flags = [(t, v) for t, v in r['flags']]
        self.flags_t = [t for t, _ in self.flags]
        self.map = tmap
        self.green = raceread.green(r)
        self.order = r['order']
        self.order_t = [t for t, _ in self.order]
        # --- line crossings after the green: cross[car] = [(time, seq, line, lap time so far, laps done before)]
        self.cross, self.cross_t, self.seq_et = {}, {}, {}
        self.line, self.line_t, self.lap_last, self.lap_best = {}, {}, {}, {}      # the finish line only, made once: car() looks in them
        for cid, rows in r['cross'].items():
            rows = [(et, l * 3 + SEQ[line], line, el, l) for et, l, line, el in sorted(rows)
                    if et > self.green and line in SEQ]
            # a lap number that comes twice at the finish line: only the later crossing counts, it ends that lap
            # (as raceread.line_rows and directing.Race.laps; Castle Combe car 27, the roll over the line at Spa)
            last = {x[4]: i for i, x in enumerate(rows) if x[2] == 0}
            rows = [x for i, x in enumerate(rows) if x[2] or last[x[4]] == i]
            self.cross[cid] = rows
            self.cross_t[cid] = [x[0] for x in rows]
            d = self.seq_et[cid] = {}
            for x in rows:
                d.setdefault(x[1], x[0])
            laps = self.line[cid] = [x for x in rows if x[2] == 0]
            self.line_t[cid] = [x[0] for x in laps]
            a, b = self.lap_last[cid], self.lap_best[cid] = [], []       # the last and the best lap time after each crossing
            for x in laps:
                v = x[3] if x[3] > 0 else None           # -1: no time for this lap
                a.append(v if v is not None else a[-1] if a else None)
                b.append(v if not b or b[-1] is None else b[-1] if v is None else min(b[-1], v))
        self.track_t = {c: rows.col(0) for c, rows in r['track'].items()}
        self._path, self._seen_live, self._fin = {}, {}, None
        self.stops, self.lane = pitstops.stops(race), pitstops.lane(race)
        self.drs, self.drs_range = raceread.drs(race), raceread.drs_range(race)
        self.parts = {}
        # --- lost wheels: only the front ones, the rear bits were never watched on a real car
        for t, cid, w, on, _ in r['parts']:
            if w < 2:
                self.parts.setdefault(cid, []).append((t, w, on))
        self.ids = [c for c, v in race['roster'].items() if not v.get('safetyCar')]
        self.over = self._over()
        # --- the end: flag = when the winner crossed the line (the first of the cars with the most laps)
        fin = [(x[4], -x[0]) for c in self.cross for x in self.cross[c] if x[2] == 0]
        # a recording that stops before the race ends (a part of a long race, a practice): no finish in it
        self.flag = race['length'] + 1.0 if self.over is False else -max(fin)[1] if fin else race['length']
        self.done = {c: n + 1 for c, _, n in self.finish_order()}      # car -> the laps it had done at its finish
        # how many marshal posts the track has: after the flag the record lists all of them (the chequered flag, so
        # it seems), so the highest number there is the number of posts. Without a finish: the highest number seen
        self.posts = max((a for t, v in self.flags for a in v[1::2] if t > self.flag), default=0) or \
            max((a for _, v in self.flags for a in v[1::2]), default=1)
        # --- the grid: the running order at the green light
        grid = self._order_rec(self.green)
        self.grid = {c: i + 1 for i, c in enumerate(grid)}
        # the last place each car held, for cars rF2 has dropped
        self.seen = {}
        for t, o in self.order:
            for i, c in enumerate(o):
                self.seen.setdefault(c, []).append((t, i + 1))
        self.seen_t = {c: [x[0] for x in rows] for c, rows in self.seen.items()}
        # kept for speed: times per list, grid place in class, repr of self.cls, tyre colours
        self._ts, self._cgrid, self._sig, self._tc = {}, None, None, {}

    def _over(self):
        """Was the race over in this recording? By the end rF2 itself had planned (a time or a number of
        laps), as directing.Race.over. None = the replay does not say."""
        line = []
        # each lap of each car: (time it ended, how many laps that made)
        for c in self.ids:
            by, sector = {}, False
            for x in self.cross.get(c, ()):
                if x[2]:
                    sector = True
                elif x[4] or sector:                    # the line crossed from the grid is not a lap
                    by[x[4]] = x[0]
            line += [(by[k], n) for n, k in enumerate(sorted(by), 1)]
        plan = self.race['raw'].get('plan') or []
        if not line or not plan:
            return None
        last = max(line)[0]
        # a plan row is (time, laps, end time): the last one that was known while cars still crossed the line
        _, laps, end = ([p for p in plan if p[0] <= last] or plan[:1])[-1]
        # no limit is written as a huge number (1e30 s, 2 ** 31 - 1 laps), so only values below that count
        if 0 < end < 1e30:
            return last >= end
        return max(n for _, n in line) >= laps if 0 < laps < 2 ** 31 - 1 else None

    def _times(self, rows):
        """The times of a list of rows (the first of each), made once per list: for bisect."""
        # Python can use an id again for another list, so the list itself is compared too
        k = self._ts.get(id(rows))
        if k is None or k[0] is not rows or len(k[1]) != len(rows):
            k = self._ts[id(rows)] = rows, [x[0] for x in rows]
        return k[1]

    def _names(self, race):
        """{class: {index: tyre name}}: the recorder's names next to the
        replay's indexes, at each moment the recorder wrote one. The replay's record up to 30 s
        after it is taken; a name followed by another one within 60 s is not used. Why 30 and 60: reason not found."""
        out = {}
        for cid, rows in self.rec_tyres.items():
            have = race['raw']['tyre'].get(cid)
            if not have:
                continue
            for i, (t, *names) in enumerate(rows):
                d = out.setdefault(self.model(cid, t) if cid in race['roster'] else '', {})
                if i + 1 < len(rows) and rows[i + 1][0] < t + 60:
                    continue
                k = bisect_right([x[0] for x in have], t + 30) - 1
                if k < 0:
                    continue                        # before the replay's first tyre record
                for ix, n in zip(have[k][1], names):
                    d.setdefault(ix, n)
        return out

    def model(self, cid, t=None):
        """The car model (the replay's class) in this slot at t."""
        return drivers.car_at(self.race, cid, t)[0] if cid in self.many else self.race['roster'][cid].get('carClass', '')

    def _which(self, cid, t):
        """(its cars, which of them at t, from, to) of a slot that had several. The moments of the second recorder (skr2.py) are the same as the
        replay's within 0.01 s (46 changes in 12 practices, 31 Dec 2026), so 0.1 s of room is enough to tell what belongs to which car."""
        rows = self.many[cid]
        k = len(rows) - 1 if t is None else max(0, bisect_right([x[0] for x in rows], t) - 1)
        return rows, k, rows[k][0] - .1 if k else -1e9, rows[k + 1][0] - .1 if k + 1 < len(rows) else 1e9

    def number(self, cid, t=None):
        """The number of the car in this slot at t, '' = not known. Only where the slot had several cars is there anything to find out. The second
        recorder writes a car's name at each change (names); a car without one came after it had stopped. Without names: the first recorder wrote
        the first car's name only, an older small file of the second one has the last car's, and rF2's results file has one car, which it names."""
        if cid not in self.many:
            return self.nums.get(cid, '')
        rows, k, a, b = self._which(cid, t)
        file, x, r = rows[k][2], self.rec.get(cid) or {}, self.results.get(cid) or {}
        if x.get('names'):
            its = next((n for s, n in reversed(x['names']) if a <= s < b), '')
        else:
            second = self.rec is (self.race.get('rec2') or {}).get('cars')
            its = x.get('num') if file == self.race['roster'][cid]['cars'][-1 if second else 0][2] else ''
        return its or (r.get('num') if r.get('veh') == file.lower() else '') or (re.match(r'\d{1,3}(?=[_\W])', file) or [''])[0]

    def group(self, cid, t=None):
        """The car's racing class: typed by the user, else from the results
        file, else the replay's own class of that car model. Of several cars of a slot the results file has only one; for the
        others another car of that model, or the one class there is."""
        cls = self.model(cid, t)
        x = self.results.get(cid) or {}
        its = x.get('group') if cid not in self.many or drivers.car_at(self.race, cid, t)[1].lower() == x.get('veh') else ''
        return self.cls.get(cls, {}).get('group') or its or self.group_found(cls) or (self._only_group() if cid in self.many else '') or cls

    def _only_group(self):
        """The class of the race when the results file has only one."""
        g = {x['group'] for x in self.results.values() if x['group']}
        return g.pop() if len(g) == 1 else ''

    def group_found(self, cls):
        """The class rF2's results file gives any car of this model: for a car the file has not (its driver left)."""
        return next((x['group'] for c, x in self.results.items() if x['group'] and self.race['roster'][c].get('carClass', '') == cls), '')

    def groups(self):
        """{class: colour} of this race, or {} if all cars are in one."""
        g = sorted({self.group(c, a) for c in self.ids for a in ([x[0] for x in self.many.get(c, ())] or [None])})
        return {n: self.grp.get(n) or GROUP_COLS[i % len(GROUP_COLS)] for i, n in enumerate(g)} if len(g) > 1 else {}

    def names_for(self, cls):
        """{index: tyre name} of a car model. Typed by the user goes first."""
        typed = [x.strip() for x in (self.cls.get(cls, {}).get('tyres') or '').split(',') if x.strip()]
        out = dict(enumerate(typed)) if typed else dict(self.tyre_names.get(cls, {}))
        out.update((int(n), x['name']) for n, x in (self.cls.get(cls, {}).get('ty') or {}).items() if x.get('name'))
        return out

    def tyre_cols(self, cid, t):
        """The colour of the front and the rear tyre type at t, '' = none known."""
        names = self.tyre(cid, t)
        if not names:
            return ['', '']
        cls = self.model(cid, t)
        rows = self.race['raw']['tyre'][cid]
        ty = self.cls.get(cls, {}).get('ty') or {}
        k = max(0, bisect_right(self._times(rows), t) - 1)
        return [ty.get(str(n), {}).get('col') or tyre_colour(name) for n, name in zip(rows[k][1], names)]

    def tyre(self, cid, t):
        """The names of the front and the rear tyre type at t, or None. A type without a name is "type 2" (counted from 1)."""
        rows = self.race['raw']['tyre'].get(cid)
        if not rows:
            return None
        k = max(0, bisect_right(self._times(rows), t) - 1)
        n = self.names_for(self.model(cid, t))
        return [n.get(i, 'type %d' % (i + 1)) for i in rows[k][1]]

    def damage(self, cid, t):
        """The recorder's own values: dent level 0/1/2 at 8 points in rF2's
        order (front, then round by the left), flat wheels and lost wheels as
        bits FL FR RL RR. None = not recorded, which is not 'undamaged'.
        body, all: TinyPedal's two percentages, its damage widget's
        (1 - dents / 16) and its vehicle integrity (also minus 100 for a
        lost wheel and 50 for a lost part)."""
        if self.rec_dmg is None or cid not in self.rec:
            return None
        rows = self.rec_dmg.get(cid, ())
        k = bisect_right(self._times(rows), t) - 1 if rows else -1
        # recorded but no row yet: nothing has happened to it, that is undamaged
        _, d, flat, off, part = rows[k] if k >= 0 else (0, (0,) * 8, 0, 0, 0)
        body = 1 - sum(d) / 16
        return dict(d=list(d), flat=flat, off=off, body=round(100 * body),
                    all=round(100 * max(0, body - (off > 0) - part / 2)))

    def yellow(self, t):
        """Sectors with a yellow now. The replay names marshal posts; the
        sector is the post's share of the lap (agreed with the recorder in 8
        of 8 yellows, none of them in sector 1). Only between the green and the finish.
        A record is one byte, then pairs (post, bits); the bits are not understood."""
        i = bisect_right(self.flags_t, t) - 1
        m = self.map
        if i < 0 or t < self.green or t > self.flag or not m or not m['sectors']:
            return []
        v = self.flags[i][1]
        # not post 1: it stands alone in the leader's last lap, taken for the white flag (a guess, never watched)
        posts = [a for a, b in zip(v[1::2], v[2::2]) if a > 1]
        return sorted({bisect_right(m['sectors'][:2], a / self.posts * m['length']) + 1 for a in posts})

    def drv(self, cid, t):
        """Speed (km/h), gear ('R', 'N', '1' ...), throttle and brake (%) of one car, from its last record at t."""
        rows = self.race['raw']['drive'].get(cid)
        i = bisect_right(self.track_t.get(cid, ()), t) - 1
        if not rows or i < 0:
            return None
        v, g, th, br, _ = rows[i]
        return dict(v=round(v), g='R' if g < 0 else 'N' if g == 0 else str(g), th=round(th), br=round(br))

    def marks(self, events, verdict=lambda e: None):
        """What the timeline and the log list: the events, and the fastest lap.
        Never one the user marked wrong; one of an unproven kind only after
        the user marked it right.
        verdict(event): 'right', 'wrong' or None, from the Events tab. e['copy'] = the same event a second time, for
        another clip of it; e['fight'] False = a close rejoin next to a car that is laps down or of another class. place = the N of "for PN" in its text."""
        out = [dict(t=round(e['t'], 2), kind=e['kind'], car=e['car'], other=e.get('other'), lap=e.get('lap'),
                    clock=e['clock'], stop=self._stop(e.get('stop'), e['car']), place=(re.search(r'for P(\d+)', e['text']) or [None, None])[1])
               for e in events if e['car'] is not None and e['kind'] not in ('first lap', 'moment') and e.get('fight') is not False and e['t'] >= self.green
               and not e.get('copy') and verdict(e) != 'wrong' and (e['proven'] or verdict(e) == 'right')]
        best = min(((x[3], x[0], c, x[4]) for c in self.ids for x in self.cross.get(c, ()) if x[2] == 0 and x[3] > 0), default=None)
        if best:
            out.append(dict(t=round(best[1], 2), kind='fastest lap', car=best[2], other=None, lap=best[3] + 1,
                            clock=raceread.clock(best[1] - self.green), time=best[0]))
        return sorted(out, key=lambda e: e['t'])

    # s: one stop from pitstops.py (box = stands still, go = drives off, t_in and out = the pit lane)
    def _stop(self, s, cid):
        """[when it is known, short text for the log, text for the comment bar] of a pit stop."""
        if not s or s['go'] is None:
            return None
        say = [w for w in (s['lane'] is not None and '%.1f s in the pit lane' % s['lane'], s['stopped'] is not None and '%.1f s stopped' % s['stopped']) if w]
        say += s.get('wing', [])
        return [round(s['out'] or s['go'], 2), pitstops.text(s, True), ', '.join(say)]

    def pit_line(self, cid):
        """The car's stops for the pit timeline: into the pit lane, standing,
        driving off, back on the track (None = not known or never), the lap it
        came in on, and the laps of the stint before it (full laps since it
        left its box, counted as the tower's 'laps since stop')."""
        laps = self.line.get(cid, ())
        # left: when this stint began
        out, left = [], self.green
        for s in self.stops.get(cid, ()):
            a = s['t_in'] if s['t_in'] is not None else s['box']
            before = [x for x in laps if x[0] <= a]
            out.append(dict(a=round(a, 2), box=round(s['box'], 2), go=None if s['go'] is None else round(s['go'], 2), out=None if s['out'] is None else round(s['out'], 2),
            # + 2: the record has the laps done BEFORE that line, and it is on the lap after the one it ended
                            lap=before[-1][4] + 2 if before else 1, laps=sum(1 for x in laps if left < x[0] <= s['box'])))
            left = s['go'] if s['go'] is not None else 1e9       # it never drove off: no stint after it
        return out

    def _order_rec(self, t):
        """The running order, its last record at or before t: [car], the leader first."""
        if not self.order:
            return []
        return self.order[max(0, bisect_right(self.order_t, t) - 1)][1]

    def static(self, events=(), verdict=lambda e: None):
        """What the page needs once per race, as a dict that json can write. events, verdict: see marks()."""
        ros, m = self.race['roster'], self.map
        # laps: when the leader of the moment began each lap = the first car over the line, whoever that is
        laps = {}
        for rows in self.cross.values():
            for x in rows:
                if x[2] == 0:
                    laps[x[4]] = min(x[0], laps.get(x[4], 1e9))
        return dict(grid=sorted(self.grid, key=self.grid.get), flag=self.flag, finish=self.finish_order(),
                    pits={c: self.pit_line(c) for c in self.ids}, events=self.marks(events, verdict), laps=[self.green] + [laps[k] for k in sorted(laps)],
                    nums=self.nums, groups=self.groups(), track=self.race['track'], green=self.green, reds=raceread.reds(self.race['raw']), length=self.race['length'],
                    cars={c: dict(name=drivers.rows(self.race, c)[0][1], stints=drivers.rows(self.race, c), veh=ros[c].get('vehicle', ''),
                                  cls=ros[c].get('carClass', ''), grp=self.group(c),
                                  # only where the slot had more than one car: [from, car file, class, racing class, number]
                                  **({'cars': [[a, f, m, self.group(c, a), self.number(c, a)] for a, m, f in self.many[c]]} if c in self.many else {})) for c in self.ids},
                    lap=m['length'] if m else None, sectors=m['sectors'] if m else [],
                    road=[[x[2:6] for x in m['road'][k]] for k in ('loop', 'pit')] if m and m.get('road') else None,
                    map=dict(points=m['points'], dist=m['dist'], pit=(m.get('pit') or {}).get('points'), pit_cars=pitpath.trace(self.race, m['points'])) if m else None)

    def finish_order(self):
        """[[car, time at the line, laps]] of every car that crossed the line once the winner had (self.flag), in
        finishing order: more laps first, then who crossed first. From the replay's own line crossings."""
        out = []
        for c in self.ids if self.over is not False else ():          # no finish in a recording that stops before the end
            x = next((x for x in self.line.get(c, ()) if x[0] >= self.flag - .01), None)
            if x:
                out.append([c, round(x[0], 3), x[4]])
        return sorted(out, key=lambda r: (-r[2], r[1]))

    def _last(self, cid, t):
        """index of the car's last crossing at t, or -1"""
        return bisect_right(self.cross_t.get(cid, ()), t) - 1

    def _finishes(self):
        """{car: (time, laps)} of finish_order(), worked out once. Empty for a session that is no race."""
        if self._fin is None:
            self._fin = {c: (t, n) for c, t, n in self.finish_order()} if raceread.is_race(self.race) else {}
        return self._fin

    def _gap(self, cid, ahead, t):
        """('t', seconds) or ('l', laps) behind `ahead`, or None.
        A car that has taken the flag keeps the gap it finished with (owner, 2026-12-30): what it does on the lap
        back to the pits is no race. As long as `ahead` is still racing (a lapped car takes the flag before cars that
        are in front of it) that is the gap at this car's own finish; once both have finished, the one of the result:
        laps, or else the time between the two at the line."""
        fin = self._finishes()
        f, g = fin.get(cid), fin.get(ahead)
        if f and t >= f[0]:
            if g and t >= g[0]:
                return ['l', g[1] - f[1]] if g[1] > f[1] else ['t', round(f[0] - g[0], 3)] if g[1] == f[1] and f[0] >= g[0] else None
            t = f[0] + .001             # .001: finish_order() rounds, the crossing itself must count
        # the laps `ahead` drives after its own finish do not count either, or a car still racing would get a lap more
        until = min(t, g[0] + .001) if g else t
        i = self._last(cid, t)
        if i < 0:
            return None
        et, seq = self.cross[cid][i][:2]
        j = self._last(ahead, min(et, until))
        if j < 0:
            return None
        at_et = self.cross[ahead][j][1]
        # 3 seq = one lap
        # laps down at the car's last line, plus the full laps `ahead` has
        # done since then (a car standing still crosses no more lines)
        down = (at_et - seq) // 3 + (self.cross[ahead][self._last(ahead, until)][1] - at_et) // 3
        if down >= 1:
            return ['l', down]
        a = self.seq_et[ahead].get(seq)
        return None if a is None or a > et else ['t', round(et - a, 3)]
        # a > et: `ahead` crossed that line later, so it was behind at that line

    def _live(self, cid, ahead, t):
        """_gap, but moving between the lines: how long ago `ahead` was where
        `cid` is now. Looked for only between the line they both passed last
        and the next one, so another part of the track is never meant. The
        value of every full second, so it can be read. Where the place is not
        found (or laps down) it is the gap at the line."""
        f = self._finishes().get(cid)
        if f and t >= f[0]:                 # it has finished: the gap stands still, see _gap
            return self._gap(cid, ahead, t)
        t = float(int(t))
        key = (cid, ahead)
        if self._seen_live.get(key, (None,))[0] == t:
            return self._seen_live[key][1]
        g = self._gap(cid, ahead, t)
        if g and g[0] == 't':
            g = self._place_gap(cid, ahead, t) or g
        self._seen_live[key] = t, g
        return g

    def _place_gap(self, cid, ahead, t):
        """The gap of _live by place: ['t', seconds], or None when it cannot be told. Straight pieces between the
        recorded positions of `ahead`; the time is taken at the nearest point of the nearest piece. The map's own
        coordinates (x, -z), metres.
        0.0: `ahead` is ahead in the running order but not on the road. Both crossed line 7; `cid` is now 300 m past it and `ahead` was
        never within NEAR of that place, nor has it reached line 8: it is still behind, `cid` has just passed it and the order
        does not say so yet. If `ahead` did reach line 8 it must have been here, only no record of it is near: None, and _live takes the
        gap at the line."""
        seq = self.cross[cid][self._last(cid, t)][1]
        me, ts = self.xy(cid, t), self.track_t.get(ahead)
        if me is None or ts is None:
            return None
        if ahead not in self._path:
            rows = self.race['raw']['track'][ahead]
            self._path[ahead] = np.column_stack([np.asarray(rows.col(1), float), -np.asarray(rows.col(2), float)])
        # from where they last both were to the next line, with half a second to spare at both ends
        a = self.seq_et[ahead][seq] - .5
        b = min(t, self.seq_et[ahead].get(seq + 1, t) + .5)
        i, j = max(0, bisect_right(ts, a) - 1), bisect_right(ts, b)
        p, w = self._path[ahead][i:j], np.asarray(ts[i:j], float)
        if len(p) < 2:
            return None
        # k: how far along each piece the nearest point is (0 to 1); away: how far off that point is
        d = p[1:] - p[:-1]
        n = (d ** 2).sum(1)
        k = np.clip(((np.array(me) - p[:-1]) * d).sum(1) / np.where(n > 0, n, 1), 0, 1)
        away = np.hypot(*(p[:-1] + d * k[:, None] - me).T)
        m = int(away.argmin())
        if away[m] > NEAR:                  # `ahead` has not been here: see above
            return ['t', 0.0] if seq + 1 not in self.seq_et[ahead] or self.seq_et[ahead][seq + 1] > t else None
        return ['t', round(max(0.0, t - float(w[m] + k[m] * (w[m + 1] - w[m]))), 3)]

    def drs_now(self, cid, t):
        """2 = open, 1 = close enough to use it (needs the second recorder's file), 0 = neither; None: a race without DRS."""
        if not self.drs:
            return None
        return 2 if any(a <= t < b for a, b in self.drs.get(cid, ())) else int(any(x[0] <= t < x[1] for x in self.drs_range.get(cid, ())))

    def car(self, cid, t):
        """The values of one car at t, for the tower and the car card. None = not known; ids and gaps are added in at()."""
        laps, ts = self.line.get(cid, ()), self.line_t.get(cid, ())
        n = bisect_right(ts, t)                     # finish line crossings so far
        off = {}
        for tt, w, on in self.parts.get(cid, ()):
            if tt <= t:
                off[w] = on
        into = next((a for a, b in self.lane.get(cid, ()) if a <= t < b), None)
        st = [s for s in self.stops.get(cid, ()) if s['box'] <= t]
        done = [s for s in st if s['go'] is not None and s['go'] <= t]
        # + 2: laps done before that crossing, + the one it ended, + the one it is on
        lap = (laps[n - 1][4] + 2) if n else 1
        lap = min(lap, self.done.get(cid, lap))     # it has finished: its last lap stays, there is no next one
        since = n - bisect_right(ts, done[-1]['go'] if done else self.green)      # laps since the last stop
        return dict(drs=self.drs_now(cid, t), dmg=self.damage(cid, t), tyre=self.tyre(cid, t), stint=since, pit_t=round(t - into, 1) if into is not None else None,
                    lap=lap, last=self.lap_last[cid][n - 1] if n else None,
                    best=self.lap_best[cid][n - 1] if n else None, stops=len(st), still=round(done[-1]['stopped'], 1) if done else None,
                    lane=next((round(s['lane'], 1) for s in reversed(done) if s['lane'] is not None and s['out'] <= t), None),
                    tyc=self._cols(cid, t), pit=into is not None, wheel=sorted(w for w, on in off.items() if on))

    def _cols(self, cid, t):
        """tyre_cols for car(): worked out once per tyre record of the car, until the user changes a class."""
        rows = self.race['raw']['tyre'].get(cid)
        if not rows:
            return ['', '']
        sig = repr(self.cls)                # the Cars and Tyres windows put another dict here: then all colours are made again
        if sig != self._sig:
            self._sig, self._tc = sig, {}
        k = cid, max(0, bisect_right(self._times(rows), t) - 1), self.model(cid, t)
        if k not in self._tc:
            self._tc[k] = self.tyre_cols(cid, t)
        return list(self._tc[k])

    def xy(self, cid, t):
        """The car on the map, (x, -z), between its two nearest records."""
        ts, rows = self.track_t.get(cid), self.race['raw']['track'].get(cid)
        if ts is None:
            return None
        i = bisect_right(ts, t) - 1
        if i < 0:
            return None
        t0, x, z = rows[i]
        if i + 1 < len(rows):
            t1, x1, z1 = rows[i + 1]
            # as in radar.pose: not across a hole in the records or a jump to the garage
            if t1 - t0 < 1.0 and abs(x1 - x) + abs(z1 - z) < 200:
                k = (t - t0) / (t1 - t0)
                x, z = x + (x1 - x) * k, z + (z1 - z) * k
        return [round(x, 1), round(-z, 1)]

    @property
    def cgrid(self):
        """{car: grid place within its class}. Kept until the user changes a class."""
        key = [(k, v.get('group')) for k, v in self.cls.items()]
        if self._cgrid and self._cgrid[0] == key:
            return self._cgrid[1]
        n, out = {}, {}
        for c in sorted(self.grid, key=self.grid.get):
            if c in self.race['roster']:
                g = self.group(c, self.green)
                n[g] = out[c] = n.get(g, 0) + 1
        self._cgrid = key, out
        return out

    def at(self, t, focus=None):
        """Everything the page shows at time t. focus: the car on camera, or None. The cars come in the
        running order, then those rF2 has dropped, by the last place they held. Leading c in a name (cpos, cgap ...) = within
        the class, l = live (lgap = live gap to the leader, lint = live gap to the car ahead)."""
        now = [c for c in self._order_rec(t) if c in self.race['roster'] and c in self.ids]
        gone = []
        for c in self.ids:
            if c not in now:
                k = bisect_right(self.seen_t.get(c, ()), t)
                gone.append((self.seen[c][k - 1][1] if k else 99, c))
        cars = []
        cgrid = self.cgrid
        ahead = {}                              # class -> its cars so far, in order
        for i, c in enumerate(now + [c for _, c in sorted(gone)]):
            d = self.car(c, t)
            here = i < len(now)
            d.update(id=c, pos=i + 1 if here else None, xy=self.xy(c, t) if here else None,
                     gap=self._gap(c, now[0], t) if here and i else None,
                     int=self._gap(c, now[i - 1], t) if here and i else None,
                     lgap=self._live(c, now[0], t) if here and i else None, lint=self._live(c, now[i - 1], t) if here and i else None,
                     gain=(self.grid[c] - i - 1) if here and c in self.grid else None)
            if here:                            # the same within its class
                g = ahead.setdefault(self.group(c, t), [])
                d.update(cpos=len(g) + 1, cgap=self._gap(c, g[0], t) if g else None, cint=self._gap(c, g[-1], t) if g else None,
                         clgap=self._live(c, g[0], t) if g else None, clint=self._live(c, g[-1], t) if g else None,
                         cgain=cgrid[c] - len(g) - 1 if c in cgrid else None)
                g.append(c)
            cars.append(d)
        return dict(flag=self.yellow(t), drv=self.drv(focus, t) if focus is not None else None,
                    t=round(t, 2), race=round(t - self.green, 2), focus=focus, cars=cars,
                    radar=radar.near(self.race, self.track_t, now, focus, t, {c['id']: c['pit'] for c in cars}.get) if focus is not None else None,
                    lap=cars[0]['lap'] if cars else None)
