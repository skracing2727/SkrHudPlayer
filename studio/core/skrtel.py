"""Reads a .skrtel stint of the SkrTelemetry plugin: one file from getting in the car to getting out.

The file names its own channels, so this reader knows no list of them. Only the header and the places of
the columns are read at first; a column is unpacked when it is asked for (an hour is 45 MB on disk and
1 GB as numbers).

Used by telfiles.py only. Reading and unpacking happen on the thread that asks. ValueError with a text that can be shown =
not such a file, or damaged; OSError = it cannot be opened. The writer is the plugin rF2SkrTelemetry (TelFormat.h and
Telemetry.cpp there); a new channel needs no change here, a new record type is skipped.

Layout: a header of 248 bytes, then records (u32 type, u32 length, body):
    1 CHANNELS  u32 group, u32 count, then 32 bytes name + 12 bytes unit each
    2 SAMPLE    version 1: u32 group, f64 session time, one f32 per channel
    4 COLUMN    version 2: u32 group, channel (0xFFFFFFFF = the group's times), count, bytes unpacked,
                bytes packed, flags; then the packed bytes. Times: f64 each. A channel: count u32 steps
                in the row number, then count f32 values: every channel at its own rate. Flag bit 0: only
                written when it changed, the value holds until the next one. Without it: a straight line.
    3 END
Packed: byte-shuffled, then Windows' own Xpress-Huffman (cabinet.dll).
"""
import ctypes
import os
import struct

import numpy as np

MAGIC = b'SKRTEL\x00\x00'
HDR = struct.Struct('<8sII64s64s32siiq16s40x')      # magic, version, header size, track, car, driver, session number, reserved, start (unix), plugin version
CHANNELS, SAMPLE, END, COLUMN = 1, 2, 3, 4
CAR, SCORING = 1, 2                                 # the groups used here: the car's own (about 100 a second: rF2 calls a plugin no more often), rF2's scoring (5 a second). 3 and 4 are frame times, not used
TIMES = 0xFFFFFFFF                                  # this channel number = the group's own times
COL = struct.Struct('<IIIIII')                      # group, channel, count, bytes unpacked, bytes packed, flags
HOLDS = 1                                           # flag: the value holds until the next one
XPRESS_HUFF = 4                                     # Windows' number for COMPRESS_ALGORITHM_XPRESS_HUFF
_cab = None                                         # cabinet.dll, loaded with the first file that needs it


def _text(raw):
    return raw.split(b'\x00', 1)[0].decode('latin-1', 'replace').strip()


def _api():
    global _cab
    if _cab is None:
        cab = ctypes.WinDLL('cabinet')
        cab.CreateDecompressor.argtypes = [ctypes.c_uint32, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
        cab.Decompress.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_size_t, ctypes.c_void_p, ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t)]
        cab.CloseDecompressor.argtypes = [ctypes.c_void_p]
        _cab = cab
    return _cab


def _unpack(packed, size):
    """`size` bytes from the packed ones. ValueError when Windows does not get exactly that many out of them."""
    api, h, got = _api(), ctypes.c_void_p(), ctypes.c_size_t()
    if not api.CreateDecompressor(XPRESS_HUFF, None, ctypes.byref(h)):
        raise ValueError('Windows cannot unpack this file')
    try:
        try:
            out = np.empty(size, np.uint8)
        except MemoryError:                         # a damaged size asks for more than there is
            raise ValueError('the file is damaged') from None
        if not api.Decompress(h, packed, len(packed), out.ctypes.data, size, ctypes.byref(got)) or got.value != size:
            raise ValueError('the file is damaged')
        return out
    finally:
        api.CloseDecompressor(h)


def header(path):
    """(track, car, driver, plugin version, session number) without reading further."""
    with open(path, 'rb') as f:
        d = f.read(HDR.size)
    if len(d) < HDR.size or d[:8] != MAGIC:
        raise ValueError('not a .skrtel file')
    h = HDR.unpack(d)
    return _text(h[3]), _text(h[4]), _text(h[5]), _text(h[9]), h[6]


