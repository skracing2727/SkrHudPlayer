// Draws the overlay. Holds no settings: Studio pushes the race (static), the
// layout and the values (tick). With ?edit=TOKEN it also shows the handles.
'use strict';
const TOKEN = new URLSearchParams(location.search).get('edit');
const stage = document.getElementById('stage'), guides = document.getElementById('guides');
let S = null, L = null, T = null, scale = 1, drag = null;
const more = new Set();                               // editor: elements selected besides L.sel (Ctrl+click)
const els = {};
if (TOKEN) document.body.classList.add('edit');

const esc = s => String(s == null ? '' : s).replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
const lapTime = s => { if (s == null) return ''; const m = Math.floor(s / 60); return m + ':' + (s - m * 60).toFixed(3).padStart(6, '0'); };
function clock(s, dec) {
  const neg = s < 0; s = Math.abs(s);
  if (!dec) s = Math.floor(s);
  const h = Math.floor(s / 3600), m = Math.floor(s % 3600 / 60), x = (s % 60).toFixed(dec);
  return (neg ? '-' : '') + (h ? h + ':' + String(m).padStart(2, '0') : m) + ':' + x.padStart(dec ? 3 + dec : 2, '0');
}
const gapText = g => !g ? '' : g[0] === 'l' ? '+' + g[1] + (g[1] > 1 ? ' LAPS' : ' LAP') : '+' + (g[1] >= 60 ? lapTime(g[1]) : g[1].toFixed(3));
const PAL = ['#4fd3e0', '#e5484d', '#3b82f6', '#46c46a', '#f58a3c', '#b57bee', '#f2cf45', '#9aa7b8', '#1fb5a2', '#ff7eb6'];
function carInfo(id) {
  const c = S.cars[id] || { name: 'slot ' + id, veh: '', cls: '' }, k = (L.cars || {})[id] || {};
  const parts = c.name.trim().split(/\s+/), sur = parts[parts.length - 1];
  return { full: c.name, sur, ini: parts.length > 1 ? parts[0][0] + '. ' + sur : sur, tla: (k.tla || sur.slice(0, 3)).toUpperCase(), num: k.num || (S.nums || {})[id] || '', cls: c.cls, grp: c.grp, col: k.col || PAL[id % PAL.length] };
}

