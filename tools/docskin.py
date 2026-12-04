"""Give the docs their interactive layout.

Writes one <style id="dockit"> and one <script id="dockit"> into README.html and
dist/SkrHudPlayer-guide.html (replacing any earlier copy), so each file stays
self-contained. The script turns every <h2> section into a collapsible card and
every <h3> inside it into a collapsible sub-section, builds a sidebar contents
list that follows the reader, and adds search, expand/collapse all, a light/dark
switch and link-to-section anchors. Without JavaScript the page reads as before.

Run after editing either doc:  python docskin.py
"""
import io
import os
import re

HERE = os.path.dirname(os.path.abspath(__file__))
# file -> are <h3> sub-sections closed when their section opens?
DOCS = {os.path.join(HERE, '..', 'docs', 'README.html'): True,
        os.path.join(HERE, '..', 'docs', 'SkrHudPlayer-guide.html'): False}

CSS = r'''
:root { --panel2: #13141a; }
[data-theme=light] { --bg: #eef0f4; --panel: #f5f6f9; --panel2: #ffffff; --line: #d6d9e1; --text: #1c1d23; --dim: #5b5f70; --accent: #2b67b0; --warn: #c8432f; --ok: #23955a; }
[data-theme=light] .box { background: #f7f8fb; }
html { scroll-behavior: smooth; }
h1, h2, h3, .part { scroll-margin-top: 72px; }
#tools { position: sticky; top: 0; z-index: 5; display: flex; gap: 8px; align-items: center; flex-wrap: wrap; padding: 10px 0; margin: 0 0 10px; background: var(--bg); border-bottom: 1px solid var(--line); }
#tools input { flex: 1 1 200px; min-width: 0; background: var(--panel2); border: 1px solid var(--line); color: var(--text); border-radius: 6px; padding: 7px 10px; font: inherit; font-size: 15px; }
#tools input:focus { outline: none; border-color: var(--accent); }
#tools button, #toTop { background: var(--panel2); border: 1px solid var(--line); color: var(--text); border-radius: 6px; padding: 6px 10px; font: inherit; font-size: 14px; cursor: pointer; }
#tools button:hover, #toTop:hover { border-color: var(--accent); }
#hits { color: var(--dim); font-size: 13px; flex-basis: 100%; }
#hits:empty { display: none; }
section.sec { border: 1px solid var(--line); border-radius: 8px; background: var(--panel2); margin: 12px 0; }
section.sec > h2 { margin: 0; padding: 0; border: 0; font-size: 20px; display: flex; align-items: center; }
section.sub > h3 { margin: 0; font-size: 16.5px; display: flex; align-items: center; }
.tog { all: unset; box-sizing: border-box; flex: 1; cursor: pointer; display: flex; align-items: center; gap: 12px; padding: 14px 16px; }
section.sub > h3 > .tog { padding: 10px 4px; }
.tog::before { content: ''; flex: none; width: 7px; height: 7px; border-right: 2px solid var(--dim); border-bottom: 2px solid var(--dim); transform: rotate(-45deg); transition: transform .15s; }
.open > h2 > .tog::before, .open > h3 > .tog::before { transform: rotate(45deg); }
.tog:hover::before { border-color: var(--accent); }
.tog:focus-visible { outline: 2px solid var(--accent); outline-offset: -2px; border-radius: 8px; }
.anchor { opacity: 0; padding: 0 14px; color: var(--dim); font-weight: 400; font-size: 16px; }
h2:hover > .anchor, h3:hover > .anchor, .anchor:focus { opacity: 1; }
.sec-body { display: none; padding: 0 18px 16px 18px; }
.sec.open > .sec-body { display: block; }
.sec-body > :first-child { margin-top: 0; }
section.sub { border-top: 1px solid var(--line); }
.sub-body { display: none; padding: 0 0 12px 23px; }
.sub.open > .sub-body { display: block; }
.sub-body > :first-child { margin-top: 4px; }
.nomatch, .side-hidden { display: none !important; }
mark.hit { background: #e8c547; color: #111; border-radius: 2px; padding: 0 1px; }
mark.hit.cur { background: #ff9d3b; }
#side { position: fixed; top: 0; left: 0; bottom: 0; width: 270px; overflow-y: auto; padding: 18px 12px 40px; border-right: 1px solid var(--line); background: var(--bg); font-size: 14px; z-index: 20; }
#side .ttl { font-weight: 700; font-size: 15px; margin: 2px 8px 2px; color: var(--text); }
#side .ver { color: var(--dim); font-size: 12px; margin: 0 8px 12px; }
#side ul { list-style: none; margin: 0; padding: 0; }
#side a { display: block; padding: 4px 8px; border-radius: 5px; color: var(--dim); line-height: 1.35; }
#side a:hover { color: var(--text); background: var(--panel); text-decoration: none; }
#side a.active { color: var(--text); background: var(--panel); box-shadow: inset 3px 0 0 var(--accent); }
#side li ul { display: none; margin: 2px 0 6px 12px; font-size: 13px; }
#side li.cur > ul { display: block; }
#side .grp { margin: 16px 8px 4px; color: var(--accent); font-size: 11.5px; text-transform: uppercase; letter-spacing: .06em; font-weight: 700; }
#side .grp a { color: inherit; padding: 0; }
#side .grp a:hover { background: none; }
#scrim { display: none; position: fixed; inset: 0; background: rgba(0,0,0,.45); z-index: 15; }
#toTop { position: fixed; right: 18px; bottom: 18px; z-index: 6; opacity: 0; pointer-events: none; transition: opacity .2s; }
#toTop.show { opacity: 1; pointer-events: auto; }
@media (min-width: 1101px) {
  body.has-side main { margin-left: max(300px, calc((100vw - 860px) / 2)); }
  #menuBtn { display: none; }
}
@media (max-width: 1100px) {
  #side { transform: translateX(-100%); transition: transform .2s; box-shadow: 0 0 30px rgba(0,0,0,.5); }
  body.side-open #side { transform: none; }
  body.side-open #scrim { display: block; }
}
@media (max-width: 640px) { .sec-body { padding: 0 12px 14px; } .sub-body { padding-left: 10px; } table { display: block; overflow-x: auto; } }
@media print {
  #side, #tools, #toTop, #scrim, .anchor { display: none !important; }
  body.has-side main { margin: 0 auto; }
  .sec-body, .sub-body { display: block !important; }
  .tog::before { display: none; }
  section.sec { border: 0; background: none; }
}
'''

