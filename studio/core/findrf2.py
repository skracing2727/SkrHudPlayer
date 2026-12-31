"""Finds the rF2 install, wherever it is. The search is the old player's
(hudplayer.find_rf2), cheapest first, plus two cheap places to look: the
folder of the replay being opened, and Steam's own path in the registry.

  1. SKR_RF2 environment variable, to force it
  2. the folder found last time (rf2path.txt next to the settings)
  3. the opened replay's own folder (<rF2>\\UserData\\Replays\\x.Vcr)
  4. the usual Steam folders on every drive
  5. Steam's libraryfolders.vdf: every library the user has added
  6. a short walk of every drive (slow, last resort, done once)
A folder counts only if it holds Bin64\\rFactor2.exe.

Used for: the installed tracks (trackaiw, tvcuts), the replay folder (replayfiles) and the
telemetry files (telfiles). Only the thread that opens a replay asks with the slow walk
(app/main.py, its reader); all others use deep=False.
"Done once" (6) holds when rF2 is found. When it is not, each replay that is opened walks the
drives again. With two rF2 installs the folder kept in rf2path.txt wins, also when the replay
lies in the other one: delete rf2path.txt or set SKR_RF2 to change it."""
import os
import sys

# the Studio folder: beside the exe, or the project's folder when run from source
DATA = (os.path.dirname(sys.executable) if getattr(sys, 'frozen', False)
        else os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
CACHE_FILE = os.path.join(DATA, 'rf2path.txt')
SUB = r'steamapps\common\rFactor 2'
_found = None                    # the answer, kept as long as Studio runs


def is_rf2(root):
    return bool(root) and os.path.exists(os.path.join(root, 'Bin64', 'rFactor2.exe'))


def _drives():
    return ['%s:\\' % chr(c) for c in range(ord('C'), ord('Z') + 1) if os.path.exists('%s:\\' % chr(c))]


def _steam_from_registry():
    """Steam's own folder, as Steam wrote it in the registry: for this user, then for the PC."""
    try:
        import winreg
    except ImportError:
        return
    for hive, key, name in ((winreg.HKEY_CURRENT_USER, r'Software\Valve\Steam', 'SteamPath'),
                            (winreg.HKEY_LOCAL_MACHINE, r'SOFTWARE\WOW6432Node\Valve\Steam', 'InstallPath')):
        try:
            with winreg.OpenKey(hive, key) as k:
                yield os.path.normpath(winreg.QueryValueEx(k, name)[0])
        except OSError:
            pass


def _candidates(replay):
    """The folders to try, one at a time and cheapest first (1 to 5 of the list at the top):
    find() stops at the first good one, so what comes later is not even looked at."""
    yield os.environ.get('SKR_RF2')
    try:
        with open(CACHE_FILE, encoding='utf-8') as f:
            yield f.read().strip()
    except OSError:
        pass
    d = os.path.dirname(os.path.abspath(replay)) if replay else ''
    for _ in range(5):                      # a replay may sit in a subfolder of Replays
        if not d or os.path.dirname(d) == d:
            break
        yield d
        d = os.path.dirname(d)
    drives = _drives()
    for d in drives:
        for s in (r'Program Files (x86)\Steam', r'Program Files\Steam', 'SteamLibrary', r'Games\SteamLibrary', 'Steam'):
            yield os.path.join(d, s, SUB)
    steams = list(_steam_from_registry()) + [os.path.join(d, p) for d in drives
                                             for p in (r'Program Files (x86)\Steam', r'Program Files\Steam')]
    for s in steams:
        yield os.path.join(s, SUB)
        try:                                # a line is: "path"  "D:\\SteamLibrary", with double backslashes
            with open(os.path.join(s, 'steamapps', 'libraryfolders.vdf'), encoding='utf-8', errors='replace') as f:
                for line in f:
                    q = line.split('"')
                    if len(q) >= 4 and q[1] == 'path':
                        yield os.path.join(q[3].replace('\\\\', '\\'), SUB)
        except OSError:
            pass


def _deep(status):
    """Walk every drive, at most about 6 folders deep, past the folders that are big and never hold a game.
    Can take minutes. status(text): called at each drive, for the user."""
    for drive in _drives():
        if status:
            status('looking for rF2 on %s' % drive)
        for dirpath, dirs, _ in os.walk(drive):
            if dirpath.rstrip('\\').count(os.sep) > 6:
                dirs[:] = []
                continue
            dirs[:] = [d for d in dirs if not d.startswith('$') and d.lower() not in
                       ('windows', 'system volume information', 'appdata', 'node_modules', '.git')]
            if 'rFactor 2' in dirs and is_rf2(os.path.join(dirpath, 'rFactor 2')):
                return os.path.join(dirpath, 'rFactor 2')
    return None


def find(replay=None, status=None, deep=True):
    """The rF2 folder, or None. deep=False never walks the drives.
    replay: the path of a .Vcr, whose own folder may lie in rF2's; may be None. What is found is
    written to rf2path.txt for the next start."""
    global _found
    if is_rf2(_found):
        return _found
    _found = next((c for c in _candidates(replay) if is_rf2(c)), None) or (_deep(status) if deep else None)
    if _found:
        try:
            with open(CACHE_FILE, 'w', encoding='utf-8') as f:
                f.write(_found)
        except OSError:
            pass
    return _found
