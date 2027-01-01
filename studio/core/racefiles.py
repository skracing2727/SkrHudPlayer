"""Whose files are these? What the user makes for a race is kept under the name of its replay: checks/<replay>.picks.json and
so on, and the folder scripts/<replay>. rF2 uses a name again after a replay was deleted, and two replays in two folders can
have one name. So beside these files lies a mark, checks/<replay>.race.json, that says which race they are of.

settle(race) is called each time a race is opened, before any of its files is read:
  no mark              the files are from before 31 December 2026, or there are none: they are of this race from now on
  the same race        nothing is written, unless the replay goes on longer now (it was opened before the race was over)
  another race         its files get the name "<replay> (other race)" in the same folders, and this one starts with nothing,
                       or with its own files when they had been put aside like that before
  that cannot be done  (a file is held by another program, a folder cannot be read): nothing is moved, and this race is kept
                       under the other name

HOW A RACE IS KNOWN. By the moments at which its cars crossed the line and the sector lines (raw['cross']): rF2 writes them as they
are, and compress, copy, rename and split leave them alone. Measured on 190 real replays, 31 December 2026: of two replays of one
session all crossings in the time they share are the same, of two sessions 2 % at most. The header is not enough: an aborted race
and the next one have the same cars, all there from 0.0 s on. The file's size and date are not used: compress changes the one, a copy
can change the other. A quarter of the replays has no crossing at all (a few minutes of practice): see the end of same()."""
import os
import re
import time

import filming
import findrf2

CHECKS, SCRIPTS = os.path.join(findrf2.DATA, 'checks'), os.path.join(findrf2.DATA, 'scripts')
ENDS = ('.json', '.copies.json', '.loops.json', '.comments.json', '.hidden.json', '.seen.json', '.picks.json', '.picks.before.json', '.hotlaps.json')
MARK = '.race.json'
VERSION = 1              # raise it when the crossings are read in another way: older marks then count as none. Else every race would look like another one
KEEP = 60                # crossings in a mark, spread over the whole race: a piece of a split replay must have some of them
EDGE = 1.0               # s at both ends of a replay in which a crossing may be missing: it is written some moments after it happened
store = None             # the window puts app/savefile.py here: core does not import app
NAMES = {}               # {path of a replay: the name its files have}, only for one that could not get its own name


def name(path):
    """The name of the race's files, without folder and ending: the replay's own, but for the last case above."""
    return NAMES.get(path) or os.path.splitext(os.path.basename(path))[0]


def folder(n):
    """The folder with the scripts of the race whose files are called n."""
    return os.path.join(SCRIPTS, filming.good_name(n) or 'race')


def crossings(race):
    return sorted((round(r[0], 3), c, r[2]) for c, rows in race['raw']['cross'].items() for r in rows)


