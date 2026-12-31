"""The replay files on this PC: the list for the Replays tab, what each header
says, and deleting and splitting them. Ported from the old player's start window.

Everything shown is read from the .Vcr itself (vcrsplit, vcrformat): track =
trackaiw.raced, session = byte 1 of the session block (rF2's own
number: 0 test, 1-4 practice, 5-8 qualifying, 9 warm-up, 10-13 race; the same as
the file name on all replays looked at), length = end minus start, cars =
different car numbers in the car list.

Four parts: the list, delete (Recycle Bin), clean up (what no replay needs any
more), compress and split (what must be known before a split; the cutting is in
vcrsplit). Used by app/replays_tab.py and its two windows, by remote.py, main.py
and racecache.py. No Qt here. The slow ones (leftovers, recordings_to_delete,
compress, info of many files) are called from a thread.

Two kinds of recorder files, both optional: .skrrec of the first recorder
(recinfo: named after its replay, in UserData\\Log\\SkrRecordings) and .skr2 of the
second (skr2: named after track, session and time). Many functions here and in
recinfo and skr2 take the path of a replay and work out the folders from it.
Where only a folder is known, os.path.join(folder, 'x') is given: the file x
does not exist and is never opened."""
import ctypes
import json
import os
import re
import struct
import subprocess
import time
import urllib.request
import zlib

import findrf2
import recinfo
import skr2
import trackaiw
import vcrformat
import vcrsplit

CACHE = os.path.join(findrf2.DATA, 'replay_info.json')      # {name: {file: stamp(), v: INFO_VERSION, info: info() and the update rate}}
INFO_VERSION = 2          # raise it when info() tells something else: every header is read again (quick), the rates are kept. 2: the track of a mod with several
NAMES = ((range(1, 5), 'Practice'), (range(5, 9), 'Qualifying'), (range(9, 10), 'Warm-up'), (range(10, 14), 'Race'))


def folder():
    """rF2's Replays folder, '' when rF2 was not found. Never the slow search of all drives."""
    root = findrf2.find(deep=False)
    return os.path.join(root, 'UserData', 'Replays') if root else ''


def recordings_of(vcr):
    """The folder of the first recorder's files (.skrrec) that belongs to the folder of this replay."""
    return os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(vcr))), 'Log', 'SkrRecordings')


def header(path):
    """vcrformat.parse_header of a replay: only its beginning is unpacked, so it is quick for any size."""
    with vcrsplit._open_raw(path) as f:
        return vcrsplit._read_header(f)[1]


def track(path, h):
    """The layout this replay was driven on, '' if that cannot be told. h: its header()."""
    return trackaiw.raced(path, h['rfm'], h['aiw'], h['trackdir'], h['trackver'])[0]


def info(path):
    """dict(track, type, mod, length, end, cars) from the header. length in s; end = the session's clock at the
    last moment (what a recording is compared with). An exception when it is not a replay.
    track: trackaiw.raced; the name of the track's folder when that cannot tell it."""
    h = header(path)
    n = h['session_block'][1][1] & 15
    return dict(track=track(path, h) or h['trackdir'],
                type=next((t for r, t in NAMES if n in r), 'Test day'), mod=h['modname'],
                length=max(0.0, h['end'] - h['start']), end=h['end'], cars=len({c['id'] for c in h['cars']}))


def load_cache():
    """What was read from the headers before, {} when there is nothing (it can be deleted: it is made again).
    Of an entry of an older version only the update rate is left: that takes long to find."""
    try:
        with open(CACHE, encoding='utf-8') as f:
            d = json.load(f)
        return {k: c if c.get('v') == INFO_VERSION else dict(file=c['file'], info={x: v for x, v in c['info'].items() if x == 'rate'}) for k, c in d.items()}
    except Exception:
        return {}


def save_cache(d):
    try:
        with open(CACHE + '.part', 'w', encoding='utf-8') as f:
            json.dump(d, f, ensure_ascii=False, indent=1)
        os.replace(CACHE + '.part', CACHE)
    except OSError:
        pass


def stamp(path):
    """Size and date of a file: another stamp = another file under the same name (rF2 uses names again after a delete)."""
    st = os.stat(path)
    return '%d|%d' % (st.st_size, st.st_mtime_ns)


