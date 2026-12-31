"""The overlay inside rFactor 2: the same page as in OBS is drawn here out of sight, and each new
picture goes into shared memory, where the plugin rF2SkrInGame.dll picks it up and draws it on the
game's own picture (layout of the memory: rF2SkrInGame/src/Shared.h). rF2 itself is not touched.

Made by the Overlay tab while "Show in" is on Game (app/shown.py); all of it runs on the window's thread, because Qt draws there.
A picture is only written when it differs from the last one. If Studio stops, "beat" stops too, and the plugin
takes the picture away by itself after 2 s."""
import ctypes
import os
import struct
import time
from ctypes import wintypes

import numpy as np
from PySide6.QtCore import QObject, Qt, QTimer, QUrl
from PySide6.QtQuickWidgets import QQuickWidget
from PySide6.QtWebEngineCore import QWebEngineSettings
from PySide6.QtWebEngineWidgets import QWebEngineView

NAME = os.environ.get('SKR_INGAME_NAME') or 'Local\\SkrStudioOverlay'      # the variable is for tests
# HEAD: the numbers of Share are in the first 4096 bytes, the two pictures come after them. ROOM: bytes for one picture, 4K at most.
# The memory is this big whatever size is chosen (about 66 MB): a change of size needs no new memory.
HEAD, ROOM = 4096, 3840 * 2160 * 4
SEQ, WIDE, HIGH, BYTES, GAME, DRAWN = 24, 28, 36, 44, 48, 56          # places in Shared.h's Share: seq, w[2], h[2], room, gameW, drawn
# the first five places are written as numbers in the code: 0 magic, 4 version, 8 on, 12 slot, 16 beat.
# Shared.h stops the build when its places move
FPS = 30                          # pictures a second at most

# every type is named: without it ctypes cuts handles and addresses to 32 bits
k32 = ctypes.WinDLL('kernel32', use_last_error=True)
k32.CreateFileMappingW.restype = wintypes.HANDLE
k32.CreateFileMappingW.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, wintypes.LPCWSTR]
k32.MapViewOfFile.restype = ctypes.c_void_p
k32.MapViewOfFile.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, ctypes.c_size_t]
k32.UnmapViewOfFile.argtypes = [ctypes.c_void_p]
k32.CloseHandle.argtypes = [wintypes.HANDLE]
k32.GetTickCount64.restype = ctypes.c_uint64


