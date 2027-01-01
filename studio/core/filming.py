"""Filming styles: the rules for how a race is filmed, as plain text files in
the `filming` folder next to the app. Anyone can edit or share them; nothing
has to be built again.

A file is only data: `setting = value` lines under [sections]. Nothing in it
is run. Every setting Studio knows is in SETTINGS, with its limits; a setting
that a file leaves out has the Standard value.

A style in the program is a dict {(section, setting): value}: Main.film (app/main.py), and
r.style for the rule sets. Values are already read: seconds, minutes for `length`, True or
False, Studio's own camera names. main.py reads the file in use again when it changes and
copies some values to where they are used: reel.LEAST, LEAD, TAIL and radar.ALONG, ACROSS.
New rules for how a race is filmed belong here, in SETTINGS, not in the code (user, 12 Dec
2026: people change the rules without a new build). Adding one there is enough for the file,
the check, the text for an AI and the remote commands; the place that uses it is up to you."""
import difflib
import os
import re

# The camera words of the files, and Studio's own names for them.
CAMERAS = {'outside': 'outside', 'on board': 'onboard', 'swing arm': 'swing', 'car behind': 'behind', 'always behind': 'pass_behind'}
# other words that are understood in a file; Studio itself never writes them
ALSO = {'tv': 'outside', 'onboard': 'onboard', 'swing': 'swing', 'behind': 'behind'}
MAX = 64 * 1024              # bytes: a style file is never near this


class Num:
    """A number with limits. unit: '', 's', 'min' or 'm'. word: a word that may stand for 0, like "off".
    read(text) -> value or ValueError with a text for the user; show(value) -> as it stands in a file;
    hint() -> what is allowed. The text must be in lower case (_clean). Pick has the same three."""
    def __init__(self, lo, hi, unit='', word=None):
        self.lo, self.hi, self.unit, self.word = lo, hi, unit, word    # word: what 0 is called

    def read(self, s):
        if self.word and s == self.word:
            return 0.0
        m = re.fullmatch(r'(\d+(?:[.,]\d+)?)\s*([a-z]*)', s)
        if not m or m[2] not in ({'s': ('', 's', 'min'), 'min': ('', 'min', 's')}.get(self.unit) or ('', self.unit)):
            raise ValueError('should be %s' % self.hint())
        v = float(m[1].replace(',', '.'))
        if m[2] and m[2] != self.unit:
            v = v * 60 if self.unit == 's' else v / 60       # "2 min" for a setting in seconds, or "90 s" for one in minutes
        if not self.lo <= v <= self.hi:
            raise ValueError('should be %s' % self.hint())
        return v

    def show(self, v):
        return self.word if self.word and not v else ('%s %s' % (('%.3f' % v).rstrip('0').rstrip('.'), self.unit)).strip()

    def hint(self):
        t = ('%g to %g %s' % (self.lo, self.hi, self.unit)).strip()
        return '%s, or "%s"' % (t, self.word) if self.word else t


class Pick:
    """One of a few words. words: {word in the file: value}, also: {other words that are understood: value}."""
    def __init__(self, words, also=None):
        self.words, self.also = words, also or {}        # word in the file -> value

    def read(self, s):
        if s in self.words:
            return self.words[s]
        if s in self.also:
            return self.also[s]
        raise ValueError('should be %s' % self.hint())

    def show(self, v):
        return next(k for k, x in self.words.items() if x == v)

    def hint(self):
        w = list(self.words)
        return ', '.join(w[:-1]) + ' or ' + w[-1]


YES = Pick({'yes': True, 'no': False})
# Which cameras a setting may have. "always behind" changes car at the pass, so only passes have it. The first
# lap picks its car itself, so it has no "car behind"; why the finish has none either: reason not found.
ANY = Pick(CAMERAS, ALSO)
NOT_PASS = Pick({k: v for k, v in CAMERAS.items() if v != 'pass_behind'}, ALSO)
LAP = Pick({k: v for k, v in CAMERAS.items() if v in ('outside', 'onboard', 'swing')}, {'tv': 'outside', 'onboard': 'onboard', 'swing': 'swing'})


