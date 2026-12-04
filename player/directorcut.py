"""A race, summarised for writing a director's cut of it -- and the cut, once
written, checked and timed.

    python directorcut.py <race.skrrec | replay.Vcr>           the summary
    python directorcut.py <race.skrrec | replay.Vcr> --check   the cut

The cut lives next to the race file as <same name>.cut.json; director.py
says what goes in it and plays it. Its times are the replay's own clock,
session seconds, which is what every time here is.

The summary is what a director would want in front of them before the
broadcast: who is in it, how the order went lap by lap, every battle (two
cars within a second of each other for a while) and how it ended, and
every moment the page's event list has, with the time two cars drew
alongside for each pass. It is for reading -- by Claude, which writes the
cut from it, or by anyone writing one by hand.

From source only: not part of SkrHudPlayer.exe.
"""
import os
import sys

import director
import hudplayer
import skrrec

BATTLE_GAP = 1.0       # within this many seconds of the car ahead...
BATTLE_LEAST = 20.0    # ...for at least this long is a battle
BATTLE_JOIN = 6.0      # apart for less than this and it is still the same one


def load(path):
    """(rec, events) for a recording or a replay."""
    if path.lower().endswith('.vcr'):
        rec = hudplayer.read_replay(path, hudplayer.Progress())
    else:
        rec = skrrec.read(path)
    return rec, hudplayer.race_events(rec['frames'])


