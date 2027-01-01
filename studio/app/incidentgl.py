"""The picture from above on the graphics card (incidentview.Above), so that it follows the mouse at the speed of the screen.

Dragging the time was slow and laggy.
This is the telemetry viewer's way: road, lines, pedals and dots go to the card ONCE, when an incident is chosen (shapes()). A picture then
only sends where the middle is and how many pixels a metre has. Cars, arrows and words, which do change, are drawn over it with QPainter by Above.draw().

A WINDOW OF ITS OWN, not a QOpenGLWidget as in the viewer: Studio's window has the web view of the overlay in it, which draws by Direct3D, and Qt can only use one of the two in a
window. A QOpenGLWidget stays black there [tried 1 Jan 2027, PySide6 6.12.1]. So this is a QOpenGLWindow in a container that covers Above. It lets the mouse through
(exposeEvent): clicks, wheel and pop-up are Above's. QWidget.grab() does not see it and gets what Above.paintEvent draws without the card, which is the same picture.

WITHOUT THE CARD (no driver, a remote desktop, the tests without a screen): open_() gives None or the window calls `failed`, and Above draws all of it itself, as before.
Qt does not do this by itself: a QOpenGLWindow that gets no context, or has lost it, ends the whole program in its first picture [tried 1 Jan 2027]. So open_() tries one
before there is a window, and now() asks before every picture."""
import ctypes
import math
import time

import numpy as np
from PySide6.QtCore import QCoreApplication, QEvent, Qt, QTimer
from PySide6.QtGui import QGuiApplication, QOffscreenSurface, QOpenGLContext, QPainter, QSurfaceFormat
from PySide6.QtOpenGL import QOpenGLBuffer, QOpenGLShader, QOpenGLShaderProgram, QOpenGLWindow
from PySide6.QtWidgets import QWidget

GL_TRIANGLES, GL_FLOAT, GL_BLEND, GL_MULTISAMPLE, GL_SRC_ALPHA, GL_ONE, GL_ONE_MINUS_SRC_ALPHA = 0x0004, 0x1406, 0x0BE2, 0x809D, 0x0302, 1, 0x0303
# A corner: at (m), side (the direction it is moved in, in px: to the right of the line is down), far (px: fixed, and times the width of a full pedal), ink
PARTS = (('at', 2), ('side', 2), ('far', 2), ('ink', 4))
WIDE = sum(n for _, n in PARTS)
VERT = '''
attribute vec2 at; attribute vec2 side; attribute vec2 far; attribute vec4 ink;
uniform vec4 view;      // half the size of the picture (px), where the middle of the world is in it (px from its middle)
uniform vec4 world;     // the middle of the world (m), px for a metre, px of a full pedal
varying vec4 col;
void main() {
    vec2 p = vec2(at.x - world.x, world.y - at.y) * world.z + view.zw + side * (far.x + far.y * world.w);
    gl_Position = vec4(p.x / view.x, -p.y / view.y, 0.0, 1.0);
    col = ink;
}
'''
FRAG = 'varying vec4 col; void main() { gl_FragColor = col; }'


def _rgba(c, alpha=1.0):
    return c.redF(), c.greenF(), c.blueF(), alpha


def _quads(a, b, sa, sb, in_, out, ink):
    """Two triangles for each piece from a[i] to b[i] (n x 2, m). sa, sb: the sides there; in_, out: (fixed, times pedal) of the near and the far edge, each (2,) or (n, 2, 2): at a and
    at b. ink: (4,) or (n, 4)."""
    n = len(a)
    of = lambda v: np.broadcast_to(np.asarray(v, float), (n, 2, 2))
    i, o, ink = of(in_), of(out), np.broadcast_to(ink, (n, 4))
    c = [np.concatenate([p, s, f, ink], 1) for p, s, f in ((a, sa, i[:, 0]), (b, sb, i[:, 1]), (b, sb, o[:, 1]), (a, sa, o[:, 0]))]
    return np.stack([c[0], c[1], c[2], c[0], c[2], c[3]], 1).reshape(-1, WIDE)


def _sides(q):
    """The direction to the right of a line at each of its points, in px, longer at a corner so that the line keeps its width."""
    d = np.diff(q, axis=0) * (1, -1)
    d = d / np.maximum(np.hypot(*d.T), 1e-9)[:, None]
    s = np.stack([-d[:, 1], d[:, 0]], 1)
    m = np.concatenate([s[:1], s[:-1] + s[1:], s[-1:]])
    m = m / np.maximum(np.hypot(*m.T), 1e-9)[:, None]
    return m / np.maximum((m * np.concatenate([s[:1], s])).sum(1), .5)[:, None]


