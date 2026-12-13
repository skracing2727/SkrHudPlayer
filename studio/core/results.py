"""rF2's own results file (UserData\\Log\\Results\\*.xml), written on this PC at
the end of each session. It has what the replay has not: the class names (DPi,
GTE) and the car numbers.

The right file is the one whose lap times of day (et) are the replay's own line
crossings, driver by driver, not the one with the nearest date or name. Not
used from it: its pit stop count, which misses stops."""
import os
import re
from html import unescape

NEED = 5             # laps that must agree, to 0.01 s


def _tag(s, name):
    m = re.search('<%s>([^<]*)</%s>' % (name, name), s)
    return unescape(m[1]).strip() if m else ''


def _drivers(s):
    out = {}
    for b in re.findall(r'<Driver>(.*?)</Driver>', s, re.S):
        num = re.search(r'#\s*(\d+)', _tag(b, 'VehName'))
        d = dict(veh=_tag(b, 'VehFile').lower(), group=_tag(b, 'CarClass'), num=num[1] if num else '',
                 ets=[float(x) for x in re.findall(r'<Lap [^>]*?\bet="([\d.]+)"', b)])
        out[_tag(b, 'Name')] = d
    return out


def find(race):
    """{slot: dict(group, num, ..)} and the file's path, or ({}, None)."""
    folder = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(race['path']))), 'Log', 'Results')
    try:
        date = os.path.getmtime(race['path'])
        files = sorted((abs(e.stat().st_mtime - date), e.path) for e in os.scandir(folder) if e.name.lower().endswith('.xml'))
    except OSError:
        return {}, None
    mine = {}
    for c, rows in race['raw']['cross'].items():
        r = race['roster'].get(c, {})
        mine[c] = r.get('driver', ''), r.get('vehicle', '').lower(), {round(x[0], 2) for x in rows if x[2] == 0}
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
        for c, (name, veh, ets) in mine.items():
            x = d.get(name)
            if x and x['veh'] == veh:
                out[c] = x
                same += sum(any(round(e + k, 2) in ets for k in (-.01, 0, .01)) for e in x['ets'])
        if same >= NEED:
            return out, p
    return {}, None