def clock(et, t0):
    s = max(0.0, et - t0)
    return '%d:%04.1f' % (s // 60, s % 60)


def event_text(e, name):
    et, kind, a, b, place, lap, v = (list(e) + [None] * 7)[:7]
    A, B = name(a), name(b)
    if kind == 'pass':
        return '%s passes %s for P%s (alongside at %.1f)' % (A, B, place, v or et)
    if kind == 'drop':
        return '%s loses %s places, down to P%s%s' % (
            A, v, place, ', %.1f s lost' % e[7] if len(e) > 7 else '')
    if kind == 'battle':
        return '%s fights %s for P%s (%.0f s)' % (A, B, place, v or 0)
    if kind == 'restart':
        return 'green flag: %s leads the restart' % A
    if kind == 'contact':
        return ('%s and %s touch, side to side' % (A, B) if v == 'side'
                else '%s runs into the back of %s' % (A, B))
    if kind == 'off':
        return '%s goes off track (%.1f m out)' % (A, v or 0)
    if kind == 'slow':
        return '%s loses %.1f s, still P%s' % (A, v, place)
    return {'start': 'race start', 'pit': '%s pits from P%s%s' % (
                A, place, (', stationary %.1f s' % e[7] if len(e) > 7 and e[7] else '')
                + (', %s to %s' % (e[13], e[14]) if len(e) > 14 and e[13] and e[14] and e[13] != e[14] else '')
                + (', P%s a lap later' % e[8] if len(e) > 8 and e[8] else '')),
            'pen': '%s is given a penalty' % A,
            'fast': '%s sets the fastest lap, %s' % (A, '%.3f' % v if v else ''),
            'inv': '%s: lap %s has no time' % (A, lap),
            'dnf': '%s retires' % A, 'finish': '%s takes the chequered flag' % A,
            'fcy': 'full-course yellow'}.get(kind, kind)


def battles(frames, events, green):
    """Every stretch where one car ran within BATTLE_GAP of the car ahead of
    it on the road for BATTLE_LEAST or more, after the start. Pairs, not
    trains: a three-car fight is two battles side by side."""
    live, done = {}, []
    for f in frames:
        et = f['et']
        if et < green:
            continue
        by_place = {c['place']: c for c in f['cars']}
        for c in f['cars']:
            ahead = by_place.get(c['place'] - 1)
            if (not ahead or c['inPits'] or ahead['inPits'] or c['finishStatus']
                    or ahead['finishStatus'] or c.get('lapsBehindNext', 0)
                    or not 0 < c['behindNext'] <= BATTLE_GAP):
                continue
            key = frozenset((c['id'], ahead['id']))
            b = live.get(key)
            if b and et - b['last'] <= BATTLE_JOIN:
                b['last'] = et
                b['closest'] = min(b['closest'], c['behindNext'])
                b['order_end'] = (ahead['id'], c['id'])
            else:
                if b:
                    done.append(b)
                live[key] = {'pair': key, 'start': et, 'last': et,
                             'closest': c['behindNext'], 'place': ahead['place'],
                             'order': (ahead['id'], c['id']),
                             'order_end': (ahead['id'], c['id'])}
    done += live.values()
    out = []
    for b in done:
        if b['last'] - b['start'] < BATTLE_LEAST:
            continue
        b['passes'] = [e for e in events if e[1] == 'pass'
                       and {e[2], e[3]} == set(b['pair'])
                       and b['start'] - 2 <= e[0] <= b['last'] + 3]
        out.append(b)
    return sorted(out, key=lambda b: b['start'])


def summary(path):
    rec, events = load(path)
    frames, h, roster = rec['frames'], rec['header'], rec['roster']
    name = lambda i: '%s(%s)' % (roster[i]['driver'], i) if i in roster else ('car %s' % i if i is not None else '')
    green = next((e[0] for e in events if e[1] == 'start'), frames[0]['et'])
    flag = next((e[0] for e in events if e[1] == 'finish'), frames[-1]['et'])
    length = next((f.get('trackLength') for f in frames if f.get('trackLength')), 0)
    last = frames[-1]
    print('%s -- %s' % (h['track'], h['sessionName']))
    print('track %.0f m; recording %.1f to %.1f; green %.1f; chequered flag %.1f '
          '(%s of racing)' % (length, frames[0]['et'], last['et'], green, flag,
                              clock(flag, green)))
    print('cut file: %s' % director.cut_path(path))
    print()

    # The field: grid to flag.
    best = {}
    for f in frames:
        for c in f['cars']:
            if c.get('bestLap') and c['bestLap'] > 0:
                best[c['id']] = c['bestLap']
    end = {c['id']: c for c in last['cars']}
    print('CARS  slot driver -- car, class: grid -> finish, best lap, stops')
    for i, r in sorted(roster.items(), key=lambda kv: end[kv[0]]['place'] if kv[0] in end else 99):
        c = end.get(i, {})
        out = {2: ' DNF', 3: ' DQ'}.get(c.get('finishStatus'), '')
        print('  %3s %s -- %s, %s: P%s -> P%s%s, %s, %s' % (
            i, r['driver'], r.get('vehicle', ''), r.get('carClass', ''),
            r.get('startPlace', '?'), c.get('place', '?'), out,
            '%.3f' % best[i] if i in best else 'no lap', c.get('pits', 0)))
    print()

    # Lap by lap: the order each time the leader starts a lap, with each
    # car's gap to the one ahead.
    print('LAP CHART  as the leader starts each lap: place slot gap-to-car-ahead '
          '(+1L = a lap down)')
    lead_laps = None
    for f in frames:
        if f['et'] < green - 1:
            continue
        leader = min(f['cars'], key=lambda c: c['place'])
        if leader['laps'] == lead_laps:
            continue
        lead_laps = leader['laps']
        row = []
        for c in sorted(f['cars'], key=lambda c: c['place']):
            gap = ('+%dL' % c['lapsBehindNext'] if c.get('lapsBehindNext')
                   else '%.1f' % c['behindNext']) if c['place'] > 1 else ''
            tag = 'P' if c['inPits'] else ('X' if c['finishStatus'] else '')
            row.append('%d:%s%s%s' % (c['place'], c['id'], tag, ' ' + gap if gap else ''))
        print('  L%-3d %7.1f  %s' % (lead_laps + 1, f['et'], ' | '.join(row)))
    print('  (P = in the pit lane, X = finished or out)')
    print()

    print('BATTLES  within %.1f s of the car ahead for %d s or more'
          % (BATTLE_GAP, BATTLE_LEAST))
    for b in battles(frames, events, green):
        a, c = b['order']
        ea, ec = b['order_end']
        how = ('%s got by' % name(ea) if (ea, ec) != (a, c) else
               'held' if not b['passes'] else 'swapped and back')
        print('  %7.1f-%7.1f (%3.0f s) P%s %s ahead of %s, closest %.2f s; %d pass%s; %s'
              % (b['start'], b['last'], b['last'] - b['start'], b['place'], name(a),
                 name(c), b['closest'], len(b['passes']),
                 '' if len(b['passes']) == 1 else 'es', how))
    print()

    print('EVENTS  time, lap, what')
    for e in events:
        print('  %7.1f  L%-3s %-5s %s' % (e[0], e[5] if e[5] is not None else '-',
                                        e[1], event_text(e, name)))


def check(path):
    rec, _ = load(path)
    frames, roster = rec['frames'], rec['roster']
    drivers = {i: r.get('driver') or '' for i, r in roster.items()}
    cut = director.cut_path(path)
    title, shots = director.read_cut(cut, drivers)
    ets = [f['et'] for f in frames]
    import bisect

    def at(et):
        return frames[min(len(frames) - 1, bisect.bisect_left(ets, et))]

    def who(i):
        return drivers.get(i, i) if i is not None else '(same car)'
    total, problems, prev_end = 0.0, [], None
    print(title or '(no title)')
    for n, s in enumerate(shots, 1):
        dur = (s['end'] - s['start']) * (8 if s['slow'] else 1)
        total += dur
        print('%2d  %7.1f-%7.1f  %5.1f s%s  %s' % (n, s['start'], s['end'], dur,
                                                ' SLOW' if s['slow'] else '',
                                                s['note'] or ''))
        if not frames[0]['et'] <= s['start'] < s['end'] <= frames[-1]['et']:
            problems.append('shot %d runs outside the recording' % n)
        if prev_end is not None and abs(s['start'] - prev_end) < 0.05:
            problems.append('shot %d starts where %d ended: one shot, or a jump '
                            'for nothing' % (n, n - 1))
        prev_end = s['end']
        for t, car, _, cam, note in s['cuts']:
            print('        %7.1f  %-9s %s%s' % (t, cam or '(same)', who(car),
                                               '  -- ' + note if note else ''))
            if car is not None:
                c = next((c for c in at(t)['cars'] if c['id'] == car), None)
                if c is None:
                    problems.append('shot %d: %s is not in the race at %.1f' % (n, who(car), t))
                elif c['inPits'] and cam != 'trackside':
                    problems.append('shot %d: %s is in the pit lane at %.1f' % (n, who(car), t))
                elif c['finishStatus'] in (2, 3):
                    problems.append('shot %d: %s is out of the race at %.1f' % (n, who(car), t))
    print()
    print('%d shots, %d:%02d running time' % (len(shots), total // 60, total % 60))
    for p in problems:
        print('  ! ' + p)


if __name__ == '__main__':
    args = [a for a in sys.argv[1:] if not a.startswith('--')]
    if len(args) != 1 or not os.path.exists(args[0]):
        raise SystemExit(__doc__)
    try:
        (check if '--check' in sys.argv else summary)(args[0])
    except director.CutError as e:
        raise SystemExit(str(e))
