"""skrctl -- drive a running SkrHudPlayer and its HUD page from a terminal.

    python skrctl.py state                 what the player and its pages show
    python skrctl.py races [text]          recordings and replays on disk
    python skrctl.py launch <name|newest|live> [--exe] [--page]
                                           start the player on a race (no start window)
    python skrctl.py open <name|newest|live>   switch the running player to a race
    python skrctl.py page                  open the HUD page in the default browser
    python skrctl.py quit                  stop the player

    pages                  the open pages: id, kind (hud, comm, obs), what they show

  page commands, run in ONE page: the HUD page by default, never OBS
  (--comm the commentator page, --obs the OBS source, --page=<id> that page):
    play | pause | toggle
    seek <et|m:ss>    step <seconds>    speed <rate>
    follow on|off     focus <slot> [--no-rf2]     camera <type> [group]
    rf2cmd <PLAY|STOP|SLOW|FORWARDSCAN|...>
    events [kind]     event <i> [dbl]
    director on|off [source] [camera]
    prefs [key=value ...]      roster
    click <css>       set <css> <value>      text [css]
    eval <javascript>          reload

Output is JSON. The player's port is found by itself (8749 upward); set
SKR_PORT to pin it. Uses only the standard library.
"""
import json
import os
import subprocess
import sys
import time
import urllib.request
import webbrowser

HERE = os.path.dirname(os.path.abspath(__file__))
PORTS = range(8749, 8769)


def _req(port, path, body=None, timeout=15.0):
    data = None if body is None else json.dumps(body).encode()
    r = urllib.request.Request('http://127.0.0.1:%d%s' % (port, path), data=data,
                               headers={'Content-Type': 'application/json'})
    with urllib.request.urlopen(r, timeout=timeout) as f:
        return json.loads(f.read() or b'{}')


def find_port():
    env = os.environ.get('SKR_PORT')
    for p in ([int(env)] if env else PORTS):
        try:
            j = _req(p, '/control/state', timeout=0.6)
            if j.get('ok') and 'player' in j:
                return p
        except Exception:
            continue
    return None


def need_port():
    p = find_port()
    if not p:
        sys.exit(json.dumps({'ok': False, 'message': 'no SkrHudPlayer running -- '
                                                     'use: skrctl launch <race>'}))
    return p


def out(x):
    print(json.dumps(x, indent=1, ensure_ascii=False, default=str))


def clock_to_s(v):
    if ':' in v:
        s = 0.0
        for part in v.split(':'):
            s = s * 60 + float(part)
        return s
    return float(v)


def races(text=''):
    sys.path.insert(0, HERE)
    import hudplayer as h
    h.RECDIR, h.REPLAYDIR, h.SVGDIR = h.rf2_dirs()
    rows = []
    for kind, paths in (('recording', h.recordings()), ('replay', h.replays())):
        for p in paths:
            n = os.path.basename(p)
            if text.lower() in n.lower():
                rows.append({'kind': kind, 'name': n,
                             'modified': time.strftime('%Y-%m-%d %H:%M',
                                                       time.localtime(os.path.getmtime(p)))})
    rows.sort(key=lambda r: r['modified'], reverse=True)
    return rows


def launch(target, exe=False, page=False):
    if find_port():
        return {'ok': False, 'message': 'a player is already running -- use: skrctl open'}
    args = ['--no-preflight', '--no-open']
    if target in ('live', 'newest'):
        args.append('--' + target)
    else:
        if not os.path.isfile(target):
            hits = [r for r in races(target)]
            exact = [r for r in hits if r['name'].lower() == target.lower()]
            hits = exact or hits
            if not hits:
                return {'ok': False, 'message': 'no race matches %r' % target}
            if len(hits) > 1:
                return {'ok': False, 'message': '%d races match' % len(hits), 'matches': hits[:10]}
            sys.path.insert(0, HERE)
            import hudplayer as h
            h.RECDIR, h.REPLAYDIR, h.SVGDIR = h.rf2_dirs()
            pool = list(h.recordings()) + list(h.replays())
            target = next(p for p in pool if os.path.basename(p) == hits[0]['name'])
        args.append(target)
    if exe:
        cmd = [os.path.join(HERE, 'dist', 'SkrHudPlayer.exe')] + args
    else:
        cmd = [sys.executable, os.path.join(HERE, 'hudplayer.py')] + args
    log = open(os.path.join(HERE, 'work', 'skrctl_player.log'), 'w', encoding='utf-8')
    subprocess.Popen(cmd, cwd=HERE, stdout=log, stderr=subprocess.STDOUT,
                     creationflags=getattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0))
    t = time.time()
    while time.time() - t < 240:
        p = find_port()
        if p:
            st = _req(p, '/control/state')
            if page:
                webbrowser.open(st.get('url'))
            return {'ok': True, 'port': p, 'url': st.get('url'), 'player': st.get('player')}
        time.sleep(1)
    return {'ok': False, 'message': 'player did not come up in 240 s -- see work/skrctl_player.log'}


