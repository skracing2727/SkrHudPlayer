"""The two pictures of the Race director tab: the road from above with the cars on it (Above), and the graphs under it (Graphs). Both draw one
incidents.Scene and share one moment, `now`. They only draw and tell (the signal moved); app/incidents_tab.py has the rest.

THE PICTURE FROM ABOVE is turned so that the cars go to the right, and it is not mirrored: what is left for the driver is up. (The map on the Corners tab has
y upwards, which mirrors rF2's world unless the user flips it.) At each car's line two ribbons: throttle green on the driver's left, brake red on the driver's right,
the wider the more the pedal is pressed. So they never cover each other, and the line itself keeps the colour of the car. The boxes have the
assumed size of the cars. Where the replay has no record the line stops.

COLOURS. The car, not its place in a list, has the colour; every car also has its name beside it. The three were checked against each other for colour-blind eyes on
this background (31 Dec 2026), as lines can cross; from the fourth car on they are grey. No car is green or red: those are the pedals.

SMOOTH. Every move of the mouse makes a new picture. It was 7 a second. As in the telemetry viewer: what does not change
is made once, and a picture only moves it. The road and the lines are on the graphics card (incidentgl.py); without one Above.ground() draws what is in sight, in few large
shapes. The graphs are one pixmap (Graphs._still) with the blue line and the values over it; words are pixmaps (_words). Between two readings the cars go on evenly (Scene.place).
Both widgets fill all of themselves (WA_OpaquePaintEvent), else Qt draws the page behind them first."""
import functools
import math

import numpy as np
from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPainterPath, QPen, QPixmap, QPolygonF
from PySide6.QtWidgets import QSizePolicy, QWidget

import incidentgl

BACK, ROAD, EDGE, GRID, INK, DIM = (QColor(c) for c in ('#15181e', '#262b33', '#8b93a1', '#2c313a', '#e6e8ec', '#9aa3b2'))
CARS = [QColor(c) for c in ('#3987e5', '#c98500', '#d55181')]
OTHER, GAS, STOP, MARK = QColor('#7d8593'), QColor('#2fbf71'), QColor('#ff4d4d'), QColor('#ffffff')
MIDDLE, GUIDE = QColor('#4a515d'), QColor('#4fc3d9')       # the middle of the road, the racing line
EVERY = .5            # s between two of the small marks on a line
EDGED = 3             # px round words for their dark edge
SHADES = 16           # steps of the pedals' colour: more cannot be told apart, and equal neighbours are drawn as one shape


def colour(i):
    return CARS[i] if i < len(CARS) else OTHER


@functools.lru_cache(300)
def _words(s, ink, size, bold, dpr):
    """(picture, width, height, top of the letters to their foot) of words with a dark edge, EDGED px of room round them. ink: QColor.rgba()."""
    f = QFont('Segoe UI', size)
    f.setBold(bold)
    m = QFontMetrics(f)
    w, h = m.horizontalAdvance(s), m.height()
    pic = QPixmap(math.ceil((w + 2 * EDGED) * dpr), math.ceil((h + 2 * EDGED) * dpr))
    pic.setDevicePixelRatio(dpr)
    pic.fill(Qt.transparent)
    p = QPainter(pic)
    p.setRenderHint(QPainter.Antialiasing)
    path = QPainterPath()
    path.addText(QPointF(EDGED, EDGED + m.ascent()), f, s)
    p.setPen(QPen(QColor(16, 18, 23, 230), 3))
    p.drawPath(path)
    p.fillPath(path, QColor.fromRgba(ink))
    p.end()
    return pic, w, h, m.ascent()


def text(p, x, y, s, ink=INK, size=9, bold=False, box=None, up=False):
    """Words with a dark edge under them, so that they can be read over the road and the lines. box: rectangles in use; the words move down (up: upwards) until
    they are free of them. Returns their rectangle. The edge takes ten times as long to draw as all else here, so each text is made once and then only put down."""
    dpr = p.device().devicePixelRatioF()
    pic, w, h, foot = _words(s, ink.rgba(), size, bold, dpr)
    r = QRectF(x, y - foot, w, h)
    if box is not None:
        for _ in range(12):
            if not any(r.intersects(b) for b in box):
                break
            r.translate(0, -h if up else h)
        box.append(r)
    p.drawPixmap(QPointF(round((r.x() - EDGED) * dpr) / dpr, round((r.y() - EDGED) * dpr) / dpr), pic)          # on whole pixels: between two they get blurred
    return r


