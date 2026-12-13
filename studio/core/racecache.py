"""A replay is read once; what was read is kept in work\\racecache, so opening
it again takes no reading. Kept per replay path, size and date, and per version
of the code that reads (the files below): any change there reads it again.
Safe to delete at any time."""
import hashlib
import os
import pickle
import sys

import offtrack
import raceread
import results

LIMIT = 4 << 30           # bytes kept in all, the longest unused go first
HERE = os.path.dirname(sys.executable) if getattr(sys, 'frozen', False) else os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DIR = os.path.join(HERE, 'work', 'racecache')


def _code(*names):
    """Changes when the code does. A built exe has no .py files: then the exe's own date."""
    h, here = hashlib.sha1(), os.path.dirname(os.path.abspath(__file__))
    for n in names:
        try:
            with open(os.path.join(here, n), 'rb') as f:
                h.update(f.read())
        except OSError:
            h.update(b'%s %d' % (n.encode(), int(os.path.getmtime(sys.executable))))
    return h.hexdigest()


def _file(path):
    return os.path.join(DIR, hashlib.sha1(os.path.abspath(path).lower().encode('utf-8', 'replace')).hexdigest() + '.pkl')


def _save(p, key, what):
    try:
        os.makedirs(DIR, exist_ok=True)
        with open(p + '.part', 'wb') as f:
            pickle.dump(key, f, protocol=pickle.HIGHEST_PROTOCOL)
            pickle.dump(what, f, protocol=pickle.HIGHEST_PROTOCOL)
        os.replace(p + '.part', p)
        old = sorted(((e.stat().st_mtime, e.stat().st_size, e.path) for e in os.scandir(DIR) if e.name.endswith('.pkl')), reverse=True)
        total = 0
        for _, size, q in old:
            total += size
            if total > LIMIT and q != p:
                os.remove(q)
    except (OSError, pickle.PickleError):
        pass                                  # not kept: it is only read again next time


def load(path, progress=None, ready=None):
    """The race with its map and its off-track moments. ready(): called once
    the file is read, before the map."""
    st = os.stat(path)
    key = (st.st_size, st.st_mtime_ns, _code('raceread.py', 'vcrdecode.py'))
    p, kept = _file(path), None
    try:
        with open(p, 'rb') as f:
            if pickle.load(f) == key:         # the key comes first: another version is not loaded
                kept = pickle.load(f)
        if kept:
            os.utime(p)                       # used now
    except Exception:
        kept = None
    race, off, offkey = kept or (raceread.read(path, progress=progress), None, None)
    race['path'] = path
    if ready:
        ready()
    fresh = dict(race)                        # what goes in the file: only what came from the replay
    race['tmap'] = raceread.track_map(race)
    road = (race['tmap'] or {}).get('road')
    now = hashlib.sha1(repr(road).encode()).hexdigest() + _code('offtrack.py', 'pitstops.py')
    if off is None or offkey != now:
        off, kept = offtrack.find(race, race['tmap']), None
    race['off'] = off
    race['cached'] = bool(kept)
    race['results'], race['results_file'] = results.find(race)
    if not kept:
        _save(p, key, (fresh, off, now))
    return race

