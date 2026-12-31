"""Corner names from CrewChief, when it is installed on this PC.

CrewChief knows the corners of several hundred tracks (trackLandmarksData.json: names, and where on the lap
each begins and ends). Studio only reads that file where CrewChief put it; nothing of it is copied into Studio.

A track is looked for by the name rF2 gives it: the layout, and the name in the replay's file name, which is the
one CrewChief sees. Its list often has the corners under another version of the same track, so versions that share
a word of the name and are as long (within 2.5 %) are tried too. A list is only taken when its corners lie on the bends
of THIS track (another version can have other bends, or its start line somewhere else). A small difference is taken out.

Used by app/main.py: by itself when a track that never had corners is opened, and by the button "From CrewChief".
Runs in the window's thread. All distances are metres round the lap from the start line, as rF2 counts them.

A corner in CrewChief is a begin and an end; Studio wants one point, the apex. The tightest place between the two is
taken, which is not always the apex a driver would name.

Measured 28 Dec 2026 on 17 tracks (those of the replays on one PC): 14 got corners, 3 are not in CrewChief. Only 4 were
found by their exact rF2 name. One list (Watkins Glen) lay 1300 m off and was refused by the check of the bends."""
import json
import os
import re

import numpy as np

STEP = 5.0                 # m between the points the bends are measured at
LONGER = .025              # another version of the track may differ this much in length
AWAY = 75.0                # m: the corners must fit best within this distance of where the list says; they are moved by it
FIT = .66                  # and then lie on the bent parts: the share of the track that bends less, over all corners (.5 = by chance)
SURE = .70                 # the same, for a list that is moved more than 45 m
# Words that say nothing about which circuit it is: two tracks that share only these are not taken for the same one.
PLAIN = {'grand', 'prix', 'circuit', 'course', 'track', 'race', 'raceway', 'speedway', 'international', 'endurance', 'layout', 'park', 'full', 'road', 'short', 'long',
         'chicane', 'chicanes', 'with', 'without', 'oval', 'national', 'classic', 'modern', 'year', 'decade', 'duplicate', 'original', 'ring', 'motorsport', 'motorsports'}
_kept = {}                 # (path, date) -> the tracks of that file: it is read once in each run of Studio


def files():
    """CrewChief's lists on this PC, the user's own one first."""
    docs = os.path.join(os.path.expanduser('~'), 'Documents')
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r'Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders') as k:
            docs = os.path.expandvars(winreg.QueryValueEx(k, 'Personal')[0])      # Documents may have been moved, to OneDrive for one
    except OSError:
        pass
    out = [os.path.join(docs, 'CrewChiefV4', 'Track_landmarks', 'trackLandmarksData.json'), os.path.join(docs, 'CrewChiefV4', 'trackLandmarksData.json')]
    for v in ('ProgramFiles(x86)', 'ProgramFiles'):
        if os.environ.get(v):
            out.append(os.path.join(os.environ[v], 'Britton IT Ltd', 'CrewChiefV4', 'trackLandmarksData.json'))
    return [p for p in out if os.path.isfile(p)]


def _tracks(path):
    """The entries of a list that have corners, as CrewChief wrote them (dicts)."""
    key = path, os.path.getmtime(path)
    if key not in _kept:
        with open(path, encoding='utf-8-sig', errors='replace') as f:
            text = f.read()
        try:
            d = json.loads(text)
        except ValueError:                       # made by hand: notes and a last comma are allowed there
            d = json.loads(re.sub(r',(\s*[\]}])', r'\1', re.sub(r'(?m)^\s*//.*$', '', text)))
        _kept[key] = [t for t in d.get('trackLandmarksData') or [] if isinstance(t, dict) and t.get('trackLandmarks')]
    return _kept[key]


def _plain(s):
    """Only small letters and digits: 'Le Mans 2022' -> 'lemans2022'."""
    return re.sub(r'[^a-z0-9]', '', (s or '').lower())


