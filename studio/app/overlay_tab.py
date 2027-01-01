"""The Overlay tab: place and size everything the OBS overlay shows.

Studio holds the layout (one JSON file per layout in overlays\\) and pushes it
to the page in ../overlay, which is shown here with handles and is the same
page OBS loads. Every change is saved at once; Undo takes it back.

  Canvas      the page itself (Chromium in the window), also takes pictures dropped on it
  OverlayTab  the tab: list of elements, canvas, settings of one element, the preview below
  CarsDialog, TyresDialog, JokesDialog   the three windows for numbers, tyre names and jokes

How a change goes: a control or the canvas -> change() (undo, the change itself) -> push() -> the page, and
0.4 s later write() -> the file. Whoever adds a control calls change(), never layout_d directly.

What the main window (app/main.py) does with it: set_race() when a replay is opened, marked() when a verdict or a
comment changes; and it puts its own functions in place of turned, clip, cut_scene, clip_running and cars_changed.
app/remote.py (studioctl.py) uses the same methods as the buttons.

Threads: everything here is the window's thread, except tick(), which the server's threads call.
Files: overlays\\<name>.json, overlay_cars.json, jokes.json, and the settings that begin with "overlay_".

Names: id_ = an element's key in the layout, e = the element, o = e['opts'], its own settings, els = all
elements; k = chosen width / 1920; "book" = overlay_cars.json; t = seconds in the replay."""
import base64
import copy
import hashlib
import json
import os
import re
import time

from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QPointF, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QColorSpace, QImage, QImageReader, QImageWriter
from PySide6.QtWebEngineCore import QWebEngineSettings
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QCheckBox, QColorDialog, QComboBox, QCompleter, QDialog,
                               QDialogButtonBox, QFileDialog, QGridLayout, QGroupBox, QHBoxLayout, QInputDialog,
                               QLabel, QLineEdit, QListWidget, QListWidgetItem, QMessageBox, QPushButton, QRadioButton, QScrollArea,
                               QSlider, QSpinBox, QSplitter, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

import comments
import drivers
import ingame
import tips
import overlaydata
import overlayserver
import raceread
import rf2
import room
import savefile
import shapes

# id, column name, width, alignment, on at first
# a new column also needs a line in COLS of overlay/overlay.js
COLS = [('pos', 'Position', 44, 'c', True), ('bar', 'Colour bar', 14, 'c', True), ('num', 'Car number', 66, 'c', False),
        ('drv', 'Driver', 150, 'l', True), ('cls', 'Class', 120, 'l', False), ('gap', 'Gap to leader', 100, 'r', True),
        ('int', 'Gap to car ahead', 100, 'r', False), ('last', 'Last lap', 100, 'r', False),
        ('best', 'Best lap', 100, 'r', False), ('lap', 'Lap', 50, 'c', False), ('gain', 'Places gained', 60, 'c', True),
        ('stops', 'Pit stops', 60, 'c', False), ('still', 'Last stop: time stopped', 80, 'r', False), ('lane', 'Last stop: time in pit lane', 80, 'r', False),
        ('pit', 'In pit', 56, 'c', True), ('wheel', 'Front wheel lost', 70, 'c', False),
        ('drs', 'DRS: amber = in range, green = activated', 56, 'c', False),
        ('tyre', 'Tyre type', 60, 'c', False), ('stint', 'Laps since stop', 60, 'c', False),
        ('dmg', 'Damage (from a recording)', 50, 'c', False),
        ('dmgp', 'Car intact % (as TinyPedal)', 70, 'r', False)]
EVENTS = [('contact', 'Contact', True), ('wall', 'Wall', True), ('kerb', 'Kerb or ground hit', False), ('off track', 'Off track', True), ('spin', 'Spin', True), ('slide', 'Big slide', False), ('close rejoin', 'Close rejoin after a pit stop', True), ('pit swap', 'Place won in the pits', True), ('wheel off', 'Wheel lost', True), ('wing off', 'Wing lost', True), ('retired', 'Car drops out', True), ('rejoined', 'Car is back after a tow', True), ('finish', 'Finish', True),
          ('pit stop', 'Pit stop', True), ('driver change', 'Driver change', False), ('fastest lap', 'Fastest lap', True), ('pass', 'Passes', False),
          ('side by side', 'Side by side, no pass', False)]
# Sizes the OBS source can have. The layout itself is always kept in 1920 x 1080
# and the page scales it, so changing the size never moves or blurs anything.
SIZES = [(1280, 720, '720p'), (1920, 1080, '1080p'), (2560, 1440, '1440p'), (3840, 2160, '4K')]
OWN = ('text', 'logo')          # elements you add and can remove
COLNAME = {c[0]: c[1] for c in COLS}
FONTS = ['Bahnschrift', 'Segoe UI', 'Arial', 'Arial Narrow', 'Impact', 'Consolas', 'Trebuchet MS', 'Verdana']      # must be on the PC: the page loads none, and shows Segoe UI instead of one that is missing


def _el(type_, name, x, y, w, h, fs, z, **opts):
    """One element with the settings that all have. x, y, w, h, fs (text size), rad (round corners): in 1920 x 1080;
    z: layer, higher = in front; op, bga: visibility and background in %; when: the scenes it is in ("Show").
    CAREFUL: on is True, and _merge puts a new element into every saved layout. So it would be on air at once for
    everybody: set ['on'] = False after it in default_layout, as for the pits."""
    return dict(type=type_, name=name, on=True, x=x, y=y, w=w, h=h, fs=fs, z=z, op=100, bg='#14171d', bga=88,
                fg='#f1f3f6', acc='#6fd3e8', rad=8, when='always', lock=False, opts=opts)


def default_layout():
    """A new layout with every element there is. A saved one gets what is missing from here (_merge), so an element or
    setting that is new in this version appears in old layouts with the values below: pick them with that in mind."""
    cols = [dict(id=i, w=w, al=a, on=on) for i, _, w, a, on in COLS]
    tw = sum(c['w'] for c in cols if c['on'])
    e = dict(title=_el('title', 'Title', 50, 50, 330, 58, 32, 6, text='REPLAY'),
             lap=_el('lap', 'Lap counter', 50, 112, 150, 48, 25, 5, total=0),
             clock=_el('clock', 'Race clock', 204, 112, 176, 48, 25, 4, dec=0),
             track=_el('track', 'Track', 50, 176, tw, 48, 21, 3, text='', len=True, sectors=False),
             tower=_el('tower', 'Timing tower', 50, 240, tw, 34 * 18, 20, 2, cols=cols, fit=True, rows=17, head=True,
                       each=10, rest=20, names='ini', live=True, gapd=3, lapd=3, order='class', badge=True, mark=True, watched=True, gone=True),
             map=_el('map', 'Track map', 1540, 40, 340, 420, 18, 1, line=7, dot=11, label='pos', sect=True, yellow=True, pit='file'))
    kinds = {k: on for k, _, on in EVENTS}
    e.update(card=_el('card', 'Car on camera', 680, 790, 720, 132, 22, 7, speed=True, gear=True, pedals=True, drs=True, tyre=True, circ=True, dmg=True, dmgp=True),
             timeline=_el('timeline', 'Event timeline', 50, 938, 1820, 116, 17, 8, laps=5, labels=True, names='tla', future=False, focus=False, kinds=dict(kinds)),
             flag=_el('flag', 'Yellow flag', 760, 50, 400, 54, 28, 9, text='YELLOW FLAG', sector=True),
             log=_el('log', 'Event log', 1440, 560, 430, 210, 18, 10, rows=6, focus=False, kinds=dict(kinds, **{'pass': True})))
    e['comment'] = _el('comment', 'Comment bar', 680, 690, 720, 84, 28, 11, before=2, hold=5, after=8, only=False, focus=False,
                       jokes=False, share=40, lang='none', kinds=dict(kinds, start=True, **{'pass': True}))
    # place, size and ranges as in the race HUD (its [Radar] settings)
    e['radar'] = _el('radar', 'Radar', 804, 166, 320, 320, 18, 1, ahead=15, behind=15, side=20, road=True, swing=False)
    e['radar'].update(bga=0)
    e['radarout'] = _el('radar', 'Radar, outside cameras', 1580, 480, 300, 300, 18, 1, ahead=15, behind=15, side=20, road=True, swing=True, view='out')
    e['radarout'].update(bga=0, on=False)
    e['pits'] = _el('pits', 'Pit timeline', 480, 566, 960, 104, 24, 1, stay=8, still=True, names='sur')
    e['pits']['on'] = False
    e['lights'] = _el('lights', 'Start lights', 760, 250, 400, 84, 20, 12, stay=4)
    e['grid'] = _el('grid', 'Starting grid', 560, 330, 800, 640, 26, 13, text='STARTING GRID', names='full', cols=2, num=True, rows=0)
    e['grid']['when'] = 'before'
    e['result'] = _el('result', 'Finish order', 560, 150, 800, 860, 26, 14, text='RESULT', names='full', num=True, gap=True, rows=0)
    e['result']['when'] = 'finish'
    e['flag'].update(bg='#f6c343', fg='#111111', bga=100)
    e['log']['on'] = False
    e['map'].update(bga=0, acc='#b9c0cc')
    return dict(font='Bahnschrift', elements=e)


def own_per_scene(els):
    """Each scene has its own logos and texts (user, 21 Dec 2026): one shown in several scenes
    becomes a copy for each, at the same place, ticked as it was. Each is then moved, ticked
    and removed on its own. How many were split."""
    n = 0
    # "always" was in all three scenes, "race" in the race and the finish
    for id_, e in list(els.items()):
        if e.get('type') not in OWN or e.get('when', 'always') not in ('always', 'race'):
            continue
        n += 1
        scenes = ('before', 'run', 'finish') if e.get('when', 'always') == 'always' else ('run', 'finish')
        e['when'] = scenes[0]
        for w in scenes[1:]:
            # text1, logo2 ...: the first name that is free
            k = next('%s%d' % (e['type'], i) for i in range(1, 99999) if '%s%d' % (e['type'], i) not in els)
            els[k] = dict(json.loads(json.dumps(e)), when=w)
    return n


def cols_width(cols):
    """Of the timing tower. Columns "in turns" share one place, as wide as the widest."""
    return sum(c['w'] for c in cols if c['on'] and not c.get('turn')) + max([c['w'] for c in cols if c['on'] and c.get('turn')], default=0)


def _merge(base, got):
    """A saved layout, with anything a newer version added filled in."""
    for k, v in base.items():
        if isinstance(v, dict) and isinstance(got.get(k), dict):
            _merge(v, got[k])
        elif k not in got:
            got[k] = copy.deepcopy(v)
    return got


def _check(els):
    """ValueError when an element is no element: the window and the page need these of each."""
    for id_, e in els.items():
        if not isinstance(e, dict) or not isinstance(e.get('opts'), dict) or not isinstance(e.get('type'), str) \
                or not all(isinstance(e.get(k), (int, float)) for k in 'xywhz'):
            raise ValueError('its element "%s" is not whole' % id_)


def unique_z(els):
    """Every element gets a layer number of its own, and the picture stays as it
    was: of two with the same number the later one was drawn in front."""
    for n, k in enumerate(sorted(els, key=lambda k: els[k]['z'])):
        els[k]['z'] = n + 1


def front_first(els):
    """The ids, the one in front first, as the page draws them."""
    return sorted(reversed(list(els)), key=lambda k: -els[k]['z'])


