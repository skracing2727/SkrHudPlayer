"""The Scripted highlights tab: a script names every clip of one race. Who wrote
it does not matter: you, somebody else or an AI. Only data, nothing in it runs.
The format and the checks: core/directing.py."""
import copy
import json
import os
import re
import sys
import threading
import time

from PySide6.QtCore import QEvent, QObject, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QFont, QSyntaxHighlighter, QTextCharFormat
from PySide6.QtWidgets import (QApplication, QComboBox, QDialog, QFileDialog, QHBoxLayout, QInputDialog, QLabel, QLineEdit,
                               QMessageBox, QPlainTextEdit, QPushButton, QSplitter, QVBoxLayout, QWidget)

import directing
import filming


class Colors(QSyntaxHighlighter):
    """Colours in a message box, by how a line starts: good is green, wrong is
    red (with what is wrong, up to the next empty line), worth a look is yellow."""
    GOOD, WRONG, LOOK = 1, 2, 3
    COLOR = {GOOD: '#2ed573', WRONG: '#ff6b6b', LOOK: '#f6c343'}

    def highlightBlock(self, line):
        before = self.previousBlockState()
        now = (self.GOOD if line.startswith(('\u2713', 'The reel is made', 'Copied', 'Saved')) else self.WRONG if line.startswith('\u26a0')
               else self.LOOK if line.startswith('Worth a look') else before if line.strip() and before in (self.WRONG, self.LOOK) else 0)
        self.setCurrentBlockState(now)
        if now:
            f = QTextCharFormat()
            f.setForeground(QColor(self.COLOR[now]))
            if before != now or now == self.GOOD:
                f.setFontWeight(QFont.Bold)
            self.setFormat(0, len(line), f)


class ScriptBox(QPlainTextEdit):
    """The script's text. A file dropped on it is loaded, and so is a whole
    script that is dropped or pasted, with whatever the AI wrote round it."""

    def __init__(self, tab):
        super().__init__()
        self.tab = tab

    @staticmethod
    def files(m):
        return [u.toLocalFile() for u in m.urls() if u.isLocalFile()] if m.hasUrls() else []

    def canInsertFromMimeData(self, m):
        return bool(self.files(m)) or super().canInsertFromMimeData(m)

    def insertFromMimeData(self, m):
        # after the drop is over: these may ask something
        if self.files(m):
            QTimer.singleShot(0, lambda p=self.files(m)[0]: self.tab.load_path(p))
        elif m.hasText() and '"cuts"' in m.text():
            QTimer.singleShot(0, lambda t=m.text(): self.tab.take(t))
        else:
            super().insertFromMimeData(m)


