"""The user's saved files (JSON, and a .txt as plain text): read and written so that nothing is lost without a word.

Everything Studio keeps for the user goes through here: settings, corners, camera marks, the files of a race, the
layouts, the cars, the jokes, the draft of a script. No Qt and no window: what the user has to know waits in NEWS and in
state(), and the window shows it (Main.tick). Three things can be wrong with a file, and they are kept apart:
  not there     an empty one. Nothing is wrong
  damaged       it can be opened, but what is in it cannot be used: a copy stays beside it as '.corrupt'
  not readable  Windows does not let us open it at this moment (another program holds it, no rights). Tried again for
                0.75 s. After that it counts as empty for the caller, but it is in UNREAD, and nothing is written
                over it until it could be read
A file that cannot be written is no error for the caller either: what should be in it stays in LATER, is what
load() and read_json() give from then on, and is tried again at every later save and when Studio closes.
Any reading can be the one that finds a file readable again, in any thread. So it is also put in BACK, and there it waits
until the window takes it (back(), Main.read_again) and shows what is in it. A box that was filled while its file was not
readable must not be saved over it before that."""
import errno
import filecmp
import json
import os
import shutil
import threading
import time

TRIES = (0, .05, .1, .2, .4)     # s to wait before each try. A virus scanner or a backup holds a file for less than that, as a rule
LATER = {}                       # {path: its contents as bytes}: could not be written yet
UNREAD = {}                      # {path: (why, the empty value the caller got, does he keep that one)}: there, but not readable
REFUSED = set()                  # those of UNREAD that somebody wanted to save
HAD = {}                         # {path of UNREAD: the keys that were in the caller's own object when he saved it}: one that is gone since was taken away
REPLACED = {}                    # {path of UNREAD: where a copy goes}: the caller put wholly new contents in the object he keeps
BACK = {}                        # {path: did somebody want to save it meanwhile}: readable again, and the window does not know yet
WHY = {}                         # {path: why it could not be written}
JOINED = ' What you changed meanwhile was put together with what was in it.'
LOST = ' What you changed in it meanwhile is not saved: do that once more.'
NEWS = []                        # lines for the user, each said once
_SPOILED, _SAID = set(), set()   # damaged files that have their copy; unsaved files the user was told about
LOCK = threading.RLock()         # a clip picking program and the check of a script read settings in a thread of their own


def why(e):
    """An OSError in the words of Windows, without the path."""
    return getattr(e, 'strerror', None) or str(e) or type(e).__name__


def load(path):
    """What a file holds, or what should be in it when it could not be written yet. Raises FileNotFoundError, another
    OSError (not readable, after the tries) or ValueError (damaged)."""
    with LOCK:
        parse = str if path.endswith('.txt') else json.loads
        if path in LATER:
            return parse(LATER[path].decode('utf-8'))
        waits = (0,) if path in UNREAD else TRIES         # settings are read very often: the long wait only once
        for n, w in enumerate(waits):
            time.sleep(w)
            try:
                with open(path, encoding='utf-8-sig') as f:
                    return parse(f.read())
            except FileNotFoundError:
                raise
            except RecursionError:
                raise ValueError('it is not a file of Studio')
            except OSError:
                if n == len(waits) - 1:
                    raise


