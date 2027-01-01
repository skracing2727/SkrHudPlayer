// Draws the overlay. Holds no settings: Studio pushes the race (static), the
// layout and the values (tick). With ?edit=TOKEN it also shows the handles.
//
// The same file runs in three places: in OBS (browser source, see-through), in Studio's Overlay tab (with
// ?edit=TOKEN) and out of sight for the picture inside the game (?game=1, core/ingame.py).
// Where the messages come from: core/overlayserver.py.
//
// Rules this page keeps:
//   it never saves anything, so a refresh cannot change a layout;
//   on the stream (no TOKEN) nothing is better than something wrong or empty: an element without data is hidden;
//   every text from a race or a layout goes through esc() before it becomes HTML.
//
// Short names: S = the race (static), L = the layout, T = the values now (tick; null = show nothing);
//   e = one element of the layout, o = e.opts, its own settings; b = what this page keeps for that element (b.el its
//   box, b.in the inside, b.h the HTML it shows now: only a change is written); c = one car's values in T.cars;
//   i or info = carInfo(): name, number, colour; rh = the height of one tower row in pixels;
//   t = seconds in the replay (rF2's session clock), S.green = the green light on that clock.
// Everything is laid out in 1920 x 1080; fit() scales the whole picture to the window, so it is sharp at any size.
'use strict';
const TOKEN = new URLSearchParams(location.search).get('edit');
const stage = document.getElementById('stage'), guides = document.getElementById('guides');
let S = null, L = null, T = null, scale = 1, drag = null;      // drag: editor, what is being moved: { id, d: edge, sx, sy: start, from, now: boxes by id }
const more = new Set();                               // editor: elements selected besides L.sel (Ctrl+click)
const els = {};                                       // element id -> b
if (TOKEN) document.body.classList.add('edit');

const esc = s => String(s == null ? '' : s).replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
// 95.123 -> 1:35.123; '' without a time. d: decimals
const lapTime = (s, d = 3) => { if (s == null) return ''; s = +s.toFixed(d); const m = Math.floor(s / 60); return m + ':' + (s - m * 60).toFixed(d).padStart(3 + d, '0'); };   // rounded first: never 1:60.0
// 75 -> 1:15, 3675 -> 1:01:15, with a minus before the green light
function clock(s, dec) {
  const neg = s < 0; s = Math.abs(s);
  s = dec ? +s.toFixed(dec) : Math.floor(s);          // rounded first: never 0:60.0
  const h = Math.floor(s / 3600), m = Math.floor(s % 3600 / 60), x = (s % 60).toFixed(dec);
  return (neg ? '-' : '') + (h ? h + ':' + String(m).padStart(2, '0') : m) + ':' + x.padStart(dec ? 3 + dec : 2, '0');
}
// g: ['t', seconds] or ['l', laps], as overlaydata.py makes it
const gapText = (g, d = 3) => !g ? '' : g[0] === 'l' ? '+' + g[1] + (g[1] > 1 ? ' LAPS' : ' LAP') : '+' + (+g[1].toFixed(d) >= 60 ? lapTime(g[1], d) : g[1].toFixed(d));
const PAL = ['#4fd3e0', '#e5484d', '#3b82f6', '#46c46a', '#f58a3c', '#b57bee', '#f2cf45', '#9aa7b8', '#1fb5a2', '#ff7eb6'];      // colour of a car without one of its own, by its slot
// name, number, letters and colour of a car. What the user typed in "Cars" (L.cars) goes before what Studio found (S)
function carInfo(id, at = T ? T.t : 0) {
  const c = S.cars[id] || { name: 'slot ' + id, veh: '', cls: '' }, k = (L.cars || {})[id] || {};
  const nm = (c.stints || []).reduce((n, s) => s[0] <= at ? s[1] : n, c.name);       // a shared car: who drives at that time
  // a driver who took another car: the one at that time. What the user typed (k) is of the last one's file, S.nums too
  const v = (c.cars || []).reduce((n, x) => !n || x[0] <= at ? x : n, null) || [0, c.veh, c.cls, c.grp], same = v[1] === c.veh;
  // a team tag like [ABC] is not a name: never the surname, never the three letters
  const tag = /\[[^\]]*\]/g, whole = nm.trim().split(/\s+/), own = whole.filter(x => x.replace(tag, '')), parts = own.length ? own : whole, sur = parts[parts.length - 1];
  const three = [...sur.replace(tag, '').replace(/[^\p{L}\p{N}]/gu, '') || sur].slice(0, 3).join('');
  return { full: nm, sur, ini: parts.length > 1 ? parts[0][0] + '. ' + sur : sur, tla: ((k.tlas || {})[nm] || three).toUpperCase(), num: same ? k.num || (S.nums || {})[id] || '' : v[4], cls: v[2], grp: v[3], col: same && k.col || PAL[id % PAL.length] };
}

