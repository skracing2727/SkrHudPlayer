"""The two pictures of the Race director tab: the road from above with the cars on it (Above), and the graphs under it (Graphs). Both draw one
incidents.Scene and share one moment, `now`. They only draw and tell (the signal moved); app/incidents_tab.py has the rest.

THE PICTURE FROM ABOVE is turned so that the cars go to the right, and it is not mirrored: what is left for the driver is up. (The map on the Corners tab has
y upwards, which mirrors rF2's world unless the user flips it.) At each car's line two ribbons: throttle green on the driver's left, brake red on the driver's right,
the wider the more the pedal is pressed. So they never cover each other, and the line itself keeps the colour of the car. The boxes have the
assumed size of the cars. Where the replay has no record the line stops.

COLOURS. The car, not its place in a list, has the colour; every car also has its name beside it. The three were checked against each other for colour-blind eyes on
this background (31 Dec 2026), as lines can cross; from the fourth car on they are grey. No car is green or red: those are the pedals."""
import math

import numpy as np
from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath, QPen, QPolygonF
from PySide6.QtWidgets import QSizePolicy, QWidget

BACK, ROAD, EDGE, GRID, INK, DIM = (QColor(c) for c in ('#15181e', '#262b33', '#8b93a1', '#2c313a', '#e6e8ec', '#9aa3b2'))
CARS = [QColor(c) for c in ('#3987e5', '#c98500', '#d55181')]
OTHER, GAS, STOP, MARK = QColor('#7d8593'), QColor('#2fbf71'), QColor('#ff4d4d'), QColor('#ffffff')
EVERY = .5            # s between two of the small marks on a line


def colour(i):
    return CARS[i] if i < len(CARS) else OTHER


def text(p, x, y, s, ink=INK, size=9, bold=False, box=None, up=False):
    """Words with a dark edge under them, so that they can be read over the road and the lines. box: rectangles in use; the words move down (up: upwards) until
    they are free of them. Returns their rectangle."""
    f = QFont('Segoe UI', size)
    f.setBold(bold)
    p.setFont(f)
    m = p.fontMetrics()
    r = QRectF(x, y - m.ascent(), m.horizontalAdvance(s), m.height())
    if box is not None:
        for _ in range(12):
            if not any(r.intersects(b) for b in box):
                break
            r.translate(0, -m.height() if up else m.height())
        box.append(r)
    path = QPainterPath()
    path.addText(QPointF(r.x(), r.y() + m.ascent()), f, s)
    p.setPen(QPen(QColor(16, 18, 23, 230), 3))
    p.setBrush(Qt.NoBrush)
    p.drawPath(path)
    p.fillPath(path, ink)
    return r


