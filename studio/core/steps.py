"""What to do next to get a video: the steps of the helper (app/helper.py), worked out from plain facts. No Qt, no rF2, no OBS in here.

    steps(f)      [Step]: all of the way for this job, in order          headline(f)  the one Step the line shows
    ready(f)      can the video be played now: the same as the play button's own answer (tests/test_helper.py holds the two together)
    judge(...)    will the overlay be in this video, and only once
    strip(f)      the four steps at the top of the window: which number, how it stands

f is a Facts. An action is a word that app/helper.py knows (Helper.do); 'tab:' and a name brings that tab to the front."""
from collections import namedtuple
from dataclasses import dataclass, replace

JOBS = dict(race='Race highlights', laps='Hot laps')
PAGES = dict(overlay='Overlay', telemetry='Telemetry')          # and the pages of the window where they are arranged
SHOWN = dict(overlay='Race overlay', telemetry='Telemetry')        # Studio's two overlays, as the switch at the bottom calls them (app/shown.py)
MAKING = ('Auto highlights', 'Scripted highlights', 'Clip picking')      # tabs that are only for race highlights


@dataclass(frozen=True)
class Facts:
    job: str = None                 # 'race' | 'laps' | None = not said yet
    front: str = ''                 # the title of the tab in front
    reading: bool = False           # a replay is being read
    race: str = None                # the name of the replay file without its ending
    map_ask: bool = False           # the track is new: its map was not looked at yet
    seen: bool = False              # the page of the overlay that is shown was in front since this replay was opened
    clips: int = 0                  # events (race) or laps that are ticked
    parts: int = None               # race: the clips they make (events near each other are one); None = not worked out yet
    secs: float = None              # how long the video is; None = not worked out yet
    old: bool = False               # the ticks are still those from the file
    order: str = ''                 # laps: 'slowest first' ...
    laps_there: bool = True         # laps were found in this replay
    laps_timed: bool = True         # one of them has a time
    script_waits: bool = False      # a script that can be used is in the box and is not the video
    hot: str = None                 # the lap to compare with: None | 'load' | 'ok' | 'gone'
    hot_name: str = ''
    hot_why: str = ''
    shown: int = 0                  # everything that is switched on in the telemetry
    graphs: int = 0                 # of it: graphs, time differences and driving lines that are switched on
    hot_graphs: int = 0             # those of them that compare with that lap
    tele: str = 'ok'                # Telemetry.state(): 'read' | 'ok' | 'bad'
    tele_why: str = ''
    server: bool = True             # Studio's own server for the two pages runs
    rf2: str = 'unknown'            # rf2.state()
    rf2_wait: str = ''              # rf2.wait()
    where: str = 'obs'              # "Show in": 'obs' | 'game' | 'off'
    page: str = 'overlay'           # "Overlay": 'overlay' (Race overlay) | 'telemetry'
    drawn: bool = False             # rF2 draws it in the game now
    lines: str = 'on'               # the driving lines: 'on' | 'off' | 'no' = the user does not want them
    obs: dict = None                # obs.look(); None = no answer yet
    obs_why: str = ''               # why there is none
    kept: frozenset = frozenset()   # pictures (picture()) that the user wants as they are
    skipped: frozenset = frozenset()     # steps the user passed over, for this replay
    playing: str = None             # None | 'asking' | 'starting' | 'rec' | 'unsure' | 'lost' | 'saving' | 'plain' | 'list' | 'test'
    plays: str = 'race'             # the job of what plays
    clip: tuple = None              # (which, of how many)
    last: dict = None               # Recorder.last, or dict(kind='played')
    note: str = ''                  # what Main.tell said a moment ago
    director: bool = False          # the third choice at the top, Race director: no video is made, only incidents are looked at
    incidents: str = ''             # how the search for them stands, for the strip


# state: done | do | wait | extra (a hint, never the next step). action, other_action: '' = no button
Step = namedtuple('Step', 'key title state text button action other other_action', defaults=('', '', '', ''))


def ready(f):
    return bool(f.race and f.clips and f.rf2 == 'ok')


def record_button(job):
    """(words, action). The action names the video: what plays or was played need not be that of the job."""
    return ('Play and record', 'record:laps' if job == 'laps' else 'record:race')


