"""The Clip picking tab: the program that picks the clips in Auto highlights, to read,
change or let an AI change. For any race. See core/directing.py.

A rule set is a file directors/<name>.py with a function direct(r). In the window it is called
"clip picking", in the code also "rules", "director" and "direction". It is a program with all rights
of Studio: before one runs that did not come with Studio and was not made or agreed to here, the
user is asked (may_run). What it returns is checked and becomes the ticks in the Video column (Main.set_reel).
Used by app/main.py (the list and buttons in Auto highlights work on this tab), script_tab.py
(CloseGuard) and remote.py (rules use, import, pick).
settings.json: director = the one in use, directors_installed = what Studio put in the folder,
directors_trusted = the last 200 agreed texts, both as directing.mark()."""
import os
import sys

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QApplication, QComboBox, QFileDialog, QHBoxLayout, QInputDialog, QLabel, QLineEdit,
                               QMessageBox, QPlainTextEdit, QPushButton, QSplitter, QVBoxLayout, QWidget)

import directing
from script_tab import Colors
import filming
import savefile


class DirectionTab(QWidget):
    def __init__(self, main):
        super().__init__()
        # the module main.py as it runs; it is started as __main__, so "import main" would load it a second time
        M = sys.modules[type(main).__module__]     # its settings functions
        self.main, self.load_settings, self.save_settings = main, M.load_settings, M.save_settings
        st = self.load_settings()
        self.folder = savefile.folder(directing.Folder, main.say_start, os.path.join(M.DATA, 'directors'), st.get('directors_installed') or {})
        if self.folder.installed != st.get('directors_installed'):
            self.save_settings(directors_installed=self.folder.installed)
        # saved: the text in the file. busy: a rule set is running (the window still takes clicks then)
        self.saved, self.busy = '', False
        self.unread = False                      # the file of the chosen one could not be read: Save does not write over it
        v = QVBoxLayout(self)

        def button(label, tip, do, lay):
            b = QPushButton(label)
            b.setToolTip(tip)
            b.clicked.connect(lambda *_: do())
            lay.addWidget(b)
            return b
        row = QHBoxLayout()
        v.addLayout(row)
        row.addWidget(QLabel('<b>Clip picking</b>'))
        self.box = QComboBox()
        self.box.setMinimumWidth(200)
        self.box.setToolTip('The rules in use. Standard: by the event weights in Auto highlights. Everyone: the same time on screen for each driver.')
        self.box.activated.connect(lambda *_: self.choose(self.box.currentText()))
        row.addWidget(self.box)
        self.go = button('✨ Pick the clips', 'This rule set reads the race and chooses the clips (asks before it replaces your ticks)', self.run, row)
        self.go.setStyleSheet('font-weight:bold; padding:6px 16px')
        button('Load clip picking…', 'A clip picking rule set from a file: how the clips are chosen.\nIt stays in Studio, for every race. (A filming style has its own Load style in the Filming style tab.)', self.load_rules, row)
        button('New copy…', 'A new rule set that starts as a copy of this one', self.copy, row)
        self.del_btn = button('Delete', 'Delete this rule set', self.delete, row)
        button('Open folder', 'Every rule set is a file here', self.open_folder, row)
        row.addStretch(1)
        self.save_btn = button('Save', 'Save these rules (Ctrl+S)', self.save, row)
        self.save_btn.setShortcut('Ctrl+S')
        self.undo_btn = button('Undo changes', 'Back to the saved rules', lambda: self.text.setPlainText(self.saved), row)

        ai = QHBoxLayout()
        v.addLayout(ai)
        ai.addWidget(QLabel('<b>Let an AI change them</b>'))
        self.wish = QLineEdit()
        self.wish.setToolTip('Say how the rules should change. It goes to the AI with the rules.')
        ai.addWidget(self.wish, 1)
        self.wish.setPlaceholderText('What should change? For example: no clip of the same driver twice in a row')
        button('Copy for AI', 'Copies these rules, what a rule can do, and your wish.\nPaste it into any AI chat', self.copy_ai, ai)
        button('or save as file', 'The same as a text file, to upload to an AI', self.save_ai, ai)
        button('Paste answer', 'The AI\'s whole answer, when you copied it', lambda: self.take(QApplication.clipboard().text()), ai)

        cut = QSplitter(Qt.Vertical)
        v.addWidget(cut, 1)
        self.text = QPlainTextEdit()
        self.text.setLineWrapMode(QPlainTextEdit.NoWrap)
        self.text.textChanged.connect(self.check)
        self.text.setToolTip('The rules, written as a small program. You can change them here and press Save.')
        cut.addWidget(self.text)
        self.info = QPlainTextEdit()
        self.info.setReadOnly(True)
        self.colors = Colors(self.info.document())
        self.info.setLineWrapMode(QPlainTextEdit.WidgetWidth)
        self.info.setToolTip('What the rules did, or what is wrong with them.')
        cut.addWidget(self.info)
        cut.setSizes([500, 220])
        for t in (self.text, self.info):
            t.setStyleSheet('font-family: Consolas; font-size: 10pt;')
        self.name = st.get('director') if st.get('director') in self.folder.names() else 'Standard'
        try:
            self.read(self.name)
        except OSError as e:                     # `director` in the settings stays: it is tried again at the next start
            self.main.say_start('The clip picking rules "%s" cannot be read (%s). The file is left as it is: %s. Standard is used.' % (self.name, e, self.folder.file(self.name)))
            self.name = 'Standard'
        self.show_name()

    # ------------------------------------------------------------------ rule sets
    def tell(self, s, bad=False):
        """A message here and beside the list in Auto highlights; a mistake also in the Log."""
        self.info.setPlainText(('⚠ ' if bad else '') + s)
        self.main.auto_msg(('⚠ ' if bad else '') + s, bad)
        if bad:
            self.main.say('rules: ' + s.split('\n')[0])

    def read(self, name):
        """The text of a rule set. For one that came with Studio and cannot be read here, the one inside Studio. Raises OSError."""
        try:
            return self.folder.load(name)
        except OSError as e:
            if not self.folder.shipped(name):
                raise
            self.main.say('rules: %s cannot be read (%s): the text that came with Studio is used' % (self.folder.file(name), e))
            return self.folder._read(os.path.join(self.folder.came, name + self.folder.ext))

    def show_name(self):
        """The rule set in use (self.name) in both lists and in the box. rules_use makes the controls of Auto
        highlights grey that this program does not look at: found by searching its text for their names."""
        self.box.clear()
        self.box.addItems(self.folder.names())
        self.box.setCurrentText(self.name)
        self.main.r_rules.clear()
        self.main.r_rules.addItems(self.folder.names())
        self.main.r_rules.setCurrentText(self.name)
        self.del_btn.setEnabled(not self.folder.shipped(self.name))
        try:
            self.saved, self.unread = self.read(self.name), False
        except OSError as e:
            self.saved, self.unread = '', True
            self.tell('The rule set cannot be read: %s' % e, True)
        self.text.setPlainText(self.saved)
        self.main.rules_use(self.name, self.saved)
        self.check()

    def dirty(self):
        return self.text.toPlainText() != self.saved

    def check(self):
        self.save_btn.setEnabled(self.dirty())
        self.undo_btn.setEnabled(self.dirty())

    def may_drop(self):
        return not self.dirty() or QMessageBox.question(self, 'Clip picking', 'The changes to "%s" are not saved. Drop them?' % self.name) == QMessageBox.Yes

    def choose(self, name):
        if name != self.name and self.may_drop():
            self.use(name)
        self.box.setCurrentText(self.name)
        self.main.r_rules.setCurrentText(self.name)

    def use(self, name):
        """Makes it the one in use. It does not run yet: that takes "Pick the clips"."""
        self.name = name
        self.save_settings(director=name)
        self.show_name()

    def ask_name(self, start):
        name, ok = QInputDialog.getText(self, 'Clip picking', 'Name of the new rule set:', text=self.folder.free(start))
        name = filming.good_name(name) if ok else ''
        return self.folder.free(name) if name else None

    def keep(self, name, text, sure=True):
        """Save a rule set. sure: you made it from rules that may run, or agreed
        to it here, so it may run too. Not sure (it started from a file that was
        put in the folder and never agreed to): Studio asks before its first run.
        False when the file cannot be written."""
        try:
            self.folder.save(name, text)
        except OSError as e:
            self.tell('Not saved: %s\nThe file could not be written. Is the disk full, the folder protected, or the file open in another program?' % e, True)
            return False
        if sure:
            self.trust(text)
        self.use(name)
        return True

    def copy(self):
        name = self.ask_name('My rules')
        if name:
            self.keep(name, self.text.toPlainText(), self.trusted(self.saved))

    def save(self):
        name = self.name
        if self.folder.shipped(name) or self.unread:   # those stay as they came; what nobody could read is not written over
            name = self.ask_name(name if self.unread else 'My rules')
        if name:
            self.keep(name, self.text.toPlainText(), self.trusted(self.saved))

    def delete(self):
        if self.folder.shipped(self.name) or QMessageBox.question(
                self, 'Clip picking', 'Delete the rule set "%s"? Its file goes too, this cannot be undone.' % self.name) != QMessageBox.Yes:
            return
        try:
            os.remove(self.folder.file(self.name))
        except OSError as e:
            return self.tell('Not deleted: %s' % e, True)
        self.use('Standard')

    def open_folder(self):
        QDesktopServices.openUrl(QUrl.fromLocalFile(self.folder.path))

    # A rule set is a program: one that did not come with Studio and was not
    # made or agreed to here is asked about, once. It goes by the text and not by the name, so
    # a file that another program changed is asked about again.
    def trust(self, text):
        t = self.load_settings().get('directors_trusted') or []
        self.save_settings(directors_trusted=([x for x in t if x != directing.mark(text)] + [directing.mark(text)])[-200:])

    def trusted(self, text):
        m = directing.mark(text)
        return m in (self.load_settings().get('directors_trusted') or []) or m in self.folder.installed.values()

    def may_run(self, text, name):
        """May this text run? Asks when it is not known; No is the default button. Every way to run() comes
        through here, the remote control too: only the user's own click can agree."""
        if self.trusted(text):
            return True
        b = QMessageBox(QMessageBox.Warning, 'Clip picking', 'Use the rule set "%s"?' % name, QMessageBox.Yes | QMessageBox.No, self)
        b.setInformativeText('It is a program, and it is new here or was changed outside Studio. A program can do anything on this PC. '
                             'Only use one from somebody you trust.')
        b.setDefaultButton(QMessageBox.No)
        if b.exec() != QMessageBox.Yes:
            return False
        self.trust(text)
        return True

    def run(self):
        """The button "Pick the clips": runs the rule set on the race that is open and gives its cuts to the video.
        Only the saved text runs, read from the file again, so that what was agreed to is what runs.
        processEvents keeps the window alive meanwhile (up to 60 s). So the user can click, and the race
        can be another one at the end: then nothing is changed. A tick or clip changed meanwhile is
        read by the rule set's thread as it is at that moment."""
        if self.busy:
            return
        if not self.main.race:
            return self.tell('Open a replay first.', True)
        if self.dirty():
            return self.tell('Save your changes to the rule set first, or undo them.', True)
        try:
            text = self.read(self.name)                # as it is now: it may have been changed in another program
        except OSError as e:
            return self.tell('The rule set cannot be read: %s' % e, True)
        if text != self.saved:
            self.saved = text
            self.text.setPlainText(text)
            self.main.rules_use(self.name, text)
        if not self.may_run(text, self.name):
            return
        race = self.main.race
        self.busy = True
        self.go.setEnabled(False)
        self.tell('"%s" is reading the race…' % self.name)
        try:
            cuts, said = directing.run(text, self.name, self.main.race_view(), QApplication.processEvents)
        except directing.Bad as e:
            return self.tell('"%s" cannot be used, your clips stay as they were.\n%s' % (self.name, e), True)
        finally:
            self.busy = False
            self.go.setEnabled(True)
        if self.main.race is not race:
            return self.tell('Another replay was opened meanwhile: nothing was changed.', True)
        self.give(cuts, 'the rule set "%s"' % self.name, said)

    def give(self, cuts, who, said=()):
        """Checked cuts to the video. said: what the rule set printed; without it, who is on screen how long."""
        if self.main.set_reel(cuts, who):
            self.tell('\n'.join(['The clips are chosen by %s. Press Play and record to make the video, or Play to look at it; the list is in Auto highlights.' % who, ''] + list(said or self.main.shares(cuts))))
        else:
            self.tell('Your clips stay as they were.')

    # ------------------------------------------------------------------------ AI
    def copy_ai(self):
        QApplication.clipboard().setText(directing.prompt_rules(self.text.toPlainText(), self.wish.text()))
        self.tell('Copied. Now:\n  1. Paste it into any AI chat.\n  2. Copy the AI\'s whole answer.\n  3. Press Paste answer, and give the new rules a name.')

    def save_ai(self):
        path, _ = QFileDialog.getSaveFileName(self, 'Save for the AI', os.path.join(os.path.expanduser('~'), 'Documents', 'For the AI - rules.txt'), 'Text (*.txt)')
        if path:
            try:
                with open(path, 'w', encoding='utf-8') as f:
                    f.write(directing.prompt_rules(self.text.toPlainText(), self.wish.text()))
            except OSError as e:
                return self.tell('Not saved: %s' % e, True)
            self.tell('Saved: %s\nUpload it to any AI and ask it to do what the file says. Then load its answer with Load clip picking or Paste answer.' % path)

    def load_rules(self):
        path, _ = QFileDialog.getOpenFileName(self, 'Load clip picking', os.path.join(os.path.expanduser('~'), 'Downloads'), 'Rules (*.py *.txt);;All files (*)')
        if not path:
            return
        try:
            self.take(self.folder._read(path), os.path.splitext(os.path.basename(path))[0])
        except OSError as e:
            self.tell('The file cannot be read: %s' % e, True)

    def take(self, text, name='AI rules'):
        """Rules from outside: a rule set or a filming style. text: a file or an AI's whole answer. A
        script for one race goes to its own tab."""
        try:
            try:
                kind, what = directing.from_answer(text[:directing.MAX])
            except directing.Bad:
                style = filming.from_answer(text[:directing.MAX])
                if not style:
                    raise
                return self.take_style(style, name)
            if kind == 'rules':
                return self.take_rules(what, name)
        except directing.Bad as e:
            return self.tell('It cannot be used, nothing was changed.\n%s\n\nYou can copy this text and give it to the AI: it can correct its answer.' % e, True)
        self.main.tabs.setCurrentWidget(self.main.script_tab)        # a script, not rules: that has its own place
        self.main.script_tab.take(text)

    def take_style(self, text, name):
        """A filming style that was loaded here: kept as a new one and in use. Raises directing.Bad."""
        bad = filming.read(text)[1]
        if bad:
            raise directing.Bad('The filming style has a mistake:\n' + '\n'.join(bad[:6]))
        tab = self.main.film_tab
        if not tab.may_drop():
            return
        name = self.main.styles.free(filming.good_name('My style' if name == 'AI rules' else name) or 'My style')
        try:
            self.main.styles.save(name, text)
        except OSError as e:
            raise directing.Bad('The filming style could not be saved: %s' % e)
        tab.use(name)
        self.tell('The filming style "%s" is loaded and in use (Filming style tab). Press "Pick the clips" to choose the clips again.' % name)

    def take_rules(self, text, name):
        """A program: only compiled to find typing errors, not run. The user is asked before it is kept."""
        try:
            compile(text, name, 'exec')
        except (SyntaxError, ValueError) as e:
            raise directing.Bad('The program has a mistake: %s' % e)
        if not self.may_drop() or not self.may_run(text, name):
            return
        name = self.ask_name(filming.good_name(name) or 'AI rules')
        if name and self.keep(name, text):
            self.tell('The rules "%s" are loaded and stay in the Clip picking list. Press "Pick the clips" to use them.' % name)
