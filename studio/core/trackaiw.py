"""The circuit's own AI path (.aiw), read from the installed track's .mas, as
a track map: exact, nothing to trace from the replay.

A port of rF2SkrOverlay's src/TrackAiw.cpp (index of every layout's .gdb
TrackName -> same-stem .aiw; branch 0 = racing loop, branch 1 = pit lane;
several layouts with the name -> the one whose lap is within 5% and closest
to the game's) and of its TrackMap.cpp BuildMapData/NormalizeLapDist (rotate
so the smallest lap distance is first, force distances increasing, length =
span + closing step). The MAS 2.90 table decode is copied from rF2SkrOverlay's
hudmod/tools/mas2_extract.py (port of MAS2Reader.cs, github.com/nlhans/
MAS2Extract), reading by seek so a 1 GB archive is not loaded whole.

Read only: the .mas files are never written. The index of layouts and each
track's extracted map are cached under <here>/work/aiwcache.

Used by raceread.track_map and racecache (the map of a race, load()) and by tvcuts (the
archive reading, to get at the .cam file beside the .aiw). Runs on the thread that opens
a replay.

Studio passes game_len = 0, so the choice "within 5% and closest" does nothing here: the first layout that can be read is taken, in the order of prefer().

Coordinates: rF2's world, metres, x and z flat, y up. The .aiw has them as the replay has; the
map's points are (x, -z), as TinyPedal's maps have them; 'road' stays in raw (x, z).
"d" / "dist" = distance along the lap in metres, 0 at the start line (wp_score).

Words: MAS = rF2's archive format; .gdb = the text file that names a layout; .aiw = its AI path;
layout = one such pair (a track folder can hold several); branch = which path a waypoint is on.
"""
import hashlib
import json
import os
import re
import struct
import zlib

import findrf2

# The fixed keys of the MAS 2.90 format, as in MAS2Extract.
FTK = bytes([0x42,0xF8,0x95,0x20,0xDE,0x5F,0xC1,0x10,0xD9,0xC8,0xAE,0xD0,0x0F,0x0D,0x70,0xAB])
FHK = bytes([
0xB8,0xA8,0x8B,0x07,0x8A,0x0E,0xF2,0x11,0x68,0xFB,0xBC,0xDB,0x12,0xD0,0xB6,0xB3,0x9F,0x69,0x55,0x5F,0xC7,0xCA,0x61,0xAD,0x3C,0x56,
0xC1,0xDF,0x46,0x13,0x28,0x1C,0x4B,0x20,0x3B,0x75,0xAC,0xE7,0x3E,0x9A,0xB1,0x8D,0xE1,0x6E,0x6F,0x14,0xC0,0x88,0x97,0x95,0x6B,0xB0,
0xD7,0x64,0x17,0x30,0xA4,0xCE,0x66,0x9E,0x70,0x03,0x1E,0xEC,0xE9,0xDE,0x5A,0xB2,0x90,0xA2,0xBA,0x4A,0x2A,0xF8,0x6D,0xE6,0x23,0x59,
0x7A,0xEE,0xF6,0xDA,0x3A,0x60,0xB5,0xFE,0x06,0x2B,0xEA,0xD4,0xE3,0x72,0x62,0x27,0xA1,0x4C,0x0B,0x3D,0x8F,0x34,0xEB,0x15,0x18,0x39,
0xC5,0x22,0x58,0x94,0xF5,0x42,0xA3,0xC2,0x25,0x87,0x81,0x48,0x93,0x02,0xD6,0xC9,0x71,0x7D,0x35,0xBD,0xD3,0x09,0x9D,0x7F,0x53,0xCD,
0xAE,0x21,0x4E,0x77,0xE8,0x43,0xD1,0xB9,0xFF,0x33,0xBB,0xF7,0x8C,0xB4,0xBF,0xD9,0xAB,0x4F,0x4D,0xE0,0x6A,0xD5,0xF3,0xD8,0xC6,0x08,
0x83,0x1D,0xFA,0x05,0x41,0xCB,0xD2,0xF9,0xC3,0x84,0x65,0x40,0x49,0x54,0xCC,0xEF,0x0F,0xA6,0xA9,0xAF,0x5C,0x91,0x1A,0x36,0xBE,0x01,
0x2F,0x16,0x1F,0xA5,0xFD,0x45,0x96,0x52,0x79,0xE5,0x10,0x1B,0x67,0x63,0x24,0x32,0x80,0x9C,0x2E,0x47,0x57,0x2D,0x8E,0x7E,0xE4,0x78,
0xA0,0x99,0xDC,0xB7,0xFC,0x76,0xF4,0x19,0x3F,0xAA,0x5D,0x04,0x26,0x7C,0xF0,0xF1,0x37,0xA7,0xED,0x86,0xDD,0x98,0xC4,0x82,0x89,0x31,
0x5B,0x74,0x0C,0x92,0x0D,0x6C,0x38,0xCF,0x51,0x2C,0x7B,0x44,0x50,0x0A,0x9B,0x5E,0x00,0x73,0x29,0x85,0xC8,0xE2])
M64 = 0xFFFFFFFFFFFFFFFF
# Raise the number when what is kept changes, else users keep getting the old result from work/aiwcache.
CACHE_VERSION = 2      # the layout index: 2 added EventName
MAP_VERSION = 3        # a track's map: 2 added 'road' (the radar's edges); 3 the track version the replay names, a path stored in pieces put in the order of the lap


