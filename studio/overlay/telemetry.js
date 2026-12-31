// Draws the telemetry page: graphs over the distance round the lap, and small gauges. Like overlay.js it holds
// no settings: Studio pushes the race (static), the layout and the time (tick), and the readings of one lap of
// one car are fetched once and kept. With ?edit=TOKEN it also shows the handles.
// Every reading is drawn at its own time and place. Where there are more readings than pixels, each pixel column
// gets its lowest and its highest one. Nothing is smoothed or left out.
//
// It must run in the browser inside OBS (Chromium 103 to 127, so nothing newer) and cost little at 60 pictures a second:
// what stands still is drawn once into a picture of its own, and paint() does nothing when nothing changed.
// The messages from Studio (server-sent events static, layout, tick, page) and the answer of /telemetry/trace are described in
// core/teltrace.py, a layout in app/telemetry_tab.py.
//
// SHORT NAMES of the whole page. The others stand at the head of the part that uses them first: laps of readings (r, q,
// a channel), pictures (b), graphs (g, l, k, me).
//   S static, L layout, T the last tick (null = nothing to show), C the clock
//   e  an element of the layout, o = e.opts, its own settings
//   rival = the car it is battling, ref = the lap it is compared with, delta = time gained or lost
//   hot lap = one lap picked in Studio to compare with (S.hot). One of another session has no car here: its car is 'hot', its lap the id
//   P  the hot lap that Studio plays now (T.play), or null: see "a lap that is played"
//
// WHAT IS CALLED WHEN. Messages only store things and set `dirty`; all drawing is in paint().
//   static   other race: laps thrown away, pictures hidden.  Same race: each lap is asked for again (S.at is new)
//   layout   setLayout -> findWants (which car needs which channels), render -> look (the boxes), handles (editor)
//   tick     setClock; another car on camera, or another lap is played: findWants
//   page     version -> the page loads itself again
//   answer of /telemetry/trace   load -> take -> place (where the car was)
//
//   every frame   loop -> paint          nothing at all when neither the time nor anything else changed
//     fights                             another rival: findWants
//     for each element that is on:
//       state                            can it show something? asks for its laps: lapAt, lapOf -> load, refOf
//       look                             only when it appears, goes or has other words
//       DRAW[type], one of these:
//         graph (also delta)
//           part, for each lap in sight  lapOf, refOf, deltaOf (kept until one of the two laps is new)
//           frame, window_               only when b.key changed: what stands still
//           whole  or  rolling
//             strip                      rolling only, when the car is at the end of the strip
//             under                      rolling only: the numbers under it
//             grow -> draw -> trail      this lap's lines as far as the car has come
//             uncover, heads             the rival's line; the dots and names at the ends of the lines
//           readout                      the numbers at the right, when one of them reads differently
//         number, bars, wheel, tyres     held first: it says null when it would look the same, then nothing is drawn
//     ahead                              asks for the next lap, and for that of the next rival
//     drop                               forgets the laps that were not used for longest
'use strict';
const TOKEN = new URLSearchParams(location.search).get('edit');
const stage = document.getElementById('stage'), guides = document.getElementById('guides');
let S = null, L = null, T = null, scale = 1, drag = null;
let dirty = 1, frameNo = 0;                           // dirty: something else than the time changed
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
// t: the replay's time at the last tick, at: when that was (this page's own clock, ms), rate: 1 = normal speed, 0 = paused
// pull: how much faster or slower it runs until the next tick, to get there. It was set to the right time at once before: a small
// step ten times a second, sometimes back, which showed in values that change at every picture
const HOLD = .5;                                      // s: no tick for so long = stand still
const C = { t: 0, at: 0, rate: 0, pull: 0 };
const now = () => { const s = Math.min(HOLD, (performance.now() - C.at) / 1000); return C.t + s * C.rate + Math.min(s, .1) * C.pull; };
function setClock(d) {
  const was = now(), rate = d.rate == null ? 1 : d.rate, err = d.t - was;
  const jump = !T || !rate || rate !== C.rate || Math.abs(err) > Math.max(.05, .25 * Math.abs(rate));
  C.t = jump ? d.t : was; C.pull = jump ? 0 : err * 1.5;      // 15 % of the error in the 0.1 s to the next tick
  C.at = performance.now(); C.rate = rate;
}

