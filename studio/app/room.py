"""Parts that give way when the window is small. A window of Qt cannot be smaller than its tallest and its widest tab: on a
1920 x 1080 screen the play buttons were once below the edge for that reason.

    Flow   a row of small controls that goes on in a next row
    Tall   settings that scroll when there is no room for all of them, and look as before when there is
    Cut    one line of text that ends in "…" when there is no room for all of it; the pop-up has the whole"""
from PySide6.QtCore import QPoint, QRect, QSize, Qt
from PySide6.QtGui import QPainter
from PySide6.QtWidgets import QAbstractSpinBox, QComboBox, QFrame, QLabel, QLayout, QScrollArea, QSizePolicy, QSlider


class Cut(QLabel):
    def setText(self, s):
        super().setText(s)
        self.setToolTip(s)

    def paintEvent(self, ev):
        p, r = QPainter(self), self.contentsRect()
        p.drawText(r, self.alignment(), self.fontMetrics().elidedText(self.text(), Qt.ElideRight, r.width()))


class Flow(QLayout):
    def __init__(self, gap=4):
        super().__init__()
        self.items, self.gap = [], gap
        self.setContentsMargins(0, 0, 0, 0)

    def addItem(self, x):
        self.items.append(x)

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
        """Puts them in rows as wide as r (do), and says how high that is."""
        x, y, high = r.x(), r.y(), 0
        for it in self.items:
            if it.isEmpty():
                continue
            s = it.sizeHint()
            if x > r.x() and x + s.width() > r.x() + r.width():
                x, y, high = r.x(), y + high + self.gap, 0
            if do:
                it.setGeometry(QRect(QPoint(x, y), s))
            x, high = x + s.width() + self.gap, max(high, s.height())
        return y + high - r.y()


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
