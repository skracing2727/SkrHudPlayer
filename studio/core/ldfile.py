"""Reads a MoTeC .ld log as rFactor 2's data plugin (MotecPlugin) writes it.

Layout: the word at offset 8 points at the first channel's description; each names the next one, where its
values are, how many, at what rate and how the stored numbers become units:
    value = raw * mul / (scale * 10**dec) + shift          (the shift is not scaled)
Value i of a channel belongs to i / rate seconds after the log began: the file knows no session time.
Only the descriptions are read at first; a channel is read when it is asked for.

Used by telfiles.py only. rF2 declares 97 channels and leaves about 25 of them at one value all the time (downforce, tyre
load, oil and water temperature, clutch ..., which ones depends on the car); this reader gives them as they are.
ValueError with a text that can be shown = not such a file, or damaged.
"""
import os
import struct

import numpy as np

# The first 32 bytes of a channel's description (124 bytes, the name at 32, the unit at 72): the one before, the next one, where
# the values are, how many, not used, kind of number, its size in bytes, values a second, shift, mul, scale, dec.
DESC = struct.Struct('<IIIIHHHHhhhh')
# (kind, size) -> how numpy reads it. Kind 7 is a float and is used as it is, the others are whole numbers with a formula.
TYPES = {(0x07, 4): '<f4', (0x07, 2): '<f2', (0, 2): '<i2', (3, 2): '<i2', (5, 2): '<i2', (0, 4): '<i4', (3, 4): '<i4', (5, 4): '<i4'}
LINE = 100                # the beacon's marker at the start/finish line (56: a sector line)
DEGREE = 111132.9         # rF2 writes the car's world position in metres as degrees: x = longitude * this, z = latitude * this.
                          # Measured on 4 stints that were logged by both plugins: 0.003 m apart


def _text(raw):
    return raw.split(b'\x00', 1)[0].decode('latin-1', 'replace').strip()


class LdFile:
    """One log. date, time, driver, vehicle, track: as text from the head. rF2 leaves the vehicle empty."""

    def __init__(self, path):
        self.path = path
        self.channels = {}                          # name -> (unit, rate, count, at, type, (mul, scale, dec, shift))
        size = os.path.getsize(path)
        with open(path, 'rb') as f:
            d = f.read(0x200)
            if len(d) < 0x200 or d[:4] != b'\x40\x00\x00\x00':
                raise ValueError('not a MoTeC .ld file')
            self.date, self.time = _text(d[0x5e:0x6e]), _text(d[0x7e:0x8e])
            self.driver, self.vehicle, self.track = _text(d[0x9e:0xde]), _text(d[0xde:0x11e]), _text(d[0x15e:0x19e])
            at, seen = struct.unpack_from('<I', d, 8)[0], set()      # seen: a damaged chain can run in a circle
            while at and at not in seen and at + 124 <= size:
                seen.add(at)
                f.seek(at)
                b = f.read(124)
                _, at, ptr, n, _, da, dt, rate, shift, mul, scale, dec = DESC.unpack_from(b)
                ty = TYPES.get((da, dt))
                if ty and rate and ptr + n * dt <= size:
                    self.channels[_text(b[32:64])] = (_text(b[72:84]), rate, n, ptr, ty, None if da == 0x07 else (mul, scale or 1, dec, shift))

    def values(self, name):
        """Every value of the channel in its unit, float64; value i at i / rate(name) seconds."""
        _, _, n, ptr, ty, how = self.channels[name]
        with open(self.path, 'rb') as f:
            f.seek(ptr)
            v = np.fromfile(f, ty, n).astype(float)
        if how is None:
            return v
        if abs(how[2]) > 30:                        # no unit needs that; 10 ** it would not fit a number
            raise ValueError('the file is damaged')
        return v * how[0] / (how[1] * 10.0 ** how[2]) + how[3]

    def rate(self, name):
        """Values a second."""
        return self.channels[name][1]

    @property
    def duration(self):
        """Seconds. Without the beacon: a restart can leave one of 50 days in it."""
        return max((c[2] / c[1] for n, c in self.channels.items() if n != 'Beacon'), default=0.0)

    def crossings(self):
        """When the car crossed the start/finish line, seconds after the log began, up to 0.2 s late: the
        beacon is a packet of four values (-8192, a counter, a time, the marker) in a channel of 5 a second."""
        if 'Beacon' not in self.channels:
            return np.zeros(0)
        rate = self.channels['Beacon'][1]
        d = self.values('Beacon')[:int(self.duration * rate) + 4]      # not past the end of the other channels, see duration
        # -8192 begins a packet, but the counter or the time after it can be -8192 too: then it is not a new one
        i = np.flatnonzero(d == -8192)
        i = i[(i + 3 < len(d)) & ((i == 0) | (d[i - 1] != -8192))]
        return i[d[i + 3] == LINE] / float(rate)
