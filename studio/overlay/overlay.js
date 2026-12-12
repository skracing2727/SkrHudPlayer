// Draws the overlay. Holds no settings: Studio pushes the race (static), the
// layout and the values (tick). With ?edit=TOKEN it also shows the handles.
'use strict';
const TOKEN = new URLSearchParams(location.search).get('edit');
const stage = document.getElementById('stage'), guides = document.getElementById('guides');
let S = null, L = null, T = null, scale = 1, drag = null;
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
  return { full: c.name, sur, ini: parts.length > 1 ? parts[0][0] + '. ' + sur : sur, tla: (k.tla || sur.slice(0, 3)).toUpperCase(), num: k.num || (S.nums || {})[id] || '', cls: c.cls, col: k.col || PAL[id % PAL.length] };
}

// Damage, laid out as TinyPedal's: a frame of 8 parts and the 4 wheels.
// rF2's order: front, front left, left, rear left, rear, rear right, right, front right.
const DENT = [[12, 0, 16, 5], [0, 0, 10, 18], [0, 20, 5, 20], [0, 42, 10, 18], [12, 55, 16, 5], [30, 42, 10, 18], [35, 20, 5, 20], [30, 0, 10, 18]];
const WHEEL = [[8, 8, 7, 14], [25, 8, 7, 14], [8, 38, 7, 14], [25, 38, 7, 14]];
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
      : m.flat >> i & 1 ? r(b, '#ff4b4b') : r(b, 'rgba(255,255,255,.55)')).join('') + (pct ? `<text x="20" y="30" fill="#fff" font-size="12" font-weight="700" text-anchor="middle" dominant-baseline="central" stroke="#111" stroke-width="2.5" paint-order="stroke">${m.body}%</text>` : '') + '</svg>';
}
// ------------------------------------------------------------- elements
const COLS = {
  pos: ['P', c => c.pos == null ? '' : c.pos],
  bar: ['', (c, i) => '<i style="background:' + esc(i.col) + '"></i>'],
  num: ['NO', (c, i) => i.num ? '#' + esc(i.num) : ''],
  drv: ['DRIVER', (c, i, o) => esc(i[o.names] || i.sur)],
  cls: ['CLASS', (c, i) => esc(i.cls)],
  gap: ['GAP', c => c.pos === 1 ? 'LEADER' : gapText(c.gap)],
  int: ['INT', c => c.pos === 1 ? '' : gapText(c.int)],
  last: ['LAST', c => lapTime(c.last)],
  best: ['BEST', c => lapTime(c.best)],
  lap: ['LAP', c => c.lap],
  gain: ['+/-', c => !c.gain ? (c.gain === 0 ? '&ndash;' : '') : c.gain > 0 ? '<span class="up">&#9650;' + c.gain + '</span>' : '<span class="down">&#9660;' + -c.gain + '</span>'],
  stops: ['STOPS', c => c.stops || ''],
  pit: ['PIT', c => c.pit ? '<span class="pit">PIT' + (c.pit_t != null ? ' ' + c.pit_t.toFixed(1) : '') + '</span>' : ''],
  stint: ['STINT', c => c.stint],
  dmg: ['DMG', c => dmgIcon(c)],
  dmgp: ['BODY %', c => c.dmg ? '<span style="color:' + (c.dmg.all > 99 ? 'inherit' : c.dmg.all > 60 ? '#f6c343' : '#ff5b5b') + '">' + c.dmg.all + '%</span>' : ''],
  wheel: ['WHEEL', c => c.wheel.length ? '<span class="whl">' + c.wheel.map(w => w ? 'FR' : 'FL').join(' ') + '</span>' : ''],
};
const DRAW = {
  title: (b, e) => { b.in.innerHTML = '<b class="acc">' + esc(e.opts.text) + '</b>'; },
  text: (b, e) => { b.in.innerHTML = '<span>' + esc(e.opts.text) + '</span>'; },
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
  tower: drawTower, map: drawMap, card: drawCard, timeline: drawTimeline, log: drawLog,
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
  b.in.innerHTML = '<div class="ttl"><i style="background:' + esc(i.col) + '"></i><b>' + (c.pos ? 'P' + c.pos : '') + (i.num ? ' <span class="acc">#' + esc(i.num) + '</span>' : '') + ' ' + esc(i.full) + '</b>' +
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
const logList = o => S.events.filter(x => x.t <= T.t && EV[x.kind] && o.kinds[x.kind] && (!o.focus || x.car === T.focus || x.other === T.focus));
function drawLog(b, e) {
  const o = e.opts, list = logList(o).slice(-o.rows).reverse(), rh = e.h / o.rows;
  b.in.className = 'in log';
  const h = list.map(x => {
    const [col, name] = EV[x.kind], i = carInfo(x.car), j = x.other != null ? carInfo(x.other) : null;
    const txt = x.kind === 'pass' ? i.sur + ' passes ' + j.sur + (x.place ? ' for P' + x.place : '') : i.sur + (j ? ' / ' + j.sur : '') + (x.time ? '  ' + lapTime(x.time) : '');
    return '<div style="height:' + rh + 'px;border-left:5px solid ' + col + '"><span class="dim">L' + x.lap + '&nbsp; ' + esc(x.clock.split('.')[0]) + '</span><b style="color:' + col + '">' + name + '</b><span>' + esc(txt) + '</span></div>';
  }).join('') || '<div style="height:' + rh + 'px"><span class="dim">Event log: nothing has happened yet</span></div>';
  if (b.h !== h) b.in.innerHTML = b.h = h;
}
function drawTower(b, e) {
  const o = e.opts, cols = o.cols.filter(c => c.on), sum = cols.reduce((a, c) => a + c.w, 0) || 1;
  const head = o.head ? 1 : 0, rh = e.h / (o.rows + head);
  let cars = T.cars.filter(c => c.pos != null || o.gone), show = cars.slice(0, o.rows);
  const f = cars.find(c => c.id === T.focus);
  if (o.watched && f && !show.includes(f) && show.length) show[show.length - 1] = f;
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
    const info = carInfo(c.id);
    put(c.id, 'tr' + (c.id === T.focus && o.mark ? ' focus' : '') + (c.pos == null ? ' gone' : ''), (i + head) * rh, line(cols.map(k => COLS[k.id][1](c, info, o))));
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
      `<path d="${path}" fill="none" stroke="${esc(e.acc)}" stroke-width="${o.line}" stroke-linejoin="round"/>` + mark(0, '') +
      (o.sect ? (S.sectors || []).map((d, i) => mark(d, 'S' + (i + 1))).join('') : '') + '<g class="cars"></g></svg>');
    b.g = b.el.querySelector('g.cars'); b.dots = {};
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

function visible(e) {
  if (!e.on || !T) return false;
  if (e.type === 'flag' && !T.flag.length) return false;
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
    }
    const g = drag && drag.id === id ? drag.now : e, x = Object.assign({}, e, g);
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
function handles(lines) {
  const e = L.sel && L.elements[L.sel];
  if (!e || !e.on) { guides.innerHTML = ''; return; }
  const g = drag && drag.id === L.sel ? drag.now : e;
  const H = e.lock ? '' : ['nw', 'n', 'ne', 'e', 'se', 's', 'sw', 'w'].map(d => {
    const l = d.includes('w') ? '-7px' : d.includes('e') ? 'calc(100% - 7px)' : 'calc(50% - 7px)', t = d[0] === 'n' ? '-7px' : d[0] === 's' ? 'calc(100% - 7px)' : 'calc(50% - 7px)';
    return `<div class="h" data-d="${d}" style="left:${l};top:${t};cursor:${d}-resize"></div>`;
  }).join('');
  guides.innerHTML = `<div class="box" style="left:${g.x - 2}px;top:${g.y - 2}px;width:${g.w + 4}px;height:${g.h + 4}px"><span class="tag"${g.y < 40 ? ' style="bottom:auto;top:100%;margin-top:4px"' : ''}>${esc(e.name)}  ${Math.round(g.x)}, ${Math.round(g.y)}  ${Math.round(g.w)} × ${Math.round(g.h)}${e.lock ? '  locked' : ''}</span>${H}</div>` +
    (lines || []).map(([v, p]) => `<div class="gl" style="${v ? `left:${p}px;top:0;width:2px;height:1080px` : `top:${p}px;left:0;height:2px;width:1920px`}"></div>`).join('');
}
function snap(vals, v, size) {                       // nearest line within 8 px, else itself
  let best = null;
  for (const t of vals) for (const o of size) { const d = t - (v + o); if (Math.abs(d) <= 8 && (!best || Math.abs(d) < Math.abs(best.d))) best = { d, t }; }
  return best;
}
if (TOKEN) {
  addEventListener('pointerdown', ev => {
    if (!L) return;
    const h = ev.target.closest('.h'), el = ev.target.closest('.el'), id = h ? L.sel : el && el.dataset.id;
    if (id !== L.sel) { L.sel = id || null; post({ select: L.sel }); render(); }
    if (!id || L.elements[id].lock) return;
    const { x, y, w, h: hh } = L.elements[id];
    drag = { id, d: h ? h.dataset.d : '', sx: ev.clientX, sy: ev.clientY, from: { x, y, w, h: hh }, now: { x, y, w, h: hh } };
    ev.preventDefault();
  });
  addEventListener('pointermove', ev => {
    if (!drag) return;
    const dx = (ev.clientX - drag.sx) / scale, dy = (ev.clientY - drag.sy) / scale, f = drag.from, d = drag.d, n = Object.assign({}, f), lines = [];
    const X = [0, 960, 1920], Y = [0, 540, 1080];
    for (const [k, e] of Object.entries(L.elements)) if (k !== drag.id && e.on) { X.push(e.x, e.x + e.w); Y.push(e.y, e.y + e.h); }
    const free = ev.altKey;
    const go = (v, vals, edge) => { if (free) return v; const s = snap(vals, v, edge); if (s) { lines.push([vals === X, s.t]); return v + s.d; } return Math.round(v); };
    if (!d) { n.x = go(f.x + dx, X, [0, f.w / 2, f.w]); n.y = go(f.y + dy, Y, [0, f.h / 2, f.h]); }
    if (d.includes('e')) n.w = Math.max(20, go(f.x + f.w + dx, X, [0]) - f.x);
    if (d.includes('s')) n.h = Math.max(14, go(f.y + f.h + dy, Y, [0]) - f.y);
    if (d.includes('w')) { n.x = Math.min(go(f.x + dx, X, [0]), f.x + f.w - 20); n.w = f.x + f.w - n.x; }
    if (d[0] === 'n') { n.y = Math.min(go(f.y + dy, Y, [0]), f.y + f.h - 14); n.h = f.y + f.h - n.y; }
    if (!d) { n.x = Math.max(0, Math.min(1920 - n.w, n.x)); n.y = Math.max(0, Math.min(1080 - n.h, n.y)); }
    for (const k in n) n[k] = Math.round(n[k]);
    drag.now = n; render(); handles(lines);
  });
  addEventListener('pointerup', () => {
    if (!drag) return;
    const { id, now, from } = drag; drag = null;
    if (JSON.stringify(now) !== JSON.stringify(from)) { Object.assign(L.elements[id], now); post({ id, box: now }); }
    render();
  });
  addEventListener('keydown', ev => {
    const m = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] }[ev.key], e = L && L.elements[L.sel];
    if (ev.ctrlKey && ev.key.toLowerCase() === 'z') { post({ undo: 1 }); return; }
    if (!m || !e || e.lock) return;
    const k = ev.shiftKey ? 10 : 1;
    e.x = Math.max(0, Math.min(1920 - e.w, e.x + m[0] * k)); e.y = Math.max(0, Math.min(1080 - e.h, e.y + m[1] * k));
    post({ id: L.sel, box: { x: e.x, y: e.y, w: e.w, h: e.h } }); render(); ev.preventDefault();
  });
}

// ------------------------------------------------------------ connection
function fit() {
  scale = Math.min(innerWidth / 1920, innerHeight / 1080);
  const t = `translate(${(innerWidth - 1920 * scale) / 2}px,${(innerHeight - 1080 * scale) / 2}px) scale(${scale})`;
  stage.style.transform = guides.style.transform = t;
}
addEventListener('resize', fit); fit();
const src = new EventSource('/events' + (TOKEN ? '?edit=' + TOKEN : ''));
const on = (k, f) => src.addEventListener(k, ev => { f(JSON.parse(ev.data)); if (!drag || k === 'tick') render(); });
on('static', d => { S = d; for (const b of Object.values(els)) b.el.remove(); for (const k in els) delete els[k]; });
on('layout', d => {
  if (drag) return; L = d;
  document.body.style.background = TOKEN ? (d.back_css || '#22262d') : 'transparent';
});
on('tick', d => { T = d; });
// Studio closed: take the overlay off the stream rather than leave old values up.
src.onerror = () => { T = null; render(); };
