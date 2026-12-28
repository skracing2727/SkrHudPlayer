"""Event rules: a Python file that decides what is an event and how it is told (user 2026-12-18).
The shipped ones are in core/eventrules; the user's are in <Studio>/eventrules, next to them.
use(source, name) makes one the active rules; events(race) reads a race with them. A file with an
error is reported (ERROR) and Standard is used instead."""
import hashlib
import importlib
import os
import sys
import traceback
import types

import numpy as np

SHIPPED = os.path.join(getattr(sys, '_MEIPASS', None) or os.path.dirname(os.path.abspath(__file__)), 'eventrules')
if not os.path.isdir(SHIPPED):
    SHIPPED = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'eventrules')
MODULES = ('raceread', 'moments', 'offtrack', 'passinfo', 'pitstops')

_orig = {}                 # (module, NAME) -> Studio's own value, to put back when the rules change
_active = None             # the namespace of the active rules
NAME, KEY, ERROR = 'Standard', '', ''
LOG = []                   # what the rules said with studio.say()


def _say(*a):
    if len(LOG) < 500:
        LOG.append(' '.join(str(x) for x in a)[:500])


def _studio():
    s = types.SimpleNamespace(np=np, say=_say)
    for m in MODULES + ('drivers',):
        setattr(s, m, importlib.import_module(m))
    return s


def _settings(env):
    for (m, k), v in _orig.items():                 # Studio's own values first
        setattr(importlib.import_module(m), k, v)
    for m, vals in (env.get('SETTINGS') or {}).items():
        if m not in MODULES:
            raise ValueError('SETTINGS: no module "%s" (there are: %s)' % (m, ', '.join(MODULES)))
        mod = importlib.import_module(m)
        for k, v in vals.items():
            if not hasattr(mod, k):
                raise ValueError('SETTINGS: %s has no setting "%s"' % (m, k))
            _orig.setdefault((m, k), getattr(mod, k))
            setattr(mod, k, v)


def _where(e, name):
    at = [f for f in traceback.extract_tb(e.__traceback__) if f.filename == name + '.py']
    line = e.lineno if isinstance(e, SyntaxError) else at[-1].lineno if at else None
    return '%s%s: %s' % ('line %d: ' % line if line else '', type(e).__name__, e)


def standard_source():
    with open(os.path.join(SHIPPED, 'Standard.py'), encoding='utf-8-sig') as f:
        return f.read()


def use(source, name):
    """Make these rules the active ones. Returns '' or the error (then Standard is active)."""
    global _active, NAME, KEY, ERROR
    try:
        env = {'__name__': 'eventrules_' + name}
        exec(compile(source, name + '.py', 'exec'), env)
        if not callable(env.get('events')):
            raise ValueError('it has no function events(race, studio)')
        _settings(env)
        _active, NAME, ERROR = env, name, ''
    except BaseException as e:
        ERROR = '%s.py: %s' % (name, _where(e, name))
        if name != 'Standard':
            use(standard_source(), 'Standard')
            ERROR = '%s.py: %s' % (name, _where(e, name)) + ' (the Standard rules are used)'
        else:
            raise
    KEY = hashlib.sha1((NAME + '\0' + source).encode('utf-8', 'replace')).hexdigest()[:16] if not ERROR else KEY
    return ERROR


def active():
    if _active is None:
        use(standard_source(), 'Standard')
    return _active


def call(fn, *a, default=None):
    """fn of the active rules with (*a, studio); default(*a) when it has none or it fails."""
    env = active()
    f = env.get(fn)
    if callable(f):
        try:
            return f(*a, _studio())
        except Exception as e:
            _say('%s.py %s(): %s' % (NAME, fn, _where(e, NAME)))
    return default(*a) if default else None


def kinds():
    return dict(active().get('KINDS') or {})


def events(race):
    """The events of a race by the active rules (Standard's when the active ones fail on it)."""
    global ERROR
    env, s = active(), _studio()
    try:
        out = env['events'](race, s)
        if callable(env.get('more')):
            out = env['more'](race, out, s)
        return out
    except Exception as e:
        if NAME == 'Standard':
            raise
        ERROR = '%s.py: %s (this race was read with the Standard rules)' % (NAME, _where(e, NAME))
        std = {'__name__': 'eventrules_Standard'}
        exec(compile(standard_source(), 'Standard.py', 'exec'), std)
        try:
            _settings(std)
            return std['more'](race, std['events'](race, s), s)
        finally:
            _settings(env)                 # the numbers of the active rules again: they read the next race