// the tyre type
// the letter: S for 'Soft' and for 'S7M (Soft)', the number for a type without a name
const tyLet = n => n.startsWith('type ') ? n.slice(5) : (n.match(/soft|medium|hard|inter|wet|rain/i) || [n])[0][0].toUpperCase();
// a ring with the letter, in the colour of the type (col: from Studio, '' = not known); the full name shows under the mouse
const tyDot = (n, col) => '<span class="ty" style="color:' + esc(col || '#b9c0cc') + '" title="' + esc(n) + '">' + esc(tyLet(n)) + '</span>';
const tyreText = c => !c.tyre ? '' : tyDot(c.tyre[0], c.tyc[0]) + (c.tyre[0] === c.tyre[1] ? '' : tyDot(c.tyre[1], c.tyc[1]));
// one circle per wheel, in the colour of its type, for the car card
const typeDot = (c, i) => { const k = i < 2 ? 0 : 1, n = c.tyre ? c.tyre[k] : ''; return '<i class="wd" style="background:' + esc((c.tyc || [])[k] || '#b9c0cc') + '">' + esc(n ? tyLet(n) : '') + '</i>'; };
// Damage, laid out as TinyPedal's: a frame of 8 parts and the 4 wheels.
// rF2's order: front, front left, left, rear left, rear, rear right, right, front right.
// Boxes are [x, y, width, height] in the icon's own 40 x 60; c.dmg: overlaydata.damage().
const DENT = [[12, 0, 16, 5], [0, 0, 10, 18], [0, 20, 5, 20], [0, 42, 10, 18], [12, 55, 16, 5], [30, 42, 10, 18], [35, 20, 5, 20], [30, 0, 10, 18]];
const WHEEL = [[8, 8, 7, 14], [25, 8, 7, 14], [8, 38, 7, 14], [25, 38, 7, 14]];      // front left, front right, rear left, rear right: also the bits of off and flat
function dmgIcon(c, pct) {
  const m = c.dmg; if (!m) return '';
  const r = (b, f, x = '') => `<rect x="${b[0]}" y="${b[1]}" width="${b[2]}" height="${b[3]}" fill="${f}" ${x}/>`;
  const part = (b, i) => {                       // a corner is an L, so only the rim shows
    const f = ['rgba(255,255,255,.28)', '#f6c343', '#ff4b4b'][Math.min(2, m.d[i])];
    if (b[2] !== 10) return r(b, f);
    const left = b[0] === 0, top = b[1] === 0;
    return r([b[0], top ? 0 : 55, 10, 5], f) + r([left ? 0 : 35, top ? 5 : 42, 5, 13], f);
  };
  return '<svg class="dmg" viewBox="0 0 40 60">' + DENT.map(part).join('') + WHEEL.map((b, i) =>
    (m.off >> i & 1) || c.wheel.includes(i) ? r(b, 'none', 'stroke="#ff4b4b" stroke-width="1.5" stroke-dasharray="3 2"')
      : m.flat >> i & 1 ? r(b, '#ff4b4b') + `<path d="M${b[0]} ${b[1]}l7 14m0-14l-7 14" stroke="#fff" stroke-width="1.6"/>` : r(b, 'rgba(255,255,255,.55)')).join('') + (pct ? `<text x="20" y="30" fill="#fff" font-size="12" font-weight="700" text-anchor="middle" dominant-baseline="central" stroke="#111" stroke-width="2.5" paint-order="stroke">${m.body}%</text>` : '') + '</svg>';
}
// the class of a car, only in a race with more than one
const badge = (g, txt = '') => !S.noclass && (S.groups || {})[g] ? '<span class="bdg" style="background:' + esc(S.groups[g]) + '">' + esc(g) + txt + '</span>' : '';
// ------------------------------------------------------------- elements
// The tower's columns: id -> [title, what a cell shows (HTML)]. The function gets (car, carInfo, tower settings, row
// height, column width). A new column also needs a line in COLS of app/overlay_tab.py, or it cannot be switched on.
const COLS = {
  pos: ['P', c => c.pos == null ? '' : c.pos],
  bar: ['', (c, i) => '<i style="background:' + esc(i.col) + '"></i>'],
  num: ['NO', (c, i) => i.num ? '#' + esc(i.num) : ''],
  drv: ['DRIVER', (c, i, o) => (o.badge ? badge(i.grp) : '') + esc(i[o.names] || i.sur)],
  cls: ['CLASS', (c, i) => S.noclass ? '' : esc(i.grp || i.cls)],
  gap: ['GAP', (c, i, o) => c.pos === 1 ? '' : gapText(o.live ? c.lgap : c.gap, o.gapd)],
  int: ['INT', (c, i, o) => c.pos === 1 ? '' : gapText(o.live ? c.lint : c.int, o.gapd)],
  last: ['LAST', (c, i, o) => lapTime(c.last, o.lapd)],
  best: ['BEST', (c, i, o) => lapTime(c.best, o.lapd)],
  lap: ['LAP', c => c.lap],
  gain: ['+/-', c => !c.gain ? (c.gain === 0 ? '&ndash;' : '') : c.gain > 0 ? '<span class="up">&#9650;' + c.gain + '</span>' : '<span class="down">&#9660;' + -c.gain + '</span>'],
  stops: ['STOPS', c => c.stops || ''],
  still: ['STOPPED', c => c.still == null ? '' : c.still.toFixed(1)],
  lane: ['PIT LANE', c => c.lane == null ? '' : c.lane.toFixed(1)],
  pit: ['PIT', c => c.pit ? '<span class="pit">PIT' + (c.pit_t != null ? ' ' + c.pit_t.toFixed(1) : '') + '</span>' : ''],
  drs: ['DRS', c => c.drs ? '<span class="td s' + c.drs + '">DRS</span>' : ''],      // amber: in range, green: activated
  tyre: ['TYRE', c => tyreText(c)],
  stint: ['STINT', c => c.stint],
  dmg: ['DMG', c => c.dmg && (c.dmg.all < 100 || c.dmg.flat || c.dmg.off || c.dmg.d.some(x => x)) ? dmgIcon(c) : ''],      // only a damaged car
  dmgp: ['BODY %', c => c.dmg ? '<span style="color:' + (c.dmg.all > 99 ? 'inherit' : c.dmg.all > 60 ? '#f6c343' : '#ff5b5b') + '">' + c.dmg.all + '%</span>' : ''],
  wheel: ['WHEEL', c => c.wheel.length ? '<span class="whl">' + c.wheel.map(w => w ? 'FR' : 'FL').join(' ') + '</span>' : ''],
};
// The contract of an element, for a new one:
//   called by render() at every tick, message and move of the mouse, when visible(e) says yes. In the editor ALSO when it says
//   no (drawn faded), so the function must stand a race in which its data is missing. S and T are there, never null.
//   what it may keep in b: b.h = the HTML it wrote last, b.fit = measured widths, b.key or b.k = what a drawing was made from.
//   on('static') clears b.h and b.fit for the same race, and throws the whole b away for another race.
//   a fault in it hides only this element (on the stream) or frames it in red (editor).
// One function per element type, (b, e): e has the place it is drawn at, also while it is being dragged. Called at
// every tick, 10 times a second: what is dear to draw keeps what it drew (b.h, b.key) and stops when nothing changed.
const DRAW = {
  title: (b, e) => { b.in.innerHTML = '<b class="acc">' + esc(e.opts.text) + '</b>'; },
  text: (b, e) => { b.in.innerHTML = '<span>' + esc(e.opts.text) + '</span>'; },
  logo: (b, e) => {
    // only when the picture or its setting changes: a new image each tick would blink
    const k = e.opts.file + '|' + e.opts.keep; if (b.k === k) return; b.k = k;
    b.in.className = 'in logo';
    const im = new Image(); im.alt = ''; im.style.objectFit = e.opts.keep ? 'contain' : 'fill';
    im.onerror = () => { b.in.textContent = TOKEN ? 'picture missing' : ''; };
    im.src = '/logo/' + encodeURIComponent(e.opts.file); b.in.replaceChildren(im);
  },
  lap: (b, e) => {
    const n = e.opts.total ? Math.min(T.lap, e.opts.total) : T.lap;
    b.in.innerHTML = '<span class="dim">LAP</span><b>' + (n == null ? '' : n) + (e.opts.total ? ' / ' + e.opts.total : '') + '</b>';
  },
  clock: (b, e) => { b.in.innerHTML = '<b>' + clock(T.race, e.opts.dec) + '</b>'; },
  track: (b, e) => {
    let h = '<b>' + esc(e.opts.text || S.track) + '</b>';
    if (e.opts.len && S.lap) h += '<span class="dim">' + Math.round(S.lap).toLocaleString('en-GB') + ' m</span>';
    if (e.opts.sectors) h += (S.sectors || []).map((s, i) => '<span class="chip">S' + (i + 1) + ' ' + Math.round(s) + ' m</span>').join('');
    b.in.innerHTML = h;
  },
  grid: drawGrid, result: drawResult, tower: drawTower, map: drawMap, card: drawCard, timeline: drawTimeline, log: drawLog, comment: drawComment, radar: drawRadar, pits: drawPits, lights: drawLights,
  flag: (b, e) => {
    // in the editor sector 1 is made up, to place the box; visible() decides if it shows
    const f = T.flag.length ? T.flag : TOKEN ? ['1'] : [];
    b.in.innerHTML = '<b>' + esc(e.opts.text) + (e.opts.sector ? ' SECTOR ' + f.join(' + ') : '') + '</b>';
  },
};
const bar = (v, col) => '<span class="br"><i style="width:' + v + '%;background:' + col + '"></i></span>';
// throttle, brake and speed: smooth, drawn at every picture between the values that come in.
// A tenth of a second later than the game: the next value has to be there first
// each: from -> to, the values now shown and wanted; t0, dur: when the last value came and how long to take (ms)
const PED = Object.fromEntries(['th', 'br', 'v'].map(k => [k, { from: 0, to: 0, now: 0, t0: 0, dur: 100, car: null }]));
function pedal(k, v) {
  const p = PED[k], t = performance.now();
  v = +v || 0;
  if (p.car !== T.focus) { Object.assign(p, { at: T.t, car: T.focus, from: v, to: v, now: v, t0: t, dur: 100 }); return; }      // another car on camera: its own value at once, not a way from the one before
  const step = T.t - p.at; p.at = T.t;
  if (step < -.05 || step > 1) { Object.assign(p, { from: v, to: v, now: v, t0: t, dur: 100 }); return; }      // a jump in the replay
  if (v === p.to) return;
  p.dur = Math.max(33, Math.min(150, t - p.t0));          // as long as the last value took to come
  p.from = p.now; p.to = v; p.t0 = t;
}
(function pedals() {
  const t = performance.now();
  for (const k in PED) {
    const p = PED[k], f = Math.min(1, (t - p.t0) / p.dur);
    p.now = p.from + (p.to - p.from) * f;
    if (p.now === p.drawn) continue;                   // drawn: not what now was before, or a jump would never be drawn
    p.drawn = p.now;
    if (k === 'v') { const s = String(Math.round(p.now)); for (const i of document.querySelectorAll('.pv')) if (i.textContent !== s) i.textContent = s; }
    else for (const i of document.querySelectorAll('.p' + k + ' i')) i.style.width = p.now.toFixed(1) + '%';
  }
  requestAnimationFrame(pedals);
})();
// The car on camera: driver, speed, gear, pedals, DRS, tyre types, damage. T.drv is about this car only.
function drawCard(b, e) {
  const c = T.cars.find(x => x.id === T.focus), o = e.opts;
  b.in.className = 'in card';
  if (!c) { b.in.innerHTML = ''; return; }
  const i = carInfo(c.id), d = T.drv, out = [];
  if (d && o.speed) { pedal('v', d.v); out.push('<div class="big"><b class="pv">' + Math.round(PED.v.now) + '</b><small>km/h</small></div>'); }
  if (d && o.gear) out.push('<div class="big"><b>' + d.g + '</b><small>gear</small></div>');
  if (d && o.pedals) { pedal('th', d.th); pedal('br', d.br); out.push('<div class="col w"><span>THR ' + bar(PED.th.now, '#2ed573').replace('class="br"', 'class="br pth"') + '</span><span>BRK ' + bar(PED.br.now, '#ff5b5b').replace('class="br"', 'class="br pbr"') + '</span></div>'); }
  if (c.drs != null && o.drs !== false) out.push('<div class="drs s' + c.drs + '">DRS<small>' + ['&nbsp;', 'RANGE', 'ACTIVATED'][c.drs] + '</small></div>');      // null: a race without it
  if (c.tyre && o.circ) out.push('<div class="wr">' + [0, 1, 2, 3].map(n => typeDot(c, n)).join('') + '</div>');
  if (o.dmg) out.push(dmgIcon(c, o.dmgp));
  b.in.innerHTML = '<div class="ttl"><i style="background:' + esc(i.col) + '"></i><b>' + (c.pos ? 'P' + c.pos : '') + (i.num ? ' <span class="acc">#' + esc(i.num) + '</span>' : '') + ' ' + esc(i.full) + '</b>' + (c.cpos ? badge(i.grp, ' P' + c.cpos) : '') +
    (o.tyre && !(c.tyre && o.circ) ? tyreText(c) : '') +      // the circles say it too
    (c.pit && !Object.values(L.elements).some(x => x.type === 'pits' && visible(x)) ? COLS.pit[1](c) : '') + '</div><div class="row">' + out.join('') + '</div>';
}
// kind of event -> [colour, its word on the timeline and in the log]. A kind that is not here is never shown there.
// The same kinds are listed in EVENTS of app/overlay_tab.py (the ticks) and KEY of core/comments.py (the sentences).
const EV = { contact: ['#ff5b5b', 'CONTACT'], wall: ['#ff5b5b', 'WALL'], kerb: ['#d9a066', 'KERB'], 'wheel off': ['#ff4757', 'WHEEL LOST'], 'wing off': ['#ff4757', 'WING LOST'], finish: ['#f1f3f6', 'FINISH'], 'pit stop': ['#4fd3e0', 'PIT STOP'], 'driver change': ['#ffd166', 'DRIVER CHANGE'], 'off track': ['#f6a13c', 'OFF TRACK'], spin: ['#ff8c42', 'SPIN'], retired: ['#ff4757', 'OUT'], rejoined: ['#7bed9f', 'BACK IN'], slide: ['#e0b050', 'SLIDE'], 'close rejoin': ['#4fd3e0', 'REJOIN'], 'pit swap': ['#4fd3e0', 'PIT GAIN'], 'fastest lap': ['#b565f0', 'FASTEST LAP'], pass: ['#2ed573', 'PASS'], 'side by side': ['#7bed9f', 'SIDE BY SIDE'] };
const evOn = (o, x) => EV[x.kind] && o.kinds[x.kind] && (o.future || x.t <= T.t) && (!o.focus || x.car === T.focus || x.other === T.focus);
const who = (id, at) => { const i = carInfo(id, at); return i.num ? '#' + i.num : i.tla; };
function lapPos(t) {                                   // time -> laps of the leader, 1.0 = the green light
  const l = S.laps; let i = 0; while (i + 1 < l.length && l[i + 1] <= t) i++;
  const a = l[i], b = i + 1 < l.length ? l[i + 1] : a + (i ? a - l[i - 1] : 100);
  return i + 1 + Math.min(1, (t - a) / (b - a));
}
// How wide a bold text is in an element, in px: of a text that is there but not seen, so with its very font. A canvas does not know the
// narrow letters (font-stretch), and a guess for each letter let long words run into the next label. Where nothing can be measured: a guess.
const inked = new Map();
let inkWas = 0;
// Did the letters get another width since the last time? On a 200 % screen the page is first drawn with letters twice as large as they should be, and a
// picture that does not change stays so (seen 1 January 2027, in the editor). Then all is measured and drawn again.
function inkMoved(el) {
  let w = 0;
  try { const t = el.parentNode.querySelector('.ruler text'); t.setAttribute('font-size', 20); t.textContent = ''; t.textContent = 'CONTACT'; w = t.getComputedTextLength(); } catch (_) { /* not measured yet, or no browser */ }
  if (!(w > 0) || Math.abs(w - inkWas) < .5) return false;
  inkWas = w; inked.clear();
  for (const b of Object.values(els)) b.h = null;
  return true;
}
function boldWidth(s, px, el) {
  const key = L.font + px + s;
  if (inked.has(key)) return inked.get(key);
  let w = 0;
  try {
    const home = el.parentNode;
    let t = home.querySelector('.ruler text');
    if (!t) { home.insertAdjacentHTML('beforeend', '<svg class="ruler"><text font-weight="700"></text></svg>'); t = home.querySelector('.ruler text'); }
    t.setAttribute('font-size', px); t.textContent = s; w = t.getComputedTextLength();
  } catch (_) { /* no browser, as in the test */ }
  if (!(w > 0)) return s.length * px * .56;
  if (inked.size > 5000) inked.clear();
  inked.set(key, w);
  return w;
}
// The rows of labels of the timeline: y = where the line is, side = for each row [its top, above (-1) or below (1)], the nearest to the line first.
// Labels stand on both sides of the line: as many rows as fit, 3 a side at most.
function timelineRows(h, fs, labels) {
  const row = fs * 1.5, gap = 15, n = labels ? Math.max(1, Math.min(6, Math.floor((h - 2 * gap - 2) / row))) : 0, up = Math.ceil(n / 2);
  const y = (h - n * row - 2 * gap) / 2 + up * row + gap, side = [];
  for (let i = 0; i < n; i++) { const k = i >> 1; side.push(i % 2 ? [y + gap + k * row + row - fs * 1.35, 1] : [y - gap - (k + 1) * row, -1]); }
  return { y, side };
}
// The race as a line of laps with a dot per event. It moves along: now is at 85 % of the width, or in the middle when
// what is still to come is shown too (not at the start and the end of the race: there the line stands still).
function drawTimeline(b, e) {
  if (inkMoved(b.in)) b.h = null;
  const o = e.opts, now = lapPos(T.t), n = o.laps, lo = Math.max(1, Math.min(now - n * (o.future ? .5 : .85), S.laps.length + 1 - n)), hi = lo + n;
  // X: laps -> pixels; y: the line's height
  const pad = 24, X = l => pad + (l - lo) / n * (e.w - 2 * pad), { y, side } = timelineRows(e.h, e.fs, o.labels), parts = [], dots = [], tags = [];
  parts.push(`<line x1="${pad}" x2="${e.w - pad}" y1="${y}" y2="${y}" stroke="#fff" stroke-opacity=".2" stroke-width="8"/><line x1="${pad}" x2="${X(Math.max(lo, Math.min(hi, now)))}" y1="${y}" y2="${y}" stroke="#fff" stroke-opacity=".6" stroke-width="8"/>`);
  // the number of a lap stands on the line, so that both sides are free for the labels
  for (let l = Math.ceil(lo); l <= hi; l++) if (l <= S.laps.length) {
    const w = boldWidth('L' + l, e.fs, b.in) + 10;
    parts.push(`<rect x="${X(l) - w / 2}" y="${y - e.fs * .7}" width="${w}" height="${e.fs * 1.4}" rx="4" fill="${esc(e.bg)}"/><text x="${X(l)}" y="${y}" fill="${esc(e.fg)}" opacity=".8" font-size="${e.fs}" font-weight="700" text-anchor="middle" dominant-baseline="central">L${l}</text>`);
  }
  // each label in the first row where it does not touch the one before it (ends = how far a row is used)
  const ends = side.map(() => -1e9);
  for (const x of S.events) {
    if (!evOn(o, x)) continue;
    const p = lapPos(x.t); if (p < lo || p > hi) continue;
    const px = X(p), [col, name] = EV[x.kind];
    dots.push(`<circle cx="${px}" cy="${y}" r="7" fill="${col}" stroke="#111" stroke-width="2"/>`);
    if (!o.labels) continue;
    const pass = x.kind === 'pass', nm = id => o.names === 'num' ? who(id, x.t) : carInfo(id, x.t).tla;      // a car without a number: its letters
    const txt = name + ' ' + nm(x.car) + (x.other != null ? (pass ? ' > ' : ' / ') + nm(x.other) : ''), w = boldWidth(txt, e.fs, b.in) + 14, h = e.fs * 1.35;
    const left = Math.max(2, Math.min(e.w - w - 2, px - w / 2)), r = ends.findIndex(v => v < left - 4);
    if (r < 0) continue;                                 // no room: the dot stays
    ends[r] = left + w; const [ty, way] = side[r];
    parts.push(`<line x1="${px}" x2="${px}" y1="${way < 0 ? ty + h : ty}" y2="${y + way * 7}" stroke="${col}" stroke-width="2"/>`);      // all of them under all labels: one can pass a row
    tags.push(`<rect x="${left}" y="${ty}" width="${w}" height="${h}" rx="4" fill="${esc(e.bg)}" stroke="${col}" stroke-width="1.5"/><text x="${left + w / 2}" y="${ty + e.fs * .7}" fill="${col}" font-size="${e.fs}" font-weight="700" text-anchor="middle" dominant-baseline="central">${esc(txt)}</text>`);
  }
  const h = '<svg>' + parts.concat(tags, dots).join('') + '</svg>';
  if (b.h !== h) b.in.innerHTML = b.h = h;
}
// Which comment is up when, worked out for the whole race at once, so it is the
// same however you jump through the replay. Each stays up at least o.hold
// seconds. Where there is no time for all, the more important one is shown and
// the others are left out; your own words always go first.
// How: the most important comment is placed first, at its own time (o.before s before the event). Each further one goes there too, or, where
// it would touch one that is placed, to the first free time after that; if it could then not stay o.hold s before o.after s past
// its event are over, it is left out. Example with before 2, after 6, hold 5: a pass for P1 at 100 s stands from 98. A contact at 103 wants
// 101, gets 103 and may start until 104: shown. A contact at 101 would also get 103, but may start until 102: left out.
// RANK: higher = more important. Why just these numbers: reason not found
const RANK = { 'wheel off': 8, 'wing off': 8, wall: 7, contact: 6, start: 6, retired: 7, rejoined: 5, 'fastest lap': 5, 'pit stop': 4, 'driver change': 4, 'off track': 3, spin: 5, 'close rejoin': 5, 'pit swap': 4, slide: 2, kerb: 2, pass: 2, 'side by side': 2 };
const rank = x => x.own ? 10 : x.kind === 'pass' && /for P1(?!\d)/.test(x.say) ? 9 : RANK[x.kind] || 1;
let plan = { of: null, key: '', list: [] };
const LATE = 5;                                        // a finish card ("late"): up about 5 s before the line, as the car comes down the main straight (user 21 Dec)
function comments(o) {
  const key = JSON.stringify([o.before, o.after, o.hold, o.only, o.kinds, o.focus && T.focus]);
  // kept until the race, the settings or (with "only the car on camera") the car change
  if (plan.of === S.comments && plan.key === key) return plan.list;
  // S.comments: core/comments.py. wait = an event the user has not confirmed: only in its own clip. a, b: from, until
  const hold = Math.min(o.hold ?? 5, o.before + o.after), list = [];
  const want = (S.comments || []).filter(x => x.own || !x.wait &&  !(o.only || !o.kinds[x.kind] || (o.focus && x.car != null && x.car !== T.focus && x.other !== T.focus)));
  for (const x of [...want].sort((p, q) => rank(q) - rank(p) || p.t - q.t)) {
    const last = Math.max(x.late ? x.t - LATE : -1e9, x.t + o.after - hold);          // it may start late, if it still gets its time
    let a = x.late ? x.t - LATE : x.t - o.before;      // the finish: LATE s before the line
    for (const y of list) if (a < y.a + hold && a + hold > y.a) a = y.a + hold;       // list is in time order
    if (a > last + 1e-6) continue;
    list.push({ x, a }); list.sort((p, q) => p.a - q.a);
  }
  // each stays until o.after seconds past its event, or until the next one starts
  list.forEach((y, i) => { y.b = Math.min(y.x.t + o.after, i + 1 < list.length ? list[i + 1].a : 1e9); });
  plan = { of: S.comments, key, list };
  return list;
}
// A clip is playing: the comment on the event on screen, or nothing. clip is
// [[from, [time, kind, car, other, part]], ...]; camera and comment change together. part: 'in' or 'out' = the first or second
// clip of a pit stop, else null. After a jump clip is new at once and T.t old until rF2's clock follows.
function clipComment(o, clip) {
  // the part of the clip that is on now; .05 s: the clock can be a little short of the cut (why .05: reason not found)
  const [t, kind, car, other, part] = (clip.filter(c => c[0] <= T.t + .05).pop() || clip[0])[1];
  const same = x => x.kind === kind && x.car === car && (x.other ?? null) === (other ?? null);
  const l = (S.comments || []).filter(x => same(x) && (Math.abs(x.t - t) < .02 || (kind === 'pit stop' && x.told && x.t > t && x.t <= T.t)));
  let x = l.pop();                                     // a stop: how it went, once the car is out
  if (part === 'out') x = (S.comments || []).find(y => same(y) && y.told && y.t > t) || x;       // the clip of it rejoining: all of it at once
  if (x && x.late && T.t < x.t - LATE) return null;    // who wins: not before LATE s before the line
  return x && (x.own || (!o.only && o.kinds[x.kind])) ? x : null;
}
// more than one card in a clip: each from its own time on
const cardNow = x => { const c = x && (x.cards || []).filter(c => c[0] <= T.t + .05).pop(); return c ? { ...x, own: c[1], alt: c[2] || '' } : x; };
// main.py (_card) chooses in the same way for the Card column of the Events tab: change both
const commentNow = o => T.clip ? cardNow(clipComment(o, T.clip)) : (comments(o).find(y => y.a <= T.t && T.t < y.b) || {}).x || null;
function drawComment(b, e) {
  const o = e.opts, x = commentNow(o);
  let txt = 'Comment bar: nothing to say at this moment', alt = '', code = '', col = '#8b93a1';      // only the editor gets to show this
  if (x) {
    col = (EV[x.kind] || [e.acc])[0]; txt = x.own || x.say; alt = x.own ? x.alt : '';
    // roll (0 to 100) and pick are drawn once by Studio, so the same event has the same joke at every replay
    if (!x.own && o.jokes && x.joke && x.roll < o.share) {
      const all = Object.keys(x.joke).filter(c => c !== 'en');
      code = o.lang === 'none' ? '' : o.lang === 'random' ? all[x.pick % all.length] || '' : o.lang;
      txt = x.joke.en; alt = x.joke[code] || '';
    }
  }
  const h = '<i style="background:' + col + '"></i><div><b>' + esc(txt) + '</b>' + (alt ? '<em>' + (code ? '<u>' + esc(code.toUpperCase()) + '</u>' : '') + esc(alt) + '</em>' : '') + '</div>';
  const key = [h, e.w, e.h, e.fs, L.font].join('|');
  if (b.h === key) return;
  b.h = key; b.in.className = 'in say'; b.in.innerHTML = h;
  const t = b.in.lastChild;                            // long text: smaller, until it fits the box
  for (let f = e.fs; f > 8; f *= .94) { t.style.fontSize = f + 'px'; if (t.offsetHeight <= e.h - 6) break; }
}
// the events up to now that the log's own ticks allow; drawLog shows the last ones, the newest on top
const logList = o => S.events.filter(x => x.t <= T.t && EV[x.kind] && o.kinds[x.kind] && (!o.focus || x.car === T.focus || x.other === T.focus));
function drawLog(b, e) {
  const o = e.opts, list = logList(o).slice(-o.rows).reverse(), rh = e.h / o.rows;
  b.in.className = 'in log';
  const h = list.map(x => {
    const [col, name] = EV[x.kind], i = carInfo(x.car, x.t), j = x.other != null ? carInfo(x.other, x.t) : null;
    const txt = x.kind === 'pass' ? i.sur + ' passes ' + j.sur + (x.place ? ' for P' + x.place : '') : i.sur + (j ? ' / ' + j.sur : '') + (x.time ? '  ' + lapTime(x.time) : '') + (x.stop && x.stop[0] <= T.t ? '  ' + x.stop[1] : '');
    return '<div style="height:' + rh + 'px;border-left:5px solid ' + col + '"><span class="dim">L' + x.lap + '&nbsp; ' + esc(x.clock.split('.')[0]) + '</span><b style="color:' + col + '">' + name + '</b><span>' + esc(txt) + '</span></div>';
  }).join('') || '<div style="height:' + rh + 'px"><span class="dim">Event log: nothing has happened yet</span></div>';
  if (b.h === h) return;
  b.in.innerHTML = b.h = h;
  for (const r of b.in.children) for (let f = .95, x = r.lastChild; r.scrollWidth > r.clientWidth && f > .5; f -= .05) x.style.fontSize = f + 'em';      // too long: smaller, until it fits
}
// Columns "in turns" share one place, as wide as the widest of them: each shows
// for o.each seconds, then none for o.rest seconds. -1 = none now.
// By the PC's clock, not the replay's: also in a paused replay the columns take their turns.
function turnNow(o) {
  const n = o.cols.filter(c => c.on && c.turn).length; if (!n) return -1;
  const each = Math.max(1, o.each || 10), i = Math.floor(Date.now() / 1000 % (n * each + (o.rest || 0)) / each);
  return i < n ? i : -1;
}
// Columns as wide as what is in them (o.fit): measured as it is drawn. They only
// grow during a race, so the tower does not jump. A column set by hand keeps its width.
// on: the columns shown. Every text not seen before is drawn once in a hidden box (b.ruler) and measured there;
// b.wide keeps the widest per column, b.known the texts already measured.
function fitCols(b, e, on) {
  const o = e.opts, rh = e.h / (o.rows + (o.head ? 1 : 0));
  // another race, letter size or setting: start again from nothing
  const key = JSON.stringify([e.fs, rh, L.font, S.track, S.green, o.names, o.badge, o.head, o.gapd, o.lapd, o.live]);
  if (b.fitKey !== key) { b.fitKey = key; b.wide = {}; b.known = new Set(); }
  if (!b.ruler) { b.ruler = document.createElement('div'); b.ruler.className = 'ruler'; b.el.append(b.ruler); }
  const n = new Set(T.cars.map(x => carInfo(x.id).grp)).size;       // as drawTower: each class under its own title
  const classed = o.order === 'class' && Object.keys(S.groups || {}).length > 1 && n > 1 && o.rows >= 2 * n, ro = classed ? { ...o, badge: false } : o;
  const fresh = [], add = (c, cls, html) => { const k = c.id + cls + html; if (html !== '' && !b.known.has(k)) { b.known.add(k); fresh.push([c, cls, html]); } };
  const auto = on.filter(c => !c.hand && c.id !== 'swaps' && c.id !== 'bar');      // hand: the user set its width; the other two have no text to measure
  for (const c of auto) {
    if (o.head) add(c, 'head', COLS[c.id][0]);
    if (c.id === 'gap' || c.id === 'int') add(c, '', gapText(['', 88.8], o.gapd));        // room for a usual gap from the start
    for (const x of T.cars) add(c, '', String(COLS[c.id][1](classed ? { ...x, pos: x.pos == null ? null : x.cpos, gap: x.cgap, int: x.cint, lgap: x.clgap, lint: x.clint, gain: x.cgain } : x, carInfo(x.id), ro, rh, c.w) ?? ''));
  }
  if (fresh.length) {
    b.ruler.innerHTML = fresh.map(([c, cls, h]) => '<div class="rl ' + cls + '"><div class="tc c-' + c.id + '">' + h + '</div></div>').join('');
    fresh.forEach(([c], i) => { b.wide[c.id] = Math.max(b.wide[c.id] || 0, Math.ceil(b.ruler.children[i].firstChild.offsetWidth) + 2); });
    b.ruler.innerHTML = '';
  }
  return on.map(c => auto.includes(c) ? { ...c, w: b.wide[c.id] || c.w } : c);
}
// The timing tower. on = columns shown, sum = their widths together (layout pixels), W = the width they get, slot = the
// one place all "in turns" columns share, turn = which of them is on (-1: none), shut = how much of the box is not
// used now (%). A row is one div per car that stays: only its top changes when places change, so it slides (overlay.css).
function drawTower(b, e) {
  const o = e.opts, shown = o.cols.filter(c => c.on && (c.id !== 'drs' || T.cars.some(x => x.drs != null))), on = o.fit ? fitCols(b, e, shown) : shown, turns = on.filter(c => c.turn), slot = Math.max(0, ...turns.map(c => c.w));
  const sum = on.reduce((a, c) => a + (c.turn ? 0 : c.w), slot) || 1, turn = b.turn = turnNow(o);
  const cols = on.filter(c => !c.turn || c === turns[0]).map(c => !c.turn ? c : turn < 0 ? { id: '', al: 'l', w: slot } : { ...turns[turn], w: slot });
  const W = o.fit ? sum : e.w, box = Math.max(W, e.w), shut = 100 - 100 * W / box * (cols.length > 1 && cols[cols.length - 1].id === '' ? 1 - slot / sum : 1);
  b.el.style.width = box + 'px';       // nothing in the last place: the tower gets narrower
  const head = o.head ? 1 : 0, rh = e.h / (o.rows + head);
  // --- which cars: need() puts the car on camera on the last row when it would fall off
  let cars = T.cars.filter(c => c.pos != null || o.gone), show;
  const f = cars.find(c => c.id === T.focus), need = n => (l => { if (o.watched && f && !l.includes(f) && l.length && n.includes(f)) l[l.length - 1] = f; return l; });
  const grp = c => carInfo(c.id).grp, names = o.order === 'class' && Object.keys(S.groups || {}).length > 1 ? [...new Set(cars.map(grp))] : [];
  if (names.length > 1 && o.rows >= 2 * names.length) {      // each class under its own title, with its own places and gaps
    const sets = names.map(n => cars.filter(c => grp(c) === n)), left = sets.map(() => 0);
    // the rows left after the titles, one by one to each class in turn, so every class gets its first cars
    for (let k = o.rows - names.length, go = true; k > 0 && go;) { go = false; sets.forEach((s, i) => { if (k > 0 && left[i] < s.length) { left[i]++; k--; go = true; } }); }
    show = sets.flatMap((s, i) => [{ title: names[i] }, ...need(s)(s.slice(0, left[i])).map(c => ({ ...c, pos: c.pos == null ? null : c.cpos, gap: c.cgap, int: c.cint, lgap: c.clgap, lint: c.clint, gain: c.cgain }))]);
  } else show = need(cars)(cars.slice(0, o.rows));
  // --- draw: put() makes or changes the row called key; rows not put this time are taken away at the end
  if (!b.rows) { b.in.remove(); b.tw = document.createElement('div'); b.tw.className = 'tw'; b.el.append(b.tw); b.rows = {}; }
  b.tw.style.right = b.el.firstChild.style.right = shut + '%';
  const line = cells => cols.map((c, i) => '<div class="tc c-' + c.id + ' ' + c.al + '" style="width:' + (W * c.w / sum) + 'px">' + cells[i] + '</div>').join('');
  const put = (key, cls, top, html) => {
    let r = b.rows[key];
    if (!r) { r = b.rows[key] = document.createElement('div'); b.tw.append(r); r._h = null; }
    if (r.className !== cls) r.className = cls;
    r.style.top = top + 'px'; r.style.height = rh + 'px'; r._on = true;
    if (r._h !== html) r.innerHTML = r._h = html;
  };
  for (const r of Object.values(b.rows)) r._on = false;
  if (head) put('head', 'tr head', 0, line(cols.map(c => c.id ? COLS[c.id][0] : '')));
  const ro = show.some(c => c.title) ? { ...o, badge: false } : o;      // the class is in the title above them already
  show.forEach((c, i) => {
    if (c.title) return put('class ' + c.title, 'tr cls', (i + head) * rh, badge(c.title));
    const info = carInfo(c.id);
    put(c.id, 'tr' + (c.id === T.focus && o.mark ? ' focus' : '') + (c.pos == null ? ' gone' : ''), (i + head) * rh, line(cols.map(k => k.id ? COLS[k.id][1](c, info, ro, rh, W * k.w / sum) : '')));
  });
  for (const [k, r] of Object.entries(b.rows)) if (!r._on) { r.remove(); delete b.rows[k]; }
}
// ---------------------------------------------------------- pit timeline
// The stops of the car on camera up to now: shown while it is in the pit lane and a little after.
// p: one stop from overlaydata.pit_line (a = into the pit lane, box = stands still, go = drives off, out = on the track).
// Where the end of the pit lane is not known it counts as 30 s after driving off.
function pitNow(o, car = T.focus, t = T.t) {
  const all = ((S.pits || {})[car] || []).filter(p => p.a <= t), p = all[all.length - 1];
  return p && t <= (p.out == null ? (p.go == null ? 1e9 : p.go + 30) : p.out) + o.stay ? { car, t, all } : null;
}
function pitSample(o) {                               // editor only: something to place the box by
  const car = [T.focus, ...Object.keys(S.pits || {})].find(c => ((S.pits || {})[c] || []).some(p => p.out != null)); if (car == null) return null;
  const l = S.pits[car].filter(p => p.out != null); return pitNow(o, car, l[l.length - 1].out + Math.min(5, o.stay));
}
function drawPits(b, e) {
  const o = e.opts, n = pitNow(o) || (TOKEN ? pitSample(o) : null);
  b.in.className = 'in pits';
  if (!n) { b.in.innerHTML = TOKEN ? '<span class="dim">Pit timeline: no stops in this race</span>' : ''; b.h = null; return; }
  const i = carInfo(n.car), t = n.t, last = n.all[n.all.length - 1], now = last.out == null || t < last.out;
  const sec = v => v < 100 ? v.toFixed(1) + ' s' : clock(v, 0), cell = (name, v) => '<span><small>' + name + '</small><b>' + v + '</b></span>';
  // one block for each stint and one for each stop, counting up while it goes on.
  let from = S.green, h = '';
  n.all.forEach((p, k) => {
    const s = Math.max(0, p.a - from), still = t < p.box ? null : Math.min(t, p.go == null ? t : p.go) - p.box;
    h += '<div class="st"><small>STINT ' + (k + 1) + '</small><b>' + p.laps + (p.laps === 1 ? ' LAP' : ' LAPS') + '</b><small>' + clock(s, 0) + '</small></div>' +
      '<div class="ps' + (p === last && now ? ' now' : '') + '"><small class="hd">PIT STOP ' + (k + 1) + ' &middot; LAP ' + p.lap + '</small><div>' +
      (o.still ? cell('STOPPED', still == null ? '&ndash;' : sec(still)) : '') + cell('PIT LANE', sec(Math.min(t, p.out == null ? t : p.out) - p.a)) + '</div></div>';
    from = p.out == null ? t : p.out;
  });
  // the driver: only when the car card does not show it already
  const named = Object.values(L.elements).some(x => x.type === 'card' && visible(x));
  h = (named ? '' : '<div class="pt"><i style="background:' + esc(i.col) + '"></i><b>' + (i.num ? '#' + esc(i.num) + ' ' : '') + esc(i[o.names] || i.sur) + '</b></div>') + '<div class="pr">' + h + '</div>';
  if (b.h === h) return;
  b.in.innerHTML = b.h = h;
  // many stops: smaller letters, then without the oldest. The stop going on is always there.
  const row = b.in.lastChild, key = [n.car, n.all.length, now, e.w, e.h, e.fs, L.font, named, t >= (last.go ?? 1e9), t >= last.box].join('|');
  if (b.fit !== key) {
    b.fit = key; b.drop = 0; b.em = 1;
    // worked out only when something that changes its size does (key); b.em = letters, b.drop = stops left out
    row.style.fontSize = ''; const high = () => (b.in.clientHeight - .6 * e.fs - (named ? 0 : b.in.firstChild.offsetHeight + .35 * e.fs)) / row.offsetHeight;
    while ((b.em = Math.min(1.15, high(), row.clientWidth / row.scrollWidth * .98)) < .62 && row.children.length > 3) { row.firstChild.remove(); row.firstChild.remove(); b.drop++; }
  } else for (let k = 0; k < b.drop; k++) { row.firstChild.remove(); row.firstChild.remove(); }
  row.style.fontSize = b.em + 'em';
}
// The track, cars and yellow sectors. Points are (x, -z) in metres, y up; b.to(point) -> pixels in the box. The line is
// drawn once per size, setting or turn (b.key); the dots get a new place at every tick, and glide() moves them there.
function drawMap(b, e) {
  if (!S.map) { b.in.innerHTML = TOKEN ? '<span class="dim">no map for this track</span>' : ''; return; }      // the editor only, not on the stream
  b.in.innerHTML = '';
  const o = e.opts, key = JSON.stringify([e.w, e.h, o, e.fg, e.acc, e.fs, L.map_view, S.track]);
  // how the user turned and mirrored this track: kept per track by Studio, not in the layout
  const a = ((L.map_view || {}).rot || 0) * Math.PI / 180, ca = Math.cos(a), sa = Math.sin(a), mir = (L.map_view || {}).mirror ? -1 : 1;
  const turn = p => [p[0] * mir * ca - p[1] * sa, p[0] * mir * sa + p[1] * ca];
  if (b.key !== key) {
    b.key = key;
    // --- the scale: track and pit lane together must fit, with room for a dot at the edge
    const lane = (o.pit === 'off' ? null : o.pit === 'cars' && S.map.pit_cars || S.map.pit) || [], q = S.map.points.concat(lane).map(turn), xs = q.map(p => p[0]), ys = q.map(p => p[1]), pad = Math.max(o.dot, o.line) + 6 + (o.sect ? e.fs : 0);
    const x0 = Math.min(...xs), x1 = Math.max(...xs), y0 = Math.min(...ys), y1 = Math.max(...ys);
    const k = Math.max(.001, Math.min((e.w - 2 * pad) / (x1 - x0), (e.h - 2 * pad) / (y1 - y0)));
    const ox = (e.w - (x1 - x0) * k) / 2, oy = (e.h - (y1 - y0) * k) / 2;
    b.to = p => { const r = turn(p); return [ox + (r[0] - x0) * k, oy + (y1 - r[1]) * k]; };
    const pt = S.map.points.map(b.to), path = 'M' + pt.map(p => p[0].toFixed(1) + ' ' + p[1].toFixed(1)).join('L') + 'Z';
    // a track file can have the pit lane in more than one piece: no line from one to the next
    const inn = lane.map((p, i) => (i && Math.hypot(p[0] - lane[i - 1][0], p[1] - lane[i - 1][1]) < 50 ? 'L' : 'M') + b.to(p).map(v => v.toFixed(1)).join(' ')).join(''), thin = Math.max(2, o.line * .45);
    // a short line across the track at lap distance d, square to the way it goes there
    const mark = (d, label) => {
      let i = 0; S.map.dist.forEach((v, n) => { if (Math.abs(v - d) < Math.abs(S.map.dist[i] - d)) i = n; });
      const p = pt[i], n = pt[(i + 2) % pt.length], l = Math.hypot(n[0] - p[0], n[1] - p[1]) || 1, nx = -(n[1] - p[1]) / l, ny = (n[0] - p[0]) / l, r = o.line + 4;
      return `<line x1="${p[0] - nx * r}" y1="${p[1] - ny * r}" x2="${p[0] + nx * r}" y2="${p[1] + ny * r}" stroke="${esc(e.fg)}" stroke-width="3"/>` +
        (label ? `<text x="${p[0] + nx * (r + e.fs * .75)}" y="${p[1] + ny * (r + e.fs * .75)}" fill="${esc(e.fg)}" font-size="${e.fs}" text-anchor="middle" dominant-baseline="central">${label}</text>` : '');
    };
    const old = b.el.querySelector('svg'); if (old) old.remove();
    b.el.insertAdjacentHTML('beforeend', '<svg>' + (inn ? `<path d="${inn}" fill="none" stroke="#000" stroke-opacity=".55" stroke-width="${thin + 3}" stroke-linejoin="round"/><path d="${inn}" fill="none" stroke="${esc(e.fg)}" stroke-opacity=".75" stroke-width="${thin}" stroke-linejoin="round"/>` : '') + `<path d="${path}" fill="none" stroke="#000" stroke-opacity=".55" stroke-width="${o.line + 4}" stroke-linejoin="round"/>` +
      `<path d="${path}" fill="none" stroke="${esc(e.acc)}" stroke-width="${o.line}" stroke-linejoin="round"/>` + `<path class="yel" fill="none" stroke="#ffd21f" stroke-width="${o.line + 2}" stroke-linejoin="round" stroke-linecap="round"/>` + mark(0, '') +
      (o.sect ? (S.sectors || []).map((d, i) => mark(d, 'S' + (i + 1))).join('') : '') + '<g class="cars"></g></svg>');
    b.pt = pt; b.ysec = null;
    b.yel = b.el.querySelector('path.yel');
    b.g = b.el.querySelector('g.cars'); b.dots = {};
  }
  const ys = o.yellow && (S.sectors || []).length === 2 ? T.flag.join() : '';
  if (b.ysec !== ys) {                                 // the sectors with a yellow, over the track line
    b.ysec = ys;
    const n = b.pt.length, sec = S.map.dist.map(d => 1 + (d >= S.sectors[0]) + (d >= S.sectors[1])), f = ys.split(',').map(Number);
    b.yel.setAttribute('d', b.pt.map((p, i) => f.includes(sec[i]) ? 'M' + p[0].toFixed(1) + ' ' + p[1].toFixed(1) + 'L' + b.pt[(i + 1) % n].map(v => v.toFixed(1)).join(' ') : '').join(''));
  }
  const on = new Set();
  // --- the cars. Made from the last to the first, so the leader lies on top; the car on camera is put above all.
  // d._q = where it must go, d._p = where it is drawn, d._f = where it was when _q came, d._t, d._d = when that was and how long the way takes (ms)
  for (const c of [...T.cars].reverse()) {
    if (!c.xy) continue;
    on.add(String(c.id));
    const i = carInfo(c.id), me = c.id === T.focus, r = me ? o.dot * 1.35 : o.dot;
    let d = b.dots[c.id];
    if (!d) { d = b.dots[c.id] = document.createElementNS('http://www.w3.org/2000/svg', 'g'); d.innerHTML = '<circle/><text text-anchor="middle" dominant-baseline="central" font-weight="700" fill="#111"/>'; d._p = b.to(c.xy); b.g.append(d); }
    const [ci, tx] = d.children;
    ci.setAttribute('r', r); ci.setAttribute('fill', i.col); ci.setAttribute('stroke', me ? '#fff' : '#111'); ci.setAttribute('stroke-width', me ? 3 : 1.5);
    const lab = o.label === 'pos' ? c.pos : o.label === 'num' ? i.num : o.label === 'tla' ? i.tla : '';
    tx.textContent = lab; tx.setAttribute('font-size', r * (String(lab).length > 2 ? .85 : 1.15));
    const q = b.to(c.xy), at = performance.now();
    if (!d._q || q[0] !== d._q[0] || q[1] !== d._q[1]) { d._d = d._t ? Math.max(50, Math.min(250, at - d._t)) : 100; d._t = at; d._f = d._p; d._q = q; }
    if (Math.hypot(d._q[0] - d._p[0], d._q[1] - d._p[1]) > 60) d._p = d._f = d._q;    // a jump in the replay: no gliding. Why 60 px: reason not found
    if (me && b.g.lastChild !== d) b.g.append(d);
  }
  for (const [k, d] of Object.entries(b.dots)) if (!on.has(k)) { d.remove(); delete b.dots[k]; }
}
(function glide() {                                   // smooth between the 10 values a second, at an even speed, as the radar
  const b = els.map;                                  // there is only one map; its id in the layout is "map"
  const now = performance.now();
  if (b && b.dots) for (const d of Object.values(b.dots)) {
    const k = Math.min(1, (now - d._t) / d._d), x = d._f[0] + (d._q[0] - d._f[0]) * k, y = d._f[1] + (d._q[1] - d._f[1]) * k;
    const at = `translate(${x.toFixed(2)} ${y.toFixed(2)})`;
    d._p = [x, y];
    if (d._s !== at) d.setAttribute('transform', d._s = at);      // _s: what is written there. After a jump _p is there already, but the dot is not
  }
  requestAnimationFrame(glide);
})();

