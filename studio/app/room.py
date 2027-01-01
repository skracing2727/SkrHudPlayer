"""Parts that give way when the window is small. A window of Qt cannot be smaller than its tallest and its widest tab: on a
1920 x 1080 screen the play buttons were once below the edge for that reason.

    Flow   a row of controls that goes on in a next row; box: some of them that stay together
    Tall   settings that scroll when there is no room for all of them, and look as before when there is
    Cut    one line of text that ends in "…" when there is no room for all of it; the pop-up has the whole
    Still  a few words that change many times a second"""
from PySide6.QtCore import QPoint, QRect, QSize, Qt
from PySide6.QtGui import QPainter
from PySide6.QtWidgets import QAbstractSpinBox, QComboBox, QFrame, QHBoxLayout, QLabel, QLayout, QScrollArea, QSizePolicy, QSlider, QSpacerItem, QWidget


class Cut(QLabel):
    def setText(self, s):
        super().setText(s)
        self.setToolTip(s)

    def paintEvent(self, ev):
        p, r = QPainter(self), self.contentsRect()
        p.drawText(r, self.alignment(), self.fontMetrics().elidedText(self.text(), Qt.ElideRight, r.width()))


class Still(QWidget):
    """Words that change at every move of the mouse, in a place of a fixed width, to its right. Not a QLabel: each setText of one makes Qt lay out the page again, and then the
    whole window was drawn again (the list, every button): 37 ms of every picture on the Race director page [measured 1 Jan 2027]."""

    def __init__(self, s, width):
        super().__init__()
        self.s = s
        self.setFixedWidth(width)

    def text(self):
        return self.s

    def setText(self, s):
        if s != self.s:
            self.s = s
            self.update()

    def paintEvent(self, ev):
        p = QPainter(self)
        p.setPen(self.palette().windowText().color())
        p.drawText(self.rect(), Qt.AlignRight | Qt.AlignVCenter, self.s)


class Flow(QLayout):
    def __init__(self, gap=4):
        super().__init__()
        self.items, self.gap, self.share = [], gap, {}            # share: id of an item -> its part of the room that is left in its row
        self.setContentsMargins(0, 0, 0, 0)

    def addItem(self, x):
        self.items.append(x)

    # the words of a QHBoxLayout, so that a row can become one of these without another change
    def addWidget(self, w, share=0):
        super().addWidget(w)
        if share:
            self.share[id(self.items[-1])] = share

    def addStretch(self, share=1):
        self.addItem(QSpacerItem(0, 0))
        self.share[id(self.items[-1])] = share

    def addSpacing(self, n):
        self.addItem(QSpacerItem(n, 0))

    def count(self):
        return len(self.items)

    def itemAt(self, i):
        return self.items[i] if 0 <= i < len(self.items) else None

    def takeAt(self, i):
        return self.items.pop(i) if 0 <= i < len(self.items) else None

    def expandingDirections(self):
        return Qt.Orientation(0)

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, width):
        return self.place(QRect(0, 0, width, 0), False)

    def setGeometry(self, r):
        super().setGeometry(r)
        self.place(r, True)

    def minimumSize(self):
        """As wide as the widest of them. The height is asked for apart (heightForWidth)."""
        out = QSize()
        for x in self.items:
            out = out.expandedTo(x.minimumSize())
        return out

    def sizeHint(self):
        s = [x.sizeHint() for x in self.items]
        return QSize(sum(x.width() for x in s) + self.gap * max(0, len(s) - 1), max((x.height() for x in s), default=0))

    def place(self, r, do):
        """Puts them in rows as wide as r (do), and says how high that is. In a row all stand on one middle line; what is left of its width goes to those with a share."""
        rows, x = [[]], 0
        for it in self.items:
            if it.isEmpty() and not it.spacerItem():
                continue
            s = it.sizeHint().expandedTo(it.minimumSize())
            if rows[-1] and x + s.width() > r.width():
                rows.append([])
                x = 0
            if it.spacerItem() and not rows[-1]:
                continue                                    # no gap at the beginning of a row
            rows[-1].append((it, s))
            x += s.width() + self.gap
        y = r.y()
        for row in rows:
            high, left = max((s.height() for _, s in row), default=0), r.width() - sum(s.width() + self.gap for _, s in row) + self.gap
            parts, x = sum(self.share.get(id(it), 0) for it, _ in row), r.x()
            for it, s in row:
                w = min(s.width(), r.width()) + (max(0, left) * self.share[id(it)] // parts if id(it) in self.share else 0)
                if do:
                    it.setGeometry(QRect(x, y + (high - s.height()) // 2, w, s.height()))
                x += w + self.gap
            y += high + (self.gap if row is not rows[-1] else 0)
        return y - r.y()


def box(*xs, right=0):
    """Some controls that stay beside each other when their row wraps: a word and what it belongs to."""
    w = QWidget()
    w.setObjectName('together')
    w.setStyleSheet('#together { background:transparent; }')          # on a coloured panel too
    lay = QHBoxLayout(w)
    lay.setContentsMargins(0, 0, right, 0)
    for x in xs:
        lay.addWidget(x)
    return w


class Tall(QScrollArea):
    """inner: the widget with the settings. least: the height in pixels below which it does not go. window: Main, whose event filter keeps the
    wheel from changing a slider that the mouse passes while it scrolls."""

    def __init__(self, inner, least, window):
        super().__init__()
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Maximum)       # never higher than what is in it
        self.setMinimumHeight(least)
        self.setWidget(inner)
        for x in inner.findChildren(QSlider) + inner.findChildren(QAbstractSpinBox) + inner.findChildren(QComboBox):
            x.setProperty('no_wheel', True)
            x.setFocusPolicy(Qt.StrongFocus)
            x.installEventFilter(window)

    def sizeHint(self):
        s = self.widget().sizeHint()                       # Qt's own stops at 24 lines
        return QSize(s.width() + self.verticalScrollBar().sizeHint().width(), s.height())

    def minimumSizeHint(self):
        return QSize(self.widget().minimumSizeHint().width() + self.verticalScrollBar().sizeHint().width(), self.minimumHeight())
