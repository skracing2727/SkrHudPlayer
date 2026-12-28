"""Everyone's best lap of a session, side by side (user 2026-12-17: "take best laps of anyone person
from the quali session, and overlap the runs ... to show all doing the lap at the same time";
shown on Studio's own map only).

RAW DATA USED
  * the lap: the car's crossings of the finish line in the replay and the lap time rF2 wrote with
    each (directing.Race.laps); best = the shortest lap time. It starts at (crossing - lap time).
  * the car's place: its positions in the replay (raw['track']: time, x, z), as they are.
  * the place along the lap: the nearest point of the track map (the AI path), as raceread.lap_dist.
  * the gap: when the fastest lap's car was at the same place along the lap.
"""
import numpy as np


class Lap:
    def __init__(self, car, name, time, start, t, x, y, d):
        self.car, self.name, self.time, self.start = car, name, time, start
        self.t, self.x, self.y, self.d = t, x, y, d          # t from 0 = the line; map x, y; distance along the lap

    def at(self, s):
        """(x, y, distance) at s seconds into the lap; the end of the lap once it is over."""
        s = min(max(s, 0.0), self.time)
        return (float(np.interp(s, self.t, self.x)), float(np.interp(s, self.t, self.y)), float(np.interp(s, self.t, self.d)))


def _along(pts, dist, x, y, length):
    """Distance along the lap of each (x, y): the nearest map point."""
    out = np.empty(len(x))
    for a in range(0, len(x), 2000):
        dx = x[a:a + 2000, None] - pts[None, :, 0]
        dy = y[a:a + 2000, None] - pts[None, :, 1]
        out[a:a + 2000] = dist[np.argmin(dx * dx + dy * dy, axis=1)]
    return out


def best_laps(race, r):
    """[Lap] of every car with a timed lap, fastest first. r: directing.Race of this replay."""
    m = race.get('tmap') or {}
    pts, dist, length = np.array(m.get('points') or [], float), np.array(m.get('dist') or [], float), float(m.get('length') or 0)
    out = []
    for c in r.cars:
        timed = [(t, lt) for t, lt in r.laps(c) if lt]
        tr = race['raw']['track'].get(c)
        if not timed or tr is None or not len(pts):
            continue
        end, lap = min(timed, key=lambda x: x[1])
        start = end - lap
        T = tr.col(0)
        i, j = max(0, int(np.searchsorted(T, start)) - 1), int(np.searchsorted(T, end)) + 1
        t, x, y = T[i:j] - start, tr.col(1)[i:j], -tr.col(2)[i:j]          # map points are (x, -z)
        if len(t) < 10:
            continue
        d = _along(pts, dist, x, y, length)
        d = np.where((t < lap / 4) & (d > length / 2), d - length, d)        # just before the line: the lap before
        d = np.where((t > lap * 3 / 4) & (d < length / 2), d + length, d)    # just after it: the lap after
        out.append(Lap(c, r.name(c, end), lap, start, t, x, y, np.maximum.accumulate(d)))
    return sorted(out, key=lambda l: l.time)


def gap(ref, lap, s):
    """Seconds behind ref at the same place along the lap, s seconds into the lap."""
    if s >= lap.time:                                   # over the line: the lap times themselves
        return lap.time - ref.time
    _, _, d = lap.at(s)
    return min(s, lap.time) - float(np.interp(d, ref.d, ref.t))