// ---------------------------------------------------------------- radar
// The race HUD's own radar (rF2SkrOverlay, Overlay.cpp DrawRadar): same maths, colours and limits.
// The numbers are the HUD's defaults (its [Radar] settings): fade = from this share of the range on a car fades out;
// ahead, behind, side = a car within these metres (centre to centre) is red. Colours as r,g,b.
const RAD = { fade: .7, ahead: 4, behind: 5, side: 10, me: '38,255,38', other: '255,217,26', danger: '255,38,38', road: '217,224,242', roadA: .10, edgeA: .35 };
const ease = f => { f = Math.max(0, Math.min(1, f)); return f * f * (3 - 2 * f); };
let poses = null;                                     // the last two ticks, to move smoothly between them
// T.radar: rows [car, x, z, yaw, km/h, in the pit lane, half width, half length, corner], the camera car first (core/radar.py).
// A car that jumped 30 m or more since the last tick does not glide: the replay was moved. Why 30: reason not found.
function radarTick() {
  const r = T && T.radar; if (!r) { poses = null; return; }
  const now = performance.now(), old = poses && poses.focus === r[0][0] ? poseNow() : null, to = Object.fromEntries(r.map(c => [c[0], c]));
  const from = {};
  for (const id in to) { const a = old && old[id]; from[id] = a && Math.hypot(a[1] - to[id][1], a[2] - to[id][2]) < 30 ? a : to[id]; }
  poses = { focus: r[0][0], from, to, at: now, dur: poses ? Math.max(50, Math.min(250, now - poses.at)) : 100 };
}
// the cars at this very moment, between the last two ticks
function poseNow() {
  const k = Math.min(1, (performance.now() - poses.at) / poses.dur), out = {};
  for (const id in poses.to) {
    const a = poses.from[id], b = poses.to[id], c = out[id] = b.slice();
    c[1] = a[1] + (b[1] - a[1]) * k; c[2] = a[2] + (b[2] - a[2]) * k;
    c[3] = a[3] + Math.atan2(Math.sin(b[3] - a[3]), Math.cos(b[3] - a[3])) * k;
  }
  return out;
}
// ahead, right: metres from the camera car, along and across its nose. Speeds here are km/h: the HUD's 1, 5 and
// 8 m/s are 3.6, 18 and 28.8. 1.309 = 75 degrees: a car turned more than that comes towards you or crosses, it is not alongside.
function blips(o, ps, focus) {                        // the cars in range, as the HUD picks them
  const me = ps[focus], s = Math.sin(me[3]), c = Math.cos(me[3]), out = [];
  const parked = me[5] && me[4] < 3.6;
  for (const id in ps) {
    const p = ps[id]; if (p === me) continue;
    const dx = p[1] - me[1], dz = p[2] - me[2], ahead = dx * s + dz * c, right = dx * c - dz * s;
    // d: 0 = at the camera car, 1 = at the edge of the range, which is an oval
    const d = Math.hypot(right / o.side, ahead / (ahead >= 0 ? o.ahead : o.behind)); if (d > 1) continue;
    let a = d > RAD.fade ? ease(1 - (d - RAD.fade) / (1 - RAD.fade)) : 1; if (a <= .004) continue;
    const slow = p[5] && Math.abs(p[4] - me[4]) >= 28.8; if (slow) a *= .4;      // in the pit lane, not moving with you
    const rot = Math.atan2(Math.sin(p[3] - me[3]), Math.cos(p[3] - me[3]));
    const red = ahead <= RAD.ahead && ahead >= -RAD.behind && Math.abs(right) <= RAD.side && !slow && !parked && !(p[4] > 18 && Math.abs(rot) > 1.309);
    out.push({ id: p[0], ahead, right, rot, a, red, box: p.slice(6) });
  }
  return out;
}
function curve(v) {                                   // Catmull-Rom, 6 steps a piece, as the HUD
  const at = i => v[Math.max(0, Math.min(v.length - 1, i))], out = [];
  for (let i = 0; i + 1 < v.length; i++) for (let k = 0; k < 6; k++) {
    const t = k / 6, a = at(i - 1), b = at(i), c = at(i + 1), d = at(i + 2);
    out.push(b.map((_, n) => .5 * (2 * b[n] + (c[n] - a[n]) * t + (2 * a[n] - 5 * b[n] + 4 * c[n] - d[n]) * t * t + (3 * b[n] - a[n] - 3 * c[n] + d[n]) * t * t * t)));
  }
  out.push(v[v.length - 1]); return out;
}
// A canvas, not HTML: it is painted at every picture of the screen (paint() below), a tick only passes on size and settings.
// It is 26 % bigger than the box because the road fades out beyond the range.
function drawRadar(b, e) {
  if (!b.cv) { b.in.className = 'in rad'; b.cv = document.createElement('canvas'); b.cv.style.cssText = 'position:absolute;left:-13%;top:-13%;width:126%;height:126%'; b.in.replaceChildren(b.cv); }
  b.el.style.overflow = 'visible';                   // the road fades out a little past the range, as in the HUD
  b.o = e.opts; b.size = [e.w, e.h]; paintRadar(b);
}
function paintRadar(b) {
  // k = 2: twice the pixels, so it stays sharp when the page is scaled up to 4K
  const cv = b.cv, o = b.o, [w, h] = b.size, k = 2, g = cv.getContext('2d');
  const W = Math.round(w * 1.26 * k), H = Math.round(h * 1.26 * k);
  if (cv.width !== W || cv.height !== H) { cv.width = W; cv.height = H; }
  g.setTransform(1, 0, 0, 1, 0, 0); g.clearRect(0, 0, cv.width, cv.height);
  g.setTransform(k, 0, 0, k, W / 2, H / 2);
  const R = Math.min(w, h) / 2, range = Math.max(o.ahead, o.behind, o.side), px = R / range;
  // px: pixels in one metre. The widest of the three ranges fills the box
  if (TOKEN) { g.strokeStyle = 'rgba(255,255,255,.35)'; g.setLineDash([6, 6]); g.beginPath(); g.arc(0, 0, R - 2, 0, 7); g.stroke(); g.setLineDash([]); }
  if (!poses) return;
  // top: the strongest car. The whole radar comes and goes with it; nothing when no car is in range
  const ps = poseNow(), me = ps[poses.focus], list = blips(o, ps, poses.focus), top = Math.max(TOKEN && !list.length ? .5 : 0, ...list.map(x => x.a));
  if (!top) return;
  // --- the road: S.road = [the lap, the pit lane], points [left x, left z, right x, right z] every 5 m or so
  if (o.road && S.road) {
    const s = Math.sin(me[3]), c = Math.cos(me[3]), keep = range * 1.5;
    const put = (x, z) => { const dx = x - me[1], dz = z - me[2]; return [(dx * c - dz * s) * px, -(dx * s + dz * c) * px]; };
    const f = (x, y) => ease((1.25 - Math.hypot(x, y) / R) / .45) * top, ew = Math.max(1.5, R * .012);
    // one piece of road that is near: a strip between the edges, and the edges, each fading by its own distance
    const flush = run => {
      if (run.length < 2) return;
      const q = curve(run);
      for (let i = 0; i + 1 < q.length; i++) {
        const [a, n] = [q[i], q[i + 1]], m = f((a[0] + a[2] + n[0] + n[2]) / 4, (a[1] + a[3] + n[1] + n[3]) / 4); if (m < .01) continue;
        g.fillStyle = `rgba(${RAD.road},${RAD.roadA * m})`; g.beginPath(); g.moveTo(a[0], a[1]); g.lineTo(n[0], n[1]); g.lineTo(n[2], n[3]); g.lineTo(a[2], a[3]); g.fill();
        g.lineWidth = ew;
        for (const j of [0, 2]) { g.strokeStyle = `rgba(${RAD.road},${RAD.edgeA * f((a[j] + n[j]) / 2, (a[j + 1] + n[j + 1]) / 2)})`; g.beginPath(); g.moveTo(a[j], a[j + 1]); g.lineTo(n[j], n[j + 1]); g.stroke(); }
      }
    };
    // cut where it is out of reach. The lap (loop = 0) is walked one point further, back to its first, to close it
    S.road.forEach((path, loop) => {
      let run = []; const n = path.length;
      for (let i = 0; i < n + (loop ? 0 : 1); i++) {
        const p = path[i % n], x = (p[0] + p[2]) / 2 - me[1], z = (p[1] + p[3]) / 2 - me[2];
        if (x * x + z * z > keep * keep) { flush(run); run = []; } else run.push([...put(p[0], p[1]), ...put(p[2], p[3])]);
      }
      flush(run);
    });
  }
  // --- the cars: yellow first, red on top, the camera car in the middle
  const car = (x, y, rot, box, col, a) => { g.save(); g.translate(x, y); g.rotate(rot); g.fillStyle = `rgba(${col},${a})`; g.beginPath(); g.roundRect(-box[0] * px, -box[1] * px, box[0] * 2 * px, box[1] * 2 * px, box[2] * px); g.fill(); g.restore(); };
  for (const red of [false, true]) for (const x of list) if (x.red === red) car(x.right * px, -x.ahead * px, x.rot, x.box, red ? RAD.danger : RAD.other, x.a);
  car(0, 0, 0, me.slice(6), RAD.me, top);
}
// on board, cockpit, nose (rF2's own camera number: 0, 1, 2; 3 = chase, 4 = trackside, 5 = spectator). Never on the
// stream when rF2 does not say which camera it shows. T.cam null = rF2 did not say; no cam at all = a preview.
// The second radar box (view 'out') is for all the other cameras.
const onBoard = o => T.cam == null ? !!TOKEN && T.cam === undefined : (o.view === 'out' ? T.cam > 3 : T.cam <= 2) || (o.swing && T.cam === 3);
(function paint() {
  for (const id in els) { const b = els[id]; if (b.cv && b.el.style.display !== 'none' && T && S) paintRadar(b); }
  requestAnimationFrame(paint);
})();