class ScriptTab(QWidget):
    judged = Signal(int, object)             # from the checking thread: which check, and what it found

    def __init__(self, main, data):
        super().__init__()
        self.main, self.root = main, os.path.join(data, 'scripts')
        self.name, self.saved, self.cuts, self.wrong = None, '', None, ''
        self.seen, self.turn, self.judging, self.sized = None, 0, False, None
        self.draft_of, self.draft_was, self.back = None, None, False
        M = sys.modules[type(main).__module__]
        self.save_settings, st = M.save_settings, M.load_settings()
        self.prompts = directing.Folder(os.path.join(data, 'prompts'), st.get('prompts_installed') or {}, directing.PROMPTS, '.txt')
        if self.prompts.installed != st.get('prompts_installed'):
            self.save_settings(prompts_installed=self.prompts.installed)
        self.p_name = st.get('prompt') or 'Interview'
        v = QVBoxLayout(self)

        def button(label, tip, do, lay):
            b = QPushButton(label)
            b.setToolTip(tip)
            b.clicked.connect(lambda *_: do())
            lay.addWidget(b)
            return b
        # The steps, from the top down in the order of the work (1 to 5).
        get = QHBoxLayout()                      # 3: the script comes in
        get.addWidget(QLabel('<b>3. Bring the script here</b>'))
        button('Paste script', 'A script you copied, or an AI\'s whole answer', lambda: self.take(QApplication.clipboard().text()), get)
        button('Load script…', 'A script from a file', self.load_file, get)
        get.addWidget(QLabel('or without an AI:'))
        button('New from the reel', 'A script of the clips that are ticked now, for you to change', self.from_reel, get)
        get.addStretch(1)
        get.addWidget(QLabel('Scripts of this race'))
        self.box = QComboBox()
        self.box.setMinimumWidth(240)
        self.box.setToolTip('The scripts of the race that is open. Choose one to see it')
        self.box.activated.connect(lambda *_: self.choose(self.box.currentText()))
        get.addWidget(self.box)
        self.save_btn = button('Save', 'Save this script (Ctrl+S)', self.save, get)
        self.save_btn.setShortcut('Ctrl+S')
        self.del_btn = button('Delete', 'Delete this script', self.delete, get)
        button('Open folder', 'Every script is a text file here, one folder per race', self.open_folder, get)
        row = QHBoxLayout()                      # 4 and 5: the check, and the video
        row.addWidget(QLabel('<b>4. Studio checks it</b>'))
        self.fix_btn = button('Copy mistakes for AI', 'What Studio found wrong in this script, ready to paste into the AI chat that wrote it', self.copy_wrong, row)
        row.addStretch(1)
        row.addWidget(QLabel('<b>5.</b>'))
        self.use_btn = button('✨ Use this script', 'Makes the video from this script, then opens the Overlay tab, where you check the layout and play it. Asks before it replaces your ticks.', self.use, row)
        self.use_btn.setStyleSheet('font-weight:bold; padding:6px 16px')

        cut = QSplitter(Qt.Vertical)
        v.addWidget(cut, 1)
        top = QWidget()
        tv = QVBoxLayout(top)
        tv.setContentsMargins(0, 0, 0, 0)
        ai = QHBoxLayout()                       # 1: the wish
        tv.addLayout(ai)
        ai.addWidget(QLabel('<b>1. Say what video you want</b>, in your own words'))
        ai.addStretch(1)
        self.wish = QPlainTextEdit()
        self.wish.setPlaceholderText('For example: 20 minutes, everyone who raced gets a share, follow the fight for the lead. Two commentators, one serious and one funny.\n'
                                     'The AI then asks you one question at a time, and writes the script at the end.')
        self.wish.setToolTip('Say what video you want. It goes to the AI with the race, and is kept with this race.')
        tv.addWidget(self.wish, 1)
        cut.addWidget(top)
        ai.addWidget(QLabel('Prompt'))
        self.p_box = QComboBox()
        self.p_box.setMinimumWidth(190)
        self.p_box.setToolTip('How the AI goes to work: what it asks you and what makes a good video.\nInterview: one question at a time, then the script. No questions: the script at once')
        self.p_box.activated.connect(lambda *_: self.use_prompt(self.p_box.currentText()))
        ai.addWidget(self.p_box)
        button('See or improve', 'Read the prompt, change it, keep versions of it, load one from a file', self.prompts_window, ai)
        ai.addWidget(QLabel('Size'))
        self.s_box = QComboBox()
        for k, (n, _) in directing.SIZES.items():
            self.s_box.addItem(n, k)
        self.s_box.setCurrentIndex(max(0, self.s_box.findData(st.get('prompt_size', 'auto'))))
        self.s_box.setToolTip('How much of the race the AI gets. More is not always better: with too much, some AIs forget that they should write a script.\n'
                              'Automatic: full words, or Medium when the race is too long for that\nSmall, Medium, Large: in a short code the AI can read; what matters least is left out of a long race\n'
                              'Everything, short code: every event\nEverything, full words: the longest, for an AI that does not understand the code')
        self.s_box.activated.connect(lambda *_: (self.save_settings(prompt_size=self.s_box.currentData()), self.show_size()))
        ai.addWidget(self.s_box)
        self.s_lbl = QLabel('')
        self.s_lbl.setStyleSheet('color:#8b95a5')
        self.s_lbl.setToolTip('How long the text for the AI is, and how many of the race\'s events are in it')
        give = QHBoxLayout()                     # 2: to the AI
        tv.addLayout(give)
        give.addWidget(QLabel('<b>2. Give it to an AI</b>'))
        button('Copy for AI', 'Copies the whole race as text, how a script is written, and your wish.\nPaste it into any AI chat and answer its questions. Copy the script it writes, then press Paste script', self.copy_ai, give)
        button('or save as file', 'The same as a text file, to upload to an AI', self.save_ai, give)
        give.addWidget(QLabel('Answer its questions. At the end it writes the script: copy it.'))
        give.addStretch(1)
        tv.addWidget(self.s_lbl)                 # the size of that text: on its own line, so it is never cut off

        low = QWidget()
        lv = QVBoxLayout(low)
        lv.setContentsMargins(0, 0, 0, 0)
        lv.addLayout(get)
        self.text = ScriptBox(self)
        self.text.setPlaceholderText('The script: one line per clip. Press Paste script or Load script, or drag a script file here')
        self.text.setToolTip('The script in use, one line per clip. You can change it here, for example a comment, and press Save. Or drag a script file in.')
        lv.addWidget(self.text, 1)
        cut.addWidget(low)
        end = QWidget()
        ev = QVBoxLayout(end)
        ev.setContentsMargins(0, 0, 0, 0)
        ev.addLayout(row)
        self.info = QPlainTextEdit()
        self.info.setReadOnly(True)
        self.colors = Colors(self.info.document())
        self.info.setToolTip('What Studio thinks of the script. Green: it can be used. Yellow: worth a look. Red: has to be corrected.')
        ev.addWidget(self.info, 1)
        cut.addWidget(end)
        for t in (self.text, self.info):
            t.setStyleSheet('font-family: Consolas; font-size: 10pt;')
        cut.setSizes([180, 360, 250])
        self.keep = QTimer(self)                 # the wish is kept with the race's scripts
        self.keep.setSingleShot(True)
        self.keep.setInterval(700)
        self.keep.timeout.connect(self.keep_wish)
        self.keep.timeout.connect(self.show_size)
        self.wish_of = None
        self.wish.textChanged.connect(self.keep.start)
        self.wait = QTimer(self)                 # checks while you type, half a second after the last key
        self.wait.setSingleShot(True)
        self.wait.setInterval(500)
        self.wait.timeout.connect(self.check_soon)
        self.judged.connect(self.judged_soon)
        self.hold = QTimer(self)                 # text that is not saved is kept in a draft file: never lost
        self.hold.setSingleShot(True)
        self.hold.setInterval(1500)
        self.hold.timeout.connect(self.keep_draft)
        self.text.textChanged.connect(self.changed)
        QApplication.instance().aboutToQuit.connect(self.closing)
        self.guard = CloseGuard(main)
        self.use_prompt(self.p_name)
        self.race_opened()

    # ---------------------------------------------------------------- the files
    def title(self):
        return os.path.splitext(os.path.basename(self.main.race['path']))[0]

    def dir(self):
        return os.path.join(self.root, filming.good_name(self.title()) or 'race')

    def file(self, name):
        return os.path.join(self.dir(), name + '.json')

    def names(self):
        try:
            return sorted((f[:-5] for f in os.listdir(self.dir()) if f.lower().endswith('.json')), key=str.lower)
        except (OSError, TypeError):
            return []

    def free(self, name):
        have, n, k = {x.lower() for x in self.names()}, name, 2
        while n.lower() in have:
            n, k = '%s %d' % (name, k), k + 1
        return n

    def keep_wish(self):
        self.keep.stop()
        t = self.wish.toPlainText()
        if not self.wish_of or t == self.wish_was:
            return
        try:
            os.makedirs(os.path.dirname(self.wish_of), exist_ok=True)
            with open(self.wish_of, 'w', encoding='utf-8') as f:
                f.write(t)
            self.wish_was = t
        except OSError as e:
            self.main.say('what you want from the AI is not saved: %s' % e)

    def keep_draft(self):
        """Script text that is not saved goes to a draft file of its race, and is
        back when that race is opened again: closing Studio or opening another
        replay never loses it."""
        self.hold.stop()
        if not self.draft_of:
            return
        t = self.text.toPlainText()
        new = (self.name or '', t) if self.dirty() and t.strip() else None
        try:
            if new and new != self.draft_was:
                os.makedirs(os.path.dirname(self.draft_of), exist_ok=True)
                with open(self.draft_of + '.tmp', 'w', encoding='utf-8') as f:
                    json.dump(dict(name=new[0], text=t), f)
                os.replace(self.draft_of + '.tmp', self.draft_of)
            elif not new and os.path.exists(self.draft_of):
                os.remove(self.draft_of)
            self.draft_was = new
        except OSError as e:
            self.main.say('the script that is not saved could not be kept: %s' % e)

    def closing(self):
        try:
            self.keep_wish()
            self.keep_draft()
        except RuntimeError:
            pass                                 # the window is gone already

    def race_opened(self):
        self.keep_wish()                         # of the race that was open
        self.keep_draft()
        self.seen = self.sized = old = None
        self.draft_of, self.draft_was = os.path.join(self.dir(), 'not saved.draft') if self.main.race else None, None
        try:
            with open(self.draft_of or '', encoding='utf-8') as f:
                old = json.load(f)
        except (OSError, ValueError):
            pass
        self.wish_of, self.wish_was = os.path.join(self.dir(), 'wish.txt') if self.main.race else None, ''
        try:
            with open(self.wish_of or '', encoding='utf-8') as f:
                self.wish_was = f.read()
        except (OSError, UnicodeDecodeError):
            pass
        self.wish.setPlainText(self.wish_was)
        n = self.names() if self.main.race else []
        self.s_lbl.setText('')
        self.keep.start()
        if isinstance(old, dict) and isinstance(old.get('text'), str) and old['text'].strip():       # what was not saved last time
            self.show_script(old.get('name') if old.get('name') in n else None, old['text'][:directing.MAX])
        else:
            self.show_script(n[0] if n else None)

    def show_script(self, name, text=None, r=None):
        """This saved script in the box. text: text of it that was not saved, to go on with. r: the race view, when there is one already."""
        self.name, self.saved, self.back = name, '', text is not None
        self.box.clear()
        self.box.addItems(self.names() if self.main.race else [])
        if name:
            self.box.setCurrentText(name)
            try:
                if os.path.getsize(self.file(name)) > directing.MAX:
                    raise OSError('it is too big')
                with open(self.file(name), encoding='utf-8-sig') as f:
                    self.saved = f.read()
            except (OSError, UnicodeDecodeError) as e:
                self.main.say('the script cannot be read: %s' % e)
        self.put(self.saved if text is None else text, r)

    def put(self, text, r=None):
        self.text.setPlainText(text)
        self.check(r)

    def write(self, name, text):
        """False when the file cannot be written; the message box says why."""
        try:
            os.makedirs(self.dir(), exist_ok=True)
            with open(self.file(name) + '.tmp', 'w', encoding='utf-8') as f:
                f.write(text)
            os.replace(self.file(name) + '.tmp', self.file(name))
            return True
        except OSError as e:
            self.cannot('Not saved', e)
            return False

    def cannot(self, what, e):
        self.info.setPlainText('\u26a0 %s: %s\nThe file could not be written. Is the disk full, the folder protected, or the file open in another program?' % (what, e))
        self.main.say('script: %s: %s' % (what.lower(), e))

    # ----------------------------------------------------------------- checking
    def dirty(self):
        return self.text.toPlainText() != self.saved

    def changed(self):
        self.turn += 1                           # a check that is still running is of an older text
        self.use_btn.setEnabled(False)           # until it is checked
        self.save_btn.setEnabled(self.dirty())
        self.wait.start()
        self.hold.start()

    def view(self, fresh=True):
        """The race as a script sees it. Making one reads every event of the race
        again (a second on a long race), so the checks while you type and the
        size beside the prompt (fresh=False) use the one made last, for as
        long as this tab stays open on the same race; a button makes a new one."""
        m = self.main
        key = id(m.race), id(m.events), len(m.events)
        if fresh or not self.seen or self.seen[0] != key or time.monotonic() - self.seen[1] > 60:
            self.seen = key, time.monotonic(), m.race_view()
        return self.seen[2]

    def read(self, text, r=None):
        """The checked cuts of a script, or directing.Bad."""
        try:
            d = json.loads(text)
        except ValueError as e:
            end = text.rstrip()
            if '"cuts"' in end and not end.endswith((']', '}', '```')):
                when = re.findall(r'"at"\s*:\s*"([^"]*)"', end)
                raise directing.Bad('It is cut off: the end is missing%s. Copy it again with the copy button of the AI\'s answer, or download it and drag the file in here.\n'
                                    'If the AI itself stopped there, tell it to send the whole script again with every cut on one line.' % (', it stops at about %s' % when[-1] if when else ''))
            at = ' in line %d' % e.lineno if hasattr(e, 'lineno') else ''
            raise directing.Bad('It is not written as a script%s: %s' % (at, getattr(e, 'msg', e)))
        except RecursionError:
            raise directing.Bad('It is not written as a script.')
        d = dict(cuts=d) if isinstance(d, list) else d
        if not isinstance(d, dict) or 'cuts' not in d:
            raise directing.Bad('It has no list of "cuts".')
        if d.get('race') and str(d['race']) != self.title():
            raise directing.Bad('This script is for another race: "%s". Open is "%s".' % (str(d['race'])[:80], self.title()))
        return directing.check(r or self.view(), d['cuts'])

    def judge(self, t, r):
        """(cuts or None, the mistakes, what to say) of this script text. r: the
        race view, made once for all of it. Touches nothing of the window, so
        it can run in a thread of its own."""
        cuts, wrong = None, ''
        if not self.main.race:
            say = 'Open a replay first. A script belongs to one race.'
        elif not t.strip():
            say = ('No script yet. Go through the steps from the top:\n'
                   '  1. Say what video you want.\n'
                   '  2. Press Copy for AI, paste that into any AI chat and answer its questions.\n'
                   '  3. Copy the script it writes and press Paste script.\n'
                   'Without an AI: Load script (one that somebody else made), or New from the reel\n'
                   '(starts with the clips that are ticked now, then change it yourself).')
        elif '{' not in t:
            say = ('\u26a0 This is ordinary text, not a script.\n'
                   '  - Is it what you want from the AI? Press Copy for AI: it moves to the box at the top and goes to the AI with the race.\n'
                   '  - Did the AI ask you something? Answer it in the AI chat first. Then copy the script it writes and press Paste script.')
        else:
            try:
                cuts = self.read(t, r)
                by = json.loads(t)
                by = by.get('prompt') if isinstance(by, dict) else None
                plan, q = r._plan(cuts), copy.copy(r)                # the plan of the video: worked out once, for the remarks and the shares
                q._plan = lambda c, *a: plan if c is cuts and not a else r._plan(c, *a)
                odd = directing.remarks(q, cuts)
                wrong = '\n'.join(odd)
                say = ('\n'.join(['✓ This script can be used. Press "Use this script": it opens the Overlay tab, where you can play it.']
                                 + (['Written with the prompt "%s".' % str(by)[:80]] if by else [])
                                 + (['', 'Worth a look (if you did not mean it, press "Copy mistakes for AI"):'] + ['  - ' + x for x in odd] if odd else [])
                                 + [''] + shares(r, plan)))
            except directing.Bad as e:
                say = '⚠ This script cannot be used yet:\n%s\n\nCorrect it above, or press "Copy mistakes for AI" and paste that into the chat that wrote it.' % e
                cuts, wrong = None, str(e)
        return cuts, wrong, say

    def check(self, r=None):
        """Checks the script now, for a button. While you type: check_soon."""
        self.wait.stop()
        self.turn += 1
        t = self.text.toPlainText()
        self.show_judged(self.judge(t, (r or self.view()) if self.main.race and '{' in t else None))

    def check_soon(self):
        """Half a second after the last key. The work is done in a thread of its
        own, so typing never waits for it; one check at a time."""
        self.wait.stop()
        t = self.text.toPlainText()
        if not self.main.race or '{' not in t:
            return self.check()                  # nothing to work out
        if self.judging:
            return self.wait.start()             # again when that one is done
        self.judging = True
        threading.Thread(target=self.judge_soon, args=(self.turn, t, self.view(False)), daemon=True).start()

    def judge_soon(self, turn, t, r):
        try:
            out = self.judge(t, r)
        except Exception as e:                   # the race changed under it, for one
            out = e
        try:
            self.judged.emit(turn, out)
        except RuntimeError:
            pass                                 # the window is gone

    def judged_soon(self, turn, out):
        self.judging = False
        if turn != self.turn:
            return                               # the text changed meanwhile, or a button checked it: that check counts
        if isinstance(out, Exception):
            return self.check()
        self.show_judged(out)

    def show_judged(self, out):
        self.cuts, self.wrong, say = out
        if self.back and self.dirty():
            say = 'Worth a look: this is the text you had not saved last time. Press Save to keep it.\n\n' + say
        self.info.setPlainText(say)
        self.save_btn.setEnabled(bool(self.main.race) and self.dirty())
        self.del_btn.setEnabled(self.name is not None)
        self.use_btn.setEnabled(self.cuts is not None)
        self.fix_btn.setEnabled(bool(self.wrong))

    def copy_wrong(self):
        self.check()
        if self.wrong:
            QApplication.clipboard().setText('Studio checked your script and found this:\n\n%s\n\nCorrect only these points and leave the rest as it was. Use only drivers, event numbers and times '
                                             'from the race data I gave you. Answer with the whole corrected script in one code block.\n' % self.wrong)
            self.info.appendPlainText('\nCopied. Paste it into the AI chat that wrote the script, copy the corrected script, and press Paste script.')

    # ------------------------------------------------------------------ buttons
    def may_drop(self):
        """True when the text in the box may go. Text that is not saved: asks
        whether to save it, drop it, or stay."""
        if not self.dirty() or not self.text.toPlainText().strip():
            return True
        ways = ('Save', 'Don\'t save') if self.main.race else ('Don\'t save',)       # no race open: nowhere to save it
        n = choice(self, 'Scripted highlights', 'The changes to %s are not saved.' % ('the script "%s"' % self.name if self.name else 'this script'), *ways)
        if n < 0:
            return False
        if ways[n] == 'Save':
            return self.save()
        self.text.setPlainText(self.saved)       # dropped: nothing of it is kept
        self.keep_draft()
        return True

    def choose(self, name):
        if (name != self.name or self.dirty()) and self.may_drop():       # the same one again: back to how it was saved
            self.show_script(name)
        else:
            self.box.setCurrentIndex(self.box.findText(self.name) if self.name else -1)

    def use(self):
        self.check()
        if self.cuts is None:
            return
        if self.main.set_reel(self.cuts, 'the script "%s"' % (self.name or 'not saved')):
            self.info.setPlainText('\n'.join(['The reel is made by this script. Press Play to see it.', ''] + self.main.shares(self.cuts)))
            self.main.tabs.setCurrentWidget(self.main.overlay)       # next: look at the layout, and play it from there

    def save(self):
        """True when it is saved."""
        if not self.main.race:
            return False
        name = self.name or self.ask('My script')
        if name and self.write(name, self.text.toPlainText()):
            self.show_script(name)
            return True
        return False

    def ask(self, start):
        name, ok = QInputDialog.getText(self, 'Scripted highlights', 'Name of the script:', text=self.free(start))
        name = filming.good_name(name) if ok else ''
        return self.free(name) if name else None

    def delete(self):
        if not self.name or QMessageBox.question(self, 'Scripted highlights', 'Delete the script "%s"? Its file goes too, this cannot be undone.' % self.name) != QMessageBox.Yes:
            return
        try:
            os.remove(self.file(self.name))
        except OSError as e:
            return self.main.say('not deleted: %s' % e)
        self.saved = self.text.toPlainText()     # it is gone with its changes: nothing to keep as a draft
        self.race_opened()

    def open_folder(self):
        d = self.dir() if self.main.race else self.root
        os.makedirs(d, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(d))

    def load_file(self):
        path, _ = QFileDialog.getOpenFileName(self, 'Load script', os.path.join(os.path.expanduser('~'), 'Downloads'), 'Scripts (*.json *.txt *.md);;All files (*)')
        if path:
            self.load_path(path)

    def load_path(self, path):
        try:
            self.take(directing.Folder._read(path), os.path.splitext(os.path.basename(path))[0])
        except OSError as e:
            self.info.setPlainText('⚠ The file cannot be read: %s' % e)

    def take(self, text, name='AI script'):
        """A script from outside: shown, checked, and kept when it is good."""
        if not self.main.race:
            self.info.setPlainText('⚠ Open the replay it was made for first.')
            return
        try:
            kind, d = directing.from_answer(text[:directing.MAX])
        except directing.Bad:
            kind, d = None, None
        if kind == 'rules' or (kind is None and filming.from_answer(text[:directing.MAX])):
            self.info.setPlainText('⚠ These are rules, not a script: they do not name the clips. Load them in Auto highlights with "Load clip picking".')
            return
        if not self.may_drop():
            return
        t, r = text.strip() if d is None else show(d), self.view()
        try:
            self.read(t, r)
        except directing.Bad:                    # shown with what is wrong, to be corrected; not kept yet
            self.name, self.saved, self.back = None, '', False
            self.box.setCurrentIndex(-1)
            self.put(t, r)
            return
        for n in self.names():                   # the same script again: no second file of it
            try:
                if same(directing.Folder._read(self.file(n)), t):
                    self.show_script(n, r=r)
                    self.info.appendPlainText('\nYou have this script already: it is "%s". No new file was made.' % n)
                    return
            except OSError:
                pass
        pasted, name = name == 'AI script', filming.good_name(name) or 'AI script'
        old = self.name if pasted else next((n for n in self.names() if n.lower() == name.lower()), None)
        if old:                                  # a corrected one, or a new one?
            n = choice(self, 'Scripted highlights', 'Is this a new version of the script "%s"?' % old, 'Replace "%s"' % old, 'Keep both')
            if n < 0:
                return
            name = old if n == 0 else self.free(name)
        else:
            name = self.free(name)
        if self.write(name, t):
            self.show_script(name, r=r)

    def from_reel(self):
        if not self.main.race or not self.main.picks():
            self.info.setPlainText('⚠ There is nothing in the reel: tick events, or pick a reel in Auto highlights first.')
            return
        if not self.may_drop():
            return
        name = self.ask('My script')
        if name and self.write(name, show(dict(race=self.title(), cuts=self.main.reel_cuts()))):
            self.show_script(name)

    # ----------------------------------------------------------------------- AI
    def prompt(self):
        if not self.main.race:
            self.info.setPlainText('⚠ Open a replay first: the AI needs to read the race.')
            return None
        t = self.text.toPlainText()
        if not self.wish.toPlainText().strip() and t.strip() and '{' not in t:        # the wish was typed in the script's box
            self.wish.setPlainText(t.strip())
            self.put(self.saved)
        self.keep_wish()
        try:
            how = self.prompts.load(self.p_name)
        except OSError as e:
            self.info.setPlainText('\u26a0 The prompt "%s" cannot be read: %s' % (self.p_name, e))
            return None
        return directing.prompt_race(self.view(), self.wish.toPlainText(), self.title(), how, self.p_name, self.s_box.currentData())

    def use_prompt(self, name):
        names = self.prompts.names()
        name = name if name in names else 'Interview' if 'Interview' in names else names[0] if names else ''
        if name != self.p_name:
            self.save_settings(prompt=name)
        self.p_name = name
        self.p_box.clear()
        self.p_box.addItems(names)
        self.p_box.setCurrentText(name)

    def prompts_window(self):
        d = PromptDialog(self)
        d.exec()
        self.use_prompt(d.name)

    def show_size(self, text=None):
        """The size of the text for the AI, beside the choice. Only while the tab is open: it reads the whole race."""
        if not self.main.race or not (text or self.isVisible()):
            self.s_lbl.setText('')
            self.sized = None
            return
        m = self.main
        key = id(m.race), id(m.events), len(m.events), self.wish.toPlainText(), self.p_name, self.s_box.currentData()
        if not text and key == self.sized:
            return                               # nothing changed since it was worked out
        self.sized = None if text else key
        r = self.view(False)
        if not text:
            try:
                text = directing.prompt_race(r, self.wish.toPlainText(), self.title(), self.prompts.load(self.p_name), self.p_name, self.s_box.currentData())
            except OSError:
                self.s_lbl.setText('')
                return
        n, k = directing.told(text)
        of = sum(not e.get('copy') and e['kind'] != 'lights' for e in r.events)
        self.s_lbl.setText('{:,} characters, {}'.format(n, 'all {:,} events'.format(of) if k >= of else '{:,} of {:,} events'.format(k, of)))

    def showEvent(self, e):
        super().showEvent(e)
        self.seen = None                         # things may have changed in the other tabs
        self.keep.start()

    def hideEvent(self, e):
        super().hideEvent(e)
        self.seen = None

    def who(self):
        r = self.view(False)                     # the one the text for the AI was just made of
        x = ['\u2713 "%s" in your wish is %s.' % (w, r.label(c)) for c, w in directing.meant(r, self.wish.toPlainText()).items()]
        x += ['\u26a0 ' + t.replace('my wish', 'your wish') + ' Write the driver\'s name.' for t in directing.unclear(r, self.wish.toPlainText())]
        if r.over() is False:
            x.append('The race is not over in this recording. The AI is told so: no winners, no finish.')
        return '\n'.join(x + ['', '']) if x else ''

    def copy_ai(self):
        t = self.prompt()
        if t:
            QApplication.clipboard().setText(t)
            self.show_size(t)
            self.info.setPlainText(self.who() + 'Copied (%d lines). Now:\n  1. Paste it into any AI chat. If it is too long for the chat, use "or save as file" and upload that.\n'
                                   '  2. If it asks you something, answer it, or say "go" when it knows enough.\n  3. At the end it writes the script: copy it. If it writes a story instead, say: "Write the script now, as one JSON code block".\n  4. Press Paste script.\n\nIt holds the drivers\' names as they are in the replay.' % t.count('\n'))

    def save_ai(self):
        t = self.prompt()
        if not t:
            return
        path, _ = QFileDialog.getSaveFileName(self, 'Save for the AI', os.path.join(os.path.expanduser('~'), 'Documents', 'For the AI - %s.txt' % self.title()), 'Text (*.txt)')
        if path:
            try:
                with open(path, 'w', encoding='utf-8') as f:
                    f.write(t)
            except OSError as e:
                return self.cannot('Not saved', e)
            self.info.setPlainText('Saved: %s\nUpload it to any AI and ask it to do what the file says. Answer its questions, then load its script with Load script or Paste script.' % path)