class SkrTel:
    """One opened file: its names and where each column is. A column is read each time it is asked for; only the times
    are kept (and of a version 1 file the whole table)."""

    def __init__(self, path):
        self.path = path
        self.track, self.vehicle, self.driver, self.plugin, self.session = header(path)
        self.names = {}                             # group -> [(name, unit)]
        self.cols, self.rows = {}, {}               # version 2: (group, channel) -> (at, count, size, packed, flags); version 1: group -> [at]
        self.complete = False                       # False: cut short, read as far as it goes
        size = os.path.getsize(path)
        # From record to record: only the first bytes of each are read, the values are skipped.
        with open(path, 'rb') as f:
            pos = HDR.unpack(f.read(HDR.size))[2]
            while pos + 8 <= size:
                f.seek(pos)
                b = f.read(8 + COL.size)
                kind, n = struct.unpack_from('<II', b)
                pos += 8
                if pos + n > size:
                    break
                if kind == CHANNELS:
                    f.seek(pos)
                    d = f.read(n)
                    g, k = struct.unpack_from('<II', d)
                    if 8 + k * 44 > n:
                        raise ValueError('the file is damaged')
                    self.names[g] = [(_text(d[8 + i * 44:40 + i * 44]), _text(d[40 + i * 44:52 + i * 44])) for i in range(k)]
                elif kind == SAMPLE:
                    self.rows.setdefault(struct.unpack_from('<I', b, 8)[0], []).append(pos)
                elif kind == COLUMN:
                    g, c, count, raw, packed, flags = COL.unpack_from(b, 8)
                    self.cols[g, c] = (pos + COL.size, count, raw, min(packed, n - COL.size), flags)      # no more than the record holds
                elif kind == END:
                    self.complete = True
                pos += n
        self._tables, self._times = {}, {}          # group -> all rows (version 1); group -> times

    def _raw(self, g, c, width):
        """The unpacked bytes of a column as (elements, width). width: 8 for the times, 4 for a channel. The plugin stores byte 0
        of every element, then byte 1 of every element and so on (it packs better so): the transpose puts them back."""
        at, count, size, packed, flags = self.cols[g, c]
        if not size:
            return np.zeros(0, np.uint8)
        if size != count * 8:                       # both kinds: 8 bytes a value (a f64 time; or a u32 step and a f32)
            raise ValueError('the file is damaged')
        with open(self.path, 'rb') as f:
            f.seek(at)
            return _unpack(f.read(packed), size).reshape(width, -1).T.copy()

    def _table(self, g):
        """Version 1: every row holds every channel."""
        if g not in self._tables:
            dt = np.dtype([('g', '<u4'), ('t', '<f8'), ('v', '<f4', (len(self.names.get(g, ())),))])
            at = self.rows.get(g, [])
            with open(self.path, 'rb') as f:
                buf = np.frombuffer(f.read(), np.uint8)
            at, out = np.asarray(at, np.int64), np.zeros(len(at), dt)
            for i in range(0, len(at), 10000):      # in pieces: the row numbers of all of it would take 1 GB
                out[i:i + 10000] = buf[at[i:i + 10000, None] + np.arange(dt.itemsize)].view(dt).reshape(-1)
            self._tables[g] = out
        return self._tables[g]

    def times(self, g=CAR):
        """The session time of every row of the group. After a restart it can step back."""
        if g not in self._times:
            if (g, TIMES) in self.cols:
                self._times[g] = self._raw(g, TIMES, 8).reshape(-1).view('<f8').astype(float)
            else:
                self._times[g] = self._table(g)['t'].astype(float)
        return self._times[g]

    def has(self, name, g=CAR):
        return any(n == name for n, _ in self.names.get(g, ()))

    def count(self, name, g=CAR):
        """How many values the channel has."""
        c = [n for n, _ in self.names[g]].index(name)
        return self.cols[g, c][1] if (g, c) in self.cols else len(self.rows.get(g, ()))

    def column(self, name, g=CAR):
        """(row numbers, values, holds): the channel as it was written, row i at times(g)[i].
        holds: written when it changed, so the value stays until the next one."""
        c = [n for n, _ in self.names[g]].index(name)
        # version 2: first all the steps in the row number, then all the values
        if (g, c) in self.cols:
            count, flags = self.cols[g, c][1], self.cols[g, c][4]
            if count > len(self.times(g)):
                raise ValueError('the file is damaged')
            b = self._raw(g, c, 4).reshape(-1)
            row = np.cumsum(b[:4 * count].view('<u4').astype(np.int64))
            if count and row[-1] >= len(self.times(g)):
                raise ValueError('the file is damaged')
            return row, b[4 * count:].view('<f4').astype(float), bool(flags & HOLDS)
        if self.cols and (not self.complete or len(self.times(g))):
            raise ValueError('the file is damaged')         # cut short before this column
        v = self._table(g)['v'][:, c].astype(float) if g in self.rows else np.zeros(0)
        return np.arange(len(v)), v, False
