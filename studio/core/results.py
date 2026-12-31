"""rF2's own results file (UserData\\Log\\Results\\*.xml), written on this PC at
the end of each session. It has what the replay has not: the class names (DPi,
GTE) and the car numbers.
Also the names of the tyre types.

The right file is the one whose lap times of day (et) are the replay's own line
crossings, driver by driver, not the one with the nearest date or name. Not
used from it: its pit stop count, which misses stops.

find() is called by racecache.load() in the loading thread, each time a race
is opened (not kept in the cache: the file can come later). Out: race['results']
and race['results_file']."""
import os
import re
import drivers
from html import unescape

NEED = 5             # laps that must agree, to 0.01 s


def _tag(s, name):
    """The text of the first <name>...</name> in s, or ''."""
    m = re.search('<%s>([^<]*)</%s>' % (name, name), s)
    return unescape(m[1]).strip() if m else ''


def _drivers(s):
    """{driver: dict(veh, group, num, ets, tyres)} from the whole text of a results file. ets: the time (s, the replay's
    clock) at which each lap ended; tyres: {index in the car's list: name}. Two drivers with the same name: only the
    later one in the file is kept."""
    out = {}
    for b in re.findall(r'<Driver>(.*?)</Driver>', s, re.S):
        num = re.search(r'#\s*(\d+)', _tag(b, 'VehName'))
        d = dict(veh=_tag(b, 'VehFile').lower(), group=_tag(b, 'CarClass'), num=num[1] if num else '',
                 ets=[float(x) for x in re.findall(r'<Lap [^>]*?\bet="([\d.]+)"', b)])
        d['tyres'] = {int(i): unescape(n).strip() for i, n in re.findall(r'compound="(\d+),([^"]*)"', b)}
        out[_tag(b, 'Name')] = d
    return out


def find(race):
    """{slot: dict(group, num, ..)} and the file's path, or ({}, None). A car the file does not have is not in it,
    but see _one_class. The folder is UserData\\Log\\Results next to the replay's own Replays folder."""
    folder = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(race['path']))), 'Log', 'Results')
    try:
        date = os.path.getmtime(race['path'])
        files = sorted((abs(e.stat().st_mtime - date), e.path) for e in os.scandir(folder) if e.name.lower().endswith('.xml'))
    except OSError:
        return {}, None
    mine = {}
    for c, r in race['roster'].items():            # every car, also one that never crossed the line
        rows = race['raw']['cross'].get(c, [])
        who = drivers.names(race, c) + [r.get('driver', '')]      # a shared car: the file names whoever drove it last
        mine[c] = who, r.get('vehicle', '').lower(), {round(x[0], 2) for x in rows if x[2] == 0}
    # the 60 files nearest in date, nearest first (why 60: reason not found); the track's name is near the top of a file
    for _, p in files[:60]:
        try:
            with open(p, encoding='utf-8', errors='replace') as f:
                s = f.read(6000)
                if _tag(s, 'TrackEvent') != race['track'] and _tag(s, 'TrackCourse') != race['track']:
                    continue
                s += f.read()
        except OSError:
            continue
        d, out, same = _drivers(s), {}, 0
        # same: laps that end at the same time as in the replay, all cars together. Also the car's file must be the same
        for c, (who, veh, ets) in mine.items():
            x = next((d[n] for n in who if n in d and d[n]['veh'] == veh), None)
            if x:
                out[c] = x
                same += sum(any(round(e + k, 2) in ets for k in (-.01, 0, .01)) for e in x['ets'])
        if same >= NEED:
            return _one_class(race, d, out), p
    return {}, None


def _one_class(race, d, out):
    """A car the file does not name (a driver who left, or a car the file lists as 'Unknown') gets the
    class when the file has one class only: then the race had one class (user 2026-12-20, Le Mans:
    "there is only one class in the race"). Marked only_class, so it shows it was not read for that car."""
    real = {x['group'] for x in d.values()} - {'', 'Unknown'}
    if len(real) != 1:
        return out
    g = real.pop()
    for c, r in race['roster'].items():
        if r.get('safetyCar'):
            continue
        if c not in out:
            out[c] = dict(veh=r.get('vehicle', '').lower(), group=g, num='', ets=[], tyres={}, only_class=True)
        elif out[c]['group'] in ('', 'Unknown'):       # named in the file, but without a class
            out[c] = dict(out[c], group=g, only_class=True)
    return out
