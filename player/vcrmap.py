"""Build a track outline from an rFactor 2 .Vcr replay file.

WHY THIS EXISTS. The overlay's in-game map loads a TinyPedal SVG, which only
exists for tracks somebody has already generated one for -- a shortcut, not a
source. The replay itself carries world coordinates for every car on every
frame, so the track can be traced from the session being reviewed, for any
track, with nothing installed.

WHAT IS KNOWN ABOUT THE FORMAT (measured, not documented)

  * A .Vcr is a gzip stream. Decompressed it starts with the mod header and
    the driver roster as length-prefixed strings.
  * After that come frames. Each frame holds one 70-byte record per car, in
    car-id order starting at 0, with the car id as the record's first byte
    and the world position as three little-endian floats at offset +46.
  * Frames are VARIABLE length -- the gap between frame starts varies by a
    few hundred bytes -- so frames are found by their shape rather than by
    stepping a stride: five consecutive records whose ids are 0,1,2,3,4.

That last point is the whole trick, and it is why this does not need the
frame format solved. It looks for something only a real frame can look like.

LIMIT: the outline is one car's trajectory, so the replay must contain at
least one full lap for the loop to close. Partial laps give a partial track,
which is reported rather than silently drawn as if complete.
"""
import gzip
import math
import struct

CAR_STRIDE = 70
POS_OFFSET = 46


def load(path):
    with gzip.open(path, 'rb') as f:
        return f.read()


def find_frames(data, ids, start=0x2000, run=5, progress=None):
    """Offsets of frame starts: 'run' consecutive records carrying the first
    'run' slot ids, in order.

    `ids` is the sorted list of slot ids in the session. They are NOT 0..n-1
    in general: a league race keeps the slot numbers of everyone who was
    ever in the server, so a field of 11 can sit at 4,5,8,9,11,13... -- and
    a search for 0,1,2,3,4 then finds nothing but 18 chance hits in a 130 MB
    file. Measured on exactly that race: keyed on the real ids it finds
    20,698 frames at a steady 846-byte spacing (11 cars x 70 + a header).
    """
    ids = list(ids)
    ncars = len(ids)
    frames = []
    o = start
    end = len(data) - CAR_STRIDE * ncars - 64
    if run > ncars:
        run = ncars
    # Only an offset holding the first id can start a frame, and bytes.find
    # jumps to the next one at C speed. Stepping there a byte at a time in
    # Python found the same frames, and took 21 of the 23 seconds this
    # whole build took on a 130 MB replay.
    first = bytes([ids[0]])
    report = 0
    while o < end:
        o = data.find(first, o, end)
        if o < 0:
            break
        if progress and o >= report:
            progress(o / end)
            report = o + (1 << 22)
        ok = True
        for i in range(1, run):
            if data[o + i * CAR_STRIDE] != ids[i]:
                ok = False
                break
        if ok:
            frames.append(o)
            o += CAR_STRIDE * ncars
        else:
            o += 1
    return frames


def car_positions(data, frames, car_index):
    """(x, y, z) for one car across every frame, in time order."""
    out = []
    for f in frames:
        o = f + car_index * CAR_STRIDE
        if o + POS_OFFSET + 12 > len(data):
            break
        x, y, z = struct.unpack_from('<3f', data, o + POS_OFFSET)
        # A record we mis-framed decodes to nonsense; a real position is
        # within a few kilometres of the origin and not NaN.
        if not all(math.isfinite(v) for v in (x, y, z)):
            continue
        if abs(x) > 5000 or abs(y) > 2000 or abs(z) > 5000:
            continue
        out.append((x, y, z))
    return out


def path_length(pts):
    return sum(math.dist(pts[i][:1] + pts[i][2:], pts[i-1][:1] + pts[i-1][2:])
               for i in range(1, len(pts)))


