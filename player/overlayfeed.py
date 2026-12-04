"""rF2's own broadcast overlay, fed from the same timing as the HUD.

WHY THIS EXISTS. rFactor 2 ships a broadcast overlay of its own (the
net.rfactor2.overlay bundle, served by the game at :5397/overlays/overlays.html
with a control panel at /overlays/controlpanel.html). During a replay it
shows a frozen grid: its timing comes from /rest/watch, which rF2 fills once
when the replay loads and never again. This serves the same pages on another
port and answers the timing parts from the race SkrHudPlayer has open -- the
recording, or the timing rebuilt from the replay -- at rF2's replay clock,
so the official tower, control panel and battle boxes move with the replay
and follow scrubbing. Everything else (the pages, images, the overlay on/off
switches, camera control) goes through to the game untouched -- the
overlay's look and branding included, which rF2 takes from a folder of
its own under rFactor 2/Overlays, picked in its control panel.

Proven by a scratch spike on 2026-10-29 before it was made part of the
player.

  /rest/watch/standings          one entry per car, in rF2's own shape
  /rest/watch/sessionInfo        clock, laps, end time
  /rest/watch/standings/history  every completed lap per car
  /websocket/overlays, /websocket/controlpanel
                                 {type, body} pushes of the three above,
                                 five a second (the history every 2 s)

Each standings entry starts as a copy of rF2's own snapshot entry for that
car, so names, numbers, liveries and the dozens of fields nobody computes
here stay right, and has the moving fields written over it. Without rF2 to
copy from, an entry is built from the roster.

Worked out here because neither source carries them: world position (from
the track map, by lap distance), speed (from how fast the lap distance
moves) and the pit state (ENTERING / STOPPED / EXITING, from speed in the
pit lane). Revs, pedals, gear and the driver box's
speed are not served here at all: the overlay page reads them itself, for
the camera car, from rF2's /websocket/replaymetrics, which _tunnel passes
through untouched.
"""
import base64
import bisect
import hashlib
import http.client
import json
import math
import socket
import struct
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import rf2clock

RF2 = ('127.0.0.1', 5397)
PORT = 5398

FSTAT = {0: 'FSTAT_NONE', 1: 'FSTAT_FINISHED', 2: 'FSTAT_DNF', 3: 'FSTAT_DQ'}
# rF2's numeric game phase, as the names its REST layer uses per vehicle
PHASE = {0: 'BEFORE_SESSION', 1: 'RECON_LAPS', 2: 'GRID_WALK', 3: 'FORMATION',
         4: 'COUNTDOWN', 5: 'GREEN_FLAG', 6: 'FULL_COURSE_YELLOW',
         7: 'SESSION_STOPPED', 8: 'SESSION_OVER', 9: 'PAUSED'}

