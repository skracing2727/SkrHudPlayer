"""What the comment bar of the overlay says, and the jokes.

A plain line is built from the event itself. Jokes come from
overlay/jokes.json (the old player's, in six languages) and from the user's
own jokes.json beside Studio; a joke is only used where the replay proves
everything it says: {driver}, {other}, {place}, and who hit whom only when
the contact record tells."""
import json
import os
import random
import re
import zlib

import drivers

LANGS = [('pt', 'Português'), ('es', 'Español'), ('fr', 'Français'), ('it', 'Italiano'), ('de', 'Deutsch')]
MOMENTS = [('start', 'Race start'), ('pass', 'Pass'), ('passLead', 'Pass for the lead'), ('contact', 'Contact'),
           ('wall', 'Wall'), ('off', 'Off track'), ('wheel', 'Wheel lost'), ('wing', 'Wing lost'), ('pit', 'Pit stop'), ('driver', 'Driver change'), ('fast', 'Fastest lap')]
KEY = {'start': 'start', 'pass': 'pass', 'contact': 'contact', 'wall': 'wall', 'off track': 'off', 'wheel off': 'wheel', 'wing off': 'wing',
       'spin': 'spin', 'slide': 'slide', 'close rejoin': 'rejoin', 'pit swap': 'swap', 'pit stop': 'pit', 'driver change': 'driver', 'fastest lap': 'fast', 'finish': 'finish',
       'side by side': 'side', 'retired': 'retired', 'rejoined': 'rejoined'}
NOBODY = re.compile(r'^(\{driver\} and \{other\}|Contact between)')      # blames neither car


def load(path):
    try:
        with open(path, encoding='utf-8-sig') as f:
            d = json.load(f)
    except (OSError, ValueError):
        return {}
    return {k: [dict(en=x) if isinstance(x, str) else x for x in v if x and (isinstance(x, str) or x.get('en'))]
            for k, v in d.items() if isinstance(v, list) and not k.startswith('_')} if isinstance(d, dict) else {}


def plain(e, corner=''):
    """One line for the viewers, or '' for a kind that has none."""
    if e['kind'] == 'start':
        return 'Lights out, green'
    if e['kind'] not in KEY:
        import eventrules                               # a kind of the event rules file (user 2026-12-18)
        own = eventrules.kinds().get(e['kind']) or {}
        c = own.get('card')
        return '' if not c else (c(e) if callable(c) else e['text'] if c is True else str(c).format(**e))
    if e['kind'] == 'driver change':
        return 'Driver change: ' + e['text']
    if e['kind'] in ('retired', 'rejoined'):
        return e['text']
    t = re.sub(r', sector \d+$', '', re.sub(r'\s*\([^)]*\)', '', e['text'])).strip()
    if e['kind'] == 'contact' and ' hits ' not in t:
        t += ' make contact' if e.get('other') is not None else ' is in a contact'
    if e['kind'] == 'pit stop':
        t = t.split(' stops in the pit box')[0] + ' is in for a pit stop'
    if e['kind'] == 'off track':
        t = re.sub(r', for [\d.]+ s$|, and stays there$', '', t)
    corner = re.sub(r'^\d+\w?\s+', '', corner or '')
    if e['kind'] == 'pass' and e.get('how'):            # round the outside, under braking ... (user 2026-12-18)
        t += ' ' + e['how']
    return t + ((' at ' if e['kind'] == 'pass' and e.get('how') else ', ') + corner if corner else '')


def _fill(text, vals):
    """The joke with its blanks filled, or None if one has no value."""
    try:
        return re.sub(r'\{(\w+)\}', lambda m: str(vals[m[1]]), text)
    except KeyError:
        return None


def build(race, events, marks, own, corner, jokes, verdict=lambda e: None, key=None):
    """[dict(t, kind, car, other, say, own, alt, joke, roll, pick)] in time order.
    events: all; marks: those the overlay may show (the same rule as the
    timeline); own: {event key: dict(text, alt)} typed by the user.
    wait = one that is not confirmed yet."""
    name = lambda c, t: drivers.at(race, c, t) if c in race['roster'] else ''
    rnd = random.Random(zlib.crc32(os.path.basename(race['path']).encode()))
    seed, turn, bags = rnd.random(), {}, {}
    for k, v in jokes.items():
        bags[k] = v[:]
        rnd.shuffle(bags[k])
    ok = {(m['t'], m['kind'], m['car'], m['other']) for m in marks}
    rows = []
    for e in events:
        if e.get('copy'):
            continue
        mine = own.get(key(e)) if key else None
        good = (round(e['t'], 2), e['kind'], e['car'], e.get('other')) in ok or e['kind'] == 'start' and verdict(e) != 'wrong'
        wait = not good and verdict(e) != 'wrong'      # not confirmed: only while its own clip plays
        say = plain(e, corner(e)) if good or wait else ''
        if say or mine:
            rows.append((dict(e, wait=wait), say, mine))
    for m in marks:
        if m['kind'] == 'fastest lap':
            s = m['time']
            rows.append((dict(m, text=''), 'Fastest lap: %s, %d:%06.3f' % (name(m['car'], m['t']), s // 60, s % 60), None))
    for m in marks:                                    # once the car is out again: how the stop went
        if m.get('stop') and m['stop'][1]:
            rows.append((dict(m, t=m['stop'][0] + 2, kind='pit stop', text='', told=True), "%s's pit stop: %s" % (name(m['car'], m['t']), m['stop'][2]), None))
    rows.sort(key=lambda r: r[0]['t'])
    out = []
    for n, (e, say, mine) in enumerate(rows):
        k, hit = KEY.get(e['kind']), e.get('hitter')
        a, b = e['car'], e.get('other')
        if hit is not None and hit == b:
            a, b = b, a
        place = re.search(r'for P(\d+)', e['text'])
        vals = {w: v for w, v in (('driver', name(a, e['t'])), ('other', name(b, e['t'])), ('place', place and place[1])) if v}
        if k == 'pass' and vals.get('place') == '1':
            k = 'passLead'
        joke, bag = None, bags.get(k) or ()
        if say and not e.get('told'):
            i = turn.get(k, 0)
            for j in range(len(bag)):                  # the next one that fits: no repeat until all were used
                x = bag[(i + j) % len(bag)]
                if k == 'contact' and hit is None and not NOBODY.match(x['en']):
                    continue
                got = {c: f for c, f in ((c, _fill(t, vals)) for c, t in x.items() if isinstance(t, str) and t) if f}
                if got.get('en'):
                    joke, turn[k] = got, i + j + 1
                    break
        out.append(dict(t=round(e['t'], 2), wait=bool(e.get('wait')), told=bool(e.get('told')), late=bool(e.get('late')), kind=e['kind'], car=e['car'], other=e.get('other'), say=say,
                        own=(mine or {}).get('text', ''), alt=(mine or {}).get('alt', ''), cards=(mine or {}).get('cards') or [], joke=joke,
                        roll=round((seed + n * .6180339887) % 1 * 100, 1), pick=rnd.randrange(1000)))      # evenly spread
    return out
