"""Is there a newer Studio on GitHub? Asked once at the start of the exe, from a thread: nothing waits for
it, nothing is downloaded, and without internet Studio starts as always. GitHub is only asked for the list of
releases; nothing about this PC, its races or its user is sent.

The list has the old player's releases too, and Studio's are test versions, which GitHub's "latest" leaves
out: so the list is read, and the highest version called "SKR rF2 Studio ..." or "SKR Studio ..." with a file to download counts.
The program is called SKR rF2 Studio since 1 January 2027. Studios up to 2027.01.01.3 only know the old name: 2027.01.01.4 is called "SKR Studio ... (now SKR rF2 Studio)" for them,
from the one after it on the title begins with the new name. A release with another title is not found by any Studio.

Used by Main.ask_update (app/main.py), in the built exe of the public version only."""
import json
import os
import re
import urllib.request

TITLES = 'SKR rF2 Studio', 'SKR Studio'
REPO = 'skracing2727/SkrHudPlayer'       # built into every exe that is out there
NUMBER = re.compile(r'v?(\d{4})\.(\d{1,2})\.(\d{1,2})\.(\d{1,3})')


def number(s):
    """'v2026.12.28.2' -> (2026, 12, 28, 2), or None."""
    m = NUMBER.fullmatch(s or '')
    return tuple(int(x) for x in m.groups()) if m else None


def pick(releases, current):
    """(version, page) of the highest Studio release above current, or None.
    releases: GitHub's list, one dict each: tag_name, name (the title), draft, assets (the files). current: Main's VERSION."""
    best = None
    for r in releases:
        n = number(r.get('tag_name'))
        if n and not r.get('draft') and (r.get('name') or '').startswith(TITLES) and r.get('assets') and (best is None or n > best[0]):
            best = n, r['tag_name']
    if not best or best[0] <= (number(current) or (0,)):
        return None
    return best[1].lstrip('v'), 'https://github.com/%s/releases/tag/%s' % (REPO, best[1])      # made here, not taken from the answer


def newer(current, timeout=8):
    """As pick, from GitHub now. Raises OSError or ValueError when it cannot be asked.
    GitHub keeps this list for a minute: right after a release the answer is still "nothing" (seen 29 Dec 2026).
    30 releases are asked for, and at most 4 MB are read."""
    q = urllib.request.Request('https://api.github.com/repos/%s/releases?per_page=30' % REPO,
                               headers={'User-Agent': 'SkrStudio', 'Accept': 'application/vnd.github+json'})
    with urllib.request.urlopen(q, timeout=timeout) as f:
        got = json.loads(f.read(4 << 20))
    if not isinstance(got, list):
        raise ValueError('not a list of releases')
    return pick([r for r in got if isinstance(r, dict)], os.environ.get('SKR_UPDATE_AS') or current)      # the variable is for tests