class PromptDialog(QDialog):
    """The prompts: text files, each change can be kept as a new version."""

    def __init__(self, tab):
        super().__init__(tab)
        self.folder, self.name, self.saved = tab.prompts, tab.p_name, ''
        self.setWindowTitle('Prompts for the AI')
        self.resize(1050, 720)
        v = QVBoxLayout(self)

        def button(label, tip, do, lay):
            b = QPushButton(label)
            b.setToolTip(tip)
            b.setAutoDefault(False)
            b.clicked.connect(lambda *_: do())
            lay.addWidget(b)
            return b
        row = QHBoxLayout()
        v.addLayout(row)
        row.addWidget(QLabel('<b>Prompt</b>'))
        self.box = QComboBox()
        self.box.setMinimumWidth(240)
        self.box.activated.connect(lambda *_: self.choose(self.box.currentText()))
        row.addWidget(self.box)
        button('Load prompt\u2026', 'A prompt from a text file', self.load, row)
        row.addStretch(1)
        self.save_btn = button('Save', 'Save the changes in this version', self.save, row)
        button('Save as new version', 'Keeps the old one, and saves this text as the next version', self.version, row)
        self.del_btn = button('Delete', 'Delete this version', self.delete, row)
        button('Open folder', 'Every prompt is a text file here', lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(self.folder.path)), row)
        note = QLabel('This is how the AI goes to work. Studio itself adds your wish, the length, the cameras, how a script is written and the race, so nothing here can break the script.')
        note.setWordWrap(True)
        v.addWidget(note)
        self.text = QPlainTextEdit()
        self.text.setStyleSheet('font-family: Consolas; font-size: 10pt;')
        self.text.textChanged.connect(self.check)
        v.addWidget(self.text, 1)
        row = QHBoxLayout()
        v.addLayout(row)
        row.addWidget(QLabel('<b>Let an AI improve it</b>'))
        self.wish = QLineEdit()
        self.wish.setPlaceholderText('What should be better? For example: the jokes were too long, and it forgot the second class')
        row.addWidget(self.wish, 1)
        button('Copy for AI', 'Copies this prompt and what should be better. Paste it into any AI chat', self.copy_ai, row)
        button('Paste as new version', 'The AI\'s whole answer, when you copied it', self.paste, row)
        self.msg = QLabel('')
        self.msg.setTextFormat(Qt.PlainText)
        self.msg.setWordWrap(True)
        v.addWidget(self.msg)
        self.show_prompt(self.name)

    def show_prompt(self, name, said=''):
        names = self.folder.names()
        self.name = name if name in names else names[0] if names else ''
        self.box.clear()
        self.box.addItems(names)
        self.box.setCurrentText(self.name)
        try:
            self.saved = self.folder.load(self.name)
        except OSError as e:
            self.saved, said = '', 'It cannot be read: %s' % e
        self.text.setPlainText(self.saved)
        self.check()
        self.msg.setText(said)

    def dirty(self):
        return self.text.toPlainText() != self.saved

    def check(self):
        mine = not self.folder.shipped(self.name)
        self.save_btn.setEnabled(self.dirty() and mine and bool(self.text.toPlainText().strip()))
        self.save_btn.setToolTip('Save the changes in this version' if mine else 'This one came with Studio and stays as it is: use "Save as new version"')
        self.del_btn.setEnabled(mine)

    def may_drop(self):
        return not self.dirty() or QMessageBox.question(self, 'Prompts', 'The changes to "%s" are not saved. Drop them?' % self.name) == QMessageBox.Yes

    def choose(self, name):
        if name != self.name and self.may_drop():
            self.show_prompt(name)
        self.box.setCurrentText(self.name)

    def keep(self, name, text, said):
        """A new prompt, under a name that is still free: Interview, Interview 2, Interview 3."""
        base = re.sub(r' \d+$', '', filming.good_name(name) or 'Prompt') or 'Prompt'
        name = self.folder.free(base)
        try:
            self.folder.save(name, text.strip() + '\n')
        except OSError as e:
            return self.msg.setText('Not saved: %s' % e)
        self.show_prompt(name, said % name)

    def save(self):
        try:
            self.folder.save(self.name, self.text.toPlainText())
        except OSError as e:
            return self.msg.setText('Not saved: %s' % e)
        self.show_prompt(self.name, 'Saved.')

    def version(self):
        if self.text.toPlainText().strip():
            self.keep(self.name, self.text.toPlainText(), 'Saved as "%s". It is the prompt in use now.')

    def delete(self):
        if QMessageBox.question(self, 'Prompts', 'Delete the prompt "%s"? Its file goes too, this cannot be undone.' % self.name) != QMessageBox.Yes:
            return
        try:
            os.remove(self.folder.file(self.name))
        except OSError as e:
            return self.msg.setText('Not deleted: %s' % e)
        self.show_prompt('Interview', 'Deleted.')

    def load(self):
        path, _ = QFileDialog.getOpenFileName(self, 'Load prompt', os.path.join(os.path.expanduser('~'), 'Downloads'), 'Prompts (*.txt *.md);;All files (*)')
        if not path or not self.may_drop():
            return
        try:
            text = self.folder._read(path)
        except OSError as e:
            return self.msg.setText('It cannot be read: %s' % e)
        if not text.strip():
            return self.msg.setText('There is nothing in that file.')
        self.keep(os.path.splitext(os.path.basename(path))[0], text, 'Loaded as "%s". It is the prompt in use now.')

    def copy_ai(self):
        QApplication.clipboard().setText(directing.prompt_better(self.text.toPlainText(), self.wish.text()))
        self.msg.setText('Copied. Paste it into an AI chat (the one that wrote your last script knows best what went wrong), copy its answer, then press "Paste as new version".')

    def paste(self):
        t = QApplication.clipboard().text()
        m = re.search(r'```[^\n]*\n(.*)\n\s*```', t, re.S)
        t = (m[1] if m else t).strip()
        if len(t) < 40 or len(t) > directing.MAX or t.startswith('{') or 'Below is a prompt. A program (SKR Studio)' in QApplication.clipboard().text():
            return self.msg.setText('What you copied is not a prompt. Copy the AI\'s whole answer first.')
        if self.may_drop():
            self.keep(self.name, t, 'Saved as "%s". It is the prompt in use now. Read it once before you use it.')

    def reject(self):
        if self.may_drop():
            super().reject()