// The start lights, at the moments rF2 switched them (S.reds), then all green.
function lightsNow(o) {                                // null = not now; -1 = green; else the reds that are on
  if (!S.green) return null;                           // 0: the recording has no start
  const r = S.reds || [], t = T.t;
  if (t >= S.green) return t < S.green + (o.stay ?? 4) ? -1 : null;
  if (!r.length || t < r[0][0] - 2) return null;       // dark lights show 2 s before the first red
  return r.reduce((n, x) => x[0] <= t ? x[1] : n, 0);
}
function drawLights(b, e) {
  const now = lightsNow(e.opts), on = now ?? 3, n = 5, d = Math.min(e.h * .74, e.w / (n + .9)), gap = (e.w - n * d) / (n + 1);   // in the editor: three on, to place it
  let h = '<svg>';
  for (let i = 0; i < n; i++) {
    const col = on < 0 ? '#1fe06a' : i < on ? '#ff2a2a' : '#2b2f37', lit = on < 0 || i < on, x = gap + d / 2 + i * (d + gap), y = e.h / 2;
    if (lit) h += `<circle cx="${x}" cy="${y}" r="${d * .58}" fill="${col}" opacity=".28"/>`;
    h += `<circle cx="${x}" cy="${y}" r="${d / 2}" fill="${col}" stroke="#000" stroke-opacity=".6" stroke-width="2"/>`;
  }
  h += '</svg>';
  if (b.h !== h) b.in.innerHTML = b.h = h;
}
// The three scenes: start (before the green light), race, finish.
// The finish scene starts once the last car has taken the flag: until then the race overlay shows each car finishing.
function allDone() { const f = (S && S.finish) || []; return f.length ? Math.max(...f.map(r => r[1])) + .5 : (S ? S.flag : Infinity); }
// scene -> the values of "Show" that belong to it. The same table is in app/overlay_tab.py (SCENES): change both
const SCENE = { start: ['always', 'before'], race: ['always', 'race', 'run'], finish: ['always', 'race', 'finish'] };
function inScene(e, s) { return (SCENE[s] || []).includes(e.when || 'always'); }
function boardName(id, o, at) { const k = carInfo(id, at); return o.names === 'tla' ? k.tla : o.names === 'ini' ? k.ini : k.full; }
// one line of the grid or the result: place, colour, number, name, and on the right the gap
function boardRow(id, pos, o, at, right) {
  const k = carInfo(id, at);
  return '<div class="brow"><b class="bp">' + pos + '</b><i style="background:' + esc(k.col) + '"></i>' + (o.num !== false && k.num ? '<span class="bn">#' + esc(k.num) + '</span>' : '') +
    '<span class="bd">' + esc(boardName(id, o, at)) + '</span>' + (right ? '<span class="bg2">' + right + '</span>' : '') + '</div>';
}
// Every car must show. If the last row falls outside the box: smaller letters, or the list in more
// columns, whichever keeps the letters biggest. A board that fits is left exactly as it is.
function fitBoard(b, e, pairs) {         // pairs: the grid in two columns, side by side as on the track
  const list = b.in.lastChild, n = list.children.length, key = [b.h, e.w, e.h, e.fs, L.font].join('|');
  if (b.fit === key) return;
  b.fit = key;
  const lay = k => {                     // k times the columns the layout asks for
    list.classList.toggle('cols', k > 1 && !pairs);
    list.style.gridTemplateColumns = k > 1 ? 'repeat(' + (pairs ? 2 * k : k) + ',minmax(0,1fr))' : '';
    list.style.gridTemplateRows = k > 1 && !pairs ? 'repeat(' + Math.ceil(n / k) + ',auto)' : '';
  };
  const out = (k, cut) => {              // a row below the box, or (in added columns) a name cut short
    const low = b.in.getBoundingClientRect().bottom + .5;
    for (const c of list.children) if (c.getBoundingClientRect().bottom > low) return true;
    if (k > 1 && !cut) for (const d of list.querySelectorAll('.bd')) if (d.scrollWidth > d.clientWidth + 1) return true;
    return false;
  };
  const size = (k, cut) => { lay(k); for (let f = 1; f > .3; f *= .95) { list.style.fontSize = f === 1 ? '' : f + 'em'; if (!out(k, cut)) return f; } return 0; };      // 0: not even with the smallest letters
  let best = 1, f = size(1);
  if (f === 1) return;
  for (let k = 2; k <= 3 && n >= 2 * k; k++) { const g = size(k); if (g > f * 1.08) { best = k; f = g; } }
  if (!f) for (let k = 2; k <= 3 && n >= 2 * k; k++) { const g = size(k, true); if (g > f) { best = k; f = g; } }      // a very small box: long names end in ...
  lay(best); list.style.fontSize = (f || .3) + 'em';
}
function drawGrid(b, e) {                // the starting grid: rF2's order at the green light
  const o = e.opts, ids = (S.grid || []).slice(0, o.rows || 1e9), two = o.cols === 2;
  let h = '<div class="bt acc">' + esc(o.text || 'STARTING GRID') + '</div><div class="bl' + (two ? ' two' : '') + '">';
  ids.forEach((c, i) => { h += '<div class="bc' + (two && i % 2 ? ' r' : '') + '">' + boardRow(c, i + 1, o, S.green) + '</div>'; });
  h += '</div>';
  b.in.className = 'in board';
  if (b.h !== h) b.in.innerHTML = b.h = h;
  fitBoard(b, e, two);
}
function drawResult(b, e) {              // the finish order, each car as it takes the flag (all of them in the editor)
  const o = e.opts, fin = S.finish || [], w = fin[0], now = TOKEN ? Infinity : T.t;
  let h = '<div class="bt acc">' + esc(o.text || 'RESULT') + '</div><div class="bl">';
  fin.slice(0, o.rows || 1e9).forEach((r, i) => {
    if (r[1] > now) return;              // not over the line yet. The number is its place in the result, not how many are in: a lapped car is never 2nd
    const gap = !i ? 'WINNER' : r[2] < w[2] ? '+' + (w[2] - r[2]) + (w[2] - r[2] > 1 ? ' LAPS' : ' LAP') : gapText(['t', r[1] - w[1]], 3);     // as in the tower
    h += '<div class="bc">' + boardRow(r[0], i + 1, o, r[1], o.gap !== false ? gap : '') + '</div>';
  });
  h += '</div>';
  b.in.className = 'in board';
  if (b.h !== h) b.in.innerHTML = b.h = h;
  fitBoard(b, e, false);
}
// Does this element show now? First what it needs, then its scene. In the editor an element that is on but not shown
// is drawn faded (render), so it can be placed.
function visible(e) {
  if (!e.on || !T) return false;
  if (e.type === 'flag' && !T.flag.length) return false;
  if (e.type === 'lights' && S && lightsNow(e.opts) == null) return false;
  if (e.type === 'comment' && S && !commentNow(e.opts)) return false;
  if (e.type === 'card' && !TOKEN && !T.cars.some(x => x.id === T.focus)) return false;     // car on camera not known: no empty box on the stream
  if (e.type === 'map' && S && !S.map && !TOKEN) return false;                          // no map for this track: no empty box on the stream
  if (e.type === 'radar' && !(T.radar && onBoard(e.opts) && (TOKEN || blips(e.opts, Object.fromEntries(T.radar.map(c => [c[0], c])), T.focus).length))) return false;
  if (e.type === 'pits' && S && !pitNow(e.opts)) return false;
  if (e.type === 'log' && S && !logList(e.opts).length) return false;     // no empty box on the stream
  if (TOKEN && L.scene && !inScene(e, L.scene)) return false;      // the editor: only the scene being laid out
  if (T.scene && SCENE[T.scene]) return inScene(e, T.scene);       // a script's cut with its own "scene": that layout for the whole clip (a rolling start has no time before the green)
  // by the clock: T.race = seconds since the green light
  return e.when === 'before' ? T.race < 0 : e.when === 'race' ? T.race >= 0 : e.when === 'run' ? T.race >= 0 && !(S && T.t >= allDone()) :
    e.when === 'finish' ? !!(S && T.t >= allDone()) : true;
}
// One element that cannot be drawn must not stop the others: Studio is told once (work/overlay_errors.log),
// the stream goes on without that element, the editor marks it.
const faults = new Set();
function fault(e, err) {
  const m = (e.name || '') + ' (' + e.type + '): ' + (err && err.message || err);
  if (faults.has(m) || faults.size >= 20) return m;
  faults.add(m);
  try { fetch('/error', { method: 'POST', body: m.slice(0, 600) }).catch(() => {}); } catch (x) { /* nothing more to do */ }
  return m;
}
// Everything again: at each tick, each message and each move of the mouse in the editor.
function render() {
  if (!L) return;
  // a tower set to "Overall, no classes": no classes anywhere (user 2026-12-20). From the layout, not from
  // drawing it, so the card and timeline do not depend on whether or when the tower was drawn.
  if (S) S.noclass = Object.values(L.elements).some(x => x.on && x.type === 'tower' && x.opts.order === 'none');
  for (const id of Object.keys(els)) if (!L.elements[id]) { els[id].el.remove(); delete els[id]; }
  for (const [id, e] of Object.entries(L.elements)) {
    // x: the element with the place it is being dragged to
    let b = els[id];
    try {
      if (!b) {
        const el = document.createElement('div'); el.dataset.id = id;
        el.innerHTML = '<div class="bg"></div><div class="in"></div>'; stage.append(el);
        b = els[id] = { el, in: el.lastChild };
        if (TOKEN) { const x = document.createElement('div'); x.className = 'x'; x.textContent = '×'; x.title = 'Hide (tick it in the list to bring it back)'; el.append(x); }
      }
      const x = Object.assign({}, e, drag && drag.now[id]);
      const show = visible(e), ghost = TOKEN && e.on && !show && (!L.scene || inScene(e, L.scene));     // the editor: the other scenes' elements not even faded
      b.el.className = 'el' + (ghost ? ' hid' : '') + (e.lock ? ' lock' : '') + (L.sel === id ? ' sel' : '');
      b.el.style.cssText = `left:${x.x}px;top:${x.y}px;width:${x.w}px;height:${x.h}px;z-index:${e.z};border-radius:${e.rad}px;opacity:${ghost ? '' : e.op / 100};` +
        `display:${show || ghost ? 'block' : 'none'};--fg:${esc(e.fg)};--bg:${esc(e.bg)};--bga:${e.bga / 100};--acc:${esc(e.acc)};--fs:${e.fs}px;font-family:'${esc(L.font)}','Segoe UI',sans-serif`;
      if (S && T && (show || ghost)) DRAW[e.type](b, x);
      if (b.bad) { b.bad = false; b.el.title = ''; }
    } catch (err) {
      const m = fault(e, err);
      if (!b) continue;
      b.bad = true;
      if (TOKEN) { b.el.style.outline = '2px dashed #ff4b4b'; b.el.title = 'This element cannot be drawn: ' + m; }
      else b.el.style.display = 'none';                 // on the stream: rather no element than old values
    }
  }
  if (TOKEN) handles();
}