JS = r'''
(function () {
  'use strict';
  var main = document.querySelector('main');
  if (!main || document.getElementById('side')) return;
  var root = document.documentElement, body = document.body;
  var subClosed = body.getAttribute('data-sub') === 'closed';
  try { var th = localStorage.getItem('skrdoc-theme'); if (th) root.setAttribute('data-theme', th); } catch (e) {}

  var used = {};
  document.querySelectorAll('[id]').forEach(function (e) { used[e.id] = 1; });
  function slug(t) {
    var b = (t || 'section').toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '') || 'section', s = b, n = 2;
    while (used[s]) s = b + '-' + n++;
    used[s] = 1; return s;
  }

  // Group a heading and the siblings after it into <section class=cls>.
  function group(container, tag, cls, stop) {
    var kids = Array.prototype.slice.call(container.children), out = [];
    for (var i = 0; i < kids.length; i++) {
      if (kids[i].tagName !== tag) continue;
      var h = kids[i], sec = document.createElement('section'), bd = document.createElement('div');
      sec.className = cls; bd.className = cls + '-body';
      container.insertBefore(sec, h); sec.appendChild(h); sec.appendChild(bd);
      var j = i + 1;
      while (j < kids.length && kids[j].tagName !== tag && !(stop && stop(kids[j]))) bd.appendChild(kids[j++]);
      i = j - 1;
      if (!h.id) h.id = slug(h.textContent);
      var b = document.createElement('button'); b.className = 'tog'; b.type = 'button';
      while (h.firstChild) b.appendChild(h.firstChild);
      h.appendChild(b);
      var a = document.createElement('a'); a.className = 'anchor'; a.href = '#' + h.id; a.textContent = '#';
      a.title = 'Link to this section'; a.setAttribute('aria-label', 'Link to this section'); h.appendChild(a);
      b.addEventListener('click', (function (s) { return function () { setOpen(s, !s.classList.contains('open')); }; })(sec));
      out.push(sec);
    }
    return out;
  }
  function setOpen(s, on) {
    s.classList.toggle('open', on);
    s.firstElementChild.firstElementChild.setAttribute('aria-expanded', on ? 'true' : 'false');
  }

  var secs = group(main, 'H2', 'sec', function (e) { return e.tagName === 'H1' || e.classList.contains('part'); });
  var subs = [];
  secs.forEach(function (s) { subs = subs.concat(group(s.lastElementChild, 'H3', 'sub')); });
  secs.forEach(function (s) { setOpen(s, false); });
  subs.forEach(function (s) { setOpen(s, !subClosed); });

  // The old in-page contents list gives way to the sidebar.
  secs.forEach(function (s) {
    if (/^contents$/i.test(s.firstElementChild.textContent.replace('#', '').trim())) s.classList.add('side-hidden');
  });
  document.querySelectorAll('main > ul.toc').forEach(function (e) { e.classList.add('side-hidden'); });
  secs = secs.filter(function (s) { return !s.classList.contains('side-hidden'); });

  // Toolbar.
  var tools = document.createElement('div'); tools.id = 'tools';
  tools.innerHTML = '<button id="menuBtn" type="button">&#9776; Contents</button>' +
    '<input id="q" type="search" placeholder="Search this page  ( / )" aria-label="Search this page" autocomplete="off">' +
    '<button id="openAll" type="button">Expand all</button><button id="closeAll" type="button">Collapse all</button>' +
    '<button id="theme" type="button"></button><span id="hits" aria-live="polite"></span>';
  var firstSec = secs[0] || null;
  var anchorEl = main.querySelector('.part') || main.querySelector('ul.toc') || (firstSec);
  main.insertBefore(tools, anchorEl);

  // Sidebar.
  var side = document.createElement('nav'); side.id = 'side'; side.setAttribute('aria-label', 'Contents');
  var h1 = main.querySelector('h1'), title = h1 ? h1.childNodes[0].textContent.trim() : document.title;
  var vp = main.querySelector('.ver-player'), vr = main.querySelector('.ver-rec');
  var html = '<div class="ttl">' + title + ' ' + (/readme/i.test(document.title) ? 'README' : 'guide') + '</div>' +
    '<div class="ver">' + (vp ? 'version ' + vp.textContent : '') + (vr ? ' &#183; recorder ' + vr.textContent : '') + '</div><ul>';
  var links = [];
  Array.prototype.forEach.call(main.children, function (el) {
    if (el.classList.contains('part')) {
      var t = el.querySelector('h1'); t = t ? t.textContent.replace(/^Part\s*(\d+)\s*\W+\s*/, '$1 · ') : '';
      html += '<li class="grp"><a href="#' + el.id + '">' + t + '</a></li>';
    } else if (el.tagName === 'SECTION' && el.classList.contains('sec') && !el.classList.contains('side-hidden')) {
      var h = el.firstElementChild;
      html += '<li><a href="#' + h.id + '">' + h.firstElementChild.textContent + '</a>';
      var ss = el.lastElementChild.querySelectorAll(':scope > section.sub > h3');
      if (ss.length) {
        html += '<ul>';
        ss.forEach(function (x) { html += '<li><a href="#' + x.id + '">' + x.firstElementChild.textContent + '</a></li>'; });
        html += '</ul>';
      }
      html += '</li>';
    }
  });
  side.innerHTML = html + '</ul>';
  body.insertBefore(side, body.firstChild);
  var scrim = document.createElement('div'); scrim.id = 'scrim'; body.appendChild(scrim);
  var top = document.createElement('button'); top.id = 'toTop'; top.type = 'button'; top.textContent = '↑ Top';
  body.appendChild(top);
  body.classList.add('has-side');
  links = Array.prototype.slice.call(side.querySelectorAll('a'));

  function openTo(el) {
    for (var p = el; p && p !== main; p = p.parentElement)
      if (p.tagName === 'SECTION') setOpen(p, true);
    if (el.tagName === 'H2' || el.tagName === 'H3') setOpen(el.parentElement, true);
  }
  function go(id, smooth) {
    var el = document.getElementById(id);
    if (!el) return;
    openTo(el);
    el.scrollIntoView({ behavior: smooth ? 'smooth' : 'auto', block: 'start' });
  }
  document.addEventListener('click', function (e) {
    var a = e.target.closest && e.target.closest('a[href^="#"]');
    if (!a) return;
    var id = decodeURIComponent(a.getAttribute('href').slice(1));
    if (!document.getElementById(id)) return;
    e.preventDefault();
    body.classList.remove('side-open');
    go(id, true);
    try { history.replaceState(null, '', '#' + id); } catch (x) {}
  });
  window.addEventListener('hashchange', function () { go(decodeURIComponent(location.hash.slice(1)), true); });

  // Sidebar follows the reader.
  var heads = Array.prototype.slice.call(main.querySelectorAll('section.sec > h2, section.sub > h3, .part'));
  var ticking = false;
  function spy() {
    ticking = false;
    var cur = null;
    for (var i = 0; i < heads.length; i++) {
      var h = heads[i];
      if (!h.offsetParent) continue;
      if (h.getBoundingClientRect().top < 110) cur = h; else break;
    }
    links.forEach(function (a) { a.classList.remove('active'); });
    side.querySelectorAll('li.cur').forEach(function (l) { l.classList.remove('cur'); });
    if (cur) {
      var a = side.querySelector('a[href="#' + cur.id + '"]');
      if (a) {
        a.classList.add('active');
        var li = a.closest('#side > ul > li') || a.parentElement;
        li.classList.add('cur');
        var r = a.getBoundingClientRect(), sr = side.getBoundingClientRect();
        if (r.top < sr.top + 40 || r.bottom > sr.bottom - 40) side.scrollTop += r.top - sr.top - sr.height / 3;
      }
    }
    top.classList.toggle('show', window.scrollY > 600);
  }
  window.addEventListener('scroll', function () { if (!ticking) { ticking = true; requestAnimationFrame(spy); } }, { passive: true });

  // Buttons.
  document.getElementById('menuBtn').onclick = function () { body.classList.toggle('side-open'); };
  scrim.onclick = function () { body.classList.remove('side-open'); };
  document.getElementById('openAll').onclick = function () { secs.concat(subs).forEach(function (s) { setOpen(s, true); }); spy(); };
  document.getElementById('closeAll').onclick = function () { secs.concat(subs).forEach(function (s) { setOpen(s, false); }); spy(); };
  top.onclick = function () { window.scrollTo({ top: 0, behavior: 'smooth' }); };
  var themeBtn = document.getElementById('theme');
  function themeLabel() { themeBtn.textContent = root.getAttribute('data-theme') === 'light' ? 'Dark' : 'Light'; }
  themeBtn.onclick = function () {
    var t = root.getAttribute('data-theme') === 'light' ? 'dark' : 'light';
    root.setAttribute('data-theme', t); themeLabel();
    try { localStorage.setItem('skrdoc-theme', t); } catch (e) {}
  };
  themeLabel();

  // Search.
  var q = document.getElementById('q'), hits = document.getElementById('hits'), saved = null, marks = [], mi = -1, timer = 0;
  function clearMarks() {
    marks.forEach(function (m) { var p = m.parentNode; if (!p) return; p.replaceChild(document.createTextNode(m.textContent), m); p.normalize(); });
    marks = []; mi = -1;
  }
  function markIn(scope, term) {
    var w = document.createTreeWalker(scope, NodeFilter.SHOW_TEXT, {
      acceptNode: function (n) { return n.parentNode.closest('script,style,button.tog,.anchor') ? NodeFilter.FILTER_REJECT : NodeFilter.FILTER_ACCEPT; }
    }), nodes = [], n;
    while ((n = w.nextNode())) nodes.push(n);
    nodes.forEach(function (node) {
      var t = node.nodeValue, lo = t.toLowerCase(), i = lo.indexOf(term);
      if (i < 0 || marks.length > 400) return;
      var frag = document.createDocumentFragment(), last = 0;
      while (i >= 0) {
        frag.appendChild(document.createTextNode(t.slice(last, i)));
        var m = document.createElement('mark'); m.className = 'hit'; m.textContent = t.slice(i, i + term.length);
        frag.appendChild(m); marks.push(m);
        last = i + term.length; i = lo.indexOf(term, last);
      }
      frag.appendChild(document.createTextNode(t.slice(last)));
      node.parentNode.replaceChild(frag, node);
    });
  }
  function search() {
    clearMarks();
    var term = q.value.trim().toLowerCase(), all = secs.concat(subs);
    if (!term) {
      all.forEach(function (s) { s.classList.remove('nomatch'); });
      if (saved) { all.forEach(function (s, i) { setOpen(s, saved[i]); }); saved = null; }
      hits.textContent = ''; spy(); return;
    }
    if (!saved) saved = all.map(function (s) { return s.classList.contains('open'); });
    var nsec = 0;
    secs.forEach(function (s) {
      var hit = s.textContent.toLowerCase().indexOf(term) >= 0;
      s.classList.toggle('nomatch', !hit); setOpen(s, hit);
      if (hit) nsec++;
    });
    subs.forEach(function (s) {
      var hit = s.textContent.toLowerCase().indexOf(term) >= 0;
      var headHit = s.closest('section.sec').firstElementChild.textContent.toLowerCase().indexOf(term) >= 0;
      s.classList.toggle('nomatch', !hit && !headHit); setOpen(s, hit);
    });
    secs.forEach(function (s) { if (!s.classList.contains('nomatch')) markIn(s, term); });
    hits.textContent = nsec ? (marks.length + (marks.length > 400 ? '+' : '') + ' matches in ' + nsec + ' section' + (nsec > 1 ? 's' : '') + ' — Enter for the next') : 'No matches';
    spy();
  }
  q.addEventListener('input', function () { clearTimeout(timer); timer = setTimeout(search, 160); });
  q.addEventListener('keydown', function (e) {
    if (e.key === 'Escape') { q.value = ''; search(); q.blur(); }
    if (e.key === 'Enter' && marks.length) {
      e.preventDefault();
      if (mi >= 0) marks[mi].classList.remove('cur');
      mi = (mi + (e.shiftKey ? marks.length - 1 : 1)) % marks.length;
      marks[mi].classList.add('cur');
      marks[mi].scrollIntoView({ block: 'center' });
    }
  });
  document.addEventListener('keydown', function (e) {
    if (e.key === '/' && document.activeElement !== q && !/INPUT|TEXTAREA/.test(document.activeElement.tagName)) { e.preventDefault(); q.focus(); }
  });

  // Start: open what the link points at, else the first section.
  var h = decodeURIComponent(location.hash.slice(1));
  if (h && document.getElementById(h)) setTimeout(function () { go(h, false); }, 0);
  else if (secs[0]) setOpen(secs[0], true);
  window.addEventListener('beforeprint', function () { secs.concat(subs).forEach(function (s) { setOpen(s, true); }); });
  spy();
})();
'''


def inject(path, sub_closed):
    raw = io.open(path, encoding='utf-8', newline='').read()
    nl = '\r\n' if '\r\n' in raw else '\n'
    s = re.sub(r'\s*<style id="dockit">.*?</style>', '', raw, flags=re.S)
    s = re.sub(r'\s*<script id="dockit">.*?</script>', '', s, flags=re.S)
    s = re.sub(r'<body[^>]*>', '<body data-sub="closed">' if sub_closed else '<body>', s, count=1)
    style = '<style id="dockit">' + CSS + '</style>'
    script = '<script id="dockit">' + JS + '</script>'
    i = s.index('</head>') if '</head>' in s else s.index('<body')
    s = s[:i] + style + nl + s[i:]
    i = s.rindex('</body>')
    s = s[:i] + script + nl + s[i:]
    s = re.sub(r'\r?\n', nl, s)
    io.open(path, 'w', encoding='utf-8', newline='').write(s)
    print('%s: skinned' % os.path.basename(path))


if __name__ == '__main__':
    for p, c in DOCS.items():
        if os.path.exists(p):
            inject(p, c)
