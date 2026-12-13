"""What the overlay shows at replay time t, from raceread's checked records.

  position      rF2's own running order record (about every 4 s)
  lap, gaps     line crossing records. A gap is the difference between two
                cars' crossing times of the SAME line on the SAME lap, so it
                is exact there and is held until the next line.
  last, best    the lap time in the S/F crossing record (line 0). The value at
                S1/S2 is time into the lap, and -1 means no time: not used.
  pit           pitstops.py: the pit state records, and the car standing still.
  wheel         part-off bits 0 and 1 (front wheels, the ones watched).
A car that rF2 drops from its running order is kept, marked 'gone': the
replay does not say why it left."""
import re
from bisect import bisect_right

import pitstops
import raceread
import radar
import recinfo

SEQ = {1: 0, 2: 1, 0: 2}        # S1, S2, S/F within a lap


GROUP_COLS = ['#e5484d', '#3b9bff', '#46c46a', '#f2cf45', '#b57bee', '#f58a3c']
class OverlayData:
    def __init__(self, race, tmap):
        r = race['raw']
        self.rec, self.rec_dmg = recinfo.read(race['path'])
        self.cls = {}                           # car model -> {group}, typed by the user
        self.results = race.get('results') or {}       # rF2's results file, see results.py
        self.nums = {c: x['num'] for c, x in self.results.items() if x['num']}
        self.nums.update((c, x['num']) for c, x in self.rec.items() if x.get('num'))
        self.grp = {}                       # class name -> colour, picked by the user
        self.drive_t = None
        self.flags = [(t, v) for t, v in r['flags']]
        self.flags_t = [t for t, _ in self.flags]
        self.race, self.map = race, tmap
        self.green = next((t for t, fr in r['lights'] if fr == 6), 0.0)
        self.order = r['order']
        self.order_t = [t for t, _ in self.order]
        self.cross, self.cross_t, self.seq_et = {}, {}, {}
        for cid, rows in r['cross'].items():
            rows = [(et, l * 3 + SEQ[line], line, el, l) for et, l, line, el in sorted(rows)
                    if et > self.green and line in SEQ]
            self.cross[cid] = rows
            self.cross_t[cid] = [x[0] for x in rows]
            d = self.seq_et[cid] = {}
            for x in rows:
                d.setdefault(x[1], x[0])
        self.track_t = {c: rows.col(0) for c, rows in r['track'].items()}
        self.stops, self.lane = pitstops.stops(race), pitstops.lane(race)
        self.parts = {}
        for t, cid, w, on, _ in r['parts']:
            if w < 2:
                self.parts.setdefault(cid, []).append((t, w, on))
        fin = [(x[4], -x[0]) for c in self.cross for x in self.cross[c] if x[2] == 0]
        self.flag = -max(fin)[1] if fin else race['length']
        self.posts = max((a for t, v in self.flags for a in v[1::2] if t > self.flag), default=0) or \
            max((a for _, v in self.flags for a in v[1::2]), default=1)
        grid = self._order_rec(self.green)
        self.grid = {c: i + 1 for i, c in enumerate(grid)}
        self.ids = [c for c, v in race['roster'].items() if not v.get('safetyCar')]
        # the last place each car held, for cars rF2 has dropped
        self.seen = {}
        for t, o in self.order:
            for i, c in enumerate(o):
                self.seen.setdefault(c, []).append((t, i + 1))

    def group(self, cid):
        """The car's racing class: typed by the user, else from the results
        file, else the replay's own class of that car model."""
        cls = self.race['roster'][cid].get('carClass', '')
        return self.cls.get(cls, {}).get('group') or self.group_found(cls) or cls

    def group_found(self, cls):
        return next((x['group'] for c, x in self.results.items() if x['group'] and self.race['roster'][c].get('carClass', '') == cls), '')

    def groups(self):
        """{class: colour} of this race, or {} if all cars are in one."""
        g = sorted({self.group(c) for c in self.ids})
        return {n: self.grp.get(n) or GROUP_COLS[i % len(GROUP_COLS)] for i, n in enumerate(g)} if len(g) > 1 else {}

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
        k = bisect_right([x[0] for x in rows], t) - 1
        _, d, flat, off, part = rows[k] if k >= 0 else (0, (0,) * 8, 0, 0, 0)
        body = 1 - sum(d) / 16
        return dict(d=list(d), flat=flat, off=off, body=round(100 * body),
                    all=round(100 * max(0, body - (off > 0) - part / 2)))

    def yellow(self, t):
        """Sectors with a yellow now. The replay names marshal posts; the
        sector is the post's share of the lap (agreed with the recorder in 8
        of 8 yellows). Only between the green and the finish."""
        i = bisect_right(self.flags_t, t) - 1
        m = self.map
        if i < 0 or t < self.green or t > self.flag or not m or not m['sectors']:
            return []
        v = self.flags[i][1]
        posts = [a for a, b in zip(v[1::2], v[2::2]) if a > 1]
        return sorted({bisect_right(m['sectors'][:2], a / self.posts * m['length']) + 1 for a in posts})

    def drv(self, cid, t):
        rows = self.race['raw']['drive'].get(cid)
        i = bisect_right(self.track_t.get(cid, ()), t) - 1
        if not rows or i < 0:
            return None
        v, g, th, br, _ = rows[i]
        return dict(v=round(v), g='R' if g < 0 else 'N' if g == 0 else str(g), th=round(th), br=round(br))

    def marks(self, events, verdict=lambda e: None):
        """What the timeline and the log list: the events, and the fastest lap.
        Never one the user marked wrong; one of an unproven kind only after
        the user marked it right."""
        out = [dict(t=round(e['t'], 2), kind=e['kind'], car=e['car'], other=e.get('other'), lap=e.get('lap'),
                    clock=e['clock'], stop=self._stop(e.get('stop'), e['car']), place=(re.search(r'for P(\d+)', e['text']) or [None, None])[1])
               for e in events if e['car'] is not None and e['kind'] not in ('first lap', 'moment') and e['t'] >= self.green
               and not e.get('copy') and verdict(e) != 'wrong' and (e['proven'] or verdict(e) == 'right')]
        best = min(((x[3], x[0], c, x[4]) for c in self.ids for x in self.cross.get(c, ()) if x[2] == 0 and x[3] > 0), default=None)
        if best:
            out.append(dict(t=round(best[1], 2), kind='fastest lap', car=best[2], other=None, lap=best[3] + 1,
                            clock=raceread.clock(best[1] - self.green), time=best[0]))
        return sorted(out, key=lambda e: e['t'])

    def _stop(self, s, cid):
        """[when it is known, short text for the log, text for the comment bar] of a pit stop."""
        if not s or s['go'] is None:
            return None
        say = [w for w in (s['lane'] is not None and '%.1f s in the pit lane' % s['lane'], s['stopped'] is not None and '%.1f s stopped' % s['stopped']) if w]
        return [round(s['out'] or s['go'], 2), pitstops.text(s, True), ', '.join(say)]

    def _order_rec(self, t):
        if not self.order:
            return []
        return self.order[max(0, bisect_right(self.order_t, t) - 1)][1]

    def static(self, events=(), verdict=lambda e: None):
        ros, m = self.race['roster'], self.map
        laps = {}
        for rows in self.cross.values():
            for x in rows:
                if x[2] == 0:
                    laps[x[4]] = min(x[0], laps.get(x[4], 1e9))
        return dict(events=self.marks(events, verdict), laps=[self.green] + [laps[k] for k in sorted(laps)],
                    nums=self.nums, groups=self.groups(), track=self.race['track'], green=self.green, length=self.race['length'],
                    cars={c: dict(name=ros[c].get('driver', ''), veh=ros[c].get('vehicle', ''),
                                  cls=ros[c].get('carClass', ''), grp=self.group(c)) for c in self.ids},
                    lap=m['length'] if m else None, sectors=m['sectors'] if m else [],
                    road=[[x[2:6] for x in m['road'][k]] for k in ('loop', 'pit')] if m and m.get('road') else None,
                    map=dict(points=m['points'], dist=m['dist']) if m else None)

    def _last(self, cid, t):
        """index of the car's last crossing at t, or -1"""
        return bisect_right(self.cross_t.get(cid, ()), t) - 1

    def _gap(self, cid, ahead, t):
        """('t', seconds) or ('l', laps) behind `ahead`, or None."""
        i = self._last(cid, t)
        if i < 0:
            return None
        et, seq = self.cross[cid][i][:2]
        j = self._last(ahead, et)
        if j < 0:
            return None
        at_et = self.cross[ahead][j][1]
        # laps down at the car's last line, plus the full laps `ahead` has
        # done since then (a car standing still crosses no more lines)
        down = (at_et - seq) // 3 + (self.cross[ahead][self._last(ahead, t)][1] - at_et) // 3
        if down >= 1:
            return ['l', down]
        a = self.seq_et[ahead].get(seq)
        return None if a is None or a > et else ['t', round(et - a, 3)]

    def car(self, cid, t):
        rows = self.cross.get(cid, [])
        n = self._last(cid, t) + 1
        laps = [x for x in rows[:n] if x[2] == 0]
        times = [x[3] for x in laps if x[3] > 0]
        off = {}
        for tt, w, on in self.parts.get(cid, ()):
            if tt <= t:
                off[w] = on
        into = next((a for a, b in self.lane.get(cid, ()) if a <= t < b), None)
        st = [s for s in self.stops.get(cid, ()) if s['box'] <= t]
        done = [s for s in st if s['go'] is not None and s['go'] <= t]
        lap = (laps[-1][4] + 2) if laps else 1
        since = sum(1 for x in laps if x[0] > (done[-1]['go'] if done else self.green))
        return dict(dmg=self.damage(cid, t), stint=since, pit_t=round(t - into, 1) if into is not None else None,
                    lap=lap, last=times[-1] if times else None,
                    best=min(times) if times else None, stops=len(st), still=round(done[-1]['stopped'], 1) if done else None,
                    lane=next((round(s['lane'], 1) for s in reversed(done) if s['lane'] is not None and s['out'] <= t), None),
                    pit=into is not None, wheel=sorted(w for w, on in off.items() if on))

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
            if t1 - t0 < 1.0 and abs(x1 - x) + abs(z1 - z) < 200:
                k = (t - t0) / (t1 - t0)
                x, z = x + (x1 - x) * k, z + (z1 - z) * k
        return [round(x, 1), round(-z, 1)]

    @property
    def cgrid(self):
        """{car: grid place within its class}"""
        n, out = {}, {}
        for c in sorted(self.grid, key=self.grid.get):
            if c in self.race['roster']:
                g = self.group(c)
                n[g] = out[c] = n.get(g, 0) + 1
        return out

    def at(self, t, focus=None):
        now = [c for c in self._order_rec(t) if c in self.race['roster'] and c in self.ids]
        gone = []
        for c in self.ids:
            if c not in now:
                held = [p for tt, p in self.seen.get(c, ()) if tt <= t]
                gone.append((held[-1] if held else 99, c))
        cars = []
        cgrid = self.cgrid
        ahead = {}                              # class -> its cars so far, in order
        for i, c in enumerate(now + [c for _, c in sorted(gone)]):
            d = self.car(c, t)
            here = i < len(now)
            d.update(id=c, pos=i + 1 if here else None, xy=self.xy(c, t) if here else None,
                     gap=self._gap(c, now[0], t) if here and i else None,
                     int=self._gap(c, now[i - 1], t) if here and i else None,
                     gain=(self.grid[c] - i - 1) if here and c in self.grid else None)
            if here:                            # the same within its class
                g = ahead.setdefault(self.group(c), [])
                d.update(cpos=len(g) + 1, cgap=self._gap(c, g[0], t) if g else None, cint=self._gap(c, g[-1], t) if g else None,
                         cgain=cgrid[c] - len(g) - 1 if c in cgrid else None)
                g.append(c)
            cars.append(d)
        return dict(flag=self.yellow(t), drv=self.drv(focus, t) if focus is not None else None,
                    t=round(t, 2), race=round(t - self.green, 2), focus=focus, cars=cars,
                    radar=radar.near(self.race, self.track_t, now, focus, t, {c['id']: c['pit'] for c in cars}.get) if focus is not None else None,
                    lap=cars[0]['lap'] if cars else None)
