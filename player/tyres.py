"""Tyres at the pit stops, and each car's sets over the race.

Compounds come from the recording's tyre records, else from the race
server's results file (rF2's <date>R1.xml, picked on the start window),
which also gives the finish and the penalties' reasons. This version
reads no tyre wear or fuel, so whether a stop fitted a fresh set of the
same compound is not known.

stops(...) gives each pit event its tyre fields, and stints(...) each
car's sets: [[first lap, last lap, compound, how it went on]].
"""
import os
import re
import xml.etree.ElementTree as ET

MATCH_SECONDS = 1800   # a server file this close to the race's start


def _read(path):
    """{'start', 'track', 'drivers': {name: {...}}} or None."""
    try:
        root = ET.parse(path).getroot()
    except (ET.ParseError, OSError):
        return None
    rr = root.find('RaceResults')
    race = rr.find('Race') if rr is not None else None
    if race is None:
        return None
    drivers = {}
    for d in race.findall('Driver'):
        laps = []
        for lp in d.findall('Lap'):
            try:
                num = int(lp.get('num'))
            except (TypeError, ValueError):
                continue
            comp = (lp.get('fcompound') or '').split(',')[-1].strip() or None
            laps.append({'lap': num, 'compound': comp, 'pit': lp.get('pit') == '1'})
        drivers[(d.findtext('Name') or '').strip()] = {
            'laps': laps,
            'status': (d.findtext('FinishStatus') or '').strip(),
            'position': d.findtext('Position')}
    # Penalties given, from the race's stream: (et, driver, what, reason)
    pens = []
    st = race.find('Stream')
    for x in (st.findall('Penalty') if st is not None else []):
        m = re.match(r'(.+?) received (.+?) penalty.*?for "(.*?)"', x.text or '')
        if m:
            try:
                pens.append((float(x.get('et')), m.group(1).strip(), m.group(2).strip(), m.group(3).strip()))
            except (TypeError, ValueError):
                pass
    try:
        start = int(race.findtext('DateTime') or 0)
    except ValueError:
        start = 0
    return {'start': start, 'track': (rr.findtext('TrackCourse') or '').strip(),
            'drivers': drivers, 'path': path, 'penalties': pens}


def check_server(path, header, names):
    """(the results file read, None) if it is this race's -- same track,
    started within MATCH_SECONDS, most of the same drivers -- else
    (None, why not). The file is the one picked on the start window."""
    r = _read(path)
    if not r or not r['drivers']:
        return None, 'not an rF2 race results file'
    track = (header.get('track') or '').strip().lower()
    if track and r['track'].lower() != track:
        return None, 'a different track (%s)' % r['track']
    start = header.get('startUnix') or 0
    if start and r['start'] and abs(r['start'] - start) > MATCH_SECONDS:
        return None, 'a different race (started %d min apart)' % (abs(r['start'] - start) // 60)
    common = len(set(r['drivers']) & set(names))
    if common < max(1, len(names) // 2):
        return None, 'only %d of the drivers match' % common
    return r, None


def stops(events):
    """Each pit event gets e[15] fresh, e[16] the old set's state and e[17]
    where that came from: all None, as this version reads no tyre wear."""
    for e in events:
        if e[1] == 'pit':
            e[:] = (e + [None] * 15)[:15] + [None, None, None]


def _frame_cols(frames):
    """vcrdecode's column view of a Frames object (a long replay's frames as
    arrays); None for a recording's list of dicts."""
    f = getattr(frames, 'columns', None)
    return f() if f is not None else None


def _crossings(frames):
    """When each car finished each lap, from the frames: ({car: {lap: et}},
    {car: its last lap count} in the order the cars were first seen)."""
    cross, last = {}, {}
    cols = _frame_cols(frames)
    if cols is not None:
        import numpy as np
        if cols.n:
            laps = cols.col('laps')
            up = laps[1:] > laps[:-1]
            for ci in cols.order[0].tolist():
                cid = cols.ids[ci]
                rows = np.flatnonzero(up[:, ci]) + 1
                if len(rows):
                    cross[cid] = {int(laps[r, ci]): float(cols.et[r]) for r in rows.tolist()}
                last[cid] = int(laps[-1, ci])
        return cross, last
    for f in frames:
        for c in f['cars']:
            n = c['laps']
            if last.get(c['id']) is not None and n > last[c['id']]:
                cross.setdefault(c['id'], {})[n] = f['et']
            last[c['id']] = n
    return cross, last


def stints(events, frames, server, rec):
    """{car id: [[first lap, last lap, compound or None, how it went on]]}."""
    roster = rec.get('roster') or {}
    last = {c['id']: c['laps'] for c in frames[-1]['cars']} if frames else {}
    out = {}
    for cid, laps_done in last.items():
        r = roster.get(cid) or roster.get(str(cid)) or {}
        drv = server['drivers'].get((r.get('driver') or '').strip()) if server else None
        comp_at = {}
        if drv:
            comp_at = {lp['lap']: lp['compound'] for lp in drv['laps']}
        pits = sorted((e for e in events if e[1] == 'pit' and e[2] == cid), key=lambda e: e[0])
        first = 1
        comp = comp_at.get(1) or (pits[0][13] if pits and len(pits[0]) > 13 else None)
        # Each set: [first lap, last lap, compound, how it went on] where
        # how is 'start', 'fresh' (known to be new) or 'change?' (a stop
        # nobody can say about -- taken as a change, shown as unsure).
        sets, how = [], 'start'
        for e in pits:
            lap = e[5] or first
            fresh = e[15] if len(e) > 15 else None
            new_comp = comp_at.get(lap + 1) or (e[14] if len(e) > 14 else None)
            changed = new_comp is not None and comp is not None and new_comp != comp
            if fresh in (False, 'notfull') and not changed:
                # kept (or, from the replay, not a full set): the bar carries on
                continue                    # same set on: the bar carries on
            sets.append([first, lap, comp, how])
            first, comp = lap + 1, new_comp or comp
            how = ('partial' if isinstance(fresh, str) and fresh != 'notfull' else
                   'fresh' if (fresh is True or changed) else 'change?')
        sets.append([first, max(first, laps_done), comp, how])
        out[cid] = sets
    return out


def server_compounds(frames, server, rec):
    """The server file's compounds as tyre records, for a recording that
    has none ([{'id', 'et', 'front', 'rear'}], for the TYR column), each
    at the moment the car finished the lap before."""
    if not server:
        return []
    roster = rec.get('roster') or {}
    name = lambda cid: ((roster.get(cid) or roster.get(str(cid)) or {}).get('driver') or '').strip()
    tyres = []
    cross, last = _crossings(frames)
    for cid in last:
        drv = server['drivers'].get(name(cid))
        if not drv:
            continue
        comp_was = None
        for lp in drv['laps']:
            t = cross.get(cid, {}).get(lp['lap'])
            if t is None:
                continue
            if lp['compound'] and lp['compound'] != comp_was:
                tyres.append({'id': cid, 'et': round(t if comp_was else 0.0, 1),
                              'front': lp['compound'], 'rear': lp['compound']})
                comp_was = lp['compound']
    return sorted(tyres, key=lambda t: t['et'])
