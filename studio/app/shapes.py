"""Is what is in a saved file of the user what Studio can use? No Qt and no window.

savefile.py sees that a file is no JSON. This is about good JSON with something else in it than Studio writes: a file that was
changed by hand, or by another program. One such value kept Studio from starting, or a replay from opening, and the
message did not name the file.
Each function gives (what can be used, was anything left out). Only what would stop Studio is left out, never what is only
unusual, and only the smallest part. The caller then keeps a copy of the file (savefile.keep_spoiled), which also names it.
null counts as "not there"; that is no damage."""
import math

import passinfo


def number(x):
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


def text(x):
    return isinstance(x, str)


def whole(x):
    return isinstance(x, int)


def each(test):
    return lambda x: isinstance(x, list) and all(test(v) for v in x)


# settings.json: the values that Studio uses in a way that fails on another kind. A key that is not here can be anything
SETTINGS = {
    **dict.fromkeys(('tabs', 'kinds_only', 'kinds_known', 'eventrules_trusted', 'directors_trusted'), each(text)),
    **dict.fromkeys(('columns6', 'columns7', 'columns8', 'replay_columns', 'corner_split'), each(whole)),
    **dict.fromkeys(('map_checked', 'track_sections', 'rules', 'directors_installed', 'prompts_installed', 'eventrules_installed'), lambda x: isinstance(x, dict)),
    **dict.fromkeys(('overlay_layout', 'telemetry_layout', 'filming', 'director', 'event_rules', 'prompt', 'overlay_back', 'overlay_picture', 'overlay_logo_from',
                     'telemetry_dir'), text),
    'steward_line': lambda x: number(x) and 0 < x <= 20,
    'replay_sort': lambda x: isinstance(x, list) and (not x or len(x) > 1 and text(x[0])),
    'overlay_size': lambda x: whole(x) and x >= 0,
    'helper_job': lambda x: x in ('race', 'laps'),
    'helper_view': lambda x: x in ('line', 'off'),
    'helper_pictures': each(text),
    **dict.fromkeys(('helper_no_lines', 'all_tabs'), lambda x: isinstance(x, bool)),
    'clips_page': lambda x: x in ('Auto highlights', 'Events', 'Scripted highlights'),
    'overlay_where': lambda x: x in ('obs', 'off'),
    'overlay_pages': lambda x: isinstance(x, dict),
    'overlay_scene': lambda x: x in ('', 'start', 'race', 'finish'),
}
# the same, for values with one entry for each track or replay: only the wrong entries go
ENTRIES = {
    'map_view': lambda x: isinstance(x, dict) and number(x.get('rot', 0)),
    'telemetry_files': each(text),
}


def settings(d):
    out = {k: v for k, v in d.items() if v is None or k not in SETTINGS or SETTINGS[k](v)}
    odd = len(out) < len(d)
    for k, test in ENTRIES.items():
        v = out.get(k)
        if v is not None:
            good = {n: x for n, x in v.items() if test(x)} if isinstance(v, dict) else {}
            odd = odd or not isinstance(v, dict) or len(good) < len(v)
            out[k] = good
    return out, odd


def corners(lst):
    """The corners of one track, [[metres, name]]."""
    good = [list(c) for c in passinfo.usable(lst)]
    return good, not isinstance(lst, list) or len(good) < len(lst)


def corner_file(d):
    """corners.json: {track: its corners}. A track with nothing in it that can be used is left out, an empty list stays."""
    got = {t: corners(lst) for t, lst in d.items() if lst is not None}
    return {t: good for t, (good, odd) in got.items() if good or not odd}, any(odd for _, odd in got.values())


def _card(x):
    return isinstance(x, list) and len(x) == 3 and number(x[0]) and text(x[1]) and (x[2] is None or text(x[2]))


# One entry of the files of a race: ticks, clips, comments, hidden marks. The same name means the same in all of them
FIELDS = {
    **dict.fromkeys(('et', 'before', 'after', 'auto'), number),
    **dict.fromkeys(('clock', 'kind', 'text', 'alt', 'say', 'say2', 'cam', 'camera', 'scene', 'part'), text),
    'film': whole,
    'cards': each(_card),
    'moment': lambda e: isinstance(e, dict) and number(e.get('t')) and all(text(e.get(k)) for k in ('kind', 'text', 'clock', 'raw')) and {'car', 'other', 'lap', 'proven'} <= set(e),
}
NEVER_NULL = ('before', 'after', 'text', 'alt')          # here null would be used as a value


def race_file(d):
    """Leaves out what cannot be used, in d itself (it has to stay the same object). True: something was."""
    odd = False
    for k in list(d):
        if not isinstance(d[k], dict):
            del d[k]
            odd = True
            continue
        for f in [f for f, v in d[k].items() if f in FIELDS and not (f not in NEVER_NULL if v is None else FIELDS[f](v))]:
            odd = odd or d[k][f] is not None
            del d[k][f]
    return odd


def hot_laps(d):
    """<race>.hotlaps.json, see app/hotlaps_tab.py. (what can be used, was anything left out)"""
    tick = lambda x: isinstance(x, list) and len(x) == 3 and whole(x[0]) and whole(x[1]) and number(x[2])
    good = dict(before=lambda x: number(x) and 0 <= x <= 60, after=lambda x: number(x) and 0 <= x <= 60, camera=text, files=each(text), order=lambda x: x in ('slow', 'fast', 'own'),
                hot=lambda x: isinstance(x, dict) and whole(x.get('lap')) and number(x.get('t0')) and
                (all(text(x.get(k)) for k in ('path', 'kind')) and whole(x.get('piece')) and (x.get('car') is None or whole(x['car'])) if 'path' in x else whole(x.get('car'))))
    out = {k: d[k] for k, ok in good.items() if d.get(k) is not None and ok(d[k])}
    ticks = d.get('ticks')
    out['ticks'] = [x for x in ticks if tick(x)] if isinstance(ticks, list) else []
    return out, any(d.get(k) is not None and k not in out for k in good) or ticks is not None and out['ticks'] != ticks


def cars(d):
    """overlay_cars.json, see OverlayTab.book. As race_file."""
    odd = False
    for k in ('veh', 'drv', 'cls', 'grp'):
        x = d.get(k)
        if x is None:
            d[k] = {}
            continue
        good = {n: v for n, v in x.items() if (text(v) or v is None if k == 'grp' else isinstance(v, dict))} if isinstance(x, dict) else {}
        if not isinstance(x, dict) or len(good) < len(x):
            d[k], odd = good, True
    return odd