def mark(race, cross):
    """What the mark holds. cars: slot, when its first driver came, his name."""
    first = {c: min(x.get('stints') or [(0.0, x.get('driver') or '')]) for c, x in race['roster'].items()}
    return dict(v=VERSION, begin=round(race.get('begin') or 0.0, 3), length=round(race['length'], 3), cars=[[c, round(t, 2), d] for c, (t, d) in sorted(first.items())],
                cross=[list(x) for x in cross[::max(1, -(-len(cross) // KEEP))]])


def same(old, now, cross):
    """Is the race of the mark `old` the one that is open? None: that cannot be told. now, cross: the mark and all crossings of the open one."""
    shared = lambda t, m: m['begin'] + EDGE < t < m['length'] - EDGE
    want, have = [tuple(x) for x in old['cross'] if shared(x[0], now)], set(cross)
    if want:
        return 2 * sum(x in have for x in want) >= len(want)
    if not old['cross'] and any(shared(x[0], old) for x in cross):
        return False
    # Nobody crossed a line in the time they share. The same race can have become longer, not shorter
    if old['cars'] == now['cars'] and abs(old['begin'] - now['begin']) < .01 and abs(old['length'] - now['length']) < .01:
        return True
    return None if all(c in now['cars'] for c in old['cars']) and now['length'] > old['length'] - EDGE else False


def _mark_of(n):
    return os.path.join(CHECKS, n + MARK)


def _read(n, now, cross):
    """(the mark of the files called n or None, same() of it). An OSError when it is there and cannot be read just now."""
    try:
        old = store.load(_mark_of(n))
        return (old, same(old, now, cross)) if old['v'] == VERSION else (None, None)
    except (FileNotFoundError, ValueError, TypeError, KeyError, IndexError):         # not there, damaged, or not ours
        return None, None


def _files(n):
    """What is saved under this name: files in checks, with their damaged copies, and the folder with scripts. Without the mark.
    A folder that Windows does not let us read counts too: there is something, and _held() is true for it."""
    it = re.compile(re.escape(n) + '(%s)' % '|'.join(map(re.escape, ENDS)) + r'(\.corrupt( \d+)?)?', re.I)
    d = folder(n)
    try:
        scripts = os.path.isdir(d) and os.listdir(d)
    except OSError:
        scripts = True
    return [os.path.join(CHECKS, f) for f in os.listdir(CHECKS) if it.fullmatch(f)] + ([d] if scripts else [])


def _held(n):
    """Is one of them in use by another program, or does savefile still have something to do with it?"""
    full = lambda p: os.path.normcase(os.path.abspath(p))
    waits = [full(p) for x in (store.LATER, store.UNREAD, store.BACK) for p in x]
    if any(p.startswith((full(os.path.join(CHECKS, n)) + '.', full(folder(n)) + os.sep)) for p in waits):
        return True
    try:
        for p in _files(n):
            for f in [os.path.join(p, f) for f in os.listdir(p)] if os.path.isdir(p) else [p]:
                if os.path.isfile(f):
                    open(f, 'rb').close()
    except OSError:
        return True
    return False


def _move(n, to):
    """All files called n get the name `to`, which is free, or none does. The mark goes last: if the PC stops half way, what is left
    still has it."""
    done = []
    for w in store.TRIES:
        time.sleep(w)
        try:
            for a in _files(n) + [_mark_of(n)]:  # looked up at each try: some can have gone at the try before
                b = folder(to) if a == folder(n) else os.path.join(CHECKS, to + os.path.basename(a)[len(n):])
                if os.path.isdir(b):
                    os.rmdir(b)                  # only an empty one goes
                os.rename(a, b)                  # an error when b is there: nothing is written over
                done.append((a, b))
        except OSError:
            continue
        for a, _ in done:
            store.forget(a)
        return True
    for w in store.TRIES:                        # all back. A scanner can hold just the file that got a new name
        time.sleep(w)
        for x in done[::-1]:
            try:
                os.rename(x[1], x[0])
                done.remove(x)
            except OSError:
                pass                             # after the last try it stays under the other name: settle() says so
        if not done:
            break
    return False


def _aside(n, k=1):
    """The k-th name for files of another race. 44: with the rest it stays under the 60 letters that a folder of scripts can have."""
    return (filming.good_name(n) or 'race')[:44].strip(' .') + ' (other race%s)' % (' %d' % k if k > 1 else '')


def _free(n):
    """The first name for files of another race that nothing has."""
    k = 1
    while os.path.exists(folder(_aside(n, k))) or os.path.exists(_mark_of(_aside(n, k))) or _files(_aside(n, k)):
        k += 1
    return _aside(n, k)


def _own(n, now, cross):
    """The name under which this race was put aside before, or None."""
    it = re.compile(re.escape(_aside(n)[:-1]) + r'( \d+)?\)' + re.escape(MARK), re.I)
    for f in os.listdir(CHECKS):
        try:
            if it.fullmatch(f) and _read(f[:-len(MARK)], now, cross)[1]:
                return f[:-len(MARK)]
        except OSError:
            pass


def settle(race):
    """The files that go by this replay's name are of this race from here on. Returns (a line for the Log or '', are they others than before)."""
    path = race['path']
    n = os.path.splitext(os.path.basename(path))[0]
    was = NAMES.pop(path, n)
    os.makedirs(CHECKS, exist_ok=True)
    cross = crossings(race)
    now = mark(race, cross)
    try:
        old, fits = _read(n, now, cross)
        own = None if fits else _own(n, now, cross)
    except OSError as e:
        if was != n:
            NAMES[path] = was
        return 'It cannot be seen just now whether the files saved for %s are of this race (%s). They are used as they are.' % (n, store.why(e)), False
    if old and own:                              # also when it cannot be told: its own files lie aside, so these are of another race
        fits = False
    if fits is not False and (old or _files(n)):
        longer = old and now['begin'] < old['begin'] + EDGE and now['length'] > old['length'] + EDGE
        if longer or not old and not _held(n):
            store.write_json(_mark_of(n), now, ensure_ascii=False)
        return '', was != n
    said, left = '', ' Some of them could not get their old name back: they are called "%s" now.'
    if old:                                      # of another race
        some, to = _files(n), _free(n)
        if _held(n) or not (_move(n, to) if some else _gone(_mark_of(n))):
            left = left % to if _files(to) else ''
            NAMES[path] = own or _free(n)        # not `to` when a file of the other race had to stay there: this race's mark must not come beside it
            if not own:
                store.write_json(_mark_of(NAMES[path]), now, ensure_ascii=False)
            return ('Another race was open under the name %s before, and its files cannot be moved just now (another program uses them, or Windows does not let '
                    'Studio read them). They stay as they are.%s What you do in this race is saved as "%s" until it is opened again.' % (n, left, NAMES[path])), True
        if some:
            said = 'Another race was open under the name %s before. Its ticks, clips, comments and scripts are kept as "%s", and this race has its own.' % (n, to)
    if not own:
        store.write_json(_mark_of(n), now, ensure_ascii=False)
        return said, bool(old or was != n)
    some = _files(own)
    if _held(own) or not _move(own, n):
        NAMES[path] = own
        if _files(n):                            # they are of this race: the mark keeps them from the next one that has the name
            store.write_json(_mark_of(n), now, ensure_ascii=False)
            said = (said + ' ' if said else '') + 'What was saved for this race before, as "%s", cannot be moved just now.' % own + left % n
    elif some:
        said = (said + ' ' if said else '') + 'What was saved for this race before, as "%s", is back.' % own
    return said, True


def _gone(p):
    try:
        os.remove(p)
        return True
    except OSError:
        return False