class Above(QWidget):
    moved = Signal(float)              # the user wants this moment: the wheel with Ctrl, never a click

    def __init__(self):
        super().__init__()
        self.sc, self.i, self.now, self.order, self.names = None, None, 0.0, [], {}
        self.follow, self.zoom, self.shift, self.held = True, 1.0, QPointF(0, 0), None
        self.setMinimumSize(300, 150)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.setCursor(Qt.OpenHandCursor)

    def set(self, sc, i, names):
        """sc: the readings, None = nothing to show. i: the incident. names: {car: what is written beside it}."""
        self.sc, self.i, self.names = sc, i, names
        self.order = [c for c in i['cars'] if c in sc.cars] if sc else []
        self.zoom, self.shift = 1.0, QPointF(0, 0)
        self.turn = self._turn() if sc else 0.0
        self.update()

    def _turn(self):
        """The direction the cars go at the moment of the incident, as an angle in the (x, z) plane."""
        n, c = self.sc.at(self.i['t']), self.order[0] if self.order else None
        if c is None:
            return 0.0
        d = self.sc.cars[c]
        a, b = max(0, n - 25), min(len(self.sc.t) - 1, n + 5)
        x, z = d['x'][[a, b]], d['z'][[a, b]]
        if np.isfinite(x).all() and np.isfinite(z).all() and math.hypot(x[1] - x[0], z[1] - z[0]) > 2:
            return math.atan2(z[1] - z[0], x[1] - x[0])
        yaw = d['yaw'][n]
        return math.atan2(math.cos(yaw), math.sin(yaw)) if math.isfinite(yaw) else 0.0

    def see(self, now):
        self.now = now
        self.update()

    def look(self, follow):
        self.follow, self.zoom, self.shift = follow, 1.0, QPointF(0, 0)
        self.update()

    def _flat(self, x, z):
        """The world turned so that the way the cars go points to the right, and z up: (along, up), in m. Right of the driver is down."""
        ca, sa = math.cos(self.turn), math.sin(self.turn)
        return x * ca + z * sa, z * ca - x * sa

    def _view(self):
        """(middle along, middle up, pixels for a metre)."""
        n = self.sc.at(self.now)
        a, u = zip(*(self._flat(d['x'], d['z']) for d in (self.sc.cars[c] for c in self.order)))
        w, h = max(50, self.width() - 40), max(50, self.height() - 40)
        if self.follow:
            pa, pu = np.array([v[n] for v in a]), np.array([v[n] for v in u])
            ok = np.isfinite(pa)
            if ok.any():
                # the two of the incident decide; a third one far away does not make them small
                pa, pu = pa[ok][:2], pu[ok][:2]
                ma, mu = (pa.min() + pa.max()) / 2, (pu.min() + pu.max()) / 2
                k = min(w / max(45, 1.5 * np.ptp(pa) + 20), h / max(18, 1.5 * np.ptp(pu) + 12))
                return ma, mu, max(k, .5) * self.zoom
        a, u = np.concatenate(a), np.concatenate(u)
        t = np.tile(self.sc.t, len(self.order))
        ok = np.isfinite(a) & (t >= self.lo) & (t <= self.hi)
        if not ok.any():
            return 0.0, 0.0, 5.0
        a, u = a[ok], u[ok]
        return (a.min() + a.max()) / 2, (u.min() + u.max()) / 2, min(w / max(20, np.ptp(a) + 10), h / max(12, np.ptp(u) + 10)) * self.zoom

    lo, hi = -1e9, 1e9                 # what is shown of the readings (s); the tab sets it

    def paintEvent(self, ev):
        p = QPainter(self)
        p.fillRect(self.rect(), BACK)
        if not self.sc or not self.order:
            p.setPen(DIM)
            p.drawText(self.rect().adjusted(20, 20, -20, -20), Qt.AlignCenter | Qt.TextWordWrap, 'Choose an incident in the list' if not self.sc else 'The replay has no readings of these cars here')
            return
        p.setRenderHint(QPainter.Antialiasing)
        ma, mu, k = self._view()
        cx, cy = self.width() / 2 + self.shift.x(), self.height() / 2 + self.shift.y()

        def px(x, z):
            a, u = self._flat(np.asarray(x, float), np.asarray(z, float))
            return cx + (a - ma) * k, cy - (u - mu) * k
        self._road(p, px)
        t = self.sc.t
        show = (t >= self.lo) & (t <= self.hi)
        used, ends = [], []
        for n, c in reversed(list(enumerate(self.order))):
            self._line(p, px, c, colour(n), show, k)
        for when, _ in self.keys():
            for n, c in enumerate(self.order[:4]):
                self._box(p, px, c, self.sc.at(when), colour(n), False)
        j = self.sc.at(self.now)
        for n, c in reversed(list(enumerate(self.order))):
            q = self._box(p, px, c, j, colour(n), True)
            if q is not None:
                ends.append((n, c, q))
        self._hit(p, px)
        self._push(p, px)
        for when, word in self.keys():                                # the words of the key moments
            at = [px(d['x'][self.sc.at(when)], d['z'][self.sc.at(when)]) for d in (self.sc.cars[c] for c in self.order[:4])]
            x, y = min((q for q in at if math.isfinite(q[1])), key=lambda q: q[1], default=(math.nan, math.nan))        # above the upper car
            if math.isfinite(x) and self.rect().contains(int(x), int(y)):
                text(p, x - 20, y - 30 - 1.2 * k, '%s %+.1f s' % (word, when - self.i['t']), DIM, 8, box=used)
        # the name of the upper car above it, those of the others below: so no name stands on another car. The square has the colour of its car
        for m, (n, c, (x, y)) in enumerate(sorted(ends, key=lambda e: e[2][1])):
            up = m == 0 and len(ends) > 1
            r = text(p, x - 20, y - 14 - 1.1 * k if up else y + 20 + 1.1 * k, self.names.get(c, str(c)) + (' (%s)' % ', '.join(self.late[c]) if c in self.late else ''), INK, 9, True, used, up)
            p.fillRect(QRectF(r.x() - 13, r.center().y() - 4, 8, 8), colour(n))
        self._legend(p, k)

    def _road(self, p, px):
        ln = self.sc.line
        if not ln or ln.road is None:
            return
        r = ln.road
        lx, ly = px(r[:, 1], r[:, 2])
        rx, ry = px(r[:, 3], r[:, 4])
        m = 400                                                     # px beside the picture, so that no piece of the edge is missing
        near = (np.maximum(lx, rx) > -m) & (np.minimum(lx, rx) < self.width() + m) & (np.maximum(ly, ry) > -m) & (np.minimum(ly, ry) < self.height() + m)
        n = len(r)
        edges = QPainterPath()
        p.setPen(Qt.NoPen)
        p.setBrush(ROAD)
        for i in np.flatnonzero(near | np.roll(near, -1)):
            j = (i + 1) % n
            p.drawPolygon(QPolygonF([QPointF(lx[i], ly[i]), QPointF(lx[j], ly[j]), QPointF(rx[j], ry[j]), QPointF(rx[i], ry[i])]))
            for x, y in ((lx, ly), (rx, ry)):
                edges.moveTo(x[i], y[i])
                edges.lineTo(x[j], y[j])
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(EDGE, 1.6))
        p.drawPath(edges)
        x, y = px(ln.p[:, 0], ln.p[:, 1])
        p.setPen(QPen(QColor('#4a515d'), 1, Qt.DashLine))
        for i in np.flatnonzero(near & np.roll(near, -1)):
            p.drawLine(QPointF(x[i], y[i]), QPointF(x[(i + 1) % n], y[(i + 1) % n]))

    def _line(self, p, px, c, col, show, k):
        d = self.sc.cars[c]
        x, y = px(d['x'], d['z'])
        ok = np.flatnonzero(show & np.isfinite(x))
        if len(ok) < 2:
            return
        for part in np.split(ok, np.flatnonzero(np.diff(ok) > 1) + 1):
            part = part[::2] if len(part) > 4 else part
            if len(part) < 2:
                continue
            X, Y = x[part], y[part]
            # to the right of the way the car's nose points, in pixels: the pedals keep their side when it slides
            a, u = self._flat(np.sin(d['yaw'][part]), np.cos(d['yaw'][part]))
            rx, ry = u, a
            wide = min(10.0, max(4.0, .5 * k))
            for key, sign, ink in (('throttle', -1, GAS), ('brake', 1, STOP)):
                v = np.clip(d[key][part] / 100, 0, 1)
                p.setPen(Qt.NoPen)
                b0, b1 = 2.5 * sign, sign * (2.5 + wide * v)
                for i in np.flatnonzero((v[:-1] > .02) | (v[1:] > .02)):
                    q = QColor(ink)
                    q.setAlphaF(.35 + .65 * float(max(v[i], v[i + 1])))
                    p.setBrush(q)
                    p.drawPolygon(QPolygonF([QPointF(X[i] + rx[i] * b0, Y[i] + ry[i] * b0), QPointF(X[i + 1] + rx[i + 1] * b0, Y[i + 1] + ry[i + 1] * b0),
                                             QPointF(X[i + 1] + rx[i + 1] * b1[i + 1], Y[i + 1] + ry[i + 1] * b1[i + 1]), QPointF(X[i] + rx[i] * b1[i], Y[i] + ry[i] * b1[i])]))
            p.setBrush(Qt.NoBrush)
            p.setPen(QPen(col, 2.4, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            p.drawPolyline(QPolygonF([QPointF(a_, b_) for a_, b_ in zip(X, Y)]))
        p.setPen(QPen(BACK, 1))
        p.setBrush(col)
        first = math.ceil((max(self.sc.t[0], self.lo) - self.i['t']) / EVERY)
        for n in range(first, int((min(self.sc.t[-1], self.hi) - self.i['t']) / EVERY) + 1):
            i = self.sc.at(self.i['t'] + n * EVERY)
            if math.isfinite(x[i]):
                p.drawEllipse(QPointF(x[i], y[i]), *((3.4, 3.4) if n % 2 == 0 else (2.2, 2.2)))

    def _box(self, p, px, c, i, col, full):
        d = self.sc.cars[c]
        if not math.isfinite(d['x'][i]) or not self.lo - .1 <= self.sc.t[i] <= self.hi + .1:
            return None
        q = [QPointF(*px(*v)) for v in self.sc.corners(c, i)]
        f = QColor(col)
        f.setAlphaF(.85 if full else .16)
        p.setBrush(f)
        p.setPen(QPen(MARK if full else col, 1.4 if full else 1))
        p.drawPolygon(QPolygonF(q))
        if full:                                                     # the front of the car
            p.setPen(QPen(MARK, 3))
            p.drawLine(q[0], q[1])
        x, y = px(d['x'][i], d['z'][i])
        return float(x), float(y)

    def _hit(self, p, px):
        """Where they touched (ring with a cross) or were closest (dashed ring with its time), for each finding that has such a place."""
        for q in self.i['parts']:
            t = q['t'] if q['kind'] == 'contact' else q['gap_t']
            if t is None or q['kind'] == 'weave' or q['b'] is None or q['a'] not in self.sc.cars or q['b'] not in self.sc.cars:
                continue
            if q['kind'] != 'contact' and (q['gap'] is None or q['gap'] > 5) or q['skip']:        # nowhere near each other: a ring between them would mark nothing
                continue
            j, a, b = self.sc.at(t), self.sc.cars[q['a']], self.sc.cars[q['b']]
            x, y = px((a['x'][j] + b['x'][j]) / 2, (a['z'][j] + b['z'][j]) / 2)
            if math.isfinite(x):
                p.setBrush(Qt.NoBrush)
                p.setPen(QPen(MARK, 2, Qt.SolidLine if q['kind'] == 'contact' else Qt.DashLine))
                p.drawEllipse(QPointF(x, y), 11, 11)
                if q['kind'] == 'contact':
                    p.drawLine(QPointF(x - 6, y - 6), QPointF(x + 6, y + 6))
                    p.drawLine(QPointF(x - 6, y + 6), QPointF(x + 6, y - 6))
                elif abs(t - self.i['t']) > .15:
                    text(p, x + 14, y + 4, 'closest %+.1f s' % (t - self.i['t']), DIM, 8)

    def _push(self, p, px):
        """An arrow on each car of a contact: the push that rF2 recorded for it (incidents.pushes), longer = stronger. It starts at the car as it is shown now, also when
        the record is of another moment: at the place of that moment it stood on other cars. Its time stands after the car's name then (self.late)."""
        done, self.late = {}, {}
        for q in self.i['parts']:
            for c, v in q['push'].items() if not q['skip'] else ():
                size = math.hypot(v['left'], v['rear'])
                if size < 2 or c not in self.sc.cars:            # 1 has no direction left, see raceread.push
                    continue
                d, j = self.sc.cars[c], self.sc.at(v['t'])
                now = self.sc.at(self.now)
                x, y = px(d['x'][now], d['z'][now])
                if not math.isfinite(x) or not math.isfinite(d['yaw'][j]) or (c, v['t']) in done:
                    continue
                done[c, v['t']] = 1
                s, k = math.sin(d['yaw'][j]), math.cos(d['yaw'][j])
                a, u = self._flat(-v['left'] * k - v['rear'] * s, v['left'] * s - v['rear'] * k)       # its left is (-k, s), its rear (-s, -k)
                a, u, long = float(a) / size, -float(u) / size, 22 + 50 * min(size, 127) / 127
                tip, side = QPointF(x + a * long, y + u * long), QPointF(-u * 5, a * 5)
                back = QPointF(x + a * (long - 10), y + u * (long - 10))
                p.setPen(QPen(colour(self.order.index(c)), 7))
                p.drawLine(QPointF(x, y), back)
                p.setPen(QPen(MARK, 3))
                p.drawLine(QPointF(x, y), back)
                p.setPen(QPen(colour(self.order.index(c)), 1.5))
                p.setBrush(MARK)
                p.drawPolygon(QPolygonF([tip, back + side, back - side]))
                if abs(v['t'] - self.i['t']) > .05:
                    self.late.setdefault(c, []).append('%+.2f s' % (v['t'] - self.i['t']))

    def keys(self):
        """[(moment, word)] of the first finding: where the faint boxes stand all the time: alongside, turn-in, the moment itself, clear."""
        q = next((q for q in self.i['parts'] if q['t'] == self.i['t']), self.i['parts'][0])
        out = [(q['along'], 'alongside'), (q['turn_t'], 'turns in'), (q['t'], {'contact': 'contact', 'possible': 'contact?', 'weave': 'moves'}.get(q['kind'], 'level')), (q['clear'], 'clear')]
        good = []
        for t, w in sorted((x for x in out if x[0] is not None and self.lo <= x[0] <= self.hi), key=lambda x: (x[0] != q['t'], x[0])):
            if all(abs(t - g[0]) > .15 for g in good):
                good.append((t, w))
        for t, w in ((q['t'] - 1.5, 'before'), (q['t'] + 1.5, 'after')):         # a plain hit has only its own moment: how they came and went as well
            if len(good) < 3 and self.lo <= t <= self.hi and all(abs(t - g[0]) > .7 for g in good):
                good.append((t, w))
        return good

    def _legend(self, p, k):
        x, y = 12, self.height() - 12
        for word, ink in (('throttle', GAS), ('brake', STOP)):
            p.fillRect(QRectF(x, y - 9, 16, 8), ink)
            text(p, x + 21, y, word, DIM, 8)
            x += 80
        for word in ('dots: every 0.5 s', 'cross: contact, arrow: the push rF2 recorded, dashed ring: closest', 'the size of the cars is assumed')[::1 if self.width() > 640 else 2]:
            text(p, x, y, word, DIM, 8)
            x += 8 + p.fontMetrics().horizontalAdvance(word)
        step = next(s for s in (1, 2, 5, 10, 20, 50, 100, 200, 500, 1e4) if s * k > 45)
        x1 = self.width() - 14
        p.setPen(QPen(DIM, 2))
        p.drawLine(QPointF(x1 - step * k, y - 4), QPointF(x1, y - 4))
        text(p, x1 - step * k / 2 - 10, y - 9, '%d m' % step, DIM, 8)

    def wheelEvent(self, ev):
        z = self.zoom * 1.0015 ** ev.angleDelta().y()
        z = min(max(z, .1), 12)
        if self.sc:                                                  # the place under the mouse stays where it is
            m = ev.position() - QPointF(self.width() / 2, self.height() / 2)
            self.shift = m - (m - self.shift) * (z / self.zoom)
        self.zoom = z
        self.update()

    def mousePressEvent(self, ev):
        self.held = ev.position() - self.shift
        self.setCursor(Qt.ClosedHandCursor)

    def mouseMoveEvent(self, ev):
        if self.held is not None:
            self.shift = ev.position() - self.held
            self.update()

    def mouseReleaseEvent(self, ev):
        self.held = None
        self.setCursor(Qt.OpenHandCursor)

    def mouseDoubleClickEvent(self, ev):
        self.zoom, self.shift = 1.0, QPointF(0, 0)
        self.update()


class Graphs(QWidget):
    """Speed, throttle, brake, and the distance from the middle of the road over the time: one lane each, as they have different units. Click or drag to another moment."""
    moved = Signal(float)
    LANES = (('v', 'Speed', 'km/h'), ('throttle', 'Throttle', '%'), ('brake', 'Brake', '%'), ('off', 'Sideways', 'm'))
    LEFT, RIGHT = 88, 118

    def __init__(self):
        super().__init__()
        self.sc, self.i, self.now, self.order, self.names = None, None, 0.0, [], {}
        self.lo, self.hi = 0.0, 1.0
        self.setMinimumSize(300, 170)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)

    def set(self, sc, i, names, lo=0.0, hi=1.0):
        self.sc, self.i, self.names, self.lo, self.hi = sc, i, names, lo, hi
        self.order = [c for c in i['cars'] if c in sc.cars] if sc else []
        self.update()

    def see(self, now):
        self.now = now
        self.update()

    def _x(self, t):
        return self.LEFT + (t - self.lo) / max(self.hi - self.lo, .1) * max(10, self.width() - self.LEFT - self.RIGHT)

    def paintEvent(self, ev):
        p = QPainter(self)
        p.fillRect(self.rect(), BACK)
        if not self.sc or not self.order:
            return
        p.setRenderHint(QPainter.Antialiasing)
        lanes = [q for q in self.LANES if q[0] != 'off' or self.sc.line]
        t, foot = self.sc.t, 18
        show = (t >= self.lo) & (t <= self.hi)
        x, h, j = self._x(t[show]), (self.height() - foot - 4) / len(lanes), self.sc.at(self.now)
        small = QFont('Segoe UI', 8)
        p.setFont(small)
        each = next((n for n in (1, 2, 5, 10) if self._x(self.lo + n) - self._x(self.lo) > 30), 20)
        for s in range(math.ceil(self.lo - self.i['t']), int(self.hi - self.i['t']) + 1):
            u = self._x(self.i['t'] + s)
            p.setPen(QPen(GRID, 1))
            p.drawLine(QPointF(u, 4), QPointF(u, self.height() - foot))
            if s % each == 0:
                p.setPen(DIM)
                p.drawText(QRectF(u - 25, self.height() - foot, 50, foot), Qt.AlignCenter, '%+d s' % s if s else '0')
        for n, (key, word, unit) in enumerate(lanes):
            top, bot = 4 + n * h + 4, 4 + (n + 1) * h - 5
            vals = {c: self.sc.cars[c][key][show] * (3.6 if key == 'v' else 1) for c in self.order}
            lo, hi = 0.0, 100.0
            if unit != '%':
                every = np.concatenate(list(vals.values()))
                every = every[np.isfinite(every)]
                if not len(every):
                    continue
                lo, hi = float(every.min()), float(every.max())
                pad = max((hi - lo) * .08, 1 if key == 'v' else .3)
                lo, hi = lo - pad if key == 'off' else max(0, lo - pad), hi + pad
            y = lambda v: bot - (v - lo) / (hi - lo) * (bot - top)
            p.setPen(QPen(GRID, 1))
            p.drawLine(QPointF(self.LEFT, bot + 2.5), QPointF(self.width() - self.RIGHT, bot + 2.5))
            if key == 'off' and lo < 0 < hi:
                p.setPen(QPen(QColor('#4a515d'), 1, Qt.DashLine))
                p.drawLine(QPointF(self.LEFT, y(0)), QPointF(self.width() - self.RIGHT, y(0)))
            p.setFont(small)
            p.setPen(INK)
            p.drawText(QRectF(4, top, self.LEFT - 8, 14), Qt.AlignLeft | Qt.AlignVCenter, word)
            p.setPen(DIM)
            p.drawText(QRectF(4, top + 13, self.LEFT - 26 if key == 'off' else self.LEFT - 8, 44 if key == 'off' else 14), Qt.AlignLeft | Qt.AlignTop | Qt.TextWordWrap, unit + (' from the middle, + right' if key == 'off' and h > 60 else ''))
            if h > 46:
                p.drawText(QRectF(4, top - 3, self.LEFT - 8, 12), Qt.AlignRight | Qt.AlignVCenter, '%.0f' % hi)
                p.drawText(QRectF(4, bot - 9, self.LEFT - 8, 12), Qt.AlignRight | Qt.AlignVCenter, '%.0f' % lo)
            p.save()
            p.setClipRect(QRectF(self.LEFT, top - 2, self.width() - self.LEFT - self.RIGHT, bot - top + 4))
            for m, c in reversed(list(enumerate(self.order))):
                v = y(vals[c])
                ok = np.flatnonzero(np.isfinite(v))
                p.setPen(QPen(colour(m), 1.8))
                for part in np.split(ok, np.flatnonzero(np.diff(ok) > 1) + 1) if len(ok) else ():
                    p.drawPolyline(QPolygonF([QPointF(a, b) for a, b in zip(x[part], v[part])]))
            p.restore()
            # the values at the moment, with the car's colour beside them
            rows = self.order[:max(1, int((bot - top + 6) // 12))]
            for m, c in enumerate(rows):
                v, yy = float(self.sc.cars[c][key][j]) * (3.6 if key == 'v' else 1), top + 5 + m * 12
                p.fillRect(QRectF(self.width() - self.RIGHT + 8, yy - 3, 10, 5), colour(m))
                p.setPen(INK)
                p.drawText(QRectF(self.width() - self.RIGHT + 22, yy - 7, self.RIGHT - 24, 13), Qt.AlignLeft | Qt.AlignVCenter,
                           p.fontMetrics().elidedText(('%+.1f' if key == 'off' else '%.0f') % v + '  ' + self.names.get(c, '') if math.isfinite(v) else '-', Qt.ElideRight, self.RIGHT - 24))
        for q in self.i['parts']:
            for when, ink, style in ((q['turn_t'], DIM, Qt.DotLine), (q['t'], MARK, Qt.DashLine)):
                if when is not None and self.lo <= when <= self.hi:
                    p.setPen(QPen(ink, 1, style))
                    p.drawLine(QPointF(self._x(when), 4), QPointF(self._x(when), self.height() - foot))
        p.setPen(QPen(QColor('#6cb6ff'), 1.6))
        p.drawLine(QPointF(self._x(self.now), 2), QPointF(self._x(self.now), self.height() - foot))

    def _to(self, ev):
        if self.sc and ev.buttons() & Qt.LeftButton:
            w = max(10, self.width() - self.LEFT - self.RIGHT)
            self.moved.emit(min(max(self.lo + (ev.position().x() - self.LEFT) / w * (self.hi - self.lo), self.lo), self.hi))

    mousePressEvent = mouseMoveEvent = _to