def listing(d):
    """[dict(path, name, when, size)] of every replay in the folder. when = the file's date: rF2 writes a replay
    when its session ENDS. Nothing is read from the files."""
    out = []
    try:
        found = [e for e in os.scandir(d) if e.name.lower().endswith('.vcr')]
    except OSError:
        return out
    for e in found:
        try:
            st = os.stat(e.path)
        except OSError:
            continue
        out.append(dict(path=e.path, name=os.path.splitext(e.name)[0], when=st.st_mtime, size=st.st_size))
    return out


def age_days(when):
    return (time.time() - when) / 86400


# ------------------------------------------------------------------ delete

def bin_state(path):
    """(limit, used, off) of the Recycle Bin on this file's drive, in bytes;
    limit None when it cannot be told, off when the drive keeps nothing.
    The limit is in the registry, in MB, under the id of the volume."""
    import winreg

    class SHQUERYRBINFO(ctypes.Structure):
        _fields_ = [('cbSize', ctypes.c_uint32), ('i64Size', ctypes.c_int64), ('i64NumItems', ctypes.c_int64)]
    root = os.path.splitdrive(os.path.abspath(path))[0] + '\\'
    if ctypes.windll.kernel32.GetDriveTypeW(root) != 3:      # 3 = DRIVE_FIXED; not a fixed disk: no bin
        return None, 0, True
    q = SHQUERYRBINFO(ctypes.sizeof(SHQUERYRBINFO), 0, 0)
    if ctypes.windll.shell32.SHQueryRecycleBinW(root, ctypes.byref(q)):
        return None, 0, False
    buf = ctypes.create_unicode_buffer(64)
    if not ctypes.windll.kernel32.GetVolumeNameForVolumeMountPointW(root, buf, 64):
        return None, q.i64Size, False
    guid = buf.value[buf.value.find('{'):buf.value.find('}') + 1]
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r'Software\Microsoft\Windows\CurrentVersion\Explorer\BitBucket\Volume' + '\\' + guid) as k:
            limit = winreg.QueryValueEx(k, 'MaxCapacity')[0] * 1048576
            try:
                off = bool(winreg.QueryValueEx(k, 'NukeOnDelete')[0])
            except OSError:                      # NukeOnDelete = "do not move files to the Recycle Bin"
                off = False
    except OSError:
        return None, q.i64Size, False
    return limit, q.i64Size, off


def bin_warning(paths):
    """What deleting these would lose for good, in words; '' when nothing.
    A file over the bin's limit (or on a drive with no bin) is never kept;
    going over the limit throws out the oldest things already in the bin."""
    drives = {}
    for p in paths:
        drives.setdefault(os.path.splitdrive(os.path.abspath(p))[0].upper(), []).append(p)
    out = []
    for d, ps in drives.items():                 # each drive has a bin of its own
        limit, used, off = bin_state(ps[0])
        sizes = {p: size_of(p) for p in ps if os.path.exists(p)}
        if off:
            lost = list(sizes)
        elif limit is None:
            out.append('The Recycle Bin on %s could not be checked: these files may be deleted for good.' % d)
            continue
        else:
            lost = [p for p in sizes if sizes[p] > limit]
        if lost:
            out.append('DELETED FOR GOOD, the Recycle Bin on %s cannot keep them:\n%s%s' % (
                d, '\n'.join(os.path.basename(p) for p in lost[:12]), '\n...' if len(lost) > 12 else ''))
        kept = sum(v for p, v in sizes.items() if p not in lost)
        if kept and used + kept > limit:
            out.append('The Recycle Bin on %s does not have room (%.1f of %.1f GB used, %.1f GB to add). Windows will delete the '
                       'oldest files in it for good, which can include some of these.' % (d, used / 2**30, limit / 2**30, kept / 2**30))
    return '\n\n'.join(out)


def size_of(p):
    """Bytes of a file, or of everything in a folder."""
    return sum(os.path.getsize(os.path.join(r, f)) for r, _, fs in os.walk(p) for f in fs) if os.path.isdir(p) else os.path.getsize(p)