// --------------------------------------------------------------- editor
const post = m => fetch('/edit?edit=' + TOKEN, { method: 'POST', body: JSON.stringify(m) }).catch(() => {});      // to OverlayTab.page_edit: { boxes }, { select }, { hide } or { undo }
// the layout is kept in 1920 x 1080; you see and place it in pixels of the chosen size
// L.k = chosen width / 1920. px: layout -> those pixels, for the label; whole: a layout length that is a whole such pixel
const px = v => Math.round(v * (L.k || 1)), whole = v => px(v) / (L.k || 1);
// The blue box round what is selected, its eight handles and the pink lines it snaps to. lines: [[upright, place], ...]
function handles(lines) {
  const e = L.sel && L.elements[L.sel];
  if (!e || !e.on) { guides.innerHTML = ''; return; }
  const now = id => (drag && drag.now[id]) || L.elements[id], g = now(L.sel);
  const H = e.lock || more.size ? '' : ['nw', 'n', 'ne', 'e', 'se', 's', 'sw', 'w'].map(d => {
    const l = d.includes('w') ? '-7px' : d.includes('e') ? 'calc(100% - 7px)' : 'calc(50% - 7px)', t = d[0] === 'n' ? '-7px' : d[0] === 's' ? 'calc(100% - 7px)' : 'calc(50% - 7px)';
    return `<div class="h" data-d="${d}" style="left:${l};top:${t};cursor:${d}-resize"></div>`;
  }).join('');
  guides.innerHTML = `<div class="box" style="left:${g.x - 2}px;top:${g.y - 2}px;width:${g.w + 4}px;height:${g.h + 4}px"><span class="tag"${g.y < 40 ? ' style="bottom:auto;top:100%;margin-top:4px"' : ''}>${esc(e.name)}  ${px(g.x)}, ${px(g.y)}  ${px(g.w)} × ${px(g.h)}${e.lock ? '  locked' : ''}${more.size ? '  +' + more.size : ''}</span>${H}</div>` +
    [...more].map(id => { const m = now(id); return `<div class="box" style="left:${m.x - 2}px;top:${m.y - 2}px;width:${m.w + 4}px;height:${m.h + 4}px"></div>`; }).join('') +
    (lines || []).map(([v, p]) => `<div class="gl" style="${v ? `left:${p}px;top:0;width:2px;height:1080px` : `top:${p}px;left:0;height:2px;width:1920px`}"></div>`).join('');
}
// vals: lines to snap to; v: where the box is; size: which of its edges count, as offsets from v
function snap(vals, v, size) {                       // nearest line within 8 px, else itself
  let best = null;
  for (const t of vals) for (const o of size) { const d = t - (v + o); if (Math.abs(d) <= 8 && (!best || Math.abs(d) < Math.abs(best.d))) best = { d, t }; }
  return best;
}
// Mouse and keys. A move only changes this page (drag.now); Studio gets the box when the button is let go, and
// sends the layout back. Alt = no snapping; arrow keys 1 pixel, with Shift 10.
if (TOKEN) {
  const box = id => { const { x, y, w, h } = L.elements[id]; return { x, y, w, h }; };
  const only = id => { more.clear(); if (id !== L.sel) { L.sel = id; post({ select: id }); } render(); };
  const around = bs => { const x = Math.min(...bs.map(b => b.x)), y = Math.min(...bs.map(b => b.y)); return { x, y, w: Math.max(...bs.map(b => b.x + b.w)) - x, h: Math.max(...bs.map(b => b.y + b.h)) - y }; };
  const group = () => [L.sel, ...more].filter(id => id && L.elements[id] && L.elements[id].on && !L.elements[id].lock);
  // all of them by the same step, and the whole group stays inside the picture
  const shift = (from, dx, dy) => {
    const g = around(Object.values(from)), out = {};
    dx = Math.max(-g.x, Math.min(1920 - g.x - g.w, dx)); dy = Math.max(-g.y, Math.min(1080 - g.y - g.h, dy));
    for (const id in from) out[id] = { ...from[id], x: whole(from[id].x + dx), y: whole(from[id].y + dy) };
    return out;
  };
  const save = boxes => { for (const id in boxes) Object.assign(L.elements[id], boxes[id]); post({ boxes }); };
  addEventListener('pointerdown', ev => {
    if (!L || ev.button) return;
    const off = ev.target.closest('.x');
    if (off) {                                          // the cross: hidden, not deleted
      const id = off.parentNode.dataset.id; L.elements[id].on = false; more.delete(id); post({ hide: id }); render(); ev.preventDefault(); return;
    }
    const h = ev.target.closest('.h'), el = ev.target.closest('.el'), id = h ? L.sel : el ? el.dataset.id : null;
    let single = false;
    if ((ev.ctrlKey || ev.metaKey) && !h) {             // add it to the selection, or take it out
      if (!id || L.elements[id].lock) return;
      if (more.has(id)) { more.delete(id); render(); return; }
      if (id === L.sel) {
        if (more.size) { const n = [...more][0]; more.delete(n); L.sel = n; post({ select: n }); render(); }
        return;
      }
      const was = L.sel && L.elements[L.sel];
      if (was && was.on && !was.lock) { more.add(id); render(); } else only(id);
    } else if (!h) {
      if (id && more.size && (id === L.sel || more.has(id))) single = true;      // drag all; a plain click picks this one
      else only(id);
    }
    if (!id || L.elements[id].lock) return;
    const from = {}; for (const k of h ? [id] : group()) from[k] = box(k);
    drag = { id, single, d: h ? h.dataset.d : '', sx: ev.clientX, sy: ev.clientY, from, now: from };
    ev.preventDefault();
  });
  addEventListener('pointermove', ev => {
    if (!drag) return;
    const dx = (ev.clientX - drag.sx) / scale, dy = (ev.clientY - drag.sy) / scale, f = around(Object.values(drag.from)), d = drag.d, n = Object.assign({}, f), lines = [];
    const X = [0, 960, 1920], Y = [0, 540, 1080];
    for (const [k, e] of Object.entries(L.elements)) if (!drag.from[k] && e.on) { X.push(e.x, e.x + e.w); Y.push(e.y, e.y + e.h); }
    // go: one edge to where the mouse is or to a line within 8 px
    const free = ev.altKey;
    const go = (v, vals, edge) => { if (free) return v; const s = snap(vals, v, edge); if (s) { lines.push([vals === X, s.t]); return v + s.d; } return whole(v); };
    // d = '': the whole box or group moves; else the edges named in it (n, e, s, w)
    if (!d) drag.now = shift(drag.from, go(f.x + dx, X, [0, f.w / 2, f.w]) - f.x, go(f.y + dy, Y, [0, f.h / 2, f.h]) - f.y);
    else {
      if (d.includes('e')) n.w = Math.max(20, go(f.x + f.w + dx, X, [0]) - f.x);
      if (d.includes('s')) n.h = Math.max(14, go(f.y + f.h + dy, Y, [0]) - f.y);
      if (d.includes('w')) { n.x = Math.min(go(f.x + dx, X, [0]), f.x + f.w - 20); n.w = f.x + f.w - n.x; }
      if (d[0] === 'n') { n.y = Math.min(go(f.y + dy, Y, [0]), f.y + f.h - 14); n.h = f.y + f.h - n.y; }
      for (const k in n) n[k] = whole(n[k]);
      drag.now = { [drag.id]: n };
    }
    render(); handles(lines);
  });
  addEventListener('pointerup', () => {
    if (!drag) return;
    const { id, now, from, single } = drag; drag = null;
    if (JSON.stringify(now) !== JSON.stringify(from)) save(now);
    else if (single) return only(id);
    render();
  });
  addEventListener('keydown', ev => {
    const m = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] }[ev.key];
    if (ev.ctrlKey && ev.key.toLowerCase() === 'z') { post({ undo: 1 }); return; }
    if (ev.key === 'Escape' && L && !drag) { more.clear(); render(); return; }
    const ids = m && L && !drag ? group() : [];
    if (!ids.length) return;
    const k = (ev.shiftKey ? 10 : 1) / (L.k || 1);
    save(shift(Object.fromEntries(ids.map(id => [id, box(id)])), m[0] * k, m[1] * k)); render(); ev.preventDefault();
  });
}

