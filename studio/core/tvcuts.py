"""When rF2's trackside cameras cut from one to the next, and clips that keep
clear of those cuts.

Raw data: the track's own camera file (.cam, in the same archive as its AI
path). Every TrackingCam has the groups it belongs to (Groups, one bit per
group) and one or more ActivationLocations. rF2 shows the camera whose
activation location is nearest to the car on screen. Found and checked 13 Dec
2026 on the camera positions the recorder plugin saw while replays were
watched: 6 passes at PannoniaRing and Silverstone, 55 of 56 cuts at the right
moment, most within 0.3 s, the worst 0.5 s off. ActivationRadius plays no part
in it. A replay's x and z have the opposite sign of the file's (those of the
AI path in the same archive have not).

Why: a clip that starts just before such a cut, or ends just after one, looks
like a mistake (the user's rule, 13 Dec 2026). rF2 does not tell which trackside
camera it shows, only that it is one, so the cuts must be worked out.

In: the race (raceread), with race['raw']['track'][car] = the car's positions,
columns ET (s), x, z (m). Out: moments in ET, s. `cid` is a car's number, `group`
rF2's trackside group 1 to 4, a `shot` is (from ET, car, name of the view).
A race whose track has no usable camera file gets no cuts, and its clips stay as
they were. Results are kept in the race itself: _tvcams, _tvcuts."""
import os
import re

import numpy as np

import findrf2
import trackaiw

STEP = .2            # s between the moments looked at; a change is then placed between two of them
SPARE = .5           # s: how far off a worked-out cut can be
BACK, ON = 6.0, 6.0  # s a clip may become longer at its start and at its end
# one camera of the file: "TrackingCam=<name>", then its lines between { and } (a brace alone at the start of a line ends it)
_CAM = re.compile(r'(?ims)^\s*TrackingCam\s*=\s*(\S+)\s*\{(.*?)^\s*\}')


def parse(text):
    """[(name, groups, [(x, z) of each activation location])] of a .cam file's text.
    groups: a number, bit 0 = group 1 ... bit 3 = group 4. x, z: as in the file, m. A camera without
    Groups or without an ActivationLocation is left out (Brno, Zolder 2016 and Mondello have only
    cameras without a group: what rF2 does with those was not found out)."""
    out = []
    for m in _CAM.finditer(text):
        at = []
        for s in re.findall(r'(?im)^\s*ActivationLocation\s*=\s*\(([^)]*)\)', m[2]):
            try:
                p = tuple(float(v) for v in s.split(','))
            except ValueError:
                continue                   # an odd line: this location is left out, the file is still used
            if len(p) >= 3:
                at.append(p)
        g = re.search(r'(?im)^\s*Groups\s*=\s*\(?\s*(\d+)', m[2])
        if at and g:
            out.append((m[1], int(g[1]), [(p[0], p[2]) for p in at]))
    return out


def _read(race):
    """(cameras, note) of the race's track. cameras: as parse(), [] if none; note: where they come
    from, or why there are none, for the Log."""
    root = findrf2.find(race['path'], deep=False)
    if not root:
        return [], 'rF2 was not found'
    base = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    import sys
    if getattr(sys, 'frozen', False):
        base = os.path.dirname(sys.executable)
    layouts = trackaiw.find(race['track'], trackaiw.build_index(os.path.join(root, 'Installed', 'Locations'), os.path.join(base, 'work', 'aiwcache')))
    # more than one version of the track installed: the one the replay names (as the map), then the newest
    def date(l):
        try:
            return -os.path.getmtime(l['mas'])
        except OSError:
            return 0.0
    bad = ''
    for l in trackaiw.prefer(sorted(layouts, key=date), race.get('track_dir')):
        try:
            with open(l['mas'], 'rb') as f:
                # an archive can hold several layouts: the .cam with the name of the layout's .aiw, or the only one
                cams = [m for m in trackaiw.read_table(f) or [] if m[0].lower().endswith('.cam')]
                same = [m for m in cams if trackaiw._stem(m[0]) == trackaiw._stem(l['aiw'][0])] or (cams if len(cams) == 1 else [])
                body = trackaiw.read_entry(f, *same[0][1:]) if same else None
            got = parse(body.decode('latin-1')) if body else []
        except Exception as e:             # this version cannot be read: the next one
            bad = bad or '%s cannot be read: %s' % (os.path.basename(l['mas']), e)
            continue
        if got:
            return got, '%d trackside cameras from %s in %s' % (len(got), same[0][0], os.path.basename(l['mas']))
    return [], 'no camera file found for this track' + ('; ' + bad if bad else '')


