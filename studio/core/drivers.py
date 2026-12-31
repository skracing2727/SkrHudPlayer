"""Who drove each car, and when; and which car, because in practice a driver can
take another car and keep his slot. A car keeps its slot through driver changes;
the replay's header has one entry per stint: the slot, the driver's name, and
the replay time it begins and ends. Spa 24 h part 1, 13 Dec 2026: all 160
changes lie in a pit stop of that car, within 13 s before and 1.2 s after it
drives off, and each begins when the one before ends.

Always ask at(race, car, t): the name in the roster is only the last driver of
the car. A car number belongs to the team, not to a driver (user, 13 Dec 2026).
In the same way car_at(race, car, t) for the car: class and car file in the roster
are those of the last one. 17 slots of 190 replays had more than one car, all in
practice; every change was made in the garage, with no record of the car for 0.1 to
1.9 s after it (31 Dec 2026).
stints() and cars_in() are called by raceread.read(); the others are asked everywhere.
Times: s on the replay's clock."""
import struct


def header_text(b):
    """Bytes of the replay's header as text: UTF-8 when they are that, else latin-1 (the western
    alphabet without the signs that Windows has at 80 to 9F).
    The one rule for every name read from the header, so that a driver has the same name everywhere
    (EchoPark 16 Dec 2026: the header has an accented letter as UTF-8; read as the western alphabet
    it came out as two wrong letters)."""
    try:
        return b.decode('utf-8')
    except UnicodeDecodeError:
        return b.decode('latin-1')


def _entries(d):
    """[(slot, from, name, class, car file)], one for each entry of the header, from the first bytes of the unpacked replay.
    [] if it cannot be read. rF2 writes a new entry for each driver and for each car a slot gets. The layout is the one of
    vcrformat.parse_header: texts with their length before them, then the entries."""
    out = []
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
        # the session block, always 69 bytes; then how many stints there are
        o += 69
        cars = struct.unpack_from('<i', d, o)[0]
        o += 4
        if not 0 <= cars < 20000:
            return []
        for _ in range(cars):
            # slot, driver, a second name, three texts of the car (its class first); the .VEH file name (32 bytes); then
            # 56 bytes with the times this stint began (at 48) and ended (at 52)
            slot = d[o]
            o += 1
            name = text(1).strip()
            _, cls, _, _ = (text(n) for n in (1, 2, 2, 2))
            enter = struct.unpack_from('<f', d, o + 32 + 48)[0]
            out.append((slot, round(max(0.0, enter), 2), name, cls, header_text(d[o:o + 32].split(b'\0')[0])))
            o += 32 + 56
    except (ValueError, IndexError, struct.error):
        return []
    return sorted(out, key=lambda x: x[1])


def _by_slot(entries, what):
    """{slot: [(from, *what(entry))]}: the same twice in a row is one."""
    out = {}
    for e in entries:
        rows, x = out.setdefault(e[0], []), what(e)
        if not rows or rows[-1][1:] != x:
            rows.append((e[1],) + x)
    return out


def stints(d):
    """{slot: [(from, name)]} from the first bytes of the unpacked replay. {} if it cannot be read."""
    return _by_slot(_entries(d), lambda e: e[2:3])


def cars_in(d):
    """{slot: [(from, class, car file)]}, as stints() does it for the drivers."""
    return _by_slot(_entries(d), lambda e: e[3:])


def _here(race, x):
    """Of rows (from, ...) those that count in this recording: the one that is on as it begins, and what comes after.
    The header can list some from before the recording begins (a part of a long race) and after it ends. Never none."""
    # the recording begins at its first record of the running order; 1 s of room
    first = race['raw']['order'][0][0] if race['raw']['order'] else 0.0
    now = [r for r in x if r[0] <= race['length']]
    return now[max([i for i, r in enumerate(now) if r[0] <= first + 1] or [0]):] or x[:1]


def rows(race, car):
    """[(from, name)] in this recording: the one who drives as it begins, and who comes after. Always
    at least one row; a car without stints has one from 0.0 with the roster's name."""
    r = race['roster'].get(car) or {}
    if not r.get('stints'):
        return [(0.0, r.get('driver', 'slot %s' % car).strip())]
    return _here(race, r['stints'])


def cars(race, car):
    """[(from, class, car file)] in this recording: more than one row when the driver took another car. As rows()."""
    r = race['roster'].get(car) or {}
    return _here(race, r['cars']) if r.get('cars') else [(0.0, r.get('carClass', ''), r.get('vehicle', ''))]


def car_at(race, car, t=None):
    """(class, car file) of the car that is in this slot at t; before the first one that one. t None: the last."""
    x = cars(race, car)
    return x[-1][1:] if t is None else next((r[1:] for r in reversed(x) if r[0] <= t), x[0][1:])


def at(race, car, t):
    """The name of the driver in the car at t; before the first stint its driver."""
    x = rows(race, car)
    return next((n for a, n in reversed(x) if a <= t), x[0][1])


def names(race, car):
    """Everyone who drives the car in this recording, in the order they first do."""
    return list(dict.fromkeys(n for _, n in rows(race, car)))


def label(race, car):
    """All its drivers in one text: 'A / B'."""
    return ' / '.join(names(race, car))


def find(race, name, t=None):
    """The car this driver is in, or None. More than one car can have a driver of that name: one who left and came back
    gets another slot, and the one he left keeps his name to the end. t says which: of the cars that have him at t the one
    he got into last. (rF2 only says the name of the driver on camera.)"""
    name = (name or '').strip()
    hit = [c for c in race['roster'] if name and name in names(race, c)]
    if len(hit) > 1 and t is not None:
        hit = [c for c in hit if at(race, c, t) == name] or hit
        return max(hit, key=lambda c: max((a for a, n in rows(race, c) if n == name and a <= t), default=-1.0))       # none yet: the first
    return hit[0] if hit else None
