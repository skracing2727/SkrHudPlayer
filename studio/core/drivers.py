"""Who drove each car, and when. A car keeps its slot through driver changes;
the replay's header has one entry per stint: the slot, the driver's name, and
the replay time it begins and ends. Spa 24 h part 1, 13 Dec 2026: all 160
changes lie in a pit stop of that car, within 13 s before and 1.2 s after it
drives off, and each begins when the one before ends."""
import struct


def header_text(b):
    """Bytes of the replay's header as text: UTF-8 when they are that, else Windows' western alphabet.
    The one rule for every name read from the header, so that a driver has the same name everywhere
    (EchoPark 16 Dec 2026: the header has Flavio with an accent as UTF-8; read as the western alphabet
    it came out as two wrong letters)."""
    try:
        return b.decode('utf-8')
    except UnicodeDecodeError:
        return b.decode('latin-1')


def stints(d):
    """{slot: [(from, name)]} from the first bytes of the unpacked replay. {} if it cannot be read."""
    out = {}
    try:
        o = d.index(b'\n') + 1 + 4 + 4                       # banner, 'IRSR', version

        def text(n):
            nonlocal o
            ln = int.from_bytes(d[o:o + n], 'little')
            v = d[o + n:o + n + ln]
            if len(v) != ln:
                raise ValueError
            o += n + ln
            return header_text(v)
        for n in (4, 4, 4, 4, 4, 2, 2, 2, 2):                # mod, ?, rules, scene, AI line, track: folder, version, id, path
            text(n)
        o += 69
        cars = struct.unpack_from('<i', d, o)[0]
        o += 4
        if not 0 <= cars < 20000:
            return {}
        for _ in range(cars):
            slot = d[o]
            o += 1
            name = text(1).strip()
            for n in (1, 2, 2, 2):
                text(n)
            enter = struct.unpack_from('<f', d, o + 32 + 48)[0]
            o += 32 + 56
            out.setdefault(slot, []).append((round(max(0.0, enter), 2), name))
    except (ValueError, IndexError, struct.error):
        return {}
    for c, rows in out.items():
        rows.sort(key=lambda x: x[0])
        out[c] = [x for i, x in enumerate(rows) if not i or x[1] != rows[i - 1][1]]
    return out


def rows(race, car):
    """[(from, name)] in this recording: the one who drives as it begins, and who comes after."""
    r = race['roster'].get(car) or {}
    if not r.get('stints'):
        return [(0.0, r.get('driver', 'slot %s' % car).strip())]
    first = race['raw']['order'][0][0] if race['raw']['order'] else 0.0
    now = [x for x in r['stints'] if x[0] <= race['length']]
    k = max([i for i, x in enumerate(now) if x[0] <= first + 1] or [0])
    return now[k:] or r['stints'][:1]


def at(race, car, t):
    """The name of the driver in the car at t."""
    x = rows(race, car)
    return next((n for a, n in reversed(x) if a <= t), x[0][1])


def names(race, car):
    """Everyone who drives the car in this recording, in the order they first do."""
    return list(dict.fromkeys(n for _, n in rows(race, car)))


def label(race, car):
    return ' / '.join(names(race, car))


def find(race, name, t=None):
    """The car this driver is in (at t, when more than one car has a driver of that name), or None."""
    name = (name or '').strip()
    hit = [c for c in race['roster'] if name and name in names(race, c)]
    if len(hit) > 1 and t is not None:
        hit = [c for c in hit if at(race, c, t) == name] or hit
    return hit[0] if hit else None