// ------------------------------------------------------------ connection
// 16:9 in the middle of the window. In OBS the source has the size of the picture, so this is 1, or 2 at 4K and 0.67 at 720p.
function fit() {
  scale = Math.min(innerWidth / 1920, innerHeight / 1080);
  const t = `translate(${(innerWidth - 1920 * scale) / 2}px,${(innerHeight - 1080 * scale) / 2}px) scale(${scale})`;
  stage.style.transform = guides.style.transform = t;
}
let src, again;
const heard = [], on = (k, f) => heard.push([k, f]);
function connect() {                                  // tells Studio how big this page is, and if it is the one in OBS
  // also after a change of size, so that Studio can compare it with the size chosen there. window.obsstudio: only
  // OBS's own browser has it
  if (src) src.close();
  // inside show.html (OBS and the game) that page has the line for both. By itself: the editor in Studio, or a tab with this file
  src = window.parent && window.parent.lineOf ? window.parent.lineOf('overlay') : new EventSource('/events?' + (TOKEN ? 'edit=' + TOKEN + '&' : '') + 'w=' + innerWidth + '&h=' + innerHeight);
  // while something is dragged only ticks draw: a layout that comes then is thrown away (on 'layout')
  for (const [k, f] of heard) src.addEventListener(k, ev => { f(JSON.parse(ev.data)); if (!drag || k === 'tick') render(); });
  // Studio closed: take the overlay off the stream rather than leave old values up.
  src.onerror = () => { T = null; render(); };
}
addEventListener('resize', () => { fit(); if (!TOKEN) { clearTimeout(again); again = setTimeout(connect, 500); } }); fit();
// Another race: every element is made again. The same race with new marks or comments (sent while you
// work, also during a recording): the elements stay, so the logos, map and tower do not blink on air.
// Only the remembered texts are made again; the tower keeps its column widths, the logos stay loaded.
on('static', d => {
  const same = S && S.track === d.track && S.length === d.length && S.green === d.green && JSON.stringify(S.map) === JSON.stringify(d.map);      // a new map is drawn from nothing
  S = d;
  if (same) { for (const b of Object.values(els)) b.h = b.fit = null; return; }
  for (const b of Object.values(els)) b.el.remove(); for (const k in els) delete els[k];
});
on('layout', d => {
  if (drag) return;
  if (L && L.sel !== d.sel) more.clear();             // another one picked in Studio's list
  L = d;
  for (const id of [...more]) if (id === L.sel || !L.elements[id] || !L.elements[id].on || L.elements[id].lock) more.delete(id);
  document.body.style.background = TOKEN ? (d.back_css || '#22262d') : 'transparent';
});
setInterval(() => {                                   // the next column's turn, also while the replay stands still
  if (L && S && T && Object.entries(L.elements).some(([id, e]) => e.type === 'tower' && els[id] && els[id].rows && els[id].turn !== turnNow(e.opts))) render();
}, 250);
on('tick', d => { T = d; radarTick(); });
let page = null;                                     // Studio has a newer page: load it
on('page', d => { if (page && page !== d) location.reload(); page = d; });
connect();