def _stroke(q, width, ink):
    s = _sides(q)
    return _quads(q[:-1], q[1:], s[:-1], s[1:], (-width / 2, 0), (width / 2, 0), ink)


def _dashes(q, ink, on=1.0, gap=1.0):
    """A thin line of dashes, in m: each piece of q begins with one."""
    a, d = q[:-1], np.diff(q, axis=0)
    size = np.hypot(*d.T)
    k = [(i, s) for i, n in enumerate(size) for s in np.arange(0, n, on + gap)]
    if not k:
        return np.zeros((0, WIDE))
    i, s = np.array([x[0] for x in k]), np.array([x[1] for x in k])
    u = d[i] / size[i, None]
    side = np.stack([u[:, 1], u[:, 0]], 1)
    return _quads(a[i] + u * s[:, None], a[i] + u * np.minimum(s + on, size[i])[:, None], side, side, (-.5, 0), (.5, 0), ink)


def _dot(q, r, ink, n=14):
    w = np.arange(n + 1) * 2 * math.pi / n
    s = np.stack([np.cos(w), np.sin(w)], 1)
    at = np.broadcast_to(q, (n, 2))
    return _quads(at, at, s[:-1], s[1:], (0, 0), (r, 0), ink)


def shapes(v, colours, edge=1.6):
    """Everything on the ground as triangles, in the order in which it is drawn: (n x WIDE). v: the Above. colours: dict(road, edge, middle, guide, back, gas, stop, cars).
    The same things in the same colours as Above.ground() draws without the card."""
    out, ln, sc = [], v.sc.line, v.sc
    flat = lambda x, z: np.stack(v._flat(np.asarray(x, float), np.asarray(z, float)), 1) - v.zero
    if ln and ln.road is not None:
        r = np.r_[ln.road, ln.road[:1]]
        left, right, none = flat(r[:, 1], r[:, 2]), flat(r[:, 3], r[:, 4]), np.zeros((len(r) - 1, 2))
        ink = np.broadcast_to(_rgba(colours['road']), (len(none), 4))
        c = [np.concatenate([p, none, none, ink], 1) for p in (left[:-1], left[1:], right[1:], right[:-1])]
        out += [np.stack([c[0], c[1], c[2], c[0], c[2], c[3]], 1).reshape(-1, WIDE), _stroke(left, edge, _rgba(colours['edge'])), _stroke(right, edge, _rgba(colours['edge'])),
                _dashes(flat(*np.r_[ln.p, ln.p[:1]].T), _rgba(colours['middle']))]
    if ln and ln.road is not None and ln.guide is not None:
        way = ln.guide_way()
        out.append(_stroke(flat(*np.r_[way, way[:1]].T), 1.4, _rgba(colours['guide'])))
    for n, c in reversed(list(enumerate(v.order))):
        d = sc.cars[c]
        q, col = flat(d['x'], d['z']), colours['cars'](n)
        for part in v.parts(c):
            a, u = v._flat(np.sin(d['yaw'][part]), np.cos(d['yaw'][part]))       # to the right of the nose, in px: (u, a)
            s, at = np.stack([u, a], 1), q[part]
            for key, sign, ink in (('throttle', -1, colours['gas']), ('brake', 1, colours['stop'])):
                p = np.clip(np.nan_to_num(d[key][part]) / 100, 0, 1)
                most = np.maximum(p[:-1], p[1:])
                k = most > .02
                if k.any():
                    full = np.stack([np.full(len(p), 2.5), p], 1) * sign
                    tone = np.array([_rgba(ink, .35 + .65 * m) for m in most[k]])
                    out.append(_quads(at[:-1][k], at[1:][k], s[:-1][k], s[1:][k], (2.5 * sign, 0), np.stack([full[:-1], full[1:]], 1)[k], tone))
            out.append(_stroke(at, 2.4, _rgba(col)))
        for i, r in v.dots(c):
            out += [_dot(q[i], r + .5, _rgba(colours['back'])), _dot(q[i], r - .5, _rgba(col))]
    return (np.concatenate(out) if out else np.zeros((0, WIDE))).astype(np.float32)


def look():
    f = QSurfaceFormat()
    f.setSamples(4)
    return f


def usable():
    """Does this PC give a context of that kind, and does it work?"""
    c, s = QOpenGLContext(), QOffscreenSurface()
    c.setFormat(look())
    if not c.create():
        return False
    s.setFormat(c.format())
    s.create()
    ok = s.isValid() and c.makeCurrent(s)
    c.doneCurrent()
    return ok