class InGame(QObject):
    """url: the page. wanted(): is there something to show now. size(): (width, height) of the picture.

    view: the page, drawn but never on the screen; map, at, mem: the shared memory (handle, address, as bytes);
    slot: the one (0 or 1) that holds the picture on show; seq: the number of that picture."""

    def __init__(self, url, wanted, size, parent=None):
        super().__init__(parent)
        self.url, self.wanted, self.size = url, wanted, size
        self.view = self.map = self.at = None
        self.seq = self.slot = 0
        self.took = 0.0                                # seconds one picture takes, smoothed
        self.timer = QTimer(self)
        self.timer.setTimerType(Qt.PreciseTimer)
        self.timer.timeout.connect(self.frame)

    def start(self):
        """Make the memory and the page. False when the memory cannot be made. Nothing if it runs already."""
        if self.view:
            return True
        self.map = k32.CreateFileMappingW(wintypes.HANDLE(-1), None, 4, 0, HEAD + 2 * ROOM, NAME)       # 4 = read and write
        self.at = self.map and k32.MapViewOfFile(self.map, 6, 0, 0, 0)                                  # 6 = read and write
        if not self.at:
            if self.map:
                k32.CloseHandle(self.map)
            self.map = self.at = None
            return False
        self.mem = np.frombuffer((ctypes.c_ubyte * (HEAD + 2 * ROOM)).from_address(self.at), np.uint8)
        # Windows gives the same memory again when the plugin still has the last run's open. The plugin may still
        # know the number of that run: go on from it, or it would take the first new picture for the old one
        self.seq = self._get('<I', SEQ) + 1
        self._put('<IIII', 0, 0x4F524B53, 1, 0, 0)      # 'SKRO', version 1, not shown yet, slot 0
        self._put('<I', BYTES, ROOM)
        v = self.view = QWebEngineView()
        # "shown" but never on the screen: a page that is not shown is not drawn at all
        v.setAttribute(Qt.WA_DontShowOnScreen)
        v.setWindowFlag(Qt.Tool)
        v.page().setBackgroundColor(Qt.transparent)
        v.settings().setAttribute(QWebEngineSettings.WebAttribute.ShowScrollBars, False)
        self.fit()
        # game=1: this page is not counted as OBS (overlayserver.py)
        v.load(QUrl(self.url + '?game=1'))
        v.show()
        self.timer.start(1000 // FPS)
        return True

    def stop(self):
        """Take the picture out of the game and let page and memory go."""
        if not self.view:
            return
        self.timer.stop()
        self._put('<I', 8, 0)                           # on = 0: gone from the game at once, not after the 2 s
        self.view.close()
        self.view.deleteLater()
        self.view = self.mem = None                     # mem first: reading it after the next line would crash Studio
        k32.UnmapViewOfFile(self.at)
        k32.CloseHandle(self.map)
        self.map = self.at = None

    # one or more numbers at place o of the memory, struct's letters: I = 32 bits, Q = 64
    def _put(self, fmt, o, *v):
        struct.pack_into(fmt, self.mem, o, *v)

    def _get(self, fmt, o):
        return struct.unpack_from(fmt, self.mem, o)[0]

    def fit(self):
        """The page as big as the picture must be. Qt counts in units of Windows' scaling (175 % and so on), hence k."""
        (w, h), k = self.size(), self.view.devicePixelRatioF()
        want = round(w / k), round(h / k)
        if (self.view.width(), self.view.height()) != want:
            self.view.setFixedSize(*want)

    def frame(self):
        """Every 1/30 s: the picture as it is now into the memory, if it is a new one."""
        show = bool(self.wanted())
        self._put('<Q', 16, k32.GetTickCount64())
        if not show:
            self._put('<I', 8, 0)
            self.timer.setInterval(100)                 # nothing to show: only look again 10 times a second
            return
        t = time.perf_counter()
        self.fit()
        # Qt draws a web page in a QQuickWidget inside the view: its picture has real transparency. This is how Qt is
        # built inside, not a promise of Qt: look here first when a new PySide6 gives no picture. The "offscreen"
        # Qt of the tests gives an empty one
        q = self.view.findChild(QQuickWidget)
        im = q.grabFramebuffer() if q else None
        if im is None or im.isNull() or im.width() * im.height() * 4 > ROOM:
            return
        if im.format() != im.Format.Format_RGBA8888_Premultiplied:
            im = im.convertToFormat(im.Format.Format_RGBA8888_Premultiplied)
        w, h = im.width(), im.height()
        new = np.frombuffer(im.constBits(), np.uint8, w * h * 4)
        # is it the picture on show already? Then nothing is written, and the plugin need not make a new texture
        a = HEAD + self.slot * ROOM
        k = new.size & ~7                      # 8 bytes at a time, and the rest (an odd width times an odd height) one by one
        same = self._get('<I', WIDE + 4 * self.slot) == w and self._get('<I', HIGH + 4 * self.slot) == h and np.array_equal(self.mem[a:a + k].view('<u8'), new[:k].view('<u8')) \
            and np.array_equal(self.mem[a + k:a + new.size], new[k:])
        if not same:
            # into the other slot, then slot, then seq: the plugin looks at seq before and after it copies, so it
            # never takes half a picture. Do not change this order
            s = self.slot ^ 1
            self.mem[HEAD + s * ROOM:HEAD + s * ROOM + new.size] = new
            self._put('<I', WIDE + 4 * s, w)
            self._put('<I', HIGH + 4 * s, h)
            self._put('<I', 12, s)
            self.slot, self.seq = s, self.seq % 0xFFFFFFF0 + 1       # never 0: that means "no picture yet"
            self._put('<I', SEQ, self.seq)
        self._put('<I', 8, 1)
        # 4K takes about 25 ms, 1080p 6 to 9 (measured 14 Dec 2026): at 4K this makes about 15 pictures a second
        self.took += (time.perf_counter() - t - self.took) * .1
        self.timer.setInterval(max(1000 // FPS, int(self.took * 2500)))      # never more than 40 % of Studio's time

    def seen(self):
        """(width, height of the game's picture, is it being drawn now) or None: no plugin has looked yet.
        now = the plugin drew it within the last second."""
        if not self.view or not self._get('<I', GAME):
            return None
        return self._get('<I', GAME), self._get('<I', GAME + 4), k32.GetTickCount64() - self._get('<Q', DRAWN) < 1000
