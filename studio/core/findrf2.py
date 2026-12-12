"""Finds the rF2 install, wherever it is. The search is the old player's
(hudplayer.find_rf2), cheapest first, plus two cheap places to look: the
folder of the replay being opened, and Steam's own path in the registry.

  1. SKR_RF2 environment variable, to force it
  2. the folder found last time (rf2path.txt next to the settings)
  3. the opened replay's own folder (<rF2>\\UserData\\Replays\\x.Vcr)
  4. the usual Steam folders on every drive
  5. Steam's libraryfolders.vdf: every library the user has added
  6. a short walk of every drive (slow, last resort, done once)
A folder counts only if it holds Bin64\\rFactor2.exe."""
import os
import sys

DATA = (os.path.dirname(sys.executable) if getattr(sys, 'frozen', False)
        else os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
CACHE_FILE = os.path.join(DATA, 'rf2path.txt')
SUB = r'steamapps\common\rFactor 2'
_found = None


def is_rf2(root):
    return bool(root) and os.path.exists(os.path.join(root, 'Bin64', 'rFactor2.exe'))


def _drives():
    return ['%s:\\' % chr(c) for c in range(ord('C'), ord('Z') + 1) if os.path.exists('%s:\\' % chr(c))]


def _steam_from_registry():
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
        try:
            with open(os.path.join(s, 'steamapps', 'libraryfolders.vdf'), encoding='utf-8', errors='replace') as f:
                for line in f:
                    q = line.split('"')
                    if len(q) >= 4 and q[1] == 'path':
                        yield os.path.join(q[3].replace('\\\\', '\\'), SUB)
        except OSError:
            pass


def _deep(status):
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
    """The rF2 folder, or None. deep=False never walks the drives."""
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