# A standings entry with nothing in it, in the shape rF2 serves, for a car
# rF2 has no snapshot of (the game closed, or a different replay loaded).
BLANK_ENTRY = {
    'slotID': 0, 'driverName': '', 'vehicleName': '', 'lapsCompleted': 0,
    'sector': 'SECTOR1', 'finishStatus': 'FSTAT_NONE', 'lapDistance': 0.0,
    'pathLateral': 0.0, 'trackEdge': 0.0, 'bestSectorTime1': -1.0,
    'bestSectorTime2': -1.0, 'bestLapTime': -1.0, 'lastSectorTime1': 0.0,
    'lastSectorTime2': 0.0, 'lastLapTime': 0.0, 'currentSectorTime1': -1.0,
    'currentSectorTime2': -1.0, 'pitstops': 0, 'penalties': 0, 'player': False,
    'inControl': 1, 'pitting': False, 'position': 0, 'carClass': '',
    'timeBehindNext': 0.0, 'lapsBehindNext': 0, 'timeBehindLeader': 0.0,
    'lapsBehindLeader': 0, 'lapStartET': 0.0,
    'carPosition': {'type': -1, 'x': 0.0, 'y': 0.0, 'z': 0.0},
    'carVelocity': {'x': 0.0, 'y': 0.0, 'z': 0.0, 'velocity': 0.0},
    'carAcceleration': {'x': 0.0, 'y': 0.0, 'z': 0.0, 'velocity': 0.0},
    'headlights': False, 'pitState': 'NONE', 'serverScored': True,
    'gamePhase': 'GREEN_FLAG', 'qualification': 0, 'timeIntoLap': 0.0,
    'estimatedLapTime': 0.0, 'pitGroup': '', 'flag': 'GREEN',
    'underYellow': False, 'countLapFlag': 'COUNT_LAP_AND_TIME',
    'inGarageStall': False, 'upgradePack': '', 'pitLapDistance': 0.0,
    'bestLapSectorTime1': -1.0, 'bestLapSectorTime2': -1.0, 'steamID': 0,
    'vehicleFilename': '', 'carId': '', 'carNumber': '', 'fullTeamName': '',
    'hasFocus': False, 'fuelFraction': 1.0,
    'attackMode': {'totalCount': 0, 'remainingCount': 0, 'timeRemaining': -1},
    'focus': False, 'drsActive': False,
}
BLANK_SESSION = {
    'trackName': '', 'session': 'RACE1', 'currentEventTime': 0.0,
    'endEventTime': 0.0, 'maximumLaps': 2147483647, 'lapDistance': 0.0,
    'numberOfVehicles': 0, 'gamePhase': 5, 'yellowFlagState': 'NONE',
    'sectorFlag': ['UNKNOWN', 'UNKNOWN', 'UNKNOWN'], 'startLightFrame': 0,
    'numRedLights': 5, 'inRealtime': False, 'playerName': '',
    'playerFileName': 'player', 'darkCloud': 0.0, 'raining': 0.0,
    'ambientTemp': 20.0, 'trackTemp': 20.0,
    'windSpeed': {'x': 0.0, 'y': 0.0, 'z': 0.0, 'velocity': 0.0},
    'minPathWetness': 0.0, 'averagePathWetness': 0.0, 'maxPathWetness': 0.0,
    'gameMode': 'UNKNOWN', 'passwordProtected': False, 'serverPort': 0,
    'maxPlayers': 0, 'serverName': '-none-', 'startEventTime': 0.0,
    'raceCompletion': {},
}


def _rest(path, timeout=0.6):
    try:
        with urllib.request.urlopen('http://%s:%d%s' % (RF2 + (path,)),
                                    timeout=timeout) as r:
            return json.loads(r.read().decode('utf-8', 'replace'))
    except Exception:
        return None


# ------------------------------------------------------------------ data