def read_json(path, empty, keep=False):
    """What a saved file holds, or `empty` when there is nothing to use. Never fails.
    empty: {}, [] or '' (a .txt). A file with another kind of value in it counts as damaged.
    keep: the caller goes on using the very object he gets (a dict). When the file was not readable and later is, what
    is in it is put into that object, beside what was changed meanwhile."""
    with LOCK:
        try:
            d = load(path)
            if type(d) is not type(empty):
                raise ValueError('other contents')
        except FileNotFoundError:
            d = empty
        except OSError as e:
            return _unread(path, why(e), empty, keep)
        except ValueError:
            if not keep_spoiled(path):           # no copy could be made: then the file itself must stay as it is
                return _unread(path, 'it is damaged, and no copy of it can be made', empty, keep)
            d = empty
        if path not in UNREAD:
            return d
        mine, kept = UNREAD[path][1:]            # readable again
        if path in REPLACED:                     # what is in the file is not wanted any more: a copy of it, then the new contents
            try:
                shutil.copyfile(path, REPLACED[path])
                NEWS.append('What was in %s before is kept as %s.' % (path, os.path.basename(REPLACED[path])))
            except FileNotFoundError:
                pass
            except OSError:                      # no copy: then it stays as it is
                return mine
            del REPLACED[path]
            HAD.pop(path, None)
            d = {}
        del UNREAD[path]
        BACK[path] = path in REFUSED
        NEWS.append('%s can be read again.%s' % (path, '' if path not in REFUSED else JOINED if kept else LOST))
        if kept:
            _fill(mine, d, HAD.pop(path, ()))
            if path in REFUSED:
                LATER[path] = _bytes(mine, ensure_ascii=False, indent=1)
            d = mine
        REFUSED.discard(path)
        return d


def _unread(path, reason, empty, keep):
    if path not in UNREAD:
        UNREAD[path] = reason, empty, keep
        NEWS.append('%s cannot be read just now (%s). Studio leaves it as it is and goes on without it.' % (path, reason))
    return UNREAD[path][1] if keep else empty


def _fill(mine, got, had, at=()):
    """Puts into mine what it does not have, also in the dicts inside it. What was set meanwhile stays, and what was in it
    meanwhile and is not any more (had, see _keys) stays away: the user took it out."""
    for k, v in got.items():
        if k not in mine:
            if (*at, k) not in had:
                mine[k] = v
        elif isinstance(v, dict) and isinstance(mine[k], dict):
            _fill(mine[k], v, had, (*at, k))


def _keys(d, at=()):
    """The keys of a dict and of the dicts in it, each with those above it."""
    out = set()
    for k, v in d.items():
        out.add((*at, k))
        if isinstance(v, dict):
            out |= _keys(v, (*at, k))
    return out


def look_again():
    """The files that were not readable: one more try each, without waiting. Those that can be read now are in BACK."""
    with LOCK:
        for p, (_, empty, keep) in list(UNREAD.items()):
            read_json(p, type(empty)(), keep)


def back():
    """BACK, for the window: each file once."""
    with LOCK:
        got = dict(BACK)
        BACK.clear()
        return got


def replaced(path, copy):
    """The object that read_json(keep=True) gave for this path has wholly new contents now. When the file is not readable at
    this moment, what is in it will not be put into the object: it is copied to `copy` as soon as that is possible."""
    with LOCK:
        if path in UNREAD:
            REPLACED[path] = copy


def joined(path):
    """What was changed while this file was not readable has been put together with what is in it: no word of a loss."""
    NEWS[:] = [x.replace(LOST, '') if x.startswith(path + ' ') else x for x in NEWS]


def _bytes(d, **kw):
    if isinstance(d, str):                       # a .txt
        return d.encode('utf-8', 'replace')
    try:
        return json.dumps(d, **kw).encode('utf-8')
    except UnicodeEncodeError:                   # half a character, from a broken name: written as \\uXXXX
        return json.dumps(d, **dict(kw, ensure_ascii=True)).encode('utf-8')


def keep_spoiled(path):
    """A saved file that cannot be used, or not all of it: a copy stays beside it, and the user is told once.
    False: no copy could be made. The copy of an earlier time gets a number: it can be the one with more in it."""
    if path not in _SPOILED:
        old, n = path + '.corrupt', 2
        try:
            if os.path.exists(old) and not filecmp.cmp(path, old, shallow=False):
                while os.path.exists('%s %d' % (old, n)):
                    n += 1
                os.replace(old, '%s %d' % (old, n))
            shutil.copyfile(path, old)
        except OSError:
            return False
        _SPOILED.add(path)
        NEWS.append('A saved file is damaged, or a part of it: %s. It is kept beside it as %s.corrupt, and Studio goes on with what it could read.' % (path, os.path.basename(path)))
    return True