def page_cmd(port, cmd, args, target):
    return _req(port, '/control/cmd', {'cmd': cmd, 'args': args, 'target': target, 'wait': 12},
                timeout=20)


def main(argv):
    try:
        sys.stdout.reconfigure(encoding='utf-8')   # accents in names and jokes
    except Exception:
        pass
    if not argv or argv[0] in ('-h', '--help', 'help'):
        print(__doc__)
        return
    target = 'hud'
    if '--comm' in argv:
        argv.remove('--comm'); target = 'comm'
    if '--obs' in argv:
        argv.remove('--obs'); target = 'obs'
    for a in list(argv):
        if a.startswith('--page='):
            target = a.split('=', 1)[1]; argv.remove(a)
    flags = {a for a in argv if a.startswith('--')}
    argv = [a for a in argv if not a.startswith('--')]
    c, rest = argv[0], argv[1:]

    if c == 'races':
        return out(races(rest[0] if rest else ''))
    if c == 'launch':
        return out(launch(rest[0] if rest else 'newest', '--exe' in flags, '--page' in flags))
    port = need_port()
    if c == 'state':
        return out(_req(port, '/control/state'))
    if c == 'open':
        t = rest[0] if rest else 'newest'
        job = {'live': True} if t == 'live' else {'newest': True} if t == 'newest' else {'path': t}
        return out(_req(port, '/control/open', job))
    if c == 'pages':
        return out([{'id': p['id'], 'kind': p.get('kind'), 'age': p['age'],
                     'clock': p['state'].get('clock'), 'following': p['state'].get('following'),
                     'hidden': p['state'].get('hidden')}
                    for p in _req(port, '/control/state')['pages']])
    if c == 'quit':
        return out(_req(port, '/control/quit', {}))
    if c == 'page':
        url = _req(port, '/control/state').get('url')
        webbrowser.open(url)
        return out({'ok': True, 'url': url})

    a = {}
    if c == 'seek':
        a = {'et': clock_to_s(rest[0])}
    elif c == 'step':
        a = {'s': float(rest[0])}
    elif c == 'speed':
        a = {'rate': rest[0]}
    elif c == 'follow':
        a = {'on': not rest or rest[0] != 'off'}
    elif c == 'focus':
        a = {'id': int(rest[0]), 'rf2': '--no-rf2' not in flags}
    elif c == 'camera':
        a = {'type': rest[0], 'group': int(rest[1]) if len(rest) > 1 else 1}
    elif c == 'rf2cmd':
        a = {'cmd': rest[0]}
    elif c == 'events':
        a = {'kind': rest[0]} if rest else {}
    elif c == 'event':
        a = {'i': int(rest[0]), 'how': 'dbl' if len(rest) > 1 and rest[1].startswith('d') else 'click'}
    elif c == 'director':
        a = {'on': not rest or rest[0] != 'off'}
        if len(rest) > 1: a['source'] = rest[1]
        if len(rest) > 2: a['camera'] = rest[2]
    elif c == 'prefs':
        st = {}
        for kv in rest:
            k, _, v = kv.partition('=')
            try:
                st[k] = json.loads(v)
            except ValueError:
                st[k] = v
        a = {'set': st} if st else {}
    elif c in ('click', 'text'):
        a = {'sel': rest[0]} if rest else {}
    elif c == 'set':
        a = {'sel': rest[0], 'value': ' '.join(rest[1:])}
    elif c == 'eval':
        a = {'js': ' '.join(rest)}
    out(page_cmd(port, c, a, target))


if __name__ == '__main__':
    main(sys.argv[1:])
