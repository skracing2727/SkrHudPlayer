"""The overlay inside rFactor 2: the same page as in OBS is drawn here out of sight, and each new
picture goes into shared memory, where the plugin rF2SkrInGame.dll picks it up and draws it on the
game's own picture (layout of the memory: rF2SkrInGame/src/Shared.h). rF2 itself is not touched."""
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
HEAD, ROOM = 4096, 3840 * 2160 * 4
SEQ, WIDE, HIGH, BYTES, GAME, DRAWN = 24, 28, 36, 44, 48, 56          # places in Shared.h's Share
FPS = 30

k32 = ctypes.WinDLL('kernel32', use_last_error=True)
k32.CreateFileMappingW.restype = wintypes.HANDLE
k32.CreateFileMappingW.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, wintypes.LPCWSTR]
k32.MapViewOfFile.restype = ctypes.c_void_p
k32.MapViewOfFile.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, ctypes.c_size_t]
k32.UnmapViewOfFile.argtypes = [ctypes.c_void_p]
k32.CloseHandle.argtypes = [wintypes.HANDLE]
k32.GetTickCount64.restype = ctypes.c_uint64


class InGame(QObject):
    """url: the page. wanted(): is there something to show now. size(): (width, height) of the picture."""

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
        if self.view:
            return True
        self.map = k32.CreateFileMappingW(wintypes.HANDLE(-1), None, 4, 0, HEAD + 2 * ROOM, NAME)       # 4 = read and write
        self.at = self.map and k32.MapViewOfFile(self.map, 6, 0, 0, 0)
        if not self.at:
            if self.map:
                k32.CloseHandle(self.map)
            self.map = self.at = None
            return False
        self.mem = np.frombuffer((ctypes.c_ubyte * (HEAD + 2 * ROOM)).from_address(self.at), np.uint8)
        self.seq = self._get('<I', SEQ) + 1             # the plugin may still know the number of the last run
        self._put('<IIII', 0, 0x4F524B53, 1, 0, 0)
        self._put('<I', BYTES, ROOM)
        v = self.view = QWebEngineView()
        v.setAttribute(Qt.WA_DontShowOnScreen)
        v.setWindowFlag(Qt.Tool)
        v.page().setBackgroundColor(Qt.transparent)
        v.settings().setAttribute(QWebEngineSettings.WebAttribute.ShowScrollBars, False)
        self.fit()
        v.load(QUrl(self.url + '?game=1'))
        v.show()
        self.timer.start(1000 // FPS)
        return True

    def stop(self):
        if not self.view:
            return
        self.timer.stop()
        self._put('<I', 8, 0)
        self.view.close()
        self.view.deleteLater()
        self.view = self.mem = None
        k32.UnmapViewOfFile(self.at)
        k32.CloseHandle(self.map)
        self.map = self.at = None

    def _put(self, fmt, o, *v):
        struct.pack_into(fmt, self.mem, o, *v)

    def _get(self, fmt, o):
        return struct.unpack_from(fmt, self.mem, o)[0]

    def fit(self):
        (w, h), k = self.size(), self.view.devicePixelRatioF()
        want = round(w / k), round(h / k)
        if (self.view.width(), self.view.height()) != want:
            self.view.setFixedSize(*want)

    def frame(self):
        show = bool(self.wanted())
        self._put('<Q', 16, k32.GetTickCount64())
        if not show:
            self._put('<I', 8, 0)
            self.timer.setInterval(100)
            return
        t = time.perf_counter()
        self.fit()
        q = self.view.findChild(QQuickWidget)
        im = q.grabFramebuffer() if q else None
        if im is None or im.isNull() or im.width() * im.height() * 4 > ROOM:
            return
        if im.format() != im.Format.Format_RGBA8888_Premultiplied:
            im = im.convertToFormat(im.Format.Format_RGBA8888_Premultiplied)
        w, h = im.width(), im.height()
        new = np.frombuffer(im.constBits(), np.uint8, w * h * 4)
        a = HEAD + self.slot * ROOM
        k = new.size & ~7                      # 8 bytes at a time, and the rest (an odd width times an odd height) one by one
        same = self._get('<I', WIDE + 4 * self.slot) == w and self._get('<I', HIGH + 4 * self.slot) == h and np.array_equal(self.mem[a:a + k].view('<u8'), new[:k].view('<u8')) \
            and np.array_equal(self.mem[a + k:a + new.size], new[k:])
        if not same:
            s = self.slot ^ 1
            self.mem[HEAD + s * ROOM:HEAD + s * ROOM + new.size] = new
            self._put('<I', WIDE + 4 * s, w)
            self._put('<I', HIGH + 4 * s, h)
            self._put('<I', 12, s)
            self.slot, self.seq = s, self.seq % 0xFFFFFFF0 + 1
            self._put('<I', SEQ, self.seq)
        self._put('<I', 8, 1)
        self.took += (time.perf_counter() - t - self.took) * .1
        self.timer.setInterval(max(1000 // FPS, int(self.took * 2500)))      # never more than 40 % of Studio's time

    def seen(self):
        """(width, height of the game's picture, is it being drawn now) or None: no plugin has looked yet."""
        if not self.view or not self._get('<I', GAME):
            return None
        return self._get('<I', GAME), self._get('<I', GAME + 4), k32.GetTickCount64() - self._get('<Q', DRAWN) < 1000