class Ground(QOpenGLWindow):
    """Draws one Above. view.draw(painter, self.ground) says when the ground is due."""

    def __init__(self, view, colours, failed):
        super().__init__()
        self.v, self.colours, self.failed = view, colours, failed
        self.made, self.n, self.prog, self.buf, self.bad = None, 0, None, None, False
        f = look()
        f.setSwapInterval(0)                        # never holds up the window to wait for the screen: soon() keeps the time, and Windows only puts whole pictures on the screen
        self.setFormat(f)
        self.last, self.wait = 0.0, QTimer(self)
        self.wait.setSingleShot(True)
        self.wait.setTimerType(Qt.PreciseTimer)
        self.wait.timeout.connect(self.now)

    def soon(self):
        """A new picture, at most one for each of the screen. Not by update() alone: Qt's own clock for that made 60 a second on a 144 Hz screen."""
        if not self.wait.isActive():
            due = self.last + 1 / max(self.screen().refreshRate(), 30) - time.perf_counter()
            self.wait.start(max(0, int(1000 * due)))

    def now(self):
        self.last, c = time.perf_counter(), self.context()
        if self.bad or c is not None and self.isExposed() and not c.makeCurrent(self):         # the driver was started again, for example
            return self.fail()
        self.update()
        QCoreApplication.sendEvent(self, QEvent(QEvent.UpdateRequest))

    def exposeEvent(self, ev):
        """The mouse goes through to Above. Qt's flag for it (open_) is not enough for a window inside another one; Windows passes a disabled one by."""
        super().exposeEvent(ev)
        self.pass_mouse()

    def event(self, ev):
        out = super().event(ev)
        if ev.type() == QEvent.WindowUnblocked:                  # a question was answered: Qt has switched its windows on again
            self.pass_mouse()
        return out

    def pass_mouse(self):
        ctypes.windll.user32.EnableWindow(ctypes.c_void_p(int(self.winId())), False)

    def initializeGL(self):
        g = QOpenGLShaderProgram(self)
        if not (g.addShaderFromSourceCode(QOpenGLShader.Vertex, VERT) and g.addShaderFromSourceCode(QOpenGLShader.Fragment, FRAG) and g.link()):
            return self.fail()
        self.prog, self.made = g, None
        self.buf = QOpenGLBuffer(QOpenGLBuffer.VertexBuffer)
        if not self.buf.create():
            self.fail()

    def fail(self):
        if not self.bad:
            self.bad = True
            QTimer.singleShot(0, self.failed)       # not from inside its own drawing

    def paintGL(self):
        if self.bad:
            return
        p = QPainter(self)
        try:
            self.v.draw(p, self.ground)
        finally:
            p.end()

    def ground(self, p, ma, mu, k, wide):
        """ma, mu: the metre in the middle of the picture; k: px for a metre; wide: px of a full pedal."""
        v = self.v
        p.beginNativePainting()
        try:
            gl, dpr = self.context().functions(), self.devicePixelRatio()
            self.buf.bind()
            if self.made is not v.sc:
                data = shapes(v, self.colours)
                self.made, self.n = v.sc, len(data)
                self.buf.allocate(data.tobytes(), data.nbytes) if self.n else self.buf.allocate(8)
            self.prog.bind()
            gl.glViewport(0, 0, round(self.width() * dpr), round(self.height() * dpr))
            gl.glEnable(GL_MULTISAMPLE)
            gl.glEnable(GL_BLEND)
            gl.glBlendFuncSeparate(GL_SRC_ALPHA, GL_ONE_MINUS_SRC_ALPHA, GL_ONE, GL_ONE_MINUS_SRC_ALPHA)
            self.prog.setUniformValue(self.prog.uniformLocation('view'), self.width() / 2, self.height() / 2, v.shift.x(), v.shift.y())
            self.prog.setUniformValue(self.prog.uniformLocation('world'), float(ma - v.zero[0]), float(mu - v.zero[1]), float(k), float(wide))
            at, used = 0, []
            for name, n in PARTS:
                loc = self.prog.attributeLocation(name)
                self.prog.enableAttributeArray(loc)
                self.prog.setAttributeBuffer(loc, GL_FLOAT, at * 4, n, WIDE * 4)
                at, used = at + n, used + [loc]
            gl.glDrawArrays(GL_TRIANGLES, 0, self.n)
            for loc in used:
                self.prog.disableAttributeArray(loc)
            self.buf.release()
            self.prog.release()
        finally:
            p.endNativePainting()


def open_(view, colours, failed):
    """(window, its container over `view`), or None where there is no real screen."""
    if QGuiApplication.platformName() != 'windows' or not usable():
        return None
    g = Ground(view, colours, failed)
    g.setFlag(Qt.WindowTransparentForInput, True)
    box = QWidget.createWindowContainer(g, view)
    box.setAttribute(Qt.WA_TransparentForMouseEvents)
    box.setFocusPolicy(Qt.NoFocus)
    box.setGeometry(view.rect())
    box.show()
    return g, box