def write_json(path, d, **kw):
    """Saves d. True: it is on the disk. False: not yet, or not at all; the user is told, and the caller can go on.
    kw: for json.dumps."""
    with LOCK:
        if path in UNREAD:
            _, mine, keep = UNREAD[path]
            if keep and mine is d:
                read_json(path, type(d)(), True)            # perhaps it can be read now: then d has all of it
            if path in UNREAD:
                if keep and mine is d and isinstance(d, dict):
                    HAD.setdefault(path, set()).update(_keys(d))
                if path not in REFUSED:
                    REFUSED.add(path)
                    NEWS.append('Not saved: %s. It could not be read before (%s), and Studio does not write over what it has not seen.' % (path, UNREAD[path][0]))
                return False
        try:
            text = _bytes(d, **kw)
        except (TypeError, ValueError, RecursionError) as e:       # a value that JSON does not have: the old file stays
            NEWS.append('Not saved: %s: %s' % (path, e))
            return False
        waits = (0,) if path in LATER else TRIES
        LATER[path] = text
        _put(path, waits)
        again(path)
        return path not in LATER


def again(but=None):
    """One more try for every file that could not be written (but: not this one). True: nothing is left."""
    with LOCK:
        for p in [p for p in LATER if p != but]:
            _put(p, (0,))
        return not LATER


def _put(path, waits):
    """LATER[path] to the disk: to a file beside it, which then takes its place. So a crash or a power cut leaves the old
    file whole. Never straight into the file: that can leave half of it."""
    tmp = path + '.tmp'
    for w in waits:
        time.sleep(w)
        try:
            with open(tmp, 'wb') as f:
                f.write(LATER[path])
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, path)
        except OSError as e:
            WHY[path] = why(e)
            drop(tmp)
            if e.errno == errno.ENOSPC:          # a full disk is not free again in a moment
                break
        else:
            del LATER[path]
            WHY.pop(path, None)
            _SPOILED.discard(path)
            if path in _SAID:
                _SAID.discard(path)
                NEWS.append('Saved now: %s' % path)
            return
    if path not in _SAID:
        _SAID.add(path)
        NEWS.append('NOT SAVED: %s (%s). Studio keeps it, and tries again at the next save and when you close Studio.' % (path, WHY[path]))


def folder(kind, say, *a):
    """kind(*a): a Folder of core/directing.py or core/filming.py, also when a file that comes with Studio cannot be put there
    (disk full, a file that is write-protected). The folder is then used as it is."""
    f = kind.__new__(kind)                       # both set all their values before they write
    try:
        f.__init__(*a)
    except OSError as e:
        say('A file that comes with Studio could not be put in the folder %s (%s). Studio goes on without it.' % (f.path, why(e)))
    return f


def drop(path):
    """Removes a file, if it is there."""
    try:
        os.remove(path)
    except OSError:
        pass


def forget(path):
    """This file was deleted, or is not wanted after all: nothing of it waits any more."""
    with LOCK:
        for x in (LATER, UNREAD, WHY, REPLACED, BACK, HAD):
            x.pop(path, None)
        for x in (REFUSED, _SPOILED, _SAID):
            x.discard(path)


def state():
    """What is not in order now, as text for the window, or ''."""
    with LOCK:
        names = lambda x: ', '.join('%s (%s)' % (os.path.basename(p), w) for p, w in x)
        out = []
        if LATER:
            out.append('NOT SAVED: %s. Studio keeps it and tries again at the next save and when you close it.' % names((p, WHY.get(p, '?')) for p in LATER))
        if UNREAD:
            out.append('Not readable now: %s. The file is left as it is; what you change in it is not saved until it can be read.' % names((p, x[0]) for p, x in UNREAD.items()))
        return '\n'.join(out)