def _event(weight, camera, cams=NOT_PASS):
    """The four settings every kind of event has, with the Standard weight and camera of this kind."""
    return [('weight', Num(0, 10), weight, 'how soon it is picked for the video: 0 = never, higher = first'),
            ('before', Num(0, 60, 's'), 5.0, 'the clip starts this long before the event'),
            ('after', Num(0, 60, 's'), 5.0, 'and ends this long after it'),
            ('camera', cams, camera, 'used when the [camera mix] is all 0')]


# The order here is the order in a new file. The section names of the events are the kinds of events: main.py
# looks up style[event kind, 'before']; a kind without a section uses [other events].
# ATTENTION: a changed Standard value does not reach people who have Studio already: their Standard.txt was written
# once and is not written again (class Folder). Only a new setting, which their file does not have, does.
# section -> (what it is for, [(setting, type, Standard value, what it does)])
SETTINGS = {
    'highlights': ('The video as a whole', [
        ('length', Num(.5, 60, 'min'), 3.0, 'how long the video may be'),
        ('shortest view', Num(1, 30, 's'), 5.0, 'no clip and no camera is on screen for less'),
        ('clear of tv cuts', Num(0, 5, 's', 'off'), 2.0, 'a clip on the TV cameras does not start this short before a change of camera, nor end this short after one: it is made a little longer or shorter'),
        ('merge overlapping', YES, True, 'events that overlap in time and are close on track share one clip'),
        ('merge distance', Num(5, 2000, 'm'), 100.0, 'how close the cars must be for that'),
        ('time before event', Num(0, 10, 's'), 1.5, 'in a shared clip: the event is on screen at least this long before its moment'),
        ('time after event', Num(0, 10, 's'), 1.5, 'and this long after it'),
        ('focus drivers', Pick({'boost': 'boost', 'only': 'only'}), 'boost', 'the drivers ticked in Studio picks: boost their events, or show only theirs'),
        ('focus boost', Num(1, 10), 3.0, 'their event weights are multiplied by this')]),
    'camera mix': ('How often each camera is used in the video: 6 and 2 give three times as many of the first.\nAll 0 = the camera set at each kind of event below', [
        (k, Num(0, 10), 0.0, {'outside': 'the TV cameras along the track', 'on board': 'from the car, looking forward', 'swing arm': 'chase camera on the car',
                             'car behind': 'from the car behind, looking forward', 'always behind': 'passes only: from the car behind, switches at the pass'}[k]) for k in CAMERAS]),
    'first lap': ('The first lap, from the green light', [
        ('show', YES, True, 'always goes into the video first'),
        ('before', Num(0, 60, 's'), 5.0, 'the clip starts this long before the green light'),
        ('length', Num(0, 900, 's', 'whole lap'), 0.0, 'how much of the lap after the green light'),
        ('camera', LAP, 'outside', ''),
        ('start on p1', YES, True, 'the leader first; no = straight to the closest battle'),
        ('time on p1', Num(0, 300, 's', 'until sector 1'), 0.0, ''),
        ('battle gap', Num(.1, 5, 's'), 1.0, 'then the closest battle, if the gap is under this'),
        ('battle top', Num(2, 40), 10.0, 'among this many leading cars')]),
    'finish': ('The finish: the winner of the race, and of every class, crossing the line', [
        ('show', YES, True, 'always goes into the video; the comment card names the winner at the line'),
        ('before', Num(0, 60, 's'), 8.0, 'the clip starts this long before the winner crosses the line'),
        ('after', Num(1, 60, 's'), 7.0, 'and ends this long after it'),
        ('camera', LAP, 'outside', '')]),
    'pass': ('Passes', _event(5.0, 'outside', ANY) + [
        ('not in the first', Num(0, 1800, 's'), 0.0, 'no passes this long after the green light'),
        ('tv while side by side', YES, True, 'on board you cannot see a car beside you: the TV camera shows that part'),
        ('side by side along', Num(0, 50, 'm'), 5.0, 'for the TV camera in a pass only: the cars count as side by side when no further apart than this along the track. It does not change which events are side by side'),
        ('side by side across', Num(0, 50, 'm'), 15.0, 'and than this across it (also only for the TV camera in a pass)')]),
    'side by side': ('Two cars alongside that come out in the same order: no pass (the clip lasts as long as they are alongside)', _event(3.0, 'outside')),
    'contact': ('Contacts between cars', _event(8.0, 'behind')),
    'wall': ('Contacts with a wall', _event(4.0, 'outside')),
    'kerb': ('A car hits a kerb, or touches the ground', _event(0.0, 'outside')),
    'wheel off': ('Lost wheels', _event(3.0, 'outside')),
    'wing off': ('Lost wings', _event(3.0, 'outside')),
    'off track': ('Cars off the track', _event(0.0, 'outside')),
    'spin': ('Spins: the car turns round more than 90 degrees', _event(4.0, 'outside')),
    'retired': ('A car stops for good and drops out of the race: everyone behind it gains a place', _event(4.0, 'outside')),
    'rejoined': ('A car that had stopped is back in the race after a tow to the pits', _event(2.0, 'outside')),
    'slide': ('Big slides that were caught: 45 to 90 degrees', _event(0.0, 'outside')),
    'close rejoin': ('A car comes out of the pits within 3 seconds of another one', _event(5.0, 'outside') + [
        ('lapped cars too', YES, False, 'also when the other car is laps ahead or down; no = only cars that fight for the place')]),
    'pit swap': ('A place won through the pit stops: undercut or overcut, the moment the second car is back', _event(3.0, 'outside')),
    'driver change': ('Driver changes, in races where a car is shared: the moment the new driver takes over', _event(0.0, 'outside')),
    'pit stop': ('Pit stops', [
        ('weight', Num(0, 10), 1.0, 'how soon it is picked for the video: 0 = never, higher = first'),
        ('two clips', YES, True, 'one clip until the car stops, one as it rejoins; no = one clip round the pit entry'),
        ('stop before', Num(1, 60, 's'), 5.0, 'first clip: from this long before the car stops, until it stops'),
        ('stop camera', NOT_PASS, 'onboard', ''),
        ('rejoin before', Num(0, 60, 's'), 5.0, 'second clip: from this long before the car leaves the pit lane'),
        ('rejoin after', Num(1, 60, 's'), 5.0, 'until this long after'),
        ('rejoin camera', NOT_PASS, 'outside', ''),
        ('before', Num(0, 60, 's'), 5.0, 'only with two clips = no'),
        ('after', Num(0, 60, 's'), 5.0, 'only with two clips = no'),
        ('camera', NOT_PASS, 'outside', 'only with two clips = no')]),
    'other events': ('Everything else in the Events list, when you play it or tick it', [
        ('before', Num(0, 60, 's'), 5.0, ''),
        ('after', Num(0, 60, 's'), 5.0, ''),
        ('camera', NOT_PASS, 'outside', '')]),
}
STANDARD = 'Standard'
KNOWN = {(s, k): (t, d, why) for s, (_, rows) in SETTINGS.items() for k, t, d, why in rows}      # (section, setting) -> (type, Standard value, what it does)


