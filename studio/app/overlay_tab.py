"""The Overlay tab: place and size everything the OBS overlay shows.

Studio holds the layout (one JSON file per layout in overlays\\) and pushes it
to the page in ../overlay, which is shown here with handles and is the same
page OBS loads. Every change is saved at once; Undo takes it back."""
import copy
import json
import os
import re
import time

from PySide6.QtCore import Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QColor
from PySide6.QtWebEngineCore import QWebEngineSettings
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QCheckBox, QColorDialog, QComboBox, QDialog,
                               QDialogButtonBox, QFileDialog, QGridLayout, QHBoxLayout, QInputDialog,
                               QLabel, QLineEdit, QListWidget, QListWidgetItem, QMessageBox, QPushButton, QScrollArea,
                               QSlider, QSpinBox, QSplitter, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

import overlaydata
import overlayserver
import rf2

# id, column name, width, alignment, on at first
COLS = [('pos', 'Position', 44, 'c', True), ('bar', 'Colour bar', 14, 'c', True), ('num', 'Car number', 66, 'c', False),
        ('drv', 'Driver', 150, 'l', True), ('cls', 'Class', 120, 'l', False), ('gap', 'Gap to leader', 100, 'r', True),
        ('int', 'Gap to car ahead', 100, 'r', False), ('last', 'Last lap', 100, 'r', False),
        ('best', 'Best lap', 100, 'r', False), ('lap', 'Lap', 50, 'c', False), ('gain', 'Places gained', 60, 'c', True),
        ('stops', 'Pit stops', 60, 'c', False), ('pit', 'In pit', 56, 'c', True), ('wheel', 'Front wheel lost', 70, 'c', False),
        ('stint', 'Laps since stop', 60, 'c', False),
        ('dmg', 'Damage (from a recording)', 50, 'c', False),
        ('dmgp', 'Car intact % (as TinyPedal)', 70, 'r', False)]
EVENTS = [('contact', 'Contact', True), ('wall', 'Wall', True), ('off track', 'Off track', True), ('wheel off', 'Wheel lost', True),
          ('pit stop', 'Pit stop', True), ('fastest lap', 'Fastest lap', True), ('pass', 'Passes', False)]
COLNAME = {c[0]: c[1] for c in COLS}
FONTS = ['Bahnschrift', 'Segoe UI', 'Arial', 'Arial Narrow', 'Impact', 'Consolas', 'Trebuchet MS', 'Verdana']


def _el(type_, name, x, y, w, h, fs, z, **opts):
    return dict(type=type_, name=name, on=True, x=x, y=y, w=w, h=h, fs=fs, z=z, op=100, bg='#14171d', bga=88,
                fg='#f1f3f6', acc='#6fd3e8', rad=8, when='always', lock=False, opts=opts)


def default_layout():
    cols = [dict(id=i, w=w, al=a, on=on) for i, _, w, a, on in COLS]
    tw = sum(c['w'] for c in cols if c['on'])
    e = dict(title=_el('title', 'Title', 50, 50, 330, 58, 32, 6, text='REPLAY'),
             lap=_el('lap', 'Lap counter', 50, 112, 150, 48, 25, 5, total=0),
             clock=_el('clock', 'Race clock', 204, 112, 176, 48, 25, 4, dec=0),
             track=_el('track', 'Track', 50, 176, tw, 48, 21, 3, text='', len=True, sectors=False),
             tower=_el('tower', 'Timing tower', 50, 240, tw, 34 * 18, 20, 2, cols=cols, rows=17, head=True,
                       names='ini', mark=True, watched=True, gone=True),
             map=_el('map', 'Track map', 1540, 40, 340, 420, 18, 1, line=7, dot=11, label='pos', sect=True))
    kinds = {k: on for k, _, on in EVENTS}
    e.update(card=_el('card', 'Car on camera', 600, 790, 720, 132, 22, 7, speed=True, gear=True, pedals=True, dmg=True, dmgp=True),
             timeline=_el('timeline', 'Event timeline', 50, 938, 1820, 116, 17, 8, laps=5, labels=True, future=False, focus=False, kinds=dict(kinds)),
             flag=_el('flag', 'Yellow flag', 760, 50, 400, 54, 28, 9, text='YELLOW FLAG', sector=True),
             log=_el('log', 'Event log', 1440, 560, 430, 210, 18, 10, rows=6, focus=False, kinds=dict(kinds, **{'pass': True})))
    e['flag'].update(bg='#f6c343', fg='#111111', bga=100)
    e['log']['on'] = False
    e['map'].update(bga=0, acc='#b9c0cc')
    return dict(font='Bahnschrift', elements=e)