// ------------------------------------------------------- laps of readings
// r  the readings of one lap of one car (laps): ch {channel}, miss {channel: why not}, pos = where the car was, t0, t1, time
//    (the lap time), whole, line = begun at the line or from the grid (fair), length, way (pos as Studio sent it), ok = the answer is here, gone = there is no such lap,
//    ver = goes up with every answer, at = the S.at it was asked under, asked, next, tries = the questions, used = last frame
// q  the same of the lap it is compared with. In the drawing functions q is one channel; in paint() pixels, as b.q
// a channel: t (session time, s), d (metres round the lap), v (value, NaN = none), rm (the farthest it had been, always rising:
//    for looking up a place), lo, hi, step, unit, range, hold (s a value may still be shown after the last reading)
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
  if (e.type === 'lines') return ['Throttle', 'Brake'];
  return list(o.ch || 'Speed').slice(0, 4);
}
// A LAP THAT IS PLAYED. Studio plays laps the user picked, with some seconds before and after. A graph of a whole lap then shows that lap
// all the time: before the line it is empty, after the line it stays as it was, also when rF2 stands there. Else it would show the lap
// before, nearly full, and jump to the next one while OBS still records. Only its lap and its time are other ones (carOf, lapIn, timeIn);
// it is drawn like any other lap. Nothing is remembered: all of it follows from the last tick, also when Studio leaves a lap out.
// there: rF2 has made the jump to it. Until then its clock is somewhere else (up to 2.7 s), and the lap would be shown complete for a moment.
let P = null;
const pairs = e => e.type === 'graph' || e.type === 'delta' || e.type === 'lines';      // can be compared with another lap
const fills = e => pairs(e) && !(e.opts.span > 0);      // shows a whole lap
const onCamera = e => e.opts.car == null || e.opts.car === 'focus';
const played = e => P && fills(e) && (onCamera(e) || +e.opts.car === P.car) ? P : null;
function playing(t) {                                 // two laps that follow each other: the next one begins at the line, not with the tick after it
  const p = T && T.play, n = p && p.next;
  if (p && n && p.there && n.car === p.car && t >= p.t1) {
    const q = lapOf(n.car, n.lap);
    if (q.ok && Math.abs(q.t0 - p.t1) < .05) return { car: n.car, lap: n.lap, t0: q.t0, t1: q.t1, there: true, next: null, best: T.best };
  }
  return p || null;
}
const lapIn = (e, t) => { const p = played(e); return p ? p.lap : lapAt(carOf(e), t); };      // the lap an element shows, and the time it shows it at
function timeIn(e, t) {                                // t0 and t1 of the readings where they are here: Studio's own are rounded
  const p = played(e); if (!p) return t;
  const r = laps.get(p.car + '|' + p.lap), a = r && r.ok ? r.t0 : p.t0, b = r && r.ok && r.t1 != null ? r.t1 : p.t1;
  return p.there ? Math.min(Math.max(t, a), b) : a;
}
const waits = (e, t) => { const p = played(e); return !!p && (!p.there || t < p.t0); };      // before the line
const carOf = e => played(e) ? P.car : onCamera(e) ? (T ? T.focus : null) : +e.opts.car;
const battles = e => pairs(e) && e.opts.ref === 'battle';
const heats = e => pairs(e) && e.opts.ref === 'hot';
const hotCar = () => { const h = S && S.hot; return h && h.state === 'ok' ? h.car == null ? 'hot' : h.car : null; };
const rivalAt = (car, t) => { const r = ((S && S.rivals || {})[car] || []).find(x => x[0] <= t && t < x[1]); return r ? r[2] : null; };      // the car it is battling, as Studio worked it out
const refCar = e => heats(e) ? hotCar() : battles(e) ? rivalAt(carOf(e), timeIn(e, now())) : pairs(e) && e.opts.ref && typeof e.opts.ref === 'object' ? +e.opts.ref.car : null;
const SOON = 5;                                       // s: the next rival's lap is fetched so long before
const soonCar = e => battles(e) ? rivalAt(carOf(e), timeIn(e, now()) + SOON) : null;
const nextCar = e => onCamera(e) && P && P.next ? P.next.car : null;      // it will be on camera when the next lap is played
let fought = '';
function fights() {                                   // another rival: other cars and channels are needed
  const k = Object.values(L.elements).filter(e => e.on && battles(e)).map(e => refCar(e) + '>' + soonCar(e)).join('|');
  if (k !== fought) { fought = k; findWants(); }
}
function findWants() {
  wants = new Map();
  if (L) for (const e of Object.values(L.elements)) if (e.on) for (const c of new Set([carOf(e), refCar(e), soonCar(e), nextCar(e)])) if (c != null) {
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
  fetch('/telemetry/trace?' + (r.car === 'hot' ? 'hot=' + encodeURIComponent(r.lap) : 'car=' + r.car + '&lap=' + r.lap) + '&ch=' + need.map(encodeURIComponent).join(',') + '&rev=' + S.rev).then(a => {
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
// (Studio puts an empty reading into a hole of more than 0.5 s, of a slow channel 3 readings: inside a lap that decides.)
const HOLDS = 1;
const nums = a => { const r = new Float64Array(a.length); for (let i = 0; i < a.length; i++) r[i] = a[i] == null ? NaN : a[i]; return r; };
function take(r, j) {                                 // an answer of /telemetry/trace into the readings of its lap
  Object.assign(r, { ok: true, t0: j.t0, t1: j.t1, time: j.time, whole: j.whole, line: j.line !== false, length: j.length || S.length });
  for (const [n, c] of Object.entries(j.ch || {})) {
    delete r.miss[n];
    if (!c.t.length) { r.miss[n] = 'no readings in this lap'; delete r.ch[n]; continue; }
    const t = nums(c.t), d = nums(c.d), v = nums(c.v);
    let lo = Infinity, hi = -Infinity;
    for (let i = 0; i < v.length; i++) { if (v[i] < lo) lo = v[i]; if (v[i] > hi) hi = v[i]; }
    r.ch[n] = { unit: c.unit || '', src: c.src, step: !!c.step, range: c.range, t, d, v, rm: farthest(d), lo, hi, hold: c.step ? HOLDS : Math.max(HOLDS, 3 * (t[t.length - 1] - t[0]) / Math.max(1, t.length - 1)) };
  }
  for (const [n, why] of Object.entries(j.missing || {})) { r.miss[n] = why; delete r.ch[n]; }
  if (j.pos && j.pos.t.length) {
    r.way = { t: nums(j.pos.t), d: nums(j.pos.d) };
    if (j.pos.x && j.pos.x.length === j.pos.t.length) Object.assign(r.way, { x: nums(j.pos.x), z: nums(j.pos.z), rm: farthest(r.way.d) });      // for the driving lines
  }
  r.tints = null; r.cuts = null; r.low = null; r.speeds = null;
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
// t: the time the element shows
// when that lap was driven, to know who was in the car: its end, or now for one that is not over or not here yet
function ran(c, n, t) { const z = laps.get(c + '|' + n); return z && z.ok && z.t1 != null ? Math.min(z.t1, t) : t; }
// tla: the three letters of its driver, '' for a lap of another session
function refOf(e, car, lap, t) {
  const o = e.opts.ref, best = c => { const b = ((played(e) || T).best || {})[c]; return b == null ? null : +b; };
  let c = car, n = null, name = '', tla = '', live = false;
  if (!o || o === 'none') return null;
  if (o === 'hot') {                                    // never the played lap in its place: without readings there is no reference
    const h = S.hot, k = hotCar(); if (k == null) return null;
    const self = k === car && h.lap === lap;
    return { car: k, lap: k === 'hot' ? h.id : h.lap, name: self ? 'HOT' : (h.num ? '#' + h.num + ' ' : '') + h.name, tla: S.byId[k] ? carInfo(k, h.t1 != null ? Math.min(h.t1, t) : ran(k, h.lap, t)).tla : '', live: false, self, hot: h };
  }
  if (o === 'battle') {
    c = rivalAt(car, t); if (c == null) return null;
    const i = carInfo(c, t); n = lap; name = (i.num ? '#' + i.num + ' ' : '') + i.name; tla = i.tla; live = true;      // live: only what it has driven by now
  } else if (o === 'best') { n = best(car); name = 'BEST'; } else if (o === 'last') { n = lap - 1; name = 'LAST'; } else if (typeof o === 'object') {
    c = +o.car; n = o.lap === 'same' || o.lap == null ? lap : o.lap === 'best' ? best(c) : +o.lap;
    const i = carInfo(c, ran(c, n, t)); name = c === car ? '' : (i.num ? '#' + i.num + ' ' : '') + i.name; tla = i.tla;
  }
  return n == null || n < 1 ? null : { car: c, lap: n, name, tla, live, self: c === car && n === lap };
}
// live (the car it is battling): the gap on the track itself, as one of the two laps may have a pit stop in it; and a reading
// is there from when both have come by that place, not when only the first of the two has
// p, z: where the car and the reference were (pos); at: from when each value may be shown; over: see below; T1, D1, V1, R1: the result
// Both laps have to begin at the line: one out of the garage begins with the file or the first record of the car, which stands there, and the
// difference would be wrong by that time. The gap to the car it is battling is on the race's own clock: that is always right
const fair = (r, q, live) => live || r.line && q.line;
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
// t, d, y = how far the line has come (on its way to the next reading, or level for a stepped channel).
// y is also what the numbers and gauges show. Only
// for the eye: it is always between two readings that are there, and nothing is worked out from it
function tipOf(c, t, pos) {
  const i = upto(c.t, t);
  if (i < 0) return null;
  const v = c.v[i], n = i + 1 < c.t.length, k = n ? (t - c.t[i]) / (c.t[i + 1] - c.t[i]) : 0;
  if (!n && t > c.t[i] + c.hold) return { i, v: NaN, t: c.t[i], d: c.d[i], y: NaN };      // the readings have ended: the line stays, there is no value
  const to = n && c.v[i + 1] === c.v[i + 1];
  return { i, v, t: c.step || (n && to) ? t : c.t[i], d: c.step ? distAt(pos, t) : n && to ? between(c.d[i], c.d[i + 1], k) : c.d[i], y: c.step || !to ? v : between(v, c.v[i + 1], k) };
}

// The value of a channel at a place of the lap, between the two readings around it: where it got there first (rm). NaN = not known
function atPlace(c, d, q) {
  if (!c || d !== d) return NaN;
  const j = lower(c.rm, d + 1e-9);
  if (!j) return NaN;
  if (c.step || j >= c.t.length) return j < c.t.length || c.rm[j - 1] >= d - 5 || (q && q.whole && q.t1 - c.t[j - 1] <= c.hold) ? c.v[j - 1] : NaN;      // up to 5 m after the last reading: the end of a lap
  const a = c.v[j - 1], b = c.v[j], D = c.rm[j] - c.rm[j - 1];
  return b === b && D > 0 && c.t[j] - c.t[j - 1] <= c.hold ? between(a, b, (d - c.rm[j - 1]) / D) : a;
}
// How much faster (+) or slower (-) this car was than the lap it is compared with, at the same place on the track, for each of its places
// (way). Not at the same moment: 70 m further on the other car brakes already while this one is still flat out, and that says nothing.
// at: from when it is known; a rival (live) can come by there later than this car
function speedsOf(r, q, live) {
  const k = q.k + '/' + q.ver + (live ? '/live' : '');
  if (r.speeds && r.speeds.k === k) return r.speeds;
  const w = r.way, n = w.t.length, v = new Float32Array(n), at = live ? new Float64Array(n) : null, mine = r.ch.Speed, its = q.ch.Speed;
  for (let i = 0; i < n; i++) {
    const p = mine && tipOf(mine, w.t[i], r.pos);
    v[i] = p && w.d[i] >= 0 ? p.y - atPlace(its, w.d[i], q) : NaN;
    if (live) at[i] = Math.max(w.t[i], timeAt(q, w.d[i]));
  }
  return r.speeds = { k, v, at };
}
const timeAt = (q, d) => { const p = q.pos, j = lower(p.rm, d); return d !== d || j >= p.t.length ? Infinity : j ? between(p.t[j - 1], p.t[j], (d - p.rm[j - 1]) / (p.rm[j] - p.rm[j - 1])) : p.t[0]; };      // when it first got there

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
// b  what is on the page for an element (els[id]):
//    el its box, pics the pictures in it, say the words, cv {name: canvas}, q = pixels of the screen for one unit of the layout
//    key = what the pictures that stand still were made of: another key, drawn anew.   g = the graph as frame() laid it out
//    live = how far this lap's lines were put down: at {channel: reading}, t the time then; rolling also lo, x, g (see rolling)
//    win, roll = the window of a rolling graph and which kind it is.   said = the numbers that stand at the right
//    shown, words, blank, bad = what paint() did with it.   car, lap, t = what it showed last.   on = still the same car, without a jump
//
// THE PICTURES OF A GRAPH, the top one first. A canvas lies over those made before it (telemetry.css gives no order);
// `ref` is put in right after base or back. A gauge has only `base`.
//
//   a whole lap                                             drawn
//     top    ends of the lines, dots, names, cursor         every frame (its right part, the numbers: when they change)
//     area   brake or delta, at 30 % (telemetry.css)        with `live`
//     live   the lines of this lap                          a piece added every PIECE pixels; wiped after a jump back or a new key
//     ref    the rival's line, only with "battling"         new key; uncovered as far as that car is
//     base   panel, scales, names, corners, title and       new key
//            the line of any other lap it is compared with
//
//   a rolling graph
//     top    as above, and the numbers under the graph      every frame
//     win    a window onto the strip, which is wider; the four in it are only moved each frame
//       live   earlier laps in sight and this lap           new strip; pieces added as above
//       area   the same                                     new strip; as above
//       ref    the rival's line, only with "battling"       new strip; uncovered as above
//       back   grid, corners, start line, other references  new strip
//     base   panel, scales, names, title                    new key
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
// base: the same as an area down to that height, closed wherever the line breaks. Nothing to draw between readings without a value.
// a, b: the first and last reading. Y: value -> height. step: level until the next one. q: screen pixels for one unit.
// back: how far left of the first reading an area begins, so that no seam is seen between two pieces of it.
// Inside: k = the pixel column, bk = that of the reading before, n = readings in it so far, lo and hi = the smallest and largest y in it
// with their x (xl, xh) and reading (il, ih), xe, ye = the last point, open = a line has begun.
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
// g  a graph as frame() lays it out: lanes, x0 x1 y0 y1 its field, kx = pixels of the layout for one metre or second, ox = pixel of 0,
//    span = metres or seconds in sight, gut, strip, topH, tagW = room kept free (below), time, roll, delta = which kind of graph.
//    In rolling() v.g is the same graph measured on the strip, where x0 is 0
// l  a lane: ch, y0, y1, lo, hi, s = step of the scale, u = unit, Y(value) = pixel, ticks, head = its title when it has all four wheels
// k  one line of a lane: n name, col colour, tag the short name at its end, nm the name at the right
// me the lap being driven, one of `parts`: { lap, r, f = refOf(), ref = the readings of that lap or null, ch = its channels, off }
// p  mostly tipOf(): how far a line has come. A part in `parts`, a place in trail()
//
//   +--------------------------------------------------+
//   | title line                                  topH |
//   |        corner names                        strip |
//   | scale |  lane 1                  | tagW |  gut   |   tagW: names at the ends of the lines
//   |       |  lane 2                  |      |        |   gut: the numbers (readout)
//   |          metres or time                          |
//   +--------------------------------------------------+
//          x0                         x1
const LINE = 3, THIN = 2, TURN = '#ffd21f';                            // px at 1080p
const refCol = c => mix(c, '#e6ebf2', .55);
// Draws a graph or the time difference: the parts to show, the picture that stands still if anything in it changed, the
// lines as far as the car has come, and the numbers at the right
function graph(b, e, now, before) {                    // before: a lap that is played has not begun yet
  const o = e.opts, car = carOf(e), lap = lapIn(e, now), who = carInfo(car, now), r = lapOf(car, lap), delta = e.type === 'delta';
  const time = o.x === 'time', roll = o.span != null && o.span !== 'lap' && +o.span > 0 ? +o.span : 0;
  const names = delta ? ['Delta'] : channels(e).filter(n => r.ch[n]);
  // the parts to show: this lap, and when rolling what came before it as far as it can be seen
  const part = n => {
    const rec = n === lap ? r : lapOf(car, n), f = refOf(e, car, n, now), q = f && !f.self ? lapOf(f.car, f.lap) : null, ref = q && q.ok && q.pos ? q : null;
    return { lap: n, r: rec, f, ref, ch: !rec.ok ? {} : delta ? (ref && rec.pos && fair(rec, ref, f.live) ? { Delta: deltaOf(rec, ref, f.live) } : {}) : rec.ch };
  };
  const parts = [part(lap)], me = parts[0], head = time ? now - r.t0 : distAt(r.pos, now);
  me.off = 0;
  if (roll) for (let n = lap - 1, off = 0; n >= 1 && parts.length < 4; n--) {
    if (head - roll >= off) break;
    const p = part(n); if (!p.r.ok) break;
    off -= time ? p.r.t1 - p.r.t0 : p.r.length; p.off = off; parts.push(p);
  }
  // head: how far the car is in this lap, in s or m. off of a part: where its lap begins on that scale (0 = this lap, below 0 = before it)
  const says = TOKEN && o.ref === 'hot' ? hotSays(names, me) : '';
  const key = [looks(e), b.q, S.rev, S.at, car, who.name, me.f && me.f.name, says, ...parts.map(p => p.r.k + '.' + p.r.ver + (p.ref ? '/' + p.ref.k + '.' + p.ref.ver : p.f && p.f.self ? '/self' : ''))].join('|');
  if (b.key !== key) { b.key = key; b.g = frame(b, e, { names, parts, me, time, roll, delta, r, car, lap, who, says }); b.live = null; b.said = null; window_(b, String(roll > 0) + (areas(b.g) ? 'a' : '')); }
  const g = b.g;
  if (roll) rolling(b, e, g, parts, head, now); else whole(b, e, g, me, head, now, before);
  if (g.gut && !(!before && b.on && now - r.t0 < .1 && names.some(n => r.ch[n] && upto(r.ch[n].t, now) < 0))) readout(b, e, g, me, now, before);      // not in the moment between the line and the first reading after it
}
// For the editor: why there is no thin line, or not all of it. The stream does not say it
function hotSays(names, me) {
  const h = S.hot, q = me.f && !me.f.self ? laps.get(me.f.car + '|' + me.f.lap) : null;
  if (!h) return 'No hot lap chosen';
  if (h.state !== 'ok') return h.state === 'load' ? 'Loading' : 'Hot lap: ' + h.why;
  if (!q) return '';                                   // this lap is the hot lap itself
  if (q.gone) return 'No readings of the hot lap';
  if (!q.ok) return 'Loading';
  const lost = names.filter(n => n !== 'Delta' && !q.ch[n] && q.miss[n]);
  return [lost.length ? 'Hot lap: ' + why(q, lost) : '', h.whole ? '' : 'The hot lap is not whole', q.line ? '' : 'It did not begin at the line: no time difference'].filter(x => x).join('. ');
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
// What stands still: scales, names and, for a whole lap, the reference. Gives g. All sizes follow the size of the letters (fs), so a
// graph keeps its proportions when the user changes them. What each makes room for (why just these values: reason not found):
//   topH 1.75 the title line, .5 only a margin.   strip 1.15 one line of corner names.   under the field 1.55 one line of numbers, or
//   .5 a margin when the box is lower than 7 (small: no numbers there).   gut 7.2 the numbers at the right, none in a box narrower
//   than 26, where they would take over a quarter.   tagW 2.8 the short names.   gap .7 between lanes.   x0 at least 3.4, else what the
//   widest number of the scale needs.   weight .55: a gear lane gets about half the height of another.   1.5 (delta 2): the least
//   height for one step of a scale
// x: what graph() found out, see there. by: laneKey -> lane. c: base; z further down: the picture the reference goes into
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
    // pedals 0 to 100, steering, G and turning rates the same to both sides of 0, the delta always with 0 in it; then round steps, unless ends are set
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
  g.x0 = Math.max(fs * 3.4, fs * .7 + wide + fs * .5); g.x1 = e.w - g.gut - tagW; g.y0 = y0; g.y1 = y1; g.strip = strip; g.turns = !time && (o.corners || o.marks) && (S.corners || []).length > 0; g.topH = topH; g.tagW = tagW; g.small = small;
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
    const who = x.who, ty = topH * .54; let tx = fs * .7;
    c.fillStyle = who.colour || '#9aa7b8'; round(c, tx, ty - fs * .58, 5, fs * 1.12, 2); c.fill(); tx += fs * .55 + 2;
    const put = (s, k, bold, a) => { font(c, e, k, bold); text(c, s, tx, ty, e.fg, 'left', a); tx += c.measureText(s).width + fs * .6; };
    if (delta && !o.title) put(me.f && me.f.live ? 'GAP' : 'DELTA', 1, true, 1);
    if (o.title) put(o.title, 1, true, 1);
    put((who.num ? '#' + who.num + ' ' : '') + who.name, 1, !o.title && !delta, o.title || delta ? .8 : 1); put('LAP ' + x.lap, 1, false, .8);
    const lost = !delta && channels(e).filter(n => r.miss[n]);
    if (lost && lost.length && (o.missing === 'say' || TOKEN)) put(why(r, lost), .8, false, .6);
    let rx = e.w - fs * .7;
    if (legend && me.f) {
      const f = me.f, q = me.ref, s = f.self ? 'THIS IS THE ' + (f.name || 'REFERENCE') + ' LAP' : f.live ? f.name : (f.hot ? [f.name, 'LAP ' + f.hot.lap, f.hot.time ? lapTime(f.hot.time) : '', f.hot.date] : [f.name, 'LAP ' + f.lap, q && q.time && q.line ? lapTime(q.time) : '']).filter(z => z).join('  ');
      font(c, e, .9);
      const w = c.measureText(s).width;
      if (rx - w - fs * 3 > tx) {
        text(c, s, rx, ty, e.fg, 'right', .85); rx -= w + fs * .5;
        if (f.car !== x.car && f.car !== 'hot') { c.fillStyle = carInfo(f.car).colour; round(c, rx - 5, ty - fs * .5, 5, fs, 2); c.fill(); rx -= fs * .55 + 2; }
        if (!f.self && !delta) { c.fillStyle = refCol('#ffffff'); c.globalAlpha = .85; c.fillRect(rx - fs * 1.6, ty - THIN / 2, fs * 1.6, THIN); c.globalAlpha = 1; }
        if (delta) text(c, f.live ? 'to' : 'against', rx, ty, e.fg, 'right', .55);
        rx -= fs * (delta ? 3.6 : 1.6);
      }
    }
    if (x.says) fitted(c, e, x.says, .8, tx, ty, rx - fs - tx, .6);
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
  if (g.turns) turns(c, e, g, g.ox, 0, g.span);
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
function turns(c, e, g, ox, lo, hi) {                   // the corners: a line, clear when they are marked, and the name (if there is a line for names) where there is room for it
  let end = -1e9; font(c, e, .82);
  for (const k of S.corners) {
    if (k.d < lo || k.d > hi) continue;
    const X = ox + k.d * g.kx, w = c.measureText(k.name).width;
    if (e.opts.marks) { c.fillStyle = TURN; c.globalAlpha = .8; c.fillRect(X - 1, g.y0, 2, g.y1 - g.y0); c.globalAlpha = 1; } else mark(c, e, g, X, .22);
    if (!g.strip) continue;
    if (X - w / 2 < Math.max(end + e.fs * .5, g.x0 - e.fs) || X + w / 2 > g.x1 + g.tagW) continue;
    text(c, k.name, X, g.y0 - g.strip * .48, e.fg, 'center', .8); end = X + w / 2;
  }
}
// the line of the lap it is compared with: thinner, paler and without an area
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
// X: the pixel where the lines end. tags: the names to write, y where the line is, at where the name goes so that no two overlap.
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
      if (l.ch.length > 1) tags.push({ k, y, at: y }); else if (g.delta && !g.gut) tags.push({ k: { ...k, col: p.y > 0 ? LOSS : GAIN }, y, at: y, s: signed(p.y) });      // no room for it at the right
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
// v.at: up to which reading each line is put down. ends: per line { k, q the channel, p its tip, from }. G: g as the top picture sees it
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
// A graph of the whole lap. The pictures: live (lines put down), area (brake, delta), top (the end of the lines, dots, the cursor)
function whole(b, e, g, me, head, now, before) {
  const c = canvas(b, 'live', e), area = areas(g) ? canvas(b, 'area', e) : null, top = canvas(b, 'top', e), X = g.ox + head * g.kx;
  if (!b.live || now < b.live.t - 1e-4) { for (const k of [c, area, top]) if (k) wipe(k, e); b.live = { at: {} }; b.said = null; }
  top.clearRect(0, 0, g.x1 + g.tagW, e.h);              // from the very top: a dot at 100 % reaches over its lane
  const seen = X >= g.x0 - 1 && X <= g.x1 + 1;            // not while still on the grid, before the line
  if (seen) { top.fillStyle = '#fff'; top.globalAlpha = .55; for (const l of g.lanes) top.fillRect(X - .75, l.y0, 1.5, l.y1 - l.y0); top.globalAlpha = 1; }
  if (!before) grow(b, g, me, now, c, area, top);       // else a reading exactly on the line would stand there as a dot
  if (me.f && me.f.live && me.ref && !g.delta) {
    const at = come(g, me.ref, now), x = at < 0 ? 0 : Math.min(g.x1 + 3, g.ox + at * g.kx); uncover(b, x, e.w);
    if (at >= 0 && x <= g.x1) { top.fillStyle = carInfo(me.f.car).colour; top.globalAlpha = .9; for (const l of g.lanes) top.fillRect(x - .75, l.y0, 1.5, l.y1 - l.y0); top.globalAlpha = 1; }      // where that car is
  }
  if (seen && !(before && !g.delta)) heads(top, e, g, me, X - behind(g, me, head, now), now);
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
function rolling(b, e, g, parts, head, now) {           // lo: the place at the left edge, W: the width of the strip, v.lo: where the strip begins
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
    if (g.turns) turns(back, e, g, ox, Math.max(0, from), Math.min(to, p.r.length));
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
// the numbers at the right: the value at this moment, and beside it that of the reference at the same place, both between their two
// readings, as the end of the line is. v: this car's, w: that of the reference, big: the name over the number, else both in one line
function readout(b, e, g, me, now, before) {
  const place = g.time ? null : distAt(me.r.pos, now), cells = new Map();
  for (const l of g.lanes) for (const k of l.ch) {
    const q = me.ch[k.n], p = q && !(before && !g.delta) && tipOf(q, now, me.r.pos), f = !g.delta && me.ref && me.ref.ch[k.n]; let w = null;
    if (f && me.f.live) { if (now >= me.ref.t0) { const z = tipOf(f, now, me.ref.pos); if (z && z.y === z.y) w = z.y; } }      // of the car it is battling: at this very moment
    else if (f) { const z = g.time ? tipOf(f, me.ref.t0 + now - me.r.t0, me.ref.pos) : { y: atPlace(f, place, me.ref) }; if (z && z.y === z.y) w = z.y; }
    cells.set(k, { v: p ? p.y : null, w, s: g.delta ? '' : show(q, k.n, p ? p.y : null), t: w == null ? '' : show(f, k.n, w) });
  }
  const said = [...cells.values()].map(x => g.delta ? signed(x.v) : x.s + '/' + x.t).join('|');
  if (b.said === said) return;                         // the same words: they stand there already
  b.said = said;
  const c = canvas(b, 'top', e), fs = e.fs, x = e.w - g.gut + fs * .2, right = e.w - fs * .7, W = right - x;
  c.clearRect(e.w - g.gut, 0, g.gut, e.h);
  for (const l of g.lanes) {
    const n = l.ch.length, H = l.y1 - l.y0, rows = Math.min(H / n, fs * 3.6), y0 = l.y0 + (H - rows * n) / 2, big = rows >= fs * 2.2;
    l.ch.forEach((k, i) => {
      const q = me.ch[k.n], { v, w, s: val, t: other } = cells.get(k), y = y0 + rows * i, m = y + rows / 2, bar = Math.min(rows * .8, fs * 2.8);
      if (g.delta) {
        const none = v == null || v !== v, s = Math.min(fs * 2.1, H * .55) / fs, a = none ? 0 : +v.toFixed(2), word = H > fs * 3.2;
        font(c, e, s, true); text(c, signed(v), right, m - (word ? fs * .5 : 0), none ? e.fg : a > 0 ? mix(LOSS, '#ffffff', .25) : a < 0 ? mix(GAIN, '#ffffff', .25) : e.fg, 'right');
        if (word && !none) { font(c, e, .85); text(c, me.f && me.f.live ? (a > 0 ? 'BEHIND' : a < 0 ? 'AHEAD' : 'LEVEL') : a > 0 ? 'SLOWER' : a < 0 ? 'FASTER' : 'EQUAL', right, m + fs * s * .5 + fs * .2, e.fg, 'right', .75); }
        return;
      }
      c.fillStyle = k.col; round(c, x, m - bar / 2, 5, bar, 2); c.fill();
      if (big) {
        const vs = Math.min(1.75, rows / fs * .5), u = unitOf(q.unit);
        const nm = k.nm + (u && !l.head ? '  ' + u : '');
        font(c, e, .82); const nw = c.measureText(nm).width, room = W - fs * .6; if (nw > room) font(c, e, .82 * room / nw); text(c, nm, x + fs * .6, m - rows * .27, e.fg, 'left', .75);
        font(c, e, vs, true); text(c, val, x + fs * .6, m + rows * .17, e.fg); const ww = c.measureText(val).width;
        if (w != null && W - ww > fs * 3) { font(c, e, .95); text(c, other, right, m + rows * .2, refCol(k.col), 'right', .85); }
      } else {
        const z = Math.min(1, rows / fs * .85), s = val, two = w != null, xr = two ? right - fs * 2.1 : right;
        font(c, e, z * 1.05, true); text(c, s, xr, m, e.fg, 'right');
        fitted(c, e, k.nm, z * .85, x + fs * .5, m, xr - c.measureText(s).width - fs * .3 - (x + fs * .5), .8);
        if (two) { font(c, e, z * .85); text(c, other, right, m, refCol(k.col), 'right', .85); }
      }
    });
  }
}

// --------------------------------------------------------------- gauges
// They show the value at this moment, on its way from one reading to the next (tipOf, y); a gear or another stepped channel holds.
// Values come unevenly, about 44 a second for most cars and 2 for some temperatures: without this a needle would jump.
// bit: how small a change of this value can be seen, of the channel n; what looks the same is not drawn again
const held = (b, e, now, bit) => {                      // the values now, and whether there is anything new to draw
  const car = carOf(e), r = lapOf(car, lapAt(car, now)), names = channels(e).filter(n => r.ch[n]);
  const v = names.map(n => { const p = tipOf(r.ch[n], now, r.pos); return p ? p.y : null; }), key = [looks(e), b.q, r.k, r.ver, ...v.map((x, i) => x == null || x !== x ? x : show(r.ch[names[i]], names[i], x) + '/' + Math.round(x / bit(r, names[i])))].join('|');
  if (key === b.key || (b.on && v.some(x => x == null) && now - r.t0 < .1)) return null;      // the first reading of a lap comes a moment after the line: what is up stays till then
  b.key = key; const c = panel(b, e);
  return { r, names, v, c };
};
function limits(e, r, n) {                              // of a gauge: as set, else 0..100 for a pedal, else what this lap has
  const q = r.ch[n], o = e.opts, g = q.range || (pedal(n) ? [0, 100] : even(n) ? (m => [-m, m])(Math.max(Math.abs(q.lo), Math.abs(q.hi), plain(n) === 'Steering' ? 100 : 0)) : [q.lo, q.hi]), pick = v => v && typeof v === 'object' ? v[n] : v;
  const lo = set(pick(o.min)), hi = set(pick(o.max)), a = lo != null ? lo : g[0], z = hi != null ? hi : g[1];
  return [a, z > a ? z : a + 1];
}
function number(b, e, now) {                            // the name over the value, or beside it when it is low
  const h = held(b, e, now, () => Infinity); if (!h) return;      // only its text is seen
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
function bars(b, e, now) {                              // from 0, also to the other side; next to each other or below each other
  const h = held(b, e, now, (r, n) => { const [lo, hi] = limits(e, r, n); return (hi - lo) / (Math.max(e.w, e.h) * b.q * 2); }); if (!h) return;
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
  const h = held(b, e, now, () => 100 / ((+e.opts.lock || 540) * 5)); if (!h) return;      // a tenth of a degree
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
  const h = held(b, e, now, (r, n) => { const [lo, hi] = limits(e, r, n); return (hi - lo) / (e.h * b.q); }); if (!h) return;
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

// --------------------------------------------------------- driving lines
// The road from above, the line this car has driven so far, and the whole line of the lap it is compared with.
// S.shape (core/bends.py): way [[metres, x, z]] the middle of the road, road [[metres, lx, lz, rx, rz]] its edges, scenes [{a, b, up}] the
// corners: from a to b metres (b above the length of the lap when the start line is inside), up = the way in.
//
// TWO VIEWS (opts.view). 'follow': the car stays low in the picture and the road ahead points up. 'corners': the same on the straights; before a
// corner that fades out, the whole corner fades in and stands still, turned so that the car comes in from below, and after it the first one
// fades in again. Which view, and how clear it is, follow from the time alone: nothing is remembered, so a jump, a pause and
// a lap that is played again are always right.
//
// v, a view: { u: [ux, uz] up, c: [x, z] the place on the ground that stands at px, py, k: pixels for one metre, lo, hi: metres round the lap in sight }
// The ground is x, z in m, the game's own axes. Right of a direction (ux, uz) is (uz, -ux), as in the radar of overlay.js.
//
//   top    the car's own line, the cars          every frame
//   road   road, names, the other lap's line     a corner: once; following: every frame
//   base   panel and the words below             new key
const ROOM = 25, NEAR = 60;                            // m: so far beside a corner's section the car is still in its picture; two corners so near to each other over the line follow each other
const FADE = .35, BRIEF = 2.5;                         // s: out, and as long in again; a straight shorter than BRIEF is not shown between two corners
const IDLE = '#f2cf45', PLAIN = '#9aa7b8', ROAD = '#333a46', EDGE = '#aab4c3';
const CAR = [1.9, 4.6];                                // m, wide and long: one size for all, the replay does not say it
function cuts(r) {                                     // [[from, to, the corner or -1, view]] of the lap r, in session time. view of a corner: { u, lo, hi, box }
  if (r.cuts && r.cuts.at === S.at) return r.cuts;
  const w = r.way, L = r.length, end = r.t1 == null ? w.t[w.t.length - 1] : r.t1, when = d => { const i = lower(w.rm, d); return i < w.t.length ? w.t[i] : null; }, out = [];
  (S.shape ? S.shape.scenes : []).forEach((s, n) => {
    for (const [a, b] of s.b > L ? [[0, s.b - L], [s.a, L]] : [[s.a, s.b]]) {
      const x = a <= 0 ? r.t0 : when(a), y = b >= L ? end : when(b);
      if (x != null && x < end) out.push([x, y == null ? end : y, n]);
    }
  });
  out.sort((p, q) => p[0] - q[0]);
  // No straight for less than BRIEF: the pictures of two corners follow each other. Not over the line: this lap does not know the next one, and
  // a corner drawn up to the line would change into the other view there without a fade
  for (let i = 1; i < out.length; i++) {
    if (out[i][0] - out[i - 1][1] < BRIEF) out[i][0] = out[i - 1][1] = (out[i][0] + out[i - 1][1]) / 2;
  }
  // The last corner and the first with hardly a straight over the line: both laps have to say the same, so this goes by the metres
  const sc = S.shape ? S.shape.scenes : [], edge = sc.length > 1 && !sc.some(s => s.b > L) && Math.min(...sc.map(s => s.a)) + L - Math.max(...sc.map(s => s.b)) < NEAR;
  if (edge && out.length) { if (out[0][0] - r.t0 < BRIEF) out[0][0] = r.t0; if (end - out[out.length - 1][1] < BRIEF) out[out.length - 1][1] = end; }
  const all = []; let t = r.t0;
  for (const c of out) { if (c[0] > t) all.push([t, c[0], -1]); if (c[1] > c[0]) all.push(c); t = Math.max(t, c[1]); }
  if (t < end || !all.length) all.push([t, end, -1]);
  for (const c of all) if (c[2] >= 0) {                // the picture has all of the road that is driven while it is up, also where it took over a short straight
    const s = S.shape.scenes[c[2]], more = (d, o) => d === d ? [d + o] : [], over = d => s.b > L && d < s.a - L / 2 ? L : 0, d0 = distAt(r.pos, c[0]), d1 = distAt(r.pos, c[1] - 1e-3);
    // a corner over the line is two parts, one in each lap: its view goes by the metres, so that both have the same
    const gap = (a, b) => { const g = ((a - b) % L + L) % L; return g < 200 ? g / 2 + 10 : 0; }, i = sc.indexOf(s), whole = s.b > L && sc.length > 1;
    const lo = whole ? s.a - gap(s.a, sc[(i + sc.length - 1) % sc.length].b) : Math.min(s.a, ...more(d0, over(d0))), hi = whole ? s.b + gap(sc[(i + 1) % sc.length].a, s.b) : Math.max(s.b, ...more(d1, over(d1))), u = s.up, X = [], Y = [];
    for (const o of [0, L]) for (const p of S.shape.way) if (p[0] + o >= lo && p[0] + o <= hi) { X.push(p[1] * u[1] - p[2] * u[0]); Y.push(p[1] * u[0] + p[2] * u[1]); }
    c[3] = { u, lo, hi, box: [Math.min(...X), Math.max(...X), Math.min(...Y), Math.max(...Y)] };
  }
  const got = away(r, all);
  got.at = S.at; got.edge = edge;
  return r.cuts = got;
}
// The picture of a corner is for the car in it. One that was taken back to its garage from there never comes to the end of the corner (the ends go by
// how far it has come): from then on the view goes with it, until it is there again. Not for less than BRIEF, a spin at the way in
function away(r, all) {
  const w = r.way, L = r.length || 0, out = [];
  const add = c => { const p = out[out.length - 1]; if (p && p[2] === -1 && c[2] === -1) p[1] = c[1]; else out.push(c); };
  for (const c of all) {
    if (c[2] < 0) { add(c); continue; }
    const v = c[3], runs = [];
    for (let i = Math.max(0, lower(w.t, c[0])); i < w.t.length && w.t[i] < c[1]; i++) {
      const d = w.d[i], m = w.rm[i] - d < ROOM ? ROOM : 1, on = d !== d || [d, d + L].some(x => x >= v.lo - m && x <= v.hi + ROOM);
      const p = runs[runs.length - 1];
      if (!p) runs.push([c[0], c[1], on]); else if (p[2] !== on) { p[1] = w.t[i]; runs.push([w.t[i], c[1], on]); }
    }
    for (let i = 0; i < runs.length;) {                // the short ones go into the one before
      if (runs.length > 1 && runs[i][1] - runs[i][0] < BRIEF) { if (i) runs[i - 1][1] = runs[i][1]; else runs[1][0] = runs[0][0]; runs.splice(i, 1); if (i && i < runs.length && runs[i][2] === runs[i - 1][2]) { runs[i - 1][1] = runs[i][1]; runs.splice(i, 1); } i = Math.max(0, i - 1); } else i++;
    }
    if (runs.length < 2 && !(runs.length && !runs[0][2])) add(c);
    else for (const x of runs) add(x[2] ? [x[0], x[1], c[2], v] : [x[0], x[1], -1]);
  }
  return out;
}
// The last reading of the lap before and the first of the next one, where they meet: else a car stands still for a moment at the line
function join(r) {
  const w = r.way, n = w.t.length - 1, p = laps.get(r.car + '|' + (r.lap - 1)), q = laps.get(r.car + '|' + (r.lap + 1)), fits = x => x && x.ok && x.at === r.at && x.way && x.way.x;
  if (!w.before && fits(p) && Math.abs(p.t1 - r.t0) < .05) { const i = p.way.t.length - 1; if (w.t[0] - p.way.t[i] < .5) w.before = [p.way.t[i], p.way.x[i], p.way.z[i]]; }
  if (!w.after && r.t1 != null && fits(q) && Math.abs(q.t0 - r.t1) < .05 && q.way.t[0] - w.t[n] < .5) w.after = [q.way.t[0], q.way.x[0], q.way.z[0]];
  return w;
}
const xzAt = (w, t) => {                               // where the car was, [NaN, NaN] where nothing says so
  const i = upto(w.t, t), n = w.t.length - 1;
  const to2 = (a, b) => { const k = (t - a[0]) / (b[0] - a[0]); return [between(a[1], b[1], k), between(a[2], b[2], k)]; };
  if (i < 0 && w.before && t >= w.before[0]) return to2(w.before, [w.t[0], w.x[0], w.z[0]]);
  if (i >= n && w.after && t <= w.after[0] && w.after[0] > w.t[n]) return to2([w.t[n], w.x[n], w.z[n]], w.after);
  if (i < 0) return w.t[0] - t < HOLDS ? [w.x[0], w.z[0]] : [NaN, NaN];
  if (i >= n) return t - w.t[n] < HOLDS ? [w.x[n], w.z[n]] : [NaN, NaN];
  const k = (t - w.t[i]) / (w.t[i + 1] - w.t[i]), to = w.x[i + 1] === w.x[i + 1];
  return to ? [between(w.x[i], w.x[i + 1], k), between(w.z[i], w.z[i + 1], k)] : [w.x[i], w.z[i]];
};
function groundAt(d) {                                 // the middle of the road at d metres, also before 0 and after the line
  const w = S.shape.way, L = S.length, n = w.length;
  d = ((d - w[0][0]) % L + L) % L + w[0][0];
  let lo = 0, hi = n; while (lo < hi) { const m = lo + hi >> 1; if (w[m][0] <= d) lo = m + 1; else hi = m; }
  const a = w[lo - 1] || w[0], b = lo < n ? w[lo] : [w[0][0] + L, w[0][1], w[0][2]], k = b[0] > a[0] ? (d - a[0]) / (b[0] - a[0]) : 0;
  return [between(a[1], b[1], k), between(a[2], b[2], k)];
}
function curve(v) {                                    // through all points, 4 steps from one to the next (Catmull-Rom, as the radar)
  const at = i => v[Math.max(0, Math.min(v.length - 1, i))], out = [];
  for (let i = 0; i + 1 < v.length; i++) for (let k = 0; k < 4; k++) {
    const t = k / 4, a = at(i - 1), b = at(i), c = at(i + 1), d = at(i + 2);
    out.push(b.map((_, n) => .5 * (2 * b[n] + (c[n] - a[n]) * t + (2 * a[n] - 5 * b[n] + 4 * c[n] - d[n]) * t * t + (3 * b[n] - a[n] - 3 * c[n] + d[n]) * t * t * t)));
  }
  if (v.length) out.push(v[v.length - 1]);
  return out;
}
const put = (v, x, z) => { const dx = x - v.c[0], dz = z - v.c[1]; return [v.px + (dx * v.u[1] - dz * v.u[0]) * v.k, v.py - (dx * v.u[0] + dz * v.u[1]) * v.k]; };
// the pedals at each place: 0 = not known, 1 neither, 2 to 5 throttle, 6 to 9 brake, more pedal = the higher number. Both at once: the brake
function tints(r) {
  if (r.tints) return r.tints;
  const w = r.way, out = r.tints = new Uint8Array(w.t.length), T1 = r.ch.Throttle, B1 = r.ch.Brake, step = v => Math.min(3, Math.floor(v / 25));
  const val = (c, t) => { const i = c ? upto(c.t, t) : -1; return i < 0 || (i === c.t.length - 1 && t - c.t[i] > c.hold) ? NaN : c.v[i]; };      // a file has a pedal only where it changed: inside the lap it holds
  for (let i = 0; i < out.length; i++) {
    const a = val(T1, w.t[i]), b = val(B1, w.t[i]);
    out[i] = b >= 4 ? 6 + step(b) : a >= 4 ? 2 + step(a) : a !== a || b !== b ? 0 : 1;
  }
  return out;
}
// How the own line is coloured (opts.by): 'speed' = how much faster or slower than the lap it is compared with at the same place, 'pedals', or
// 'one' colour. Speed needs another lap: without one it is the pedals.
const FULL = 15, SHADES = 10, SAME = '#b4bcc8', DIM = '#6d7684';      // km/h from which the colour is full; steps to it, on each side; no difference; not known
const SPEEDS = [...Array(2 * SHADES + 1)].map((_, i) => { const n = i - SHADES; return n ? mix(SAME, n > 0 ? GAIN : LOSS, .25 + .75 * Math.abs(n) / SHADES) : SAME; });
const speedInk = v => v !== v ? DIM : SPEEDS[SHADES + Math.max(-SHADES, Math.min(SHADES, Math.round(v * SHADES / FULL)))];
const inkBy = (o, q) => o.by === 'one' ? 'one' : o.by !== 'pedals' && q ? 'speed' : 'pedals';
const shade = (col, n) => mix(col, '#14171d', [.5, .32, .15, 0][n]);
const inks = e => { const g = colour(e, 'Throttle', 0), b = colour(e, 'Brake', 1); return [PLAIN, IDLE, ...[0, 1, 2, 3].map(n => shade(g, n)), ...[0, 1, 2, 3].map(n => shade(b, n))]; };
// The readings a..b as a line, one stroke for each stretch of one colour. pick: colour of a reading; tip: how far it has come, in m on the ground
function track(c, v, r, a, b, width, pick, tip) {
  const w = r.way; let open = false, col = null, x = 0, y = 0;
  c.lineWidth = width; c.lineJoin = c.lineCap = 'round';
  const end = () => { if (open) c.stroke(); open = false; };
  for (let i = a; i <= b + (tip ? 1 : 0); i++) {
    const last = i > b, gx = last ? tip[0] : w.x[i], gz = last ? tip[1] : w.z[i];
    if (gx !== gx) { end(); continue; }
    const p = put(v, gx, gz), k = last ? col : pick(i);
    if (open && k === col && i < b && Math.abs(p[0] - x) + Math.abs(p[1] - y) < .8) continue;      // less than a pixel further
    if (open && k !== col) { c.lineTo(p[0], p[1]); end(); }
    if (!open) { c.strokeStyle = col = k; c.beginPath(); c.moveTo(p[0], p[1]); open = true; }
    c.lineTo(p[0], p[1]); x = p[0]; y = p[1];
  }
  end();
}
// What is in sight, as metres of one lap. low: where the lap begins, below 0 on a grid behind the line. Without a length there is no line to begin at again
const spans = (v, L, low) => L ? [[v.lo, v.hi], [v.lo - L, v.hi - L], [v.lo + L, v.hi + L]].map(([a, b]) => [Math.max(low || 0, a), Math.min(L, b)]).filter(([a, b]) => b > a) : [[v.lo, v.hi]];
const lowest = r => { if (r.low == null) { r.low = 0; for (const d of r.way.d) if (d < r.low) r.low = d; } return r.low; };      // not the first: after a jump into the garage it can be there later
function carBox(c, v, w, t, fill, edge) {               // a car at its place, along the way it goes
  const p = xzAt(w, t); if (p[0] !== p[0]) return;
  const a = xzAt(w, t - .08), b = xzAt(w, t + .08); let dx = b[0] - a[0], dz = b[1] - a[1];
  if (!(Math.hypot(dx, dz) > .05)) [dx, dz] = v.u;     // it stands still, or there is nothing on one side
  const q = put(v, p[0], p[1]), n = put(v, p[0] + dx, p[1] + dz), k = Math.max(v.k, 4);
  c.save(); c.translate(q[0], q[1]); c.rotate(Math.atan2(n[0] - q[0], q[1] - n[1]));
  round(c, -CAR[0] / 2 * k, -CAR[1] / 2 * k, CAR[0] * k, CAR[1] * k, .5 * k); c.fillStyle = fill; c.fill(); c.lineWidth = 2; c.strokeStyle = edge; c.stroke(); c.restore();
}
function ground(c, v, e) {                              // the road in sight, and the names of its corners
  const sh = S.shape, L = S.length; if (!sh) return;
  const src = sh.road || sh.way, at = [];
  for (const o of [-L, 0, L]) for (const p of src) if (p[0] + o >= v.lo - 12 && p[0] + o <= v.hi + 12) at.push(p);
  if (at.length > 1) {
    const q = curve(at.map(p => sh.road ? [...put(v, p[1], p[2]), ...put(v, p[3], p[4])] : put(v, p[1], p[2])));
    const side = (j, back) => { for (let i = 0; i < q.length; i++) { const p = q[back ? q.length - 1 - i : i]; if (i || back) c.lineTo(p[j], p[j + 1]); else c.moveTo(p[j], p[j + 1]); } };
    c.lineJoin = 'round'; c.lineCap = 'butt';
    if (sh.road) {                                      // one shape, so that no seams are seen
      c.fillStyle = ROAD; c.beginPath(); side(0); side(2, true); c.closePath(); c.fill();
      c.strokeStyle = EDGE; c.lineWidth = 1.6; for (const j of [0, 2]) { c.beginPath(); side(j); c.stroke(); }
    } else { c.strokeStyle = ROAD; c.lineWidth = 10 * v.k; c.beginPath(); side(0); c.stroke(); }
  }
  if (e.opts.corners === false) return;
  font(c, e, 1);
  for (const k of S.corners || []) for (const o of [-L, 0, L]) {
    const d = k.d + o; if (d < v.lo || d > v.hi) continue;
    const m = groundAt(d), a = groundAt(d - 30), b = groundAt(d + 30), p = put(v, m[0], m[1]), s = put(v, (a[0] + b[0]) / 2, (a[1] + b[1]) / 2), n = put(v, b[0], b[1]);
    let x = p[0] - s[0], y = p[1] - s[1];              // away from the inside of the bend; on a straight to the right
    if (Math.hypot(x, y) < 1.5 * v.k) { x = -(n[1] - p[1]); y = n[0] - p[0]; }
    const h = Math.hypot(x, y) || 1, w = c.measureText(k.name).width;
    x /= h; y /= h;
    // outside the bend; inside it when there is no room for the name out there
    const near = sh.road ? sh.road.filter(q => Math.abs(q[0] - k.d) < 12) : [];
    const edge = s => Math.min(22, near.reduce((m, q) => { const [a, b] = [put(v, q[1], q[2]), put(v, q[3], q[4])].map(g => ((g[0] - p[0]) * x + (g[1] - p[1]) * y) * s / v.k); return Math.max(m, a, b); }, 6));      // m from the middle to the edge on that side
    const spot = s => { const far = (edge(s) + 1.5) * v.k + e.fs * .8, X = p[0] + s * x * far + (s * x > .4 ? 0 : s * x < -.4 ? -w : -w / 2), ok = Math.max(e.fs * .5, Math.min(e.w - w - e.fs * .5, X)); return [ok, p[1] + s * y * far, Math.abs(X - ok)]; };
    const out = spot(1), inn = spot(-1), [X, Y] = out[2] > e.fs * .4 && inn[2] < out[2] ? inn : out;
    c.lineWidth = 4; c.lineJoin = 'round'; c.strokeStyle = 'rgba(12,14,18,.75)'; c.textAlign = 'left'; c.textBaseline = 'middle'; c.strokeText && c.strokeText(k.name, X, Y);
    text(c, k.name, X, Y, e.fg);
  }
}
// A few words beside a car at p, kept inside the picture. side: 1 right of it, -1 left; the other side when there is no room. keep: what it
// remembers from picture to picture: on = the side it is on, left only for one with 20 px more, back only with 25 to spare, else it jumps between
// both in a narrow picture (31 Dec 2026: 45 times in 92 s); box = where it is. off: the box of the other words, never on top of them
function tagAt(c, e, p, side, s, unit, col, top, H, k, size = 1.15, keep = {}, off = null) {
  font(c, e, size, true); const fs = e.fs * size, a = c.measureText(s).width; font(c, e, size * .7); const b = unit ? c.measureText(unit).width : 0;
  const w = a + b + fs * .8, h = fs * 1.35, far = Math.max(2.6 * k, 14) + 8;
  const room = z => z > 0 ? e.w - 3 - p[0] - far - w : p[0] - far - w - 3; let on = keep.on || side;
  if (room(on) < 0 && room(-on) > room(on) + 20) on = -on; else if (on !== side && room(side) > 25) on = side;
  keep.on = on; let x = on > 0 ? p[0] + far : p[0] - far - w;
  x = Math.max(3, Math.min(e.w - w - 3, x)); let y = Math.max(top + h / 2 + 2, Math.min(top + H - h / 2 - 2, p[1]));
  if (off && x < off.x + off.w + 4 && off.x < x + w + 4 && Math.abs(y - off.y) < (h + off.h) / 2 + 2) y = off.y - (h + off.h) / 2 - 2 > top + h / 2 ? off.y - (h + off.h) / 2 - 2 : off.y + (h + off.h) / 2 + 2;
  keep.box = { x, y, w, h }; c.globalAlpha = .85; c.fillStyle = PANEL; round(c, x, y - h / 2, w, h, 4); c.fill(); c.globalAlpha = 1; c.fillStyle = col; c.fillRect(x, y - h * .36, 3, h * .72);
  font(c, e, size, true); text(c, s, x + fs * .4, y + 1, unit ? mix(col, '#ffffff', .25) : e.fg); if (unit) { font(c, e, size * .7); text(c, unit, x + fs * .4 + a, y + 2, e.fg, 'left', .75); }
}
function lines(b, e, now) {
  const o = e.opts, car = carOf(e), lap = lapIn(e, now), r = lapOf(car, lap), w = join(r), L = r.length || S.length, who = carInfo(car, now), fs = e.fs;
  const f = refOf(e, car, lap, now), ref = f && !f.self ? lapOf(f.car, f.lap) : null, q = ref && ref.ok && ref.way && ref.way.x ? ref : null;
  // --- the words below
  const legend = o.legend !== false, top = o.title ? fs * 1.8 : fs * .4, by = inkBy(o, q), fast = by === 'speed', foot = legend ? fs * (by === 'one' ? 1.5 : 2.9) + (q ? fs * 1.35 : 0) : fs * .4, H = e.h - top - foot;
  const own = by === 'one' ? e.acc : null, other = '#ffffff';
  const said = [looks(e), by, b.q, who.name, who.num, q && q.k, q && f.name, q && q.time, q && f.self].join('|');
  if (b.key !== said) {
    b.key = said; b.was = null;
    const c = panel(b, e);
    if (o.title) { font(c, e, 1.1, true); text(c, o.title, fs * .7, top * .55, e.fg); }
    if (legend) {
      let y = e.h - foot + fs * .75; const x = fs * .7, room = e.w - x * 2 - fs * 2.6;
      const row = (wide, white, name) => {
        c.lineCap = 'round';
        if (white) { c.strokeStyle = other; c.lineWidth = wide + 2.6; c.beginPath(); c.moveTo(x, y); c.lineTo(x + fs * 1.8, y); c.stroke(); }
        if (!(white && fast)) { c.strokeStyle = own && !white ? own : white && own ? PANEL : fast ? SAME : COL.Throttle; c.lineWidth = wide; c.beginPath(); c.moveTo(x, y); c.lineTo(x + fs * 1.8, y); c.stroke(); }
        fitted(c, e, name, 1, x + fs * 2.6, y, room, 1); y += fs * 1.35;
      };
      row(5, false, (who.num ? '#' + who.num + ' ' : '') + who.name);
      if (q) row(fast ? 0 : 2.2, true, f.name + (f.live || q.time == null ? '' : '  ' + lapTime(q.time)));
      if (fast) {                                      // the scale of the colours, with what they mean
        const more = '  at the same place'; font(c, e, .85);
        const all = e.w - x * 2 - fs, words = c.measureText('slowerfaster').width, long = c.measureText(more).width, w = Math.max(fs * 2, Math.min(fs * 6, all - words - long > fs * 3 ? all - words - long : all - words));
        text(c, 'slower', x, y, e.fg, 'left', .85); const X = x + c.measureText('slower').width + fs * .5;
        SPEEDS.forEach((col, i) => { c.fillStyle = col; c.fillRect(X + w * i / SPEEDS.length, y - fs * .28, w / SPEEDS.length + .6, fs * .56); });
        text(c, 'faster' + (all - words - long > fs * 3 ? more : ''), X + w + fs * .5, y, e.fg, 'left', .85);
      } else if (!own) {
        const ink = inks(e); let X = x; font(c, e, .85);
        for (const [i, s] of [[5, 'throttle'], [9, 'brake'], [1, 'neither']]) { c.fillStyle = ink[i]; round(c, X, y - fs * .3, fs * .6, fs * .6, 3); c.fill(); text(c, s, X + fs * .85, y, e.fg, 'left', .85); X += fs * 1.5 + c.measureText(s).width; }
      }
    }
  }
  // --- which view, and how clear
  const all = o.view !== 'follow' && S.shape ? cuts(r) : [[-Infinity, Infinity, -1]];
  const n = Math.max(0, all.findIndex(x => now < x[1]) < 0 ? all.length - 1 : all.findIndex(x => now < x[1])), part = all[n];
  let clear = 1;
  if (n || all.edge) clear = Math.min(clear, (now - part[0]) / FADE);
  if (n < all.length - 1 || (all.edge && r.t1 != null)) clear = Math.min(clear, (part[1] - now) / FADE);
  clear = Math.max(0, Math.min(1, clear));
  const d = distAt(r.pos, now), at = xzAt(w, now);
  const scene = part[3], slack = scene ? ROOM : 1;     // m the car is drawn beside what is in sight
  let v;
  if (scene) {
    const [x0, x1, y0, y1] = scene.box, m = 16, k = Math.min(e.w / (x1 - x0 + 2 * m), H / (y1 - y0 + 2 * m), 12), sx = (x0 + x1) / 2, sy = (y0 + y1) / 2, u = scene.u;      // m: half a road and some room, at each side
    v = { u, c: [sx * u[1] + sy * u[0], sy * u[1] - sx * u[0]], k, px: e.w / 2, py: top + H / 2, lo: scene.lo, hi: scene.hi };
  } else {
    const ahead = Math.max(40, set(o.ahead) || 150), k = H * .76 / ahead;
    let u, c0 = at;
    if (S.shape && d === d) {
      const a = groundAt(d - 10), z = groundAt(d + 30), g = groundAt(d); u = [z[0] - a[0], z[1] - a[1]];
      const off = Math.hypot(at[0] - g[0], at[1] - g[1]), s = Math.max(0, 1 - 12 / (off || 1));      // the road stands, the car moves across it; far beside the road the view goes with it
      c0 = off === off ? [between(g[0], at[0], s), between(g[1], at[1], s)] : g;
    } else { const a = xzAt(w, now - .3), z = xzAt(w, now + .7); u = [z[0] - a[0], z[1] - a[1]]; }
    const h = Math.hypot(u[0], u[1]); u = h > .5 ? [u[0] / h, u[1] / h] : b.up || [0, 1]; b.up = u;
    const behind = (H * .24 / k) + 10, at0 = d === d ? d : 0;
    v = { u, c: c0, k, px: e.w / 2, py: top + H * .76, lo: at0 - behind, hi: at0 + ahead + 25 };
  }
  const inside = c => { c.save(); c.beginPath(); c.rect(0, top, e.w, H); c.clip(); };
  const ink = inks(e), pedals = p => { const tp = tints(p); return i => ink[tp[i]]; };
  // the colour of each reading of a lap of this car, against the lap z it is compared with
  const paintOf = (p, z) => {
    if (own) return () => own;
    if (!fast) return pedals(p);
    if (!z || !z.ok || !z.pos) return () => DIM;
    const s = z === p ? p.speeds : speedsOf(p, z, f.live); if (!s) return () => DIM; return s.at ? i => s.at[i] <= now ? speedInk(s.v[i]) : DIM : i => speedInk(s.v[i]);      // a rival that was not there yet: not known
  };
  // Near the start line two laps are in sight. tail: the road before the line when this car is over it, head: the road after it when it is not
  const sight = spans(v, L, lowest(r)), tail = L && sight.find(([a, z]) => z >= L && a > d + 1), head = L && sight.find(([a, z]) => a <= 0 && z < d - 1);
  const also = (c, k, s) => { const p = s && k > 0 ? lapOf(c, k) : null; return p && p.ok && p.way && p.way.x ? [p, s[0], s[1]] : null; };
  // the other lines: [readings, from, to in metres]. A rival is on the race's own clock: it can be a lap number before or after this car
  const list = !q ? [] : !f.live ? spans(v, L, lowest(q)).map(s => [q, ...s])
    : [...spans(v, L, lowest(q)).filter(s => !(tail && s[1] >= L) && !(head && s[1] < d - 1)).map(s => [q, ...s]), also(f.car, f.lap - 1, tail), also(f.car, f.lap + 1, head)].filter(Boolean);
  const goes = p => f.live ? upto(p.way.t, now) : Infinity;
  const theirs = c => {                                // the other lap: thin and white over the own line when that shows the speed, else under it with its pedals
    for (const [p, a, z] of list) {
      const i = lower(p.way.rm, a), j = Math.min(goes(p), upto(p.way.rm, z));
      if (fast) { track(c, v, p, i, j, 3.4, () => PANEL); track(c, v, p, i, j, 1.8, () => other); } else { track(c, v, p, i, j, 5, () => other); track(c, v, p, i, j, 2.4, own ? () => PANEL : pedals(p)); }
    }
  };
  // --- the road and the other lap. A corner stands still: drawn once, but for a rival, whose line grows
  const still = scene ? [part[2], scene.lo, scene.hi, S.at, ...list.map(([p]) => p.k + '/' + p.ver + '/' + goes(p))].join('|') : null;
  if (!still || b.was !== still || b.key !== b.last) {
    const c = canvas(b, 'road', e); wipe(c, e); inside(c);
    ground(c, v, e);
    if (!fast) theirs(c);
    c.restore(); b.was = still; b.last = b.key;
  }
  // --- this car
  const c = canvas(b, 'top', e); wipe(c, e); inside(c);
  const mine = d === d ? sight.find(([a, z]) => a <= d + slack && d <= z + slack) : null;
  const wide = fast ? 9 : 5, past = played(e) ? null : also(car, lap - 1, tail);      // over the line: its line goes on from the lap before. A hot lap that is played begins at the line
  if (past && Math.abs(past[0].t1 - r.t0) < .05) { const p = past[0]; track(c, v, p, lower(p.way.rm, past[1]), upto(p.way.rm, L), wide, paintOf(p, q && f.live ? lapOf(f.car, f.lap - 1) : q)); }
  if (mine && at[0] === at[0]) track(c, v, r, lower(w.rm, mine[0]), upto(w.t, now), wide, paintOf(r, q), at);
  if (fast) theirs(c);
  let rival = null;
  if (q) {                                             // where the other one was after the same time in its lap; a rival: where it is
    const k = f.live ? lapAt(f.car, now) : null, p = !f.live || k === f.lap ? q : k == null ? null : lapOf(f.car, k);
    const t = f.live ? now : fair(r, q, false) ? q.t0 + now - r.t0 : NaN, z = p && p.ok && p.way && p.way.x && t === t && (p.t1 == null || t <= p.t1) ? distAt(p.pos, t) : NaN;
    if (z === z && spans(v, L, lowest(p)).some(([a, g]) => z >= a - slack && z <= g + slack)) carBox(c, v, join(p), t, 'rgba(20,23,29,.55)', other);
    rival = z === z ? put(v, ...xzAt(p.way, t)).map(Math.round) : null;
  }
  if (mine) carBox(c, v, w, now, e.acc, '#0b0d12');
  let gap = null; const tag = b.tag || (b.tag = [{}, {}]); tag[0].box = null;
  if (mine && at[0] === at[0]) {                       // beside the cars: how much faster or slower, and whose the other car is
    const p = put(v, at[0], at[1]);
    if (fast) {
      const m = r.ch.Speed && tipOf(r.ch.Speed, now, r.pos), g = m && (!f.live || timeAt(q, d) <= now) ? m.y - atPlace(q.ch.Speed, d, q) : b.on && !m && now - r.t0 < .2 && b.num != null ? b.num : NaN; b.num = g === g ? g : null;
      if (g === g) { gap = signed(g, 0); tagAt(c, e, p, 1, gap, ' km/h', speedInk(g), top, H, v.k, 1.15, tag[0]); }
    }
    if (rival && rival[0] > -20 && rival[0] < e.w + 20 && rival[1] > top - 20 && rival[1] < top + H + 20) tagAt(c, e, rival, -1, f.car !== car && f.tla || f.name, '', other, top, H, v.k, .8, tag[1], tag[0].box);
  }
  c.restore();
  b.seen = { corner: scene ? part[2] : -1, drawn: !!mine, rival, clear, by, gap, car: put(v, at[0], at[1]).map(Math.round), k: v.k };      // only for the tests
  for (const k of ['road', 'top']) { const s = clear >= 1 ? '' : clear.toFixed(2); if (b.cv[k].style.opacity !== s) b.cv[k].style.opacity = s; }
}
const DRAW = { graph, delta: graph, lines, number, bar: bars, wheel, tyres };

// -------------------------------------------------------------- the page
// What an element can show now: ok, or why not. Nothing is said about missing channels before the answer is there.
// [kind, words]: ok | load (it is on its way) | say (shown to all) | miss (a channel is missing: as opts.missing says) |
// none, noref (nothing to show; the words are only for the editor)
function state(e, now) {                               // now: the time the element shows (timeIn)
  if (!DRAW[e.type]) return ['none', 'Not known here: ' + e.type];
  const car = carOf(e); if (car == null) return ['none', 'No car on camera'];
  const lap = lapIn(e, now); if (lap == null) return ['none', 'This car is not in a lap now'];
  const r = lapOf(car, lap); if (r.gone) return ['none', 'No readings of this lap'];
  const names = channels(e);
  if (!names.length && e.type !== 'delta') return ['none', 'No channel chosen'];
  if (!r.ok || names.some(n => !r.ch[n] && !r.miss[n])) return ['load', 'Loading'];
  if (e.type === 'lines') return !r.pos || !r.way || !r.way.x ? ['miss', 'No readings of where this car was'] : now < r.t0 ? ['none', 'Not in a lap now'] : ['ok', ''];      // without the pedals the line is grey
  if (names.length && !names.some(n => r.ch[n])) return ['miss', why(r, names)];
  if (!r.pos) return ['miss', 'No readings of this car'];
  if (now < r.t0) return ['none', 'Not in a lap now'];
  if (e.opts.x !== 'time' && !r.length && (e.type === 'graph' || e.type === 'delta')) return ['none', 'The length of this track is not known yet'];
  if (e.opts.span > 0 && e.opts.x !== 'time') { const d = distAt(r.pos, now); if (d !== d) return ['none', 'It is not known where the car is now']; }
  if (e.type === 'delta') {
    const f = refOf(e, car, lap, now);
    if (!f && heats(e)) return ['noref', hotSays([], {})];      // also while it is read: 'load' would leave the difference to the lap chosen before
    if (!f) return ['noref', battles(e) ? 'Not in a battle now' : 'No lap to compare with yet'];
    if (f.self) return ['say', 'This is the ' + (f.name || 'reference').toLowerCase() + ' lap'];
    const q = lapOf(f.car, f.lap); if (q.gone) return ['noref', 'No readings of the lap to compare with'];
    if (!q.ok) return [heats(e) ? 'noref' : 'load', 'Loading'];
    if (!q.pos) return ['noref', 'No readings of the lap to compare with'];
    if (!fair(r, q, f.live)) return ['noref', (q.line ? 'This lap' : 'The lap to compare with') + ' did not begin at the line: no time difference'];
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
// Every picture of the screen: draws each element that can show something. A time that did not change = nothing to do
let done = '', waiting = false;                      // waiting: readings are on their way, or to be asked for again
function paint() {
  const t = now(), sig = t + '|' + dirty + '|' + (S && T ? 1 : 0);
  if (sig === done && !waiting) return;                            // paused and nothing changed: nothing to do
  done = sig; frameNo++; waiting = false;
  P = S ? playing(t) : null;
  if (!L) return;
  if (S && T) fights();
  const q = scale * (window.devicePixelRatio || 1);
  for (const [id, b] of Object.entries(els)) {
    const e = b.e; if (!e.on) continue;
    let st = ['none', ''];
    try {
      const at = S && T ? timeIn(e, t) : t, p = played(e);
      if (S && T) st = state(e, at);
      // the next lap is not here yet: the last picture stays for that moment. Another car on camera: only the empty panel
      // stays, so that it does not blink at every cut, and never the readings of the car before
      const load = st[0] === 'load' && b.shown; waiting = waiting || st[0] === 'load'; if (!load) b.since = performance.now();
      const wait = load && performance.now() - b.since < 2000, lap = p ? p.lap : lapNow[b.car] && lapNow[b.car][1];
      const blank = wait && (b.car !== carOf(e) || (lap != null && (lap < b.lap || lap > b.lap + 1)) || (!!p && !p.there && lap !== b.lap));      // blank also after a jump to another lap
      const full = st[0] === 'ok', says = st[0] === 'say' || (st[0] === 'miss' && e.opts.missing === 'say'), was = b.shown, words = full || wait ? '' : TOKEN || says ? st[1] : '';
      b.shown = full || says || wait;
      if (b.words !== words || b.blank !== blank) { b.words = words; b.blank = blank; b.say.textContent = words; b.pics.style.display = words || blank ? 'none' : ''; look(b, id); }
      if (full) { b.q = q; b.on = b.car === carOf(e) && Math.abs(at - b.t) < .5; b.t = at; b.car = carOf(e); b.lap = lapIn(e, at); DRAW[e.type](b, e, at, waits(e, t)); }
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
  for (const c of wants.keys()) {
    if (c === 'hot') continue;                          // one lap of another session: there is no next one
    const n = lapAt(c, t), r = n != null && laps.get(c + '|' + n);
    if (r && r.ok && r.t1 != null && t - r.t0 > (r.t1 - r.t0) / 2) lapOf(c, n + 1);
  }
  if (P && P.next && Object.values(L.elements).some(e => e.on && fills(e) && onCamera(e))) lapOf(P.next.car, P.next.lap);
  for (const e of Object.values(L.elements)) if (e.on && battles(e)) { const c = soonCar(e), n = c != null ? lapIn(e, t) : null; if (n != null) lapOf(c, n); }
}
(function loop() { paint(); requestAnimationFrame(loop); })();

// --------------------------------------------------------------- editor (as overlay.js; every message says "set": "telemetry")
const post = m => fetch('/edit?edit=' + TOKEN, { method: 'POST', body: JSON.stringify({ set: 'telemetry', ...m }) }).catch(() => {});
// the layout is kept in 1920 x 1080; you see and place it in pixels of the chosen size
const px = v => Math.round(v * (L.k || 1)), wholePx = v => px(v) / (L.k || 1);
function handles(lines) {                             // frame, name and handles of what is selected; lines: what it snapped to, [upright?, place]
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
function snap(vals, v, size) {                       // nearest line within 8 px, or null. size: which edges of the box, from v
  let best = null;
  for (const t of vals) for (const o of size) { const d = t - (v + o); if (Math.abs(d) <= 8 && (!best || Math.abs(d) < Math.abs(best.d))) best = { d, t }; }
  return best;
}
if (TOKEN) {
  // drag: {id, d = the handle ('' = move), sx, sy where it began, from and now: the boxes before and at this moment}. Studio is told
  // once, when the button is let go; until then the page shows drag.now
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
function fit() {                                      // the 1920 x 1080 stage as large as the page allows, in its middle
  scale = Math.min(innerWidth / 1920, innerHeight / 1080);
  const t = `translate(${(innerWidth - 1920 * scale) / 2}px,${(innerHeight - 1080 * scale) / 2}px) scale(${scale})`;
  stage.style.transform = guides.style.transform = t; dirty++;
}
let src, again;
const heard = [], on = (k, f) => heard.push([k, f]);
function connect() {                                  // tells Studio how big this page is, and if it is the one in OBS
  if (src) src.close();
  // inside show.html (OBS and the game) that page has the line for both. By itself: the editor in Studio, or a tab with this file
  src = window.parent && window.parent.lineOf ? window.parent.lineOf('telemetry') : new EventSource('/telemetry/events?' + (TOKEN ? 'edit=' + TOKEN + '&' : '') + 'w=' + innerWidth + '&h=' + innerHeight);
  for (const [k, f] of heard) src.addEventListener(k, ev => f(JSON.parse(ev.data)));
  // Studio closed: take it off the stream rather than leave old values up
  src.onerror = () => { T = null; dirty++; };
}
addEventListener('resize', () => { fit(); if (!TOKEN) { clearTimeout(again); again = setTimeout(connect, 500); } }); fit();
let races = 0;                                        // S.at: a number of our own for each `static`, see load()
on('static', d => {
  const same = S && S.race === d.race && S.track === d.track && S.length === d.length && JSON.stringify(S.cars) === JSON.stringify(d.cars);
  if (!same) laps.clear();                              // another race; the same one with new readings: each lap is asked for again and replaced when it is here
  if (!S || S.race !== d.race) for (const [id, b] of Object.entries(els)) { b.shown = false; b.car = null; b.key = ''; look(b, id); }      // nor does a picture of it stay up
  S = d; S.at = ++races; S.byId = {}; for (const c of d.cars || []) S.byId[c.id] = c;
  if (!same) P = null;
  findWants(); dirty++;                                 // another hot lap: another car is needed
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
  const car = T && T.focus, lap = d2 => JSON.stringify(d2 && d2.play && [d2.play.car, d2.play.lap, d2.play.there, d2.play.next]), was = lap(T);
  if (d) setClock(d);
  T = d; P = d && d.play || null;
  if (d && d.page) version('tick', d.page);            // Studio does not send this now: the version comes in the event `page`
  if (!d || d.focus !== car || lap(d) !== was) { findWants(); dirty++; }      // dirty: rF2 may stand still while Studio goes to the next lap
});
const pages = {};                                     // Studio has a newer page: load it. The version comes by itself or in the tick
const version = (from, d) => { if (pages[from] && pages[from] !== d) location.reload(); pages[from] = d; };
on('page', d => version('page', d));
connect();