def aligned_cars(data, frames, ids, sample=200):
    """{slot id: record index} for the cars whose id byte is right in
    (almost) every frame. The record index is the car's position among the
    sorted slot ids, which is where its 70 bytes sit inside a frame.

    MEASURED: only the low slots stay at a clean 70-byte stride. Further into
    a frame the records grow -- car 10 and car 20 decode to paths of 17km and
    6.7km for a two-minute race, which is nonsense, while cars 0-5 all agree
    on about 3.1km. So a slot has to EARN trust by having its own id where it
    should be, rather than being assumed to.
    """
    step = max(1, len(frames) // sample)
    checked = frames[::step]
    good = {}
    for i, cid in enumerate(ids):
        hits = sum(1 for f in checked
                   if f + i * CAR_STRIDE < len(data)
                   and data[f + i * CAR_STRIDE] == cid)
        if hits >= len(checked) * 0.98:
            good[cid] = i
    return good


def best_car(data, frames, ids):
    """The longest trajectory among the slots that verified, and which slot
    it came from. Longest, because the track is only fully traced by a car
    that got furthest round it."""
    best, best_len, best_slot = None, -1.0, None
    for cid, idx in aligned_cars(data, frames, ids).items():
        pts = clean(car_positions(data, frames, idx))
        if len(pts) < 20:
            continue
        d = path_length(pts)
        if d > best_len:
            best, best_len, best_slot = pts, d, cid
    return best_slot, best, best_len


def clean(pts, min_step=1.0):
    """Drop repeats (a stationary car on the grid) and single-sample jumps."""
    out = []
    for p in pts:
        if not out:
            out.append(p)
            continue
        if math.dist((p[0], p[2]), (out[-1][0], out[-1][2])) >= min_step:
            out.append(p)
    # A mis-framed record can put one point far away; a real car cannot move
    # 50m between samples at 33Hz.
    kept = [out[0]] if out else []
    for p in out[1:]:
        if math.dist((p[0], p[2]), (kept[-1][0], kept[-1][2])) < 50.0:
            kept.append(p)
    # SPIKES: a point 40m off the line with the path coming straight back.
    # The replay has these -- measured ten of them in one lap at Silverstone,
    # each a near-180-degree reversal -- and once resampled into the outline
    # they are a detour the dots then drive out and back along, which is the
    # "cars move backwards" symptom. A point is a spike when going through
    # it is far longer than going straight from its neighbours. Repeated,
    # because a spike can be two or three samples wide.
    def d2(a, b):
        return math.dist((a[0], a[2]), (b[0], b[2]))

    for _ in range(6):
        if len(kept) < 3:
            break
        pruned = [kept[0]]
        i = 1
        while i < len(kept) - 1:
            dropped = False
            # Try a spike 1, 2 or 3 samples wide (wider ate real corners
            # at Silverstone and the lap stopped closing): the points i..i+w-1 go,
            # when the path through them is far longer than the straight
            # line from the point before to the point after.
            for w in (1, 2, 3):
                j = i + w                      # first point after the spike
                if j >= len(kept):
                    break
                a, c = kept[i - 1], kept[j]
                via = d2(a, kept[i]) + sum(d2(kept[k], kept[k + 1])
                                           for k in range(i, j - 1)) + d2(kept[j - 1], c)
                direct = d2(a, c)
                if via > 3.0 * direct and via - direct > 20.0:
                    i = j
                    dropped = True
                    break
            if dropped:
                continue
            pruned.append(kept[i])
            i += 1
        pruned.append(kept[-1])
        if len(pruned) == len(kept):
            break
        kept = pruned
    return kept


def resample(pts, count=800):
    """Even spacing along the path, and the cumulative distance at each point
    -- which is exactly the lapDist array the placement code needs."""
    if len(pts) < 2:
        return [], []
    cum = [0.0]
    for i in range(1, len(pts)):
        cum.append(cum[-1] + math.dist((pts[i][0], pts[i][2]),
                                       (pts[i-1][0], pts[i-1][2])))
    total = cum[-1]
    if total <= 0:
        return [], []
    step = total / count
    out, dist = [], []
    j = 0
    for k in range(count):
        d = k * step
        while j < len(cum) - 2 and cum[j + 1] < d:
            j += 1
        span = cum[j + 1] - cum[j]
        t = (d - cum[j]) / span if span > 0 else 0.0
        x = pts[j][0] + (pts[j+1][0] - pts[j][0]) * t
        z = pts[j][2] + (pts[j+1][2] - pts[j][2]) * t
        out.append((x, z))
        dist.append(d)
    return out, dist


def one_lap(pts, track_length):
    """Cut a trajectory down to a single CLOSED lap.

    A car's path through a replay is not one lap -- it is however far that car
    got, measured here at 1.3 and 2.7 laps. Using all of it makes the outline
    double back on itself and stretches the distance scale, so lap distances
    from the recording land at a fraction of the right place.

    Cutting at a raw distance is worse than it sounds, though: the cut lands
    wherever it lands, usually mid-corner, and the outline is left visibly
    open. So the lap is closed GEOMETRICALLY -- the end is the point where the
    car came back closest to where it started. That gives a loop that actually
    joins up, and a length that is the real driven lap rather than a nominal
    one. rF2's own track length is used only to say roughly where to look.
    """
    if len(pts) < 8:
        return pts, False, 0.0
    cum = [0.0]
    for i in range(1, len(pts)):
        cum.append(cum[-1] + math.dist((pts[i][0], pts[i][2]),
                                       (pts[i-1][0], pts[i-1][2])))
    total = cum[-1]
    L = track_length if track_length and track_length > 0 else total
    if total < L * 0.75:
        return pts, False, total       # never completed a lap; keep it all

    # Look for the return anywhere from a bit over half a lap to well past
    # one, which is wide enough to cope with the driven line being longer
    # than the centreline and with rF2's length being approximate.
    lo = next((i for i, d in enumerate(cum) if d >= L * 0.6), 1)
    hi = next((i for i, d in enumerate(cum) if d >= L * 1.6), len(pts) - 1)
    best, best_d = None, None
    for i in range(lo, max(lo + 1, hi)):
        d = math.dist((pts[i][0], pts[i][2]), (pts[0][0], pts[0][2]))
        if best_d is None or d < best_d:
            best, best_d = i, d
    if best is None:
        return pts, False, total
    return pts[:best + 1], True, cum[best]


def _project(poly, dist, x, z):
    """Arc distance of the nearest point on the loop to (x, z)."""
    best, best_d = 0.0, None
    for i, (px, pz) in enumerate(poly):
        d = (px - x) ** 2 + (pz - z) ** 2
        if best_d is None or d < best_d:
            best, best_d = dist[i], d
    return best


def find_offset(data, frames, poly, dist, length, ref, ids):
    """Where on the traced loop the start/finish line falls.

    The trace begins wherever the chosen car was sitting when the replay
    started, so its zero is meaningless -- lap distances from the recording
    would be rotated by an arbitrary amount all the way round the circuit.

    There is no timestamp shared between the two files to line them up with,
    so this matches on SHAPE instead: for a candidate replay frame, every car
    whose lap distance the recording knows is projected onto the loop, and the
    difference between where it is and where its lap distance says it should
    be is one estimate of the offset. Cars agreeing with each other is the
    signal -- the frame whose estimates agree most closely is the frame that
    actually corresponds, and their consensus is the offset. Angles are
    averaged as vectors because the quantity wraps.
    """
    # {slot id: record index}, for the cars the recording has a lap distance for
    slots = {c: i for c, i in aligned_cars(data, frames, ids).items() if c in ref}
    if len(slots) < 3 or length <= 0:
        return 0.0, None

    step = max(1, len(frames) // 120)
    best = None
    for fi in range(0, len(frames), step):
        sx = sy = 0.0
        n = 0
        for c, idx in slots.items():
            o = frames[fi] + idx * CAR_STRIDE
            if o + POS_OFFSET + 12 > len(data):
                continue
            x, y, z = struct.unpack_from('<3f', data, o + POS_OFFSET)
            if not all(math.isfinite(v) for v in (x, y, z)):
                continue
            if abs(x) > 5000 or abs(z) > 5000:
                continue
            a = (_project(poly, dist, x, z) - ref[c]) / length * 2 * math.pi
            sx += math.cos(a)
            sy += math.sin(a)
            n += 1
        if n < 3:
            continue
        # The length of the mean vector IS the agreement: 1.0 is unanimous,
        # near 0 means the cars point every which way and this frame is not
        # the one.
        agree = math.hypot(sx, sy) / n
        if best is None or agree > best[0]:
            best = (agree, math.atan2(sy, sx) / (2 * math.pi) * length, fi)
    if not best or best[0] < 0.75:
        return 0.0, (best[0] if best else 0.0)
    return best[1] % length, best[0]


# ---------------------------------------------------------------- paired map
#
# The right way to build the map, and the one used whenever a recording is
# available. Everything above this line infers the track from ONE car's path
# and then has to guess two things it cannot measure: how long the lap really
# is, and where on the traced loop the start/finish line falls. Both guesses
# were wrong in practice -- the loop came out 20% long and the start/finish
# estimate swung across the whole lap while reporting perfect confidence.
#
# Neither needs guessing. The replay knows where every car IS; the recording
# knows every car's LAP DISTANCE at the same moment. Line the two files up in
# time and each car in each frame becomes one (lap distance, position)
# sample -- thousands of them, covering the whole circuit. That is precisely
# the table TinyPedal's SVG ships and the driving HUD reads, except measured
# from this race rather than taken on trust.
#
# Scale and start/finish are then correct BY CONSTRUCTION, not fitted.


def _xz(data, frames, fi, car):
    o = frames[fi] + car * CAR_STRIDE
    if o + POS_OFFSET + 12 > len(data):
        return None
    x, y, z = struct.unpack_from('<3f', data, o + POS_OFFSET)
    if not all(math.isfinite(v) for v in (x, y, z)):
        return None
    if abs(x) > 5000 or abs(z) > 5000:
        return None
    return (x, z)


def _samples(data, vframes, slots, rec_frames, et0, a, b, every, strict=True):
    """(lap distance, x, z) for every car in every `every`th recording frame
    at alignment (a, b). While SEARCHING for the alignment (strict) a frame
    that lands outside the replay rejects the candidate outright; once it
    is chosen, the recording simply outliving the replay by a few seconds
    -- the recorder stops at the flag, the replay at the end of the session,
    and the two never agree exactly -- must not throw the whole map away."""
    out = []
    missed = 0
    # Even while searching, a FEW frames past the replay's end are not a
    # reason to reject the candidate: the recorder runs on past the flag
    # for a while, so at the TRUE frame rate the tail of the recording
    # always lands past the end of the replay. Rejecting every candidate
    # that does so leaves only rates too slow to reach the end, and the
    # search then settles on one of those -- measured as a 356 m fit on a
    # 13 fps replay whose right rate was rejected outright.
    allowed = (len(rec_frames) // every) * 0.05 if strict else None
    for k in range(0, len(rec_frames), every):
        f = rec_frames[k]
        fi = int(round(a + b * (f['et'] - et0)))
        if not (0 <= fi < len(vframes)):
            missed += 1
            if strict and missed > allowed:
                return None
            continue
        for c in f['cars']:
            # A car in the pit lane is not on the racing line, and would drag
            # the outline into the pits.
            if c['id'] in slots and not c['inPits']:
                p = _xz(data, vframes, fi, slots[c['id']])
                if p:
                    out.append((c['lapDist'], p[0], p[1]))
    return out


def _tightness(samples):
    """How well a candidate alignment threads its samples along a track.

    Sorted by lap distance, correctly aligned samples run round the circuit in
    order, each a few metres from the last. A wrong alignment pairs lap
    distances with positions from the wrong moment, and the same sort jumps
    all over the map. Measured as the mean step, so LOWER is better -- on the
    file this was written against the true alignment scored 6.7m against a
    median of 84m, and a margin that wide is what makes the minimum
    trustworthy rather than lucky.
    """
    if not samples or len(samples) < 200:
        return None
    s = sorted(samples)
    return sum(math.dist(s[i][1:], s[i - 1][1:])
               for i in range(1, len(s))) / len(s)


def align(data, vframes, slots, rec_frames):
    """(score, vcr frame at recording start, vcr frames per second)."""
    et0 = rec_frames[0]['et']
    every = max(1, len(rec_frames) // 60)

    def sc(a, b):
        return _tightness(_samples(data, vframes, slots, rec_frames,
                                   et0, a, b, every))

    best = None
    for i in range(8, 101):                    # 4 to 50 fps, coarsely
        r = sc(0, i * 0.5)
        if r is not None and (best is None or r < best[0]):
            best = (r, 0, i * 0.5)
    if not best:
        return None

    # HOW FINE THE RATE HAS TO BE. The rate is multiplied by the length of
    # the recording, so an error in it accumulates: on a three minute file a
    # step of 0.05 fps is worth a few frames and does no harm, but over
    # twenty-six minutes the same step is EIGHTY frames -- several seconds of
    # drift by the end, which smears every position and turns a straight into
    # a squiggle. It was invisible on short files for exactly that reason.
    #
    # So the search keeps halving its step until a whole run of the recording
    # is worth less than one replay frame, rather than stopping at a fixed
    # resolution that only suits short races.
    span = max(1.0, rec_frames[-1]['et'] - et0)
    finest = 0.5 / span                       # half a frame across the file
    step_b, step_a = 0.25, 40
    while step_b > finest or step_a >= 1:
        improved = True
        while improved:
            improved = False
            for db in (-step_b, 0, step_b):
                for da in (-step_a, 0, step_a):
                    if db == 0 and da == 0:
                        continue
                    b = best[2] + db
                    a = best[1] + da
                    if b <= 0 or a < 0:
                        continue
                    r = sc(a, b)
                    if r is not None and r < best[0]:
                        best = (r, a, b)
                        improved = True
        step_b = max(step_b / 2.0, finest) if step_b > finest else 0.0
        step_a = step_a // 2
        if step_b == 0.0 and step_a < 1:
            break
    return best


def paired_map(data, vframes, ids, rec_frames, track_length, bins=720):
    """The outline, measured rather than inferred. (None, why) on failure."""
    slots = aligned_cars(data, vframes, ids)        # {slot id: record index}
    if len(slots) < 3 or not track_length or track_length <= 0:
        return None, 'not enough verified cars in the replay'

    best = align(data, vframes, slots, rec_frames)
    if not best:
        return None, 'could not line the replay up with the recording'
    score, a, b = best

    pts = _samples(data, vframes, slots, rec_frames,
                   rec_frames[0]['et'], a, b, 1, strict=False)
    if not pts:
        return None, 'no usable samples at the chosen alignment'
    m, err = _outline(pts, track_length, bins)
    if m:
        m.update(source='paired', fit=round(score, 2), fps=round(b, 2),
                 frames=len(vframes))
    return m, err


def timed_map(path, rec_frames, track_length, bins=720):
    """The paired map, lined up by TIME rather than by frame count. The
    replay's own ticks are stamped with the session clock -- the same
    clock as the recording's 'et' -- so each recording frame finds its
    replay positions directly, with nothing to fit. The frame-count way
    assumes the replay ticks at one steady rate, which a long online race
    does not (Lausitzring, 1 h: 123 m of misfit, against 4 m this way)."""
    import bisect
    import vcrdecode
    if not rec_frames or not track_length or track_length <= 0:
        return None, 'no recording to pair with'
    d = vcrdecode.load(path)
    info, start = vcrdecode.parse_header(d)
    pos = vcrdecode.read_stream(d, start, set(info['roster']))['pos']
    del d
    ts = {c: [p[0] for p in v] for c, v in pos.items()}

    def at(c, t):
        v = pos.get(c)
        if not v:
            return None
        i = bisect.bisect_left(ts[c], t)
        if i <= 0 or i >= len(v):
            return None
        p0, p1 = v[i - 1], v[i]
        if p1[0] - p0[0] > 1.0:
            return None
        k = (t - p0[0]) / (p1[0] - p0[0])
        return (p0[1] + (p1[1] - p0[1]) * k, p0[3] + (p1[3] - p0[3]) * k)

    pts, runs, cur = [], [], {}       # cur/runs: the pit lane visits
    for f in rec_frames:
        for c in f['cars']:
            p = at(c['id'], f['et'])
            if p:
                vcrdecode._pit_collect(f['et'], c['id'], bool(c['inPits']),
                                       (p[0], p[1], c['lapDist']), cur, runs)
            if c['inPits']:
                continue
            if p:
                pts.append((c['lapDist'], p[0], p[1]))
    if len(pts) < 500:
        return None, 'the replay and the recording share too little time'
    step = max(1, len(pts) // 4000)
    fit = _tightness(pts[::step])
    m, err = _outline(pts, track_length, bins)
    if m:
        m.update(source='paired', fit=round(fit or 0.0, 2), fps=0.0,
                 frames=len(rec_frames), timed=True,
                 pit=vcrdecode.pit_trace(vcrdecode._pit_runs_done(cur, runs),
                                         track=m['points']))
    return m, err


def _outline(pts, track_length, bins):
    """The outline from (lap distance, x, z) samples."""
    # Bin by lap distance and take the MEDIAN, not the mean: cars run side by
    # side and take different lines, and the average of two lines through a
    # corner sits off the inside of it where no car ever went.
    step = track_length / bins
    buckets = [[] for _ in range(bins)]
    for d, x, z in pts:
        buckets[int(d / step) % bins].append((x, z))
    poly = [None] * bins
    for i, bk in enumerate(buckets):
        if bk:
            xs = sorted(q[0] for q in bk)[len(bk) // 2]
            zs = sorted(q[1] for q in bk)[len(bk) // 2]
            poly[i] = (xs, zs)

    have = [i for i, q in enumerate(poly) if q]
    if len(have) < bins * 0.5:
        return None, 'cars only covered %d%% of the lap' % (len(have) * 100 // bins)

    # Bridge the stretches nobody drove past, wrapping around the loop.
    for i in range(bins):
        if poly[i]:
            continue
        before = [j for j in have if j <= i]
        after = [j for j in have if j >= i]
        lo = max(before) if before else have[-1] - bins
        hi = min(after) if after else have[0] + bins
        span = (hi - lo) or 1
        t = (i - lo) / float(span)
        A, B = poly[lo % bins], poly[hi % bins]
        poly[i] = (A[0] + (B[0] - A[0]) * t, A[1] + (B[1] - A[1]) * t)

    # A light smooth: each bin holds only a handful of samples, so the raw
    # median walk is a little ragged at this spacing.
    sm = []
    for i in range(bins):
        w = [poly[(i + k) % bins] for k in (-2, -1, 0, 1, 2)]
        sm.append((sum(q[0] for q in w) / 5.0, sum(q[1] for q in w) / 5.0))

    return {
        'points': [[round(x, 2), round(z, 2)] for x, z in sm],
        'dist': [round(i * step, 2) for i in range(bins)],
        'length': round(track_length, 2),
        'offset': 0.0,          # already measured against real lap distance
        'closed': True,
        'coverage': round(len(have) * 100.0 / bins, 1),
        'samples': len(pts),
        'extent': [round(min(q[0] for q in sm), 1), round(min(q[1] for q in sm), 1),
                   round(max(q[0] for q in sm), 1), round(max(q[1] for q in sm), 1)],
    }, None


def build(path, ncars, track_length=None, ref_lapdist=None, rec_frames=None,
          ids=None, progress=None):
    """Returns a dict with the outline, or None with a reason on failure.

    `ids`: the session's slot ids (the recording's roster keys). Without
    them the slots are assumed to be 0..ncars-1, which only holds for a
    session nobody ever left.
    """
    data = load(path)
    ids = sorted(int(i) for i in ids) if ids else list(range(ncars))
    frames = find_frames(data, ids, progress=progress)
    if len(frames) < 10:
        return None, 'only %d frames found -- the record layout did not match' % len(frames)

    # Measured beats inferred. With the recording in hand the map comes from
    # real (lap distance, position) pairs and needs no guesses at all; the
    # single-car trace below is the fallback for when that is not possible.
    if rec_frames and len(rec_frames) > 20 and track_length:
        # By time first: exact whenever the replay's clock is the session's.
        try:
            m, err = timed_map(path, rec_frames, track_length)
        except Exception:
            m = None
        if m and m['fit'] <= 25.0:
            return m, None
        m, err = paired_map(data, frames, ids, rec_frames, track_length)
        # A paired map is only as good as its alignment. The fit is how far
        # cars at the same lap distance sit from each other, in metres: a
        # few metres is different racing lines, hundreds is a replay lined
        # up with the wrong seconds of the recording, and an outline drawn
        # from that is a scribble. The single-car trace below cannot be
        # misaligned, so it is the better answer whenever the fit is loose.
        if m and m['fit'] <= 25.0:
            return m, None

    slot, pts, travelled = best_car(data, frames, ids)
    if not pts:
        return None, 'no usable car trajectory in %d frames' % len(frames)

    pts = clean(pts)
    pts, trimmed, _lap = one_lap(pts, track_length)
    poly, dist = resample(pts)
    if len(poly) < 20:
        return None, 'trajectory too short to trace a track'

    xs = [p[0] for p in poly]
    zs = [p[1] for p in poly]
    gap = math.dist(poly[0], poly[-1])
    closed = gap < max(30.0, dist[-1] * 0.02)
    traced = dist[-1] + gap

    # The driven line is LONGER than the track length rF2 quotes -- measured
    # at 8% here -- because a car does not drive the centreline. Left alone,
    # a lap distance of 0..2838 would only ever reach 92% of the way round a
    # 3071m loop and then wrap early, so the distances are restated on rF2's
    # scale. The points do not move; only what each one is labelled changes.
    length = traced
    if track_length and track_length > 0 and traced > 0:
        k = track_length / traced
        dist = [d * k for d in dist]
        length = track_length

    offset, agree = 0.0, None
    if ref_lapdist:
        offset, agree = find_offset(data, frames, poly, dist, length,
                                    ref_lapdist, ids)

    return {
        'points': [[round(x, 2), round(z, 2)] for x, z in poly],
        'dist': [round(d, 2) for d in dist],
        'length': round(length, 2),
        # Added to every lap distance before placing a car, to bring the
        # trace's arbitrary zero onto the start/finish line.
        'offset': round(offset, 2),
        'agree': round(agree, 3) if agree is not None else None,
        'traced': round(traced, 2),
        'closed': closed,
        'trimmed': trimmed,
        # Which car slot this path came from. The caller needs it to work out
        # WHERE ON THE PATH the start/finish line is: the trajectory begins
        # wherever that car happened to be when the replay started, not at
        # the line, so lap distances have to be rotated to match.
        'carSlot': slot,
        'frames': len(frames),
        'extent': [round(min(xs), 1), round(min(zs), 1),
                   round(max(xs), 1), round(max(zs), 1)],
    }, None