def recycle(p):
    """Send a file or a folder to the Windows Recycle Bin. True when it is gone from its folder.
    Studio asks before it, so Windows does not; ask bin_warning first whether the bin can keep it."""
    from ctypes import wintypes

    class SHFILEOPSTRUCTW(ctypes.Structure):
        _fields_ = [('hwnd', wintypes.HWND), ('wFunc', wintypes.UINT), ('pFrom', wintypes.LPCWSTR), ('pTo', wintypes.LPCWSTR),
                    ('fFlags', ctypes.c_uint16), ('fAnyOperationsAborted', wintypes.BOOL),
                    ('hNameMappings', ctypes.c_void_p), ('lpszProgressTitle', wintypes.LPCWSTR)]
    if not os.path.exists(p):
        return True
    # FO_DELETE with FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_NOERRORUI | FOF_SILENT,
    # and FOF_WANTNUKEWARNING: Windows' own warning if it cannot recycle one. The 3 = FO_DELETE;
    # pFrom is a list that ends with two zeros: one here, one that ctypes adds
    op = SHFILEOPSTRUCTW(None, 3, os.path.abspath(p) + '\0', None, 0x40 | 0x10 | 0x400 | 0x4 | 0x4000, False, None, None)
    return not ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op)) and not os.path.exists(p)


# ------------------------------------------------------------------ clean up

SPLITTING = set()          # folders a split in this Studio is using now (split_dialog)


def in_use(p):
    """Does any program have this file open: it is opened for a moment without sharing it.
    Also True when it cannot be opened for another reason (gone, not allowed)."""
    from ctypes import wintypes
    k = ctypes.WinDLL('kernel32', use_last_error=True)
    k.CreateFileW.restype = wintypes.HANDLE
    k.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    k.CloseHandle.argtypes = [wintypes.HANDLE]
    h = k.CreateFileW(os.path.abspath(p), 0x80000000, 0, None, 3, 0, None)      # GENERIC_READ, no sharing, OPEN_EXISTING
    if h == wintypes.HANDLE(-1).value:
        return True
    k.CloseHandle(h)
    return False


def split_folders(d):
    """[(path, when, size)]: folders a split left behind when Studio or the PC stopped in the middle of it.
    Only with nothing but unpacked pieces (*.raw) in them, untouched for an hour and open in no program.
    They can be several GB, which is why they are looked for; the strict rules are there because a whole
    folder is deleted. "_split" is given by split_dialog, the 8 characters by Python's tempfile."""
    out = []
    for e in os.scandir(d):
        try:
            if not re.fullmatch(r'_split[a-z0-9_]{8}', e.name) or not e.is_dir(follow_symlinks=False) or os.path.normcase(e.path) in SPLITTING:
                continue
            inside = list(os.scandir(e.path))
            if any(not f.is_file(follow_symlinks=False) or not f.name.endswith('.raw') for f in inside):
                continue
            when = max([os.stat(e.path).st_mtime] + [os.stat(f.path).st_mtime for f in inside])
            if time.time() - when > 3600 and not any(in_use(f.path) for f in inside):
                out.append((e.path, when, size_of(e.path)))
        except OSError:
            pass
    return out


