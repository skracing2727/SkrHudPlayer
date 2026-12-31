"""The Filming style tab: the rules file in use, to read, edit, copy to an AI
and paste its answer back. The rules themselves: core/filming.py.

The style in use, its text and its values belong to the main window (style_name, style_text, film;
main.py _open_styles, _read_style, _change_style). This tab shows the text and saves it; the
main window sees that the file changed and reads it, also when another program changed it.
So the box here can have three states: as in the file, changed and not saved, or with a mistake.
With a mistake the last good rules stay in use. A style is data: nothing in it runs."""
import os

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QColor, QDesktopServices, QSyntaxHighlighter, QTextCharFormat
from PySide6.QtWidgets import (QApplication, QComboBox, QFileDialog, QHBoxLayout, QInputDialog, QLabel, QLineEdit, QMessageBox,
                               QPlainTextEdit, QPushButton, QVBoxLayout, QWidget)

import filming


class Colors(QSyntaxHighlighter):
    """[section] yellow, the setting's name blue, notes grey."""
    def highlightBlock(self, t):
        def paint(a, n, color):
            f = QTextCharFormat()
            f.setForeground(QColor(color))
            self.setFormat(a, n, f)
        cut = min([i for i in (t.find('#'), t.find(';')) if i >= 0] or [len(t)])
        if t.strip().startswith('['):
            paint(0, cut, '#f6c343')
        elif '=' in t[:cut]:
            i = t.index('=')
            paint(0, i + 1, '#9ecbff')
        paint(cut, len(t) - cut, '#7d8794')