// Damage, laid out as TinyPedal's: a frame of 8 parts and the 4 wheels.
// rF2's order: front, front left, left, rear left, rear, rear right, right, front right.
const DENT = [[12, 0, 16, 5], [0, 0, 10, 18], [0, 20, 5, 20], [0, 42, 10, 18], [12, 55, 16, 5], [30, 42, 10, 18], [35, 20, 5, 20], [30, 0, 10, 18]];
const WHEEL = [[8, 8, 7, 14], [25, 8, 7, 14], [8, 38, 7, 14], [25, 38, 7, 14]];
function dmgIcon(c, pct, tint) {                  // tint: a colour per wheel; then the car shows without damage data too, as an outline
  const m = c.dmg || (tint ? { none: true, d: [], off: 0, flat: 0 } : null); if (!m) return '';
  const r = (b, f, x = '') => `<rect x="${b[0]}" y="${b[1]}" width="${b[2]}" height="${b[3]}" fill="${f}" ${x}/>`;
  const part = (b, i) => {                       // a corner is an L, so only the rim shows
    const f = m.none ? 'rgba(255,255,255,.12)' : ['rgba(255,255,255,.28)', '#f6c343', '#ff4b4b'][Math.min(2, m.d[i])];
    if (b[2] !== 10) return r(b, f);
    const left = b[0] === 0, top = b[1] === 0;
    return r([b[0], top ? 0 : 55, 10, 5], f) + r([left ? 0 : 35, top ? 5 : 42, 5, 13], f);
  };
  return '<svg class="dmg" viewBox="0 0 40 60">' + DENT.map(part).join('') + WHEEL.map((b, i) =>
    (m.off >> i & 1) || c.wheel.includes(i) ? r(b, 'none', 'stroke="#ff4b4b" stroke-width="1.5" stroke-dasharray="3 2"')
      : m.flat >> i & 1 ? r(b, '#ff4b4b') + `<path d="M${b[0]} ${b[1]}l7 14m0-14l-7 14" stroke="#fff" stroke-width="1.6"/>` : r(b, tint ? tint[i] : 'rgba(255,255,255,.55)')).join('') + (pct && !m.none ? `<text x="20" y="30" fill="#fff" font-size="12" font-weight="700" text-anchor="middle" dominant-baseline="central" stroke="#111" stroke-width="2.5" paint-order="stroke">${m.body}%</text>` : '') + '</svg>';
}
// ------------------------------------------------------------- elements
const COLS = {
  pos: ['P', c => c.pos == null ? '' : c.pos],
  bar: ['', (c, i) => '<i style="background:' + esc(i.col) + '"></i>'],
  num: ['NO', (c, i) => i.num ? '#' + esc(i.num) : ''],
  drv: ['DRIVER', (c, i, o) => (o.badge ? badge(i.grp) : '') + esc(i[o.names] || i.sur)],
  cls: ['CLASS', (c, i) => esc(i.grp || i.cls)],
  gap: ['GAP', c => c.pos === 1 ? 'LEADER' : gapText(c.gap)],
  int: ['INT', c => c.pos === 1 ? '' : gapText(c.int)],
  last: ['LAST', c => lapTime(c.last)],
  best: ['BEST', c => lapTime(c.best)],
  lap: ['LAP', c => c.lap],
  gain: ['+/-', c => !c.gain ? (c.gain === 0 ? '&ndash;' : '') : c.gain > 0 ? '<span class="up">&#9650;' + c.gain + '</span>' : '<span class="down">&#9660;' + -c.gain + '</span>'],
  stops: ['STOPS', c => c.stops || ''],
  still: ['STOPPED', c => c.still == null ? '' : c.still.toFixed(1)],
  lane: ['PIT LANE', c => c.lane == null ? '' : c.lane.toFixed(1)],
  pit: ['PIT', c => c.pit ? '<span class="pit">PIT' + (c.pit_t != null ? ' ' + c.pit_t.toFixed(1) : '') + '</span>' : ''],
  stint: ['STINT', c => c.stint],
  dmg: ['DMG', c => dmgIcon(c)],
  dmgp: ['BODY %', c => c.dmg ? '<span style="color:' + (c.dmg.all > 99 ? 'inherit' : c.dmg.all > 60 ? '#f6c343' : '#ff5b5b') + '">' + c.dmg.all + '%</span>' : ''],
  wheel: ['WHEEL', c => c.wheel.length ? '<span class="whl">' + c.wheel.map(w => w ? 'FR' : 'FL').join(' ') + '</span>' : ''],
};
const DRAW = {
  title: (b, e) => { b.in.innerHTML = '<b class="acc">' + esc(e.opts.text) + '</b>'; },
  text: (b, e) => { b.in.innerHTML = '<span>' + esc(e.opts.text) + '</span>'; },
  logo: (b, e) => {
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
  tower: drawTower, map: drawMap, card: drawCard, timeline: drawTimeline, log: drawLog, comment: drawComment, radar: drawRadar,
  flag: (b, e) => {
    const f = T.flag.length ? T.flag : TOKEN ? ['1'] : [];
    b.in.innerHTML = '<b>' + esc(e.opts.text) + (e.opts.sector ? ' SECTOR ' + f.join(' + ') : '') + '</b>';
  },
};
const bar = (v, col) => '<span class="br"><i style="width:' + v + '%;background:' + col + '"></i></span>';
function drawCard(b, e) {
  const c = T.cars.find(x => x.id === T.focus), o = e.opts;
  b.in.className = 'in card';
  if (!c) { b.in.innerHTML = ''; return; }
  const i = carInfo(c.id), d = T.drv, out = [];
  if (d && o.speed) out.push('<div class="big"><b>' + d.v + '</b><small>km/h</small></div>');
  if (d && o.gear) out.push('<div class="big"><b>' + d.g + '</b><small>gear</small></div>');
  if (d && o.pedals) out.push('<div class="col w"><span>THR ' + bar(d.th, '#2ed573') + '</span><span>BRK ' + bar(d.br, '#ff5b5b') + '</span></div>');
  if (o.dmg) out.push(dmgIcon(c, o.dmgp));
  b.in.innerHTML = '<div class="ttl"><i style="background:' + esc(i.col) + '"></i><b>' + (c.pos ? 'P' + c.pos : '') + (i.num ? ' <span class="acc">#' + esc(i.num) + '</span>' : '') + ' ' + esc(i.full) + '</b>' + (c.cpos ? badge(i.grp, ' P' + c.cpos) : '') +
    (c.pit ? COLS.pit[1](c) : '') + '</div><div class="row">' + out.join('') + '</div>';
}
const EV = { contact: ['#ff5b5b', 'CONTACT'], wall: ['#ff5b5b', 'WALL'], 'wheel off': ['#ff4757', 'WHEEL LOST'], 'pit stop': ['#4fd3e0', 'PIT STOP'], 'off track': ['#f6a13c', 'OFF TRACK'], 'fastest lap': ['#b565f0', 'FASTEST LAP'], pass: ['#2ed573', 'PASS'] };
const evOn = (o, x) => EV[x.kind] && o.kinds[x.kind] && (o.future || x.t <= T.t) && (!o.focus || x.car === T.focus || x.other === T.focus);
const who = id => { const i = carInfo(id); return i.num ? '#' + i.num : i.tla; };
function lapPos(t) {                                   // time -> laps of the leader, 1.0 = the green light
  const l = S.laps; let i = 0; while (i + 1 < l.length && l[i + 1] <= t) i++;
  const a = l[i], b = i + 1 < l.length ? l[i + 1] : a + (i ? a - l[i - 1] : 100);
  return i + 1 + Math.min(1, (t - a) / (b - a));
}
function drawTimeline(b, e) {
  const o = e.opts, now = lapPos(T.t), n = o.laps, lo = Math.max(1, Math.min(now - n * (o.future ? .5 : .85), S.laps.length + 1 - n)), hi = lo + n;
  const pad = 24, X = l => pad + (l - lo) / n * (e.w - 2 * pad), y = e.h - e.fs * 1.9, parts = [];
  parts.push(`<line x1="${pad}" x2="${e.w - pad}" y1="${y}" y2="${y}" stroke="#fff" stroke-opacity=".2" stroke-width="8"/><line x1="${pad}" x2="${X(Math.max(lo, Math.min(hi, now)))}" y1="${y}" y2="${y}" stroke="#fff" stroke-opacity=".6" stroke-width="8"/>`);
  for (let l = Math.ceil(lo); l <= hi; l++) if (l <= S.laps.length) parts.push(`<line x1="${X(l)}" x2="${X(l)}" y1="${y - 8}" y2="${y + 8}" stroke="${esc(e.fg)}" stroke-width="2"/><text x="${X(l)}" y="${y + e.fs * 1.25}" fill="${esc(e.fg)}" opacity=".7" font-size="${e.fs}" text-anchor="middle">L${l}</text>`);
  const ends = [-1e9, -1e9, -1e9], rows = Math.max(1, Math.min(3, Math.floor((y - 12) / (e.fs * 1.6))));
  for (const x of S.events) {
    if (!evOn(o, x)) continue;
    const p = lapPos(x.t); if (p < lo || p > hi) continue;
    const px = X(p), [col, name] = EV[x.kind];
    parts.push(`<circle cx="${px}" cy="${y}" r="7" fill="${col}" stroke="#111" stroke-width="2"/>`);
    if (!o.labels) continue;
    const txt = name + ' ' + who(x.car) + (x.other != null ? (x.kind === 'pass' ? ' > ' : ' / ') + who(x.other) : ''), w = txt.length * e.fs * .56 + 14;
    const left = Math.max(2, Math.min(e.w - w - 2, px - w / 2)), r = ends.findIndex((v, i) => i < rows && v < left - 4);
    if (r < 0) continue;                                 // no room: the dot stays
    ends[r] = left + w; const ty = y - 16 - (r + 1) * e.fs * 1.5;
    parts.push(`<line x1="${px}" x2="${px}" y1="${ty + e.fs * 1.35}" y2="${y - 7}" stroke="${col}" stroke-width="2"/><rect x="${left}" y="${ty}" width="${w}" height="${e.fs * 1.35}" rx="4" fill="${esc(e.bg)}" stroke="${col}" stroke-width="1.5"/><text x="${left + w / 2}" y="${ty + e.fs * .7}" fill="${col}" font-size="${e.fs}" font-weight="700" text-anchor="middle" dominant-baseline="central">${esc(txt)}</text>`);
  }
  const h = '<svg>' + parts.join('') + '</svg>';
  if (b.h !== h) b.in.innerHTML = b.h = h;
}
// Which comment is up when, worked out for the whole race at once, so it is the
// same however you jump through the replay. Each stays up at least o.hold
// seconds. Where there is no time for all, the more important one is shown and
// the others are left out; your own words always go first.
const RANK = { 'wheel off': 8, wall: 7, contact: 6, start: 6, 'fastest lap': 5, 'pit stop': 4, 'off track': 3, pass: 2 };
const rank = x => x.own ? 10 : x.kind === 'pass' && /for P1(?!\d)/.test(x.say) ? 9 : RANK[x.kind] || 1;
let plan = { of: null, key: '', list: [] };
function comments(o) {
  const key = JSON.stringify([o.before, o.after, o.hold, o.only, o.kinds, o.focus && T.focus]);
  if (plan.of === S.comments && plan.key === key) return plan.list;
  const hold = Math.min(o.hold ?? 5, o.before + o.after), list = [];
  const want = (S.comments || []).filter(x => x.own || !x.wait &&  !(o.only || !o.kinds[x.kind] || (o.focus && x.car != null && x.car !== T.focus && x.other !== T.focus)));
  for (const x of [...want].sort((p, q) => rank(q) - rank(p) || p.t - q.t)) {
    const last = x.t + o.after - hold;                 // it may start late, if it still gets its time
    let a = x.t - o.before;
    for (const y of list) if (a < y.a + hold && a + hold > y.a) a = y.a + hold;       // list is in time order
    if (a > last + 1e-6) continue;
    list.push({ x, a }); list.sort((p, q) => p.a - q.a);
  }
  list.forEach((y, i) => { y.b = Math.min(y.x.t + o.after, i + 1 < list.length ? list[i + 1].a : 1e9); });
  plan = { of: S.comments, key, list };
  return list;
}
// A clip is playing: the comment on the event on screen, or nothing. clip is
// [[from, [time, kind, car, other]], ...]; camera and comment change together.
function clipComment(o, clip) {
  const [t, kind, car, other, part] = (clip.filter(c => c[0] <= T.t + .05).pop() || clip[0])[1];
  const same = x => x.kind === kind && x.car === car && (x.other ?? null) === (other ?? null);
  const l = (S.comments || []).filter(x => same(x) && (Math.abs(x.t - t) < .02 || (kind === 'pit stop' && x.told && x.t > t && x.t <= T.t)));
  let x = l.pop();                                     // a stop: how it went, once the car is out
  if (part === 'out') x = (S.comments || []).find(y => same(y) && y.told && y.t > t) || x;       // the clip of it rejoining: all of it at once
  if (x && x.late && T.t < x.t) return null;           // who wins: not before the line
  return x && (x.own || (!o.only && o.kinds[x.kind])) ? x : null;
}
const commentNow = o => T.clip ? clipComment(o, T.clip) : (comments(o).find(y => y.a <= T.t && T.t < y.b) || {}).x || null;
function drawComment(b, e) {
  const o = e.opts, x = commentNow(o);
  let txt = 'Comment bar: nothing to say at this moment', alt = '', code = '', col = '#8b93a1';
  if (x) {
    col = (EV[x.kind] || [e.acc])[0]; txt = x.own || x.say; alt = x.own ? x.alt : '';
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
const logList = o => S.events.filter(x => x.t <= T.t && EV[x.kind] && o.kinds[x.kind] && (!o.focus || x.car === T.focus || x.other === T.focus));
function drawLog(b, e) {
  const o = e.opts, list = logList(o).slice(-o.rows).reverse(), rh = e.h / o.rows;
  b.in.className = 'in log';
  const h = list.map(x => {
    const [col, name] = EV[x.kind], i = carInfo(x.car), j = x.other != null ? carInfo(x.other) : null;
    const txt = x.kind === 'pass' ? i.sur + ' passes ' + j.sur + (x.place ? ' for P' + x.place : '') : i.sur + (j ? ' / ' + j.sur : '') + (x.time ? '  ' + lapTime(x.time) : '') + (x.stop && x.stop[0] <= T.t ? '  ' + x.stop[1] : '');
    return '<div style="height:' + rh + 'px;border-left:5px solid ' + col + '"><span class="dim">L' + x.lap + '&nbsp; ' + esc(x.clock.split('.')[0]) + '</span><b style="color:' + col + '">' + name + '</b><span>' + esc(txt) + '</span></div>';
  }).join('') || '<div style="height:' + rh + 'px"><span class="dim">Event log: nothing has happened yet</span></div>';
  if (b.h !== h) b.in.innerHTML = b.h = h;
}
function drawTower(b, e) {
  const o = e.opts, cols = o.cols.filter(c => c.on), sum = cols.reduce((a, c) => a + c.w, 0) || 1;
  const head = o.head ? 1 : 0, rh = e.h / (o.rows + head);
  let cars = T.cars.filter(c => c.pos != null || o.gone), show;
  const f = cars.find(c => c.id === T.focus), need = n => (l => { if (o.watched && f && !l.includes(f) && l.length && n.includes(f)) l[l.length - 1] = f; return l; });
  const grp = c => (S.cars[c.id] || {}).grp, names = o.order === 'class' && Object.keys(S.groups || {}).length > 1 ? [...new Set(cars.map(grp))] : [];
  if (names.length > 1 && o.rows >= 2 * names.length) {      // each class under its own title, with its own places and gaps
    const sets = names.map(n => cars.filter(c => grp(c) === n)), left = sets.map(() => 0);
    for (let k = o.rows - names.length, go = true; k > 0 && go;) { go = false; sets.forEach((s, i) => { if (k > 0 && left[i] < s.length) { left[i]++; k--; go = true; } }); }
    show = sets.flatMap((s, i) => [{ title: names[i] }, ...need(s)(s.slice(0, left[i])).map(c => ({ ...c, pos: c.pos == null ? null : c.cpos, gap: c.cgap, int: c.cint, gain: c.cgain }))]);
  } else show = need(cars)(cars.slice(0, o.rows));
  if (!b.rows) { b.in.remove(); b.tw = document.createElement('div'); b.tw.className = 'tw'; b.el.append(b.tw); b.rows = {}; }
  const line = cells => cols.map((c, i) => '<div class="tc c-' + c.id + ' ' + c.al + '" style="width:' + (100 * c.w / sum) + '%">' + cells[i] + '</div>').join('');
  const put = (key, cls, top, html) => {
    let r = b.rows[key];
    if (!r) { r = b.rows[key] = document.createElement('div'); b.tw.append(r); r._h = null; }
    if (r.className !== cls) r.className = cls;
    r.style.top = top + 'px'; r.style.height = rh + 'px'; r._on = true;
    if (r._h !== html) r.innerHTML = r._h = html;
  };
  for (const r of Object.values(b.rows)) r._on = false;
  if (head) put('head', 'tr head', 0, line(cols.map(c => COLS[c.id][0])));
  show.forEach((c, i) => {
    if (c.title) return put('class ' + c.title, 'tr cls', (i + head) * rh, badge(c.title));
    const info = carInfo(c.id);
    put(c.id, 'tr' + (c.id === T.focus && o.mark ? ' focus' : '') + (c.pos == null ? ' gone' : ''), (i + head) * rh, line(cols.map(k => COLS[k.id][1](c, info, o, rh, e.w * k.w / sum))));
  });
  for (const [k, r] of Object.entries(b.rows)) if (!r._on) { r.remove(); delete b.rows[k]; }
}
function drawMap(b, e) {
  if (!S.map) { b.in.innerHTML = '<span class="dim">no map for this track</span>'; return; }
  b.in.innerHTML = '';
  const o = e.opts, key = JSON.stringify([e.w, e.h, o, e.fg, e.acc, e.fs, L.map_view, S.track]);
  const a = ((L.map_view || {}).rot || 0) * Math.PI / 180, ca = Math.cos(a), sa = Math.sin(a), mir = (L.map_view || {}).mirror ? -1 : 1;
  const turn = p => [p[0] * mir * ca - p[1] * sa, p[0] * mir * sa + p[1] * ca];
  if (b.key !== key) {
    b.key = key;
    const q = S.map.points.map(turn), xs = q.map(p => p[0]), ys = q.map(p => p[1]), pad = Math.max(o.dot, o.line) + 6 + (o.sect ? e.fs : 0);
    const x0 = Math.min(...xs), x1 = Math.max(...xs), y0 = Math.min(...ys), y1 = Math.max(...ys);
    const k = Math.max(.001, Math.min((e.w - 2 * pad) / (x1 - x0), (e.h - 2 * pad) / (y1 - y0)));
    const ox = (e.w - (x1 - x0) * k) / 2, oy = (e.h - (y1 - y0) * k) / 2;
    b.to = p => { const r = turn(p); return [ox + (r[0] - x0) * k, oy + (y1 - r[1]) * k]; };
    const pt = S.map.points.map(b.to), path = 'M' + pt.map(p => p[0].toFixed(1) + ' ' + p[1].toFixed(1)).join('L') + 'Z';
    const mark = (d, label) => {
      let i = 0; S.map.dist.forEach((v, n) => { if (Math.abs(v - d) < Math.abs(S.map.dist[i] - d)) i = n; });
      const p = pt[i], n = pt[(i + 2) % pt.length], l = Math.hypot(n[0] - p[0], n[1] - p[1]) || 1, nx = -(n[1] - p[1]) / l, ny = (n[0] - p[0]) / l, r = o.line + 4;
      return `<line x1="${p[0] - nx * r}" y1="${p[1] - ny * r}" x2="${p[0] + nx * r}" y2="${p[1] + ny * r}" stroke="${esc(e.fg)}" stroke-width="3"/>` +
        (label ? `<text x="${p[0] + nx * (r + e.fs * .75)}" y="${p[1] + ny * (r + e.fs * .75)}" fill="${esc(e.fg)}" font-size="${e.fs}" text-anchor="middle" dominant-baseline="central">${label}</text>` : '');
    };
    const old = b.el.querySelector('svg'); if (old) old.remove();
    b.el.insertAdjacentHTML('beforeend', `<svg><path d="${path}" fill="none" stroke="#000" stroke-opacity=".55" stroke-width="${o.line + 4}" stroke-linejoin="round"/>` +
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
    d._q = b.to(c.xy);
    if (Math.hypot(d._q[0] - d._p[0], d._q[1] - d._p[1]) > 60) d._p = d._q;    // a jump in the replay: no gliding
    if (me && b.g.lastChild !== d) b.g.append(d);
  }
  for (const [k, d] of Object.entries(b.dots)) if (!on.has(k)) { d.remove(); delete b.dots[k]; }
}
(function glide() {                                   // smooth between the 10 values a second
  const b = els.map;
  if (b && b.dots) for (const d of Object.values(b.dots)) {
    d._p = [d._p[0] + (d._q[0] - d._p[0]) * .2, d._p[1] + (d._q[1] - d._p[1]) * .2];
    d.setAttribute('transform', `translate(${d._p[0].toFixed(2)} ${d._p[1].toFixed(2)})`);
  }
  requestAnimationFrame(glide);
})();

// ---------------------------------------------------------------- radar
// The race HUD's own radar (rF2SkrOverlay, Overlay.cpp DrawRadar): same maths, colours and limits.
const RAD = { fade: .7, ahead: 4, behind: 5, side: 10, me: '38,255,38', other: '255,217,26', danger: '255,38,38', road: '217,224,242', roadA: .10, edgeA: .35 };
const ease = f => { f = Math.max(0, Math.min(1, f)); return f * f * (3 - 2 * f); };
let poses = null;                                     // the last two ticks, to move smoothly between them
function radarTick() {
  const r = T && T.radar; if (!r) { poses = null; return; }
  const now = performance.now(), old = poses && poses.focus === r[0][0] ? poseNow() : null, to = Object.fromEntries(r.map(c => [c[0], c]));
  const from = {};
  for (const id in to) { const a = old && old[id]; from[id] = a && Math.hypot(a[1] - to[id][1], a[2] - to[id][2]) < 30 ? a : to[id]; }
  poses = { focus: r[0][0], from, to, at: now, dur: poses ? Math.max(50, Math.min(250, now - poses.at)) : 100 };
}
function poseNow() {
  const k = Math.min(1, (performance.now() - poses.at) / poses.dur), out = {};
  for (const id in poses.to) {
    const a = poses.from[id], b = poses.to[id], c = out[id] = b.slice();
    c[1] = a[1] + (b[1] - a[1]) * k; c[2] = a[2] + (b[2] - a[2]) * k;
    c[3] = a[3] + Math.atan2(Math.sin(b[3] - a[3]), Math.cos(b[3] - a[3])) * k;
  }
  return out;
}
function blips(o, ps, focus) {                        // the cars in range, as the HUD picks them
  const me = ps[focus], s = Math.sin(me[3]), c = Math.cos(me[3]), out = [];
  const parked = me[5] && me[4] < 3.6;
  for (const id in ps) {
    const p = ps[id]; if (p === me) continue;
    const dx = p[1] - me[1], dz = p[2] - me[2], ahead = dx * s + dz * c, right = dx * c - dz * s;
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
function drawRadar(b, e) {
  if (!b.cv) { b.in.className = 'in rad'; b.cv = document.createElement('canvas'); b.cv.style.cssText = 'position:absolute;left:-13%;top:-13%;width:126%;height:126%'; b.in.replaceChildren(b.cv); }
  b.el.style.overflow = 'visible';                   // the road fades out a little past the range, as in the HUD
  b.o = e.opts; b.size = [e.w, e.h]; paintRadar(b);
}
function paintRadar(b) {
  const cv = b.cv, o = b.o, [w, h] = b.size, k = 2, g = cv.getContext('2d');
  const W = Math.round(w * 1.26 * k), H = Math.round(h * 1.26 * k);
  if (cv.width !== W || cv.height !== H) { cv.width = W; cv.height = H; }
  g.setTransform(1, 0, 0, 1, 0, 0); g.clearRect(0, 0, cv.width, cv.height);
  g.setTransform(k, 0, 0, k, W / 2, H / 2);
  const R = Math.min(w, h) / 2, range = Math.max(o.ahead, o.behind, o.side), px = R / range;
  if (TOKEN) { g.strokeStyle = 'rgba(255,255,255,.35)'; g.setLineDash([6, 6]); g.beginPath(); g.arc(0, 0, R - 2, 0, 7); g.stroke(); g.setLineDash([]); }
  if (!poses) return;
  const ps = poseNow(), me = ps[poses.focus], list = blips(o, ps, poses.focus), top = Math.max(TOKEN && !list.length ? .5 : 0, ...list.map(x => x.a));
  if (!top) return;
  if (o.road && S.road) {
    const s = Math.sin(me[3]), c = Math.cos(me[3]), keep = range * 1.5;
    const put = (x, z) => { const dx = x - me[1], dz = z - me[2]; return [(dx * c - dz * s) * px, -(dx * s + dz * c) * px]; };
    const f = (x, y) => ease((1.25 - Math.hypot(x, y) / R) / .45) * top, ew = Math.max(1.5, R * .012);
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
    S.road.forEach((path, loop) => {
      let run = []; const n = path.length;
      for (let i = 0; i < n + (loop ? 0 : 1); i++) {
        const p = path[i % n], x = (p[0] + p[2]) / 2 - me[1], z = (p[1] + p[3]) / 2 - me[2];
        if (x * x + z * z > keep * keep) { flush(run); run = []; } else run.push([...put(p[0], p[1]), ...put(p[2], p[3])]);
      }
      flush(run);
    });
  }
  const car = (x, y, rot, box, col, a) => { g.save(); g.translate(x, y); g.rotate(rot); g.fillStyle = `rgba(${col},${a})`; g.beginPath(); g.roundRect(-box[0] * px, -box[1] * px, box[0] * 2 * px, box[1] * 2 * px, box[2] * px); g.fill(); g.restore(); };
  for (const red of [false, true]) for (const x of list) if (x.red === red) car(x.right * px, -x.ahead * px, x.rot, x.box, red ? RAD.danger : RAD.other, x.a);
  car(0, 0, 0, me.slice(6), RAD.me, top);
}
// on board, cockpit, nose (rF2's own camera number). Never on the stream when rF2 does not say which camera it shows.
const onBoard = o => T.cam == null ? !!TOKEN && T.cam === undefined : T.cam <= 2 || (o.swing && T.cam === 3);
(function paint() {
  for (const id in els) { const b = els[id]; if (b.cv && b.el.style.display !== 'none' && T && S) paintRadar(b); }
  requestAnimationFrame(paint);
})();

function visible(e) {
  if (!e.on || !T) return false;
  if (e.type === 'flag' && !T.flag.length) return false;
  if (e.type === 'comment' && S && !commentNow(e.opts)) return false;
  if (e.type === 'radar' && !(T.radar && onBoard(e.opts) && (TOKEN || blips(e.opts, Object.fromEntries(T.radar.map(c => [c[0], c])), T.focus).length))) return false;
  if (e.type === 'log' && S && !logList(e.opts).length) return false;     // no empty box on the stream
  return e.when === 'before' ? T.race < 0 : e.when === 'race' ? T.race >= 0 : true;
}
function render() {
  if (!L) return;
  for (const id of Object.keys(els)) if (!L.elements[id]) { els[id].el.remove(); delete els[id]; }
  for (const [id, e] of Object.entries(L.elements)) {
    let b = els[id];
    if (!b) {
      const el = document.createElement('div'); el.dataset.id = id;
      el.innerHTML = '<div class="bg"></div><div class="in"></div>'; stage.append(el);
      b = els[id] = { el, in: el.lastChild };
      if (TOKEN) { const x = document.createElement('div'); x.className = 'x'; x.textContent = '×'; x.title = 'Hide (tick it in the list to bring it back)'; el.append(x); }
    }
    const x = Object.assign({}, e, drag && drag.now[id]);
    const show = visible(e), ghost = TOKEN && e.on && !show;
    b.el.className = 'el' + (ghost ? ' hid' : '') + (e.lock ? ' lock' : '') + (L.sel === id ? ' sel' : '');
    b.el.style.cssText = `left:${x.x}px;top:${x.y}px;width:${x.w}px;height:${x.h}px;z-index:${e.z};border-radius:${e.rad}px;opacity:${ghost ? '' : e.op / 100};` +
      `display:${show || ghost ? 'block' : 'none'};--fg:${esc(e.fg)};--bg:${esc(e.bg)};--bga:${e.bga / 100};--acc:${esc(e.acc)};--fs:${e.fs}px;font-family:'${esc(L.font)}','Segoe UI',sans-serif`;
    if (S && T && (show || ghost)) DRAW[e.type](b, x);
  }
  if (TOKEN) handles();
}

// --------------------------------------------------------------- editor
const post = m => fetch('/edit?edit=' + TOKEN, { method: 'POST', body: JSON.stringify(m) }).catch(() => {});
// the layout is kept in 1920 x 1080; you see and place it in pixels of the chosen size
const px = v => Math.round(v * (L.k || 1)), whole = v => px(v) / (L.k || 1);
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
function snap(vals, v, size) {                       // nearest line within 8 px, else itself
  let best = null;
  for (const t of vals) for (const o of size) { const d = t - (v + o); if (Math.abs(d) <= 8 && (!best || Math.abs(d) < Math.abs(best.d))) best = { d, t }; }
  return best;
}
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
    const free = ev.altKey;
    const go = (v, vals, edge) => { if (free) return v; const s = snap(vals, v, edge); if (s) { lines.push([vals === X, s.t]); return v + s.d; } return whole(v); };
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
function fit() {
  scale = Math.min(innerWidth / 1920, innerHeight / 1080);
  const t = `translate(${(innerWidth - 1920 * scale) / 2}px,${(innerHeight - 1080 * scale) / 2}px) scale(${scale})`;
  stage.style.transform = guides.style.transform = t;
}
let src, again;
const heard = [], on = (k, f) => heard.push([k, f]);
function connect() {                                  // tells Studio how big this page is
  if (src) src.close();
  src = new EventSource('/events?' + (TOKEN ? 'edit=' + TOKEN + '&' : '') + 'w=' + innerWidth + '&h=' + innerHeight);
  for (const [k, f] of heard) src.addEventListener(k, ev => { f(JSON.parse(ev.data)); if (!drag || k === 'tick') render(); });
  // Studio closed: take the overlay off the stream rather than leave old values up.
  src.onerror = () => { T = null; render(); };
}
addEventListener('resize', () => { fit(); if (!TOKEN) { clearTimeout(again); again = setTimeout(connect, 500); } }); fit();
on('static', d => { S = d; for (const b of Object.values(els)) b.el.remove(); for (const k in els) delete els[k]; });
on('layout', d => {
  if (drag) return;
  if (L && L.sel !== d.sel) more.clear();             // another one picked in Studio's list
  L = d;
  for (const id of [...more]) if (id === L.sel || !L.elements[id] || !L.elements[id].on || L.elements[id].lock) more.delete(id);
  document.body.style.background = TOKEN ? (d.back_css || '#22262d') : 'transparent';
});
on('tick', d => { T = d; radarTick(); });
let page = null;                                     // Studio has a newer page: load it
on('page', d => { if (page && page !== d) location.reload(); page = d; });
connect();