def _merge(base, got):
    """A saved layout, with anything a newer version added filled in."""
    for k, v in base.items():
        if isinstance(v, dict) and isinstance(got.get(k), dict):
            _merge(v, got[k])
        elif k not in got:
            got[k] = copy.deepcopy(v)
    return got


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
        v.addWidget(QLabel('Numbers come from the recorder plugin\'s file of the same race, when there is one. Type here to change or add one.'))
        ids = [c for c, r in race['roster'].items() if not r.get('safetyCar')]
        self.t = QTableWidget(len(ids), 5)
        self.t.setHorizontalHeaderLabels(['Driver', 'Car file', 'Number', '3 letters', 'Colour'])
        self.t.verticalHeader().hide()
        self.rows = []
        for i, c in enumerate(sorted(ids, key=lambda c: race['roster'][c].get('driver', ''))):
            r = race['roster'][c]
            veh, drv = '%s|%s' % (race['mod'], r.get('vehicle', '')), r.get('driver', '')
            a, b = book['veh'].get(veh, {}), book['drv'].get(drv, {})
            for j, txt in enumerate((drv, r.get('vehicle', ''), a.get('num', ''), b.get('tla', ''))):
                it = QTableWidgetItem(txt)
                if j < 2:
                    it.setFlags(Qt.ItemIsEnabled)
                if j == 2 and not txt:
                    it.setToolTip('empty = from the recorder: %s' % (data.rec.get(c, {}).get('num') or 'none'))
                    it.setText(data.rec.get(c, {}).get('num') or '')
                self.t.setItem(i, j, it)
            btn = QPushButton()
            btn.setProperty('col', a.get('col', ''))
            btn.clicked.connect(lambda _=False, b=btn: self.colour(b))
            self.show_colour(btn)
            self.t.setCellWidget(i, 4, btn)
            self.rows.append((veh, drv))
        for j, w in enumerate((240, 210, 80, 80, 120)):
            self.t.setColumnWidth(j, w)
        v.addWidget(self.t)
        self.was = [self.row_now(i) for i in range(len(self.rows))]
        bb = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        v.addWidget(bb)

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
        for i, (veh, drv) in enumerate(self.rows):
            now = self.row_now(i)
            for k, v, w in zip(('num', 'tla', 'col'), now, self.was[i]):
                if v != w:
                    book['drv' if k == 'tla' else 'veh'].setdefault(drv if k == 'tla' else veh, {})[k] = v

    def row_now(self, i):
        return (self.t.item(i, 2).text().strip().lstrip('#'), self.t.item(i, 3).text().strip()[:4],
                self.t.cellWidget(i, 4).property('col') or '')


