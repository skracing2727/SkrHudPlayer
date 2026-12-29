// Draws the telemetry page: graphs over the distance round the lap, and small gauges. Like overlay.js it holds
// no settings: Studio pushes the race (static), the layout and the time (tick), and the readings of one lap of
// one car are fetched once and kept. With ?edit=TOKEN it also shows the handles.
// Every reading is drawn at its own time and place. Where there are more readings than pixels, each pixel column
// gets its lowest and its highest one. Nothing is smoothed or left out.
'use strict';
const TOKEN = new URLSearchParams(location.search).get('edit');
const stage = document.getElementById('stage'), guides = document.getElementById('guides');
let S = null, L = null, T = null, scale = 1, drag = null;
let dirty = 1, frameNo = 0, beat = 0;                 // dirty: something else than the time changed
const more = new Set();                               // editor: elements selected besides L.sel (Ctrl+click)
const els = {};
if (TOKEN) document.body.classList.add('edit');

const esc = s => String(s == null ? '' : s).replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
const lapTime = (s, d = 3) => { if (s == null) return ''; s = +s.toFixed(d); const m = Math.floor(s / 60); return m + ':' + (s - m * 60).toFixed(d).padStart(d ? 3 + d : 2, '0'); };   // rounded first: never 1:60.0
const set = v => v == null || v === '' || !isFinite(v) ? null : +v;      // a limit from the layout; null = by the values ('auto', an empty box)
const list = v => v == null ? [] : Array.isArray(v) ? v : [v];

// ---------------------------------------------------------------- clock
// Ticks come about 10 times a second; between them the page runs its own clock. It is pulled gently to the
// ticks (they arrive a little early or late), but a jump, a pause or another speed is followed at once.
const HOLD = .5;                                      // s: no tick for so long = stand still
const C = { t: 0, at: 0, rate: 0 };
const now = () => C.t + Math.min(HOLD, (performance.now() - C.at) / 1000) * C.rate;
function setClock(d) {
  const was = now(), rate = d.rate == null ? 1 : d.rate, err = d.t - was;
  C.t = !T || !rate || rate !== C.rate || Math.abs(err) > Math.max(.05, .25 * Math.abs(rate)) ? d.t : was + err * .15;
  C.at = performance.now(); C.rate = rate;
}

// ------------------------------------------------------- laps of readings
const KEEP = 12, laps = new Map();                    // 'car|lap' -> its readings; laps in use are never thrown away
const lower = (a, x) => { let lo = 0, hi = a.length; while (lo < hi) { const m = lo + hi >> 1; if (a[m] < x) lo = m + 1; else hi = m; } return lo; };      // first index with a[i] >= x
const upto = (a, x) => { let lo = 0, hi = a.length; while (lo < hi) { const m = lo + hi >> 1; if (a[m] <= x) lo = m + 1; else hi = m; } return lo - 1; };      // last index with a[i] <= x, or -1
const farthest = d => { const r = new Float64Array(d.length); let m = -Infinity; for (let i = 0; i < d.length; i++) { if (d[i] > m) m = d[i]; r[i] = m; } return r; };      // the farthest it had been: rises also where the car goes back
let wants = new Map();                                // car -> the channels its elements need
function channels(e) {
  const o = e.opts;
  if (e.type === 'wheel') return list(o.ch || 'Steering');
  if (e.type === 'tyres') return list(o.ch || 'Tyre Temp Inner').slice(0, 1).flatMap(f => WHEELS.map(w => f + ' ' + w));
  if (e.type === 'bar') return list(o.ch || ['Throttle', 'Brake']);
  if (e.type === 'delta') return [];
  return list(o.ch || 'Speed').slice(0, 4);
}
const carOf = e => { const c = e.opts.car; return c == null || c === 'focus' ? (T ? T.focus : null) : +c; };
const battles = e => (e.type === 'graph' || e.type === 'delta') && e.opts.ref === 'battle';
const rivalAt = (car, t) => { const r = ((S && S.rivals || {})[car] || []).find(x => x[0] <= t && t < x[1]); return r ? r[2] : null; };      // the car it is battling, as Studio worked it out
const refCar = e => battles(e) ? rivalAt(carOf(e), now()) : (e.type === 'graph' || e.type === 'delta') && e.opts.ref && typeof e.opts.ref === 'object' ? +e.opts.ref.car : null;
const SOON = 5;                                       // s: the next rival's lap is fetched so long before
const soonCar = e => battles(e) ? rivalAt(carOf(e), now() + SOON) : null;
let fought = '';
function fights() {                                   // another rival: other cars and channels are needed
  const k = Object.values(L.elements).filter(e => e.on && battles(e)).map(e => refCar(e) + '>' + soonCar(e)).join('|');
  if (k !== fought) { fought = k; findWants(); }
}
function findWants() {
  wants = new Map();
  if (L) for (const e of Object.values(L.elements)) if (e.on) for (const c of [carOf(e), refCar(e), soonCar(e)]) if (c != null) {
    if (!wants.has(c)) wants.set(c, new Set(['Speed']));      // Speed always: every other element finds the car's place with it
    for (const n of channels(e)) wants.get(c).add(n);
  }
}
function lapOf(car, lap) {                            // the readings of a lap; what is not here yet is asked for
  const k = car + '|' + lap;
  let r = laps.get(k);
  if (!r) laps.set(k, r = { k, car, lap, ch: {}, miss: {}, ok: false, gone: false, ver: 0, at: S.at, asked: new Set(), next: 0, tries: 0 });
  r.used = frameNo;
  if (r.at !== S.at) Object.assign(r, { at: S.at, asked: new Set(), gone: false, next: 0, tries: 0 });      // new readings: the old ones stay up until they are here
  if (!r.gone && performance.now() >= r.next) {
    const need = [...wants.get(car) || ['Speed']].filter(n => !r.asked.has(n));
    if (need.length) load(r, need);
  }
  return r;
}
function load(r, need) {                              // S.at and not S.rev tells old answers: Studio counts from 1 again when it is started again
  const at = S.at;
  for (const n of need) r.asked.add(n);
  fetch('/telemetry/trace?car=' + r.car + '&lap=' + r.lap + '&ch=' + need.map(encodeURIComponent).join(',') + '&rev=' + S.rev).then(a => {
    if (a.status === 404) return null;
    if (!a.ok) throw new Error(a.status);
    return a.json();
  }).then(j => {
    if (!S || S.at !== at || r.at !== at || laps.get(r.k) !== r) return;      // an answer about another race
    dirty++; r.tries = 0;
    if (j) take(r, j); else { r.gone = true; r.ok = false; }
  }).catch(() => {                                     // asked again, more and more slowly
    if (r.at !== at) return;
    for (const n of need) r.asked.delete(n);
    const ms = Math.min(10000, 500 * 2 ** r.tries++);
    r.next = performance.now() + ms; dirty++; setTimeout(() => { dirty++; }, ms + 20);      // also while the replay is paused, when nothing else would ask
  });
}
// s: a value is shown so long after the last reading there is, or 3 times as long as it is between two. After that the file has ended.
const HOLDS = 1;
const nums = a => { const r = new Float64Array(a.length); for (let i = 0; i < a.length; i++) r[i] = a[i] == null ? NaN : a[i]; return r; };
function take(r, j) {
  Object.assign(r, { ok: true, t0: j.t0, t1: j.t1, time: j.time, whole: j.whole, length: j.length || S.length });
  for (const [n, c] of Object.entries(j.ch || {})) {
    delete r.miss[n];
    if (!c.t.length) { r.miss[n] = 'no readings in this lap'; delete r.ch[n]; continue; }
    const t = nums(c.t), d = nums(c.d), v = nums(c.v);
    let lo = Infinity, hi = -Infinity;
    for (let i = 0; i < v.length; i++) { if (v[i] < lo) lo = v[i]; if (v[i] > hi) hi = v[i]; }
    r.ch[n] = { unit: c.unit || '', src: c.src, step: !!c.step, range: c.range, t, d, v, rm: farthest(d), lo, hi, hold: c.step ? HOLDS : Math.max(HOLDS, 3 * (t[t.length - 1] - t[0]) / Math.max(1, t.length - 1)) };
  }
  for (const [n, why] of Object.entries(j.missing || {})) { r.miss[n] = why; delete r.ch[n]; }
  if (j.pos && j.pos.t.length) r.way = { t: nums(j.pos.t), d: nums(j.pos.d) };
  r.pos = place(r); r.deltas = {}; r.ver++;
}
function place(r) {                                   // where the car is at a time. Not from a stepped channel: that has a reading only where it changed
  let c = r.way || (r.ch.Speed && !r.ch.Speed.step ? r.ch.Speed : null);
  if (!c) for (const n in r.ch) if (!c || (c.step && !r.ch[n].step) || (c.step === r.ch[n].step && r.ch[n].t.length > c.t.length)) c = r.ch[n];
  if (!c) return null;
  const t = [...c.t], d = [...c.d];
  const hold = c.hold || HOLDS, gap = t[0] - r.t0, last = t[t.length - 1];
  if (gap > 0 && gap <= hold && d[0] >= 0 && d[0] < 1 + 120 * gap) { t.unshift(r.t0); d.unshift(0); }      // the line itself, exactly. Not for a grid beyond the line: no car gets there in that time
  if (r.whole && r.t1 > last && r.t1 - last <= hold) { t.push(r.t1); d.push(r.length); }
  const T1 = Float64Array.from(t), D1 = Float64Array.from(d);
  const rm = farthest(D1), back = D1.findIndex(x => x !== x); let e = back < 0 ? D1.length - 1 : back - 1; while (e > 0 && !(rm[e] > rm[e - 1])) e--;
  return { t: T1, d: D1, rm, hold, end: T1[Math.max(0, e)] };      // end: when it last got any further
}
function drop() {                                     // the longest unused go first
  let n = laps.size; if (n <= KEEP) return;
  const full = [...laps.values()].filter(r => !r.gone); n = full.length;      // that a car has no such lap costs nothing to keep, and asking again does
  for (const r of full.sort((a, b) => a.used - b.used)) {
    if (n <= KEEP || r.used >= frameNo - 1) return;
    laps.delete(r.k); n--;
  }
}
const between = (a, b, k) => a + (b - a) * k;
function distAt(p, t) {                                // NaN where the readings do not say: the file begins later or has ended
  const i = upto(p.t, t), n = p.t.length - 1;
  if (t < p.t[0] - p.hold || t > p.t[n] + p.hold) return NaN;
  if (i < 0) return p.d[0];
  return i + 1 < p.t.length ? between(p.d[i], p.d[i + 1], (t - p.t[i]) / (p.t[i + 1] - p.t[i])) : p.d[i];
}
const lapNow = {};                                    // car -> [frame, lap]
function lapAt(car, t) {                              // which lap the car is in: by the crossings, as the tick comes a little late
  const m = lapNow[car];
  if (m && m[0] === frameNo) return m[1];
  let n = null;
  const known = S.laps && S.laps[car];                 // [[lap, t0, t1], ...], if Studio sends them
  if (known) n = (known.find(l => l[1] <= t && (l[2] == null || t < l[2])) || (known.length && t >= known[known.length - 1][1] && t <= known[known.length - 1][2] + .002 ? known[known.length - 1] : [null]))[0];      // the very end of the replay still is in the last lap
  else {
    n = (T.laps || {})[car]; if (n == null) n = T.lap;
    const w = m && m[1] != null && laps.get(car + '|' + m[1]);
    if (w && w.ok && t >= w.t0 && (w.t1 == null || t < w.t1 + 5)) n = m[1];      // still in the lap it was in, or just out of it
    else if (n == null && car !== T.focus) n = +((T.best || {})[car] || 1);      // a fixed car drives on when the one on camera is in no lap
    for (let k = 0, up = false; n != null && k < 60; k++) {
      let r = laps.get(car + '|' + n);
      if (r && r.at !== S.at) r = lapOf(car, n);      // of before: asked for again, so that old times cannot lead the way for long
      // a car a lap down has no such lap yet and is in an earlier one; after its last lap there is none
      if (r && r.gone) { n = up || n <= 1 ? null : n - 1; continue; }
      if (!r || !r.ok) break;                          // to be fetched, then looked at again
      r.used = frameNo;
      if (t < r.t0) { if (up) { n = null; break; } n = n > 1 ? n - 1 : null; } else if (r.t1 != null && t >= r.t1) { n++; up = true; } else break;
    }
  }
  lapNow[car] = [frameNo, n];
  return n;
}
// The reference of a lap: {car, lap} or null when there is none (yet); self = this lap is the reference itself
function refOf(e, car, lap) {
  const o = e.opts.ref, best = c => { const b = (T.best || {})[c]; return b == null ? null : +b; };
  let c = car, n = null, name = '', live = false;
  if (!o || o === 'none') return null;
  if (o === 'battle') {
    c = rivalAt(car, now()); if (c == null) return null;
    const i = carInfo(c); n = lap; name = (i.num ? '#' + i.num + ' ' : '') + i.name; live = true;      // live: only what it has driven by now
  } else if (o === 'best') { n = best(car); name = 'BEST'; } else if (o === 'last') { n = lap - 1; name = 'LAST'; } else if (typeof o === 'object') {
    c = +o.car; n = o.lap === 'same' || o.lap == null ? lap : o.lap === 'best' ? best(c) : +o.lap;
    const z = laps.get(c + '|' + n), i = /* who drove that lap */ carInfo(c, z && z.ok && z.t1 != null ? Math.min(z.t1, now()) : now()); name = c === car ? '' : (i.num ? '#' + i.num + ' ' : '') + i.name;
  }
  return n == null || n < 1 ? null : { car: c, lap: n, name, live, self: c === car && n === lap };
}
// live (the car it is battling): the gap on the track itself, as one of the two laps may have a pit stop in it; and a reading
// is there from when both have come by that place, not when only the first of the two has
function deltaOf(r, q, live) {                        // time lost (+) or gained (-) against q at the same place, for every reading of r
  const k = q.k + '/' + q.ver + (live ? '/live' : '');
  if (r.deltas[k]) return r.deltas[k];
  const p = r.pos, z = q.pos, v = new Float64Array(p.t.length), at = live ? Float64Array.from(p.t) : p.t;
  let lo = Infinity, hi = -Infinity;
  let over = false;                                    // back in its garage: there is nothing to compare on a lap it did not go on with
  for (let i = 0; i < v.length; i++) {
    const d = p.d[i], j = lower(z.rm, d);              // when the reference first got there
    v[i] = NaN; over = over || d !== d;
    if (over || d < 0 || j >= z.t.length || (!j && z.rm[0] > d)) continue;
    const t = j ? between(z.t[j - 1], z.t[j], (d - z.rm[j - 1]) / (z.rm[j] - z.rm[j - 1])) : z.t[0];
    v[i] = live ? p.t[i] - t : p.t[i] - r.t0 - (t - q.t0); if (live) at[i] = Math.max(p.t[i], t);
    if (i && d <= p.rm[i - 1]) continue;               // a car that stands still does not stretch the scale
    if (v[i] < lo) lo = v[i]; if (v[i] > hi) hi = v[i];
  }
  if (live) for (let i = 1; i < at.length; i++) at[i] = Math.max(at[i], at[i - 1]);
  const T1 = [], D1 = [], V1 = [], R1 = [];            // and broken where the channels are: no reading for half a second
  for (let i = 0; i < v.length; i++) {
    if (i && p.t[i] - p.t[i - 1] > .5) { T1.push(at[i - 1] + 1e-4); D1.push(p.d[i - 1]); V1.push(NaN); R1.push(p.rm[i - 1]); }
    T1.push(at[i]); D1.push(p.d[i]); V1.push(v[i]); R1.push(p.rm[i]);
  }
  const old = Object.keys(r.deltas); if (old.length > 3) delete r.deltas[old[0]];      // one each for several elements
  r.deltas[k] = { unit: 's', step: false, t: Float64Array.from(T1), d: Float64Array.from(D1), v: Float64Array.from(V1), rm: Float64Array.from(R1), lo, hi, hold: p.hold };
  return r.deltas[k];
}
// The place on the line of a channel at time t: i = the last reading, v = its value as it was read,
// t, d, y = how far the line has come (on its way to the next reading, or level for a stepped channel)
function tipOf(c, t, pos) {
  const i = upto(c.t, t);
  if (i < 0) return null;
  const v = c.v[i], n = i + 1 < c.t.length, k = n ? (t - c.t[i]) / (c.t[i + 1] - c.t[i]) : 0;
  if (!n && t > c.t[i] + c.hold) return { i, v: NaN, t: c.t[i], d: c.d[i], y: NaN };      // the readings have ended: the line stays, there is no value
  const to = n && c.v[i + 1] === c.v[i + 1];
  return { i, v, t: c.step || (n && to) ? t : c.t[i], d: c.step ? distAt(pos, t) : n && to ? between(c.d[i], c.d[i + 1], k) : c.d[i], y: c.step || !to ? v : between(v, c.v[i + 1], k) };
}