class Feed:
    def __init__(self, rec, mapdata=None):
        self.frames = rec['frames']
        # A long replay's frames (vcrdecode.Frames) build their dicts on
        # demand: a pass over them is slow and anything written on a car
        # record is lost. For those the laps, speeds and pit states below
        # come from the arrays instead, once, and are looked up by frame.
        self.cols = self.frames.columns() if hasattr(self.frames, 'columns') else None
        self._speed = self._pit = None
        self.ets = self.frames._ets if self.cols is not None else [f['et'] for f in self.frames]
        self.roster = rec['roster']
        self.header = rec['header']
        self.map = mapdata if mapdata and len(mapdata.get('points') or ()) > 8 else None
        # Where the clock starts when it cannot be read: the green flag.
        if self.cols is not None:
            import numpy as np
            g = np.nonzero(self.cols.phase >= 5)[0]
            self.green = float(self.cols.et[g[0]]) if len(g) else (self.ets[0] if self.ets else 0.0)
        else:
            self.green = next((f['et'] for f in self.frames if f['gamePhase'] >= 5),
                              self.ets[0] if self.ets else 0.0)
        if self.cols is not None:
            self._laps_cols()
            self._motion_cols()
        else:
            self._laps()
            self._motion()
        self._tpl = {'at': -1e9, 'standings': {}, 'session': None}
        self._tpl_lock = threading.Lock()

    def _laps(self):
        """Completed laps per car: what the overlay calls standings history."""
        self.history = {}
        prev = {}
        for f in self.frames:
            for c in f['cars']:
                p = prev.get(c['id'])
                if p and c['laps'] > p['laps']:
                    self.history.setdefault(c['id'], []).append({
                        'et': f['et'], 'lap': c['laps'], 'lapTime': c['lastLap'],
                        's1': p['curS1'], 's2': p['curS2'],
                        'position': c['place'], 'pitting': bool(c['inPits']),
                        'finishStatus': c['finishStatus']})
                prev[c['id']] = c
        self.history_ets = {cid: [x['et'] for x in h]
                            for cid, h in self.history.items()}

    def _motion(self):
        """Speed and pit state for every car in every frame, kept on the car
        records as '_speed' and '_pit'. Speed is how fast the lap distance
        moves, centred over the frames either side; the pit state splits a
        visit to the pit lane at the first moment the car stands still."""
        L = next((f['trackLength'] for f in self.frames if f['trackLength'] > 0),
                 (self.map or {}).get('length') or 0.0)
        by_car = {}
        for i, f in enumerate(self.frames):
            for c in f['cars']:
                by_car.setdefault(c['id'], []).append((i, c))
        for seq in by_car.values():
            stopped = False
            for k, (i, c) in enumerate(seq):
                a = seq[max(0, k - 1)]
                b = seq[min(len(seq) - 1, k + 1)]
                dt = self.ets[b[0]] - self.ets[a[0]]
                ds = b[1]['lapDist'] - a[1]['lapDist']
                if L > 0:                       # across the line
                    if ds < -L / 2:
                        ds += L
                    elif ds > L / 2:
                        ds -= L
                v = abs(ds) / dt if dt > 0 else 0.0
                c['_speed'] = v if v < 150.0 else 0.0
                if not c['inPits']:
                    stopped = False
                    c['_pit'] = 'NONE'
                elif c['_speed'] < 0.5:
                    stopped = True
                    c['_pit'] = 'STOPPED'
                else:
                    c['_pit'] = 'EXITING' if stopped else 'ENTERING'

    def _laps_cols(self):
        """_laps from the arrays: every frame holds every car, so a car's
        previous record is its cell in the previous frame."""
        import numpy as np
        c = self.cols
        laps, last, s1, s2 = c.col('laps'), c.col('lastLap'), c.col('curS1'), c.col('curS2')
        place, inp, fs = c.col('place'), c.col('inPits'), c.col('finishStatus')
        ets = self.ets
        self.history = {}
        for ci, cid in enumerate(c.ids):
            up = np.nonzero(laps[1:, ci] > laps[:-1, ci])[0] + 1
            if len(up):
                self.history[cid] = [{
                    'et': ets[i], 'lap': int(laps[i, ci]), 'lapTime': float(last[i, ci]),
                    's1': float(s1[i - 1, ci]), 's2': float(s2[i - 1, ci]),
                    'position': int(place[i, ci]), 'pitting': bool(inp[i, ci]),
                    'finishStatus': int(fs[i, ci])} for i in up.tolist()]
        self.history_ets = {cid: [x['et'] for x in h]
                            for cid, h in self.history.items()}

    def _motion_cols(self):
        """_motion from the arrays: speed (n, nc) and pit state codes
        0 NONE, 1 ENTERING, 2 STOPPED, 3 EXITING, looked up by frame."""
        import numpy as np
        c = self.cols
        n = c.n
        L = c.L if c.L and c.L > 0 else ((self.map or {}).get('length') or 0.0)
        et = np.asarray(self.ets, dtype=np.float64)
        a = np.maximum(np.arange(n) - 1, 0)
        b = np.minimum(np.arange(n) + 1, n - 1)
        dt = (et[b] - et[a])[:, None]
        ld = c.col('lapDist').astype(np.float64)
        ds = ld[b] - ld[a]
        if L > 0:
            ds = np.where(ds < -L / 2, ds + L, np.where(ds > L / 2, ds - L, ds))
        with np.errstate(divide='ignore', invalid='ignore'):
            v = np.where(dt > 0, np.abs(ds) / dt, 0.0)
        v = np.where(v < 150.0, v, 0.0)
        self._speed = v
        inp = c.col('inPits') != 0
        slow = inp & (v < 0.5)
        # A stop earlier in the same pit visit: count the stops so far,
        # less the count at the visit's start.
        cum = np.cumsum(slow, axis=0)
        start = np.zeros_like(cum)
        new_visit = inp.copy()
        new_visit[1:] &= ~inp[:-1]
        # the cumulative count just before each visit starts, carried along it
        before = np.where(new_visit, cum - slow, 0)
        for ci in range(c.nc):
            col = before[:, ci]
            idx = np.nonzero(new_visit[:, ci])[0]
            if len(idx):
                run = np.zeros(n, dtype=cum.dtype)
                run[idx] = col[idx]
                # forward-fill the visit's start count over the visit
                fill = np.maximum.accumulate(np.where(new_visit[:, ci], np.arange(n), 0))
                start[:, ci] = run[fill]
        earlier = (cum - slow - start) > 0
        pit = np.zeros(v.shape, dtype=np.int8)
        pit[inp & ~slow & ~earlier] = 1
        pit[slow] = 2
        pit[inp & ~slow & earlier] = 3
        self._pit = pit

    _PIT_NAMES = ('NONE', 'ENTERING', 'STOPPED', 'EXITING')

    def speed_at(self, fi, c):
        if self._speed is None:
            return c.get('_speed', 0.0)
        return float(self._speed[fi, self.cols.index[c['id']]])

    def pit_at(self, fi, c):
        if self._pit is None:
            return c.get('_pit', 'NONE')
        return self._PIT_NAMES[self._pit[fi, self.cols.index[c['id']]]]

    def place(self, d, lateral):
        """World (x, z) and direction of travel at lap distance d, from the
        track map -- the same placement the HUD's own map uses. None without
        a map."""
        m = self.map
        if not m:
            return None
        pts, dist, length = m['points'], m['dist'], m['length']
        n = len(pts)
        x = ((d + (m.get('offset') or 0.0)) % length + length) % length
        i = max(0, bisect.bisect_right(dist, x) - 1)
        j = (i + 1) % n
        span = (length - dist[i]) if j == 0 else (dist[j] - dist[i])
        t = (x - dist[i]) / span if span > 0 else 0.0
        (ax, az), (bx, bz) = pts[i], pts[j]
        px, pz = ax + (bx - ax) * t, az + (bz - az) * t
        seg = math.hypot(bx - ax, bz - az)
        tx, tz = ((bx - ax) / seg, (bz - az) / seg) if seg > 0 else (0.0, 0.0)
        if lateral:
            px, pz = px - tz * lateral, pz + tx * lateral
        return px, pz, tx, tz

    def templates(self):
        """rF2's own snapshot, re-read every ten seconds: it only changes when
        a replay is loaded, but the game may not have been up at the start."""
        with self._tpl_lock:
            now = time.time()
            if now - self._tpl['at'] > 10.0:
                self._tpl['at'] = now
                st = _rest('/rest/watch/standings')
                si = _rest('/rest/watch/sessionInfo')
                if isinstance(st, list) and st:
                    self._tpl['standings'] = {e.get('slotID'): e for e in st}
                if isinstance(si, dict) and si:
                    self._tpl['session'] = si
            return self._tpl

    def _entry(self, cid, tpl):
        r = self.roster.get(cid) or {}
        e = tpl.get(cid)
        # A snapshot entry for the same slot but another driver is a
        # different race loaded in rF2; its car, number and team are not
        # this driver's.
        if not e or (r.get('driver') and e.get('driverName') != r['driver']):
            e = dict(BLANK_ENTRY, slotID=cid, vehicleName=r.get('vehicle', ''),
                     carClass=r.get('carClass', ''))
        return dict(e)

    def index(self, et):
        return max(0, bisect.bisect_right(self.ets, et) - 1)

    def laps_done(self, cid, et):
        h = self.history.get(cid, [])
        return h[:bisect.bisect_right(self.history_ets.get(cid, []), et)]

    def standings(self, et, focus=None):
        fi = self.index(et)
        f = self.frames[fi]
        tpl = self.templates()['standings']
        out = []
        for c in f['cars']:
            cid = c['id']
            e = self._entry(cid, tpl)
            done = self.laps_done(cid, et)
            last = done[-1] if done else None
            valid = [x for x in done if x['lapTime'] > 0]
            best = min(valid, key=lambda x: x['lapTime']) if valid else None
            if c['curS2'] > 0:
                sector = 'SECTOR3'
            elif c['curS1'] > 0:
                sector = 'SECTOR2'
            else:
                sector = 'SECTOR1'
            v = self.speed_at(fi, c)
            pit_state = self.pit_at(fi, c)
            e.update({
                'slotID': cid,
                'driverName': (self.roster.get(cid) or {}).get('driver', e['driverName']),
                'position': c['place'],
                'lapsCompleted': c['laps'],
                'sector': sector,
                'finishStatus': FSTAT.get(c['finishStatus'], 'FSTAT_NONE'),
                'lapDistance': c['lapDist'],
                'pathLateral': c['lateral'],
                'bestLapTime': c['bestLap'],
                'lastLapTime': c['lastLap'],
                # sector 2 values are cumulative (S1 + S2), as rF2 has them
                'bestSectorTime1': c['bestS1'],
                'bestSectorTime2': c['bestS2'],
                'currentSectorTime1': c['curS1'],
                'currentSectorTime2': c['curS2'],
                # 0 before the first lap, as rF2 has it: the overlay works
                # S3 out as last lap minus last S2, and -1 here made it 1.000
                'lastSectorTime1': last['s1'] if last else 0.0,
                'lastSectorTime2': last['s2'] if last else 0.0,
                'bestLapSectorTime1': best['s1'] if best else -1.0,
                'bestLapSectorTime2': best['s2'] if best else -1.0,
                'pitstops': c['pits'],
                'penalties': c['penalties'],
                'player': bool(c['isPlayer']),
                'pitting': bool(c['inPits']),
                'pitState': pit_state,
                'inGarageStall': bool(c['inPits']) and pit_state == 'STOPPED'
                                 and f['gamePhase'] < 5,
                'timeBehindNext': abs(c['behindNext']),
                'lapsBehindNext': c['lapsBehindNext'],
                'timeBehindLeader': abs(c['behindLeader']),
                'lapsBehindLeader': c['lapsBehindLeader'],
                'lapStartET': c['lapStartET'],
                'timeIntoLap': max(0.0, et - c['lapStartET']),
                'gamePhase': PHASE.get(f['gamePhase'], 'GREEN_FLAG'),
                'qualification': (self.roster.get(cid) or {}).get('startPlace', 0),
                'focus': cid == focus,
                'hasFocus': cid == focus,
            })
            at = self.place(c['lapDist'], c['lateral'])
            if at:
                px, pz, tx, tz = at
                e['carPosition'] = dict(e.get('carPosition') or {}, x=px, z=pz)
                e['carVelocity'] = {'x': tx * v, 'y': 0.0, 'z': tz * v, 'velocity': v}
            else:
                e['carVelocity'] = dict(e.get('carVelocity') or {}, velocity=v)
            out.append(e)
        return out

    def session(self, et):
        f = self.frames[self.index(et)]
        s = dict(self.templates()['session'] or
                 dict(BLANK_SESSION, trackName=self.header.get('track', ''),
                      session='RACE1' if f.get('isRace') else 'PRACTICE1'))
        s.update({'currentEventTime': et, 'endEventTime': f['endET'],
                  'maximumLaps': f['maxLaps'], 'numberOfVehicles': len(f['cars']),
                  'gamePhase': f['gamePhase'],
                  'lapDistance': f['trackLength'] or s.get('lapDistance')})
        return s

    def standings_history(self, et):
        f = self.frames[self.index(et)]
        tpl = self.templates()['standings']
        out = {}
        for c in f['cars']:
            cid = c['id']
            r = self.roster.get(cid) or {}
            base = {'driverName': r.get('driver', ''), 'carClass': r.get('carClass', ''),
                    'vehicleName': self._entry(cid, tpl).get('vehicleName', ''),
                    'slotID': cid}
            laps = [dict(base, position=x['position'], pitting=x['pitting'],
                         finishStatus=FSTAT.get(x['finishStatus'], 'FSTAT_NONE'),
                         sectorTime1=x['s1'], sectorTime2=x['s2'],
                         lapTime=x['lapTime'], totalLaps=x['lap'])
                    for x in self.laps_done(cid, et)]
            out[str(cid)] = laps or [dict(base, position=c['place'], pitting=False,
                                          finishStatus='FSTAT_NONE', sectorTime1=-1.0,
                                          sectorTime2=-1.0, lapTime=-1.0, totalLaps=0)]
        return out