class CloseGuard(QObject):
    """Asks before Studio closes with rules or a filming style that are not
    saved. A script that is not saved needs no question: it is kept as a draft
    and is back the next time. Does nothing when the main window asks itself."""

    def __init__(self, main):
        super().__init__(main)
        self.main = main
        main.installEventFilter(self)

    def unsaved(self):
        m = self.main
        out = [(t, 'the clip picking rules "%s"' % t.name) for t in [getattr(m, 'dir_tab', None)] if t and t.dirty()]
        return out + [(t, 'the filming style "%s"' % t.shown) for t in [getattr(m, 'film_tab', None)] if t and t.dirty()]

    def eventFilter(self, o, e):
        if o is self.main and e.type() == QEvent.Close and 'closeEvent' not in vars(type(o)):
            todo = self.unsaved()
            if todo:
                n = choice(o, 'SKR Studio', 'Not saved: %s.' % ' and '.join(x for _, x in todo), 'Close without saving')
                if n < 0:
                    o.tabs.setCurrentWidget(todo[0][0])
                    e.ignore()
                    return True
        return False


def choice(parent, title, text, *names):
    """A question with buttons of its own and Cancel. The number of the button that was pressed, -1 for Cancel."""
    b = QMessageBox(QMessageBox.Question, title, text, QMessageBox.NoButton, parent)
    bs = [b.addButton(n, QMessageBox.AcceptRole) for n in names]
    b.setDefaultButton(bs[0])
    b.setEscapeButton(b.addButton('Cancel', QMessageBox.RejectRole))
    b.exec()
    return bs.index(b.clickedButton()) if b.clickedButton() in bs else -1