def defaults():
    """The Standard style as values."""
    return {k: v[1] for k, v in KNOWN.items()}


def _clean(s):
    """Lower case and single spaces: capitals and extra spaces in a file do not matter."""
    return ' '.join(s.lower().split())


def _lines(text):
    """(line number, section, setting, value) for each setting line, and
    (line number, None, None, the line) for what is not one."""
    sec = None
    for n, raw in enumerate(text.splitlines(), 1):
        s = re.split(r'[#;]', raw, maxsplit=1)[0].strip()
        if not s:
            continue
        if s.startswith('[') and s.endswith(']'):
            sec = _clean(s[1:-1])
            yield n, sec, None, None
        elif '=' in s:
            k, v = s.split('=', 1)
            yield n, sec, _clean(k), _clean(v)
        else:
            yield n, None, None, s


def read(text):
    """(values, errors, notes). Values: {(section, setting): value}, complete.
    An error is a value that cannot be used; a note is a line that is ignored
    (perhaps from a newer Studio, perhaps a typing error)."""
    out, seen, errors, notes = defaults(), {}, [], []
    def like(x, known):
        m = difflib.get_close_matches(x, known, 1)
        return ' Did you mean "%s"?' % m[0] if m else ''
    for n, sec, k, v in _lines(text):
        if k is None:
            if v is not None:
                errors.append('line %d: "%s" is not a "setting = value" line' % (n, v[:60]))
            elif sec not in SETTINGS:
                notes.append('line %d: Studio has no section [%s]: ignored.%s' % (n, sec[:40], like(sec, SETTINGS)))
            continue
        if sec is None:
            errors.append('line %d: "%s" comes before the first [section]' % (n, k[:40]))
        elif sec not in SETTINGS:
            continue
        elif (sec, k) not in KNOWN:
            notes.append('line %d: [%s] has no setting "%s": ignored.%s' % (n, sec, k[:40], like(k, [r[0] for r in SETTINGS[sec][1]])))
        elif (sec, k) in seen:
            errors.append('line %d: "%s" is already set on line %d' % (n, k, seen[sec, k]))
        else:
            seen[sec, k] = n
            try:
                out[sec, k] = KNOWN[sec, k][0].read(v)
            except ValueError as e:
                errors.append('line %d: %s %s, not "%s"' % (n, k, e, v[:40]))
    if not seen and not errors:
        errors.append('there are no settings in it')      # empty or only half saved: not the same as Standard
    return out, errors, notes


