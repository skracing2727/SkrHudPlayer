# Reads rFactor 2's replay playback position out of the running game.
#
# WHY THIS EXISTS AT ALL: a replay loaded from rF2's own replay browser hands
# a plugin ONE scoring callback and then nothing, so there is no live data to
# follow a replay with. Every other route was tried and measured dead:
#
#   UpdateScoring       one call, then silence (rF2SkrRecorder logs
#                       "1 frames, 0 seconds" for a whole replay session)
#   WantsToViewVehicle  never called during a replay -- so mReplayActive,
#                       mReplayCommand and mReplaySetTime are unreachable
#   shared memory       fed by UpdateScoring, so it goes stale with it
#   REST on :5397       /rest/watch/* populates when a replay LOADS and then
#                       never updates -- a snapshot, not a feed
#   the CEF UI          talks to the game in-process; nothing leaves it
#
# What survives is this: the game keeps its playback clock in memory, and it
# is the SESSION ET -- the very same quantity .skrrec stores as frame 'et'.
# So it needs no calibration, no offset and no alignment step. Confirmed by
# pausing on the green flag: memory read 68.831 where the recording's
# gamePhase goes >=5 at et 68.80, against 0.2s frame spacing.
#
# (Of the REST snapshot two things do stay live in a replay: the car and the
# kind of camera on screen, GET /rest/watch/focus and /rest/watch/activeCamera.
# core/rf2.py reads those.)
#
# It updates at 20Hz, four times finer than the 5Hz data it indexes into, and
# follows play, forward seeks and backward drags alike.
#
# LATER FIND, 2026-10-29: one route was missed. rF2's replay app pushes
# {type: 'replayMetrics', body: {currentReplayPos, ...}} on
# ws://127.0.0.1:5397/websocket/replaymetrics about fourteen times a second,
# paused or playing, and currentReplayPos is this same session ET (within
# 0.06 s of the memory read, through jumps both ways). It needs no
# administrator rights. So it stands in whenever the memory read is refused:
# saying No to the admin prompt no longer costs Follow rF2.
#
# WHAT STUDIO USES OF THIS FILE: only _Metrics, the websocket, through
# rf2.metrics(). Clock and the memory reading are the old player's way; nothing
# in Studio calls them. "python rf2clock.py [--watch]" prints that clock (without
# administrator rights the websocket's). In them "Follow", "the HUD" and "the page" are the old player's.
import base64
import ctypes
import ctypes.wintypes as wt
import json
import os
import socket
import struct
import subprocess
import threading
import time

EXE = 'rFactor2.exe'

# rFactor2.exe + this, as a little-endian double, in seconds.
#
# Found by scanning for three paused positions the replay bar displayed, then
# watching the survivors while it played: 106 of 107 advanced at exactly
# +1.0000/s, because the game mirrors the clock into many structures. 57 of
# them sat inside the exe's own image, which is why a module-relative offset
# works and no pointer chain is needed.
#
# rFactor 2 is no longer updated, so this is expected to stay valid. If it
# ever stops reading sensibly, rescan: the scripts under memscan/ do it in
# about four passes given three paused times off the replay bar.
CLOCK_OFFSET = 0x13B3348

PROCESS_QUERY_INFORMATION = 0x0400
PROCESS_VM_READ = 0x0010

k32 = ctypes.WinDLL('kernel32', use_last_error=True)
psapi = ctypes.WinDLL('psapi', use_last_error=True)
psapi.GetModuleInformation.argtypes = [wt.HANDLE, ctypes.c_void_p,
                                       ctypes.c_void_p, wt.DWORD]
psapi.GetModuleBaseNameW.argtypes = [wt.HANDLE, ctypes.c_void_p,
                                     ctypes.c_wchar_p, wt.DWORD]
psapi.EnumProcessModulesEx.argtypes = [wt.HANDLE, ctypes.c_void_p, wt.DWORD,
                                       ctypes.c_void_p, wt.DWORD]


class _ModInfo(ctypes.Structure):
    _fields_ = [('lpBaseOfDll', ctypes.c_void_p),
                ('SizeOfImage', wt.DWORD),
                ('EntryPoint', ctypes.c_void_p)]