class CarsDialog(QDialog):
    """Number, three letters and colour per car. Number and colour belong to
    the car's .VEH file, the letters to the driver: both carry over to other
    races. The replay has no race numbers: they come from the recorder or are
    typed here."""

    def __init__(self, parent, race, book, data):
        super().__init__(parent)
        self.setWindowTitle('Cars')
        self.resize(780, 620)
        v = QVBoxLayout(self)
        v.addWidget(QLabel('Numbers come from the recorder plugin\'s file or rF2\'s results file of the same race, when there is one, else from the name of the car file if it begins with one. Type here to change or add one.'))
        ids = [c for c, r in race['roster'].items() if not r.get('safetyCar')]
        each = sorted(((r, n) for r in ids for n in drivers.names(race, r)), key=lambda x: (race['roster'][x[0]].get('vehicle', ''), x[0]) if any(len(drivers.names(race, c)) > 1 for c in ids) else x[1])
        self.t = QTableWidget(len(each), 5)
        self.t.setHorizontalHeaderLabels(['Driver', 'Car file', 'Number', '3 letters', 'Colour'])
        self.t.verticalHeader().hide()
        # one line per driver of each car: the number and colour are the car's, the letters the driver's
        self.rows = []
        for i, (c, drv) in enumerate(each):
            r = race['roster'][c]
            veh = '%s|%s' % (race['mod'], r.get('vehicle', ''))
            a, b = book['veh'].get(veh, {}), book['drv'].get(drv, {})
            for j, txt in enumerate((drv, r.get('vehicle', ''), a.get('num', ''), b.get('tla', ''))):
                it = QTableWidgetItem(txt)
                if j < 2:
                    it.setFlags(Qt.ItemIsEnabled)
                if j == 2 and not txt:
                    it.setText(data.nums.get(c, ''))
                self.t.setItem(i, j, it)
            btn = QPushButton()
            btn.setProperty('col', a.get('col', ''))
            btn.clicked.connect(lambda _=False, b=btn: self.colour(b))
            self.auto(btn)
            self.show_colour(btn)
            self.t.setCellWidget(i, 4, btn)
            self.rows.append((veh, drv))
        for j, w in enumerate((240, 210, 80, 80, 120)):
            self.t.setColumnWidth(j, w)
        v.addWidget(self.t)
        v.addWidget(QLabel('Per car model: the class it races in, for example GTE, and the colour of that class. Cars with the same class name are ranked together.'))
        self.cls = []
        for cls in sorted({race['roster'][c].get('carClass', '') for c in ids}):
            one = next(c for c in ids if race['roster'][c].get('carClass', '') == cls)
            row = QHBoxLayout()
            row.addWidget(QLabel(cls or '(no class)'))
            name = QLineEdit(data.group(one))
            name.setFixedWidth(150)
            btn = QPushButton()
            btn.setProperty('col', book.get('grp', {}).get(data.group(one), ''))
            btn.clicked.connect(lambda _=False, b=btn: self.colour(b))
            self.auto(btn)
            self.show_colour(btn)
            btn.setFixedWidth(110)
            row.addStretch(1)
            row.addWidget(name)
            row.addWidget(btn)
            v.addLayout(row)
            self.cls.append((cls, name, btn))
        # as it was when the window opened: into() only saves what is different
        self.was = [self.row_now(i) for i in range(len(self.rows))]
        self.was_cls = [(name.text(), btn.property('col')) for _, name, btn in self.cls]
        bb = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        v.addWidget(bb)

    def auto(self, b):
        """Right-click: back to the automatic colour, as in Tyres."""
        b.setToolTip('Click to pick a colour, right-click for the automatic one')
        b.setContextMenuPolicy(Qt.CustomContextMenu)
        b.customContextMenuRequested.connect(lambda _, b=b: (b.setProperty('col', ''), self.show_colour(b)))

    def show_colour(self, b):
        c = b.property('col')
        b.setText(c or 'automatic')
        b.setStyleSheet('background:%s;color:#111;padding:2px' % c if c else 'padding:2px')

    def colour(self, b):
        c = QColorDialog.getColor(QColor(b.property('col') or '#4fd3e0'), self)
        if c.isValid():
            b.setProperty('col', c.name())
            self.show_colour(b)

    def into(self, book):
        """Only what was changed here: a value from the recorder stays the
        recorder's, and one of two cars with the same file does not undo the other."""
        for (cls, name, btn), was in zip(self.cls, self.was_cls):
            if name.text() != was[0]:
                book['cls'].setdefault(cls, {})['group'] = name.text().strip()
            # the colour is kept under the class name: a new name takes the colour along
            if btn.property('col') != was[1] or name.text() != was[0] and btn.property('col'):
                book.setdefault('grp', {})[name.text().strip()] = btn.property('col')
        for i, (veh, drv) in enumerate(self.rows):
            now = self.row_now(i)
            for k, v, w in zip(('num', 'tla', 'col'), now, self.was[i]):
                if v != w:
                    book['drv' if k == 'tla' else 'veh'].setdefault(drv if k == 'tla' else veh, {})[k] = v

    def row_now(self, i):
        return (self.t.item(i, 2).text().strip().lstrip('#'), self.t.item(i, 3).text().strip()[:4],
                self.t.cellWidget(i, 4).property('col') or '')


class TyresDialog(QDialog):
    """A name and a colour for each tyre type the race used, per car class.
    The replay has only a number. Kept for every other race with that class."""

    def __init__(self, parent, race, book, data):
        super().__init__(parent)
        self.setWindowTitle('Tyres')
        self.resize(1000, 560)
        v = QVBoxLayout(self)
        x = QLabel('The replay only has a number for each tyre type. Give it a name and a colour here: they are used on the overlay and remembered '
                   'for this car class. Soft, medium, hard and wet get their usual colour by themselves.')
        x.setWordWrap(True)
        v.addWidget(x)
        seen = {}
        for c, rows in race['raw']['tyre'].items():
            r = race['roster'].get(c, {})
            for k, (t, ty) in enumerate(rows):
                if k + 1 < len(rows) and rows[k + 1][0] <= data.green:
                    continue                        # swapped again before the start
                for n in set(ty):
                    d = seen.setdefault((r.get('carClass', ''), n), {})
                    d[drivers.at(race, c, t)] = min(t, d.get(drivers.at(race, c, t), 1e9))
        self.t = QTableWidget(len(seen), 5)
        self.t.setHorizontalHeaderLabels(['Car class', 'Type', 'Name', 'Colour', 'Used by (race time it was first on the car)'])
        self.t.verticalHeader().hide()
        self.rows = []
        for i, ((cls, n), who) in enumerate(sorted(seen.items())):
            used = ', '.join('%s %s' % (w, 'start' if t <= data.green else raceread.clock(t - data.green).split('.')[0])
                             for w, t in sorted(who.items(), key=lambda q: q[1]))
            mine = (book['cls'].get(cls, {}).get('ty') or {}).get(str(n), {})
            for j, txt in enumerate((cls, 'type %d' % (n + 1), data.names_for(cls).get(n, ''), '', used)):
                it = QTableWidgetItem(txt)
                if j != 2:
                    it.setFlags(Qt.ItemIsEnabled)
                it.setToolTip(txt if j != 2 else 'For example Soft')
                self.t.setItem(i, j, it)
            b = QPushButton()
            b.setProperty('col', mine.get('col', ''))
            b.setToolTip('Click to pick a colour, right-click for the automatic one')
            b.clicked.connect(lambda _=False, b=b: self.colour(b))
            b.setContextMenuPolicy(Qt.CustomContextMenu)
            b.customContextMenuRequested.connect(lambda _, b=b: (b.setProperty('col', ''), self.show_colours()))
            self.t.setCellWidget(i, 3, b)
            self.rows.append((cls, n))
        self.was = [self.now(i) for i in range(len(self.rows))]
        self.t.itemChanged.connect(lambda it: self.show_colours())
        self.show_colours()
        for j, w in enumerate((250, 60, 170, 110, 380)):
            self.t.setColumnWidth(j, w)
        v.addWidget(self.t)
        bb = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        v.addWidget(bb)

    def now(self, i):
        return self.t.item(i, 2).text().strip(), self.t.cellWidget(i, 3).property('col') or ''

    def show_colours(self):
        for i in range(len(self.rows)):
            name, col = self.now(i)
            b = self.t.cellWidget(i, 3)
            c = col or overlaydata.tyre_colour(name)
            b.setText('' if col else 'by name' if c else 'none')
            b.setStyleSheet('background:%s;color:#111;padding:2px' % c if c else 'padding:2px')

    def colour(self, b):
        c = QColorDialog.getColor(QColor(b.property('col') or '#ffffff'), self)
        if c.isValid():
            b.setProperty('col', c.name())
            self.show_colours()

    def into(self, book):
        for (cls, n), was, i in zip(self.rows, self.was, range(len(self.rows))):
            for k, v, w in zip(('name', 'col'), self.now(i), was):
                if v != w:
                    book['cls'].setdefault(cls, {}).setdefault('ty', {}).setdefault(str(n), {})[k] = v


# Pictures that can be added. The last ones a browser cannot show: always converted.
PICS = tuple(overlayserver.LOGOS) + ('.bmp', '.tif', '.tiff', '.tga', '.ico')


def lossless(path):
    """A logo in its smallest lossless form: (bytes, extension, width, height),
    or None if it is no picture. It becomes lossless WebP, the same picture
    pixel for pixel, if that is smaller. The file is kept as it is when it
    already is the best there is: SVG (no pixels, sharp at any size), moving
    pictures, more than 8 bits a colour, its own colour profile, or a JPG or
    WebP that converting would only make bigger."""
    ext = os.path.splitext(path)[1].lower()
    if ext not in PICS:
        return None
    with open(path, 'rb') as f:
        data = f.read()
    r = QImageReader(path)
    r.setDecideFormatFromContent(True)
    if ext == '.tga' or not r.canRead():        # TGA has no mark of its own: go by the name
        r = QImageReader(path)
    r.setAutoTransform(True)                    # a photo's "this side up" mark, as the browser does
    # acTL = the mark of a moving PNG, of which Qt reads only the first picture
    moving = r.imageCount() > 1 and ext != '.ico' or b'acTL' in data[:4096]
    size = r.size()
    kind = bytes(r.format()).decode().lower().replace('jpeg', 'jpg')
    if b'<svg' in data[:65536] or ext == '.svg':
        kind = 'svg'
    img = r.read() if kind != 'svg' else None
    w, h = (img.width(), img.height()) if img and not img.isNull() else (size.width(), size.height())
    if w < 1 or h < 1:
        return None
    own = '.' + kind if '.' + kind in overlayserver.LOGOS else None      # what it really is, not what it is called
    if img is not None and not img.isNull() and not moving:
        space = img.colorSpace()
        profile = space.isValid() and space != QColorSpace(QColorSpace.SRgb)
        # converting would lose something (colour profile, 16 bits): only when a browser could not show it otherwise
        if not own or not (profile or img.depth() > 32 or img.format() == QImage.Format_Grayscale16):
            if profile:
                img.convertToColorSpace(QColorSpace(QColorSpace.SRgb))
            img = img.convertToFormat(QImage.Format_ARGB32 if img.hasAlphaChannel() else QImage.Format_RGB32)
            b = QByteArray()
            out = QBuffer(b)
            out.open(QIODevice.WriteOnly)
            wr = QImageWriter(out, b'webp')
            wr.setQuality(100)                  # 100 = lossless in Qt's WebP writer
            # read back and compared: "lossless" is checked, not believed
            back = QImage.fromData(b, 'webp') if wr.write(img) else QImage()
            p = QImage.Format_ARGB32_Premultiplied
            same = not back.isNull() and back.convertToFormat(p) == img.convertToFormat(p)
            if same and (not own or len(b) < len(data)):
                return bytes(b), '.webp', w, h
    return (data, own, w, h) if own else None


class JokesDialog(QDialog):
    """Your own jokes, kept in jokes.json beside Studio."""
    COLS = [('en', 'English')] + comments.LANGS

    def __init__(self, parent, path):
        super().__init__(parent)
        self.setWindowTitle('Your jokes')
        self.resize(1150, 560)
        self.path, self.raw = path, {}
        try:
            self.raw = savefile.load(path)             # not readable or damaged: the caller says so, nothing is overwritten
        except FileNotFoundError:
            pass
        if not isinstance(self.raw, dict) or not all(isinstance(self.raw.get(k) or [], list) for k, _ in comments.MOMENTS):
            raise ValueError('it is not a list of jokes')
        v = QVBoxLayout(self)
        x = QLabel('These are used together with the built-in jokes. Write {driver}, {other} or {place} and the name or position is filled in. '
                   'English is needed, the other languages are optional.<br>For contacts {driver} is the car that hit {other}. Only some contact '
                   'records tell that, so start a joke with "{driver} and {other}" if it may be used for any contact.')
        x.setWordWrap(True)
        v.addWidget(x)
        self.t = QTableWidget(0, 1 + len(self.COLS))
        self.t.setHorizontalHeaderLabels(['Moment'] + [n for _, n in self.COLS])
        self.t.verticalHeader().hide()
        self.t.setColumnWidth(0, 140)
        self.t.setColumnWidth(1, 380)
        self.t.setWordWrap(True)
        for k, _ in comments.MOMENTS:
            for j in self.raw.get(k) or []:
                if isinstance(j, (str, dict)):
                    self.add(k, dict(en=j) if isinstance(j, str) else j)
        self.t.resizeRowsToContents()
        v.addWidget(self.t, 1)
        row = QHBoxLayout()
        for label, fn in (('+ Joke', lambda: (self.add('pass', {}), self.t.scrollToBottom(), self.t.editItem(self.t.item(self.t.rowCount() - 1, 1)))),
                          ('Remove', lambda: self.t.currentRow() >= 0 and self.t.removeRow(self.t.currentRow()))):
            b = QPushButton(label)
            b.setAutoDefault(False)
            b.clicked.connect(lambda _=False, fn=fn: fn())
            row.addWidget(b)
        row.addStretch(1)
        bb = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        row.addWidget(bb)
        v.addLayout(row)

    def add(self, moment, joke):
        i = self.t.rowCount()
        self.t.insertRow(i)
        c = QComboBox()
        for k, label in comments.MOMENTS:
            c.addItem(label, k)
        c.setCurrentIndex(c.findData(moment))
        self.t.setCellWidget(i, 0, c)
        for n, (code, _) in enumerate(self.COLS):
            self.t.setItem(i, n + 1, QTableWidgetItem(joke.get(code) or ''))

    def write(self):
        d = {k: v for k, v in self.raw.items() if k not in dict(comments.MOMENTS)}     # moments Studio does not use stay in the file
        for i in range(self.t.rowCount()):
            j = {c: self.t.item(i, n + 1).text().strip() for n, (c, _) in enumerate(self.COLS)}
            if j['en']:
                d.setdefault(self.t.cellWidget(i, 0).currentData(), []).append({c: x for c, x in j.items() if x})
        return savefile.write_json(self.path, d, ensure_ascii=False, indent=1)