def long(secs):
    return '%d:%02d' % (secs // 60, secs % 60)


def amount(f):
    """'14 clips, 6:20', '14 events' as long as the clips are not worked out, or '11 laps, 17:40, slowest first'."""
    n, word = (f.clips, 'lap') if f.job == 'laps' else (f.parts, 'clip') if f.parts else (f.clips, 'event')
    out = '%d %s%s' % (n, word, '' if n == 1 else 's')
    if f.secs:
        out += ', ' + long(f.secs)
    if f.job == 'laps' and f.order:
        out += ', ' + f.order
    return out + (', ticked an earlier time' if f.old else '')


# ------------------------------------------------------------------ OBS
def picture(look, where):
    """What this video would show, in one word that can be kept: 'obs 0', 'obs 2', 'game', 'off'."""
    return where if where != 'obs' else 'obs %d' % len([i for i in look['items'] if i['on']])


def judge(look, where='obs', drawn=False, page='overlay', kept=frozenset()):
    """(code, text): will the overlay be in the video, and once? look: obs.look(). where: "Show in" ('obs', 'game', 'off'), page: which overlay is
    chosen, drawn: does rF2 draw it now.
    ok, unknown = go on. wrong, twice = Studio can put it right (fix). hand = only the user can change it. off, game = the choice in Studio is
    in the way. busy, missing: see the text. "Switched on" is all that OBS tells: never say "visible"."""
    name = SHOWN.get(page, page)
    on, up, scene = [i for i in look['items'] if i['on']], any(i['up'] for i in look['items']), look['scene']
    if look['recording']:
        return 'busy', 'OBS is recording already. Stop that recording first.'
    if where == 'off' and 'off' not in kept:           # also in Studio Mode: Studio's own switch is known
        return 'off', 'No overlay will be in your video: "Show in" is on Off.'
    if look['studio']:
        return 'unknown', 'OBS is in Studio Mode: Studio cannot see what will be recorded. Look yourself.'
    if picture(look, where) in kept:
        return 'ok', 'OBS is as you wanted it.'
    if where == 'game':
        return ('ok', 'OBS is ready: scene "%s". rF2 draws the overlay (%s) itself.' % (scene, name)) if drawn else (
            'game', '"Show in" is on Game, but rF2 does not draw the overlay now.')
    if len(on) == 1:
        return 'ok', 'OBS is ready: scene "%s", with the overlay (%s).' % (scene, name)
    if not look['items']:
        return 'missing', 'The scene "%s" has no overlay. Add a Browser source with its address.' % scene
    if on:
        code, text = 'twice' if len({(i['holder'], i['id']) for i in on}) > 1 else 'hand', 'The overlay is in the scene "%s" twice.' % scene
    else:
        code, text = 'wrong' if up else 'hand', 'The overlay is switched off in OBS.'
    if look['streaming']:
        code = 'hand'
    return code, text + (' Change it in OBS yourself.' if code == 'hand' else '')


# ------------------------------------------------------------------ the steps
def _open(f):
    if f.reading:
        return Step('open', 'Replay', 'wait', 'Reading the replay \u2026')
    if not f.race:
        return Step('open', 'Replay', 'do', 'Open the replay with the hot laps, often that of qualifying: double-click it in the list.' if f.job == 'laps' else 'Open the replay of your race: double-click it in the list.', 'Show me', 'tab:Replays')
    return Step('open', 'Replay', 'done', 'Open: %s' % f.race, 'Change', 'tab:Replays')


def _race_clips(f):
    s = lambda *a: Step('clips', 'Clips', 'do', *a)
    if f.front == 'Scripted highlights' and f.script_waits:
        return s('If this script is your video, press "Use this script".', *(('Keep the clips', 'skip:script') if f.clips else ()))
    if f.clips:
        return Step('clips', 'Clips', 'done', amount(f) + '.', 'Change', 'tab:Events')
    if f.front == 'Auto highlights':
        return s('Set the length, then press "Pick the clips".', 'Pick the clips', 'pick')
    if f.front == 'Events':
        return s('Tick the box "Video" of each event you want.')
    if f.front == 'Scripted highlights':
        return s('Follow the letters here from A on, then press "Use this script".')
    return s('Choose the clips. Easiest: let Studio pick them.', 'Show me', 'tab:Auto highlights')


def _laps_clips(f):
    s = lambda *a: Step('clips', 'Laps', 'do', *a)
    if f.clips:
        return Step('clips', 'Laps', 'done', amount(f) + '.', 'Change', 'tab:Hot laps')
    if not f.laps_there:
        return s('Studio finds no laps in this replay. Open another one.', 'Show me', 'tab:Replays')
    if not f.laps_timed:
        return s('No lap has a time. Tick laps yourself.', 'Show me', 'tab:Hot laps')
    return s("Choose the laps. One click takes each driver's best.", "Each driver's best", 'best')


def _compare(f):
    s = lambda *a: Step('compare', 'Compare with', *a)
    if f.hot is None:
        return s('do', 'Compare every lap with the fastest one?', 'Use the fastest', 'fastest', 'Skip', 'skip:compare')
    if f.hot == 'gone':
        return s('do', 'That lap cannot be shown: %s.' % f.hot_why.rstrip('.'), 'Show me', 'tab:Hot laps', 'Skip', 'skip:compare')
    return s('done', 'Compared with %s.' % f.hot_name, 'Change', 'tab:Hot laps')


def _graphs(f):
    s = lambda *a: Step('graph', 'Graphs', *a)
    if not f.shown:
        return s('do', 'Nothing is switched on in the telemetry: viewers see only the game.', 'Show me', 'tab:Telemetry', 'Skip', 'skip:graph')
    if f.graphs and f.hot in ('ok', 'load') and not f.hot_graphs:
        return s('do', 'No graph shows the lap you compare with.', 'Show it', 'use_hot', 'Skip', 'skip:graph')
    if f.hot in ('ok', 'load') and not f.graphs:
        return s('do', 'No graph is switched on that shows the lap you compare with.', 'Show me', 'tab:Telemetry', 'Skip', 'skip:graph')
    if f.tele == 'bad':
        return s('do', f.tele_why or 'The telemetry could not be read.', 'Show me', 'tab:Telemetry', 'Skip', 'skip:graph')
    if f.tele == 'read':
        return s('wait', 'The graphs are being read. Wait, or record without them.', '', '', 'Do not wait', 'skip:graph')
    return s('done', '%d switched on.' % f.shown, 'Change', 'tab:Telemetry')


def _lines(f):
    s = lambda *a: Step('lines', 'Driving lines', *a)
    if f.lines == 'off':                        # a question about something extra: never the next step (review of 1 Jan 2027: on step 4 the line led back to 3)
        return s('extra', 'Show the driving lines too? The road from above: where a lap was faster and where slower.', 'Add them', 'lines', 'No', 'skip:lines')
    return s('done', 'Shown.', 'Change', 'tab:Telemetry') if f.lines == 'on' else s('done', 'Not shown.', 'Add them', 'lines')


def _rf2(f):
    s = lambda *a: Step('rf2', 'rFactor 2', *a)
    return {'off': lambda: s('do', 'Start rF2. Studio sees it by itself.'),
            'unknown': lambda: s('wait', 'Looking for rF2 \u2026'),
            'silent': lambda: s('do', 'In rF2: load this replay, then click the full-screen button under the picture.', 'Copy its name', 'copy_name'),
            'empty': lambda: s('do', 'rF2 has no replay loaded. Load %s there.' % f.race, 'Copy its name', 'copy_name'),
            'other': lambda: s('do', 'rF2 has another replay. Load %s there.' % f.race, 'Copy its name', 'copy_name'),
            'wait': lambda: s('wait', '%s. A jump too soon can crash it. You need to do nothing.' % (f.rf2_wait or 'rF2 has just loaded this replay')),
            'ok': lambda: s('done', 'rF2 has this replay.')}[f.rf2]()


def _obs(f):
    s = lambda *a: Step('obs', 'OBS', *a)
    again = 'Check again', 'ask_obs'
    if not f.server:
        return s('do', 'The overlay cannot start: is another SKR rF2 Studio open? Close it and start this one again.', '', '', 'Skip', 'skip:obs')
    if f.obs_why:
        return s('do', f.obs_why, *again, 'Skip', 'skip:obs')
    if f.obs is None:
        return s('wait', 'Looking at OBS \u2026', *again)
    code, text = judge(f.obs, f.where, f.drawn, f.page, f.kept)
    if code in ('ok', 'unknown'):
        return s('done', text, *again)
    if code in ('wrong', 'twice'):
        return s('do', text, 'Fix it in OBS', 'fix', 'Leave it so', 'keep')
    if code in ('game', 'off'):
        return s('do', text, 'Show it in OBS', 'where:obs', 'Leave it so', 'keep')
    if code == 'missing':
        return s('do', text, 'Copy address', 'copy_url', 'Leave it so', 'keep')
    return s('do', text, *again) if code == 'busy' else s('do', text, *again, 'Leave it so', 'keep')


def _record(f):
    can = ready(f) and not f.reading
    return Step('record', 'Record', 'do' if can else 'wait', 'Ready: %s.' % amount(f) if can else 'Comes last.',
                *(record_button(f.job) if can else ()))


def look(f):
    """Is the overlay of this video still to be looked at? Only a hint. Hot laps with the telemetry have steps of their own for it."""
    return bool(f.race and not f.seen and not (f.job == 'laps' and f.page == 'telemetry'))


def steps(f):
    """All steps of the job, in order. Without a job: none."""
    if not f.job:
        return []
    out = [_open(f)]
    if f.race and not f.reading:
        out.append(_laps_clips(f) if f.job == 'laps' else _race_clips(f))
        if f.clips:
            if f.job == 'laps' and f.page == 'telemetry':          # the race overlay can be chosen for laps too: nothing is compared there
                out += ([_compare(f)] if f.laps_timed or f.hot else []) + ([_graphs(f), _lines(f)] if f.server else [])
            out += [_rf2(f), _obs(f)]
            out = [x._replace(state='done', text='Passed over. ' + x.text, other='', other_action='') if x.key in f.skipped and x.state != 'done' else x for x in out]
    else:
        out.append(Step('clips', 'Laps' if f.job == 'laps' else 'Clips', 'wait', 'Comes after that.'))
    out.append(_record(f))
    if f.job == 'race' and f.race and f.map_ask:
        out.append(Step('map', 'Map', 'extra', 'New track: corner names may be wrong. Only the names and the comments need the map.', 'Check the map', 'tab:Corners'))
    if look(f):
        out.append(Step('look', 'Overlay', 'extra', 'Look at the overlay once: is the name of the race right?' if f.page == 'overlay' else 'Look at the telemetry once.', 'Show me', 'tab:' + PAGES[f.page]))
    return out


GROUP = dict(open=1, map=1, clips=2, compare=2, graph=3, look=3, lines=3, rf2=4, obs=4, record=4)      # step -> which of the four at the top


def names(job):
    return 'Replay', 'Laps' if job == 'laps' else 'Clips', 'Overlay', 'Record'


def strip(f):
    """The four steps at the top: [(number, name, state, text)]. state: done | do | wait | rec. Only one is 'do' (blue): the first that
    needs the user. The overlay of a race is never blue: looking at it is good, but nothing waits for it."""
    laps, by, out, free = f.job == 'laps', {}, [], True
    own = laps and f.page == 'telemetry'
    for s in steps(f if f.job else replace(f, job='race')):
        by.setdefault(GROUP.get(s.key, 4), []).append(s)
    for n, name in enumerate(names(f.job), 1):
        its = [s for s in by.get(n, ()) if s.state != 'extra']
        s = next((s for s in its if s.state == 'do'), None) or next((s for s in its if s.state == 'wait'), None)
        state = 'wait' if not its else s.state if s else 'done'
        if n == 1:
            state = 'do' if f.map_ask and f.front == 'Corners' and not laps and f.race and not f.reading else state
            text = 'Reading \u2026' if f.reading else 'Open a replay' if not f.race else 'New track: check the map' if state == 'do' else f.race
        elif n == 2:
            text = ('Comes after that' if not f.race or f.reading else 'Choose the laps' if laps and not f.clips else 'Choose the clips' if not f.clips
                    else ('Compare with which lap?' if laps else 'Use this script?') if s else amount(replace(f, old=False)))
        elif n == 3:
            text = SHOWN[f.page] + (': ' + ('nothing is on' if not f.shown else 'look at the graphs' if state == 'do' else '%d on' % f.shown) if own else '' if f.seen else ': not looked at yet')
            state = state if own else 'done' if f.seen and f.race else 'wait'
        else:
            text = {'rf2': 'rF2 has just loaded it' if f.rf2 == 'wait' else 'rF2 is not ready', 'obs': 'Look at OBS' if state == 'do' else 'Looking at OBS \u2026',
                    'record': 'Ready to record' if s.state == 'do' else 'Comes last'}[s.key] if s else 'Comes last'
            if f.playing in ('rec', 'unsure', 'starting'):
                state, text = 'rec', '\u25cf Recording' + (' %d of %d' % f.clip if f.clip else '')
            elif f.playing:
                state, text = ('warn', 'OBS stopped') if f.playing == 'lost' else ('wait', {'saving': 'OBS saves the file', 'asking': 'Looking at OBS \u2026'}.get(f.playing, 'Playing, not recorded'))
            elif f.last and f.last['kind'] == 'recorded' and not f.playing:
                state, text = 'done', 'Recorded'
        if state == 'do':
            state, free = ('do' if free else 'wait'), False
        out.append((n, name, state, text))
    return out


def _director(f):
    """The line while somebody only looks at incidents: nothing about a video."""
    s = lambda *a: Step('incident', 'Race director', *a)
    if f.reading:
        return s('wait', 'Reading the replay \u2026')
    if not f.race:
        return s('do', 'Open the replay of the race: double-click it in the list.', 'Show me', 'tab:Replays')
    if f.note:
        return s('warn', f.note)
    if f.front != 'Race director':
        return s('do', 'The incidents of this race are ready to look at.', 'Show me', 'tab:Race director')
    return s('done', 'Click an incident to see it from above, with the pedals and what was measured.')


def _playing(f):
    s = lambda *a: Step('play', 'Playing', *a)
    at = ', clip %d of %d' % f.clip if f.clip else ''
    return {'asking': lambda: s('wait', 'Looking at OBS \u2026'),
            'starting': lambda: s('rec', 'OBS starts to record \u2026', 'Stop', 'stop'),
            'rec': lambda: s('rec', '\u25cf Recording%s. Go to rF2 and leave the PC alone.' % at, 'Stop', 'stop'),
            'unsure': lambda: s('warn', 'OBS does not answer: look there whether it still records.', 'Stop', 'stop'),
            'lost': lambda: s('warn', 'OBS does not record any more. The video plays on.', 'Stop', 'stop'),
            'saving': lambda: s('wait', 'The video is over. OBS saves the file \u2026'),
            'plain': lambda: s('warn', 'NOT recorded: this only plays%s.' % at, 'Stop', 'stop', 'Record instead', 'record:' + f.plays),
            'list': lambda: s('warn', 'NOT recorded: this only plays%s.' % at, 'Stop', 'stop'),
            'test': lambda: s('warn', 'A test: this is not recorded.', 'Stop', 'stop')}[f.playing]()


def _ended(f):
    d = f.last
    s = lambda state, text, *b: Step('last', 'Last video', state, text, *(b or ('', '')), 'OK', 'clear')
    folder = ('Open folder', 'folder') if d.get('path') else ('', '')
    name = d.get('path', '').replace('\\', '/').rsplit('/', 1)[-1]
    if d['kind'] == 'recorded':
        return s('warn', 'Recorded, but %s.' % d['left'], *folder) if d.get('left') else s('done', 'Recorded%s. Look at it once: picture and sound right?' % (': ' + name if name else ''), *folder)
    if d['kind'] == 'early':
        return s('warn', 'Stopped early: the file has only a part of the video.', *folder)
    if d['kind'] == 'lost':
        return s('warn', 'OBS was stopped during the video: the file has only a part.')
    if d['kind'] == 'stuck':
        return s('warn', 'OBS did not answer at the end: %s Look there whether it still records, and whether the file is whole.' % (d.get('why', '').rstrip('.') + '.'))
    return s('warn', 'Played to the end, but NOT recorded.', *record_button(d.get('job') or f.job))


def headline(f):
    s = _headline(f)
    # a button that opens the tab that is in front would do nothing
    if s.action == 'tab:' + f.front:
        s = s._replace(button='', action='')
    return s


def _headline(f):
    """The one thing the line shows: what plays, how the last video ended, what went wrong a moment ago, else the first step to do. A step that
    only takes time comes after those: rF2's 30 s of waiting must not hide what is wrong in OBS."""
    if f.playing:
        return _playing(f)
    if f.director:
        return _director(f)
    if f.last:
        return _ended(f)
    if f.note and not f.job:
        return Step('job', 'Start', 'warn', f.note, JOBS['race'], 'job:race', JOBS['laps'], 'job:laps')
    if not f.job:
        return Step('job', 'Start', 'do', 'What do you want to make?', JOBS['race'], 'job:race', JOBS['laps'], 'job:laps')
    all_ = steps(f)
    do = next((x for x in all_ if x.state == 'do' and x.key != 'record'), None)
    at = do or next((x for x in all_ if x.state == 'wait'), None) or next(x for x in all_ if x.key == 'record')
    if f.note:
        return at._replace(state='warn', text=f.note)
    if f.job == 'race' and f.map_ask and f.front == 'Corners':
        return Step('map', 'Map', 'do', 'New track: is the map right? Then press the white button below.')
    if f.job == 'laps' and f.front == 'Telemetry' and not f.note:         # asked on the page where they are drawn, and in the list on Record
        ask = next((x for x in all_ if x.key == 'lines' and x.state == 'extra'), None)
        if ask:
            return ask
    if at.key == 'record' and at.action and look(f) and f.front != PAGES[f.page]:
        at = at._replace(other='Look at the overlay', other_action='tab:' + PAGES[f.page])
    if f.job == 'race' and f.front == 'Hot laps':
        return Step('switch', 'Start', 'do', 'Making a video of hot laps?', 'Switch to Hot laps', 'job:laps')
    if f.job == 'laps' and f.front in MAKING:
        return Step('switch', 'Start', 'do', 'Making race highlights?', 'Switch to Race highlights', 'job:race')
    return at