def leftovers(d):
    """[dict(path, why, when, session, length, size)]: recordings that belong to no
    replay in this folder, what rF2 unpacked and left behind (_vcr*.tmp), and the folders
    of splits that did not finish. Not listed: files of the last hour, which may still be written.
    tick: should the box beside it be ticked. What is not certain is left out: when one replay cannot be
    read, no recording is listed at all, because one of them could be its own.
    Not found: tmp*.raw of vcrsplit run by hand that did not finish."""
    replays, out = listing(d), []
    if not replays:
        return out                               # not found, or not there now: then everything would look like a leftover
    # mine: the recordings that belong to a replay; unsure: a replay could not be read, so no recording is listed
    mine, unsure = set(), False
    two = skr2.recordings(skr2.folder(os.path.join(d, 'x')))      # of the second recorder
    names = {r['name'].lower() for r in replays}
    for r in replays:
        try:
            x = skr2.match(r['path'], two, header(r['path']))
            if x:
                mine.add(os.path.normcase(x['path']))
        except Exception:
            unsure = True                        # this replay cannot say which recording is its own
        mine.update(os.path.normcase(p) for p in [recinfo.recording(r['path'])] + recordings_to_split(r['path']) if p)

    def add(p, why, session='', length=0, tick=True):       # when it was not written in the last hour
        st = os.stat(p)
        if time.time() - st.st_mtime > 3600:
            out.append(dict(path=p, why=why, when=st.st_mtime, session=session, length=length, size=st.st_size, tick=tick))
    # the first recorder's files. i = (track, session, start, length)
    rd = recordings_of(os.path.join(d, 'x'))
    for f in os.listdir(rd) if os.path.isdir(rd) and not unsure else ():
        p = os.path.join(rd, f)
        if not f.lower().endswith('.skrrec') or os.path.normcase(p) in mine:
            continue
        try:
            i = vcrsplit.skrrec_info(p)
            why = 'recording of another session than the replay with this name' if f[:-7].lower() in names else \
                'almost empty recording' if os.path.getsize(p) < 20000 else 'recording without a replay'      # such as one made when a replay was watched
            add(p, why, i[1] if i else '', i[3] if i else 0)
        except OSError:
            pass
    # the second recorder's files. here: the big file is there, not only what Studio kept of it (small)
    for r in two if not unsure else ():
        s = next((t for q, t in NAMES if r['session'] in q), '')
        try:
            if not r['here']:
                continue
            if r['end'] is None:
                add(r['path'], 'empty: made when a replay was watched', s)
            elif os.path.normcase(r['path']) not in mine:
                add(r['path'], 'recording without a replay', s, r['ended'] - r['began'])
            elif r['small']:
                add(r['path'], 'Studio has kept what it uses of it', s, r['ended'] - r['began'], False)
        except OSError:
            pass
    # files that rF2 left behind when it stopped or crashed
    rd = skr2.folder(os.path.join(d, 'x'))
    if not rf2_runs():                           # while it runs, one of these is being written
        for f in os.listdir(rd) if os.path.isdir(rd) else ():
            if f.lower().endswith('.part'):
                try:
                    big = os.path.getsize(os.path.join(rd, f)) > 20000
                    add(os.path.join(rd, f), 'recording that was never finished' if big else 'empty recording', tick=not big)
                except OSError:
                    pass
        for f in os.listdir(d):
            if re.fullmatch(r'_vcr\d+\.tmp', f, re.I):
                try:
                    add(os.path.join(d, f), 'left behind by rF2')
                except OSError:
                    pass
    for f in os.listdir(d):
        if f.lower().endswith('.vcr.part') and not in_use(os.path.join(d, f)):
            try:
                add(os.path.join(d, f), 'half of a compress or split that did not finish')
            except OSError:
                pass
    for p, when, size in split_folders(d):
        out.append(dict(path=p, why='folder of a split that did not finish', when=when, session='', length=0, size=size, tick=True))
    return out


def recordings_to_delete(vcrs):
    """The recordings that go with these replays: not one that another replay also uses (a split one).
    vcrs: replays of one folder. Every other replay there is asked which recording it uses, so it is slow."""
    out, two = [x for x in map(recinfo.recording, vcrs) if x], skr2.recordings(skr2.folder(vcrs[0]))
    gone, users = {os.path.normcase(v) for v in vcrs}, {}
    for r in listing(os.path.dirname(vcrs[0])):
        try:
            x = skr2.match(r['path'], two)
        except Exception:
            return out                           # cannot tell whether it needs one: keep them
        if x and x['here']:
            users.setdefault(x['path'], []).append(os.path.normcase(r['path']) in gone)      # for each user: does it go too
    return out + [p for p, u in users.items() if all(u)]


# ------------------------------------------------------------------ compress

class Stopped(Exception):
    """The user stopped the compressing."""
    pass


def packed(path):
    """Is this replay compressed? rF2 writes it plain when "Compress Replay" in its settings is 0."""
    with open(path, 'rb') as f:
        return f.read(2) == b'\x1f\x8b'


def compress(path, progress=None, stop=lambda: False):
    """Makes a plain replay a compressed one, as rF2 writes them, under the same name and date.
    The new file is unpacked again and compared with the old one byte for byte before it takes its
    place; whatever goes wrong before that, the old one stays. Returns (size before, size after).
    progress(0..1): the first half is packing, the second comparing. stop() is asked after every 4 MB;
    True ends it with Stopped. Runs in a thread (replays_tab.compress). Until it is done both files
    are on the disk; a crash leaves "<name>.Vcr.part", which Clean up finds.
    This does not help with rF2's 2 GiB limit: that is about the unpacked size."""
    if packed(path):
        raise ValueError('it is compressed already')
    header(path)                                 # not a replay: an error, here
    if in_use(path):
        raise OSError('another program is using it')
    was, new, step = os.stat(path), path + '.part', 4 << 20
    size = was.st_size

    def tell(n):
        if stop():
            raise Stopped()
        if progress:
            progress(n / max(1, 2 * size))
    try:
        with open(path, 'rb') as f, open(new, 'wb') as out:
            c, crc, n = zlib.compressobj(6, zlib.DEFLATED, -15), 0, 0       # raw deflate: rF2's own gzip header goes before it
            out.write(vcrformat.RF2_GZIP_HEADER)
            while b := f.read(step):
                out.write(c.compress(b))
                crc, n = zlib.crc32(b, crc), n + len(b)
                tell(n)
            out.write(c.flush() + struct.pack('<II', crc, n & 0xffffffff))
            out.flush()
            os.fsync(out.fileno())               # really on the disk before the old one goes
        with open(path, 'rb') as f, vcrsplit._open_raw(new) as g:
            n = 0
            while True:
                a = f.read(step)
                if g.read(len(a) or 1) != a:     # at the end a is empty: then one more byte is asked for, there must be none
                    raise OSError('the compressed file is not the same as the replay')
                if not a:
                    break
                n += len(a)
                tell(size + n)
        now = os.stat(path)
        if (now.st_size, now.st_mtime_ns) != (was.st_size, was.st_mtime_ns):
            raise OSError('the replay was changed in the meantime')
        os.utime(new, ns=(was.st_atime_ns, was.st_mtime_ns))     # its recording and results are found by the date
        os.replace(new, path)
    except BaseException:
        try:
            os.remove(new)
        except OSError:
            pass
        raise
    return size, os.path.getsize(path)