class Clock:
    """rF2's replay clock. When it cannot be read, the last value it gave --
    or the green flag, before it has given any -- so the overlay holds still
    rather than inventing a time; the HUD's own red banner says why."""

    def __init__(self, start):
        self.real = rf2clock.Clock()
        self.last = start
        self.lock = threading.Lock()

    def now(self):
        with self.lock:
            v = self.real.read()
            if v is not None:
                self.last = v
            return self.last


# ------------------------------------------------------------------ server

FEED = None
CLOCK = None
FOCUS = None        # callable: the slot rF2's camera is on, or None


def ws_frame(text):
    data = text.encode('utf-8')
    n = len(data)
    if n < 126:
        head = struct.pack('!BB', 0x81, n)
    elif n < 65536:
        head = struct.pack('!BBH', 0x81, 126, n)
    else:
        head = struct.pack('!BBQ', 0x81, 127, n)
    return head + data


def _focus():
    try:
        return FOCUS() if FOCUS else None
    except Exception:
        return None


class Handler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'

    def log_message(self, fmt, *args):
        pass

    def _json(self, obj):
        body = json.dumps(obj).encode('utf-8')
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Access-Control-Allow-Origin', '*')
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = self.path.split('?')[0]
        if self.headers.get('Upgrade', '').lower() == 'websocket':
            if path in ('/websocket/overlays', '/websocket/controlpanel'):
                return self._push()
            return self._tunnel()
        if path == '/rest/watch/sessionInfo':
            return self._json(FEED.session(CLOCK.now()))
        if path == '/rest/watch/standings':
            return self._json(FEED.standings(CLOCK.now(), _focus()))
        if path == '/rest/watch/standings/history':
            return self._json(FEED.standings_history(CLOCK.now()))
        return self._proxy()

    def do_POST(self):
        self._proxy()

    do_PUT = do_DELETE = do_POST

    def _fetch(self):
        """The game's own answer to this request: (status, reason, headers,
        body), or None with a 502 sent."""
        n = int(self.headers.get('Content-Length') or 0)
        body = self.rfile.read(n) if n else None
        hdrs = {k: v for k, v in self.headers.items()
                if k.lower() not in ('host', 'connection', 'keep-alive',
                                     'accept-encoding')}
        try:
            c = http.client.HTTPConnection(*RF2, timeout=5)
            c.request(self.command, self.path, body=body, headers=hdrs)
            r = c.getresponse()
            return r.status, r.reason, r.getheaders(), r.read()
        except OSError as e:
            self.send_error(502, 'rFactor 2 is not answering on port %d: %s'
                            % (RF2[1], e))
            return None

    def _bytes(self, status, reason, headers, data):
        self.send_response(status, reason)
        for k, v in headers:
            if k.lower() not in ('transfer-encoding', 'connection',
                                 'content-length', 'keep-alive'):
                self.send_header(k, v)
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _proxy(self):
        got = self._fetch()
        if got:
            self._bytes(*got)

    def _push(self):
        """The overlay's own push channel, fed from the race."""
        key = self.headers['Sec-WebSocket-Key']
        acc = base64.b64encode(hashlib.sha1(
            (key + '258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest()).decode()
        self.send_response(101, 'Switching Protocols')
        self.send_header('Upgrade', 'websocket')
        self.send_header('Connection', 'Upgrade')
        self.send_header('Sec-WebSocket-Accept', acc)
        self.end_headers()
        self.wfile.flush()
        sock = self.connection
        n = 0
        try:
            while True:
                et = CLOCK.now()
                sock.sendall(ws_frame(json.dumps(
                    {'type': 'standings', 'body': FEED.standings(et, _focus())})))
                sock.sendall(ws_frame(json.dumps(
                    {'type': 'sessionInfo', 'body': FEED.session(et)})))
                if n % 10 == 0:
                    sock.sendall(ws_frame(json.dumps(
                        {'type': 'standingsHistory',
                         'body': FEED.standings_history(et)})))
                n += 1
                time.sleep(0.2)
        except OSError:
            pass
        self.close_connection = True

    def _tunnel(self):
        """Any other websocket goes to rF2 untouched."""
        try:
            up = socket.create_connection(RF2, timeout=5)
        except OSError:
            self.send_error(502)
            return
        up.settimeout(None)
        raw = self.requestline + '\r\n' + ''.join(
            '%s: %s\r\n' % (k, '%s:%d' % RF2 if k.lower() == 'host' else v)
            for k, v in self.headers.items()) + '\r\n'
        up.sendall(raw.encode('latin-1'))
        down = self.connection
        down.settimeout(None)

        def pump(a, b):
            try:
                while True:
                    d = a.recv(65536)
                    if not d:
                        break
                    b.sendall(d)
            except OSError:
                pass
            for s in (a, b):
                try:
                    s.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

        t = threading.Thread(target=pump, args=(up, down), daemon=True)
        t.start()
        pump(down, up)
        t.join(2)
        self.close_connection = True


def start(rec, mapdata=None, focus=None, port=PORT):
    """Serve the overlay for this race on `port` (or the next free one) and
    return the port. Runs on its own threads until the process ends."""
    global FEED, CLOCK, FOCUS
    FEED = Feed(rec, mapdata)
    CLOCK = Clock(FEED.green)
    FOCUS = focus

    # Exclusive, for the reason exporter.serve gives: on Windows a shared
    # bind lets two players answer on one port.
    class _Server(ThreadingHTTPServer):
        allow_reuse_address = False
        daemon_threads = True

    for attempt in range(20):
        try:
            srv = _Server(('127.0.0.1', port + attempt), Handler)
            break
        except OSError:
            continue
    else:
        return None
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv.server_address[1]