def runs(ok):
    """[(first, last)] of the stretches of True in ok."""
    k = np.flatnonzero(np.diff(np.r_[False, ok, False].astype(np.int8)))
    return [(int(a), int(b) - 1) for a, b in zip(k[::2], k[1::2])]


def poly(x, y):
    return QPolygonF([QPointF(a, b) for a, b in zip(x.tolist(), y.tolist())])


class Above(QWidget):
    moved = Signal(float)              # the user wants this moment: the wheel with Ctrl, never a click

    def __init__(self):
        super().__init__()
        self.sc, self.i, self.now, self.order, self.names = None, None, 0.0, [], {}
        self.follow, self.zoom, self.shift, self.held = True, 1.0, QPointF(0, 0), None
        self.turn, self.zero, self.card = 0.0, np.zeros(2), None           # zero: the place of the incident (m), the card's numbers count from there
        self.setAttribute(Qt.WA_OpaquePaintEvent)
        self.setMinimumSize(300, 150)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.setCursor(Qt.OpenHandCursor)

    def set(self, sc, i, names):
        """sc: the readings, None = nothing to show. i: the incident. names: {car: what is written beside it}."""
        self.sc, self.i, self.names = sc, i, names
        self.order = [c for c in i['cars'] if c in sc.cars] if sc else []
        self.zoom, self.shift = 1.0, QPointF(0, 0)
        self.turn, self.zero = self._turn() if sc else 0.0, np.zeros(2)
        if self.order:
            d = sc.cars[self.order[0]]
            at = np.array(self._flat(d['x'], d['z']))
            self.zero = np.nan_to_num(at[:, sc.at(i['t'])])
        self.again()

    def again(self):
        """A new picture, as soon as the screen can show one."""
        self.card[0].soon() if self.card else self.update()

    def showEvent(self, ev):
        super().showEvent(ev)
        if self.card is None:
            self.card = incidentgl.open_(self, dict(road=ROAD, edge=EDGE, middle=MIDDLE, guide=GUIDE, back=BACK, gas=GAS, stop=STOP, cars=colour), self.no_card) or False

    def no_card(self):
        """The card cannot do it: from now on without it."""
        if self.card:
            self.card[1].hide()
            self.card[1].deleteLater()
        self.card = False
        self.update()

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        if self.card:
            self.card[1].setGeometry(self.rect())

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
        self.again()

    def look(self, follow):
        self.follow, self.zoom, self.shift = follow, 1.0, QPointF(0, 0)
        self.again()

    def _flat(self, x, z):
        """The world turned so that the way the cars go points to the right, and z up: (along, up), in m. Right of the driver is down."""
        ca, sa = math.cos(self.turn), math.sin(self.turn)
        return x * ca + z * sa, z * ca - x * sa

    def _view(self):
        """(middle along, middle up, pixels for a metre)."""
        w, h = max(50, self.width() - 40), max(50, self.height() - 40)
        if self.follow:
            pa, pu = np.array([self._flat(*self.sc.place(c, self.now)[:2]) for c in self.order]).T
            ok = np.isfinite(pa)
            if ok.any():
                # the two of the incident decide; a third one far away does not make them small
                pa, pu = pa[ok][:2], pu[ok][:2]
                ma, mu = (pa.min() + pa.max()) / 2, (pu.min() + pu.max()) / 2
                k = min(w / max(45, 1.5 * np.ptp(pa) + 20), h / max(18, 1.5 * np.ptp(pu) + 12))
                return ma, mu, max(k, .5) * self.zoom
        a, u = (np.concatenate(v) for v in zip(*(self._flat(d['x'], d['z']) for d in (self.sc.cars[c] for c in self.order))))
        t = np.tile(self.sc.t, len(self.order))
        ok = np.isfinite(a) & (t >= self.lo) & (t <= self.hi)
        if not ok.any():
            return 0.0, 0.0, 5.0
        a, u = a[ok], u[ok]
        return (a.min() + a.max()) / 2, (u.min() + u.max()) / 2, min(w / max(20, np.ptp(a) + 10), h / max(12, np.ptp(u) + 10)) * self.zoom

    lo, hi = -1e9, 1e9                 # what is shown of the readings (s); the tab sets it
    limit = 1e9                        # m from the racing line from which on it is said beside a car; the bar of the tab sets it

    def beside(self, c):
        """Metres from the racing line to car c now, + = to its right; None = not known."""
        v = self.sc.cars[c].get('beside')
        v = None if v is None else float(v[self.sc.at(self.now)])
        return v if v is not None and math.isfinite(v) else None

    def paintEvent(self, ev):
        self.draw(QPainter(self))

    def draw(self, p, card=None):
        """The whole picture. card: incidentgl's ground(); None = without it."""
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
        wide = min(10.0, max(4.0, .5 * k))                           # px of a pedal that is pressed all the way
        card(p, ma, mu, k, wide) if card else self.ground(p, px, wide)
        used, ends = [], []
        for when, _ in self.keys():
            for n, c in enumerate(self.order[:4]):
                self._box(p, px, c, self.sc.t[self.sc.at(when)], colour(n), False)
        for n, c in reversed(list(enumerate(self.order))):
            q = self._box(p, px, c, self.now, colour(n), True)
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
            off = self.beside(c)
            if off is not None and abs(off) >= self.limit:
                text(p, r.right() + 10, r.bottom() - 4, '%.1f m %s of the line' % (abs(off), 'right' if off > 0 else 'left'), GUIDE, 9, True, used, up)
        self._legend(p, k)

    def parts(self, c):
        """The stretches of a car's line without a hole, as numbers of readings: every second one, 0.04 s."""
        t = self.sc.t
        out = [np.arange(i, j + 1, 2 if j - i > 3 else 1) for i, j in runs((t >= self.lo) & (t <= self.hi) & np.isfinite(self.sc.cars[c]['x']))]
        return [x for x in out if len(x) > 1]

    def dots(self, c):
        """[(reading, radius in px)] of the small marks on a car's line."""
        t, x = self.sc.t, self.sc.cars[c]['x']
        first, last = (max(t[0], self.lo) - self.i['t']) / EVERY, (min(t[-1], self.hi) - self.i['t']) / EVERY
        at = ((self.sc.at(self.i['t'] + n * EVERY), 3.4 if n % 2 == 0 else 2.2) for n in range(math.ceil(first), int(last) + 1))
        return [(i, r) for i, r in at if math.isfinite(x[i])]

    def ground(self, p, px, wide):
        """Road, lines, pedals and dots without the graphics card: only what is in sight. incidentgl.shapes() has the same for the card."""
        self._road(p, px)
        for n, c in reversed(list(enumerate(self.order))):
            self._line(p, px, c, colour(n), wide)

    def _road(self, p, px):
        ln = self.sc.line
        if not ln or ln.road is None:
            return
        r = ln.road
        lx, ly = px(r[:, 1], r[:, 2])
        rx, ry = px(r[:, 3], r[:, 4])
        m = 400                                                     # px beside the picture, so that no piece of the edge is missing
        near = (np.maximum(lx, rx) > -m) & (np.minimum(lx, rx) < self.width() + m) & (np.maximum(ly, ry) > -m) & (np.minimum(ly, ry) < self.height() + m)
        near = np.r_[near | np.roll(near, -1), False]                # the piece from i to i + 1; the last goes to the first
        lx, ly, rx, ry = (np.r_[v, v[0]] for v in (lx, ly, rx, ry))
        p.setPen(Qt.NoPen)
        p.setBrush(ROAD)
        parts = [slice(i, j + 2) for i, j in runs(near)]
        for k in parts:
            p.drawPolygon(poly(np.r_[lx[k], rx[k][::-1]], np.r_[ly[k], ry[k][::-1]]), Qt.WindingFill)
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(EDGE, 1.6))
        for k in parts:
            p.drawPolyline(poly(lx[k], ly[k]))
            p.drawPolyline(poly(rx[k], ry[k]))
        x, y = px(ln.p[:, 0], ln.p[:, 1])
        x, y = np.r_[x, x[0]], np.r_[y, y[0]]
        p.setPen(QPen(MIDDLE, 1, Qt.DashLine))
        if ln.guide is not None:
            way = ln.guide_way()
            gx, gy = px(*np.r_[way, way[:1]].T)
            p.setPen(QPen(GUIDE, 1.4))
            for i, j in runs(self._sight(gx[:-1], gy[:-1], gx[1:], gy[1:])):
                p.drawPolyline(poly(gx[i:j + 2], gy[i:j + 2]))
            p.setPen(QPen(MIDDLE, 1, Qt.DashLine))
        for k in parts:
            for i in range(k.start, min(k.stop, len(x)) - 1):        # each piece begins with a dash, so the dashes stay on the road when the picture moves
                p.drawLine(QPointF(x[i], y[i]), QPointF(x[i + 1], y[i + 1]))

    def _line(self, p, px, c, col, wide):
        d = self.sc.cars[c]
        x, y = px(d['x'], d['z'])
        for part in self.parts(c):
            for i, j in runs(self._sight(x[part[:-1]], y[part[:-1]], x[part[1:]], y[part[1:]])):
                self._piece(p, d, x, y, part[i:j + 2], col, wide)
        p.setPen(QPen(BACK, 1))
        p.setBrush(col)
        for i, r in self.dots(c):
            if self._sight(x[i], y[i], x[i], y[i]):
                p.drawEllipse(QPointF(x[i], y[i]), r, r)

    def _sight(self, x0, y0, x1, y1, m=40):
        """Is a piece from one end to the other in the picture, or up to m px beside it? By the box round the two: a piece can cross the picture with both ends outside."""
        return (np.maximum(x0, x1) > -m) & (np.minimum(x0, x1) < self.width() + m) & (np.maximum(y0, y1) > -m) & (np.minimum(y0, y1) < self.height() + m)

    def _piece(self, p, d, x, y, part, col, wide):
        """A stretch of a car's line that is in sight, with its two ribbons."""
        X, Y = x[part], y[part]
        # to the right of the way the car's nose points, in pixels: the pedals keep their side when it slides
        a, u = self._flat(np.sin(d['yaw'][part]), np.cos(d['yaw'][part]))
        rx, ry = u, a
        p.setPen(Qt.NoPen)
        for key, sign, ink in (('throttle', -1, GAS), ('brake', 1, STOP)):
            v = np.clip(d[key][part] / 100, 0, 1)
            b0, b1 = 2.5 * sign, sign * (2.5 + wide * v)
            most = np.maximum(v[:-1], v[1:])                         # of each piece
            shade = np.where(most > .02, np.ceil(most * SHADES), 0)
            ix, iy, ox, oy = X + rx * b0, Y + ry * b0, X + rx * b1, Y + ry * b1
            for n in np.unique(shade[shade > 0]):
                q = QColor(ink)
                q.setAlphaF(.35 + .65 * float(n) / SHADES)
                p.setBrush(q)
                for i, j in runs(shade == n):
                    s = slice(i, j + 2)
                    p.drawPolygon(poly(np.r_[ix[s], ox[s][::-1]], np.r_[iy[s], oy[s][::-1]]), Qt.WindingFill)
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(col, 2.4, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.drawPolyline(poly(X, Y))

    def _box(self, p, px, c, t, col, full):
        at = self.sc.place(c, t)
        if not math.isfinite(at[0]) or not self.lo - .1 <= t <= self.hi + .1:
            return None
        q = [QPointF(a, b) for a, b in zip(*px(*np.array(self.sc.box(c, *at) + [at[:2]]).T))]
        f = QColor(col)
        f.setAlphaF(.85 if full else .16)
        p.setBrush(f)
        p.setPen(QPen(MARK if full else col, 1.4 if full else 1))
        p.drawPolygon(QPolygonF(q[:4]))
        if full:                                                     # the front of the car
            p.setPen(QPen(MARK, 3))
            p.drawLine(q[0], q[1])
        return q[4].x(), q[4].y()

    def _hit(self, p, px):
        """Where they touched (ring with a cross) or were closest (dashed ring with its time), for each finding that has such a place."""
        for q in self.i['parts']:
            t = q['t'] if q['kind'] == 'contact' else q['gap_t']
            if t is None or q['kind'] in ('weave', 'offline') or q['b'] is None or q['a'] not in self.sc.cars or q['b'] not in self.sc.cars:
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
                x, y = px(*self.sc.place(c, self.now)[:2])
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
        out = [(q['along'], 'alongside'), (q['turn_t'], 'turns in'), (q['t'], {'contact': 'contact', 'possible': 'contact?', 'weave': 'moves', 'offline': 'furthest off'}.get(q['kind'], 'level')), (q['clear'], 'clear')]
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
        for word, ink in (('throttle, on the left of the line', GAS), ('brake, on the right', STOP)) + ((('racing line', GUIDE),) if self.sc.line and self.sc.line.guide is not None else ()):
            p.fillRect(QRectF(x, y - 9, 16, 8), ink)                 # the sides in words: green and red look alike to some
            x += 21 + text(p, x + 21, y, word, DIM, 8).width() + 14
        for word in ('dots: every 0.5 s', 'cross: contact, arrow: the push rF2 recorded, dashed ring: closest', 'the size of the cars is assumed')[::1 if self.width() > 840 else 2 if self.width() > 640 else 3]:
            if x + p.fontMetrics().horizontalAdvance(word) > self.width() - 110:        # the scale is there
                break
            x += 8 + text(p, x, y, word, DIM, 8).width()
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
        self.again()

    def mousePressEvent(self, ev):
        self.held = ev.position() - self.shift
        self.setCursor(Qt.ClosedHandCursor)

    def mouseMoveEvent(self, ev):
        if self.held is not None:
            self.shift = ev.position() - self.held
            self.again()

    def mouseReleaseEvent(self, ev):
        self.held = None
        self.setCursor(Qt.OpenHandCursor)

    def mouseDoubleClickEvent(self, ev):
        self.zoom, self.shift = 1.0, QPointF(0, 0)
        self.again()


class Graphs(QWidget):
    """Speed, throttle, brake, and the distance from the racing line (without one: from the middle of the road) over the time: one lane each, as they have different units. Click or drag to another moment."""
    moved = Signal(float)
    LANES = (('v', 'Speed', 'km/h'), ('throttle', 'Throttle', '%'), ('brake', 'Brake', '%'), ('off', 'Sideways', 'm'), ('beside', 'Off the line', 'm'))
    limit = 1e9                        # as in Above: dashed lines at this many m on both sides of the racing line
    LEFT, RIGHT = 88, 118

    def __init__(self):
        super().__init__()
        self.still, self.rows = None, []             # the graphs without the moment, and [(lane, top, bottom)] of their values
        self.setAttribute(Qt.WA_OpaquePaintEvent)
        self.sc, self.i, self.now, self.order, self.names = None, None, 0.0, [], {}
        self.lo, self.hi = 0.0, 1.0
        self.setMinimumSize(300, 170)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)

    def set(self, sc, i, names, lo=0.0, hi=1.0):
        self.sc, self.i, self.names, self.lo, self.hi = sc, i, names, lo, hi
        self.order = [c for c in i['cars'] if c in sc.cars] if sc else []
        self.still = None
        self.update()

    def see(self, now):
        """Another moment: only the blue line, where it was and where it is, and the values are drawn again."""
        was, self.now = self._x(self.now), now
        for x in (was, self._x(now)):
            self.update(int(x) - 3, 0, 7, self.height())
        self.update(self.width() - self.RIGHT, 0, self.RIGHT, self.height())

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        self.still = None

    def _x(self, t):
        return self.LEFT + (t - self.lo) / max(self.hi - self.lo, .1) * max(10, self.width() - self.LEFT - self.RIGHT)

    def paintEvent(self, ev):
        p, dpr = QPainter(self), self.devicePixelRatioF()
        if not self.sc or not self.order:
            p.fillRect(self.rect(), BACK)
            return
        if self.still is None or self.still.devicePixelRatio() != dpr:           # also on another screen
            self.still = self._still(dpr)
        p.drawPixmap(0, 0, self.still)
        # the values at the moment, with the car's colour beside them
        p.setFont(QFont('Segoe UI', 8))
        j, left = self.sc.at(self.now), self.width() - self.RIGHT
        for key, top, bot in self.rows if ev.rect().right() >= left else ():
            for m, c in enumerate(self.order[:max(1, int((bot - top + 6) // 12))]):
                v, yy = float(self.sc.cars[c][key][j]) * (3.6 if key == 'v' else 1), top + 5 + m * 12
                p.fillRect(QRectF(left + 8, yy - 3, 10, 5), colour(m))
                p.setPen(INK)
                p.drawText(QRectF(left + 22, yy - 7, self.RIGHT - 24, 13), Qt.AlignLeft | Qt.AlignVCenter,
                           p.fontMetrics().elidedText(('%+.1f' if key in ('off', 'beside') else '%.0f') % v + '  ' + self.names.get(c, '') if math.isfinite(v) else '-', Qt.ElideRight, self.RIGHT - 24))
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(QPen(QColor('#6cb6ff'), 1.6))
        p.drawLine(QPointF(self._x(self.now), 2), QPointF(self._x(self.now), self.height() - 18))

    def _still(self, dpr):
        """All of it that does not depend on the moment, as a picture."""
        pic = QPixmap(round(self.width() * dpr), round(self.height() * dpr))
        pic.setDevicePixelRatio(dpr)
        pic.fill(BACK)
        self.rows = []
        p = QPainter(pic)
        p.setRenderHint(QPainter.Antialiasing)
        side = 'beside' if self.sc.line and self.sc.line.guide is not None else 'off' if self.sc.line else ''
        lanes = [q for q in self.LANES if q[0] not in ('off', 'beside') or q[0] == side]
        t, foot = self.sc.t, 18
        show = (t >= self.lo) & (t <= self.hi)
        x, h = self._x(t[show]), (self.height() - foot - 4) / len(lanes)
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
                lo, hi = lo - pad if key == side else max(0, lo - pad), hi + pad
            self.rows.append((key, top, bot))
            y = lambda v: bot - (v - lo) / (hi - lo) * (bot - top)
            p.setPen(QPen(GRID, 1))
            p.drawLine(QPointF(self.LEFT, bot + 2.5), QPointF(self.width() - self.RIGHT, bot + 2.5))
            for v, ink in ((0, GUIDE if key == 'beside' else MIDDLE), (self.limit, MIDDLE), (-self.limit, MIDDLE)) if key == side else ():
                if lo < v < hi:
                    p.setPen(QPen(ink, 1, Qt.SolidLine if key == 'beside' and not v else Qt.DashLine))
                    p.drawLine(QPointF(self.LEFT, y(v)), QPointF(self.width() - self.RIGHT, y(v)))
            p.setFont(small)
            p.setPen(INK)
            p.drawText(QRectF(4, top, self.LEFT - 8, 14), Qt.AlignLeft | Qt.AlignVCenter, word)
            p.setPen(DIM)
            p.drawText(QRectF(4, top + 13, self.LEFT - 26 if key == side else self.LEFT - 8, 44 if key == side else 14), Qt.AlignLeft | Qt.AlignTop | Qt.TextWordWrap, unit + ((' from the racing line, + right' if key == 'beside' else ' from the middle, + right') if key == side and h > 60 else ''))
            p.drawText(QRectF(4, top - 3, self.LEFT - 8, 12), Qt.AlignRight | Qt.AlignVCenter, '%.0f' % hi)        # in a low window too: without a number a curve says nothing
            if h > 30:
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
        for q in self.i['parts']:
            for when, ink, style in ((q['turn_t'], DIM, Qt.DotLine), (q['t'], MARK, Qt.DashLine)):
                if when is not None and self.lo <= when <= self.hi:
                    p.setPen(QPen(ink, 1, style))
                    p.drawLine(QPointF(self._x(when), 4), QPointF(self._x(when), self.height() - foot))
        p.end()
        return pic

    def _to(self, ev):
        if self.sc and ev.buttons() & Qt.LeftButton:
            w = max(10, self.width() - self.LEFT - self.RIGHT)
            self.moved.emit(min(max(self.lo + (ev.position().x() - self.LEFT) / w * (self.hi - self.lo), self.lo), self.hi))

    mousePressEvent = mouseMoveEvent = _to