# ------------------------------------------------------------------ split

def rf2_runs():
    """Is rFactor2.exe running. Takes a moment (it starts Windows' tasklist, without a window)."""
    out = subprocess.run(['tasklist', '/FI', 'IMAGENAME eq rFactor2.exe', '/NH'], capture_output=True, text=True,
                         stdin=subprocess.DEVNULL, creationflags=0x08000000).stdout
    return 'rfactor2.exe' in out.lower()


def in_session():
    """Why a split must wait, or ''. While rF2 is in a session the recorder could
    name its file after a new piece (the newest replay) when that session ends.
    That is the first recorder (.skrrec). Probably a split waits also while a replay is loaded: rF2 gave a
    track name then (seen in October 2026). Asks rF2's own web server and waits 2 s at most."""
    if not rf2_runs():
        return ''
    try:
        with urllib.request.urlopen('http://127.0.0.1:5397/rest/watch/sessionInfo', timeout=2) as r:
            si = json.load(r)
    except (OSError, ValueError):
        si = None
    if not isinstance(si, dict):
        return 'running, and it did not say whether it is in a session'
    return 'in a session (%s)' % si['trackName'] if si.get('trackName') else ''


def raw_size(path):
    """Bytes when unpacked: the gzip trailer counts modulo 4 GB, so 4 GB is
    added until it is no smaller than the file. Too small by 4 GB only if
    packing saved more than 4 GB (a 24 h race: 2.6 GB packed, about 3.4 GB
    unpacked). It is only used to estimate the pieces and the room needed."""
    size = os.path.getsize(path)
    with open(path, 'rb') as f:
        if f.read(2) != b'\x1f\x8b':
            return size
        f.seek(-4, 2)
        n = struct.unpack('<I', f.read(4))[0]
    while n < size:
        n += 1 << 32
    return n


def recordings_to_split(vcr):
    """Recordings of the same session as the replay, to split with it: its own
    one, and any of the same track and session written while it ran
    (the recorder sometimes leaves one race in two files).
    Only .skrrec: those of the second recorder are not split. "Written while it ran" = the file's date is
    between the replay's beginning less 60 s and its end plus 300 s; pieces (" part ") are left out."""
    d, exact = recordings_of(vcr), recinfo.recording(vcr)
    out = [exact] if exact else []
    try:
        i = info(vcr)
        found = os.listdir(d)
    except Exception:
        return out
    # how the session's name in a recording begins; a test day has none: then only the exact one
    want = {'Practice': 'practice', 'Qualifying': 'qual', 'Race': 'race', 'Warm-up': 'warm'}.get(i['type'])
    made = os.path.getmtime(vcr)
    for f in found:
        p = os.path.join(d, f)
        if not f.lower().endswith('.skrrec') or p == exact or ' part ' in f:
            continue
        try:
            if not made - i['length'] - 60 <= os.path.getmtime(p) <= made + 300:
                continue
            r = vcrsplit.skrrec_info(p)
        except OSError:
            continue
        if r and want and r[1].lower().startswith(want) and (r[0].lower() == i['track'].lower() or os.path.basename(vcr).lower().startswith(r[0].lower() + ' ')):
            out.append(p)
    return sorted(out, key=os.path.getmtime)
