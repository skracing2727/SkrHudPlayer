"""Stamp the current versions into the docs.

Reads the player's VERSION (hudplayer.py) and the recorder's SKRREC_VERSION
(rF2SkrRecorder/src/Version.h) and writes them into README.html and
dist/SkrHudPlayer-guide.html wherever they carry
<span class="ver-player">...</span> or <span class="ver-rec">...</span>.
Run after every build:  python docversions.py
"""
import io
import os
import re

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
REC_H = os.path.join(ROOT, 'recorder', 'src', 'Version.h')
DOCS = [os.path.join(ROOT, 'docs', 'README.html'),
        os.path.join(ROOT, 'docs', 'SkrHudPlayer-guide.html')]


def versions():
    src = io.open(os.path.join(ROOT, 'player', 'hudplayer.py'), encoding='utf-8').read()
    player = re.search(r"^VERSION = '([^']+)'", src, re.M).group(1)
    rec = None
    if os.path.exists(REC_H):
        m = re.search(r'SKRREC_VERSION\s+"([^"]+)"', io.open(REC_H, encoding='utf-8').read())
        rec = m and m.group(1)
    return player, rec


def main():
    player, rec = versions()
    for path in DOCS:
        if not os.path.exists(path):
            continue
        raw = io.open(path, encoding='utf-8', newline='').read()
        new = re.sub(r'(<span class="ver-player">)[^<]*(</span>)', r'\g<1>%s\g<2>' % player, raw)
        if rec:
            new = re.sub(r'(<span class="ver-rec">)[^<]*(</span>)', r'\g<1>%s\g<2>' % rec, new)
        if new != raw:
            io.open(path, 'w', encoding='utf-8', newline='').write(new)
        print('%s: player %s, recorder %s' % (os.path.basename(path), player, rec or '?'))


if __name__ == '__main__':
    main()