def read_table(f):
    """[(name, offset, csize, usize)] of an open MAS 2.90 archive, or None when it is not one.
    offset: where the file's bytes begin in the archive; csize, usize: its size there and unpacked."""
    head = f.read(124)
    if len(head) < 124:
        return None
    ftype = bytes(b ^ (k >> 1) for b, k in zip(head[:16], FTK)).replace(b'\0', b'').strip()
    if not ftype.startswith(b'GMOTOR_MAS_2.90'):
        return None
    s1, s2 = struct.unpack_from('<II', head, 16)
    s1 = s1 + 64 if s1 < 64 else s1
    s2 = s2 + 64 if s2 < 64 else s2
    (bsize,) = struct.unpack_from('<i', head, 120)
    if bsize <= 0 or bsize > (64 << 20):       # a table of over 64 MB is not believed
        return None
    bf = f.read(bsize)
    if len(bf) < bsize:
        return None
    hdr = bytearray(bsize)
    gig = 0
    for i in range(bsize):
        ind = (i + i // 256) % 256
        c = i & 0x3F
        v = (FHK[ind] << c) & M64
        vh = (gig | (s2 & (v >> 32))) & M64
        vl = (i | (s1 & v)) & M64
        v = (vl | (vh << 32)) & M64
        hdr[i] = bf[i] ^ ((v >> c) & 0xFF)
        gig = (i >> 32) & 0xFFFFFFFF
    pos = 124 + bsize
    files = []
    for n in range(bsize // 256):
        e = bytes(hdr[n * 256:n * 256 + 264]).ljust(264, b'\0')
        name = e[16:144].split(b'\0')[0].decode('ascii', 'replace')
        usize = struct.unpack_from('<I', e, 63 * 4)[0]
        csize = struct.unpack_from('<I', e, 65 * 4)[0]   # into the next entry, as the original
        files.append((name, pos, csize, usize))
        pos += csize
    return files


def read_entry(f, off, cs, us):
    """The bytes of one file of the archive (offset, packed and unpacked size as read_table gives
    them), or None: damaged, or over 64 MB. Equal sizes = it is stored unpacked."""
    if cs > (64 << 20) or us > (64 << 20):
        return None
    f.seek(off)
    raw = f.read(cs)
    try:
        return zlib.decompress(raw) if cs != us else raw
    except zlib.error:
        return None


def _stem(name):
    """'Dir\\Monza_GP.AIW' -> 'monza_gp'. A layout's .gdb, .aiw and .cam have the same one."""
    return os.path.splitext(os.path.basename(name.replace('\\', '/')))[0].lower()


def gdb_track_name(text, key='trackname'):
    """The value of a line 'TrackName = Monza // comment' of a .gdb's text, '' if there is none.
    key: which line, in small letters."""
    for line in text.splitlines():
        line = line.split('//', 1)[0]
        if '=' not in line:
            continue
        k, v = line.split('=', 1)
        if k.strip(' \t"').lower() == key:
            return v.strip(' \t\r"')
    return ''


def index_archive(path):
    """[(track name, aiw entry, event name)] of one archive: one for each .gdb that has an AI path.
    [] for an archive that is no track, cannot be read or is no MAS 2.90."""
    out = []
    try:
        with open(path, 'rb') as f:
            files = read_table(f)
            if not files:
                return out
            gdbs = [m for m in files if m[0].lower().endswith('.gdb')]
            aiws = [m for m in files if m[0].lower().endswith('.aiw')]
            for g in gdbs:
                aiw = None
                for a in aiws:
                    if _stem(a[0]) == _stem(g[0]):
                        aiw = a
                # other names, but only one of each: they belong together
                if not aiw and len(aiws) == 1 and len(gdbs) == 1:
                    aiw = aiws[0]
                if not aiw:
                    continue
                body = read_entry(f, *g[1:])
                if body is None:
                    continue
                body = body.decode('latin-1')
                name, event = gdb_track_name(body), gdb_track_name(body, 'eventname')
                if name or event:
                    out.append((name, list(aiw), event))
    except OSError:
        pass
    return out


def build_index(locations, cache_dir, progress=None):
    """Every layout under Installed\\Locations: [{track, mas, aiw}]. Archives
    already indexed (same size and write time) come from the cache.
    progress(done, all): while archives that are new are read.
    mas: the archive's path. aiw: its entry as read_table gives it, [name, offset, csize, usize].
    An archive that could not be opened is kept as "no layouts" until its size or date changes."""
    idx_path = os.path.join(cache_dir, 'index.json')
    old = {}
    try:
        with open(idx_path, encoding='utf-8') as f:
            j = json.load(f)
        if j.get('v') == CACHE_VERSION:
            old = j.get('mas', {})
    except (OSError, ValueError):
        pass
    new, changed = {}, False
    found = [os.path.join(root, fn) for root, dirs, files in os.walk(locations) for fn in files if fn.lower().endswith('.mas')]
    for n, p in enumerate(found):
        try:
            st = os.stat(p)
        except OSError:
            continue
        key = os.path.normcase(p)
        o = old.get(key)
        if o and o['size'] == st.st_size and o['mtime'] == st.st_mtime:
            new[key] = o
            continue
        if progress:
            progress(n, len(found))
        new[key] = {'path': p, 'size': st.st_size, 'mtime': st.st_mtime,
                    'layouts': index_archive(p)}
        changed = True
    if changed or set(new) != set(old):
        try:
            os.makedirs(cache_dir, exist_ok=True)
            with open(idx_path, 'w', encoding='utf-8') as f:
                json.dump({'v': CACHE_VERSION, 'mas': new}, f)
        except OSError:
            pass
    return [{'track': name, 'event': event, 'mas': e['path'], 'aiw': aiw}
            for e in new.values() for name, aiw, event in e['layouts']]


def find(track, layouts):
    """The layouts a replay's name belongs to. A replay's "Layout" is the .gdb's
    EventName, one per layout; its TrackName may be shared or be another text
    (Fuji: "Fuji Speedway Endurance" / "Fuji International Speedway")."""
    t = _norm(track)
    return [l for l in layouts if _norm(l['event']) == t] or [l for l in layouts if _norm(l['track']) == t]


# "(a,b" or "(a,b,c" at the start of a value: group 3 is None when there are only two numbers
_NUM = r'\(\s*([-+0-9.eE]+)\s*,\s*([-+0-9.eE]+)(?:\s*,\s*([-+0-9.eE]+))?'


def parse_aiw(text):
    """(loop, sectors, pit): branch 0 and branch 1 waypoints in file order,
    each {x, z (world), px, pz, wl, wr, d}; 'sectors' the loop's wp_score
    sector per point. As TrackAiw.cpp's ParseAiw.
    px, pz: the direction across the road (wp_perp); wl, wr: metres of road to the left and right
    (the first two numbers of wp_width); d: lap distance; s: sector 0, 1 or 2; b: branch. A waypoint without
    a wp_score or of another branch is left out."""
    loop, sectors, pit = [], [], []
    cur = None

    def flush():                # the lines of a waypoint follow its wp_pos: it is complete when the next one begins
        if cur is None or cur.get('s', -1) < 0 or cur.get('b') not in (0, 1):
            return
        if cur['b'] == 0:
            loop.append(cur)
            sectors.append(cur['s'])
        else:
            pit.append(cur)

    for line in text.splitlines():
        l = line.strip().lower()
        if l.startswith('wp_pos=('):
            flush()
            m = re.match(_NUM, l[7:])
            cur = None
            if m and m.group(3) is not None:
                cur = {'x': float(m.group(1)), 'y': float(m.group(2)), 'z': float(m.group(3)),
                       'px': 0.0, 'pz': 0.0, 'wl': 0.0, 'wr': 0.0, 'd': 0.0, 's': -1, 'b': -1}
        elif cur is None:
            continue
        elif l.startswith('wp_perp=('):
            m = re.match(_NUM, l[8:])
            if m and m.group(3) is not None:
                cur['px'], cur['pz'] = float(m.group(1)), float(m.group(3))
        elif l.startswith('wp_width=('):
            m = re.match(_NUM, l[9:])
            if m:
                cur['wl'], cur['wr'] = float(m.group(1)), float(m.group(2))
        elif l.startswith('wp_score=('):
            m = re.match(_NUM, l[9:])
            if m:
                cur['s'], cur['d'] = int(float(m.group(1))), float(m.group(2))
        elif l.startswith('wp_branchid=('):
            try:
                cur['b'] = int(l[13:].split(')')[0].split(',')[0])
            except ValueError:
                pass
    flush()
    return loop, sectors, pit


def map_from_aiw(loop, sectors, pit, game_len):
    """The track map, race['tmap']: a dict.
    points: the AI path as [x, -z] in m, in the order of driving, the point with the smallest lap distance first.
    dist: for each of them the metres from the start line, always rising; length: m; gameLength: rF2's own length if known, else
    length; offset, closed: always 0 and True here (maps made another way need them); extent: [min x, min z,
    max x, max z] of the points; pit: the pit lane, only with more than 4 points.
    road (road_edges) is NOT turned to begin at the start line as points is: it keeps the first waypoint of the file (only a
    path that in_order had to sort begins with the smallest lap distance). So
    metres counted along road['loop'] (moments.Way) have another zero point than dist."""
    loop, sectors, sorted_ = in_order(loop, sectors)
    n = len(loop)
    s1 = s2 = -1                # the points where sector 2 and sector 3 begin, -1 = not known
    for i in range(n):
        prev = sectors[(i + n - 1) % n]
        if sectors[i] == 1 and prev != 1:
            s1 = i
        if sectors[i] == 2 and prev != 2:
            s2 = i
    if sorted_ and sectors[0] == 0 and 1 in sectors and 2 in sectors and sectors.index(1) < sectors.index(2):
        # in the order of the lap: a sector starts at its first point (Castle Combe has single points of
        # another sector in between, which the rule above would take for a start)
        s1, s2 = sectors.index(1), sectors.index(2)
    pts = [(w['x'], -w['z']) for w in loop]
    dist = [w['d'] for w in loop]
    # NormalizeLapDist: smallest distance first, then strictly increasing.
    k = min(range(n), key=lambda i: dist[i])
    if k:
        pts, dist = pts[k:] + pts[:k], dist[k:] + dist[:k]
        s1 = (s1 - k) % n if s1 >= 0 else -1
        s2 = (s2 - k) % n if s2 >= 0 else -1
    for i in range(1, n):
        if dist[i] <= dist[i - 1]:
            dist[i] = dist[i - 1] + 0.01
    close = ((pts[0][0] - pts[-1][0]) ** 2 + (pts[0][1] - pts[-1][1]) ** 2) ** 0.5
    length = (dist[-1] - dist[0]) + close
    xs, zs = [q[0] for q in pts], [q[1] for q in pts]
    m = {
        'points': [[round(x, 2), round(z, 2)] for x, z in pts],
        'dist': [round(v, 2) for v in dist],
        'length': round(length, 2),
        'gameLength': round(game_len or length, 2),
        'offset': 0.0,
        'closed': True,
        'source': 'aiw',
        # Where sectors 2 and 3 start: point index (the overlay's sector
        # marks) and lap distance (the page's DATA.sectors).
        'sectorIdx': [s1, s2],
        'sectors': [round(dist[s1], 1), round(dist[s2], 1)] if s1 >= 0 and s2 >= 0 else None,
        'extent': [round(min(xs), 1), round(min(zs), 1), round(max(xs), 1), round(max(zs), 1)],
    }
    if len(pit) > 4:
        m['pit'] = {'points': [[round(w['x'], 2), round(-w['z'], 2)] for w in pit],
                    'dist': [round(w['d'], 2) for w in pit]}
    m['road'] = road_edges(loop, pit)
    if sorted_:
        m['sorted'] = True                  # the file's points were put in the order of the lap
    return m


def in_order(loop, sectors):
    """(loop, sectors, were they put in order). Some tracks' files have the path in pieces that are not
    in the order of the lap (Castle Combe classic, Mondello, some Nurburgring and Silverstone layouts: the
    lap distance goes back more than once). Ordered by lap distance they are one clean loop: checked
    21 Dec 2026 on the 267 installed layouts, 12 such files, biggest step then at most 1.6 times the usual
    one (700 m jumps before). Left as it is when that does not give a clean loop (6 Nurburgring 'Timing'
    layouts keep 126 m gaps)."""
    n = len(loop)
    if n < 3 or sum(loop[i]['d'] < loop[i - 1]['d'] for i in range(n)) <= 1:
        return loop, sectors, False
    order = sorted(range(n), key=lambda i: loop[i]['d'])
    new = [loop[i] for i in order]
    step = sorted(((new[i]['x'] - new[i - 1]['x']) ** 2 + (new[i]['z'] - new[i - 1]['z']) ** 2) ** 0.5 for i in range(n))
    if step[-1] > 5 * max(step[n // 2], 0.5):         # clean files: at most 4.5 times
        return loop, sectors, False
    return new, [sectors[i] for i in order], True


def road_edges(loop, pit):
    """The road for the radar, as TrackAiw.cpp's ParseAiw fills Road::loop
    and Road::pit: per waypoint, in RAW world (x, z) -- not the map's (x, -z)
    -- [x, z, lx, lz, rx, rz], the edges being wp_pos -/+ wp_perp times the
    wp_width left/right figures (the real road edges, i.e. track limits).
    File order; the loop is closed."""
    def pts(path):
        return [[round(w['x'], 2), round(w['z'], 2),
                 round(w['x'] - w['px'] * w['wl'], 2), round(w['z'] - w['pz'] * w['wl'], 2),
                 round(w['x'] + w['px'] * w['wr'], 2), round(w['z'] + w['pz'] * w['wr'], 2)]
                for w in path]
    return {'loop': pts(loop), 'pit': pts(pit)}


def _norm(s):
    """A track name for comparing: small letters, and any run of spaces and _ as one space."""
    return re.sub(r'[\s_]+', ' ', (s or '').strip().lower())


def prefer(layouts, track_dir):
    """The layouts with the one the replay itself names first: track_dir = (folder, version) of its
    header, e.g. ('LeMans_2018', '2.83') for Installed\\Locations\\LeMans_2018\\2.83. Then the same
    folder in another version, then the rest; the order is kept otherwise. track_dir None: as they are."""
    if not track_dir:
        return list(layouts)
    folder, version = (x.strip().lower() for x in track_dir)

    def rank(l):                     # the last two folders above the archive are the track's folder and its version
        p = os.path.normpath(l['mas']).lower().split(os.sep)
        return 0 if p[-3:-1] == [folder, version] else 1 if folder in p[:-1] else 2
    return sorted(layouts, key=rank)


# the end of the names that rF2 gives its replays, " R1 25", " WU 4" and what may follow: what stands before it is the track
SESSION_IN_NAME = re.compile(r'\s+(P\d+|Q\d+|R\d+|WU)\s+\d+(\s.*)?$', re.I)


def raced(path, rules, aiw, folder, version, layouts=None):
    """(name of the layout, '') of the track a replay was driven on, or ('', why it cannot be told). Never a guess.
    path: the replay. The rest is from its header: the text of the rules, the AI file, the track's folder and version.

    The rules have a line "Layout = ..." for every track the mod ALLOWS. Nearly always that is one, and then it is the
    name. One mod has nine, and some have none: there the file that rF2 loaded tells it, the .aiw,
    looked up in the installed track (the folder alone is not enough: one can hold several layouts). A track that is not
    installed goes by the replay's file name, if that is one of the names in the list.
    layouts: build_index's, for tests; else the installed tracks, and those are only looked at when they are needed."""
    names = {}
    for x in re.findall(r'Layout\s*=\s*"?([^"\r\n]+)', rules):
        names.setdefault(_norm(x), x.strip())
    names.pop('', None)
    if len(names) == 1:
        return next(iter(names.values())), ''
    if layouts is None:
        root = findrf2.find(path, deep=False)
        there = os.path.join(root or '', 'Installed', 'Locations')
        layouts = build_index(there, os.path.join(findrf2.DATA, 'work', 'aiwcache')) if root and os.path.isdir(there) else []
    here = [l for l in prefer(layouts, (folder, version)) if folder and folder.strip().lower() in os.path.normpath(l['mas']).lower().split(os.sep)[:-1]
            and _stem(l['aiw'][0]) == _stem(aiw)]
    for l in here:
        for x in (l['event'], l['track']):
            if x and (not names or _norm(x) in names):
                return names.get(_norm(x), x), ''
    m = SESSION_IN_NAME.search(os.path.splitext(os.path.basename(path))[0])
    x = m.string[:m.start()].strip() if m else ''
    if x and (not names or _norm(x) in names):
        return names.get(_norm(x), x), ''
    return '', 'the replay does not say on which of the %d tracks of its mod it was driven, and its own track (%s, %s) is not installed: no map' % (
        len(names), folder, aiw) if names else 'the replay has no name for its track (%s, %s), and it is not installed: no map' % (folder, aiw)


def load(track, game_len, rf2_root, cache_dir, progress=None, track_dir=None):
    """(map dict, note) or (None, reason). 'track' is the name scoring (or
    the replay) reports; 'game_len' rF2's lap length, 0 = unknown. track_dir: see prefer().
    rf2_root: rF2's folder. note: for the Log, which file it came from. The first call on a PC reads
    the table of every installed track; after that only new ones are read."""
    if not track:
        return None, 'no track name'
    locations = os.path.join(rf2_root or '', 'Installed', 'Locations')
    if not os.path.isdir(locations):
        return None, 'no Installed\\Locations under %s' % rf2_root
    safe = re.sub(r'[^A-Za-z0-9._-]+', '_', track)
    layouts = prefer(find(track, build_index(locations, cache_dir, progress)), track_dir)
    if not layouts:
        return None, 'no installed layout named %r has an AI path' % track
    # the kept map counts only while the same archives, with the same dates, have this layout name
    stamp = sorted([l['mas'], os.path.getmtime(l['mas'])] for l in layouts)
    first = layouts[0]['mas']                 # two replays of one layout name may name different versions:
    cfile = os.path.join(cache_dir, 'map_%s_%d_%s.json' % (       # each has its own file, they do not overwrite each other
        safe, int(round(game_len or 0)), hashlib.sha1(os.path.normpath(first).lower().encode('utf-8', 'replace')).hexdigest()[:8]))
    try:
        with open(cfile, encoding='utf-8') as f:
            j = json.load(f)
        if j.get('v') == MAP_VERSION and j.get('stamp') == stamp and j.get('first') == first:
            return j['map'], j['note'] + ' (cached)'
    except (OSError, ValueError, KeyError):
        pass
    best, best_err, why = None, 1e18, []
    for l in layouts:
        try:
            with open(l['mas'], 'rb') as f:
                body = read_entry(f, *l['aiw'][1:])
        except OSError:
            body = None
        if body is None:
            why.append('could not read %s' % l['aiw'][0])
            continue
        loop, sectors, pit = parse_aiw(body.decode('latin-1'))
        if len(loop) < 20:                    # no real path
            continue
        max_d = max(w['d'] for w in loop)
        err = abs(max_d - game_len) if game_len else 0.0
        if game_len and err > 0.05 * game_len:
            why.append('%s is a %.0f m lap, the game\'s is %.0f m' % (l['aiw'][0], max_d, game_len))
            continue
        if err < best_err:                    # "<": of layouts that are equally good the first one stays, as prefer() ordered them
            best_err = err
            best = (map_from_aiw(loop, sectors, pit, game_len), l, len(pit))
    if not best:
        return None, '; '.join(why) or 'AI path unreadable'
    m, l, npit = best
    note = 'map from the track\'s AI path %s in %s: %d points, %.0f m lap, pit lane %d points' % (
        l['aiw'][0], os.path.basename(l['mas']), len(m['points']), m['length'], npit)
    if m.get('sorted'):
        note += ' (the file has them in pieces: put in the order of the lap)'
    try:
        os.makedirs(cache_dir, exist_ok=True)
        with open(cfile, 'w', encoding='utf-8') as f:
            json.dump({'v': MAP_VERSION, 'stamp': stamp, 'first': first, 'map': m, 'note': note}, f)
    except OSError:
        pass
    return m, note