def cameras(race):
    """The track's trackside cameras (see parse), read once per race. Never raises."""
    if '_tvcams' not in race:
        try:
            race['_tvcams'] = _read(race)
        except Exception as e:             # a clip plays without this too
            race['_tvcams'] = [], 'the camera file cannot be read: %s' % e
    return race['_tvcams'][0]


def note(race):
    """Where the cameras came from, or why there are none, in words."""
    cameras(race)
    return race['_tvcams'][1]


def whole(race, cid, group):
    """Every moment of the race at which the trackside camera changes while it
    follows this car (sorted array). Worked out once per car."""
    kept = race.setdefault('_tvcuts', {})
    if (cid, group) in kept:
        return kept[cid, group]
    out, tr = [], race['raw']['track'].get(cid)
    # all activation locations of the group's cameras: (camera, x, z)
    at = [(n, x, z) for n, (_, g, locs) in enumerate(cameras(race)) if g >> (group - 1) & 1 for x, z in locs]
    if at and tr is not None and len(tr) > 1:
        T, X, Z = (np.asarray(tr.col(k), float) for k in (0, 1, 2))
        n, cx, cz = (np.array(c, float) for c in zip(*at))
        for lo in np.arange(T[0], T[-1], 2000.0):               # in pieces: a 24 hour race stays small in memory
            t = np.arange(lo, min(lo + 2000.0, T[-1]) + STEP, STEP)
            x, z = np.interp(t, T, X), np.interp(t, T, Z)
            # squared distance of the car to each location, one row per moment. A plus, because the signs are opposite
            d = (x[:, None] + cx) ** 2 + (z[:, None] + cz) ** 2
            w = d.argmin(1)                                     # the nearest location at each moment
            # only another camera is a cut: from one location to another of the same camera is none
            for k in np.flatnonzero(n[w[1:]] != n[w[:-1]]):
                # between the two moments: where both locations are equally far
                p, q = d[k, w[k + 1]] - d[k, w[k]], d[k + 1, w[k]] - d[k + 1, w[k + 1]]
                out.append(t[k] + STEP * (p / (p + q) if p + q > 0 else .5))
    kept[cid, group] = np.unique(np.round(out, 2))
    return kept[cid, group]


def mark(race, group=1, progress=None):
    """Work out the whole race for every car now, not at the first clip. Run while a replay is
    opened, for group 1; another group is worked out at its first use. progress(0 to 1)."""
    for n, cid in enumerate(race['roster']):
        if progress:
            progress(n / len(race['roster']))
        whole(race, cid, group)


def cuts(race, cid, group, a, b):
    """The changes of camera from a to b."""
    w = whole(race, cid, group)
    return w[w.searchsorted(a):w.searchsorted(b, 'right')].tolist()


def _group(shot):
    """The trackside group a shot films with, or None for a camera on a car."""
    _, car, view = shot
    return int(view[9:]) if car is not None and view.startswith('trackside') else None


