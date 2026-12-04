"""Remote control of a running SkrHudPlayer and its pages, over its own server.

WHY: everything the player does is either in the page (play, seek, focus, the
highlights list, the director button, every option) or in this process (which
race is open, the rF2 remote, the director). A script -- skrctl.py, or Claude
driving it -- needs both without clicking. So the page polls here a few times
a second, reports what it shows, and picks up any command queued for it; the
caller posts a command and waits for the page's answer.

Routes, all on the HUD server's port (8749 or the next free one):
  GET  /control/state            player, open pages and what they show

A command goes to ONE page (see _pick): never to an OBS browser source
unless asked for by target 'obs' or by its page id.
  POST /control/cmd     {cmd, args, target, wait}   run a command in a page
  POST /control/open    {path | live | newest}      open another race
  POST /control/quit                                stop the player
  POST /control/poll    {id, role, state}           (the page) -> commands
  POST /control/result  {id, ok, value}             (the page) a command's answer
"""
import itertools
import threading
import time

PLAYER = {}               # filled by hudplayer: version, race, source, live, started
on_open = None            # hudplayer: fn(dict) -> (ok, message); relaunches
on_quit = None            # hudplayer: fn() -> never returns
extra_state = None        # exporter: fn() -> dict merged into /control/state

PAGE_TTL = 3.0            # a page silent this long is taken as closed

_lock = threading.Condition()
_pages = {}               # page id -> {'role', 'state', 'seen'}
_queue = []               # pending commands
_results = {}             # command id -> answer
_ids = itertools.count(1)


def _live_pages():
    now = time.time()
    for pid in [p for p, v in _pages.items() if now - v['seen'] > PAGE_TTL]:
        del _pages[pid]
    return _pages


def state():
    with _lock:
        pages = [{'id': pid, 'role': v['role'], 'kind': _kind(v), 'age': round(time.time() - v['seen'], 2),
                  'state': v['state']} for pid, v in _live_pages().items()]
    out = {'ok': True, 'player': PLAYER, 'pages': pages}
    if extra_state:
        try:
            out.update(extra_state())
        except Exception as e:
            out['stateError'] = str(e)
    return out


def _kind(v):
    """'obs' for a page inside OBS (window.obsstudio), else its role."""
    return 'obs' if (v.get('state') or {}).get('obs') else v['role']


def _pick(target):
    """The ONE page a command goes to. 'hud' (the default) is never an OBS
    browser source -- that page is on air -- and of the rest, a visible one
    before a hidden tab, the longest open first, so repeated commands keep
    landing on the same page. 'obs' and 'comm' pick the same way among
    their kind; a page id picks that page; 'any' is any page at all."""
    pages = _live_pages()
    if target in pages:
        return target
    cands = [(pid, v) for pid, v in pages.items() if target == 'any' or _kind(v) == target]
    if not cands:
        return None
    cands.sort(key=lambda pv: (bool((pv[1].get('state') or {}).get('hidden')), pv[1]['first']))
    return cands[0][0]


def poll(body):
    """A page checking in: remember what it shows, hand it its commands."""
    pid = str(body.get('id') or '')
    if not pid:
        return {'cmds': []}
    role = body.get('role') or 'hud'
    with _lock:
        now = time.time()
        old = _pages.get(pid)
        _pages[pid] = {'role': role, 'state': body.get('state') or {}, 'seen': now,
                       'first': old['first'] if old else now}
        mine = [c for c in _queue if c['page'] == pid]
        _queue[:] = [c for c in _queue if c['page'] != pid]
    return {'cmds': [{'id': c['id'], 'cmd': c['cmd'], 'args': c['args']} for c in mine]}


def result(body):
    with _lock:
        _results[body.get('id')] = {'ok': bool(body.get('ok')), 'value': body.get('value'),
                                    'message': body.get('message') or ''}
        _lock.notify_all()
    return {'ok': True}


def command(body):
    """Queue a command for a page; by default wait for its answer."""
    cmd = body.get('cmd')
    if not cmd:
        return {'ok': False, 'message': 'no cmd'}
    target = body.get('target') or 'hud'
    wait = float(body.get('wait', 10) or 0)
    with _lock:
        page = _pick(target)
        if not page:
            return {'ok': False, 'message': 'no %s page is open -- open the HUD page first'
                    % target}
        cid = next(_ids)
        _queue.append({'id': cid, 'cmd': cmd, 'args': body.get('args') or {},
                       'page': page, 't': time.time()})
        if not wait:
            return {'ok': True, 'queued': cid}
        end = time.time() + wait
        while cid not in _results:
            left = end - time.time()
            if left <= 0:
                _queue[:] = [c for c in _queue if c['id'] != cid]
                return {'ok': False, 'message': 'the page did not answer in %.0f s' % wait}
            _lock.wait(left)
        r = _results.pop(cid)
        r['page'] = page
        return r


def open_race(body):
    if not on_open:
        return {'ok': False, 'message': 'this player cannot reopen'}
    ok, msg = on_open(body)
    return {'ok': ok, 'message': msg}


def quit_player():
    if not on_quit:
        return {'ok': False, 'message': 'cannot quit'}
    threading.Timer(0.3, on_quit).start()     # answer first, then go
    return {'ok': True, 'message': 'stopping'}


def handle(method, path, body):
    """(code, dict) for a /control route, or None if the path is not one."""
    if method == 'GET' and path == '/control/state':
        return 200, state()
    if method != 'POST':
        return None
    fn = {'/control/poll': poll, '/control/result': result, '/control/cmd': command,
          '/control/open': open_race}.get(path)
    if fn:
        return 200, fn(body if isinstance(body, dict) else {})
    if path == '/control/quit':
        return 200, quit_player()
    return None