def write(values=None, about=''):
    """A whole style file, every setting explained."""
    values = {**defaults(), **(values or {})}
    out = ['# SKR Studio filming style%s' % (': ' + about if about else ''),
           '# One setting per line. Words after a # are notes. A setting left out has the Standard value.',
           '# Cameras: %s.' % ', '.join(CAMERAS)]
    for s, (why, rows) in SETTINGS.items():
        out += [''] + ['# ' + x for x in why.split('\n')] + ['[%s]' % s]
        for k, t, _, note in rows:
            line = '%-22s = %s' % (k, t.show(values[s, k]))
            out.append('%-44s # %s' % (line, note) if note else line)
    return '\n'.join(out) + '\n'


def put(text, values):
    """The text with these values set: only their own lines change, all other
    lines and notes stay as they are. A setting not in it yet is added.
    For the controls in Auto highlights: the user's own notes in the file must survive them.
    The text has to be one that read() found no errors in."""
    # end: the last line of each section, where a setting that is not there yet goes
    lines, todo = text.splitlines(), dict(values)
    end = {}
    for n, sec, k, v in _lines(text):
        end[sec] = n
        if k is not None and (sec, k) in todo:
            m = re.match(r'([^=]*=\s*)([^#;]*?)(\s*)([#;].*)?$', lines[n - 1])
            new = KNOWN[sec, k][0].show(todo.pop((sec, k)))
            # the note after the value stays in its column if there is room
            gap = m[3] if not m[4] else ' ' * max(1, len(m[2]) + len(m[3]) - len(new))
            lines[n - 1] = m[1] + new + gap + (m[4] or '')
    add = {}
    for (s, k), v in todo.items():
        add.setdefault(s, []).append('%-22s = %s' % (k, KNOWN[s, k][0].show(v)))
    # from the bottom up, so that the line numbers above stay right
    for s in sorted((s for s in add if s in end), key=lambda s: -end[s]):
        lines[end[s]:end[s]] = add.pop(s)
    for s, new in add.items():
        lines += ['', '[%s]' % s] + new
    return '\n'.join(lines) + '\n'


def changes(old, new):
    """['pass: before 5 s -> 8 s', ...]: what the user is told before he saves."""
    return ['%s: %s %s → %s' % (s, k, KNOWN[s, k][0].show(old[s, k]), KNOWN[s, k][0].show(new[s, k])) for s, k in KNOWN if old[s, k] != new[s, k]]


# ------------------------------------------------------------------ the files
def good_name(name):
    """A name that is safe as a file name, or ''."""
    n = ' '.join(re.sub(r'[<>:"/\\|?*\x00-\x1f]', ' ', name).split()).strip('. ')[:60]
    return '' if re.fullmatch(r'(?i)(con|prn|aux|nul|com\d|lpt\d)(\..*)?', n) else n


