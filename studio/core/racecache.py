"""A replay is read once; what was read is kept in work\\racecache, so opening
it again takes no reading. Kept per replay path, size and date, and per version
of the code that reads (the files below): any change there reads it again.
Safe to delete at any time."""
import hashlib
import os
import pickle
import sys

import moments
import offtrack
import raceread
import results

LIMIT = 4 << 30           # bytes kept in all, the longest unused go first
OFF_AS_RACED = False      # cars off the track: False = by the road edges of the first installed track with this layout
                          # name, as always (the same events as before); True = by the track version the replay names
CACHE_VERSION = 2         # what is kept and how: a change here reads every race again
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
    except Exception:                         # also no memory left, or a value that cannot be kept
        pass                                  # not kept: it is only read again next time
    finally:
        try:
            os.remove(p + '.part')            # a half-written file, left by a save that failed
        except OSError:
            pass


def _key(path):
    st = os.stat(path)
    return st.st_size, st.st_mtime_ns, _code('raceread.py', 'vcrdecode.py', 'drivers.py'), CACHE_VERSION, _reader()


def _reader():
    """The fast reader program (bin\\skrread.exe) as size and date: another one reads every race again."""
    try:
        st = os.stat(raceread._exe() or '')
        return st.st_size, st.st_mtime_ns
    except OSError:
        return None


def ready(path):
    """Was this race read before, so that it opens fast?"""
    try:
        with open(_file(path), 'rb') as f:
            return pickle.load(f) == _key(path)      # the key comes first: the race itself is not loaded
    except Exception:
        return False


def _first_map(race, progress):
    """The map whose road edges say when a car is off the track. Two installed tracks can have the same
    layout name (MountPanorama 0.988gtc and Bathurst24 1.0): the map that is drawn is of the one the replay
    names, the edges stay those of the first one found, so that the events are the same as before."""
    m = race['tmap']
    if not m or OFF_AS_RACED or not race.get('track_dir'):
        return m
    try:
        import findrf2
        import trackaiw
        root = findrf2.find(race['path'], deep=False)
        return (trackaiw.load(race['track'], 0, root, os.path.join(HERE, 'work', 'aiwcache'), progress)[0] if root else None) or m
    except Exception:
        return m


def load(path, progress=None, ready=None, off_progress=None, map_progress=None, step=lambda what: None):
    """The race with its map and its off-track moments. ready(): called once
    the file is read, before the map. step(what): 'cache', 'map', 'off', 'results' or 'save' begins.
    off_progress: as progress, for the search for cars off the track.
    map_progress(done, all): the installed tracks looked through."""
    key = _key(path)
    p, kept = _file(path), None
    step('cache')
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
    step('map')
    race['tmap'] = raceread.track_map(race, map_progress)
    if race.get('cut'):                       # shown in the Log with the map's line
        race['map_note'] = 'The replay file is not complete: it is shown as far as it goes. ' + (race.get('map_note') or '')
    road = (_first_map(race, map_progress) or {}).get('road')
    now = hashlib.sha1(repr(road).encode()).hexdigest() + _code('offtrack.py', 'pitstops.py') + repr((offtrack.MIN_T, offtrack.JOIN))      # numbers the event rules may change
    if off is None or offkey != now:
        step('off')
        off, kept = offtrack.find(race, dict(road=road), off_progress), None
    race['off'] = off
    race['cached'] = bool(kept)
    step('results')
    race['results'], race['results_file'] = results.find(race)
    if not kept:
        step('save')
        _save(p, key, (fresh, off, now))
    try:
        import replayfiles
        race['session'] = replayfiles.info(path)['type']      # 'Race', 'Qualifying' ...: from the replay's own header
    except Exception:
        race['session'] = None
    moments.order(race)                       # after saving: the file keeps what the replay says
    return race

