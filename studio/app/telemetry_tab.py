"""The Telemetry tab: graphs and gauges of the cars' telemetry, as an overlay of its own.

It is a second page of the overlay's server with its own layouts, in overlays\\telemetry. In OBS and in the game it takes the place of the
race overlay when the switch at the bottom says so (app/shown.py). The moment it shows is that of the Overlay tab: rF2 when it plays this replay, else the preview.
core/teltrace.py has the readings, overlay/telemetry.js draws them.

Who calls what: main.py makes the tab, gives it the race (set_race) and sets `corners`. The web server calls tick(), T.trace and
T.need on its own threads; edits made on the picture and news of the reading thread come in as Qt signals, so that everything
that touches a widget runs on the window's thread. `ov` is the Overlay tab: the server, the preview's moment and car, and the
size of the OBS source belong to it.

A LAYOUT is dict(font, ref, elements {id: element}), one JSON file each. ref: the lap that everything here is compared with, unless an
element says something else. An element (see _el) has its box x y w h in the units of a
1920 x 1080 picture, whatever the size of the OBS source (ov.k = pixels of the source for one unit), and:
  fs text size, z layer (1 = at the back), op opacity %, bg and bga colour of the panel and how solid it is in %, fg text colour,
  acc second colour, rad round corners, lock = cannot be moved, opts = what it shows
opts: ch channels (for tyres one name without the wheel), car 'focus' (on camera) or a car's number, x 'dist' or 'time',
  span 'lap' or the last so many m or s, ref 'shared' (that of the layout) 'none' 'best' 'last' 'battle' 'hot' or dict(car, lap 'same' or 'best', race), min, max,
  title, corners (names), marks (a clear line at each corner), legend, missing 'hide' or 'say', dir (bars), lock (wheel: degrees from full left to full right).
  Driving lines: view 'corners' (each corner whole and still) or 'follow', ahead (m of road in front of the car), by: the own line's colour, 'speed' (how much
  faster or slower than the lap compared with), 'pedals' or 'one'.
  was: what 'hot' stands for while no hot lap is chosen, see push(). The layout has one too, beside its ref.
  A fixed car also keeps `race`, the name of its replay: the same number is another car in another race.
  'hot' = the chosen hot lap. Which one that is does not stand here (a layout is used for many races): set_hot() says it."""
import copy
import json
import math
import os
import re
import time