// a stepped channel holds its last value to the end of a lap that is over
const endOf = (c, r) => c.step && r.whole && r.t1 - c.t[c.t.length - 1] <= c.hold ? { t: r.t1, d: r.length, y: c.v[c.v.length - 1] } : null;

// ---------------------------------------------------------------- looks
const WHEELS = ['FL', 'FR', 'RL', 'RR'];
// a channel keeps its colour wherever it is shown. The four after each other were checked for colour blindness on the dark panel.
const FOUR = ['#35c3d6', '#f0913a', '#b57bee', '#e8d44d'];
const COL = { Throttle: '#2ed573', Brake: '#ff5b5b', 'Throttle Pedal': '#b9f27c', 'Brake Pedal': '#ffb199', Clutch: '#5aa2ff', Speed: '#4fd3e0', 'Engine RPM': '#f2cf45', Gear: '#c79bff', Steering: '#f58a3c', FL: FOUR[0], FR: FOUR[1], RL: FOUR[2], RR: FOUR[3] };
const GAIN = '#2ed573', LOSS = '#ff5b5b', PANEL = '#14171d';
const plain = n => n.replace(/ Filtered$/, ''), corner = n => (n.match(/ (FL|FR|RL|RR)$/) || [])[1];
const colour = (e, n, i) => (e.opts.cols || {})[n] || COL[plain(n)] || COL[corner(n)] || FOUR[i % 4];
const NAMES = { 'Engine RPM': 'RPM' }, TAGS = { Throttle: 'THR', Brake: 'BRK', Clutch: 'CLU', Speed: 'KM/H' };
const label = n => NAMES[plain(n)] || plain(n);
const tagOf = n => TAGS[plain(n)] || corner(n) || label(n).split(' ').map(w => w.slice(0, 3)).slice(-1)[0].toUpperCase();
const unitOf = u => u === 'C' ? '°C' : u;
const DEC = { 'km/h': 0, '%': 0, rpm: 0, C: 0, N: 0, Nm: 0, G: 2, s: 2, kPa: 1, mm: 1, deg: 1 };
const show = (c, n, v) => v == null || v !== v ? '–' : plain(n) === 'Gear' ? (v < 0 ? 'R' : v === 0 ? 'N' : String(v)) : plain(n) === 'Steering' && Math.round(v) ? (v < 0 ? 'L ' : 'R ') + Math.abs(v).toFixed(0) : v.toFixed(c && DEC[c.unit] != null ? DEC[c.unit] : 2).replace(/^-(0(\.0*)?)$/, '$1');
const signed = (v, d = 2) => v == null || v !== v ? '–' : (+v.toFixed(d) > 0 ? '+' : +v.toFixed(d) < 0 ? '−' : '') + Math.abs(v).toFixed(d);
const glass = (c, a) => { const p = [1, 3, 5].map(i => parseInt(String(c).slice(i, i + 2), 16)); return p.some(isNaN) ? esc(c) : 'rgba(' + p.join(',') + ',' + a / 100 + ')'; };      // the panel: a colour one can see through
function mix(a, b, k) {                                // two #rrggbb colours
  const p = c => [1, 3, 5].map(i => parseInt(c.slice(i, i + 2), 16)), x = p(a), y = p(b);
  return x.some(isNaN) || y.some(isNaN) ? a : '#' + x.map((v, i) => Math.round(v + (y[i] - v) * k).toString(16).padStart(2, '0')).join('');
}
// the lines of one lane: the short name at each, its name at the right and its colour. Two that would look the same
// (inner, centre and outer of one tyre; front and rear) are told apart by the words that differ
function tell(l, cols) {
  const ws = l.ch.map(k => k.n.split(' ')), com = ws[0].filter(w => ws.every(x => x.includes(w))), tags = l.ch.map(k => tagOf(k.n)), wheels = l.ch.every(k => corner(k.n));
  const mixed = l.ch.length > 1 && (new Set(tags).size < tags.length || (wheels && new Set(l.ch.map(k => k.n.slice(0, -3))).size > 1)), seen = new Set();
  l.ch.forEach((k, i) => {
    const rest = ws[i].filter(w => !com.includes(w));
    k.tag = mixed && rest.length ? rest.map(w => w.slice(0, rest.length > 1 ? 3 : 6)).join(' ').toUpperCase() : tags[i];
    k.nm = mixed ? rest.join(' ') || label(k.n) : wheels ? corner(k.n) : label(k.n);
    if (seen.has(k.col) && !(cols || {})[k.n]) k.col = FOUR.find(c => !seen.has(c)) || k.col;
    seen.add(k.col);
  });
  l.head = !wheels ? '' : mixed ? com.join(' ') : l.ch[0].n.slice(0, -3);      // four wheels: what it is once, over the lines
}
// a text made narrower when there is less room than it needs; nothing where it could not be read
function fitted(c, e, s, k, x, y, room, a) { font(c, e, k); const w = c.measureText(s).width; if (room < w * .5) return; if (room < w) font(c, e, k * room / w); text(c, s, x, y, e.fg, 'left', a); }
const pedal = n => /^(Throttle|Brake|Clutch)( Pedal)?$/.test(plain(n)), even = n => /^(Steering|G |Yaw|Pitch Rate|Roll)/.test(n);
// channels that can be read off one scale share a lane; anything else gets a lane of its own, never a second scale
const laneKey = (n, u) => pedal(n) ? 'pedals' : u + '|' + n.replace(/ (FL|FR|RL|RR)$/, '').replace(/ (Inner|Centre|Outer)$/, '').replace(/^(Front|Rear) /, '');
function carInfo(id, at = now()) {                                 // a shared car: who drives it at that moment
  const c = (S && S.byId[id]) || { id, name: 'Car ' + id, tla: String(id), num: '', colour: '#9aa7b8' }, n = (c.names || []).filter(x => x[0] <= at).pop();
  return n && n[1] !== c.name ? Object.assign({}, c, { name: n[1], tla: n[2] }) : c;
}
const why = (r, names) => { const by = {}; for (const n of names) { const k = n.replace(/ (FL|FR|RL|RR)$/, ''), l = by[r.miss[n]] = by[r.miss[n]] || []; if (!l.includes(label(k))) l.push(label(k)); } return Object.entries(by).map(([w, n]) => n.join(', ') + ': ' + w).join('. '); };
function font(c, e, k = 1, bold) { c.font = (bold ? 700 : 400) + ' ' + (e.fs * k).toFixed(2) + 'px "' + String(L.font || 'Bahnschrift').replace(/"/g, '') + '","Segoe UI",sans-serif'; if ('fontStretch' in c) c.fontStretch = 'semi-condensed'; }
function text(c, s, x, y, col, align = 'left', a = 1) { c.textAlign = align; c.textBaseline = 'middle'; c.globalAlpha = a; c.fillStyle = col; c.fillText(s, x, y); c.globalAlpha = 1; }
function round(c, x, y, w, h, r) { r = Math.max(0, Math.min(r, w / 2, h / 2)); c.beginPath(); c.moveTo(x + r, y); c.arcTo(x + w, y, x + w, y + h, r); c.arcTo(x + w, y + h, x, y + h, r); c.arcTo(x, y + h, x, y, r); c.arcTo(x, y, x + w, y, r); c.closePath(); }
function steps(lo, hi, most, whole) {                  // a round step for at most so many of them
  const raw = Math.max((hi - lo) / Math.max(1, most), 1e-9), p = 10 ** Math.floor(Math.log10(raw));
  const s = [1, 2, 2.5, 5, 10].map(m => m * p).find(s => s >= raw * .999);
  return whole ? Math.max(1, Math.ceil(s)) : s;
}
const ticks = (lo, hi, s) => { const o = []; for (let i = Math.ceil(lo / s - 1e-6); i * s <= hi + s * 1e-6; i++) o.push(i * s || 0); return o; };
const tickText = (v, s) => Math.abs(v) >= 10000 ? v.toLocaleString('en-GB') : v.toFixed(Math.max(0, Math.min(3, -Math.floor(Math.log10(s) + 1e-9) + (/^25/.test(String(s).replace(/[0.]/g, '')) ? 1 : 0)))).replace('-', '−');

// ------------------------------------------------------------- pictures
function canvas(b, name, e, w = e.w, into = b.pics) {  // one of the element's pictures, as sharp as the page is shown
  let k = b.cv[name];
  if (!k) { k = document.createElement('canvas'); k.className = name; k.c = k.getContext('2d'); b.cv[name] = k; if (name === 'ref') (into === b.win ? b.cv.back : b.cv.base).after(k); else into.append(k); }
  const pw = Math.max(1, Math.round(w * b.q)), ph = Math.max(1, Math.round(e.h * b.q));
  if (k.width !== pw || k.height !== ph) { k.width = pw; k.height = ph; }
  k.c.setTransform(pw / w, 0, 0, ph / e.h, 0, 0);
  return k.c;
}
const wipe = (c, e) => c.clearRect(0, 0, e.w, e.h);
function panel(b, e) {                                  // the lowest picture, with the see-through panel on it
  const c = canvas(b, 'base', e); wipe(c, e); c.fillStyle = glass(e.bg, e.bga); round(c, 0, 0, e.w, e.h, e.rad); c.fill(); return c;
}
const looks = e => [e.w, e.h, e.fs, e.fg, e.bg, e.bga, e.rad, e.acc, L.font, JSON.stringify(e.opts)].join('|');
// Readings a..b as a path. s: where they are (distance or time), in pixels ox + s * kx. More than one in a pixel
// column: the lowest and the highest, in the order they came, and the last. tip: how far the line has come.
// base: the same as an area down to that height. Nothing to draw between readings without a value.
function trail(c, s, v, a, b, kx, ox, Y, step, q, tip, base, back = 0) {
  let open = false, bk = 0, n = 0, lo = 0, hi = 0, xl = 0, xh = 0, il = 0, ih = 0, xe = 0, ye = 0;
  const flush = () => { if (n > 1) { if (il < ih) { c.lineTo(xl, lo); c.lineTo(xh, hi); } else { c.lineTo(xh, hi); c.lineTo(xl, lo); } c.lineTo(xe, ye); } n = 0; };
  const close = () => { flush(); if (open && base != null) { c.lineTo(xe, base); c.closePath(); } open = false; };
  for (let i = a; i <= b; i++) {
    const val = v[i], p = s[i];
    if (val !== val || p !== p) { close(); continue; }
    const x = ox + p * kx, y = Y(val), k = Math.floor(p * kx * q);
    if (!open) {
      if (base != null) { c.moveTo(x - back, base); c.lineTo(x - back, y); } else c.moveTo(x, y);
      c.lineTo(x, y); open = true;                     // a single reading is a dot
    } else if (k !== bk) { flush(); if (step) c.lineTo(x, ye); c.lineTo(x, y); }
    if (!n || y < lo) { lo = y; xl = x; il = i; }
    if (!n || y > hi) { hi = y; xh = x; ih = i; }
    bk = k; n++; xe = x; ye = y;
  }
  if (tip && open && tip[0] === tip[0] && tip[1] === tip[1]) { flush(); xe = ox + tip[0] * kx; if (step) c.lineTo(xe, ye); ye = Y(tip[1]); c.lineTo(xe, ye); }
  close();
}

// --------------------------------------------------------------- graphs
const LINE = 3, THIN = 2;                            // px at 1080p
const refCol = c => mix(c, '#e6ebf2', .55);
function graph(b, e, now) {
  const o = e.opts, car = carOf(e), lap = lapAt(car, now), r = lapOf(car, lap), delta = e.type === 'delta';
  const time = o.x === 'time', roll = o.span != null && o.span !== 'lap' && +o.span > 0 ? +o.span : 0;
  const names = delta ? ['Delta'] : channels(e).filter(n => r.ch[n]);
  // the parts to show: this lap, and when rolling what came before it as far as it can be seen
  const part = n => {
    const rec = n === lap ? r : lapOf(car, n), f = refOf(e, car, n), q = f && !f.self ? lapOf(f.car, f.lap) : null, ref = q && q.ok && q.pos ? q : null;
    return { lap: n, r: rec, f, ref, ch: !rec.ok ? {} : delta ? (ref && rec.pos ? { Delta: deltaOf(rec, ref, f.live) } : {}) : rec.ch };
  };
  const parts = [part(lap)], me = parts[0], head = time ? now - r.t0 : distAt(r.pos, now);
  me.off = 0;
  if (roll) for (let n = lap - 1, off = 0; n >= 1 && parts.length < 4; n--) {
    if (head - roll >= off) break;
    const p = part(n); if (!p.r.ok) break;
    off -= time ? p.r.t1 - p.r.t0 : p.r.length; p.off = off; parts.push(p);
  }
  const key = [looks(e), b.q, S.rev, S.at, car, carInfo(car).name, me.f && me.f.name, ...parts.map(p => p.r.k + '.' + p.r.ver + (p.ref ? '/' + p.ref.k + '.' + p.ref.ver : p.f && p.f.self ? '/self' : ''))].join('|');
  if (b.key !== key) { b.key = key; b.g = frame(b, e, { names, parts, me, time, roll, delta, r, car, lap }); b.live = null; b.said = null; window_(b, String(roll > 0) + (areas(b.g) ? 'a' : '')); }
  const g = b.g;
  if (roll) rolling(b, e, g, parts, head, now); else whole(b, e, g, me, head, now);
  if (g.gut && b.said !== beat && !(b.on && now - r.t0 < .1 && names.some(n => r.ch[n] && upto(r.ch[n].t, now) < 0))) { b.said = beat; readout(b, e, g, me, now); }      // not in the moment between the line and the first reading after it
}
// How far a car has come in a lap by now, on the scale of the graph: -1 = not in it yet, Infinity = it is done
function come(g, q, now) {
  if (q.t1 != null && now >= q.t1) return Infinity;
  if (now < q.t0) return -1;
  if (g.time) return now - q.t0;
  const d = distAt(q.pos, now), i = upto(q.pos.t, now); return d === d ? d : i < 0 ? -1 : q.pos.rm[i];
}
function bare(b) { if (b.cv.ref) { b.cv.ref.remove(); delete b.cv.ref; } }
// The line of the car it is battling has a picture of its own, uncovered as far as that car has come
function uncover(b, x, w) { const s = `inset(0 ${Math.max(0, Math.min(w, w - x)).toFixed(2)}px 0 0)`; if (b.cv.ref && b.cv.ref.style.clipPath !== s) b.cv.ref.style.clipPath = s; }
// What stands still: scales, names and, for a whole lap, the reference
function frame(b, e, x) {
  const o = e.opts, fs = e.fs, c = panel(b, e), { names, parts, me, r, time, roll, delta } = x, g = { ...x, lanes: [] };
  const legend = o.legend !== false, by = new Map();
  names.forEach((n, i) => {
    const u = delta ? 's' : r.ch[n].unit, k = delta ? 'd' : laneKey(n, u);
    if (!by.has(k)) { by.set(k, { u, ch: [] }); g.lanes.push(by.get(k)); }
    by.get(k).ch.push({ n, col: colour(e, n, i) });
  });
  for (const l of g.lanes) tell(l, o.cols);
  const topH = legend || o.title ? fs * 1.75 : fs * .5, names1 = o.corners && !time && (S.corners || []).length, small = e.h < fs * 7;
  const strip = names1 ? fs * 1.15 : 0, y0 = topH + strip, y1 = e.h - (small ? fs * .5 : fs * 1.55);
  g.gut = legend && e.w > fs * 26 ? fs * 7.2 : 0;      // the same in every graph: two of them one above the other then share their places
  const tagW = fs * 2.8;
  // heights: a lane for the gear needs less
  const weight = l => l.ch.length === 1 && plain(l.ch[0].n) === 'Gear' ? .55 : 1, gap = fs * .7, sum = g.lanes.reduce((s, l) => s + weight(l), 0) || 1;
  let y = y0;
  for (const l of g.lanes) {
    const h = (y1 - y0 - gap * (g.lanes.length - 1)) * weight(l) / sum; l.y0 = y; l.y1 = y + h; y += h + gap;
    // the scale: fixed where the channel has one, else from the laps shown as a whole, so that it does not move while the car drives
    let lo = Infinity, hi = -Infinity;
    for (const k of l.ch) for (const p of parts) for (const q of [p.ch[k.n], !delta && p.ref && p.ref.ch[k.n]]) if (q) {
      if (q.lo < lo) lo = q.lo; if (q.hi > hi) hi = q.hi;
      if (q.range) { lo = Math.min(lo, q.range[0]); hi = Math.max(hi, q.range[1]); }
    }
    if (!(lo <= hi)) { lo = 0; hi = 1; }
    const gear = plain(l.ch[0].n) === 'Gear', pick = v => v && typeof v === 'object' ? l.ch.map(k => v[k.n]).find(z => z != null) : l === g.lanes[0] ? v : null;      // a number is for the first lane
    if (l.ch.every(k => pedal(k.n))) { lo = Math.min(0, lo); hi = Math.max(100, hi); }
    if (delta) { lo = Math.min(0, lo); hi = Math.max(0, hi); if (hi - lo < .2) hi = lo + .2; const pad = (hi - lo) * .06; lo -= pad; hi += pad; }
    if ((l.ch.some(k => even(k.n)) && lo < 0 && hi > 0)) { hi = Math.max(Math.abs(lo), Math.abs(hi)); lo = -hi; }
    if (hi - lo < 1e-9) { lo -= .5; hi += .5; }
    const most = Math.max(1, Math.min(lo < 0 ? 4 : 5, Math.floor(h / (fs * (delta ? 2 : 1.5))))), mn = set(pick(o.min)), mx = set(pick(o.max));
    let s = steps(lo, hi, most, gear);
    if (!delta && lo < 0 && hi > 0 && hi === -lo) { s = steps(0, hi, Math.max(1, Math.floor(most / 2))); hi = Math.ceil(hi / s - 1e-6) * s; lo = -hi; } else if (!gear && !delta) { lo = Math.floor(lo / s + 1e-6) * s; hi = Math.ceil(hi / s - 1e-6) * s; }
    if (mn != null) lo = mn; if (mx != null) hi = mx;
    if (hi <= lo) hi = lo + 1;
    if (mn != null || mx != null) s = steps(lo, hi, most, gear);
    Object.assign(l, { lo, hi, s, Y: v => l.y1 - 2 - (v - lo) / (hi - lo) * (l.y1 - l.y0 - 4) });
  }
  // the scale's numbers
  font(c, e, .82);
  let wide = 0;
  for (const l of g.lanes) { l.ticks = ticks(l.lo, l.hi, l.s).map(v => [v, delta ? signed(v, l.s < .1 ? 2 : l.s === .25 ? 2 : 1).replace(/^([+−])?0\.0+$/, '0') : l.ch.some(k => /^Steering$/.test(plain(k.n))) && v ? (v < 0 ? 'L ' : 'R ') + Math.abs(v) : tickText(v, l.s)]); for (const t of l.ticks) wide = Math.max(wide, c.measureText(t[1]).width); }
  g.x0 = Math.max(fs * 3.4, fs * .7 + wide + fs * .5); g.x1 = e.w - g.gut - tagW; g.y0 = y0; g.y1 = y1; g.strip = strip; g.topH = topH; g.tagW = tagW; g.small = small;
  for (const l of g.lanes) {
    c.fillStyle = '#fff'; c.globalAlpha = .045; c.fillRect(g.x0, l.y0, g.x1 - g.x0, l.y1 - l.y0); c.globalAlpha = 1;
    if (l.head) { font(c, e, .85); text(c, l.head + (l.u ? '  ' + unitOf(l.u) : ''), g.x0 + fs * .5, l.y0 + fs * .75, e.fg, 'left', .75); }
    let above = 1e9;
    for (const [v, s] of l.ticks) {
      const yy = l.Y(v), zero = v === 0 && l.lo < 0; c.fillStyle = '#fff'; c.globalAlpha = zero ? .5 : .15; c.fillRect(g.x0, yy - .5, g.x1 - g.x0, zero ? 1.5 : 1); c.globalAlpha = 1;
      const ty = Math.max(l.y0 + fs * .32, Math.min(l.y1 - fs * .3, yy)); if (above - ty < fs * .72) continue;      // no room for it over the one before: the line is there
      above = ty; font(c, e, .82); text(c, s, g.x0 - fs * .45, ty, e.fg, 'right', .75);
    }
  }
  // the title line: who, which lap, against what
  if (topH > fs) {
    const who = carInfo(x.car), ty = topH * .54; let tx = fs * .7;
    c.fillStyle = who.colour || '#9aa7b8'; round(c, tx, ty - fs * .58, 5, fs * 1.12, 2); c.fill(); tx += fs * .55 + 2;
    const put = (s, k, bold, a) => { font(c, e, k, bold); text(c, s, tx, ty, e.fg, 'left', a); tx += c.measureText(s).width + fs * .6; };
    if (delta && !o.title) put(me.f && me.f.live ? 'GAP' : 'DELTA', 1, true, 1);
    if (o.title) put(o.title, 1, true, 1);
    put((who.num ? '#' + who.num + ' ' : '') + who.name, 1, !o.title && !delta, o.title || delta ? .8 : 1); put('LAP ' + x.lap, 1, false, .8);
    const lost = !delta && channels(e).filter(n => r.miss[n]);
    if (lost && lost.length && (o.missing === 'say' || TOKEN)) put(why(r, lost), .8, false, .6);
    if (legend && me.f) {
      const f = me.f, q = me.ref, s = f.self ? 'THIS IS THE ' + (f.name || 'REFERENCE') + ' LAP' : f.live ? f.name : [f.name, 'LAP ' + f.lap, q && q.time ? lapTime(q.time) : ''].filter(z => z).join('  ');
      let rx = e.w - fs * .7; font(c, e, .9);
      const w = c.measureText(s).width;
      if (rx - w - fs * 3 > tx) {
        text(c, s, rx, ty, e.fg, 'right', .85); rx -= w + fs * .5;
        if (f.car !== x.car) { c.fillStyle = carInfo(f.car).colour; round(c, rx - 5, ty - fs * .5, 5, fs, 2); c.fill(); rx -= fs * .55 + 2; }
        if (!f.self && !delta) { c.fillStyle = refCol('#ffffff'); c.globalAlpha = .85; c.fillRect(rx - fs * 1.6, ty - THIN / 2, fs * 1.6, THIN); c.globalAlpha = 1; }
        if (delta) text(c, f.live ? 'to' : 'against', rx, ty, e.fg, 'right', .55);
      }
    }
  }
  bare(b);
  if (roll) { g.span = roll; g.kx = (g.x1 - g.x0) / roll; return g; }
  // a whole lap: its length is the scale; for time the longer of the two laps
  g.span = time ? Math.max(r.time || r.pos.end - r.t0, me.ref && me.ref.time || 0) : r.length;
  g.kx = (g.x1 - g.x0) / g.span; g.ox = g.x0;
  if (!small) {
    const s = xStep(g, fs), list = ticks(0, g.span, s);
    for (const v of list) { const X = g.ox + v * g.kx; mark(c, e, g, X, .1); font(c, e, .82); text(c, xText(g, v, s), Math.min(X, g.x1 - fs), g.y1 + fs * .8, e.fg, v ? 'center' : 'left', .75); }
  }
  if (strip) turns(c, e, g, g.ox, 0, g.span);
  if (me.ref && !delta) {
    const z = me.f.live ? canvas(b, 'ref', e) : c;
    for (const l of g.lanes) inLane(z, g, l, () => { for (const k of l.ch) { const q = me.ref.ch[k.n]; if (q) refLine(z, b, l, k, q, 0, q.t.length - 1, g, g.ox, me.ref); } });
  }
  return g;
}
const xStep = (g, fs) => g.time ? [1, 2, 5, 10, 15, 20, 30, 60, 120, 300].find(s => s * g.kx > fs * 4.5) || 600 : (g.roll ? [50, 100, 200, 250, 500, 1000, 2000, 5000] : [100, 200, 500, 1000, 2000, 5000]).find(s => s * g.kx > fs * 5.5) || 10000;
const xText = (g, v, s) => g.time ? lapTime(v, 0) : !v ? '0' : g.roll || g.span < 1500 ? v.toLocaleString('en-GB') + ' m' : (v / 1000).toFixed(s % 1000 ? 1 : 0) + ' km';
const mark = (c, e, g, X, a) => { c.fillStyle = '#fff'; c.globalAlpha = a; for (const l of g.lanes) c.fillRect(X - .5, l.y0, 1, l.y1 - l.y0); c.globalAlpha = 1; };
function inLane(c, g, l, f) { c.save(); c.beginPath(); c.rect(g.x0 - 1, l.y0 - 2, g.x1 - g.x0 + 3, l.y1 - l.y0 + 4); c.clip(); f(); c.restore(); }
function turns(c, e, g, ox, lo, hi) {                   // the corners: a line, and the name where there is room for it
  let end = -1e9; font(c, e, .82);
  for (const k of S.corners) {
    if (k.d < lo || k.d > hi) continue;
    const X = ox + k.d * g.kx, w = c.measureText(k.name).width; mark(c, e, g, X, .22);
    if (X - w / 2 < Math.max(end + e.fs * .5, g.x0 - e.fs) || X + w / 2 > g.x1 + g.tagW) continue;
    text(c, k.name, X, g.y0 - g.strip * .48, e.fg, 'center', .8); end = X + w / 2;
  }
}
function refLine(c, b, l, k, q, i0, i1, g, ox, rec) {
  const end = endOf(q, rec);
  c.beginPath(); trail(c, g.time ? q.t : q.d, q.v, i0, i1, g.kx, g.time ? ox - rec.t0 * g.kx : ox, l.Y, q.step, b.q, end && i1 === q.t.length - 1 ? [g.time ? end.t : end.d, end.y] : null);
  c.lineWidth = THIN; c.lineJoin = c.lineCap = 'round'; c.strokeStyle = refCol(k.col); c.globalAlpha = .8; c.stroke(); c.globalAlpha = 1;
}
// readings a..b and on to the tip, in the lane's own colour. The brake is also an area, so that it is not told from
// the throttle by its colour alone; the delta is red above the line (time lost) and green below it.
const areas = g => g.delta || g.lanes.some(l => l.ch.some(k => plain(k.n) === 'Brake'));
function draw(c, area, b, l, k, q, i0, i1, g, ox, t0, tip, first) {
  const s = g.time ? q.t : q.d, x = g.time ? ox - t0 * g.kx : ox, end = tip && [g.time ? tip.t : tip.d, tip.y];
  const line = col => { c.beginPath(); trail(c, s, q.v, i0, i1, g.kx, x, l.Y, q.step, b.q, end); c.lineWidth = LINE; c.lineJoin = c.lineCap = 'round'; c.strokeStyle = col; c.stroke(); };
  const fill = (col, base) => { area.beginPath(); trail(area, s, q.v, i0, i1, g.kx, x, l.Y, q.step, b.q, end, base, first ? 0 : 1); area.fillStyle = col; area.globalAlpha = area === c ? .3 : 1; area.fill(); area.globalAlpha = 1; };
  if (!g.delta) { if (plain(k.n) === 'Brake') inLane(area, g, l, () => fill(k.col, l.Y(Math.max(0, l.lo)))); inLane(c, g, l, () => line(k.col)); return; }
  const z = l.Y(0);
  for (const [col, ya, yb] of [[LOSS, l.y0 - 2, z], [GAIN, z, l.y1 + 2]]) for (const p of area === c ? [c] : [area, c]) {
    p.save(); p.beginPath(); p.rect(g.x0 - 1, ya, g.x1 - g.x0 + 3, yb - ya); p.clip(); if (p === area) fill(col, z); if (p === c) line(col); p.restore();
  }
}
// where the lines have come to: a dot each and, with more than one line in a lane, its short name
function heads(c, e, g, me, X, now) {
  const fs = e.fs;
  for (const l of g.lanes) {
    const tags = [];
    for (const k of l.ch) {
      const q = me.ch[k.n], p = q && tipOf(q, now, me.r.pos); if (!p || p.y !== p.y) continue;
      const y = Math.max(l.y0, Math.min(l.y1, l.Y(p.y)));
      c.beginPath(); c.arc(X, y, 7, 0, 7); c.fillStyle = PANEL; c.fill();
      c.beginPath(); c.arc(X, y, 5, 0, 7); c.fillStyle = g.delta ? (p.y > 0 ? LOSS : GAIN) : k.col; c.fill();
      if (l.ch.length > 1) tags.push({ k, y, at: y }); else if (g.delta && !g.gut) tags.push({ k: { ...k, col: p.v > 0 ? LOSS : GAIN }, y, at: y, s: signed(p.v) });      // no room for it at the right
    }
    if (!tags.length) continue;
    const h = Math.min(fs * (g.delta ? 1.25 : .95), (l.y1 - l.y0) / tags.length); font(c, e, g.delta ? 1 : .72, true);
    tags.sort((a, b) => a.y - b.y);
    tags.forEach((t, i) => { t.at = Math.max(l.y0 + h / 2, i ? tags[i - 1].at + h : -1e9, t.y); });
    for (let i = tags.length - 1, lim = l.y1 - h / 2; i >= 0; i--) { tags[i].at = Math.min(tags[i].at, lim); lim = tags[i].at - h; }
    const left = X + 12 + Math.max(fs * 2, ...tags.map(t => c.measureText(t.s || t.k.tag).width + fs * .4)) > g.x1 + g.tagW;
    for (const t of tags) {
      const s = t.s || t.k.tag, w = c.measureText(s).width + fs * .4, x = left ? X - 12 - w : X + 12;
      if (Math.abs(t.at - t.y) > 2) { c.beginPath(); c.moveTo(left ? X - 6 : X + 6, t.y); c.lineTo(left ? x + w : x, t.at); c.lineWidth = 1.2; c.strokeStyle = t.k.col; c.stroke(); }
      c.globalAlpha = .82; c.fillStyle = PANEL; round(c, x, t.at - h / 2, w, h, 3); c.fill(); c.globalAlpha = 1;
      c.fillStyle = t.k.col; c.fillRect(x, t.at - h * .36, 2.5, h * .72); text(c, s, x + w / 2 + 1, t.at + .5, e.fg, 'center');
    }
  }
}
// This lap is drawn on as it is driven. A line is put down for good in pieces of PIECE pixels, the end of it is drawn
// anew in the top picture each time: soft edges laid over each other 60 times a second would make it thicker and rough.
const PIECE = 40;
function grow(b, g, me, now, c, area, top, shift) {     // shift: where the pictures of this lap stand in the top one
  const v = b.live, G = shift == null ? g : { ...g, x0: b.g.x0, x1: b.g.x1, ox: g.ox + shift };
  for (const l of g.lanes) {
    const ends = l.ch.map(k => { const q = me.ch[k.n], p = q && tipOf(q, now, me.r.pos); return p && { k, q, p, from: v.at[k.n] || 0 }; }).filter(x => x);
    // all lines of a lane together, so that the same one is always on top where two meet
    if (ends.some(({ q, p, from }) => { const s = g.time ? q.t : q.d; return Math.abs(s[p.i] - s[from]) * g.kx > PIECE || p.i - from > 500; }))
      for (const x of ends) if (x.p.i > x.from) { draw(c, area, b, l, x.k, x.q, x.from, x.p.i, g, g.ox, me.r.t0, null, !x.from); x.from = v.at[x.k.n] = x.p.i; }
    for (const x of ends) draw(top, top, b, l, x.k, x.q, x.from, x.p.i, G, G.ox, me.r.t0, x.p, true);
  }
  v.t = now;
}
function whole(b, e, g, me, head, now) {
  const c = canvas(b, 'live', e), area = areas(g) ? canvas(b, 'area', e) : null, top = canvas(b, 'top', e), X = g.ox + head * g.kx;
  if (!b.live || now < b.live.t - 1e-4) { for (const k of [c, area, top]) if (k) wipe(k, e); b.live = { at: {} }; b.said = null; }
  top.clearRect(0, 0, g.x1 + g.tagW, e.h);              // from the very top: a dot at 100 % reaches over its lane
  const seen = X >= g.x0 - 1 && X <= g.x1 + 1;            // not while still on the grid, before the line
  if (seen) { top.fillStyle = '#fff'; top.globalAlpha = .55; for (const l of g.lanes) top.fillRect(X - .75, l.y0, 1.5, l.y1 - l.y0); top.globalAlpha = 1; }
  grow(b, g, me, now, c, area, top);
  if (me.f && me.f.live && me.ref && !g.delta) {
    const at = come(g, me.ref, now), x = at < 0 ? 0 : Math.min(g.x1 + 3, g.ox + at * g.kx); uncover(b, x, e.w);
    if (at >= 0 && x <= g.x1) { top.fillStyle = carInfo(me.f.car).colour; top.globalAlpha = .9; for (const l of g.lanes) top.fillRect(x - .75, l.y0, 1.5, l.y1 - l.y0); top.globalAlpha = 1; }      // where that car is
  }
  if (seen) heads(top, e, g, me, X - behind(g, me, head, now), now);
}
// The delta against a car that is still behind ends where that car is: so many pixels before the other's place
function behind(g, me, head, now) {
  if (!g.delta || g.time || !me.f || !me.f.live || !me.ch.Delta) return 0;
  const p = tipOf(me.ch.Delta, now, me.r.pos); return p && p.d < head ? (head - p.d) * g.kx : 0;
}
// Rolling: the car stands at the right edge and the track goes by. The track is a strip somewhat longer than what is
// seen of it: it is only moved from picture to picture, and made anew when the car gets to its end.
const STRIP = 1.8, BACK = .1;                          // of what is seen; BACK: before it, for a car that rolls back
function window_(b, roll) {                             // the pictures of the other kind of graph go
  if (b.roll === roll) return;
  b.roll = roll; for (const n of ['area', 'live', 'top', 'back']) if (b.cv[n]) { b.cv[n].remove(); delete b.cv[n]; }
  if (b.win) { b.win.remove(); b.win = null; }
  if (roll.startsWith('true')) { b.win = document.createElement('div'); b.win.className = 'win'; b.pics.append(b.win); }
}
function rolling(b, e, g, parts, head, now) {
  const w = g.x1 - g.x0, me = parts[0], lo = head - g.span, W = w * STRIP;
  const back = canvas(b, 'back', e, W, b.win), area = areas(g) ? canvas(b, 'area', e, W, b.win) : null, c = canvas(b, 'live', e, W, b.win), top = canvas(b, 'top', e);
  const rival = me.f && me.f.live && !g.delta ? canvas(b, 'ref', e, W, b.win) : null;
  let v = b.live;
  if (!v || now < v.t - 1e-4 || lo < v.lo - 1e-6 || head > v.lo + g.span * STRIP) {
    for (const k of [back, rival, area, c]) if (k) k.clearRect(0, 0, W, e.h);
    b.win.style.cssText = `left:${g.x0}px;width:${w + 1.5}px`; for (const n of ['back', 'ref', 'area', 'live']) if (b.cv[n]) b.cv[n].style.width = W + 'px';
    const dot = 1 / (g.kx * b.q), from = Math.floor((lo - g.span * BACK) / dot) * dot;      // on whole pixels: the next strip then has every line at the same place in its pixel
    v = b.live = { at: {}, lo: from, g: { ...g, x0: 0, x1: W, tagW: 0, ox: -from * g.kx } };
    strip(b, e, v.g, parts, from, back, c, area, rival);
    top.clearRect(0, 0, e.w, e.h); b.said = null;
  }
  const x = Math.round((v.lo - lo) * g.kx * b.q) / b.q;  // whole pixels, so that it stays sharp
  if (v.x !== x) { v.x = x; for (const n of ['back', 'ref', 'area', 'live']) if (b.cv[n]) b.cv[n].style.transform = `translateX(${x}px)`; }
  top.clearRect(0, 0, g.x1 + g.tagW, e.h);
  if (!g.small) under(top, e, g, parts, v.lo - x / g.kx);
  grow(b, v.g, me, now, c, area, top, g.x0 + x);
  if (rival) {                                          // over the line it may still be in the lap before
    const p = parts.find(p => p.ref && come(g, p.ref, now) >= 0), at = p ? come(g, p.ref, now) : -1;
    uncover(b, !p ? 0 : at === Infinity ? W : (p.off + at - v.lo) * g.kx, W);
  }
  heads(top, e, g, me, g.x1 - behind(g, me, head, now), now);
}
// the readings that can be seen between two places, and one more on each side
function cut(g, q, rec, from, to) {
  const s = g.time ? q.t : q.rm, z = g.time ? rec.t0 : 0, last = q.t.length - 1;
  let j = Math.min(last, upto(s, to + z) + 1); if (!g.time) while (j < last && q.d[j + 1] <= to) j++;
  return [Math.max(0, lower(s, from + z) - 1), j];
}
// what is written under a rolling graph: anew in each picture, as a label that is cut off at an edge reads as another number
function under(c, e, g, parts, lo) {                    // lo: the place at the left edge
  const fs = e.fs, s = xStep(g, fs), y = g.y1 + fs * .8;
  const fits = (X, w) => X - w / 2 >= g.x0 - fs * .3 && X + w / 2 <= g.x1 + fs * .3;
  for (const p of parts) {
    const len = g.time ? (p.r.t1 || Infinity) - p.r.t0 : p.r.length, ox = g.x0 + (p.off - lo) * g.kx, from = lo - p.off, to = Math.min(from + g.span, len);
    font(c, e, .82);
    for (const v of ticks(Math.max(s, from), to, s)) {
      const X = ox + v * g.kx, t = xText(g, v, s);
      if ((p.r.lap > 1 && X - ox < fs * 3.6) || (len - v) * g.kx < fs * 3.6 || !fits(X, c.measureText(t).width)) continue;      // the start line has its own label there
      text(c, t, X, y, e.fg, 'center', .75);
    }
    if (p.r.lap > 1 && from < 0) {
      font(c, e, .72, true); const t = 'LAP ' + p.r.lap, w = c.measureText(t).width + fs * .6;
      if (fits(ox, w)) { c.fillStyle = '#e6ebf2'; round(c, ox - w / 2, y - fs * .52, w, fs * 1.04, 3); c.fill(); text(c, t, ox, y, PANEL, 'center'); }
    }
  }
}
function strip(b, e, g, parts, lo, back, c, area, rival) {     // everything on the strip but the lap being driven
  const fs = e.fs, hi = lo + g.span * STRIP, s = xStep(g, fs);
  for (const p of parts) {
    const now = p === parts[0], len = g.time ? (p.r.t1 || Infinity) - p.r.t0 : p.r.length, ox = (p.off - lo) * g.kx, from = lo - p.off, to = Math.min(hi - p.off, len);
    if (!g.small) for (const v of ticks(Math.max(s, from), to, s)) {
      mark(back, e, g, ox + v * g.kx, .1);
    }
    if (g.strip) turns(back, e, g, ox, Math.max(0, from), Math.min(to, p.r.length));
    if (p.r.lap > 1 && from < 0) mark(back, e, g, ox, .7);      // the start line
    for (const l of g.lanes) for (const k of l.ch) {
      const q = !g.delta && p.ref && p.ref.ch[k.n], z = !now && p.ch[k.n];
      const on = rival || back;
      if (q) inLane(on, g, l, () => {                   // the reference of a lap stops where that lap does: there the next one begins
        if (len < Infinity) { on.beginPath(); on.rect(0, 0, ox + len * g.kx, e.h); on.clip(); }
        const [i, j] = cut(g, q, p.ref, from, to); refLine(on, b, l, k, q, i, j, g, ox, p.ref);
      });
      if (z) { const [i, j] = cut(g, z, p.r, from, to); draw(c, area, b, l, k, z, i, j, g, ox, p.r.t0, j === z.t.length - 1 ? endOf(z, p.r) : null, true); }
    }
  }
  const [i] = cut(g, parts[0].r.pos, parts[0].r, lo, lo), t = parts[0].r.pos.t[i];      // this lap from where the strip begins
  for (const l of g.lanes) for (const k of l.ch) { const q = parts[0].ch[k.n]; if (q) { const n = upto(q.t, t); if (n > 0) b.live.at[k.n] = n; } }
}
// the numbers at the right: the last reading as it was read, and under it the reference at the same place
function readout(b, e, g, me, now) {
  const c = canvas(b, 'top', e), fs = e.fs, x = e.w - g.gut + fs * .2, right = e.w - fs * .7, W = right - x;
  c.clearRect(e.w - g.gut, 0, g.gut, e.h);
  const place = g.time ? null : distAt(me.r.pos, now);
  for (const l of g.lanes) {
    const n = l.ch.length, H = l.y1 - l.y0, rows = Math.min(H / n, fs * 3.6), y0 = l.y0 + (H - rows * n) / 2, big = rows >= fs * 2.2;
    l.ch.forEach((k, i) => {
      const q = me.ch[k.n], p = q && tipOf(q, now, me.r.pos), v = p && p.v, y = y0 + rows * i, m = y + rows / 2, bar = Math.min(rows * .8, fs * 2.8);
      if (g.delta) {
        const none = v == null || v !== v, s = Math.min(fs * 2.1, H * .55) / fs, a = none ? 0 : +v.toFixed(2), word = H > fs * 3.2;
        font(c, e, s, true); text(c, signed(v), right, m - (word ? fs * .5 : 0), none ? e.fg : a > 0 ? mix(LOSS, '#ffffff', .25) : a < 0 ? mix(GAIN, '#ffffff', .25) : e.fg, 'right');
        if (word && !none) { font(c, e, .85); text(c, me.f && me.f.live ? (a > 0 ? 'BEHIND' : a < 0 ? 'AHEAD' : 'LEVEL') : a > 0 ? 'SLOWER' : a < 0 ? 'FASTER' : 'EQUAL', right, m + fs * s * .5 + fs * .2, e.fg, 'right', .75); }
        return;
      }
      const f = me.ref && me.ref.ch[k.n]; let w = null;    // the reference's reading at this place (or this time of the lap)
      if (f && me.f.live) { const j = upto(f.t, now); if (j >= 0 && now >= me.ref.t0 && now <= f.t[j] + f.hold) w = f.v[j]; }      // of the car it is battling: at this very moment
      else if (f) { const j = g.time ? upto(f.t, me.ref.t0 + now - me.r.t0) : Math.min(f.t.length, lower(f.rm, place + 1e-9)) - 1; if (j >= 0) w = f.v[j]; }
      c.fillStyle = k.col; round(c, x, m - bar / 2, 5, bar, 2); c.fill();
      if (big) {
        const vs = Math.min(1.75, rows / fs * .5), u = unitOf(q.unit);
        const nm = k.nm + (u && !l.head ? '  ' + u : '');
        font(c, e, .82); const nw = c.measureText(nm).width, room = W - fs * .6; if (nw > room) font(c, e, .82 * room / nw); text(c, nm, x + fs * .6, m - rows * .27, e.fg, 'left', .75);
        font(c, e, vs, true); text(c, show(q, k.n, v), x + fs * .6, m + rows * .17, e.fg); const ww = c.measureText(show(q, k.n, v)).width;
        if (w != null && W - ww > fs * 3) { font(c, e, .95); text(c, show(f, k.n, w), right, m + rows * .2, refCol(k.col), 'right', .85); }
      } else {
        const z = Math.min(1, rows / fs * .85), s = show(q, k.n, v), two = w != null, xr = two ? right - fs * 2.1 : right;
        font(c, e, z * 1.05, true); text(c, s, xr, m, e.fg, 'right');
        fitted(c, e, k.nm, z * .85, x + fs * .5, m, xr - c.measureText(s).width - fs * .3 - (x + fs * .5), .8);
        if (two) { font(c, e, z * .85); text(c, show(f, k.n, w), right, m, refCol(k.col), 'right', .85); }
      }
    });
  }
}

// --------------------------------------------------------------- gauges
const held = (b, e, now) => {                           // the last readings, and whether there is anything new to draw
  const car = carOf(e), r = lapOf(car, lapAt(car, now)), names = channels(e).filter(n => r.ch[n]);
  const v = names.map(n => { const p = tipOf(r.ch[n], now, r.pos); return p ? p.v : null; }), key = [looks(e), b.q, r.k, r.ver, ...v].join('|');
  if (key === b.key || (b.on && v.some(x => x === null) && now - r.t0 < .1)) return null;      // the first reading of a lap comes a moment after the line: what is up stays till then
  b.key = key; const c = panel(b, e);
  return { r, names, v, c };
};
function limits(e, r, n) {                              // of a gauge: as set, else 0..100 for a pedal, else what this lap has
  const q = r.ch[n], o = e.opts, g = q.range || (pedal(n) ? [0, 100] : even(n) ? (m => [-m, m])(Math.max(Math.abs(q.lo), Math.abs(q.hi), plain(n) === 'Steering' ? 100 : 0)) : [q.lo, q.hi]), pick = v => v && typeof v === 'object' ? v[n] : v;
  const lo = set(pick(o.min)), hi = set(pick(o.max)), a = lo != null ? lo : g[0], z = hi != null ? hi : g[1];
  return [a, z > a ? z : a + 1];
}
function number(b, e, now) {
  const h = held(b, e, now); if (!h) return;
  const { c, names, v, r } = h, fs = e.fs, H = e.h / names.length;
  names.forEach((n, i) => {
    const y = H * i, q = r.ch[n], s = show(q, n, v[i]), u = unitOf(q.unit), t = e.opts.title && names.length === 1 ? e.opts.title : label(n);
    if (H > fs * 3) {
      const k = Math.min(H * .52 / fs, 6);
      font(c, e, .9); text(c, t, fs * .7, y + fs * 1.05, e.fg, 'left', .7);
      font(c, e, k, true); text(c, s, fs * .7, y + fs * 1.5 + (H - fs * 1.5) * .47, e.fg); const w = c.measureText(s).width;
      font(c, e, Math.max(.8, k * .42)); text(c, u, fs * .7 + w + fs * .35, y + fs * 1.5 + (H - fs * 1.5) * .47 + k * fs * .17, e.fg, 'left', .7);
    } else {
      const k = Math.min(H * .62 / fs, 2.4);
      font(c, e, k, true); text(c, s, e.w - fs * .7, y + H / 2, e.fg, 'right');
      fitted(c, e, u ? t + '  ' + u : t, .9, fs * .7, y + H / 2, e.w - fs * 1.7 - c.measureText(s).width, .7);
    }
  });
}
function bars(b, e, now) {
  const h = held(b, e, now); if (!h) return;
  const { c, names, v, r } = h, fs = e.fs, n = names.length, side = (e.opts.dir || (e.w > e.h * 1.5 ? 'right' : 'up')) === 'right';
  names.forEach((m, i) => {
    const [lo, hi] = limits(e, r, m), col = colour(e, m, i), q = r.ch[m], share = x => Math.max(0, Math.min(1, (x - lo) / (hi - lo))), zero = share(Math.max(lo, Math.min(hi, 0))), z = v[i] == null || v[i] !== v[i] ? zero : share(v[i]);
    const a = Math.min(zero, z), k = Math.abs(z - zero);
    if (side) {
      const H = (e.h - fs * .6) / n, y = fs * .3 + H * i, t = Math.min(H * .62, 34), x = fs * 4.4, w = e.w - x - fs * 3.4;
      font(c, e, .95); text(c, label(m), fs * .7, y + H / 2, e.fg, 'left', .85);
      c.fillStyle = col; c.globalAlpha = .2; round(c, x, y + (H - t) / 2, w, t, 4); c.fill(); c.globalAlpha = 1;
      if (k > 0) { round(c, x + a * w, y + (H - t) / 2, k * w, t, 4); c.fill(); }
      if (zero > 0) { c.fillStyle = e.fg; c.globalAlpha = .7; c.fillRect(x + zero * w - 1, y + (H - t) / 2 - 3, 2, t + 6); c.globalAlpha = 1; }
      font(c, e, 1.15, true); text(c, show(q, m, v[i]), e.w - fs * .7, y + H / 2, e.fg, 'right');
    } else {
      const W = (e.w - fs * .8) / n, x = fs * .4 + W * i, t = Math.min(W * .52, 46), y = fs * 1.9, H = e.h - y - fs * 1.7, X = x + (W - t) / 2;
      c.fillStyle = col; c.globalAlpha = .2; round(c, X, y, t, H, 4); c.fill(); c.globalAlpha = 1;
      if (k > 0) { round(c, X, y + (1 - a - k) * H, t, k * H, 4); c.fill(); }
      if (zero > 0) { c.fillStyle = e.fg; c.globalAlpha = .7; c.fillRect(X - 3, y + (1 - zero) * H - 1, t + 6, 2); c.globalAlpha = 1; }
      font(c, e, 1.1, true); text(c, show(q, m, v[i]), x + W / 2, fs * 1.1, e.fg, 'center');
      font(c, e, .85); text(c, label(m), x + W / 2, e.h - fs * .85, e.fg, 'center', .85);
    }
  });
}
function wheel(b, e, now) {                             // turned as far as the driver turned it; opts.lock = from full left to full right
  const h = held(b, e, now); if (!h) return;
  const { c, v } = h, fs = e.fs, lock = +e.opts.lock || 540, deg = v[0] == null || v[0] !== v[0] ? null : v[0] / 100 * lock / 2, words = e.opts.legend !== false && e.h > fs * 5;
  const R = Math.max(8, Math.min(e.w, e.h - (words ? fs * 1.4 : 0)) / 2 - fs * .45), x = e.w / 2, y = (e.h - (words ? fs * 1.4 : 0)) / 2 + (words ? fs * .15 : 0), w = R * .17;
  c.save(); c.translate(x, y); c.rotate((deg || 0) * Math.PI / 180);
  c.strokeStyle = e.fg; c.lineWidth = w; c.lineCap = 'butt'; c.beginPath(); c.arc(0, 0, R - w / 2, 0, 7); c.stroke();
  c.lineWidth = w * .95; c.beginPath(); c.moveTo(-R + w, 0); c.lineTo(R - w, 0); c.moveTo(0, 0); c.lineTo(0, R - w); c.stroke();
  c.fillStyle = e.fg; c.beginPath(); c.arc(0, 0, R * .24, 0, 7); c.fill();
  c.strokeStyle = e.acc; c.lineWidth = w; c.beginPath(); c.arc(0, 0, R - w / 2, -Math.PI / 2 - .17, -Math.PI / 2 + .17); c.stroke();      // the top of the wheel
  c.restore();
  if (words) { font(c, e, 1, true); text(c, deg == null ? '–' : Math.abs(deg).toFixed(0) + '°' + (Math.round(deg) ? deg < 0 ? ' L' : ' R' : ''), x, e.h - fs * .85, e.fg, 'center'); }
}
function tyres(b, e, now) {                             // where they sit on the car, fronts up
  const h = held(b, e, now); if (!h) return;
  const { c, v, r, names } = h, fs = e.fs, all = channels(e), fam = all[0].slice(0, -3), first = r.ch[names[0]], top = e.opts.legend === false ? fs * .4 : fs * 1.75, gap = fs * .4;
  if (top > fs) { font(c, e, .9); text(c, (e.opts.title || fam) + (unitOf(first.unit) ? '  ' + unitOf(first.unit) : ''), e.w / 2, top * .55, e.fg, 'center', .85); }
  const o = e.opts, lo = set(o.min) != null ? +o.min : Math.min(...names.map(n => r.ch[n].lo)), hi = set(o.max) != null ? +o.max : Math.max(...names.map(n => r.ch[n].hi));
  const W = (e.w - gap * 3) / 2, H = (e.h - top - gap * 2) / 2, col = (o.cols || {})[fam] || '#f0913a';
  all.forEach((n, i) => {
    const x = gap + (W + gap) * (i % 2), y = top + (H + gap) * (i >> 1), k = names.indexOf(n), z = k < 0 ? null : v[k], s = z == null || z !== z || !(hi > lo) ? 0 : Math.max(0, Math.min(1, (z - lo) / (hi - lo)));
    c.save(); round(c, x, y, W, H, 6); c.clip();
    c.fillStyle = col; c.globalAlpha = .14; c.fillRect(x, y, W, H); c.globalAlpha = .5; c.fillRect(x, y + H * (1 - s), W, H * s); c.globalAlpha = 1; if (s > 0) c.fillRect(x, y + H * (1 - s) - 1.5, W, 3);
    c.restore();
    font(c, e, .82); text(c, WHEELS[i], x + fs * .4, y + fs * .65, e.fg, 'left', .8);
    font(c, e, Math.min(1.9, H / fs * .5, W / fs * .3), true); text(c, k < 0 ? '–' : show(first, n, z), x + W / 2, y + H / 2 + fs * .12, e.fg, 'center');
  });
}
const DRAW = { graph, delta: graph, number, bar: bars, wheel, tyres };

// -------------------------------------------------------------- the page
// What an element can show now: ok, or why not. Nothing is said about missing channels before the answer is there.
function state(e, now) {
  if (!DRAW[e.type]) return ['none', 'Not known here: ' + e.type];
  const car = carOf(e); if (car == null) return ['none', 'No car on camera'];
  const lap = lapAt(car, now); if (lap == null) return ['none', 'This car is not in a lap now'];
  const r = lapOf(car, lap); if (r.gone) return ['none', 'No readings of this lap'];
  const names = channels(e);
  if (!names.length && e.type !== 'delta') return ['none', 'No channel chosen'];
  if (!r.ok || names.some(n => !r.ch[n] && !r.miss[n])) return ['load', 'Loading'];
  if (names.length && !names.some(n => r.ch[n])) return ['miss', why(r, names)];
  if (!r.pos) return ['miss', 'No readings of this car'];
  if (now < r.t0) return ['none', 'Not in a lap now'];
  if (e.opts.x !== 'time' && !r.length && (e.type === 'graph' || e.type === 'delta')) return ['none', 'The length of this track is not known yet'];
  if (e.opts.span > 0 && e.opts.x !== 'time') { const d = distAt(r.pos, now); if (d !== d) return ['none', 'It is not known where the car is now']; }
  if (e.type === 'delta') {
    const f = refOf(e, car, lap); if (!f) return ['noref', battles(e) ? 'Not in a battle now' : 'No lap to compare with yet'];
    if (f.self) return ['say', 'This is the ' + (f.name || 'reference').toLowerCase() + ' lap'];
    const q = lapOf(f.car, f.lap); if (q.gone) return ['noref', 'No readings of the lap to compare with'];
    if (!q.ok) return ['load', 'Loading'];
    if (!q.pos) return ['noref', 'No readings of the lap to compare with'];
  }
  return ['ok', ''];
}
// One element that cannot be drawn must not stop the others: Studio is told once (work/overlay_errors.log),
// the stream goes on without that element, the editor marks it.
const faults = new Set();
function fault(e, err) {
  const m = 'telemetry: ' + (e.name || '') + ' (' + e.type + '): ' + (err && err.message || err);
  if (faults.has(m) || faults.size >= 20) return m;
  faults.add(m);
  try { fetch('/error', { method: 'POST', body: m.slice(0, 600) }).catch(() => {}); } catch (x) { /* nothing more to do */ }
  return m;
}
function render() {                                    // the boxes; what is in them is drawn by paint()
  dirty++;
  if (!L) return;
  for (const id of Object.keys(els)) if (!L.elements[id]) { els[id].el.remove(); delete els[id]; }
  for (const [id, e] of Object.entries(L.elements)) {
    let b = els[id];
    if (b && b.type !== e.type) { b.el.remove(); b = null; }
    if (!b) {
      const el = document.createElement('div'); el.dataset.id = id;
      el.innerHTML = '<div class="pics"></div><div class="say"></div>'; stage.append(el);
      b = els[id] = { el, type: e.type, pics: el.children[0], say: el.children[1], cv: {}, key: '', shown: false };
      if (TOKEN) { const x = document.createElement('div'); x.className = 'x'; x.textContent = '×'; x.title = 'Hide (tick it in the list to bring it back)'; el.append(x); }
    }
    b.e = Object.assign({}, e, drag && drag.now[id]);
    look(b, id);
  }
  if (TOKEN) handles();
}
function look(b, id) {
  const e = b.e, ghost = TOKEN && e.on && !b.shown;
  b.el.className = 'el' + (ghost ? ' hid' : '') + (e.lock ? ' lock' : '') + (L.sel === id ? ' sel' : '');
  b.el.style.cssText = `left:${e.x}px;top:${e.y}px;width:${e.w}px;height:${e.h}px;z-index:${e.z};border-radius:${e.rad}px;opacity:${ghost ? '' : e.op / 100};` +
    `display:${e.on && (b.shown || ghost) ? 'block' : 'none'};--fg:${esc(e.fg)};background:${b.words || b.blank || ghost ? glass(e.bg, e.bga) : 'none'};--fs:${e.fs}px;font-family:'${esc(L.font || 'Bahnschrift')}','Segoe UI',sans-serif`;
}
let done = '', waiting = false;                      // waiting: readings are on their way, or to be asked for again
function paint() {
  const t = now(), sig = t + '|' + dirty + '|' + (S && T ? 1 : 0);
  if (sig === done && !waiting) return;                            // paused and nothing changed: nothing to do
  done = sig; frameNo++; waiting = false;
  if (!L) return;
  if (S && T) fights();
  const q = scale * (window.devicePixelRatio || 1);
  for (const [id, b] of Object.entries(els)) {
    const e = b.e; if (!e.on) continue;
    let st = ['none', ''];
    try {
      if (S && T) st = state(e, t);
      // the next lap is not here yet: the last picture stays for that moment. Another car on camera: only the empty panel
      // stays, so that it does not blink at every cut, and never the readings of the car before
      const load = st[0] === 'load' && b.shown; waiting = waiting || st[0] === 'load'; if (!load) b.since = performance.now();
      const wait = load && performance.now() - b.since < 2000, at = lapNow[b.car] && lapNow[b.car][1], blank = wait && (b.car !== carOf(e) || (at != null && (at < b.lap || at > b.lap + 1)));      // blank also after a jump to another lap
      const full = st[0] === 'ok', says = st[0] === 'say' || (st[0] === 'miss' && e.opts.missing === 'say'), was = b.shown, words = full || wait ? '' : TOKEN || says ? st[1] : '';
      b.shown = full || says || wait;
      if (b.words !== words || b.blank !== blank) { b.words = words; b.blank = blank; b.say.textContent = words; b.pics.style.display = words || blank ? 'none' : ''; look(b, id); }
      if (full) { b.q = q; b.on = b.car === carOf(e) && Math.abs(t - b.t) < .5; b.t = t; b.car = carOf(e); b.lap = lapAt(b.car, t); DRAW[e.type](b, e, t); }
      if (b.bad) { b.bad = false; b.el.title = ''; b.el.style.outline = ''; }
      if (was !== b.shown) look(b, id);
    } catch (err) {
      const m = fault(e, err);
      b.bad = true; b.key = ''; b.live = null;
      if (TOKEN) { b.el.style.outline = '2px dashed #ff4b4b'; b.el.title = 'This element cannot be drawn: ' + m; } else { b.shown = false; b.el.style.display = 'none'; }
    }
  }
  if (S && T) ahead(t);
  drop();
}
function ahead(t) {                                    // the next lap is fetched before the car gets there
  for (const c of new Set([...wants.keys()])) {
    const n = lapAt(c, t), r = n != null && laps.get(c + '|' + n);
    if (r && r.ok && r.t1 != null && t - r.t0 > (r.t1 - r.t0) / 2) lapOf(c, n + 1);
  }
  for (const e of Object.values(L.elements)) if (e.on && battles(e)) { const c = soonCar(e), n = c != null ? lapAt(carOf(e), t) : null; if (n != null) lapOf(c, n); }
}
(function loop() { paint(); requestAnimationFrame(loop); })();

// --------------------------------------------------------------- editor (as overlay.js; every message says "set": "telemetry")
const post = m => fetch('/edit?edit=' + TOKEN, { method: 'POST', body: JSON.stringify({ set: 'telemetry', ...m }) }).catch(() => {});
// the layout is kept in 1920 x 1080; you see and place it in pixels of the chosen size
const px = v => Math.round(v * (L.k || 1)), wholePx = v => px(v) / (L.k || 1);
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
    for (const id in from) out[id] = { ...from[id], x: wholePx(from[id].x + dx), y: wholePx(from[id].y + dy) };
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
    const go = (v, vals, edge) => { if (free) return v; const s = snap(vals, v, edge); if (s) { lines.push([vals === X, s.t]); return v + s.d; } return wholePx(v); };
    if (!d) drag.now = shift(drag.from, go(f.x + dx, X, [0, f.w / 2, f.w]) - f.x, go(f.y + dy, Y, [0, f.h / 2, f.h]) - f.y);
    else {
      if (d.includes('e')) n.w = Math.max(20, go(f.x + f.w + dx, X, [0]) - f.x);
      if (d.includes('s')) n.h = Math.max(14, go(f.y + f.h + dy, Y, [0]) - f.y);
      if (d.includes('w')) { n.x = Math.min(go(f.x + dx, X, [0]), f.x + f.w - 20); n.w = f.x + f.w - n.x; }
      if (d[0] === 'n') { n.y = Math.min(go(f.y + dy, Y, [0]), f.y + f.h - 14); n.h = f.y + f.h - n.y; }
      for (const k in n) n[k] = wholePx(n[k]);
      drag.now = { [drag.id]: n };
    }
    render(); handles(lines);
  });
  addEventListener('pointerup', () => {
    if (!drag) return;
    const { id, now, from, single } = drag, d = late; drag = late = null;
    if (JSON.stringify(now) !== JSON.stringify(from)) save(now);
    else { if (d) setLayout(d); if (single) return only(id); }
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
  stage.style.transform = guides.style.transform = t; dirty++;
}
let src, again;
const heard = [], on = (k, f) => heard.push([k, f]);
function connect() {                                  // tells Studio how big this page is, and if it is the one in OBS
  if (src) src.close();
  src = new EventSource('/telemetry/events?' + (TOKEN ? 'edit=' + TOKEN + '&' : '') + (window.obsstudio ? 'obs=1&' : '') + 'w=' + innerWidth + '&h=' + innerHeight);
  for (const [k, f] of heard) src.addEventListener(k, ev => f(JSON.parse(ev.data)));
  // Studio closed: take it off the stream rather than leave old values up
  src.onerror = () => { T = null; dirty++; };
}
addEventListener('resize', () => { fit(); if (!TOKEN) { clearTimeout(again); again = setTimeout(connect, 500); } }); fit();
let races = 0;
on('static', d => {
  const same = S && S.race === d.race && S.track === d.track && S.length === d.length && JSON.stringify(S.cars) === JSON.stringify(d.cars);
  if (!same) laps.clear();                              // another race; the same one with new readings: each lap is asked for again and replaced when it is here
  if (!S || S.race !== d.race) for (const [id, b] of Object.entries(els)) { b.shown = false; b.car = null; b.key = ''; look(b, id); }      // nor does a picture of it stay up
  S = d; S.at = ++races; S.byId = {}; for (const c of d.cars || []) S.byId[c.id] = c;
  dirty++;
});
const LOOK = { name: '', fs: 22, z: 1, op: 100, bg: PANEL, bga: 88, fg: '#f1f3f6', acc: '#6fd3e8', rad: 8, lock: false };      // what an element looks like if the layout does not say
let late = null;                                      // a layout that came while something was dragged
on('layout', setLayout);
function setLayout(d) {
  if (drag) { late = d; return; }
  if (L && L.sel !== d.sel) more.clear();             // another one picked in Studio's list
  for (const [id, e] of Object.entries(d.elements)) {
    d.elements[id] = Object.assign({}, LOOK, e, Array.isArray(e.box) ? { x: e.box[0], y: e.box[1], w: e.box[2], h: e.box[3] } : null);
    d.elements[id].opts = e.opts || {};
  }
  L = d;
  for (const id of [...more]) if (id === L.sel || !L.elements[id] || !L.elements[id].on || L.elements[id].lock) more.delete(id);
  document.body.style.background = TOKEN ? (d.back_css || '#22262d') : 'transparent';
  findWants(); render();
}
on('tick', d => {
  const car = T && T.focus;
  if (d) setClock(d);
  T = d; beat++;
  if (d && d.page) version('tick', d.page);
  if (!d || d.focus !== car) { findWants(); dirty++; }
});
const pages = {};                                     // Studio has a newer page: load it. The version comes by itself or in the tick
const version = (from, d) => { if (pages[from] && pages[from] !== d) location.reload(); pages[from] = d; };
on('page', d => version('page', d));
connect();