class OverlayTab(QWidget):
    edited = Signal(object)                # from the page, on a server thread

    def __init__(self, data_dir, load_settings, save_settings, say):
        super().__init__()
        self.dir = os.path.join(data_dir, 'overlays')
        self.book_file = os.path.join(data_dir, 'overlay_cars.json')
        self.load_settings, self.save_settings, self.say = load_settings, save_settings, say
        self.race = self.data = self.name = None
        self.t, self.focus, self.playing = 0.0, None, None
        self.following, self.obs_preview = True, False     # plain copies: the server threads read these
        self.undo_stack, self.undo_key, self.undo_t = [], None, 0
        self.sel, self.filling = 'tower', False
        self.names, self.ev_list = {}, []
        self.saver = QTimer(self)
        self.saver.setSingleShot(True)
        self.saver.setInterval(400)
        self.saver.timeout.connect(self.write)
        try:
            self.srv = overlayserver.OverlayServer()
        except OSError as e:
            self.srv = None
            v = QVBoxLayout(self)
            v.addWidget(QLabel('The overlay needs port %d and it is in use (%s).\nIs another SKR Studio open? '
                               'Close it and start this one again.' % (overlayserver.PORT, e)))
            return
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

    # ------------------------------------------------------------ window
    def build(self):
        v = QVBoxLayout(self)
        top = QHBoxLayout()
        top.addWidget(QLabel('Layout'))
        self.pick = QComboBox()
        self.pick.setMinimumWidth(180)
        self.pick.activated.connect(lambda i: self.open_layout(self.pick.itemText(i)))
        top.addWidget(self.pick)
        for label, tip, fn in (('Save as…', 'A copy under a new name, for example one per league', self.save_as),
                               ('Delete', 'Delete this layout', self.delete_layout),
                               ('Undo', 'Take back the last change (Ctrl+Z on the canvas)', self.undo),
                               ('Cars…', 'Car numbers, three-letter names and colours', self.cars)):
            b = QPushButton(label)
            b.setToolTip(tip)
            b.clicked.connect(lambda _=False, fn=fn: fn())
            top.addWidget(b)
        top.addStretch(1)
        self.obs_lbl = QLabel('')
        top.addWidget(self.obs_lbl)
        b = QPushButton('Copy OBS address')
        b.setToolTip('OBS: add a Browser source with this address, width 1920, height 1080')
        b.clicked.connect(self.copy_url)
        top.addWidget(b)
        v.addLayout(top)

        sp = QSplitter(Qt.Horizontal)
        left = QWidget()
        lv = QVBoxLayout(left)
        lv.setContentsMargins(0, 0, 0, 0)
        lv.addWidget(QLabel('<b>Elements</b><br>tick = shown, top = in front'))
        self.list = QListWidget()
        self.list.setDragDropMode(QAbstractItemView.InternalMove)
        self.list.currentItemChanged.connect(lambda it, _: it and not self.filling and self.select(it.data(Qt.UserRole)))
        self.list.itemChanged.connect(self.ticked)
        self.list.model().rowsMoved.connect(lambda *_: QTimer.singleShot(0, self.layered))
        lv.addWidget(self.list, 1)
        row = QHBoxLayout()
        a = QPushButton('+ Text')
        a.setToolTip('Add a line of your own text')
        a.clicked.connect(self.add_text)
        self.rm = QPushButton('Remove')
        self.rm.clicked.connect(self.remove_text)
        row.addWidget(a)
        row.addWidget(self.rm)
        lv.addLayout(row)
        row = QHBoxLayout()
        row.addWidget(QLabel('Font'))
        self.font_box = QComboBox()
        self.font_box.addItems(FONTS)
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

        self.view = QWebEngineView()
        self.view.setMinimumSize(480, 270)
        self.view.setContextMenuPolicy(Qt.NoContextMenu)
        self.view.page().setBackgroundColor(QColor('#22262d'))
        self.view.settings().setAttribute(QWebEngineSettings.WebAttribute.ShowScrollBars, False)
        sp.addWidget(self.view)

        self.props = QScrollArea()
        self.props.setWidgetResizable(True)
        self.props.setMinimumWidth(400)
        self.props.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        sp.addWidget(self.props)
        sp.setStretchFactor(1, 1)
        sp.setSizes([200, 900, 400])
        v.addWidget(sp, 1)

        bot = QHBoxLayout()
        bot.addWidget(QLabel('Preview at'))
        self.ev_box = QComboBox()
        self.ev_box.setFixedWidth(340)
        self.ev_box.setToolTip('Jump the preview to an event of the open race')
        self.ev_box.activated.connect(self.to_event)
        bot.addWidget(self.ev_box)
        self.run = QPushButton('▶')
        self.run.setCheckable(True)
        self.run.setToolTip('Run the preview clock (does not touch rF2)')
        self.run.toggled.connect(self.run_preview)
        bot.addWidget(self.run)
        self.scrub = QSlider(Qt.Horizontal)
        self.scrub.valueChanged.connect(self.scrubbed)
        bot.addWidget(self.scrub, 1)
        self.t_lbl = QLabel('0:00')
        self.t_lbl.setMinimumWidth(64)
        bot.addWidget(self.t_lbl)
        f = self.follow_box = QCheckBox('Follow rF2')
        f.setChecked(True)
        f.setToolTip("While rF2 plays this replay, the editor shows the same moment, as OBS does.\nMoving the slider, ▶ or picking an event unticks it.")
        # the user's own move, not one made by the program
        for sig in (self.scrub.actionTriggered, self.ev_box.activated, self.run.clicked):
            sig.connect(lambda *_: f.setChecked(False))
        f.toggled.connect(lambda on: setattr(self, 'following', on))
        bot.addWidget(f)
        p = QCheckBox('Send preview to OBS')
        p.setToolTip('For placing the source in OBS without rF2. As soon as rF2 plays this replay, OBS follows rF2 anyway.')
        p.toggled.connect(lambda on: setattr(self, 'obs_preview', on))
        bot.addWidget(p)
        v.addLayout(bot)
        self.clockwork = QTimer(self)
        self.clockwork.timeout.connect(self.refresh)
        self.clockwork.start(250)

    # ----------------------------------------------------------- layouts
    def layouts(self):
        try:
            return sorted(f[:-5] for f in os.listdir(self.dir) if f.endswith('.json'))
        except OSError:
            return []

    def path(self, name):
        return os.path.join(self.dir, name + '.json')

    def open_layout(self, name):
        self.write()
        d = default_layout()
        try:
            with open(self.path(name), encoding='utf-8') as f:
                d = _merge(d, json.load(f))
            cols = d['elements']['tower']['opts']['cols']          # columns a newer version added
            cols += [dict(id=i, w=w, al=a, on=False) for i, _, w, a, _ in COLS if i not in [c['id'] for c in cols]]
            cols[:] = [c for c in cols if c['id'] in COLNAME]
        except FileNotFoundError:
            pass
        except (OSError, ValueError) as e:
            # never write over a file that could not be read
            QMessageBox.warning(self, 'Overlay', 'The layout "%s" could not be read (%s). It is left as it is on disk.' % (name, e))
            if self.name:
                return self.fill_pick()
            name = next('My overlay %d' % i for i in range(2, 99) if not os.path.exists(self.path('My overlay %d' % i)))
        self.name, self.layout_d = name, d
        self.undo_stack, self.undo_key = [], None
        if self.sel not in d['elements']:
            self.sel = 'tower'
        self.save_settings(overlay_layout=name)
        self.write()
        self.fill_pick()
        self.fill_list()
        self.form()
        self.push()

    def fill_pick(self):
        self.pick.clear()
        self.pick.addItems(self.layouts())
        self.pick.setCurrentText(self.name)

    def write(self):
        self.saver.stop()
        if not self.name:
            return
        tmp = self.path(self.name) + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(self.layout_d, f, ensure_ascii=False, indent=1)
        os.replace(tmp, self.path(self.name))

    def save_as(self):
        name, ok = QInputDialog.getText(self, 'Save layout as', 'Name')
        name = re.sub(r'[<>:"/\\|?*]', '', name).strip(' .')
        if not ok or not name:
            return
        if name in self.layouts() and QMessageBox.question(self, 'Overlay', 'Replace the layout "%s"?' % name) != QMessageBox.Yes:
            return
        self.write()
        self.name = name
        self.write()
        self.save_settings(overlay_layout=name)
        self.fill_pick()
        self.say('overlay: layout saved as %s' % name)

    def delete_layout(self):
        if QMessageBox.question(self, 'Overlay', 'Delete the layout "%s"? This cannot be undone.' % self.name) != QMessageBox.Yes:
            return
        self.saver.stop()
        os.remove(self.path(self.name))
        self.name = None
        self.open_layout((self.layouts() or ['My overlay'])[0])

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

    def push(self):
        if not self.srv:
            return
        st = self.load_settings()
        cars = {}
        if self.race:
            book = self.book()
            for c, r in self.race['roster'].items():
                cars[c] = dict(book['veh'].get('%s|%s' % (self.race['mod'], r.get('vehicle', '')), {}),
                               **book['drv'].get(r.get('driver', ''), {}))
        pic = st.get('overlay_picture')
        back = {'Grey': '#80868f', 'Green': '#2f6b3a',
                'Picture…': "url('/backdrop?edit=%s&%d') center/cover" % (self.srv.token, hash(pic) & 0xffff)}
        self.srv.backdrop = pic
        self.srv.set_layout(copy.deepcopy(dict(
            self.layout_d, sel=self.sel, cars=cars,
            map_view=(st.get('map_view') or {}).get(self.race['track'] if self.race else '', {}),
            back_css=back.get(st.get('overlay_back'), '#22262d'))))

    def page_edit(self, m):
        """From the canvas: a new box, a selection, or Ctrl+Z."""
        if m.get('undo'):
            return self.undo()
        if 'select' in m:
            if m['select'] in self.layout_d['elements']:
                self.select(m['select'])
            return
        e = self.layout_d['elements'].get(m.get('id'))
        box = m.get('box') or {}
        if not e or not all(isinstance(box.get(k), (int, float)) for k in 'xywh'):
            return
        self.change('box' + m['id'], lambda: self.set_box(e, **{k: box[k] for k in 'xywh'}), form=True)

    def set_box(self, e, **kw):
        was = e['w']
        e.update({k: int(round(v)) for k, v in kw.items()})
        e['w'], e['h'] = max(20, min(1920, e['w'])), max(14, min(1080, e['h']))
        if e['type'] == 'tower' and e['w'] != was:      # the columns share the new width
            on = [c for c in e['opts']['cols'] if c['on']]
            k = e['w'] / max(1, sum(c['w'] for c in on))
            for c in on:
                c['w'] = round(c['w'] * k, 1)

    # ------------------------------------------------------ element list
    def fill_list(self):
        self.filling = True
        self.list.clear()
        for id_, e in sorted(self.layout_d['elements'].items(), key=lambda x: -x[1]['z']):
            it = QListWidgetItem(e['name'])
            it.setData(Qt.UserRole, id_)
            it.setFlags((it.flags() | Qt.ItemIsUserCheckable) & ~Qt.ItemIsDropEnabled)
            it.setCheckState(Qt.Checked if e['on'] else Qt.Unchecked)
            self.list.addItem(it)
            if id_ == self.sel:
                self.list.setCurrentItem(it)
        self.font_box.setCurrentText(self.layout_d['font'])
        self.back.setCurrentText(self.load_settings().get('overlay_back') or 'Dark')
        self.filling = False

    def ticked(self, it):
        if self.filling:
            return
        id_ = it.data(Qt.UserRole)
        on = it.checkState() == Qt.Checked
        if self.layout_d['elements'][id_]['on'] != on:
            self.change('on' + id_, lambda: self.layout_d['elements'][id_].update(on=on))

    def layered(self):
        ids = [self.list.item(i).data(Qt.UserRole) for i in range(self.list.count())]

        def go():
            for i, id_ in enumerate(ids):
                self.layout_d['elements'][id_]['z'] = len(ids) - i
        self.change('layers', go)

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
        self.change('add%d' % n, go)
        self.fill_list()
        self.form()

    def remove_text(self):
        gone = self.sel
        if self.layout_d['elements'][gone]['type'] != 'text':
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
        self.rm.setEnabled(ty == 'text')
        bar = self.props.verticalScrollBar().value()
        w = QWidget()
        g = QGridLayout(w)
        g.setColumnStretch(1, 1)
        self.r = 0

        def line(label, *ws):
            g.addWidget(QLabel(label), self.r, 0)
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
            s = QSpinBox()
            s.setRange(lo, hi)
            s.setValue(int(round(d[k])))
            s.setSuffix(suffix)
            s.setKeyboardTracking(False)
            s.valueChanged.connect(lambda v: self.change(id_ + k, (lambda: fn(v)) if fn else (lambda: d.update({k: v}))))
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
            c.activated.connect(lambda i: self.change(id_ + k, lambda: d.update({k: c.itemData(i)})))
            return c

        def text(d, k, hint=''):
            t = QLineEdit(d[k])
            t.setPlaceholderText(hint)
            t.textEdited.connect(lambda v: self.change(id_ + k, lambda: d.update({k: v})))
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

        box = lambda k: (lambda v: self.set_box(e, **{k: v}))
        head(e['name'])
        line('Position', num(e, 'x', 0, 1920, ' x', box('x')), num(e, 'y', 0, 1080, ' y', box('y')))
        line('Size', num(e, 'w', 20, 1920, ' w', box('w')), num(e, 'h', 14, 1080, ' h', box('h')))
        line('Text size', num(e, 'fs', 6, 200, ' px'))
        line('Show', combo(e, 'when', (('always', 'Always'), ('before', 'Only before the green light'),
                                       ('race', 'Only after the green light'))))
        line('', tick(e, 'lock', 'Locked (cannot be dragged)'))
        head('Content')
        if ty in ('title', 'text'):
            line('Text', text(o, 'text'))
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
            line('', tick(o, 'dmg', 'Damage'))
            line('', tick(o, 'dmgp', 'Damage: % intact, as TinyPedal'))
            line('', note('Damage comes from the recorder\'s file of the same race: grey = none, yellow = level 1, red = level 2. No recording, no icon.'))
        elif ty == 'flag':
            line('Text', text(o, 'text'))
            line('', tick(o, 'sector', 'Sector number'))
            line('', note('Only shows while there is a yellow. Here it is dimmed so you can place it.'))
        elif ty in ('timeline', 'log'):
            if ty == 'log':
                line('Lines', num(o, 'rows', 1, 30))
            else:
                line('Laps shown', num(o, 'laps', 1, 60))
                line('', tick(o, 'labels', 'Labels'))
                line('', tick(o, 'future', 'Show what is still to come'))
            line('', tick(o, 'focus', 'Only the car on camera'))
            line('', note('Events you marked wrong never show. Off track, and other kinds still unconfirmed, show only once you marked them right on the Events tab.'))
            for k, name, _ in EVENTS:
                line('', tick(o['kinds'], k, name))
        elif ty == 'map':
            line('Track line', num(o, 'line', 1, 40, ' px'))
            line('Car dots', num(o, 'dot', 2, 60, ' px'))
            line('In the dot', combo(o, 'label', (('pos', 'Position'), ('num', 'Car number'), ('tla', 'Three letters'), ('', 'Nothing'))))
            line('', tick(o, 'sect', 'Sector marks'))
            line('', note('Turn or mirror it on the Corners tab.'))
        elif ty == 'tower':
            line('Cars shown', num(o, 'rows', 1, 60, '', lambda v: self.set_rows(e, rows=v)))
            line('Row height', num(dict(rh=e['h'] / (o['rows'] + bool(o['head']))), 'rh', 10, 200, ' px',
                                   lambda v: self.set_rows(e, rh=v)))
            line('Names', combo(o, 'names', (('ini', 'Initial and surname'), ('sur', 'Surname'), ('tla', 'Three letters'), ('full', 'Full name'))))
            line('', tick(o, 'head', 'Column titles', lambda v: self.set_rows(e, head=v), True))
            line('', tick(o, 'mark', 'Highlight the car on camera'))
            line('', tick(o, 'watched', 'Always show the car on camera'))
            line('', tick(o, 'gone', 'Keep cars that left (dimmed, at the bottom)'))
            head('Columns (top = left)')
            for i, c in enumerate(o['cols']):
                self.column_row(g, e, i, c)
        head('Look')
        line('Background', colour('bg'), num(e, 'bga', 0, 100, ' %'))
        line('Text', colour('fg'))
        if ty in ('title', 'map', 'card'):
            line('Track colour' if ty == 'map' else 'Number colour' if ty == 'card' else 'Title colour', colour('acc'))
        line('Visibility', num(e, 'op', 5, 100, ' %'))
        line('Round corners', num(e, 'rad', 0, 100, ' px'))
        g.setRowStretch(self.r, 1)
        self.props.setWidget(w)
        QTimer.singleShot(0, lambda: self.props.verticalScrollBar().setValue(bar))

    def column_row(self, g, e, i, c):
        """One tower column: shown, width, alignment, move."""
        cols = e['opts']['cols']
        cid = c['id']
        t = QCheckBox(COLNAME.get(cid, cid))
        t.setChecked(c['on'])

        def fit():
            e['w'] = max(20, round(sum(x['w'] for x in cols if x['on'])))

        def toggled(v):
            if not v and sum(x['on'] for x in cols) == 1:
                return QTimer.singleShot(0, self.form)          # the last one stays
            self.change('col' + cid, lambda: (c.update(on=v), fit()), True)
        t.toggled.connect(toggled)
        w = QSpinBox()
        w.setRange(8, 800)
        w.setValue(round(c['w']))
        w.setSuffix(' px')
        w.setKeyboardTracking(False)
        w.setEnabled(c['on'])
        w.valueChanged.connect(lambda v: self.change('cw' + cid, lambda: (c.update(w=v), fit())))
        h = QHBoxLayout()
        h.setSpacing(3)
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
            h.itemAt(k).widget().setStyleSheet('padding:3px')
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
        e['h'] = max(14, min(1080, round(rh * (o['rows'] + bool(o['head'])))))

    # -------------------------------------------------------------- race
    def book(self):
        try:
            with open(self.book_file, encoding='utf-8') as f:
                return dict(dict(veh={}, drv={}), **json.load(f))
        except (OSError, ValueError):
            return dict(veh={}, drv={})

    def cars(self):
        if not self.race:
            return QMessageBox.information(self, 'Cars', 'Open a replay first.')
        book = self.book()
        d = CarsDialog(self, self.race, book, self.data)
        if d.exec() == QDialog.Accepted:
            d.into(book)
            with open(self.book_file, 'w', encoding='utf-8') as f:
                json.dump(book, f, ensure_ascii=False, indent=1)
            self.push()

    def marked(self):
        """A verdict changed on the Events tab."""
        if self.srv and self.data:
            self.srv.set_static(self.data.static(self.events, self.verdict))

    def set_race(self, race, events, tmap, verdict=lambda e: None):
        if not self.srv:
            return
        self.race = race
        self.data = overlaydata.OverlayData(race, tmap)
        self.names = {r.get('driver'): c for c, r in race['roster'].items()}
        self.events, self.verdict = events, verdict
        self.marked()
        self.ev_box.clear()
        self.ev_list = [e for e in events if not e.get('copy')]
        for e in self.ev_list:
            self.ev_box.addItem('%s  %s' % (e['clock'], e['text']))
        self.scrub.setRange(0, int(race['length'] * 4))
        if self.ev_list:
            i = next((n for n, e in enumerate(self.ev_list) if e['kind'] == 'pass'), 0)
            self.ev_box.setCurrentIndex(i)
            self.to_event(i)
        self.push()
        self.form()

    def to_event(self, i):
        e = self.ev_list[i]
        self.focus = e['car']
        self.scrub.setValue(int(e['t'] * 4))

    def scrubbed(self, v):
        self.t = v / 4.0
        if self.playing:
            self.playing = (time.monotonic(), self.t)
        self.show_t()

    def run_preview(self, on):
        self.playing = (time.monotonic(), self.t) if on else None
        self.run.setText('❚❚' if on else '▶')

    def preview_t(self):
        p = self.playing
        return p[1] + time.monotonic() - p[0] if p else self.t

    def show_t(self):
        s = self.preview_t() - (self.data.green if self.data else 0)
        self.t_lbl.setText('%s%d:%02d' % ('-' if s < 0 else '', abs(s) // 60, abs(s) % 60))

    def refresh(self):
        if self.playing:
            t = self.preview_t()
            if self.race and t >= self.race['length']:
                self.run.setChecked(False)
            self.scrub.blockSignals(True)
            self.scrub.setValue(int(t * 4))
            self.scrub.blockSignals(False)
            self.t = t
            self.show_t()
        live = self.rf2_now()
        if live and self.following and not self.playing:        # the slider goes along
            self.t = live[0]
            self.scrub.blockSignals(True)
            self.scrub.setValue(int(self.t * 4))
            self.scrub.blockSignals(False)
            self.show_t()
        self.obs_lbl.setText('<span style="color:%s">●</span> %s' % (
            ('#6b7280', 'OBS page not open') if not self.srv.obs_pages else
            ('#2ed573', 'OBS follows rF2') if live else
            ('#f6c343', 'OBS shows the preview, not rF2') if self.obs_preview else
            ('#f6c343', 'OBS shows nothing: rF2 is not playing this replay')))

    def rf2_now(self):
        """(time, car) while rF2 plays the replay that is open here, else None."""
        s = rf2.status()
        if not (self.race and s.get('live') and s.get('length') and s.get('pos') is not None
                and abs(s['length'] - self.race['length']) < 1.0):
            return None
        return s['pos'], self.names.get(s.get('driver'))

    def copy_url(self):
        QApplication.clipboard().setText(self.srv.url)
        self.say('overlay address copied: %s  (OBS: Browser source, 1920 x 1080)' % self.srv.url)
        QMessageBox.information(self, 'OBS', 'Copied: %s\n\nIn OBS add a Browser source, paste the address, and set width 1920 and '
                                'height 1080. The background is see-through.\n\nIt shows while rF2 has this replay open. To place it '
                                'without rF2, tick "Send preview to OBS".' % self.srv.url)

    def tick(self, edit):
        """What a page shows now (server thread: reads only). None = nothing,
        so a replay other than the one open here never gets wrong values.
        OBS: rF2 whenever it plays this replay, else the preview if asked for."""
        d = self.data
        if not d:
            return None
        live = self.rf2_now() if self.following or not edit else None
        if live:
            return d.at(*live)
        return d.at(self.preview_t(), self.focus) if edit or self.obs_preview else None