def _names(t):
    """Every name a track has in CrewChief: one for each game (rf2TrackNames, acTrackNames ...) and a general one."""
    return [n for k, v in t.items() if 'rackName' in k for n in (v if isinstance(v, list) else [v]) if isinstance(n, str)]


def _words(s):
    """The words of 4 letters and more that name the circuit."""
    s = re.sub(r'([a-z])([A-Z])', r'\1 \2', s or '').lower()            # MountPanorama = mount panorama
    return {w for w in re.findall(r'[a-z]{4,}', s) if w not in PLAIN}


def _shares(words, t):
    """Has one of the track's names one of these words in it?"""
    return any(w in _plain(n) for n in _names(t) for w in words)            # LeMans has mans in it


def _others(path, words):
    """All words of the names of the tracks that share a word with these: what else this circuit is called."""
    try:
        return {w for t in _tracks(path) for n in _names(t) if words & _words(n) for w in _words(n)}
    except (OSError, ValueError, AttributeError):
        return set()


def title(names):
    """['hell_corner', 'turn1'] -> '1 Hell Corner'; ['turn3'] -> 'Turn 3'."""
    num = next((m.group(1) for m in (re.fullmatch(r'turn_?(\d+[a-z]?)', n) for n in names) if m), '')
    own = next((n for n in names if not re.fullmatch(r'turn_?\d+[a-z]?', n) and n != 'no_name'), '')
    own = ' '.join(w[:1].upper() + w[1:] for w in re.sub(r'(?<=[a-z])(\d+)$', r' \1', own).split('_') if w)
    own = re.sub(r'\s+', ' ', own)
    return (num + ' ' + own if num else own) if own else 'Turn ' + num if num else ''


def bends(m):
    """How much the track bends every STEP metres of the lap (1/m, left and right alike), from its AI path.
    m: a map of core/trackaiw.py: points (x, z in m), dist (m round the lap of each point), length."""
    p, d, L = np.asarray(m['points'], float).reshape(-1, 2), np.asarray(m['dist'], float), float(m['length'])
    d, i = np.unique(d, return_index=True)
    p = p[i]
    at = np.arange(0, L, STEP)
    x, y = (np.interp(at, d, p[:, k], period=L) for k in (0, 1))
    n = 3                                        # 15 m to each side: the bend, not the bumps of the path
    # the direction of the next 15 m against that of the last 15 m
    a = np.arctan2(np.roll(y, -n) - y, np.roll(x, -n) - x) - np.arctan2(y - np.roll(y, n), x - np.roll(x, n))
    return np.abs(np.arctan2(np.sin(a), np.cos(a))) / (n * STEP)      # sin and cos: a turn past 180 degrees comes back into -180..180


def _corners(t, L):
    """[(begin, end, name, straight)] in metres of this track (L long). end may be past L: a corner over the start line."""
    # CrewChief's distances are of its own lap length: stretched to this one's
    k = L / t['approximateTrackLength'] if t.get('approximateTrackLength') else 1.0
    out = []
    for l in t['trackLandmarks']:
        try:
            a, b, name = float(l.get('distanceRoundLapStart') or 0) * k, float(l['distanceRoundLapEnd']) * k, title(l.get('landmarkNames') or [])
        except (KeyError, TypeError, ValueError):
            continue
        if name and 0 <= a <= L * 1.01 and 0 < b <= L * 1.01:
            out.append((a, b if b >= a else b + L, name, bool(l.get('isStraight')) or 'straight' in name.lower()))
    return out