class FilmingTab(QWidget):
    def __init__(self, main):
        super().__init__()
        # saved: the text of the file as it was last shown here; the box differs from it = not saved
        self.main, self.saved = main, ''
        v = QVBoxLayout(self)
        row = QHBoxLayout()
        v.addLayout(row)
        row.addWidget(QLabel('<b>Filming style</b>'))
        self.box = QComboBox()
        self.box.setToolTip('The filming style in use. Every style is a text file that you can share.')
        self.box.setMinimumWidth(240)
        self.box.activated.connect(lambda *_: self.choose(self.box.currentText()))
        row.addWidget(self.box)

        def button(label, tip, do, lay=row):
            b = QPushButton(label)
            b.setToolTip(tip)
            b.clicked.connect(lambda *_: do())
            lay.addWidget(b)
            return b
        button('Load style…', 'A filming style from a text file, for example one that somebody sent you. It is kept here under the name of the file', self.load)
        button('New copy…', 'A new style that starts as a copy of this one', self.copy)
        self.del_btn = button('Delete', 'Delete this style', self.delete)
        button('Open folder', 'Every style is a text file here. Put a style from someone else in this folder to use it', self.folder)
        row.addStretch(1)
        self.save_btn = button('Save', 'Check the style and use it (Ctrl+S)', self.save)
        self.save_btn.setShortcut('Ctrl+S')
        self.undo_btn = button('Undo changes', 'Back to the saved style', self.undo)

        self.text = QPlainTextEdit()
        self.text.setToolTip('The settings of this style. Change a number and press Save.')
        self.text.setLineWrapMode(QPlainTextEdit.NoWrap)
        self.text.setStyleSheet('font-family: Consolas; font-size: 10pt;')
        self.colors = Colors(self.text.document())
        self.text.textChanged.connect(self.check)
        v.addWidget(self.text, 1)
        self.info = QLabel('')
        self.info.setTextFormat(Qt.PlainText)
        self.info.setWordWrap(True)
        self.info.setTextInteractionFlags(Qt.TextSelectableByMouse)
        v.addWidget(self.info)

        ai = QHBoxLayout()
        v.addLayout(ai)
        ai.addWidget(QLabel('<b>Change it with an AI</b>'))
        self.wish = QLineEdit()
        self.wish.setToolTip('Say how the filming should change. It goes to the AI with this style.')
        self.wish.setPlaceholderText('What should change? For example: show more battles from the car behind, and make pit stops shorter')
        ai.addWidget(self.wish, 1)
        button('Copy for AI', 'Copies this style with an explanation of every setting and what you want changed.\nPaste it into any AI chat', self.copy_ai, ai)
        button('Paste answer', 'Puts the style from the AI\'s answer (copied) in the box above.\nNothing is used until you press Save', self.paste_ai, ai)

    # ------------------------------------------------------------ the style in use
    def dirty(self):
        return self.text.toPlainText() != self.saved

    def set_text(self, t):
        """This text in the box, where the user was looking."""
        if t != self.text.toPlainText():
            bar = self.text.verticalScrollBar()
            at = bar.value()
            c = self.text.textCursor()         # as an edit, so that Ctrl+Z brings the old text back
            c.select(c.SelectionType.Document)
            c.insertText(t)
            c.movePosition(c.MoveOperation.Start)
            self.text.setTextCursor(c)
            bar.setValue(at)
        self.check()

    def refresh(self):
        """The style or its file changed outside this box. Text you did not
        save yet stays."""
        m, keep = self.main, self.dirty() and self.shown == m.style_name
        self.box.clear()
        self.box.addItems(m.styles.names())
        self.box.setCurrentText(m.style_name)
        self.shown, self.saved = m.style_name, getattr(m, 'style_text', '')
        std = m.style_name == filming.STANDARD
        self.del_btn.setEnabled(not std)
        if keep:
            self.check()
        else:
            self.set_text(self.saved)
    # the name of the style whose text is in the box: refresh() needs it to know whether unsaved text belongs to
    # the style that is in use now
    shown = None

    def typed(self, new):
        """A control in Auto highlights was moved: also in text not saved yet."""
        if self.dirty() and not filming.read(self.text.toPlainText())[1]:
            self.set_text(filming.put(self.text.toPlainText(), new))

    def check(self):
        """Reads the text in the box and says what is wrong, or what would change. Runs at every key; it only reads,
        nothing is used before Save."""
        v, bad, notes = filming.read(self.text.toPlainText())
        d = self.dirty()
        self.save_btn.setEnabled(d and not bad)
        self.undo_btn.setEnabled(d)
        if bad:
            n = len(bad)
            t = '⚠ %d mistake%s, so this cannot be used. Until it is right, the last good rules stay in use.\n' % (n, '' if n == 1 else 's') + '\n'.join(bad[:6])
        elif d:
            ch = filming.changes(self.main.film, v)
            t = 'Not saved yet. ' + ('%d setting%s will change:\n' % (len(ch), '' if len(ch) == 1 else 's') + '\n'.join(ch[:12]) + ('\n…' if len(ch) > 12 else '')
                                     if ch else 'No setting changes, only the notes.')
        elif self.main.style_bad:                # the file cannot be read: the box is empty then
            t = '⚠ %s\nThe last good rules stay in use.' % self.main.style_bad[0]
        elif self.main.style_name == filming.STANDARD:
            t = 'In use. Standard itself stays as it is: when you save a change, it becomes a style of your own.'
        else:
            t = 'In use. The sliders in Auto highlights change this same file.'
        if notes:
            t += '\n' + '\n'.join(notes[:6])
        self.info.setText(t)
        self.info.setStyleSheet('color: %s; padding: 4px' % ('#ff8f8f' if bad else '#f6c343' if d or notes else '#9aa3b2'))

    def may_drop(self):
        return not self.dirty() or QMessageBox.question(
            self, 'Filming style', 'The changes to "%s" are not saved. Drop them?' % self.shown) == QMessageBox.Yes

    def use(self, name):
        """This style in use. The text in the box is no longer kept: the callers have asked or saved."""
        self.saved = self.text.toPlainText()      # dropped or saved: nothing to keep
        self.main.pick_style(name)
        self.refresh()

    # ------------------------------------------------------------------- buttons
    def choose(self, name):
        if name == self.main.style_name:
            return
        if self.may_drop():
            self.use(name)
        else:
            self.box.setCurrentText(self.main.style_name)

    def ask_name(self, start):
        name, ok = QInputDialog.getText(self, 'Filming style', 'Name of the new style:', text=start)
        name = filming.good_name(name) if ok else ''
        return self.main.styles.free(name) if name else None

    def copy(self):
        t = self.text.toPlainText()
        if filming.read(t)[1]:
            return QMessageBox.warning(self, 'Filming style', 'Correct the mistakes first.')
        name = self.ask_name(self.main.styles.free('My style'))
        if name and self.write(name, t):
            self.use(name)

    def write(self, name, text):
        """False when the file cannot be written; the line under the box says why."""
        try:
            self.main.styles.save(name, text)
            return True
        except OSError as e:
            self.info.setText('\u26a0 Not saved: %s\nThe file could not be written. Is the disk full, the folder protected, or the file open in another program?' % e)
            self.info.setStyleSheet('color: #ff8f8f; padding: 4px')
            self.main.say('filming style: not saved: %s' % e)
            return False

    def load(self):
        """A style from a file: kept as a style of its own, and in use."""
        path, _ = QFileDialog.getOpenFileName(self, 'Load style', os.path.join(os.path.expanduser('~'), 'Downloads'), 'Filming styles (*.txt);;All files (*)')
        if not path:
            return
        try:
            if os.path.getsize(path) > filming.MAX * 4:
                raise OSError('the file is too big')
            with open(path, encoding='utf-8-sig') as f:
                t = filming.from_answer(f.read())
        except (OSError, UnicodeDecodeError) as e:
            return self.info.setText('\u26a0 The file cannot be read: %s' % e)
        bad = filming.read(t)[1] if t else ['There is no filming style in that file.']
        if bad:
            return self.info.setText('\u26a0 It cannot be used, nothing was changed.\n' + '\n'.join(bad[:6]))
        if not self.may_drop():
            return
        name = self.main.styles.free(filming.good_name(os.path.splitext(os.path.basename(path))[0]) or 'My style')
        if self.write(name, t):
            self.use(name)
            self.info.setText('Loaded as "%s". It is the style in use now.' % name)

    def save(self):
        t, name = self.text.toPlainText(), self.main.style_name
        if filming.read(t)[1]:
            return
        if name == filming.STANDARD:
            name = self.ask_name(self.main.styles.free('My style'))
            if not name:
                return
        # changed by another program since it was last read: not replaced without asking
        elif self.main.styles.stamp(name) != self.main.style_seen[1] and QMessageBox.question(
                self, 'Filming style', 'The file "%s" was also changed outside Studio. Replace it with this style?' % name) != QMessageBox.Yes:
            return
        if self.write(name, t):
            self.use(name)

    def undo(self):
        self.set_text(self.saved)

    def delete(self):
        name = self.main.style_name
        if name == filming.STANDARD or QMessageBox.question(
                self, 'Filming style', 'Delete the style "%s"? Its file goes too, this cannot be undone.' % name) != QMessageBox.Yes:
            return
        try:
            os.remove(self.main.styles.file(name))
        except OSError as e:
            return self.main.say('not deleted: %s' % e)
        self.use(filming.STANDARD)

    def folder(self):
        QDesktopServices.openUrl(QUrl.fromLocalFile(self.main.styles.path))

    def copy_ai(self):
        QApplication.clipboard().setText(filming.prompt(self.text.toPlainText(), self.wish.text()))
        self.info.setText('Copied. Paste it into any AI chat. Then copy its answer and press Paste answer.')

    def paste_ai(self):
        """The style in an AI's answer, into the box only: the user sees the changes and presses Save."""
        t = filming.from_answer(QApplication.clipboard().text()[:filming.MAX * 4])
        if not t:
            self.info.setText('There is no filming style in what you copied. Copy the AI\'s whole answer, or only its code block.')
            return
        self.set_text(t)