class Folder:
    """The style files (filming/*.txt beside the app). Standard.txt is written when it is not there and
    never again: after an update its notes can be older than SETTINGS, its values stay as they were."""
    def __init__(self, path):
        self.path = path
        os.makedirs(path, exist_ok=True)
        if not os.path.isfile(self.file(STANDARD)):
            self.save(STANDARD, write(about=STANDARD))

    def file(self, name):
        return os.path.join(self.path, name + '.txt')

    def names(self):
        n = sorted((f[:-4] for f in os.listdir(self.path) if f.lower().endswith('.txt')), key=str.lower)
        return [x for x in n if x == STANDARD] + [x for x in n if x != STANDARD]

    def stamp(self, name):
        """Date and size, to see that a file changed. None = it is not there."""
        try:
            s = os.stat(self.file(name))
            return s.st_mtime_ns, s.st_size
        except OSError:
            return None

    def load(self, name):
        """The text of a style, with \\n at the line ends. A file saved by an old editor may be cp1252."""
        if os.path.getsize(self.file(name)) > MAX:
            raise OSError('the file is too big to be a filming style')
        with open(self.file(name), 'rb') as f:
            b = f.read()
        for enc in ('utf-8-sig', 'cp1252'):
            try:
                return b.decode(enc).replace('\r\n', '\n')
            except UnicodeDecodeError:
                pass
        raise OSError('the file is not plain text')

    def save(self, name, text):
        """Through a second file: a style is never half written. Raises OSError."""
        tmp = self.file(name) + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            f.write(text)
        os.replace(tmp, self.file(name))

    def free(self, name):
        """A name no style has yet: name, name 2 ..."""
        have, n, k = {x.lower() for x in self.names()}, name, 2
        while n.lower() in have:
            n, k = '%s %d' % (name, k), k + 1
        return n


# ------------------------------------------------------------------- for an AI
def prompt(text, wish=''):
    """Everything an AI needs to change a style: what Studio does with it,
    every setting with its limits, the style, and what is wanted. The list of settings is made
    from SETTINGS. "How the reel is made" in it is written by hand and tells how the rule set
    Standard picks: it does not speak of the finish, nor of other rule sets."""
    rows = []
    for s, (why, rr) in SETTINGS.items():
        rows += ['', '[%s] %s' % (s, why.replace('\n', ' '))]
        rows += ['- %s: %s. Standard: %s.%s' % (k, t.hint(), t.show(d), ' ' + note[0].upper() + note[1:] + '.' if note else '') for k, t, d, note in rr]
    return '''You are helping me edit a "filming style" for SKR rF2 Studio.

WHAT IT DOES
SKR rF2 Studio plays a recorded rFactor 2 race again and makes a highlights reel from it. It already knows every event of the race (passes, contacts, cars off the track, pit stops and so on) from the replay file. The filming style below decides which events go into the reel, how long each clip is and which camera films it. Studio then drives the game's replay: it jumps to each clip, puts the right camera on the right car and plays it.

How the reel is made:
1. The first lap goes in first, if it is switched on.
2. The other events are taken by weight, highest first (same weight: earliest first), until the length is full. Weight 0 is never picked.
3. The chosen clips play in race order. Overlapping events with cars close together can share one clip.
4. If any number in [camera mix] is above 0, the mix decides the camera of each clip. If all are 0, each kind of event uses its own camera.
5. Pit stops picked for the reel with "two clips = yes" always use their stop camera and rejoin camera.
A clip or camera that I set by hand on one event always wins over the style.

ALL SETTINGS (there are no others)
%s

RULES FOR YOUR ANSWER
- Give me the complete style in one code block, so that I can paste it back. Keep the sections, the names of the settings and the notes after #.
- Only use the settings above, within their limits. Do not invent settings: Studio ignores them.
- If something I ask for cannot be done with these settings, say so clearly and suggest the nearest thing that can.
- After the code block, list what you changed and why, in plain words.
- If my wish is unclear, ask me first.

MY STYLE NOW
```
%s
```

WHAT I WANT
%s
''' % ('\n'.join(rows).strip(), text.strip(), wish.strip() or '(First explain in plain words how this style films a race. Then ask me what I would like to change.)')


def from_answer(text):
    """The style in an AI's answer: the code block with most known sections,
    or the whole text when it has no code block."""
    blocks = re.findall(r'```[^\n]*\n(.*?)```', text.replace('\r\n', '\n'), re.S) or [text.replace('\r\n', '\n')]
    score = lambda b: sum(1 for s in SETTINGS if '[%s]' % s in b.lower())
    best = max(blocks, key=score)
    return best.strip() + '\n' if score(best) else None