def dropped(ev):
    """The files being dragged in, if there is a picture among them."""
    got = [u.toLocalFile() for u in ev.mimeData().urls() if u.isLocalFile()]
    return got if any(os.path.splitext(f)[1].lower() in PICS for f in got) else []


class Canvas(QWebEngineView):
    """The page with the overlay. Pictures dropped on it become logos there;
    anything else is refused (the browser would open it instead of the page)."""
    files = Signal(list, QPointF)

    def dragEnterEvent(self, ev):
        if dropped(ev):
            ev.setDropAction(Qt.CopyAction)
            ev.accept()
        else:
            ev.ignore()

    dragMoveEvent = dragEnterEvent

    def dragLeaveEvent(self, ev):
        ev.accept()

    def dropEvent(self, ev):
        self.dragEnterEvent(ev)
        if ev.isAccepted():
            self.files.emit(dropped(ev), ev.position())


class OverlayTab(QWidget):
    """The Overlay tab. data_dir: Studio's folder with the user's files; load_settings(), save_settings(key=value);
    say(text): a line in the log. srv is None when port 8765 was taken: then the tab only says so, and every
    method the main window calls must do nothing (hence the many "if not self.srv")."""
    edited = Signal(object)                # from the page, on a server thread

    def __init__(self, data_dir, load_settings, save_settings, say):
        super().__init__()
        self.dir = os.path.join(data_dir, 'overlays')
        self.book_file = os.path.join(data_dir, 'overlay_cars.json')
        self.jokes_file = os.path.join(data_dir, 'jokes.json')
        # --- what is open and what the preview shows
        self.load_settings, self.save_settings, self.say = load_settings, save_settings, say
        self.race = self.data = self.name = None
        self.t, self.focus, self.playing = 0.0, None, None      # preview: time, car, (clock then, t then) while it runs
        self.following, self.obs_preview = True, False     # plain copies: the server threads read these
        self.undo_stack, self.undo_key, self.undo_t = [], None, 0      # whole layouts as text; what the last change was, and when
        self.sel, self.filling = 'tower', False      # filling: the program changes the list, not the user
        self.ev_list = []
        self.st = None                      # the settings as last read, for push
        self.book_d = self.cars_d = None    # the cars file; from it, what the page gets
        self.made_up = None                 # (name, contents) of a layout that Studio made in place of one it could not read
        self.jokes_d, self.jokes_at = {}, None
        # done: when the last car took the flag, the finish scene begins; note: (text beside the scenes, until when)
        self.done, self.clip_on, self.note = 0.0, False, ('', 0)
        self.clip_running = lambda: False     # does a clip or a video play now (the window says)
        self._cards, self.mark_due = (), False      # the comment cards; is a rebuild waiting (marked)
        self.mark_timer = QTimer(self)      # several marks in a row: one rebuild
        self.mark_timer.setSingleShot(True)
        self.mark_timer.setInterval(200)
        self.mark_timer.timeout.connect(self.marked_now)
        self.out_w = load_settings().get('overlay_size') or 1920
        self.pics = {}                      # logo file name -> its bytes as text, as kept in the layout file
        # 0.4 s after the last change: a spin box that runs or a held arrow key is one write of the file, not dozens
        self.saver = QTimer(self)
        self.saver.setSingleShot(True)
        self.saver.setInterval(400)
        self.saver.timeout.connect(self.write)
        try:
            self.srv = overlayserver.OverlayServer()
        except OSError as e:
            self.srv = None
            v = QVBoxLayout(self)
            v.addWidget(QLabel('The overlay needs port %d and it is in use (%s).\nIs another SKR rF2 Studio open? '
                               'Close it and start this one again.' % (overlayserver.PORT, e)))
            return
        self.logo_dir = self.srv.logo_dir = os.path.join(self.dir, 'logos')
        # on_edit comes on a server thread: as a signal it is handled on the window's thread
        self.srv.tick, self.srv.on_edit = self.tick, self.edited.emit
        self.edited.connect(self.page_edit)
        self.build()
        os.makedirs(self.dir, exist_ok=True)
        want = load_settings().get('overlay_layout') or 'My overlay'
        if want not in self.layouts():
            want = (self.layouts() or [want])[0]
        self.open_layout(want)
        QApplication.instance().aboutToQuit.connect(self.write)
        self.view.load(QUrl(self.srv.url + '?edit=' + self.srv.token))
        # the picture inside the game: there when "Show in" says so (app/shown.py), and OBS would show something too
        self.game = ingame.InGame(self.srv.url, lambda: self.race and (self.rf2_now() or self.obs_preview),
                                  lambda: (self.out_w, self.out_w * 9 // 16), self)
        QApplication.instance().aboutToQuit.connect(self.game.stop)
        kept = load_settings()                
        self.set_shown(where=kept.get('overlay_where') or 'obs', keep=False)

    # ------------------------------------------------------------ window
    def build(self):
        v = QVBoxLayout(self)
        top = room.Flow(6)
        top.addWidget(QLabel('Layout'))
        self.pick = QComboBox()
        self.pick.setMinimumWidth(180)
        self.pick.setToolTip('The overlay design in use. Make one per league with "Save as".')
        self.pick.activated.connect(lambda i: self.open_layout(self.pick.itemText(i)))
        top.addWidget(self.pick)
        for label, tip, fn in (('Save as…', 'A copy under a new name, for example one per league', self.save_as),
                               ('Undo', 'Take back the last change (Ctrl+Z on the canvas)', self.undo),
                               ('Cars…', 'Car numbers, three-letter names and colours', self.cars),
                               ('Tyres…', 'Name and colour of each tyre type', self.tyres),
                               ('Delete layout…', 'Deletes the whole layout whose name is in the box, not the element that is chosen. Asks first', self.delete_layout)):
            b = QPushButton(label)
            b.setToolTip(tip)
            b.clicked.connect(lambda _=False, fn=fn: fn())
            top.addWidget(b)
        top.addStretch(1)
        self.obs_lbl = QLabel('')
        top.addWidget(self.obs_lbl)
        top.addWidget(QLabel('Size'))
        self.size_box = QComboBox()
        for sw, sh, label in SIZES:
            self.size_box.addItem('%s  %d x %d' % (label, sw, sh), sw)
        self.size_box.setCurrentIndex(max(0, self.size_box.findData(self.out_w)))
        self.size_box.setToolTip('The width and height of your Browser source in OBS.\nEvery layout fits every size: nothing moves when you change it.')
        self.size_box.activated.connect(lambda i: self.set_size(self.size_box.itemData(i)))
        top.addWidget(self.size_box)
        b = QPushButton('Copy OBS address')
        b.setToolTip('OBS: add a Browser source with this address, and the width and height of the size chosen here')
        b.clicked.connect(self.copy_url)
        top.addWidget(b)
        v.addLayout(top)

        row = QHBoxLayout()
        row.addWidget(QLabel('<b>Scene</b>'))
        self.scene, self.scene_btns = self.load_settings().get('overlay_scene') or 'race', {}
        for key, label, tip in (('start', 'Start', 'Before the green light: banner, starting grid, start lights'),
                                ('race', 'Race', 'From the green light to the flag'),
                                ('finish', 'Finish', 'Once every car has taken the flag: the finish order')):
            b = QPushButton(label)
            b.setCheckable(True)
            b.setToolTip(tip + '.\nShows the elements of this scene and moves the preview there. "Show" of an element says in which scenes it is.')
            b.clicked.connect(lambda _=False, k=key: self.set_scene(k))
            row.addWidget(b)
            self.scene_btns[key] = b
        self.scene_btns[self.scene].setChecked(True)
        self.scene_lbl = QLabel('')
        row.addWidget(self.scene_lbl)
        row.addStretch(1)
        v.addLayout(row)

        sp = QSplitter(Qt.Horizontal)
        left = QWidget()
        lv = QVBoxLayout(left)
        lv.setContentsMargins(0, 0, 0, 0)
        lv.addWidget(QLabel('<b>Elements</b><br>tick = shown, top = in front'))
        self.list = QListWidget()
        self.list.setToolTip('Everything that can be on the overlay. Tick = shown. Click one to change it on the right. Drag it up to put it in front of the others.')
        self.list.setDragDropMode(QAbstractItemView.InternalMove)
        self.list.currentItemChanged.connect(lambda it, _: it and not self.filling and self.select(it.data(Qt.UserRole)))
        self.list.itemChanged.connect(self.ticked)
        self.list.model().rowsMoved.connect(lambda *_: QTimer.singleShot(0, self.layered))
        lv.addWidget(self.list, 1)
        row = room.Flow(6)
        a = QPushButton('+ Text')
        a.setToolTip('Add a line of your own text')
        a.clicked.connect(self.add_text)
        logo = QPushButton('+ Logos…')
        logo.setToolTip('Add one or more pictures (PNG, JPG, SVG, WebP, GIF, BMP, TIF, TGA, ICO). Add as many as you like.\nOr drag the files from Explorer onto the picture.')
        logo.clicked.connect(lambda: self.add_logos())
        self.rm = QPushButton('Remove')
        self.rm.setToolTip('Remove the selected text or logo')
        self.rm.clicked.connect(self.remove_own)
        row.addWidget(a)
        row.addWidget(logo)
        row.addWidget(self.rm)
        lv.addLayout(row)
        row = QHBoxLayout()
        row.addWidget(QLabel('Font'))
        self.font_box = QComboBox()
        self.font_box.addItems(FONTS)
        self.font_box.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)       # the longest name does not widen the window
        self.font_box.setMinimumContentsLength(10)
        self.font_box.setToolTip('The letters used on the whole overlay')
        self.font_box.activated.connect(lambda i: self.change('font', lambda: self.layout_d.update(font=FONTS[i])))
        row.addWidget(self.font_box, 1)
        lv.addLayout(row)
        row = QHBoxLayout()
        row.addWidget(QLabel('Behind it'))
        self.back = QComboBox()
        self.back.addItems(['Dark', 'Grey', 'Green', 'Picture…'])
        self.back.setToolTip('Only here in the editor. In OBS the background is always see-through.')
        self.back.activated.connect(self.set_back)
        row.addWidget(self.back, 1)
        lv.addLayout(row)
        sp.addWidget(left)

        self.view = Canvas()
        self.view.setAcceptDrops(True)
        # after the drop is over: a message box inside it would freeze Explorer
        self.view.files.connect(lambda f, p: QTimer.singleShot(0, lambda: self.add_logos(f, self.on_canvas(p))))
        self.setAcceptDrops(True)
        self.view.setMinimumSize(400, 225)
        self.view.setContextMenuPolicy(Qt.NoContextMenu)
        self.view.page().setBackgroundColor(QColor('#22262d'))
        self.view.settings().setAttribute(QWebEngineSettings.WebAttribute.ShowScrollBars, False)
        self.view.settings().setFontSize(QWebEngineSettings.FontSize.MinimumLogicalFontSize, 1)       # the picture is small here: letters under 6 px were drawn larger than they are, and ran into each other
        sp.addWidget(self.view)

        self.props = QScrollArea()
        self.props.setWidgetResizable(True)
        self.props.setMinimumWidth(400)
        self.props.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        sp.addWidget(self.props)
        sp.setStretchFactor(1, 1)
        sp.setSizes([200, 900, 400])
        v.addWidget(sp, 1)

        # What the editor shows. Nothing here moves rF2 or plays the video.
        grp = QGroupBox('Overlay preview')
        gv = QVBoxLayout(grp)
        gv.setContentsMargins(8, 4, 8, 6)
        bot = room.Flow(6)
        bot.addWidget(QLabel('Editor shows:'))
        f = self.follow_box = QRadioButton('rF2, live')
        f.setChecked(True)
        f.setToolTip('While rF2 plays this replay, the editor shows the same moment, as OBS does.\n'
                     'When a video or a clip starts, the editor goes back to this by itself.')
        bot.addWidget(f)
        p = self.prev_btn = QRadioButton('Preview at')
        p.setToolTip('The editor shows the moment chosen here, whatever rF2 does. This never moves rF2.\n'
                     'Moving the slider, picking an event, "run clock" or the Start and Finish scenes choose this.')
        bot.addWidget(p)
        self.ev_box = QComboBox()
        self.ev_box.setMinimumWidth(340)
        self.ev_box.setMaxVisibleItems(30)
        self.ev_box.setEditable(True)               # a long race has hundreds of events: type to find one
        self.ev_box.setInsertPolicy(QComboBox.NoInsert)
        self.ev_box.completer().setCompletionMode(QCompleter.PopupCompletion)
        self.ev_box.completer().setFilterMode(Qt.MatchContains)
        self.ev_box.completer().setCaseSensitivity(Qt.CaseInsensitive)
        self.ev_box.completer().setMaxVisibleItems(20)
        self.ev_box.lineEdit().setPlaceholderText('type a time, a name or a kind')
        self.ev_box.view().setUniformItemSizes(True)
        self.ev_box.view().setMinimumWidth(560)
        self.ev_box.setToolTip('Jump the preview to an event of the open race.\nClick in it and type part of a time, a name or a kind '
                               '(for example "contact") to find one in a long list.')
        self.ev_box.activated.connect(self.to_event)
        # typed text that is no event: back to the event the preview is at
        self.ev_box.lineEdit().editingFinished.connect(lambda: self.ev_box.currentIndex() >= 0 and self.ev_box.setEditText(self.ev_box.currentText()
                                                       if self.ev_box.findText(self.ev_box.currentText(), Qt.MatchFixedString) >= 0 else self.ev_box.itemText(self.ev_box.currentIndex())))
        bot.addWidget(self.ev_box)
        self.scrub = QSlider(Qt.Horizontal)
        self.scrub.setToolTip('Drag to see the overlay at another moment of the race. This does not move rF2.')
        self.scrub.valueChanged.connect(self.scrubbed)
        bot.addWidget(self.scrub, 1)
        self.t_lbl = QLabel('0:00')
        self.t_lbl.setMinimumWidth(64)
        self.t_lbl.setToolTip('The race time the preview is at')
        bot.addWidget(self.t_lbl)
        self.run = QCheckBox('run clock')
        self.run.setToolTip('Lets the preview time run on by itself, to see the overlay move.\nOnly the editor: it does not play the video and does not touch rF2.')
        self.run.toggled.connect(self.run_preview)
        bot.addWidget(self.run)
        # the user's own move, not one made by the program: the editor then shows the preview, and says so
        for sig in (self.scrub.actionTriggered, self.ev_box.activated):
            sig.connect(lambda *_: self.follow(False))
        f.toggled.connect(self.set_following)
        gv.addLayout(bot)
        bot = QHBoxLayout()
        p = self.obs_box = QCheckBox('Also send the preview to OBS when rF2 is not playing')
        p.setToolTip('For placing the source in OBS without rF2. As soon as rF2 plays this replay, OBS follows rF2 anyway.')
        p.toggled.connect(lambda on: setattr(self, 'obs_preview', on))
        bot.addWidget(p)
        bot.addStretch(1)
        self.shows_lbl = QLabel('')
        bot.addWidget(self.shows_lbl)
        gv.addLayout(bot)
        v.addWidget(grp)
        self.clockwork = QTimer(self)
        self.clockwork.timeout.connect(self.refresh)
        self.clockwork.start(250)                   # refresh(): the slider, the scene and the coloured lines

    def follow(self, on):
        """The editor shows rF2 (on) or the preview (off): the two round buttons."""
        (self.follow_box if on else self.prev_btn).setChecked(True)

    def set_following(self, on):
        self.following = on
        if on:
            self.run.setChecked(False)
        self.show_t()

    # ----------------------------------------------------------- layouts
    def layouts(self):
        try:
            return sorted(f[:-5] for f in os.listdir(self.dir) if f.endswith('.json'))
        except OSError:
            return []

    def path(self, name):
        return os.path.join(self.dir, name + '.json')

    def open_layout(self, name):
        """Read a layout, bring it up to this version and show it. OBS shows it at once.
        One that cannot be used, for whatever reason, is named and left as it is on the disk. The one that was open stays;
        at the start a new one with the usual values takes its place, so that Studio always opens."""
        self.write()
        was, self.name = (self.name, getattr(self, 'layout_d', None), self.sel, self.undo_stack), None      # no name: nothing is written meanwhile
        try:
            self.show_layout(self.read_layout(name))
        except Exception as e:                       # any error: a file can be changed by hand in every possible way
            text = 'The overlay layout "%s" could not be used (%s). It is left as it is on disk: %s' % (name, e, self.path(name))
            if was[0]:
                self.name, self.layout_d, self.sel, self.undo_stack = was
                self.fill_pick()
                self.fill_list()
                self.form()
                self.push()
                return QMessageBox.warning(self, 'Overlay', text)
            self.sel = 'tower'
            self.show_layout(default_layout())
            self.name = next(n for n in ('My overlay %d' % i for i in range(2, 9999)) if not os.path.exists(self.path(n)))
            self.start_trouble('%s. A new one, "%s", is used.' % (text, self.name))
            if isinstance(e, OSError):               # perhaps only for this moment: it stays the choice for the next start
                self.made_up = self.name, copy.deepcopy(self.layout_d)
                return self.fill_pick()              # and the new one gets a file with its first change (write)
            name = self.name
        self.name = name
        self.save_settings(overlay_layout=name)
        self.write()
        self.fill_pick()

    def start_trouble(self, text):
        """A layout could not be used while Studio starts. The window (say belongs to it) shows it when it is there."""
        getattr(getattr(self.say, '__self__', None), 'say_start', self.say)(text)

    def read_layout(self, name):
        """The layout of this name, brought up to this version; the usual one when there is no such file. Fails on a file
        that cannot be read or is no layout."""
        try:
            got = savefile.load(self.path(name))
        except FileNotFoundError:
            return default_layout()
        if not isinstance(got, dict) or not isinstance(got.get('elements', {}), dict):
            raise ValueError('it is not an overlay layout')
        self.unpack(got.pop('pictures', None) or {})
        d = _merge(default_layout(), got)
        cols = d['elements']['tower']['opts']['cols']          # columns a newer version added
        cols += [dict(id=i, w=w, al=a, on=False) for i, _, w, a, _ in COLS if i not in [c['id'] for c in cols]]
        cols[:] = [c for c in cols if c['id'] in COLNAME]
        _check(d['elements'])
        if own_per_scene(d['elements']):
            self.say('overlay: logos and texts shown in several scenes are now one per scene, each on its own')
        unique_z(d['elements'])
        return d

    def show_layout(self, d):
        """This layout in the window and on the page. Fails when it cannot be drawn."""
        self.layout_d = d
        self.undo_stack, self.undo_key = [], None
        if self.sel not in d['elements']:
            self.sel = 'tower'
        self.fill_list()
        self.form()
        self.push()

    def fill_pick(self):
        names = self.layouts()
        self.pick.clear()
        self.pick.addItems(names + [self.name] * (self.name not in names))      # a new one has no file yet
        self.pick.setCurrentText(self.name)

    def write(self):
        """The layout to its file, now. False: not saved yet, savefile keeps it and the window says so."""
        self.saver.stop()
        if not self.name or (self.name, self.layout_d) == self.made_up:       # nobody changed it: else each start with that file held leaves one more
            return True
        self.made_up = None
        pics = self.pack()
        return savefile.write_json(self.path(self.name), dict(self.layout_d, pictures=pics) if pics else self.layout_d, ensure_ascii=False, indent=1)

    # The layout file holds the logos themselves, so it can be copied to another
    # PC or folder on its own. overlays\\logos is only where the page reads them.
    def pack(self):
        """{file name: picture as base64} of the logos this layout uses."""
        out = {}
        for e in self.layout_d['elements'].values():
            n = e['opts'].get('file') if e['type'] == 'logo' else None
            if not n:
                continue
            if n not in self.pics:
                try:
                    with open(os.path.join(self.logo_dir, n), 'rb') as f:
                        self.pics[n] = base64.b64encode(f.read()).decode()
                except OSError:
                    continue
            out[n] = self.pics[n]
        return out

    def unpack(self, pics):
        """Put the pictures of a layout file where the page reads them."""
        for n, b in pics.items():
            # a layout can come from somebody else: only plain names of pictures, nothing outside the folder
            if n != os.path.basename(n) or re.search(r'[<>:"/\\|?*]', n) or os.path.splitext(n)[1].lower() not in overlayserver.LOGOS:
                continue
            try:
                data = base64.b64decode(b, validate=True)
                f = os.path.join(self.logo_dir, n)
                if not os.path.isfile(f):
                    os.makedirs(self.logo_dir, exist_ok=True)
                    with open(f, 'wb') as h:
                        h.write(data)
                self.pics[n] = b
            except (OSError, ValueError, TypeError) as x:
                self.say('overlay: the logo %s could not be read from the layout (%s)' % (n, x))

    def save_as(self):
        """A copy under a new name, which is then the one in use. The old one stays as it is."""
        name, ok = QInputDialog.getText(self, 'Save layout as', 'Name')
        name = re.sub(r'[<>:"/\\|?*]', '', name).strip(' .')
        if not ok or not name:
            return
        if name in self.layouts() and QMessageBox.question(self, 'Overlay', 'Replace the layout "%s"?' % name) != QMessageBox.Yes:
            return
        self.write()
        self.made_up = None
        was, self.name = self.name, name
        if not self.write():
            savefile.forget(self.path(name))
            self.name = was
            return QMessageBox.warning(self, 'Overlay', 'The layout could not be saved as "%s". The file could not be written. Is the disk full, the folder protected, or the file open in another program?' % name)
        self.save_settings(overlay_layout=name)
        self.fill_pick()
        self.say('overlay: layout saved as %s' % name)

    def delete_layout(self):
        if QMessageBox.question(self, 'Overlay', 'Delete the whole layout "%s"? This cannot be undone.' % self.name, QMessageBox.Yes | QMessageBox.Cancel, QMessageBox.Cancel) != QMessageBox.Yes:
            return
        self.saver.stop()
        try:
            os.remove(self.path(self.name))
        except FileNotFoundError:
            pass                                   # it never had a file, or it is gone already
        except OSError as e:
            return QMessageBox.warning(self, 'Overlay', 'The layout "%s" could not be deleted (%s).' % (self.name, e.strerror or e))
        savefile.forget(self.path(self.name))
        self.name = None
        self.open_layout((self.layouts() or ['My overlay'])[0])

    # ----------------------------------------------------------- changes
    def change(self, key, fn, form=False):
        """Every edit goes through here: undo, the change, push, save.
        key: what is changed. The same key again within a second is the same undo step; a key with the time in it is
        always a step of its own. fn: makes the change. form=True: the right-hand side must be made anew."""
        now = time.monotonic()
        if key != self.undo_key or now - self.undo_t > 1.0:      # one run of a spin box = one undo
            self.undo_stack = self.undo_stack[-99:] + [json.dumps(self.layout_d)]      # the last 100 steps
        self.undo_key, self.undo_t = key, now
        fn()
        self.push(False)
        self.saver.start()
        if form:
            QTimer.singleShot(0, self.form)      # not now: the control that called this would be deleted under it

    def undo(self):
        if not self.undo_stack:
            return
        self.layout_d = json.loads(self.undo_stack.pop())
        self.undo_key = None
        if self.sel not in self.layout_d['elements']:
            self.sel = 'tower'
        self.fill_list()
        self.form()
        self.push()
        self.saver.start()

    # The next three are empty here: main.py puts its own functions in their place.
    def clip(self):
        """The clip being played, see _on_show in main.py, which puts its own in place."""

    def cut_scene(self):
        """The scene a script's cut asks for ('start', 'race', 'finish'), or None: by the time. main.py puts its own in place."""

    def turned(self, rot, mirror):
        """The map was turned here. main.py puts its own in place: it keeps the setting."""

    def car_table(self):
        """{car: number, colour, three letters} for the page. Made once per race, and again after Cars or Tyres."""
        if self.cars_d is None:
            cars = {}
            if self.race:
                book = self.book()
                for c, r in self.race['roster'].items():
                    cars[c] = dict(book['veh'].get('%s|%s' % (self.race['mod'], r.get('vehicle', '')), {}),
                                   tlas={n: book['drv'][n]['tla'] for n in drivers.names(self.race, c) if (book['drv'].get(n) or {}).get('tla')})
            self.cars_d = cars
        return self.cars_d

    def push(self, fresh=True):
        """The layout to the page. fresh=False: an edit made here, nothing on disk changed, so no file is read."""
        if not self.srv:
            return
        if fresh or self.st is None:
            self.st = self.load_settings()
        st, cars = self.st, self.car_table()
        pic = st.get('overlay_picture')
        back = {'Grey': '#80868f', 'Green': '#2f6b3a',
                # the number changes with the picture, so the page loads a new one
                'Picture…': "url('/backdrop?edit=%s&%d') center/cover" % (self.srv.token, hash(pic) & 0xffff)}
        self.srv.backdrop = pic
        # with what is not in the file: the selected element, the cars, size, scene, how the map is turned, the backdrop
        self.srv.set_layout(copy.deepcopy(dict(
            self.layout_d, sel=self.sel, cars=cars, k=self.k, scene=self.scene,
            map_view=(st.get('map_view') or {}).get(self.race['track'] if self.race else '', {}),
            back_css=back.get(st.get('overlay_back'), '#22262d'))))

    def page_edit(self, m):
        """From the canvas: new boxes, a selection, the red cross (hide), or Ctrl+Z."""
        if m.get('undo'):
            return self.undo()
        if 'select' in m:
            if m['select'] in self.layout_d['elements']:
                self.select(m['select'])
            return
        els, todo = self.layout_d['elements'], []
        if m.get('hide') in els:                  # the cross: off, as if unticked in the list
            self.change('hide' + m['hide'], lambda: els[m['hide']].update(on=False))
            return self.fill_list()
        for id_, box in (m.get('boxes') or {}).items():
            # only the box can be changed from the page, nothing else
            if id_ in els and isinstance(box, dict) and all(isinstance(box.get(k), (int, float)) for k in 'xywh'):
                todo.append((els[id_], {k: box[k] for k in 'xywh'}))
        if todo:                                  # several moved together are one undo
            self.change('box' + '+'.join(sorted(m['boxes'])), lambda: [self.set_box(e, **b) for e, b in todo], form=True)

    @property
    def k(self):
        """Pixels of the chosen size in one unit of the layout. A 4K layout is the same layout with k = 2."""
        return self.out_w / 1920

    def whole(self, v):
        """A length of the layout, rounded to a whole pixel of the chosen size."""
        return round(round(v * self.k) / self.k, 3)

    def size_text(self):
        return '%d x %d' % (self.out_w, self.out_w * 9 // 16)

    def set_size(self, w):
        self.out_w = w
        self.save_settings(overlay_size=w)
        self.form()
        self.push()

    def set_box(self, e, **kw):
        """x, y, w, h of an element, in the layout's units, to whole pixels and inside the limits. A tower whose width
        is changed by hand no longer fits itself: its columns share the new width in proportion."""
        was = e['w']
        e.update({k: self.whole(v) for k, v in kw.items()})
        e['w'], e['h'] = max(20, min(1920, e['w'])), max(14, min(1080, e['h']))
        if e['type'] == 'tower' and e['w'] != was:      # the columns share the new width
            e['opts']['fit'] = False
            on = [c for c in e['opts']['cols'] if c['on']]
            k = e['w'] / max(1, cols_width(on))
            for c in on:
                c['w'] = round(c['w'] * k, 1)

    # ------------------------------------------------------ element list
    # "Show" (e['when']): 'before' the green light, 'run' = until the last car is in, 'finish' after that,
    # 'race' = run and finish, 'always'. The page has the same table (SCENE in overlay.js): change both
    SCENES = dict(start=('always', 'before'), race=('always', 'race', 'run'), finish=('always', 'race', 'finish'))
    SCENE_WHEN = dict(start='before', race='run', finish='finish')       # what a new text or logo gets

    def in_scene(self, e):
        return (e.get('when') or 'always') in self.SCENES[self.scene]

    SCENE_OF = dict(before='start', run='race', finish='finish', race='race')        # where an element with this "Show" is laid out
    SCENE_NAME = dict(start='Start', race='Race', finish='Finish')

    def scene_at(self, t):
        """The scene the race is in at this time, as the page decides it."""
        if not self.data:
            return self.scene
        return 'start' if t < self.data.green else 'finish' if t >= self.done else 'race'

    def show_scene(self, key, form=False, keep=True):
        """The scene buttons and the list go to this scene. The preview stays where it is.
        keep: it is your choice and is remembered; not when the editor only follows rF2."""
        was = self.sel
        self.scene = key
        if keep:
            self.save_settings(overlay_scene=key)
        for k, b in self.scene_btns.items():
            b.setChecked(k == key)
        els = self.layout_d['elements']
        if self.sel and self.sel in els and not self.in_scene(els[self.sel]):
            self.sel = next((i for i in front_first(els) if self.in_scene(els[i])), self.sel)
        self.fill_list()
        if form or self.sel != was:
            self.form()
        self.scene_note()
        self.push()

    def set_scene(self, key, user=True):
        """A scene button: its elements, and the preview goes to that part of the race.
        user False: a race was opened, 'rF2, live' stays as it is."""
        if self.data and self.race:
            # the grid, 5 s before the green; the result, just after the last car. The slider counts in quarter seconds
            t = dict(start=max(0.0, self.data.green - 5), finish=min(self.race['length'], self.done + 0.5))
            if key in t:
                self.run.setChecked(False)
                if user:
                    self.follow(False)                     # else the editor keeps to rF2's time
                self.scrub.setValue(int(t[key] * 4))
            elif not (self.following and self.rf2_now()) and not (self.data.green <= self.t < self.done):
                # into the race: the event chosen if it is in it, else the first one that is, else the green light
                inside = [n for n, e in enumerate(self.ev_list) if self.data.green <= e['t'] < self.done]
                i = self.ev_box.currentIndex() if self.ev_box.currentIndex() in inside else next(iter(inside), -1)
                if i >= 0:
                    self.ev_box.setCurrentIndex(i)
                    self.to_event(i)
                else:
                    self.scrub.setValue(int(self.data.green * 4) + 1)
        self.show_scene(key, True)

    def scene_note(self):
        """Beside the scene buttons: where the editor is now, from the time it shows."""
        if not (self.data and self.race):
            return self.scene_lbl.setText('')
        now = self.scene_at(self.preview_t())
        live = self.following and not self.playing and self.rf2_now()
        s = '  %s %s' % ('rF2 is' if live else 'the preview is',
                         dict(start='before the green light', race='in the race', finish='after the last car has finished')[now])
        if now != self.scene:
            s += ': what is only in %s shows faded' % self.SCENE_NAME[self.scene]
        if self.note[0] and time.monotonic() < self.note[1]:
            s += '.  <span style="color:#f6c343">%s</span>' % self.note[0]
        self.scene_lbl.setText(s)

    def moved_scene(self, id_):
        """"Show" of an element was changed. If it left the scene being laid
        out, go to the scene it is in now, and say so: it must not just vanish."""
        e = self.layout_d['elements'].get(id_)
        if not e or self.in_scene(e):
            return self.fill_list()
        key = self.SCENE_OF[e['when']]
        self.sel = id_
        self.note = ('"%s" is now in the %s scene, shown here' % (self.label(e), self.SCENE_NAME[key]), time.monotonic() + 10)
        self.say('overlay: "%s" now shows in the %s scene. The editor went to that scene.' % (self.label(e), self.SCENE_NAME[key]))
        self.set_scene(key)

    def label(self, e):
        """Its name in the list. A text you never named goes by its words too."""
        if e['type'] == 'text' and re.fullmatch(r'Text \d+', e['name'] or ''):
            words = (e['opts'].get('text') or '').strip()
            return '%s: %s' % (e['name'], words[:30] + ('…' if len(words) > 30 else '')) if words else e['name']
        return e['name'] or ('Text' if e['type'] == 'text' else 'Logo' if e['type'] == 'logo' else e['type'])

    def relabel(self, id_):
        """The name or the words of an element changed: its line in the list."""
        self.filling = True
        for i in range(self.list.count()):
            if self.list.item(i).data(Qt.UserRole) == id_:
                self.list.item(i).setText(self.label(self.layout_d['elements'][id_]))
        self.filling = False

    def fill_list(self):
        self.filling = True
        self.list.clear()
        els = self.layout_d['elements']
        for id_ in front_first(els):
            e = els[id_]
            if not self.in_scene(e):
                continue
            it = QListWidgetItem(self.label(e))
            it.setData(Qt.UserRole, id_)
            # it can be dropped between two lines, not on one
            it.setFlags((it.flags() | Qt.ItemIsUserCheckable) & ~Qt.ItemIsDropEnabled)
            it.setCheckState(Qt.Checked if e['on'] else Qt.Unchecked)
            self.list.addItem(it)
            if id_ == self.sel:
                self.list.setCurrentItem(it)
        self.font_box.setCurrentText(self.layout_d['font'])
        self.back.setCurrentText((self.st or self.load_settings()).get('overlay_back') or 'Dark')
        self.filling = False

    def ticked(self, it):
        if self.filling:
            return
        id_ = it.data(Qt.UserRole)
        on = it.checkState() == Qt.Checked
        if self.layout_d['elements'][id_]['on'] != on:
            self.change('on' + id_, lambda: self.layout_d['elements'][id_].update(on=on))

    def layered(self):
        """The list was dragged: its order becomes the order in front. Elements of other scenes keep their places."""
        shown = [self.list.item(i).data(Qt.UserRole) for i in range(self.list.count())]
        els = self.layout_d['elements']
        it = iter(shown)
        self._restack([next(it) if k in shown else k for k in front_first(els)], True)

    def _restack(self, order, form=False):
        """Number the layers from this order, the one in front first. Nothing changes: no undo step."""
        els = self.layout_d['elements']
        new = {id_: len(order) - i for i, id_ in enumerate(order)}
        if all(els[k]['z'] == z for k, z in new.items()):
            return

        def go():
            for id_, z in new.items():
                els[id_]['z'] = z
        self.change('layers%f' % time.monotonic(), go, form)       # each move is one undo

    def layer(self, id_, how):
        """Put one element in front of or behind the others: 'front', 'up', 'down', 'back'.
        Up and down move it past the next element of the same scene."""
        els = self.layout_d['elements']
        old = front_first(els)
        # only elements of the scene being laid out are passed: one of another scene is not on the canvas
        order = [k for k in old if k != id_]
        here = [k for k in order if self.in_scene(els[k])]
        if how == 'front':
            order.insert(0, id_)
        elif how == 'back':
            order.append(id_)
        else:
            mates = [k for k in old if k == id_ or k in here]
            j = mates.index(id_) + (-1 if how == 'up' else 1)
            if not 0 <= j < len(mates) or mates[j] == id_:
                return
            other = mates[j]
            order.insert(order.index(other) + (0 if how == 'up' else 1), id_)
        if order == old:
            return
        self._restack(order, True)
        self.fill_list()

    def select(self, id_):
        if id_ == self.sel:
            return
        self.sel = id_
        self.filling = True
        for i in range(self.list.count()):
            if self.list.item(i).data(Qt.UserRole) == id_:
                self.list.setCurrentRow(i)
        self.filling = False
        self.form()
        self.push()

    def add_text(self):
        els = self.layout_d['elements']
        n = next(i for i in range(1, 999) if 'text%d' % i not in els)
        self.sel = 'text%d' % n

        def go():
            els[self.sel] = _el('text', 'Text %d' % n, 760, 60, 400, 56, 28, 1 + max(e['z'] for e in els.values()), text='Your text')
            els[self.sel]['when'] = self.SCENE_WHEN[self.scene]
        self.change('add%d' % n, go)
        self.fill_list()
        self.form()

    def take_logo(self, path):
        """Save a picture in its lossless form in overlays\\logos, where the
        page reads it. (file name there, width, height), or None if it is no
        picture."""
        try:
            got = lossless(path)
            if not got:
                return None
            data, ext, w, h = got
            # part of the picture's own sum in the name: another picture with the same name does not take its place
            stem = re.sub(r'[^\w -]', '', os.path.splitext(os.path.basename(path))[0])[:60].strip() or 'logo'
            name = '%s-%s%s' % (stem, hashlib.sha1(data).hexdigest()[:8], ext)
            os.makedirs(self.logo_dir, exist_ok=True)
            if not os.path.isfile(os.path.join(self.logo_dir, name)):
                with open(os.path.join(self.logo_dir, name), 'wb') as f:
                    f.write(data)
            was = os.path.getsize(path)
        except OSError:
            return None
        self.say('logo %s: %s' % (os.path.basename(path), 'kept as it is, %.0f KB' % (was / 1024) if len(data) == was else
                                  'saved as lossless WebP, %.0f KB (was %.0f KB)' % (len(data) / 1024, was / 1024)))
        return name, w, h

    def ask_logos(self, many=True):
        fn = QFileDialog.getOpenFileNames if many else QFileDialog.getOpenFileName
        got, _ = fn(self, 'Add logos' if many else 'Choose a picture', self.load_settings().get('overlay_logo_from') or '',
                    'Pictures (%s)' % ' '.join('*' + x for x in PICS))
        got = got if many else [got] if got else []
        if got:
            self.save_settings(overlay_logo_from=os.path.dirname(got[0]))
        return got

    def bad_logos(self, bad):
        if bad:
            QMessageBox.warning(self, 'Logos', 'Not added, because it could not be read as a picture:\n\n' + '\n'.join(bad))

    # pictures dropped beside the canvas go to the usual place
    def dragEnterEvent(self, ev):
        if self.srv and dropped(ev):
            ev.setDropAction(Qt.CopyAction)
            ev.accept()
        else:
            ev.ignore()

    dragMoveEvent = dragEnterEvent

    def dropEvent(self, ev):
        self.dragEnterEvent(ev)
        if ev.isAccepted():
            f = dropped(ev)
            QTimer.singleShot(0, lambda: self.add_logos(f))

    def on_canvas(self, p):
        """A point on the view in overlay pixels (1920 x 1080, centred in the view)."""
        w, h = self.view.width(), self.view.height()
        k = min(w / 1920, h / 1080)
        return (max(0, min(1920, (p.x() - (w - 1920 * k) / 2) / k)), max(0, min(1080, (p.y() - (h - 1080 * k) / 2) / k)))

    def add_logos(self, paths=None, at=None):
        """at: where the middle of the first one goes; the others follow to its right."""
        paths = self.ask_logos() if paths is None else paths
        els, new, bad = self.layout_d['elements'], {}, []
        x0, y0, x1, y1 = 700, 150, 1500, 770   # the empty middle of the usual layout
        x, y, tall, n = x0, y0, 0, 0
        for p in paths:
            got = self.take_logo(p)
            if not got:
                bad.append(os.path.basename(p))
                continue
            name, pw, ph = got
            # at first 240 x 140 at most, one beside the other, then the next row
            k = min(240 / pw, 140 / ph)
            w, h = max(20, round(pw * k)), max(14, round(ph * k))
            if at and not new:
                x = x0 = round(max(0, min(1920 - w, at[0] - w / 2)))
                y = y0 = round(max(0, min(1080 - h, at[1] - h / 2)))
                x1, y1 = 1920, 1080
            if x + w > x1 and x > x0:             # next row
                x, y, tall = x0, y + tall + 20, 0
            if y + h > y1:
                x, y, tall = x0, y0, 0
            x, y = min(x, 1920 - w), min(y, 1080 - h)
            n = next(i for i in range(n + 1, 99999) if 'logo%d' % i not in els)
            new['logo%d' % n] = e = _el('logo', os.path.splitext(os.path.basename(p))[0], x, y, w, h, 20,
                                        1 + len(new) + max(a['z'] for a in els.values()), file=name, keep=True, pw=pw, ph=ph)
            e.update(bga=0, rad=0, when=self.SCENE_WHEN[self.scene])
            x, tall = x + w + 20, max(tall, h)
        if new:
            self.sel = next(iter(new))
            self.change('logos' + self.sel, lambda: els.update(new))
            self.fill_list()
            self.form()
        self.bad_logos(bad)

    def swap_logo(self, e):
        for p in self.ask_logos(many=False):
            got = self.take_logo(p)
            if not got:
                return self.bad_logos([os.path.basename(p)])

            def go():
                e['name'] = os.path.splitext(os.path.basename(p))[0]
                e['opts'].update(file=got[0], pw=got[1], ph=got[2])
                self.fit_logo(e)
            self.change('swap%f' % time.monotonic(), go, True)
            self.fill_list()

    def fit_logo(self, e):
        """The box gets the picture's own proportions: same width, unless that is too tall."""
        o = e['opts']
        k = min(e['w'] / o['pw'], 1080 / o['ph'])
        self.set_box(e, w=o['pw'] * k, h=o['ph'] * k)

    def remove_own(self):
        gone = self.sel
        if self.layout_d['elements'][gone]['type'] not in OWN:
            return
        self.sel = 'tower'
        self.change('rm' + gone, lambda: self.layout_d['elements'].pop(gone))
        self.fill_list()
        self.form()

    def set_back(self, i):
        name = self.back.itemText(i)
        if name == 'Picture…':
            p, _ = QFileDialog.getOpenFileName(self, 'Picture behind the canvas', '', 'Pictures (*.png *.jpg *.jpeg)')
            if not p:
                self.back.setCurrentText(self.load_settings().get('overlay_back') or 'Dark')
                return
            self.save_settings(overlay_picture=p)
        self.save_settings(overlay_back=name)
        self.push()

    # ---------------------------------------------- settings of one element
    def form(self):
        """Rebuild the right-hand side for the selected element."""
        id_, e = self.sel, self.layout_d['elements'][self.sel]
        o, ty = e['opts'], e['type']
        self.rm.setEnabled(ty in OWN)
        bar = self.props.verticalScrollBar().value()
        w = QWidget()
        g = QGridLayout(w)
        g.setColumnStretch(1, 1)
        self.r = 0

        # --- the kinds of controls. Each one shows a value of d[k] and changes it through change().
        # The first argument of change is id_ + k: turning one spin box is one undo step
        def line(label, *ws):
            g.addWidget(QLabel(label), self.r, 0)
            for x in ws:
                tips.put(x, tips.TIPS.get(label))
            h = QHBoxLayout()
            for x in ws:
                h.addWidget(x)
            g.addLayout(h, self.r, 1, 1, 3)
            self.r += 1

        def head(text):
            x = QLabel('<b>%s</b>' % text)
            x.setStyleSheet('color:#6fd3e8;padding-top:8px')
            g.addWidget(x, self.r, 0, 1, 4)
            self.r += 1

        def num(d, k, lo, hi, suffix='', fn=None):
            # lo, hi, d[k] in the layout's units; what the user sees and types are pixels of the chosen size
            s = QSpinBox()
            m = self.k if suffix in (' px', ' x', ' y', ' w', ' h') else 1      # lengths: in pixels of the chosen size
            s.setRange(round(lo * m), round(hi * m))
            s.setValue(round(d[k] * m))
            s.setSuffix(suffix)
            s.setKeyboardTracking(False)               # typing 120 is one change, not 1, 12 and 120
            back = (lambda v: v) if m == 1 else (lambda v: round(v / m, 3))
            s.valueChanged.connect(lambda v: self.change(id_ + k, (lambda: fn(back(v))) if fn else (lambda: d.update({k: back(v)}))))
            return s

        def tick(d, k, label, fn=None, form=False):
            c = QCheckBox(label)
            c.setChecked(bool(d[k]))
            c.toggled.connect(lambda v: self.change(id_ + k, (lambda: fn(v)) if fn else (lambda: d.update({k: v})), form))
            return c

        def combo(d, k, items):
            c = QComboBox()
            for key, label in items:
                c.addItem(label, key)
            c.setCurrentIndex(max(0, c.findData(d[k])))
            # "Show" can take the element out of this scene: then the editor goes after it (moved_scene)
            c.activated.connect(lambda i: (self.change(id_ + k, lambda: d.update({k: c.itemData(i)})),
                                           k == 'when' and QTimer.singleShot(0, lambda: self.moved_scene(id_))))
            return c

        def text(d, k, hint=''):
            t = QLineEdit(d[k])
            t.setPlaceholderText(hint)
            t.textEdited.connect(lambda v: (self.change(id_ + k, lambda: d.update({k: v})), self.relabel(id_)))
            return t

        def colour(k):
            b = QPushButton()

            def paint():
                b.setText(e[k])
                b.setStyleSheet('background:%s;color:%s;padding:3px' % (e[k], '#111' if QColor(e[k]).lightness() > 120 else '#eee'))

            def go():
                c = QColorDialog.getColor(QColor(e[k]), self)
                if c.isValid():
                    self.change(id_ + k, lambda: e.update({k: c.name()}))
                    paint()
            b.clicked.connect(go)
            paint()
            return b

        def note(s):
            x = QLabel(s)
            x.setWordWrap(True)
            x.setStyleSheet('color:#9aa3b2')
            return x

        # --- what every element has
        box = lambda k: (lambda v: self.set_box(e, **{k: v}))
        head(self.label(e))
        if ty in OWN:
            x = text(e, 'name', 'Text' if ty == 'text' else 'Logo')
            x.setToolTip('The name of this element in the list on the left. It is not shown on the overlay.')
            line('Name', x)
        line('Position', num(e, 'x', 0, 1920, ' x', box('x')), num(e, 'y', 0, 1080, ' y', box('y')))
        line('Size', num(e, 'w', 20, 1920, ' w', box('w')), num(e, 'h', 14, 1080, ' h', box('h')))
        if ty != 'logo' and ty != 'lights':
            line('Text size', num(e, 'fs', 6, 200, ' px'))
        scenes = (('before', 'Start: only before the green light'), ('run', 'Race: from the green light until the last car finishes'),
                  ('finish', 'Finish: once every car has taken the flag'))
        line('Show', combo(e, 'when', scenes if ty in OWN else (('always', 'Always (every scene)'),) + scenes + (('race', 'Race and finish: from the green light on'),)))
        line('', tick(e, 'lock', 'Locked (cannot be dragged)'))
        # which of the four buttons would do something
        lay, order = [], front_first(self.layout_d['elements'])
        mates = [k for k in order if k == id_ or self.in_scene(self.layout_d['elements'][k])]
        can = dict(front=order[0] != id_, up=mates.index(id_) > 0, down=mates.index(id_) < len(mates) - 1, back=order[-1] != id_)
        for label, how, tip in (('To front', 'front', 'In front of everything'), ('Forward', 'up', 'In front of the next one'),
                                ('Backward', 'down', 'Behind the next one'), ('To back', 'back', 'Behind everything')):
            b = QPushButton(label)
            b.setToolTip(tip + '. The list on the left shows the order too: top = in front, and you can drag it.')
            b.clicked.connect(lambda _=False, h=how: self.layer(id_, h))
            b.setEnabled(can[how])
            lay.append(b)
        line('On top', *lay)
        # --- what only this type has
        head('Content')
        if ty in ('title', 'text'):
            line('Text', text(o, 'text'))
        elif ty == 'logo':
            swap, fit = QPushButton('Change picture…'), QPushButton('Fit box to picture')
            swap.clicked.connect(lambda: self.swap_logo(e))
            fit.setToolTip('Gives the box the proportions of the picture, so it lines up with its edges')
            fit.clicked.connect(lambda: self.change('fit' + id_, lambda: self.fit_logo(e), True))
            line('Picture', swap, fit)
            line('', tick(o, 'keep', 'Keep proportions (off = stretch to the box)'))
            f = os.path.join(self.logo_dir, o['file'])
            line('', note('%d x %d px, %s, %.0f KB. Saved inside the layout, so you can move or delete your own file.' % (
                          o['pw'], o['ph'], o['file'].rsplit('.', 1)[-1].upper(), os.path.getsize(f) / 1024)
                          if os.path.isfile(f) else
                          'The picture is missing: use Change picture…'))
        elif ty in ('grid', 'result'):
            line('Title', text(o, 'text'))
            line('Names', combo(o, 'names', (('full', 'Full name'), ('ini', 'Initial and surname'), ('tla', 'Three letters'))))
            line('', tick(o, 'num', 'Car numbers'))
            line('Cars shown', num(o, 'rows', 0, 99))
            if ty == 'grid':
                line('Columns', combo(o, 'cols', ((1, 'One'), (2, 'Two, staggered like a grid'))))
                line('', note('The order of the cars at the green light, as rF2 recorded it.'))
            else:
                line('', tick(o, 'gap', 'Gap to the winner'))
                line('', note('Each car appears when it crosses the line after the winner (from the replay\'s line crossings): '
                              'more laps first, then who crossed first. In the editor all of them show.'))
            line('', note('0 cars = all of them. Shrink the text size if they do not fit.'))
        elif ty == 'lap':
            line('Total laps', num(o, 'total', 0, 999))
            line('', note('0 = only the current lap. The race length written in a replay can be wrong, so type the real one.'))
        elif ty == 'clock':
            line('Decimals', num(o, 'dec', 0, 2))
        elif ty == 'track':
            line('Name', text(o, 'text', self.race['track'] if self.race else ''))
            line('', tick(o, 'len', 'Lap length'))
            line('', tick(o, 'sectors', 'Sector lines'))
        elif ty == 'card':
            line('', tick(o, 'speed', 'Speed'))
            line('', tick(o, 'gear', 'Gear'))
            line('', tick(o, 'pedals', 'Throttle and brake'))
            line('', tick(o, 'drs', 'DRS: in range, activated (only in a race with DRS)'))
            line('', tick(o, 'tyre', 'Tyre type beside the name (front, rear)'))
            line('', tick(o, 'circ', 'Tyre type as four circles'))
            line('', tick(o, 'dmg', 'Damage'))
            line('', tick(o, 'dmgp', 'Damage: % intact, as TinyPedal'))
            line('', note('Damage comes from the recorder\'s file of the same race: grey = none, yellow = level 1, red = level 2. No recording, no damage shown.'))
        elif ty == 'radar':
            line('Range', num(o, 'ahead', 5, 45, ' m ahead'), num(o, 'behind', 5, 45, ' m behind'))
            line('To the side', num(o, 'side', 5, 45, ' m'))
            line('', tick(o, 'road', 'Road and its edges'))
            line('', tick(o, 'swing', 'Also on the chase camera (swingman)'))
            line('', note('As in the race HUD: green = the car on camera, yellow = near, red = alongside. It only shows while another car is in range and rF2 is on ' +
                          ('an outside camera (TV and the like). For the cameras on the car there is the other box, "Radar".' if o.get('view') == 'out' else
                           'an on-board camera (on board, cockpit or nose). For the outside cameras there is the other box, "Radar, outside cameras".')))
        elif ty == 'pits':
            line('', note('Shows while the car on camera is in the pit lane. A stint: its laps, and how long it was. A stop: the lap, the time '
                          'standing still and the time in the pit lane. The stop going on now is orange and counts up. '
                          'The driver is only named here when the car card is off.'))
            line('Stays for', num(o, 'stay', 0, 600, ' s after it leaves'))
            line('', tick(o, 'still', 'Time standing still'))
            line('Names', combo(o, 'names', (('ini', 'Initial and surname'), ('sur', 'Surname'), ('tla', 'Three letters only'), ('full', 'Full name'))))
        elif ty == 'lights':
            line('Green stays', num(o, 'stay', 1, 30, ' s'))
            line('', note('The five lights of the start: red one by one and then all green, at the moments rF2 switched them. A track may go green on its fifth step (Fuji): then four are red before it. A rolling start only shows the green. Here they are dimmed so you can place them.'))
        elif ty == 'flag':
            line('Text', text(o, 'text'))
            line('', tick(o, 'sector', 'Sector number'))
            line('', note('Only shows while there is a yellow. Here it is dimmed so you can place it.'))
        elif ty == 'comment':
            line('Show from', num(o, 'before', 0, 30, ' s before'), num(o, 'after', 1, 60, ' s after'))
            line('At least', num(o, 'hold', 1, 60, ' s each'))
            line('', note('While a clip plays (Play, or an event\'s own play mark) the bar speaks of that clip\'s events only, and all of them get their turn. '
                          'In a replay that just runs on, when too much happens at once, the more important is shown and the rest left out: your own comment, pass for the lead, '
                          'wheel lost, wall, contact, fastest lap, pit stop, off track, other passes.'))
            line('', tick(o, 'only', 'Only events with my own comment'))
            line('', tick(o, 'focus', 'Only the car on camera'))
            line('', note('To write your own comment for an event: Events tab, click the event, type in "Comment". It always wins over the usual line and a joke.'))
            head('Jokes')
            line('', tick(o, 'jokes', 'Jokes instead of some comments'))
            line('How often', num(o, 'share', 0, 100, ' % of the comments'))
            line('Language', combo(o, 'lang', [('none', 'English only'), ('random', 'English, and another one below (changes)')] +
                                   [(c, 'English, and %s below' % n) for c, n in comments.LANGS]))
            b = QPushButton('My jokes…')
            b.setToolTip('Write your own jokes, also in other languages')
            b.clicked.connect(self.edit_jokes)
            line('', b)
            head('Comment on')
            line('', note('Events you marked wrong never show. Kinds still unconfirmed (rear wheels) show only once you marked them right on the Events tab.'))
            line('', tick(o['kinds'], 'start', 'Race start'))
            for k, name, _ in EVENTS:
                line('', tick(o['kinds'], k, name))
        elif ty in ('timeline', 'log'):
            if ty == 'log':
                line('Lines', num(o, 'rows', 1, 30))
            else:
                line('Laps shown', num(o, 'laps', 1, 60))
                line('', tick(o, 'labels', 'Labels'))
                line('Cars in the labels', combo(o, 'names', (('tla', 'Three letters'), ('num', 'Car number'))))
                line('', tick(o, 'future', 'Show what is still to come'))
            line('', tick(o, 'focus', 'Only the car on camera'))
            line('', note('Events you marked wrong never show. Kinds still unconfirmed (rear wheels) show only once you marked them right on the Events tab.'))
            for k, name, _ in EVENTS:
                line('', tick(o['kinds'], k, name))
        elif ty == 'map':
            line('Track line', num(o, 'line', 1, 40, ' px'))
            line('Car dots', num(o, 'dot', 2, 60, ' px'))
            line('In the dot', combo(o, 'label', (('pos', 'Position'), ('num', 'Car number'), ('tla', 'Three letters'), ('', 'Nothing'))))
            line('', tick(o, 'sect', 'Sector marks'))
            line('Pit lane', combo(o, 'pit', (('file', 'From the track file'), ('cars', 'From the cars\' positions'), ('off', 'Not shown'))))
            line('', tick(o, 'yellow', 'Yellow flag: colour that sector'))
            # how the map is turned belongs to the track, not to the layout: Studio's settings keep it (turned)
            if self.race:
                mv = (self.load_settings().get('map_view') or {}).get(self.race['track'], {})
                deg, sl, mir = QSpinBox(), QSlider(Qt.Horizontal), QCheckBox('Mirror')
                deg.setRange(0, 359)
                deg.setWrapping(True)
                deg.setSuffix('°')
                sl.setRange(0, 359)
                for x in (deg, sl):
                    x.setValue(int(round(mv.get('rot', 0))) % 360)
                mir.setChecked(bool(mv.get('mirror')))
                turn = lambda *_: self.turned(float(deg.value()), mir.isChecked())
                sl.valueChanged.connect(deg.setValue)
                deg.valueChanged.connect(lambda v: (sl.blockSignals(True), sl.setValue(v), sl.blockSignals(False), turn()))
                mir.toggled.connect(turn)
                line('Turn', sl, deg)
                line('', mir)
                line('', note('Kept for this track, in every layout. The map on the Corners tab turns with it.'))
        elif ty == 'tower':
            line('Cars shown', num(o, 'rows', 1, 60, '', lambda v: self.set_rows(e, rows=v)))
            line('Row height', num(dict(rh=e['h'] / (o['rows'] + bool(o['head']))), 'rh', 10, 200, ' px',
                                   lambda v: self.set_rows(e, rh=v)))
            line('Names', combo(o, 'names', (('ini', 'Initial and surname'), ('sur', 'Surname'), ('tla', 'Three letters only'), ('full', 'Full name'))))
            digits = ((1, '0.1'), (2, '0.01'), (3, '0.001'))
            line('Gaps are', combo(o, 'live', ((True, 'Live, all along the lap'), (False, 'Taken at the sector lines (exact)'))))
            line('Gaps', combo(o, 'gapd', digits))
            line('', note('Live: how long ago the car ahead was at this place, new every second, good to about 0.01 s. The sector line gaps are exact, but stand still in between.'))
            line('Lap times', combo(o, 'lapd', digits))
            line('Order', combo(o, 'order', (('class', 'By class, if the race has several'), ('all', 'All cars together'), ('none', 'Overall, no classes shown'))))
            line('', tick(o, 'badge', 'Class badge next to the name, when all cars are together'))
            line('', note('Class names and colours: Cars…'))
            line('', tick(o, 'head', 'Column titles', lambda v: self.set_rows(e, head=v), True))
            line('', tick(o, 'mark', 'Highlight the car on camera'))
            line('', tick(o, 'watched', 'Always show the car on camera'))
            line('', tick(o, 'gone', 'Keep cars that left (dimmed, at the bottom)'))
            head('Columns in turns')
            line('Each for', num(o, 'each', 1, 120, ' s'))
            line('Then none for', num(o, 'rest', 0, 600, ' s'))
            line('', note('Set a column below to "in turns" and it only shows now and then. Several of them share one place and follow each other. '
                          '0 s = no pause. Best put them last: the tower then gets narrower while none shows.'))
            head('Columns (top = left)')

            def fitted(v):
                o['fit'] = v
                if v:
                    for c in o['cols']:
                        c.pop('hand', None)
            line('', tick(o, 'fit', 'As wide as what is in them', fitted, True))
            line('', note('They are only as wide as needed, and do not get narrower during a race. A column whose width you change keeps yours; tick this again to undo that.'))
            for i, c in enumerate(o['cols']):
                self.column_row(g, e, i, c)
        # --- colours, visibility
        head('Look')
        line('Background', colour('bg'), num(e, 'bga', 0, 100, ' %'))
        if ty not in ('logo', 'lights'):
            line('Text', colour('fg'))
        if ty in ('title', 'map', 'card', 'pits', 'grid', 'result'):
            line('Track colour' if ty == 'map' else 'Number colour' if ty == 'card' else 'Title colour', colour('acc'))
        line('Visibility', num(e, 'op', 5, 100, ' %'))
        line('Round corners', num(e, 'rad', 0, 100, ' px'))
        g.setRowStretch(self.r, 1)
        # --- the pop-up texts, and the width this form needs
        for k, name, _ in EVENTS:
            for x in w.findChildren(QCheckBox):
                if x.text() == name:
                    tips.put(x, 'Events of this kind are shown here')
        tips.sweep(w)
        self.props.setWidget(w)
        self.props.setMinimumWidth(max(400, min(620, w.minimumSizeHint().width() + 24)))     # nothing cut off on the right
        QTimer.singleShot(0, lambda: self.props.verticalScrollBar().setValue(bar))      # where it was scrolled to before

    def column_row(self, g, e, i, c):
        """One tower column: shown, width, alignment, move."""
        cols = e['opts']['cols']
        cid = c['id']
        t = QCheckBox(COLNAME.get(cid, cid))
        t.setToolTip(tips.COLUMN.get(t.text(), 'Show this column'))
        t.setChecked(c['on'])

        def fit():
            # the tower is as wide as its columns together
            e['w'] = max(20, self.whole(cols_width(cols)))

        def toggled(v):
            if not v and sum(x['on'] for x in cols) == 1:
                return QTimer.singleShot(0, self.form)          # the last one stays
            self.change('col' + cid, lambda: (c.update(on=v), fit()), True)
        t.toggled.connect(toggled)
        w = QSpinBox()
        w.setToolTip('How wide this column is')
        w.setRange(round(8 * self.k), round(800 * self.k))
        w.setValue(round(c['w'] * self.k))
        w.setSuffix(' px')
        w.setKeyboardTracking(False)
        w.setEnabled(c['on'])
        # hand: this width stays when the others fit themselves (fitCols in overlay.js)
        w.valueChanged.connect(lambda v: self.change('cw' + cid, lambda: (c.update(w=round(v / self.k, 3), hand=True), fit())))
        h = QHBoxLayout()
        h.setSpacing(3)
        tu = QPushButton('in turns' if c.get('turn') else 'always')
        tu.setToolTip('"always": the column stays on screen. "in turns": it only shows now and then, in one place shared with the others that are "in turns".')
        tu.setFixedWidth(62)
        tu.setEnabled(c['on'])
        tu.clicked.connect(lambda: self.change('tu' + cid, lambda: (c.update(turn=not c.get('turn')), fit()), True))
        h.addWidget(tu)
        al = QPushButton({'l': 'left', 'c': 'mid', 'r': 'right'}[c['al']])
        al.setToolTip('Alignment')
        al.setFixedWidth(48)
        al.clicked.connect(lambda: self.change('al' + cid, lambda: c.update(al={'l': 'c', 'c': 'r', 'r': 'l'}[c['al']]), True))
        h.addWidget(al)
        for label, d in (('▲', -1), ('▼', 1)):
            b = QPushButton(label)
            b.setToolTip('Move this column to the ' + ('left' if d < 0 else 'right'))
            b.setFixedWidth(28)
            b.setEnabled(0 <= i + d < len(cols))
            b.clicked.connect(lambda _=False, d=d: self.change('mv%s%f' % (cid, time.monotonic()),
                                                               lambda: cols.insert(i + d, cols.pop(i)), True))
            h.addWidget(b)
        for k in range(h.count()):
            h.itemAt(k).widget().setStyleSheet('padding:3px' + (';background:#2f6f86' if k == 0 and c.get('turn') and c['on'] else ''))
        g.addWidget(t, self.r, 0, 1, 2)
        g.addWidget(w, self.r, 2)
        g.addLayout(h, self.r, 3)
        self.r += 1

    def set_rows(self, e, rows=None, rh=None, head=None):
        """Rows, row height or titles changed: the other two stay as they were."""
        o = e['opts']
        rh = rh or e['h'] / (o['rows'] + bool(o['head']))
        if rows is not None:
            o['rows'] = rows
        if head is not None:
            o['head'] = head
        e['h'] = max(14, min(1080, self.whole(rh * (o['rows'] + bool(o['head'])))))

    # -------------------------------------------------------------- race
    def book(self):
        """Car numbers, three letters, class names and colours, kept for every
        race. Read from the file once per race and for Cars and Tyres, else from memory.
        {'veh': {'mod|car file': {num, col}}, 'drv': {driver: {tla}}, 'cls': {car model: {group, ty: {index: {name, col}}}},
        'grp': {class: colour}}: only what the user typed or picked."""
        if self.book_d is None:
            self.book_d = savefile.read_json(self.book_file, {}, keep=True)      # this very object goes on, see save_book
            if shapes.cars(self.book_d):
                savefile.keep_spoiled(self.book_file)
        return self.book_d

    def save_book(self, book):
        """The cars file with these contents. When it cannot be read now, nothing is written over it: it gets them later,
        beside what is in it (savefile). They count from now on in any case."""
        d = self.book()
        if d is not book:
            d.clear()
            d.update(book)
        self.cars_d = None
        return savefile.write_json(self.book_file, d, ensure_ascii=False, indent=1)

    def book_back(self):
        """The cars file could not be read, and now it can: what is in it is shown."""
        self.book_d = None                          # read and checked once more
        self.show_book()

    def show_book(self):
        """The cars file changed: the overlay, the tabs and the page show it."""
        self.cars_d = None
        if not self.race or not self.data:
            return
        # OverlayData works out classes and colours again when these differ from what it had
        self.data.cls, self.data.grp = self.book()['cls'], self.book()['grp']
        self.marked_now()
        self.push()
        self.cars_changed()

    def tyres(self):
        self.cars(TyresDialog)

    def cars(self, window=CarsDialog):
        """The Cars or the Tyres window, and what follows from it."""
        if not self.race:
            return QMessageBox.information(self, 'Overlay', 'Open a replay first.')
        self.book_d = None                          # as it is on disk now
        book = copy.deepcopy(self.book())
        if self.book_file in savefile.UNREAD:
            QMessageBox.warning(self, 'Overlay', 'The file with your car numbers, three-letter names, class names and colours cannot be read just now (%s), '
                                'so they are not in the next window.\n\nNothing is lost: what you save there is put into the file beside what is in it, as soon as '
                                'it can be read again:\n%s' % (savefile.UNREAD[self.book_file][0], self.book_file))
        d = window(self, self.race, book, self.data)
        if d.exec() == QDialog.Accepted:
            book = copy.deepcopy(self.book())       # as it is now: the file can have come back while the window was open
            d.into(book)
            self.save_book(book)
            self.show_book()

    def cars_changed(self):
        """Numbers, letters or colours were changed in Cars. main.py puts its own in place: the Telemetry tab shows them too."""

    def stop_words(self, car, s):
        """What was done at a pit stop, as the comment bar says it."""
        x = self.data._stop(s, car) if self.data else None
        return x[2] if x else ''

    def numbers(self):
        """{car: number}: typed in Cars, else from the recorder or the results file."""
        if not self.race or not self.data:
            return {}
        veh = self.book()['veh']
        typed = {c: (veh.get('%s|%s' % (self.race['mod'], x.get('vehicle', ''))) or {}).get('num') for c, x in self.race['roster'].items()}
        return dict({c: str(n) for c, n in self.data.nums.items()}, **{c: str(n) for c, n in typed.items() if n})

    def marked(self):
        """A verdict or a comment changed on the Events tab. The page gets it a
        moment later, so several marks in a row are one rebuild of the whole
        race, not one each. Whoever reads .cards gets it at once."""
        if self.srv and self.data:
            self.mark_due = True
            self.mark_timer.start()

    def marked_now(self):
        """The race's data to the page again: events, comments, jokes. The page keeps its elements then (static)."""
        self.mark_timer.stop()
        self.mark_due = False
        if self.srv and self.data:
            d = self.data.static(self.events, self.verdict)
            d['comments'] = comments.build(self.race, self.events, d['events'], self.words(), self.corner, self.jokes(), self.verdict, self.key)
            self.srv.set_static(d)
            self._cards = d['comments']              # what the Events tab shows as Card

    @property
    def cards(self):
        """The comment cards for the Events tab (comments.build), up to date also while a rebuild waits."""
        if self.mark_due:
            self.marked_now()
        return self._cards

    def jokes(self):
        """The built-in jokes and your own. The two files are only read again when one of them changed."""
        files = (os.path.join(overlayserver.PAGE, 'jokes.json'), self.jokes_file)
        at = tuple((os.path.getmtime(f), os.path.getsize(f)) if os.path.isfile(f) else None for f in files)
        if at != self.jokes_at:
            jokes = comments.load(files[0])
            for k, v in comments.load(files[1]).items():
                jokes[k] = jokes.get(k, []) + v
            self.jokes_d, self.jokes_at = jokes, at
        return {k: list(v) for k, v in self.jokes_d.items()}

    def edit_jokes(self):
        try:
            d = JokesDialog(self, self.jokes_file)
        except (OSError, ValueError) as e:
            return QMessageBox.warning(self, 'Your jokes', 'jokes.json could not be read (%s). It is left as it is:\n%s' % (e, self.jokes_file))
        if d.exec() == QDialog.Accepted:
            d.write()
            self.jokes_at = None
            self.marked_now()

    def set_race(self, race, events, tmap, verdict=lambda e: None, words=dict, corner=lambda e: '', key=None):
        """A replay was opened. events: raceread's and the scripts'; tmap: the map or None; verdict(event);
        words(): the comments by event key; corner(event): its corner's name; key(event): what the user's marks are
        kept under. Goes to the first pass and the scene chosen last, or to where rF2 is when it plays this replay."""
        if not self.srv:
            return
        self.race = race
        self.data = overlaydata.OverlayData(race, tmap)
        self.book_d = self.cars_d = None            # the cars file as it is now
        self.data.cls, self.data.grp = self.book()['cls'], self.book().get('grp', {})
        fin = [r[1] for r in self.data.finish_order()]
        self.done = max(fin) + 0.5 if fin else self.data.flag      # the finish scene starts here, as on the page
        self.events, self.verdict = events, verdict
        self.words, self.corner, self.key = words, corner, key
        self.marked_now()
        self.ev_list = [e for e in events if not e.get('copy')]
        self.ev_box.clear()
        self.ev_box.addItems(['%s  %s: %s' % (e['clock'], e['kind'], e['text']) for e in self.ev_list])
        self.scrub.setRange(0, int(race['length'] * 4))
        if self.ev_list:
            i = next((n for n, e in enumerate(self.ev_list) if e['kind'] == 'pass'), 0)
            self.ev_box.setCurrentIndex(i)
            self.to_event(i)
        live = self.following and self.rf2_now()
        if live:
            self.show_scene(self.scene_at(live[0]), True, keep=False)      # rF2 plays it: the scene it is in
        else:
            # the scene you chose last (not one the editor went to with rF2): the preview goes there
            self.set_scene(self.load_settings().get('overlay_scene') or 'race', user=False)

    def to_event(self, i):
        """The preview to the i-th event of the list."""
        if not 0 <= i < len(self.ev_list):
            return
        e = self.ev_list[i]
        self.focus = e['car']
        self.scrub.setValue(int(-(-e['t'] * 4 // 1)))        # the next quarter second: the event has happened

    def scrubbed(self, v):
        self.t = v / 4.0
        if self.playing:
            self.playing = (time.monotonic(), self.t)
        self.show_t()

    def run_preview(self, on):
        if on:
            self.follow(False)                      # the clock that runs is the preview's
        self.playing = (time.monotonic(), self.t) if on else None

    def preview_t(self):
        p = self.playing
        return p[1] + time.monotonic() - p[0] if p else self.t

    def show_t(self):
        s = self.preview_t() - (self.data.green if self.data else 0)
        self.t_lbl.setText('%s%d:%02d' % ('-' if s < 0 else '', abs(s) // 60, abs(s) % 60))
        self.scene_note()

    def refresh(self):
        """Four times a second: the preview's clock, the slider along with rF2, the scene, and the coloured lines that
        say what the editor and OBS show."""
        if self.playing:
            t = self.preview_t()
            if self.race and t >= self.race['length']:
                self.run.setChecked(False)
            self.scrub.blockSignals(True)
            self.scrub.setValue(int(t * 4))
            self.scrub.blockSignals(False)
            self.t = t
            self.show_t()
        clip = bool(self.clip_running())
        if clip and not self.clip_on:               # a video or a clip started: the editor shows it
            self.follow(True)
        self.clip_on = clip
        live = self.rf2_now()
        if live and self.following and not self.playing:        # the slider goes along
            self.t = live[0]
            self.scrub.blockSignals(True)
            self.scrub.setValue(int(self.t * 4))
            self.scrub.blockSignals(False)
            if self.scene_at(self.t) != self.scene:             # and the scene: the editor shows what OBS shows
                self.show_scene(self.scene_at(self.t), keep=False)
            self.show_t()
        elif self.note[0]:
            self.scene_note()
        self.shows_lbl.setText('<span style="color:%s">●</span> %s' % (
            ('#2ed573', 'The editor shows rF2') if live and self.following and not self.playing else
            ('#f6c343', 'rF2 is playing this replay, but the editor shows the preview. Choose "rF2, live" to see rF2 here.') if live else
            ('#6b7280', 'rF2 is not playing this replay, so the editor shows the preview') if self.following else
            ('#6b7280', 'The editor shows the preview')))
        # an OBS source of another size: everything would be there, but blurred or cut off
        bad = next((s for s in list(self.srv.obs_sizes.values()) if s != (self.out_w, self.out_w * 9 // 16)), None)
        if bad:
            self.obs_lbl.setText('<span style="color:#f6c343">●</span> The OBS source is %d x %d, not %s' % (*bad, self.size_text()))
            return
        self.obs_lbl.setText('<span style="color:%s">●</span> %s' % (
            ('#6b7280', 'Not shown now: "Overlay" below is on Telemetry') if self.srv.page_on != 'overlay' else
            ('#6b7280', 'Shown in the game, not in OBS') if self.srv.where == 'game' else ('#6b7280', 'Not shown: "Show in" below is on Off') if self.srv.where == 'off' else
            ('#6b7280', 'OBS page not open') if not self.srv.obs_pages else
            ('#2ed573', 'OBS follows rF2') if live else
            ('#f6c343', 'OBS shows the preview, not rF2') if self.obs_preview else
            ('#f6c343', 'OBS shows nothing: rF2 is not playing this replay')))

    def rf2_now(self):
        """(time, car) while rF2 plays the replay that is open here, else None. How the replay is known: rf2.fits."""
        s = rf2.status()
        if not (self.race and s.get('pos') is not None and rf2.fits(s, self.race['length'])):
            return None
        return s['pos'], drivers.find(self.race, s.get('driver'), s['pos'])

    def set_shown(self, page=None, where=None, keep=True):
        """Which overlay is shown, and where: see app/shown.py. The server lets only that one show something."""
        if not self.srv:
            return
        if page in ('overlay', 'telemetry'):
            self.srv.page_on = page
            if page == 'telemetry' and (self.srv.tel.seen or self.srv.where == 'game'):
                self.srv.on_tel_page()              # its readings are only made when somebody will see them
        if where in ('obs', 'game', 'off'):
            self.srv.where = where
            if keep:
                self.save_settings(overlay_where=where)
            if where != 'game':
                self.game.stop()
            elif not self.game.start():
                self.say('the overlay in the game could not be started')

    tel_empty = staticmethod(lambda: '')       # set by the Telemetry tab: why its overlay is empty now, '' = it is not

    def shown_text(self):
        """(colour, words, more words) for the dot beside the switch: is it seen now, and if not, why."""
        s, good, warn, grey = self.srv, '#2ed573', '#f6c343', '#6b7280'
        feed, name = (s.tel, 'Telemetry') if s.page_on == 'telemetry' else (s, 'Overlay')
        if s.where == 'off':
            return grey, 'not shown', 'No overlay in OBS and none in the game'
        live = bool(self.rf2_now())
        why = (warn, 'the preview, not rF2', 'rF2 is not playing this replay. The preview is shown because "Also send the preview to OBS" is ticked in the Overlay tab') if self.obs_preview else (
            grey, 'waits for rF2', 'It is shown while rF2 plays the replay that is open here')
        if s.where == 'game':
            seen = self.game.seen()
            if not seen:
                return warn, 'waits for rF2', 'The plugin rF2SkrInGame has not asked for the picture yet. Is rF2 running?'
            return (good, 'in the game', 'rF2 draws it, %d x %d' % seen[:2]) if seen[2] else why
        if not feed.obs_pages:
            return grey, 'no source in OBS', 'OBS is closed, or its scene has no Browser source with the address %s ("Copy OBS address" in the Overlay tab)' % s.url
        bad = next((x for x in list(feed.obs_sizes.values()) if x != (self.out_w, self.out_w * 9 // 16)), None)
        if bad:
            return warn, 'OBS: %d x %d' % bad, 'The source in OBS is %d x %d, but %s is chosen in the Overlay tab' % (*bad, self.size_text())
        empty = self.tel_empty() if s.page_on == 'telemetry' else ''
        if live and empty:
            return warn, 'shows nothing', empty
        return (good, 'in OBS', '%s in the Browser source of OBS' % name) if live else why

    def copy_url(self):
        QApplication.clipboard().setText(self.srv.url)
        self.say('overlay address copied: %s  (OBS: Browser source, %s)' % (self.srv.url, self.size_text()))
        QMessageBox.information(self, 'OBS', 'Copied: %s\n\nIn OBS add a Browser source, paste the address, and set width %d and '
                                'height %d. The background is see-through. One source is enough: it shows the overlay or the telemetry, as chosen at the bottom of the window.\n\nIt shows while rF2 has this replay open. To place it '
                                'without rF2, tick "Also send the preview to OBS when rF2 is not playing".' % (self.srv.url, self.out_w, self.out_w * 9 // 16))

    def tick(self, edit):
        """What a page shows now (server thread: reads only). None = nothing,
        so a replay other than the one open here never gets wrong values.
        OBS: rF2 whenever it plays this replay, else the preview if asked for.
        With rF2 there are three more fields than in the preview: clip, scene and cam. The page takes a missing cam
        as "the editor's preview" and cam None as "rF2 did not say" (onBoard in overlay.js).
        One gap: set_race changes self.race a moment before self.data."""
        d = self.data
        if not d:
            return None
        live = self.rf2_now() if self.following or not edit else None
        if live:
            return dict(d.at(*live), clip=self.clip(), scene=self.cut_scene(), cam=rf2.camera_now())
        return d.at(self.preview_t(), self.focus) if edit or self.obs_preview else None