import shiboken6
from PySide6.QtCore import QEvent, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QColor
from PySide6.QtWebEngineCore import QWebEngineSettings
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWidgets import (QAbstractItemView, QAbstractSpinBox, QApplication, QCheckBox, QColorDialog, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QGridLayout,
                               QHBoxLayout, QInputDialog, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMenu, QMessageBox, QPushButton, QScrollArea,
                               QSlider, QSpinBox, QSplitter, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

import drivers
import rf2
import room
import savefile
import teltrace
import tips
from overlay_tab import FONTS, unique_z

KINDS = [('graph', 'Graph', 'Up to four channels over the lap'), ('delta', 'Time gained or lost', 'Against another lap, over the lap'),
         ('lines', 'Driving lines', 'The road from above with the line driven, coloured by how much faster or slower it was than another lap'),
         ('bar', 'Bars', 'For the pedals, for example'), ('number', 'Number', 'One value, large'), ('wheel', 'Steering wheel', 'A wheel that turns with the driver\'s'),
         ('tyres', 'Four wheels', 'One value for each wheel, such as the tyre temperature')]
PAIRS = ('graph', 'delta', 'lines')                   # the kinds that compare with another lap
REFS = [('none', 'nothing'), ('best', 'its best lap so far'), ('last', 'its lap before'), ('battle', 'the car it is battling'), ('hot', 'the chosen hot lap'), ('car', 'another car, same lap'), ('carbest', 'another car, its best lap so far')]
REF_TIP = 'Drawn thinner. "Best so far" is never a lap that is still to come.\n"The car it is battling" changes by itself: the car within a second in front or behind on the same lap, and round a pass the other car of it. Its line comes as far as that car has come, and "Time gained or lost" shows the gap to it: + behind, \u2212 ahead.\n"The chosen hot lap" is one lap you pick in the Hot laps tab, also of another session.'
MOST = dict(graph=4, bar=4, number=1, wheel=1)      # channels an element can have
# the channels that exist for each wheel, without the wheel: what "Four wheels" can show
FAMILIES = list(dict.fromkeys(n[:-3] for n in teltrace.CHANNELS if n.endswith(' FL')))
SAYS = {'Throttle': 'What the car gets, with rF2\'s own blips and lifts when it changes gear. This is what a replay holds, so it is there for every car.',
        'Throttle Pedal': 'What the driver\'s foot does.', 'Brake': 'What the car gets.', 'Brake Pedal': 'What the driver\'s foot does.'}
SRC = dict(replay='from the replay, for every car', skrtel='from the telemetry file', motec='from the MoTeC log')


def _el(type_, name, box, fs, **opts):             # the box as one: a graph has an option x too
    x, y, w, h = box
    return dict(type=type_, name=name, on=True, x=x, y=y, w=w, h=h, fs=fs, z=1, op=100, bg='#14171d', bga=88, fg='#f1f3f6', acc='#6fd3e8', rad=8, lock=False,
                opts=dict(dict(car='focus', missing='hide'), **opts))


def fresh(type_):
    """A new element of a kind, as it is when it is added."""
    return dict(graph=lambda: _el('graph', 'Graph', (60, 640, 1800, 380), 22, ch=['Speed', 'Throttle', 'Brake', 'Gear'], x='dist', span='lap', ref='shared', title='', corners=True, marks=False, legend=True),
                delta=lambda: _el('delta', 'Time gained or lost', (60, 490, 1800, 140), 22, ref='shared', x='dist', span='lap', title='', corners=False, marks=False, legend=True),
                lines=lambda: _el('lines', 'Driving lines', (1420, 60, 440, 960), 20, ref='shared', view='corners', ahead=150, by='speed', corners=True, legend=True, title=''),
                number=lambda: _el('number', 'Number', (60, 60, 220, 90), 22, ch=['Speed'], title=''),
                bar=lambda: _el('bar', 'Bars', (60, 170, 200, 200), 22, ch=['Throttle', 'Brake'], dir='up'),
                wheel=lambda: _el('wheel', 'Steering wheel', (300, 170, 200, 200), 22, ch=['Steering'], lock=540, legend=True),
                tyres=lambda: _el('tyres', 'Four wheels', (540, 60, 300, 260), 22, ch='Tyre Temp Inner', title='', legend=True))[type_]()


def default_layout():
    return dict(font='Bahnschrift', ref='best', elements=dict(graph1=fresh('graph'), delta1=dict(fresh('delta'), z=2)))


class Channels(QDialog):
    """Which channels to show. Every one says what this race has of it for this car."""

    def __init__(self, parent, picked, most, have, car, wait='open a replay to see'):
        super().__init__(parent)
        self.setWindowTitle('Channels')
        self.resize(620, 720)
        self.most, self.order = most, [n for n in picked if n in teltrace.CHANNELS]
        v = QVBoxLayout(self)
        x = QLabel(('Tick %s.' % ('the one to show' if most == 1 else 'up to %d' % most)) + ' On the right: what this race has for %s. '
                   'The six from the replay are there for every car; the others need a telemetry file of that car.' % car)
        x.setWordWrap(True)
        v.addWidget(x)
        f = QLineEdit()
        f.setPlaceholderText('type to find one, for example "temp"')
        f.textChanged.connect(self.only)
        f.setToolTip('Shows only the channels with these letters in their name')
        v.addWidget(f)
        self.tree = t = QTreeWidget()
        t.setHeaderLabels(['Channel', 'Unit', 'In this race'])
        t.setColumnWidth(0, 270)
        t.setColumnWidth(1, 60)
        groups, self.items = {}, {}
        for n, k in teltrace.CHANNELS.items():
            g = groups.get(k.group)
            if g is None:
                g = groups[k.group] = QTreeWidgetItem(t, [k.group])
            it = self.items[n] = QTreeWidgetItem(g, [n, {'C': '°C'}.get(k.unit, k.unit), wait if have is None else SRC.get(have.get(n), '–')])
            it.setCheckState(0, Qt.Checked if n in self.order else Qt.Unchecked)
            it.setData(0, Qt.UserRole, n)
            it.setToolTip(0, SAYS.get(n, ''))
            if have is not None and n not in have:
                for c in range(3):
                    it.setForeground(c, QColor('#7d8593'))
        for name, g in groups.items():
            g.setExpanded(name == 'Driver' or any(self.items[n].parent() is g for n in self.order))
        t.itemChanged.connect(self.ticked)
        v.addWidget(t, 1)
        self.says = QLabel('')
        self.says.setWordWrap(True)
        v.addWidget(self.says)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        self.ok = bb.button(QDialogButtonBox.Ok)
        v.addWidget(bb)
        self.tell()

    def keyPressEvent(self, ev):
        """Enter in the search box is for the search, not for OK."""
        if ev.key() in (Qt.Key_Return, Qt.Key_Enter) and isinstance(self.focusWidget(), QLineEdit):
            return
        super().keyPressEvent(ev)

    def ticked(self, it, col=0):
        """A channel was ticked or not. order: in the order they were ticked, which is also the order they are drawn in."""
        n = it.data(0, Qt.UserRole)
        if not n:
            return
        on = it.checkState(0) == Qt.Checked
        if on and n not in self.order:
            self.order.append(n)
        elif not on and n in self.order:
            self.order.remove(n)
        while len(self.order) > self.most:                 # the one ticked first makes room
            old = self.order.pop(0)
            self.tree.blockSignals(True)
            self.items[old].setCheckState(0, Qt.Unchecked)
            self.tree.blockSignals(False)
        self.tell()

    def tell(self):
        self.says.setText('Shown: ' + (', '.join(self.order) or 'nothing yet'))
        self.ok.setEnabled(bool(self.order))

    def only(self, text):
        """The search box: channels with all of these words in their name, in any order."""
        want = text.lower().split()
        for i in range(self.tree.topLevelItemCount()):
            g, any_ = self.tree.topLevelItem(i), False
            for j in range(g.childCount()):
                it = g.child(j)
                hit = all(w in it.text(0).lower() for w in want)
                it.setHidden(not hit)
                any_ = any_ or hit
            g.setHidden(not any_)
            if want and any_:
                g.setExpanded(True)


class Page(QWebEngineView):
    """Files dropped on it are refused: the browser would open them in place of the page."""

    def dragEnterEvent(self, ev):
        ev.ignore()

    dragMoveEvent = dropEvent = dragEnterEvent


class TelemetryTab(QWidget):
    edited = Signal(object)                # from the page, on a server thread
    news = Signal()                        # from the reading thread
    told = Signal(str)

    def __init__(self, overlay, data_dir, load_settings, save_settings, say):
        super().__init__()
        self.ov, self.srv = overlay, overlay.srv
        self.dir = os.path.join(data_dir, 'overlays', 'telemetry')
        self.load_settings, self.save_settings, self.say = load_settings, save_settings, say
        # name: the open layout, sel: the id of the selected element, view: the page inside the tab, T: teltrace.Telemetry
        self.race = self.name = self.sel = self.view = self.T = None
        self.made_up = None                # as in the Overlay tab: a layout that Studio made in place of one it could not read
        self.corners = lambda: []          # main.py: the corners of this track, [(metres, name)]
        self.sections = lambda: None       # main.py: where they begin and end, if the user changed it (bends.sections)
        self.playing_lap = lambda: None    # main.py: the hot lap that plays, as teltrace's tick.play. Called on the server's threads: reads only
        self.pick_hot = lambda: None       # main.py: opens the Hot laps tab
        self.undo_stack, self.undo_key, self.undo_t = [], None, 0
        self.filling = self.form_due = False      # filling: the list is changed by the program, not by the user; form_due: see busy()
        self.lost_lbl = self.first = None         # the line that says what this race does not have; the first car of the race
        self.speed = 0.0                   # rF2's, as the page was last told
        if not self.srv:                   # the overlay's own tab says why
            QVBoxLayout(self).addWidget(QLabel('The telemetry needs the overlay, which could not start. The Overlay tab says why.'))
            return
        self.saver = QTimer(self)                 # the layout is written 0.4 s after the last change
        self.saver.setSingleShot(True)
        self.saver.setInterval(400)
        self.saver.timeout.connect(self.write)
        self.told.connect(say)
        self.news.connect(self.refresh_files)
        self.T = teltrace.Telemetry(self.srv.tel, self.told.emit, self.news.emit)
        self.srv.trace, self.srv.trace_hot, self.srv.on_tel_page = self.T.trace, self.T.trace_hot, self.T.need
        self.srv.tel.tick, self.srv.tel.on_edit = self.tick, self.edited.emit
        if self.srv.tel.seen and self.srv.page_on == 'telemetry':      # the page in OBS was quicker than this tab
            self.T.need()
        self.ov.tel_empty = lambda: ('Nothing is switched on in the Telemetry tab' if not any(e.get('on') for e in self.layout_d['elements'].values()) else
                                     '' if self.T.b else self.T.note or 'The telemetry is being read')
        self.edited.connect(self.page_edit)
        self.build()
        os.makedirs(self.dir, exist_ok=True)
        want = load_settings().get('telemetry_layout') or 'My telemetry'
        self.open_layout(want if want in self.layouts() else (self.layouts() or [want])[0])
        self.refresh_files()
        QApplication.instance().aboutToQuit.connect(self.write)
        self.clockwork = QTimer(self)             # four times a second: the labels, the slider and the car box follow the moment
        self.clockwork.timeout.connect(self.refresh)
        self.clockwork.start(250)

    def showEvent(self, ev):
        """The page and the readings are only made once somebody looks: they cost memory."""
        super().showEvent(ev)
        if self.srv and not self.view:
            self.view = Page()
            self.view.setMinimumSize(480, 270)
            self.view.setContextMenuPolicy(Qt.NoContextMenu)
            self.view.page().setBackgroundColor(QColor('#22262d'))
            self.view.settings().setAttribute(QWebEngineSettings.WebAttribute.ShowScrollBars, False)
            self.view.settings().setFontSize(QWebEngineSettings.FontSize.MinimumLogicalFontSize, 1)       # the picture is small here: letters under 6 px were drawn larger than they are, and ran into each other
            self.sp.replaceWidget(1, self.view)
            self.sp.setStretchFactor(1, 1)
            self.view.load(QUrl(self.srv.url + 'telemetry?edit=' + self.srv.token))
        if self.srv:
            self.T.need()
            self.look()
            self.form()
            self.push()                    # the size of the OBS source may have been changed in the Overlay tab

    # ------------------------------------------------------------ window
    def build(self):
        v = QVBoxLayout(self)
        top = room.Flow(6)
        top.addWidget(QLabel('Layout'))
        self.pick = QComboBox()
        self.pick.setMinimumWidth(180)
        self.pick.setToolTip('The telemetry design in use. Make one per league with "Save as". These are not the layouts of the Overlay tab.')
        self.pick.activated.connect(lambda i: self.open_layout(self.pick.itemText(i)))
        top.addWidget(self.pick)
        for label, tip, fn in (('Save as…', 'A copy under a new name', self.save_as), ('Undo', 'Take back the last change (Ctrl+Z on the picture)', self.undo),
                               ('Delete layout…', 'Deletes the whole layout whose name is in the box, not the element that is chosen. Asks first', self.delete_layout)):
            b = QPushButton(label)
            b.setToolTip(tip)
            b.clicked.connect(lambda _=False, fn=fn: fn())
            top.addWidget(b)
        top.addStretch(1)
        self.obs_lbl = QLabel('')
        top.addWidget(self.obs_lbl)
        b = QPushButton('Copy OBS address')
        b.setToolTip('OBS needs one Browser source, with this address. It is the same one as in the Overlay tab')
        b.clicked.connect(self.ov.copy_url)
        top.addWidget(b)
        v.addLayout(top)
        # one choice for all of it, always in sight
        row = QHBoxLayout()
        row.addWidget(QLabel('<b>Compare with</b>'))
        self.ref_box, self.ref_car = QComboBox(), QComboBox()
        for k, text in REFS:
            self.ref_box.addItem(text, k)
        self.ref_box.setToolTip('The lap that every graph, the time gained or lost and the driving lines are compared with.\n' + REF_TIP)
        self.ref_box.activated.connect(lambda i: self.change('ref', lambda: self.set_ref(self.layout_d, self.ref_box.itemData(i)), True))
        self.ref_car.setToolTip('The other car. For this race only: another race has other cars')
        self.ref_car.activated.connect(lambda i: isinstance(self.layout_d.get('ref'), dict) and self.change('refcar', lambda: self.set_car(self.layout_d['ref'], self.ref_car.itemData(i)), True))
        self.ref_btn = QPushButton('Choose\u2026')
        self.ref_btn.setToolTip('Opens the Hot laps tab, where you pick the lap to compare with')
        self.ref_btn.clicked.connect(lambda: self.pick_hot())
        self.ref_lbl = QLabel('')
        self.ref_lbl.setStyleSheet('color:#9aa3b2')
        for x in (self.ref_box, self.ref_car):
            x.setProperty('no_wheel', True)
            x.setFocusPolicy(Qt.StrongFocus)
            x.installEventFilter(self)
        for x in (self.ref_box, self.ref_car, self.ref_btn):
            row.addWidget(x)
        row.addWidget(self.ref_lbl, 1)
        v.addLayout(row)

        self.sp = sp = QSplitter(Qt.Horizontal)
        left = QWidget()
        lv = QVBoxLayout(left)
        lv.setContentsMargins(0, 0, 0, 0)
        lv.addWidget(QLabel('<b>Elements</b><br>tick = shown, top = in front'))
        self.list = QListWidget()
        self.list.setToolTip('Tick = shown. Click one to change it on the right. Drag it up to put it in front of the others.')
        self.list.setDragDropMode(QAbstractItemView.InternalMove)
        self.list.currentItemChanged.connect(lambda it, _: it and not self.filling and self.select(it.data(Qt.UserRole)))
        self.list.itemChanged.connect(self.ticked)
        self.list.model().rowsMoved.connect(lambda *_: QTimer.singleShot(0, self.layered))
        lv.addWidget(self.list, 1)
        row = QHBoxLayout()
        self.add_btn = QPushButton('+ Add')
        menu = QMenu(self.add_btn)
        menu.setToolTipsVisible(True)
        for k, label, tip in KINDS:
            menu.addAction(label, lambda k=k: self.add(k)).setToolTip(tip)
        self.add_btn.setMenu(menu)
        self.add_btn.setToolTip('Add a graph, bars, a number, a steering wheel or the four wheels. As many as you like.')
        self.rm = QPushButton('Remove')
        self.rm.setToolTip('Remove the selected element')
        self.rm.clicked.connect(self.remove)
        row.addWidget(self.add_btn)
        row.addWidget(self.rm)
        lv.addLayout(row)
        row = QHBoxLayout()
        row.addWidget(QLabel('Font'))
        self.font_box = QComboBox()
        self.font_box.addItems(FONTS)
        self.font_box.activated.connect(lambda i: self.change('font', lambda: self.layout_d.update(font=FONTS[i])))
        self.font_box.setToolTip('The letters used on the whole telemetry overlay')
        row.addWidget(self.font_box, 1)
        lv.addLayout(row)
        lv.addWidget(QLabel('<b>Telemetry files of this race</b>'))
        self.files = QListWidget()
        self.files.setMaximumHeight(130)
        self.files.setWordWrap(True)
        self.files.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.files.setContextMenuPolicy(Qt.CustomContextMenu)
        self.files.customContextMenuRequested.connect(self.file_menu)
        self.files.setToolTip('Studio looks for them by itself where the SkrTelemetry plugin and the MoTeC plugin write.\nA file is only used when the car in it was at the same places at the same times as a car in this replay.\nRight-click one you added yourself to take it off the list.')
        lv.addWidget(self.files)
        self.files_lbl = QLabel('')
        self.files_lbl.setWordWrap(True)
        lv.addWidget(self.files_lbl)
        row = QHBoxLayout()
        b = QPushButton('Add file…')
        b.setToolTip('A telemetry file from somewhere else, for example one another driver sent you: .skrtel or MoTeC .ld')
        b.clicked.connect(lambda: self.add_files())
        row.addWidget(b)
        b = QPushButton('Look again')
        b.setToolTip('Looks for telemetry files once more')
        b.clicked.connect(lambda: self.race and self.T.set_files(self.extra()))
        row.addWidget(b)
        lv.addLayout(row)
        sp.addWidget(left)
        sp.addWidget(QWidget())                             # the page takes this place, see showEvent
        self.props = QScrollArea()
        self.props.setWidgetResizable(True)
        self.props.setMinimumWidth(400)
        self.props.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        sp.addWidget(self.props)
        sp.setStretchFactor(1, 1)
        sp.setSizes([230, 880, 400])
        v.addWidget(sp, 1)

        # the same moment as in the Overlay tab: these move that one's controls, there is only one preview
        bot = room.Flow(6)
        self.shows = QLabel('')
        bot.addWidget(self.shows)
        self.scrub = QSlider(Qt.Horizontal)
        self.scrub.setToolTip('Drag to see another moment of the race. This does not move rF2. The preview of the Overlay tab goes along.')
        self.scrub.valueChanged.connect(self.scrubbed)
        bot.addWidget(self.scrub, 1)
        self.t_lbl = QLabel('')
        self.t_lbl.setMinimumWidth(110)
        bot.addWidget(self.t_lbl)
        bot.addWidget(QLabel('Car'))
        self.car_box = QComboBox()
        self.car_box.setMinimumWidth(170)
        self.car_box.setToolTip('The car on camera, for the preview. When rF2 plays this replay it is the car rF2 shows.')
        self.car_box.activated.connect(lambda i: (self.ov.follow(False), setattr(self.ov, 'focus', self.car_box.itemData(i)), self.refresh()))
        bot.addWidget(self.car_box)
        self.run = QCheckBox('run clock')
        self.run.setToolTip('Lets the preview time run on by itself. It does not touch rF2.')
        self.run.toggled.connect(lambda on: (self.keep_car(), self.ov.run.setChecked(on)))
        bot.addWidget(self.run)
        self.live = QPushButton('Follow rF2')
        self.live.setToolTip('Back to what rF2 shows, when it plays this replay')
        self.live.clicked.connect(lambda: self.ov.follow(True))
        bot.addWidget(self.live)
        v.addLayout(bot)

    # ----------------------------------------------------------- layouts
    def layouts(self):
        try:
            return sorted(f[:-5] for f in os.listdir(self.dir) if f.endswith('.json'))
        except OSError:
            return []

    def path(self, name):
        return os.path.join(self.dir, name + '.json')

    def open_layout(self, name):
        """Writes the one that is open and opens this one; a new one if there is no such file. One that cannot be used: as in
        the Overlay tab (open_layout there), it is named and left as it is, and never keeps Studio from starting."""
        self.write()
        was, self.name = (self.name, getattr(self, 'layout_d', None), self.sel, self.undo_stack), None      # no name: nothing is written meanwhile
        try:
            try:
                d = clean(savefile.load(self.path(name)))
            except FileNotFoundError:
                d = default_layout()
            self.show_layout(d)
        except Exception as e:
            text = 'The telemetry layout "%s" could not be used (%s). It is left as it is on disk: %s' % (name, e, self.path(name))
            if was[0]:
                self.name, self.layout_d, self.sel, self.undo_stack = was
                self.fill_pick()
                self.fill_list()
                self.form()
                self.push()
                return QMessageBox.warning(self, 'Telemetry', text)
            self.show_layout(default_layout())
            self.name = next(n for n in ('My telemetry %d' % i for i in range(2, 9999)) if not os.path.exists(self.path(n)))
            self.ov.start_trouble('%s. A new one, "%s", is used.' % (text, self.name))
            if isinstance(e, OSError):               # perhaps only for this moment: it stays the choice for the next start
                self.made_up = self.name, copy.deepcopy(self.layout_d)
                return self.fill_pick()
            name = self.name
        self.name = name
        self.write()
        self.fill_pick()
        self.save_settings(telemetry_layout=name)

    def show_layout(self, d):
        """This layout in the window and on the page."""
        unique_z(d['elements'])
        self.layout_d = d
        self.undo_stack, self.undo_key = [], None
        self.sel = next(iter(d['elements']), None)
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
        if not self.name or (self.name, self.layout_d) == self.made_up:       # nobody changed it: as in the Overlay tab
            return True
        self.made_up = None
        return savefile.write_json(self.path(self.name), self.layout_d, ensure_ascii=False, indent=1)

    def save_as(self):
        name, ok = QInputDialog.getText(self, 'Save layout as', 'Name')
        name = re.sub(r'[<>:"/\\|?*]', '', name).strip(' .')[:80].strip()
        if not ok or not name:
            return
        if name.lower() in [x.lower() for x in self.layouts()] and QMessageBox.question(self, 'Telemetry', 'Replace the layout "%s"?' % name) != QMessageBox.Yes:
            return
        self.write()
        self.made_up = None
        was, self.name = self.name, name
        if not self.write():
            savefile.forget(self.path(name))
            self.name = was
            return QMessageBox.warning(self, 'Telemetry', 'The layout could not be saved as "%s". The file could not be written.' % name)
        self.save_settings(telemetry_layout=name)
        self.fill_pick()
        self.say('telemetry: layout saved as %s' % name)

    def delete_layout(self):
        if QMessageBox.question(self, 'Telemetry', 'Delete the whole layout "%s"? This cannot be undone.' % self.name, QMessageBox.Yes | QMessageBox.Cancel, QMessageBox.Cancel) != QMessageBox.Yes:
            return
        self.saver.stop()
        try:
            os.remove(self.path(self.name))
        except FileNotFoundError:
            pass                                   # gone already
        except OSError as e:
            return QMessageBox.warning(self, 'Telemetry', 'The layout "%s" could not be deleted (%s).' % (self.name, e.strerror or e))
        savefile.forget(self.path(self.name))
        self.name = None
        self.open_layout(next((n for n in self.layouts() if self.reads(n)), None) or next(n for n in ['My telemetry'] + ['My telemetry %d' % i for i in range(2, 999)] if not os.path.exists(self.path(n))))

    def reads(self, name):
        """Can this layout be opened?"""
        try:
            return bool(clean(savefile.load(self.path(name))))
        except Exception:
            return False

    # ----------------------------------------------------------- changes
    def change(self, key, fn, form=False):
        """Every edit goes through here: undo, the change, push, save."""
        now = time.monotonic()
        if key != self.undo_key or now - self.undo_t > 1.0:      # one run of a spin box = one undo
            self.undo_stack = self.undo_stack[-99:] + [json.dumps(self.layout_d)]
        self.undo_key, self.undo_t = key, now
        fn()
        self.push()
        self.saver.start()
        if form:
            QTimer.singleShot(0, self.form)      # not now: the control that called this would be deleted under it

    def undo(self):
        """The whole layout as it was before the last change; up to 100 steps."""
        if not self.undo_stack:
            return
        self.layout_d = json.loads(self.undo_stack.pop())
        self.undo_key = None
        if self.sel not in self.layout_d['elements']:
            self.sel = next(iter(self.layout_d['elements']), None)
        self.fill_list()
        self.form()
        self.push()
        self.saver.start()

    def push(self):
        """The layout to every open page, with the selected element and the editor's background. A car of another race goes out as
        -1, which no race has: the page then shows nothing rather than the wrong car."""
        d = copy.deepcopy(dict(self.layout_d, sel=self.sel, k=self.ov.k, back_css='#22262d'))
        self.fill_shared()
        for e in d['elements'].values():               # the numbers of the cars are of one race: in another one they are other cars
            # "the chosen hot lap" means: that lap when one is chosen, else what was compared with before. A race opened after the hot laps
            # has none, and its time difference would be gone (30 Dec 2026). Only in this copy: the layout keeps the choice
            if e['opts'].get('ref') == 'shared':         # the page is told which lap, not where that was chosen
                e['opts'].update(ref=copy.deepcopy(d.get('ref') or 'none'), was=copy.deepcopy(d.get('was') or 'best'))
            if e['opts'].get('ref') == 'hot' and self.T and not self.T.hot():
                was = e['opts'].get('was') or 'best'
                e['opts']['ref'] = 'best' if isinstance(was, dict) and self.foreign(was) else was
            for o in (e['opts'], e['opts'].get('ref')):
                if isinstance(o, dict) and isinstance(o.get('car'), int) and self.foreign(o):
                    o['car'] = -1
        self.srv.tel.set_layout(d)

    def ref_now(self, e):
        """What an element is compared with: its own choice, or that of the layout."""
        ref = e['opts'].get('ref') or 'none'
        return (self.layout_d.get('ref') or 'none') if ref == 'shared' else ref

    def ref_name(self, ref):
        """A choice of "Compare with" in words."""
        if isinstance(ref, dict):
            who = 'a car of another race' if self.foreign(ref) else self.car_name(ref.get('car')) if self.race else 'another car'
            return who + (', its best lap so far' if ref.get('lap') == 'best' else ', same lap')
        return dict(REFS).get(ref, 'nothing')

    def fill_shared(self):
        """The row "Compare with" over the picture, as the layout has it, and which elements that are shown do not go with it."""
        ref = self.layout_d.get('ref') or 'none'
        other = isinstance(ref, dict)
        if not (self.ref_box.view().isVisible() or self.ref_car.view().isVisible()):
            self.ref_box.setCurrentIndex(self.ref_box.findData(('carbest' if ref.get('lap') == 'best' else 'car') if other else ref))
            self.ref_car.setVisible(other)
            if other:
                items = self.car_items(ref)
                if [(self.ref_car.itemData(i), self.ref_car.itemText(i)) for i in range(self.ref_car.count())] != items:
                    self.ref_car.clear()
                    for c, text in items:
                        self.ref_car.addItem(text, c)
                self.ref_car.setCurrentIndex(self.ref_car.findData('gone' if self.foreign(ref) else ref.get('car')))
        self.ref_btn.setVisible(ref == 'hot')
        own = [self.label(e) for e in self.layout_d['elements'].values() if e.get('on') and e['type'] in PAIRS and e['opts'].get('ref') != 'shared' and self.ref_now(e) != ref]
        self.ref_lbl.setText('  '.join(x for x in (self.hot_says() if ref == 'hot' and self.T else '', 'Compared with something else: %s.' % ', '.join(own) if own else '') if x))

    def eventFilter(self, w, ev):
        """The wheel over the two boxes of "Compare with" changes nothing."""
        return ev.type() == QEvent.Wheel and w.property('no_wheel') is True or super().eventFilter(w, ev)

    def foreign(self, o):
        """Is the fixed car in here one of another race."""
        return isinstance(o.get('car'), int) and o.get('race') != self.replay()

    def page_edit(self, m):
        """From the picture: a new box, a selection, the cross, or Ctrl+Z."""
        if m.get('undo'):
            return self.undo()
        els, todo = self.layout_d['elements'], []
        if 'select' in m:
            return self.select(m['select']) if m['select'] in els else None
        if m.get('hide') in els:
            self.change('hide' + m['hide'], lambda: els[m['hide']].update(on=False))
            return self.fill_list()
        for id_, box in (m.get('boxes') or {}).items():
            if id_ in els and isinstance(box, dict) and all(isinstance(box.get(k), (int, float)) for k in 'xywh'):
                todo.append((els[id_], {k: box[k] for k in 'xywh'}))
        if todo:                                  # several moved together are one undo
            self.change('box' + '+'.join(sorted(m['boxes'])), lambda: [self.set_box(e, **b) for e, b in todo], form=True)

    def set_box(self, e, **kw):
        """x, y, w, h in the layout's units, put on whole pixels of the OBS source."""
        e.update({k: self.ov.whole(v) for k, v in kw.items()})
        e['w'], e['h'] = max(20, min(1920, e['w'])), max(14, min(1080, e['h']))

    # ------------------------------------------------------ element list
    def label(self, e):
        return e.get('name') or dict((k, n) for k, n, _ in KINDS).get(e['type'], e['type'])

    def fill_list(self):
        self.filling = True
        self.list.clear()
        els = self.layout_d['elements']
        for id_ in sorted(els, key=lambda k: -els[k]['z']):
            it = QListWidgetItem(self.label(els[id_]))
            it.setData(Qt.UserRole, id_)
            it.setFlags((it.flags() | Qt.ItemIsUserCheckable) & ~Qt.ItemIsDropEnabled)
            it.setCheckState(Qt.Checked if els[id_]['on'] else Qt.Unchecked)
            self.list.addItem(it)
            if id_ == self.sel:
                self.list.setCurrentItem(it)
        self.font_box.setCurrentText(self.layout_d.get('font') or FONTS[0])
        self.rm.setEnabled(bool(els))
        self.filling = False

    def ticked(self, it):
        if not self.filling:
            e = self.layout_d['elements'][it.data(Qt.UserRole)]
            on = it.checkState() == Qt.Checked
            if on != e['on']:
                self.change('on' + it.data(Qt.UserRole), lambda: e.update(on=on))

    def layered(self):
        """A row was dragged: the order of the list becomes the layers, top = in front."""
        order = [self.list.item(i).data(Qt.UserRole) for i in range(self.list.count())]
        els = self.layout_d['elements']
        if sorted(order) == sorted(els):
            self.change('z', lambda: [els[k].update(z=len(order) - n) for n, k in enumerate(order)])

    def select(self, id_):
        if id_ == self.sel:
            return
        self.sel = id_
        self.filling = True                        # not a new list: the row under the mouse could not be dragged then
        for i in range(self.list.count()):
            if self.list.item(i).data(Qt.UserRole) == id_:
                self.list.setCurrentRow(i)
        self.filling = False
        self.form()
        self.push()

    def add(self, type_):
        els = self.layout_d['elements']
        id_ = next('%s%d' % (type_, i) for i in range(1, 9999) if '%s%d' % (type_, i) not in els)
        e = fresh(type_)
        names, base = [self.label(x) for x in els.values()], e['name']
        e['name'] = next(n for n in [base] + ['%s %d' % (base, i) for i in range(2, 999)] if n not in names)
        e['z'] = max([x['z'] for x in els.values()], default=0) + 1
        x0, y0 = e['x'], e['y']
        for n in range(1, 50):                     # not exactly over another one
            if not any((x['x'], x['y']) == (e['x'], e['y']) for x in els.values()):
                break
            e['x'], e['y'] = (x0 + 20 * n) % max(20, 1920 - e['w']), (y0 + 40 * n) % max(40, 1080 - e['h'])

        def go():
            els[id_] = e
            self.sel = id_
        self.change('add' + id_, go, form=True)
        self.fill_list()

    def add_lines(self):
        """The driving lines are wanted: one that is there is switched on, else a new one."""
        id_ = next((k for k, e in self.layout_d['elements'].items() if e['type'] == 'lines'), None)
        if id_ is None:
            return self.add('lines')
        if not self.layout_d['elements'][id_]['on']:
            self.change('on' + id_, lambda: self.layout_d['elements'][id_].update(on=True))
            self.fill_list()
        self.select(id_)

    def remove(self):
        if self.sel not in self.layout_d['elements']:
            return
        id_ = self.sel

        def go():
            del self.layout_d['elements'][id_]
            self.sel = next(iter(self.layout_d['elements']), None)
        self.change('rm' + id_, go, form=True)
        self.fill_list()

    # ---------------------------------------------------------- settings
    def car_items(self, o=None):
        """[(car, label)] of this race, with everybody who drives it. o: where a fixed car is kept: one of another race stays in the list, and says so."""
        rows = [(c['id'], ('#%s ' % c['num'] if c['num'] else '') + ' / '.join(dict.fromkeys(n for _, n, _ in c['names'])))
                for c in self.cars() if not c['safety'] or o and o.get('car') == c['id'] and not self.foreign(o)]
        if o and self.foreign(o):
            rows.append(('gone', 'a car of another race'))
        return rows

    def set_car(self, o, v):
        """Puts car v in o (an element's opts or its ref). 'gone' is only the label of a car of another race: nothing changes."""
        if v != 'gone':
            o.update(car=v, race=self.replay())
            if v == 'focus':
                o.pop('race')

    def car_name(self, car):
        """The car, with who drives it at this moment."""
        c = next((c for c in self.cars() if c['id'] == car), None)
        return ('#%s ' % c['num'] if c['num'] else '') + drivers.at(self.race, car, self.ov.preview_t()) if c else 'this car'

    def cam(self):
        """The car on camera: rF2's while it is followed, else that of the preview."""
        live = self.ov.rf2_now() if self.ov.following else None
        return live[1] if live else self.ov.focus if self.ov.focus is not None else self.first

    def keep_car(self):
        """Before leaving rF2: the preview goes on with the car it shows."""
        live = self.ov.rf2_now() if self.ov.following else None
        if live and live[1] is not None:
            self.ov.focus = live[1]

    def form(self):
        """The settings of the selected element, made anew. The place in it and the keyboard stay where they were."""
        if self.view is None:                      # never looked at yet: showEvent makes it
            return
        old, bar = self.props.widget(), self.props.verticalScrollBar().value()
        same = old is not None and self.sel == getattr(self, 'form_sel', None)
        at = [x for x in old.findChildren(QWidget) if x.focusPolicy() != Qt.NoFocus].index(QApplication.focusWidget()) \
            if same and QApplication.focusWidget() in [x for x in old.findChildren(QWidget) if x.focusPolicy() != Qt.NoFocus] else None
        self.make_form()                           # `at` = which of the controls had the keyboard
        self.form_sel = self.sel
        if same:
            self.props.verticalScrollBar().setValue(bar)
            QTimer.singleShot(0, lambda: self.props.verticalScrollBar().setValue(bar))      # its length is only known a moment later
            boxes = [x for x in self.props.widget().findChildren(QWidget) if x.focusPolicy() != Qt.NoFocus]
            if at is not None and at < len(boxes):
                boxes[at].setFocus()

    def make_form(self):
        """Builds the settings from the element: first small makers of rows and controls, then the rows. Every control changes the
        element through change(), with a key of its own so that each makes its own step of undo."""
        self.form_due, self.lost_lbl = False, None
        w = QWidget()
        g = QGridLayout(w)
        g.setColumnStretch(1, 1)
        self.r = 0
        e, id_ = self.layout_d['elements'].get(self.sel), self.sel
        if not e:
            x = QLabel('Nothing here yet. "+ Add" on the left adds a graph, the driving lines, bars, a number, a steering wheel or the four wheels.')
            x.setWordWrap(True)
            g.addWidget(x, 0, 0)
            g.setRowStretch(1, 1)
            return self.props.setWidget(w)
        o, ty = e['opts'], e['type']

        def line(label, *ws, tip=''):
            g.addWidget(QLabel(label), self.r, 0)
            h = QHBoxLayout()
            for x in ws:
                if tip:
                    x.setToolTip(tip)
                h.addWidget(x, 1 if len(ws) == 1 else 0)
            g.addLayout(h, self.r, 1)
            self.r += 1

        def head(text):
            x = QLabel('<b>%s</b>' % text)
            x.setStyleSheet('color:#6fd3e8;padding-top:8px')
            g.addWidget(x, self.r, 0, 1, 2)
            self.r += 1

        def still(x):                              # the wheel over it scrolls the panel and changes nothing
            x.setProperty('no_wheel', True)
            x.setFocusPolicy(Qt.StrongFocus)
            x.installEventFilter(self.window())
            return x

        def note(s):
            x = QLabel(s)
            x.setWordWrap(True)
            x.setStyleSheet('color:#9aa3b2')
            g.addWidget(x, self.r, 0, 1, 2)
            self.r += 1
            return x

        def num(get, put, lo, hi, suffix='', key=''):
            s = QSpinBox()
            s.setRange(round(lo), round(hi))
            s.setValue(round(get))
            s.setSuffix(suffix)
            s.setKeyboardTracking(False)
            s.valueChanged.connect(lambda v: self.change(id_ + key, lambda: put(v)))
            return still(s)

        def tick(k, label, tip=''):
            c = QCheckBox(label)
            c.setToolTip(tip)
            c.setChecked(o.get(k) is not False and bool(o.get(k, True)))
            c.toggled.connect(lambda v: self.change(id_ + k, lambda: o.update({k: v})))
            return c

        def combo(items, now, put, key, form=False):
            c = QComboBox()
            for k, label in items:
                c.addItem(label, k)
            c.setCurrentIndex(max(0, next((i for i, (k, _) in enumerate(items) if k == now), 0)))
            c.activated.connect(lambda i: self.change(id_ + key, lambda: put(items[i][0]), form))
            c.setMinimumWidth(120)                 # a long name is shortened in the box, it does not widen the panel
            return still(c)

        def text(get, put, key, hint=''):
            t = QLineEdit(get)
            t.setPlaceholderText(hint)
            t.textEdited.connect(lambda v: self.change(id_ + key, lambda: put(v)))
            return t

        def colour(k):
            b = QPushButton(e[k])
            paint = lambda: shiboken6.isValid(b) and (b.setText(e[k]), b.setStyleSheet('background:%s;color:%s;padding:3px' % (e[k], '#111' if QColor(e[k]).lightness() > 120 else '#eee')))

            def go():
                c = QColorDialog.getColor(QColor(e[k]), self)
                if c.isValid():
                    self.change(id_ + k, lambda: e.update({k: c.name()}))
                    paint()
            b.clicked.connect(go)
            paint()
            return b

        head(self.label(e))
        t = text(e.get('name') or '', lambda v: e.update(name=v), 'name', 'its name in the list')
        t.textEdited.connect(lambda v: self.relabel(id_))
        line('Name', t, tip='Only for the list on the left')
        head('What it shows')
        if ty in MOST:
            b = QPushButton('\n'.join(o.get('ch') or []) or 'choose…')      # under each other: four long names are wider than the panel
            b.clicked.connect(lambda: self.channels(id_))
            line('Channels' if MOST[ty] > 1 else 'Channel', b, tip='Click to choose. The list says what this race has.')
            self.lost_lbl = note(self.lost(e))
            self.lost_lbl.setVisible(bool(self.lost_lbl.text()))
        if ty == 'tyres':
            line('Value', combo([(f, f) for f in FAMILIES], o.get('ch'), lambda v: o.update(ch=v), 'ch', True), tip='What to show for each of the four wheels. All of these need a telemetry file.')
            self.lost_lbl = note(self.lost(e))
            self.lost_lbl.setVisible(bool(self.lost_lbl.text()))
        line('Car', combo([('focus', 'The car on camera')] + self.car_items(o), 'gone' if self.foreign(o) else o.get('car', 'focus'), lambda v: self.set_car(o, v), 'car', True),
             tip='A fixed car is for this race only: another race has other cars')
        if ty in PAIRS:
            ref = o.get('ref') or 'none'
            other = isinstance(ref, dict)
            what = combo([('shared', 'the same as all: ' + self.ref_name(self.layout_d.get('ref')))] + [x for x in REFS if x[0] != 'none' or ty != 'delta'],
                         ('carbest' if ref.get('lap') == 'best' else 'car') if other else ref, lambda v: self.set_ref(o, v, self.car_of(e)), 'ref', True)
            pick = []
            if ref == 'hot':
                pick = [QPushButton('Choose\u2026')]
                pick[0].clicked.connect(lambda: self.pick_hot())
            line('Compare with', what, *pick, tip='Normally the choice over the picture, which is for all of them. Another choice here is for this element only.\nDrawn thinner. ' + REF_TIP.replace('Drawn thinner. ', ''))
            if pick:                                   # line() gave it the tip of the box beside it
                pick[0].setToolTip('Opens the Hot laps tab, where you pick the lap to compare with')
                note(self.hot_says())
                if not self.T.hot():
                    note('Until then it compares as before, or with its best lap.')
            if other:
                line('The other car', combo(self.car_items(ref), 'gone' if self.foreign(ref) else ref.get('car'), lambda v: self.set_car(ref, v), 'refcar', True), tip='For this race only: another race has other cars')
                b = self.T.b
                gone = [n for n in o.get('ch') or [] if n not in b.have(ref['car'])] if ty == 'graph' and b and b.files and not self.foreign(ref) and ref['car'] in b.full else []
                if gone:
                    note('No line to compare for %s: that car has no telemetry file with it.' % ', '.join(gone))
        if ty in ('graph', 'delta'):
            line('Along the bottom', combo([('dist', 'distance round the lap'), ('time', 'time')], o.get('x', 'dist'), lambda v: o.update(x=v, span='lap' if o.get('span') == 'lap' else (10 if v == 'time' else 500)), 'x', True),
                 tip='Over the distance two laps are compared at the same place on the track')
            roll = o.get('span') not in (None, 'lap')
            s = combo([('lap', 'the whole lap'), ('roll', 'only the last part')], 'roll' if roll else 'lap', lambda v: o.update(span='lap' if v == 'lap' else 10 if o.get('x') == 'time' else 500), 'span', True)
            line('Shows', s, tip='The whole lap fills up as the car drives. The last part moves along with the car.')
            if roll:
                line('The last', num(o['span'], lambda v: o.update(span=v), *((3, 300, ' s') if o.get('x') == 'time' else (50, 5000, ' m')), key='spanv'), tip='How much of the lap is in sight, up to the car')
            names = tick('corners', 'Corner names', 'The names from the Corners tab, over the graph')
            marks = tick('marks', 'Mark the corners', 'A clear yellow line at each corner of the Corners tab, also without the names')
            line('', marks)
            line('', names, tick('legend', 'Values at the right', 'The numbers at this moment, and those of the lap it is compared with'))
            says = 'Corners are only shown over the distance.' if o.get('x') == 'time' else 'This track has no corner names yet: see the Corners tab.' if self.race and not self.corners() else ''
            if says:
                x = note(says)
                show = lambda *_: x.setVisible(names.isChecked() or marks.isChecked())
                show()
                names.toggled.connect(show)
                marks.toggled.connect(show)
        if ty == 'graph':
            ends = []
            for k in ('min', 'max'):
                t = QLineEdit('' if number(o.get(k)) is None else '%g' % o[k])
                t.setPlaceholderText('auto')
                ends.append(t)

            def limits():                          # when the box is left: half a number would make the scale jump
                lo, hi = (number(t.text()) for t in ends)
                lo, hi = (hi, lo) if lo is not None and hi is not None and lo > hi else (lo, hi)
                hi = None if lo is not None and lo == hi else hi
                for t, v in zip(ends, (lo, hi)):
                    t.setText('' if v is None else '%g' % v)
                if (lo, hi) != (number(o.get('min')), number(o.get('max'))):
                    self.change(id_ + 'ends', lambda: o.update(min=lo, max=hi))
            for t in ends:
                t.editingFinished.connect(limits)
            line('First scale from, to', *ends, tip='The ends of the upper scale. Empty = by the values.')
        if ty == 'lines':
            line('View', combo([('corners', 'whole corner, stands still'), ('follow', 'follows the car all the time')], o.get('view', 'corners'), lambda v: o.update(view=v), 'view', True),
                 tip='Whole corner: it fades out before a corner and shows all of it, and after the way out it follows the car again. Where a corner begins and ends: the red parts of the map in the Corners tab')
            line('Metres ahead', num(o.get('ahead') or 150, lambda v: o.update(ahead=v), 40, 600, ' m', 'ahead'), tip='While it follows the car: how much of the road before the car is in sight. Less = larger')
            line('Colour my line by', combo([('speed', 'speed difference'), ('pedals', 'pedals'), ('one', 'one colour')], o.get('by', 'speed'), lambda v: o.update(by=v), 'by', True),
                 tip='Speed difference: green = faster than the lap it is compared with at the same place, red = slower, full colour at 15 km/h. The number beside the car is that difference.\nThe other lap is a thin white line. With no lap to compare with it shows the pedals.\nPedals: green = throttle, red = brake, yellow = neither; darker = less pedal.')
            if o.get('by', 'speed') == 'speed' and self.ref_now(e) == 'none':
                note('There is no lap to compare with, so the pedals are shown: see "Compare with".')
            line('', tick('corners', 'Corner names', 'The names from the Corners tab, beside the road'), tick('legend', 'Names and colours below', 'Which line is whose, and what the colours mean'))
            if self.race and not self.race.get('tmap'):
                note('This track has no map: only the lines are shown, without the road, and the view always follows the car.')
        if ty == 'bar':
            line('Direction', combo([('up', 'upwards'), ('right', 'to the right')], o.get('dir', 'up'), lambda v: o.update(dir=v), 'dir'), tip='Which way the bars grow')
        if ty == 'wheel':
            line('Wheel turns', num(o.get('lock') or 540, lambda v: o.update(lock=v), 90, 1440, '°', 'lock'), tip='From full left to full right, as set for your car. The replay only has the part of it in %.')
        if ty in ('wheel', 'tyres'):
            line('', tick('legend', 'Text', 'Shows the angle under the wheel' if ty == 'wheel' else 'Shows the title above the four boxes'))
        if ty != 'bar' and ty != 'wheel':
            line('Title', text(o.get('title') or '', lambda v: o.update(title=v), 'title', 'none' if ty in PAIRS else 'the channel\'s name'), tip='Your own words above it')
        line('Without data', combo([('hide', 'hide it'), ('say', 'say what is missing')], o.get('missing', 'hide'), lambda v: o.update(missing=v), 'missing'),
             tip='In OBS, when the car on camera has none of this. Here in the editor it always says so.')
        head('Place and look')
        k = self.ov.k
        line('Left, top', *[num(e[c] * k, lambda v, c=c: self.set_box(e, **{c: v / k}), 0, m * k, ' px', c) for c, m in (('x', 1900), ('y', 1066))], tip='In pixels of the OBS source, from the top left')
        line('Width, height', *[num(e[c] * k, lambda v, c=c: self.set_box(e, **{c: v / k}), 14, m * k, ' px', c) for c, m in (('w', 1920), ('h', 1080))], tip='In pixels of the OBS source')
        line('Text size', num(e['fs'], lambda v: e.update(fs=v), 8, 80, '', 'fs'), tip='The size of the letters and numbers')
        line('Panel', colour('bg'), num(e['bga'], lambda v: e.update(bga=v), 0, 100, ' % solid', 'bga'), tip='The colour behind it, and how much of the race shows through: 0 = only the graph')
        line('Text colour', colour('fg'), tip='The colour of the letters and numbers')
        c = QCheckBox('Locked: cannot be moved by accident')
        c.setChecked(bool(e.get('lock')))
        c.toggled.connect(lambda v: self.change(id_ + 'lock', lambda: e.update(lock=v)))
        line('', c)
        g.setRowStretch(self.r, 1)
        tips.sweep(w)
        self.props.setWidget(w)

    def set_hot(self, ref):
        """The hot lap to compare with: None, dict(car, lap) of the open replay, or a hotlaps.Guest. For this race only: another
        race begins without one."""
        if self.T:
            self.T.set_hot(ref)
            self.push()                                # 'hot' stands for another lap now, see there
            self.refresh_files()                       # the settings say which one it is

    def use_hot(self):
        """A lap to compare with was chosen in the Hot laps tab: all that is shown here compares with it from now on.
        Before 30 Dec 2026 the choice there did nothing until each element here was set too, and one was forgotten. Undo brings the layout back."""
        if not self.srv:
            return
        els = [e for e in self.layout_d['elements'].values() if e.get('on') and e['type'] in PAIRS]
        own = [e for e in els if e['opts'].get('ref') != 'shared']
        if self.layout_d.get('ref') != 'hot' or own:

            def go():
                self.set_ref(self.layout_d, 'hot')
                for e in own:
                    e['opts'].pop('was', None)
                    e['opts']['ref'] = 'shared'
            self.change('use_hot', go, True)
            if els:
                self.say('telemetry: %s now compare%s with the chosen hot lap' % (', '.join(e['name'] for e in els), 's' if len(els) == 1 else ''))

    def hot_says(self):
        """The line under "Compare with": which hot lap it is, or why there is none."""
        h = self.T.hot()
        if not h:
            return 'No hot lap chosen.'
        name = ', '.join(x for x in (h['name'], 'lap %s' % h['lap'], h['date']) if x)
        return '%s: %s' % (name, 'loading\u2026' if h['state'] == 'load' else h['why'] + '.' if h['state'] == 'gone' else 'the hot lap is not whole.' if not h['whole'] else
                           'MoTeC, 10 readings a second.' if h['src'] == 'motec' else 'ready.')

    def set_ref(self, o, v, car=None):
        """The choice v in "Compare with". o: the options of an element, or the layout itself; car: the one that is compared, None = that on
        camera. was: what 'hot' stands for while no hot lap is chosen (push)."""
        ref = o.get('ref') or 'none'
        new = self.ref_of(v, ref, self.cam() if car is None else car)      # the one before, when there is no other car to choose
        if new != 'hot':
            o.pop('was', None)
        elif ref != 'hot':
            o['was'] = 'best' if ref == 'shared' else ref
        o['ref'] = new

    def ref_of(self, v, was, mine):
        """opts['ref'] for the choice v in "Compare with"; was: the one before, kept when there is no other car than `mine` to choose."""
        if v not in ('car', 'carbest'):
            return v
        lap = 'best' if v == 'carbest' else 'same'
        if isinstance(was, dict):
            return dict(was, lap=lap)
        car = next((c for c, _ in self.car_items() if c != mine), None)
        if car is None:
            self.say('telemetry: open a replay first, then choose the car to compare with' if not self.race else 'telemetry: there is no other car in this race')
            return was
        return dict(car=car, lap=lap, race=self.replay())

    def relabel(self, id_):
        for i in range(self.list.count()):
            if self.list.item(i).data(Qt.UserRole) == id_:
                self.filling = True
                self.list.item(i).setText(self.label(self.layout_d['elements'][id_]))
                self.filling = False

    def car_of(self, e):
        """The car an element shows now, or None."""
        o = e['opts']
        return self.cam() if o.get('car', 'focus') == 'focus' else None if self.foreign(o) else o['car']

    def lost(self, e):
        """What this race does not have of an element's channels, for the car it shows now."""
        if self.race and self.foreign(e['opts']):
            return 'The car chosen here is one of another race. Choose one of this race, or the car on camera.'
        b, car = self.T.b, self.car_of(e)
        if not b or car is None or not b.files:
            return ''
        ch = e['opts'].get('ch') or []
        ch = [ch + ' ' + w for w in teltrace.telfiles.WHEELS] if isinstance(ch, str) else ch
        have = b.have(car) if car in b.full else {}
        gone = list(dict.fromkeys(n[:-3] if e['type'] == 'tyres' else n for n in ch if n not in have))
        return 'Not in this race for %s: %s.%s' % (self.car_name(car), ', '.join(gone), '' if b.tel.get(car) else ' There is no telemetry file of that car.') if gone else ''

    def channels(self, id_):
        e = self.layout_d['elements'][id_]
        b, car = self.T.b, self.car_of(e)
        wait = 'open a replay to see' if not self.race else 'could not be read' if self.T.note.startswith('the telemetry could not') else 'no car on camera' if b and b.files else 'still reading'
        d = Channels(self, list(e['opts'].get('ch') or []), MOST[e['type']], b.have(car) if b and b.files and car in b.full else None, self.car_name(car) if self.race else 'the car', wait)
        if d.exec() == QDialog.Accepted and d.order:
            self.change(id_ + 'ch', lambda: e['opts'].update(ch=d.order), form=True)

    # -------------------------------------------------------------- race
    def cars(self):
        return teltrace.cars_of(self.race, self.ov.car_table(), self.ov.numbers()) if self.race else []

    def replay(self):
        """The name of the replay's file without folder and ending: the key for fixed cars and for files picked by hand."""
        return os.path.splitext(os.path.basename(self.race['path']))[0] if self.race else ''

    def extra(self):
        """The telemetry files picked by hand for this race, from the settings."""
        return (self.load_settings().get('telemetry_files') or {}).get(self.replay()) or []

    def set_race(self, race, events=()):
        """From main.py when a replay is open. events: Studio's list. Read only if somebody looks: this tab, or a page in OBS."""
        if not self.srv:
            return
        self.race = race
        self.scrub.blockSignals(True)
        self.scrub.setRange(0, int(race['length'] * 4))
        self.scrub.blockSignals(False)
        cars = self.cars()
        self.T.set_race(race, cars, [list(c) for c in self.corners()], self.extra(), events, self.sections())
        if self.view and self.isVisible():
            self.T.need()
        self.fill_cars()
        self.refresh_files()
        self.push()                                # fixed cars are of one race

    def fill_cars(self):
        self.car_box.clear()
        for c, label in self.car_items():
            self.car_box.addItem(label, c)
        self.first = self.car_box.itemData(0)      # for a race whose first event has no car
        self.form()

    def cars_changed(self):
        """From the Overlay tab: numbers, names or colours of the cars were edited."""
        self.look()
        if self.srv and self.race:
            self.fill_cars()

    def look(self):
        """Corner names, the corners themselves, numbers or colours may have changed."""
        if self.srv and self.race:
            self.T.set_look(self.cars(), [list(c) for c in self.corners()], self.sections())

    def add_files(self, paths=None):
        if not self.race:
            return QMessageBox.information(self, 'Telemetry', 'Open a replay first.')
        paths = paths or QFileDialog.getOpenFileNames(self, 'Telemetry files of this race', self.load_settings().get('telemetry_dir') or '', 'Telemetry (*.skrtel *.ld)')[0]
        if not paths:
            return
        d = dict(self.load_settings().get('telemetry_files') or {})
        d[self.replay()] = list(dict.fromkeys(self.extra() + [os.path.abspath(p) for p in paths]))
        self.save_settings(telemetry_files=d, telemetry_dir=os.path.dirname(paths[0]))
        self.T.set_files(self.extra())

    def file_menu(self, pos):
        it = self.files.itemAt(pos)
        path = it.data(Qt.UserRole) if it else None
        mine = [p for p in self.extra() if path and os.path.normcase(os.path.abspath(p)) == os.path.normcase(os.path.abspath(path))]
        if mine:
            m = QMenu(self)
            m.addAction('Take off the list', lambda: self.drop_file(mine))
            m.exec(self.files.mapToGlobal(pos))

    def drop_file(self, paths):
        """Off the list of this race. The file itself stays where it is."""
        d = dict(self.load_settings().get('telemetry_files') or {})
        d[self.replay()] = [p for p in self.extra() if p not in paths]
        self.save_settings(telemetry_files={k: v for k, v in d.items() if v})
        self.T.set_files(self.extra())

    def refresh_files(self):
        """The list of telemetry files and the line under it, after every step of the reading thread."""
        self.fill_shared()
        b, names = self.T.b, dict(self.car_items())
        self.files.clear()
        for m in b.found if b else ():
            it = QListWidgetItem('%s: %s' % (names.get(m.cid, 'car %s' % m.cid), teltrace.file_line(m)))
            it.setToolTip('%s\n%s' % (m.path, m.how))
            it.setData(Qt.UserRole, m.path)
            self.files.addItem(it)
        mine = {os.path.normcase(os.path.abspath(p)) for p in self.extra()}
        for m in b.refused if b else ():
            if os.path.normcase(os.path.abspath(m.path)) in mine:      # one you picked: it says why it is not used
                it = QListWidgetItem('not used: %s. %s' % (os.path.basename(m.path), m.error or m.how))
                it.setToolTip('%s\n%s' % (m.path, m.error or m.how))
                it.setData(Qt.UserRole, m.path)
                it.setForeground(QColor('#f6c343'))
                self.files.addItem(it)
        self.files_lbl.setText(self.T.note or ('Open a replay first.' if not self.race else '' if not b or b.found else
                               'None found. Speed, pedals, steering, gear and engine speed come from the replay, for every car.'))
        if self.busy():                            # never under somebody's hands: refresh() does it once they are done
            self.form_due = True
        else:
            self.form()

    def busy(self):
        """Is somebody typing in the settings, or is a list or a colour window open."""
        x, w = QApplication.focusWidget(), self.props.widget()
        return bool(QApplication.activePopupWidget() or QApplication.activeModalWidget() or w and x and w.isAncestorOf(x) and isinstance(x, (QLineEdit, QAbstractSpinBox)))

    # ------------------------------------------------------------- moment
    def tick(self, edit):
        """What the page shows now (server thread: reads only). The same moment as the overlay. edit: for the page in the tab, which
        shows the preview when it is not following; OBS gets rF2's moment, or the preview if that is allowed, else nothing (None)."""
        o = self.ov
        live = o.rf2_now() if o.following or not edit else None
        b = self.T.b
        if not b or b.race is not o.race:          # the overlay has the next race already: not its time with the readings of the one before
            return None
        if live:
            rate = rf2.status().get('rate') or 0.0     # measured, never twice the same: the page's clock wants the speed rF2 plays at
            # A rate that is a little different each time made the page's clock jump at every message (62 to 124 jumps of more than
            # 5 ms in 10 s; 1 with a rate of exactly 1). Allowing for it in the page alone was not enough.
            near = min((0.0, .125, 1.0, 4.0, -.125, -1.0, -4.0), key=lambda x: abs(x - rate))
            if abs(near - rate) <= .3 * abs(near) + .02:      # else a message came late: the speed is still the last one
                self.speed = near
            return self.T.tick(live[0], live[1], self.speed, self.playing_lap())      # only here: the preview is somewhere else
        if not edit and not o.obs_preview:
            return None
        return self.T.tick(o.preview_t(), o.focus if o.focus is not None else self.first, 1.0 if o.playing else 0.0)

    def scrubbed(self, v):
        """The slider, in quarters of a second: moves the one of the Overlay tab, never rF2."""
        self.keep_car()
        self.ov.follow(False)
        self.ov.scrub.setValue(v)

    def refresh(self):
        """Four times a second while the tab is in sight: the controls follow the moment, and the two lines about rF2 and OBS."""
        if not self.isVisible():
            return
        o = self.ov
        live = o.rf2_now() if o.following else None
        if self.race:
            for w, v in ((self.scrub, int(o.preview_t() * 4)), (self.run, bool(o.playing))):
                w.blockSignals(True)
                w.setValue(v) if w is self.scrub else w.setChecked(v)
                w.blockSignals(False)
            i = self.car_box.findData(self.cam())      # -1: rF2 shows a car that is not known
            if i != self.car_box.currentIndex() and not self.car_box.view().isVisible():
                self.car_box.setCurrentIndex(i)
            self.t_lbl.setText(o.t_lbl.text())
        if self.form_due and not self.busy():
            self.form()
        e = self.layout_d['elements'].get(self.sel)
        if e and self.lost_lbl is not None:
            says = self.lost(e)
            if says != self.lost_lbl.text():
                self.lost_lbl.setText(says)
                self.lost_lbl.setVisible(bool(says))
        self.live.setVisible(not o.following)
        self.shows.setText('<span style="color:%s">●</span> %s' % (('#2ed573', 'rF2, live') if live else ('#6b7280', 'rF2 is not playing this replay. Preview at' if o.following else 'Preview at')))
        if self.srv.page_on != 'telemetry' or self.srv.where != 'obs':
            return self.obs_lbl.setText('<span style="color:#6b7280">●</span> ' + ('Not shown now: "Overlay" below is on Race' if self.srv.page_on != 'telemetry' else 'Shown in the game, not in OBS' if self.srv.where == 'game' else 'Not shown: "Show in" below is on Off'))
        n = self.srv.tel.obs_pages                      # bad: the size of an OBS source that is not the one chosen in the Overlay tab
        bad = next((x for x in list(self.srv.tel.obs_sizes.values()) if x != (o.out_w, o.out_w * 9 // 16)), None)
        if n and (bad or not self.T.b):
            return self.obs_lbl.setText('<span style="color:#f6c343">●</span> %s' % (
                'The OBS source is %d x %d, not %s' % (*bad, o.size_text()) if bad else 'OBS shows nothing yet: %s' % (self.T.note or 'no replay is open')))
        self.obs_lbl.setText('<span style="color:%s">●</span> %s' % (('#6b7280', 'OBS page not open') if not n else ('#2ed573', 'OBS follows rF2') if o.rf2_now() else
                             ('#f6c343', 'OBS shows the preview, not rF2') if o.obs_preview else ('#f6c343', 'OBS shows nothing: rF2 is not playing this replay')))


def number(v):
    """What was typed in a box for a number (or is kept of it), or None: automatic."""
    try:
        x = float(v.replace(',', '.') if isinstance(v, str) else v)
        return x if abs(x) < 1e9 else None
    except (TypeError, ValueError):
        return None


def share_ref(out, ref, was, good):
    """The layout's own "Compare with", checked."""
    out['ref'] = ref if ref != 'shared' and good['ref'](ref) else 'best'
    if good['was'](was):
        out['was'] = was


def find_ref(out):
    """A layout from before 2026.12.31.5, in which every element had its own choice: the one that most of the shown ones have becomes that of
    the layout. An element that is switched off, or driving lines that still have the usual "best", go along with it: nobody chose that. One
    that is shown with another choice keeps it, so what it shows does not change."""
    els = [e for e in out['elements'].values() if e['type'] in PAIRS]
    for e in els:
        if e['opts']['ref'] == 'shared':             # the file did not say it: it was "best" then
            e['opts']['ref'] = 'best'
    usual = lambda e: e['opts']['ref'] == 'best' and (not e['on'] or e['type'] == 'lines')
    votes = [e['opts'] for e in els if e['on'] and not usual(e) and e['opts']['ref'] != 'none']
    best = max(votes, key=lambda o: sum(x['ref'] == o['ref'] for x in votes), default={})
    out['ref'] = copy.deepcopy(best.get('ref', 'best'))
    if 'was' in best:
        out['was'] = copy.deepcopy(best['was'])
    for e in els:
        if usual(e) or e['opts']['ref'] == out['ref']:
            e['opts']['ref'] = 'shared'
            e['opts'].pop('was', None)


def clean(d):
    """A layout file, checked: what is missing or cannot be gets its usual value, and what no version knows is left out."""
    if not isinstance(d, dict) or not isinstance(d.get('elements'), dict):
        raise ValueError('it is not a telemetry layout')
    # good: what an option may be; an option that is not in here, or not allowed, is dropped. `lock` in opts is the steering lock, the
    # one of the element itself is a tick and is checked by like() against the usual value
    real = lambda v: isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)
    car = lambda v: isinstance(v, int) and not isinstance(v, bool)
    colour = lambda v: isinstance(v, str) and re.fullmatch('#[0-9a-fA-F]{6}', v)
    like = lambda k, v, was: colour(v) if k in ('bg', 'fg', 'acc') else real(v) if real(was) else type(v) is type(was)
    good = dict(x=lambda v: v in ('dist', 'time'), dir=lambda v: v in ('up', 'right'), missing=lambda v: v in ('hide', 'say'), title=lambda v: isinstance(v, str),
                view=lambda v: v in ('corners', 'follow'), ahead=lambda v: real(v) and 40 <= v <= 600, by=lambda v: v in ('speed', 'pedals', 'one'),
                corners=lambda v: isinstance(v, bool), marks=lambda v: isinstance(v, bool), legend=lambda v: isinstance(v, bool), lock=lambda v: real(v) and 0 < v <= 3600, race=lambda v: isinstance(v, str),
                span=lambda v: v == 'lap' or real(v) and v > 0, min=lambda v: v is None or real(v), max=lambda v: v is None or real(v), car=lambda v: v == 'focus' or car(v),
                ref=lambda v: v in ('shared', 'none', 'best', 'last', 'battle', 'hot') if isinstance(v, str) else isinstance(v, dict) and car(v.get('car')) and v.get('lap') in ('same', 'best'))
    good['was'] = lambda v: v not in ('hot', 'shared') and good['ref'](v)
    out = dict(font=d.get('font') if d.get('font') in FONTS else FONTS[0], elements={})
    for id_, e in d['elements'].items():
        if isinstance(e, dict) and isinstance(e.get('type'), str) and e['type'] in [k for k, _, _ in KINDS]:
            base, o = fresh(e['type']), e.get('opts') if isinstance(e.get('opts'), dict) else {}
            opts = dict(base['opts'], **{k: v for k, v in o.items() if k in good and good[k](v)})
            if e['type'] in MOST and 'ch' in o:
                opts['ch'] = [n for n in (o['ch'] if isinstance(o['ch'], list) else [o['ch']]) if isinstance(n, str) and n in teltrace.CHANNELS][:MOST[e['type']]]
            elif e['type'] == 'tyres' and isinstance(o.get('ch'), str) and o['ch'] in FAMILIES:
                opts['ch'] = o['ch']
            if e['type'] == 'lines' and 'by' not in o and o.get('tint') is False:      # before 2026.12.31.5: a tick "Colour by the pedals"
                opts['by'] = 'one'
            out['elements'][str(id_)] = dict(base, **{k: v for k, v in e.items() if k in base and k not in ('opts', 'type') and like(k, v, base[k])}, opts=opts)
    share_ref(out, d.get('ref'), d.get('was'), good) if 'ref' in d else find_ref(out)
    return out