def same(a, b):
    """Two script texts that say the same, however they are written out."""
    def data(t):
        try:
            d = json.loads(t)
            return dict(cuts=d) if isinstance(d, list) else d
        except (ValueError, RecursionError):
            return t.strip()
    return data(a) == data(b)


def shares(r, plan):
    """How long the video of this plan is, and how long each driver is filmed: as Main.shares, of a plan that is there already."""
    show, total = {}, 0.0
    for a, b, shots in plan:
        total += b - a
        for (t, car, _), end in zip(shots, [x[0] for x in shots[1:]] + [b]):
            show[car] = show.get(car, 0) + end - max(a, t)
    return ['%d clips, %.1f minutes. On screen:' % (len(plan), total / 60)] + [
        '%4.0f s  %s' % (show.get(c, 0), r.label(c)) for c in sorted(r.cars, key=lambda c: -show.get(c, 0))]


def show(d):
    """A script as text, one clip per line: easy to read and to change."""
    head = ['  %s: %s' % (json.dumps(k), json.dumps(v, ensure_ascii=False)) for k, v in d.items() if k != 'cuts']
    cuts = d['cuts'] if isinstance(d['cuts'], list) else [d['cuts']]
    return '{\n' + ',\n'.join(head + ['  "cuts": [\n' + ',\n'.join('    ' + json.dumps(c, ensure_ascii=False) for c in cuts) + '\n  ]']) + '\n}\n'