def clear(race, a, b, shots, keep, lo, hi, least, ok=lambda a, b: True, own=(False, False)):
    """The clip a to b, moved as little as possible so that it does not start
    less than `keep` s before a trackside cut, nor end less than that after one.
    lo, hi: what has to be in it. own: that end was set by hand and stays.
    An end that cannot be made clear stays where it was.
    keep: the style setting "clear of tv cuts", 0 = off. shots: the clip's views; the start is
    judged by the first and the end by the last, and a view on a car has no cuts.
    least: s the clip must last. ok(a, b): the caller's own check of a new clip."""
    if not keep or not shots:
        return a, b
    end = race.get('length') or b + ON
    g = _group(shots[0])
    if g and not own[0]:
        # bad: a cut within `keep` s after the start, or so little before it (SPARE) that it may really come after it
        c = cuts(race, shots[0][1], g, a - BACK - 1, a + keep + BACK + 1)
        bad = lambda s: any(s - SPARE < x < s + keep for x in c)
        if bad(a):
            # every 0.1 s, nearest to a first: up to BACK s earlier, or later as far as lo allows
            tries = sorted((s for s in (a + k * .1 for k in range(int(-BACK * 10), int(keep * 10) + 11)) if 0 <= s <= max(a, lo)), key=lambda s: abs(s - a))
            a = next((s for s in tries if not bad(s) and b - s >= least and ok(s, b)), a)
    g = _group(shots[-1])
    if g and not own[1]:
        c = cuts(race, shots[-1][1], g, b - keep - ON - 1, b + ON + 1)
        bad = lambda s: any(s - keep < x < s + SPARE for x in c)
        if bad(b):
            tries = sorted((s for s in (b + k * .1 for k in range(int(-keep * 10) - 10, int(ON * 10) + 1)) if min(b, hi) <= s <= end), key=lambda s: abs(s - b))
            b = next((s for s in tries if not bad(s) and s - a >= least and ok(a, s)), b)
    return a, b


def inside(race, shots, marks, b, keep, least, when, lead, tail, fixed=()):
    """The views of a clip that ends at b, with the moments it goes to or
    leaves a trackside camera kept clear of the changes of camera too. A view
    that comes with the next event (marks) takes its comment along and stays
    clear of both events' moments. A trackside view beside one on a car only
    becomes longer: it is there because of what has to be seen. Every view
    keeps `least` seconds. What cannot be made clear stays where it was.
    fixed: the start times of views set by hand (an event's own list of
    cameras): those stay as written.
    marks: [(from ET, event)], the event each part of the clip is about. when(event): its moment, ET;
    lead, tail: s it must be on screen before and after that. Returns (shots, marks) with new times."""
    shots, marks = [tuple(x) for x in shots], list(marks)
    if not keep:
        return shots, marks
    for i in range(1, len(shots)):
        s, old, new = shots[i][0], _group(shots[i - 1]), _group(shots[i])
        if not (old or new) or s in fixed:
            continue
        # s: the change of view from `old` to `new`. into: cuts of the camera that comes, out: of the one that goes
        into = cuts(race, shots[i][1], new, s - ON - 1, s + ON + keep + 1) if new else []
        out = cuts(race, shots[i - 1][1], old, s - ON - keep - 1, s + ON + 1) if old else []
        bad = lambda t: any(t - SPARE < x < t + keep for x in into) or any(t - keep < x < t + SPARE for x in out)
        if not bad(s):
            continue
        # how far the change may move: `least` for the views on both sides, then the two events' moments
        lo = max(s - ON, shots[i - 1][0] + least)
        hi = min(s + ON, (shots[i + 1][0] if i + 1 < len(shots) else b) - least)
        m = next((j for j in range(1, len(marks)) if abs(marks[j][0] - s) < .02), None)
        if m is not None:
            lo, hi = max(lo, when(marks[m - 1][1]) + tail), min(hi, when(marks[m][1]) - lead)
        elif new and not old:
            hi = min(hi, s)
        elif old and not new:
            lo = max(lo, s)
        t = next((t for t in sorted((s + k * .1 for k in range(int(-ON * 10), int(ON * 10) + 1)), key=lambda t: abs(t - s)) if lo <= t <= hi and not bad(t)), None)
        if t is not None:
            shots[i] = (t,) + shots[i][1:]
            if m is not None:
                marks[m] = (t, marks[m][1])
    return shots, marks