def _find_pid():
    """The rFactor2.exe with the largest working set -- the game itself.

    rF2's UI is Chromium, so there are typically four or five processes of
    this name and the others are CEF children holding nothing useful.
    """
    try:
        out = subprocess.run(
            ['tasklist', '/FI', 'IMAGENAME eq ' + EXE, '/FO', 'CSV', '/NH'],
            capture_output=True, text=True, timeout=5,
            creationflags=0x08000000).stdout          # no console window
    except Exception:
        return None
    best = None
    for line in out.splitlines():
        parts = [p.strip('"') for p in line.split('","')]
        if len(parts) >= 5 and parts[0].lower() == EXE.lower():
            try:
                mem = int(parts[4].replace(',', '').replace('K', '').strip())
                pid = int(parts[1])
            except ValueError:
                continue
            if best is None or mem > best[1]:
                best = (pid, mem)
    return best[0] if best else None


def _module_base(handle, name):
    """The address where this module of the process begins, or None. It has to be looked up
    each time: Windows may load the exe at another address."""
    arr = (ctypes.c_void_p * 2048)()
    need = wt.DWORD()
    if not psapi.EnumProcessModulesEx(handle, arr, ctypes.sizeof(arr),
                                      ctypes.byref(need), 0x03):       # 3 = 32 and 64 bit modules
        return None
    for i in range(need.value // ctypes.sizeof(ctypes.c_void_p)):
        mh = ctypes.c_void_p(arr[i])
        buf = ctypes.create_unicode_buffer(260)
        psapi.GetModuleBaseNameW(handle, mh, buf, 260)
        if buf.value.lower() == name.lower():
            mi = _ModInfo()
            if psapi.GetModuleInformation(handle, mh, ctypes.byref(mi),
                                          ctypes.sizeof(mi)):
                return int(mi.lpBaseOfDll or 0)
    return None


# SILENT is a choice, not a measurement. Shorter: a hitch in rF2 is taken for a load and gives a needless wait of 30 s
# (rf2.wait). Longer: loading the same replay again is more often missed.
SILENT = 10.0       # s without a message after which the next one counts as a replay that was just loaded; a short break in the connection is shorter
LIVE = 3.5          # s after the last message that pos() still has a number: a little longer than the 3.0 s rf2.status() calls live


class _Metrics:
    """The replaymetrics websocket, read on its own thread. pos() is the
    replay time carried forward from the last message at the speed the last
    two showed, so a 14 Hz feed still moves the HUD smoothly at 20.

    A message is {type: 'replayMetrics', body: {currentReplayPos, replayLength,
    replayDriver, lapNumber, speed, gear, ...}}, and the car's data are those of the car on
    camera. rF2 leaves out fields that are empty. It sends nothing before a replay is
    full screen in rF2, and goes on sending while the replay is paused.
    The thread writes the fields one by one without a lock; pos() takes a copy
    of `last` first. Times are time.monotonic()."""

    URL_PATH = '/websocket/replaymetrics'

    def __init__(self, host='127.0.0.1', port=5397):
        self.host, self.port = host, port
        self.last = None              # (monotonic time, replay pos)
        self.body = None              # the whole last message: the car's data
        self.rate = 0.0               # s of replay per s between the last two messages: 1 = normal speed, 0 = paused or just jumped
        self.length = None            # of the replay in the last message, 0 = it had none; None = no message yet
        self.heard = None             # when the last message came (or the reading began); kept when the connection breaks
        self.loaded = None            # when a replay was seen to be loaded; None = it was there before anybody looked
        self.thread = None

    def start(self):
        """Begin to listen (once). `heard` is set now, so that a replay that turns up more than SILENT s
        after Studio's start counts as just loaded, and one that is there already does not."""
        if self.thread is None:
            self.heard = time.monotonic()
            self.thread = threading.Thread(target=self._run, daemon=True)
            self.thread.start()

    def _run(self):
        """The thread: connect, read until it breaks, wait 1 s, again; for ever."""
        while True:
            try:
                self._session()
            except Exception:
                pass
            self.last = None
            time.sleep(1.0)               # rF2 not up yet, or gone: try again

    def _session(self):
        """One connection, from the handshake to its end. A small websocket reader of our own, no
        package is used. It only listens: a ping of the server is not answered, and a message cut into
        several frames is dropped. rF2 sends short whole ones."""
        # the 5 s also hold for every recv below: after 5 s without a message the connection is made anew
        s = socket.create_connection((self.host, self.port), timeout=5)
        try:
            key = base64.b64encode(os.urandom(16)).decode()
            s.sendall(('GET %s HTTP/1.1\r\nHost: %s:%d\r\nUpgrade: websocket\r\n'
                       'Connection: Upgrade\r\nSec-WebSocket-Key: %s\r\n'
                       'Sec-WebSocket-Version: 13\r\n\r\n'
                       % (self.URL_PATH, self.host, self.port, key)).encode())
            buf = b''
            while b'\r\n\r\n' not in buf:
                d = s.recv(4096)
                if not d:
                    return
                buf += d
            head, buf = buf.split(b'\r\n\r\n', 1)
            if b' 101 ' not in head.split(b'\r\n')[0]:      # 101 = switched to websocket
                return
            # A frame: byte 0 = kind in the low 4 bits (1 text, 8 closed), byte 1 = length, where 126 and 127
            # mean that the length follows in 2 or 8 bytes. Frames from a server have no mask.
            while True:
                while len(buf) >= 2:
                    n, o = buf[1] & 127, 2
                    if n == 126:
                        n, o = int.from_bytes(buf[2:4], 'big'), 4
                    elif n == 127:
                        n, o = int.from_bytes(buf[2:10], 'big'), 10
                    if len(buf) < o + n:
                        break
                    op, data, buf = buf[0] & 15, buf[o:o + n], buf[o + n:]
                    if op == 8:
                        return                    # closed by rF2
                    if op == 1:
                        self._message(data)
                d = s.recv(65536)
                if not d:
                    return
                buf += d
        finally:
            s.close()

    def _message(self, data):
        """One message: keeps the clock and the car's data, and sees whether a replay was just loaded.
        That is: the length changed by 1 s or more (also from none to one), or this is the first message
        after more than SILENT s. Not seen: the same replay loaded again within SILENT s."""
        try:
            body = json.loads(data)['body']
            pos = float(body['currentReplayPos'])
        except (ValueError, KeyError, TypeError):
            return
        self.body = body
        now = time.monotonic()
        n = body.get('replayLength') or 0
        if (self.heard is not None and now - self.heard > SILENT) or (n and self.length is not None and abs(n - self.length) >= 1.0):
            self.loaded = now
        self.heard, self.length = now, n
        if self.last is not None and now > self.last[0]:
            r = (pos - self.last[1]) / (now - self.last[0])
            # A jump is not a speed. rF2 runs replays at 0, 1/8, 1 and 4x
            # either way, so anything well past that was a seek.
            # Two messages that arrive together also give a speed far too high,
            # so the rate is 0 till the next one, as if rF2 were paused.
            self.rate = r if abs(r) <= 6.0 else 0.0
        self.last = (now, pos)

    def pos(self):
        """The replay time now (ET, s), or None when the feed has been silent for LIVE s or is not there."""
        last = self.last
        if last is None:
            return None
        age = time.monotonic() - last[0]
        if age >= LIVE:
            return None                   # stale: the feed has stopped
        if age > 1.0:
            return last[1]                # a hitch (a long seek, loading): the last place, not a guess. rf2.status()
        return last[1] + self.rate * age  # calls the feed live for 3.0 s, so there must be a number at least that long


class Clock:
    """Holds the open handle and resolved address across reads.

    Re-resolves by itself when rF2 is closed and reopened, so the HUD can be
    left running across game restarts.
    """

    def __init__(self):
        self.pid = None
        self.handle = None
        self.addr = None
        self.error = None
        self.retry_at = 0.0
        self.metrics = _Metrics()

    def _close(self):
        if self.handle:
            k32.CloseHandle(self.handle)
        self.pid = self.handle = self.addr = None

    def attach(self):
        # An open handle is trusted until a read fails: read() closes it on
        # failure and the next call lands here again. Finding the pid means
        # spawning tasklist, 150 ms a time, and doing that on every one of
        # twenty reads a second held the whole follow poll to six a second
        # and kept a process launch in flight the entire session.
        if self.handle:
            return True
        # While rF2 is not running, don't spawn tasklist twenty times a
        # second either: one look a second is plenty to notice it start.
        now = time.monotonic()
        if now < self.retry_at:
            return False
        self.retry_at = now + 1.0
        pid = _find_pid()
        if pid is None:
            self._close()
            self.error = 'rFactor2.exe is not running'
            return False
        h = k32.OpenProcess(PROCESS_QUERY_INFORMATION | PROCESS_VM_READ,
                            False, pid)
        if not h:
            err = ctypes.get_last_error()
            # 5 is ACCESS_DENIED, and on a normal install it means exactly one
            # thing: rF2 inherited elevation from Steam (Steam self-elevates
            # when its own folder is owned by Administrators), so a non
            # elevated reader cannot touch it. Say so rather than "failed".
            self.error = ('cannot read rFactor2.exe (error %d)%s' % (
                err, ' -- run this elevated, rF2 is running elevated'
                if err == 5 else ''))
            # Not elevated: the websocket clock does the job, and asking
            # again every second meant spawning tasklist every second -- up
            # to 3 s each with rF2 busy, and the page's clock request waited
            # on it: the map's dots froze, then jumped. Look again rarely.
            if err == 5:
                self.retry_at = time.monotonic() + 120.0
            return False
        base = _module_base(h, EXE)
        if not base:
            k32.CloseHandle(h)
            self.error = 'could not resolve the rFactor2.exe module base'
            return False
        self.pid, self.handle = pid, h
        self.addr = base + CLOCK_OFFSET
        self.error = None
        return True

    def read(self):
        """Current replay position in seconds, or None if unavailable."""
        v = self._read_memory()
        if v is not None:
            return v
        # No memory read -- usually no administrator rights. The websocket
        # gives the same clock; it is only started the first time it is
        # needed, so an elevated player never opens it.
        self.metrics.start()
        w = self.metrics.pos()
        if w is not None and 0.0 <= w < 86400.0:
            self.error = None
            return w
        # Both gone. Refused memory on its own is no longer the cause --
        # the feed would have covered it -- so say what is: no replay.
        if self.error and 'error 5' in self.error:
            self.error = 'no replay clock -- is a replay open in rFactor 2?'
        return None

    def telemetry(self):
        """The camera car's gear, revs, speed, pedals, steering and G from
        the same feed, or None. Asking starts the feed even when the memory
        clock is working: the memory has the time and nothing else."""
        self.metrics.start()
        if self.metrics.pos() is None:
            return None
        return self.metrics.body

    def _read_memory(self):
        if not self.attach():
            return None
        buf = ctypes.create_string_buffer(8)
        got = ctypes.c_size_t(0)
        if not k32.ReadProcessMemory(self.handle, ctypes.c_void_p(self.addr),
                                     buf, 8, ctypes.byref(got)) or got.value != 8:
            self._close()                 # stale handle; re-attach next call
            self.error = 'read failed -- rF2 may have closed'
            return None
        v = struct.unpack('<d', buf.raw)[0]
        # A sane session clock. Anything else means the offset no longer
        # points at what we think it does, and silently feeding the HUD a
        # nonsense time would be worse than showing nothing.
        if not (0.0 <= v < 86400.0):
            self.error = 'implausible clock value %r -- offset may be stale' % v
            return None
        self.error = None
        return v


if __name__ == '__main__':
    import sys, time
    c = Clock()
    if '--watch' in sys.argv:
        while True:
            v = c.read()
            print('%10.3f' % v if v is not None else 'n/a  (%s)' % c.error,
                  flush=True)
            time.sleep(0.25)
    else:
        v = c.read()
        print('%.3f s' % v if v is not None else 'unavailable: %s' % c.error)
