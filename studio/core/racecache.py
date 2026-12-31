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
CACHE_VERSION = 3         # what is kept and how: a change here reads every race again. 3: the cars of each slot, with their times (drivers.cars)
HERE = os.path.dirname(sys.executable) if getattr(sys, 'frozen', False) else os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DIR = os.path.join(HERE, 'work', 'racecache')
# One file per replay, named after its path: first the key (_key), then (race as raceread.read() gave it, the off track
# list, the key of that list). NOT in it: the map, the results file, the corrected running order, the cars of a replay
# that Studio made (hotlaps.made_cars), the events. They are made again each time, so a change in moments.py or the event rules needs no new reading.
# load() is called from the loading thread (app/main.py, Loader), ready() from the Replays tab.


def _code(*names):
    """Changes when the code does, also when only a comment did. A built exe has no .py files: then the exe's own date,
    so every new build reads every race again."""
    h, here = hashlib.sha1(), os.path.dirname(os.path.abspath(__file__))
    for n in names:
        try:
            with open(os.path.join(here, n), 'rb') as f:
                h.update(f.read())
        except OSError:
            h.update(b'%s %d' % (n.encode(), int(os.path.getmtime(sys.executable))))
    return h.hexdigest()


def _file(path):
    """The cache file of this replay."""
    return os.path.join(DIR, hashlib.sha1(os.path.abspath(path).lower().encode('utf-8', 'replace')).hexdigest() + '.pkl')


def _save(p, key, what):
    """Writes the file p, then removes the files that were not used for the longest time until LIMIT is kept. Never raises."""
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
    """What must be the same for the kept race to be used: the replay's size and date, the code that reads it, the
    form of the file, and the fast reader."""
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
    # the kept file goes by the path in small letters: this is the path as it was asked for
    if ready:
        ready()
    fresh = dict(race)                        # what goes in the file: only what came from the replay
    # before the cars off the track and the pit stops: when a session ends depends on it (raceread.flag)
    try:
        import replayfiles
        i = replayfiles.info(path)                            # from the replay's own header
        race['session'], race['begin'] = i['type'], i['end'] - i['length']      # 'Race', 'Qualifying' ...; the ET of its first moment
    except Exception:
        race['session'] = race['begin'] = None
    step('map')
    race['tmap'] = raceread.track_map(race, map_progress)
    if race.get('cut'):                       # shown in the Log with the map's line
        race['map_note'] = 'The replay file is not complete: it is shown as far as it goes. ' + (race.get('map_note') or '')
    road = (_first_map(race, map_progress) or {}).get('road')
    # the key of the off track list: the road, the code that finds it, and the numbers of the rules it is made with
    now = hashlib.sha1(repr(road).encode()).hexdigest() + _code('offtrack.py', 'pitstops.py') + repr((offtrack.MIN_T, offtrack.JOIN, offtrack.GARAGE, offtrack.OUT_KMH))      # numbers the event rules may change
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
    moments.order(race)                       # after saving: the file keeps what the replay says
    import hotlaps                            # not at the top: only for this, and it brings a lot with it
    hotlaps.made_cars(race)                   # after saving too: what is known of a replay that Studio made is not in the replay
    return race