def _fit(cor, bend):
    """(how well the corners lie on bends at their best place, how far in m that is from where the list says).
    The whole list is pushed round the lap in steps of STEP, and the best place counts. How well: the mean, over the
    corners, of the share of the track that bends less than there. 1 = all on the tightest parts, .5 = by chance.
    (0, None) with fewer than 3 corners: too few to be sure of anything."""
    rank = bend.argsort().argsort() / max(1, len(bend) - 1)            # 0 = the straightest part, 1 = the tightest
    n, turns = len(bend), [(a, b) for a, b, _, straight in cor if not straight]
    if len(turns) < 3:
        return 0.0, None
    where = np.concatenate([np.arange(int(a / STEP), int(b / STEP) + 1) for a, b in turns])
    w = np.concatenate([np.full(int(b / STEP) + 1 - int(a / STEP), 1 / (int(b / STEP) + 1 - int(a / STEP))) for a, b in turns])      # each corner counts once
    got = np.array([(rank[(where + s) % n] * w).sum() / len(turns) for s in range(n)])
    s = int(got.argmax())                                # more than half a lap on is the same as less than half a lap back
    return float(got[s]), (s if s <= n // 2 else s - n) * STEP


def find(names, m):
    """names: what rF2 calls this track (layout, event). m: its map (trackaiw). dict(corners=[(apex, name)], source, exact, fit, shift),
    or dict(why=...) when there is nothing to take. Raises nothing."""
    try:
        where = files()
        if not where:
            return dict(why='CrewChief was not found on this PC')
        if not m or not len(m.get('points') or ()):
            return dict(why='this track has no map, so CrewChief\'s corners cannot be checked')
        L, bend, keys, words = float(m['length']), bends(m), {_plain(n) for n in names if n}, set().union(*(_words(n) for n in names))
        found, near = [], 0
        # 1. what to look for
        for p in where:                          # its other names: MountPanorama -> 'Bathurst Mount Panorama' -> bathurst
            words = words | _others(p, words)
        # 2. every entry that may be this track, tried on its bends. exact: by the rF2 name; near: how many were tried
        for p in where:
            try:
                tracks = _tracks(p)
            except (OSError, ValueError, AttributeError):
                continue
            for t in tracks:
                # a: CrewChief's lap length. Without one, the end of the last corner must lie near the end of the lap.
                own = t.get('rf2TrackNames') or []
                exact, a = any(_plain(n) in keys for n in own if isinstance(n, str)), t.get('approximateTrackLength')
                end = max(float(l.get('distanceRoundLapEnd') or 0) for l in t['trackLandmarks'])
                if not exact and not ((abs(a - L) <= LONGER * L if a else .85 * L < end < 1.005 * L) and _shares(words, t)):
                    continue
                cor = _corners(t, L)
                fit, shift = _fit(cor, bend)
                near += 1
                if shift is not None and abs(shift) <= AWAY and fit >= (FIT if abs(shift) <= 45 else SURE):
                    label = next((n for n in _names(t) if exact and _plain(n) in keys), '') or re.sub(r'/?\((?:layout|year|decade)\)|/duplicate\w*', '', t.get('genericTrackName') or '').replace('/', ' ').strip()
                    found.append(((exact, sum(not c[2].startswith('Turn ') for c in cor) > 0, round(fit, 3)), cor, label, exact, fit, shift))
        if not found:
            return dict(why='CrewChief has this track, but its corners do not lie on the bends of this version' if near else 'CrewChief has no corners for this track')
        # 3. the best one: the exact name first, then one with real names (not only Turn 1, Turn 2), then the best fit
        _, cor, label, exact, fit, shift = max(found, key=lambda f: f[0])
        out = []
        for a, b, name, straight in cor:
            i = np.arange(int((a + shift) / STEP), int((b + shift) / STEP) + 1)
            # a straight has a name too: its dot goes in the middle. After that nothing tells it from a corner: corners.json has
            # no begin, no end and no mark for it
            at = (a + b) / 2 + shift if straight else i[bend[i % len(bend)].argmax()] * STEP              # the apex: the tightest place between its begin and end
            out.append((float(round(at % L)), name))
        return dict(corners=sorted(out), source=label, exact=exact, fit=fit, shift=shift)
    except Exception as e:                       # another program's file: never a reason for Studio to stop
        return dict(why='CrewChief\'s list could not be read (%s)' % type(e).__name__)
