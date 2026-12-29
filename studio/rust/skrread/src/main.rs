//! skrread <replay.Vcr> <stream start> <out file>
//!
//! Reads a replay for SKR Studio's core/raceread.py. It only PICKS records;
//! what they mean stays in raceread.py (_small), so there is one place for it:
//!   events  every small record raceread.py uses, as it is in the file, plus
//!           a car record whenever its part-off bits or its DRS bit change, plus (before a
//!           contact) where every car was
//!   rows    each car's position, speed, gear, pedals and heading every 0.1 s
//! Out file: "SKRR1", f64 last time, u64 events bytes, events, u8 cars, then
//! per car: u8 slot, u32 rows, rows of 27 bytes (see ROW in raceread.py).
//! Progress on stdout: "P <share>", at the end "OK".
//!
//! skrread full <replay.Vcr> <stream start> <out file>
//!
//! Every car record of every car, for core/fulltrace.py (the layout is described there, its Python reader
//! writes the same bytes). Goes through a second file, <out file>.rows, so that no long race is held in memory.
use flate2::read::MultiGzDecoder;
use std::fs::File;
use std::io::{BufRead, BufReader, BufWriter, Read, Seek, SeekFrom, Write};
use std::sync::mpsc::sync_channel;

const STEP: f64 = 0.1; // raceread.TRACK_STEP

struct Counted<R> { inner: R, n: u64 }
impl<R: Read> Read for Counted<R> {
    fn read(&mut self, b: &mut [u8]) -> std::io::Result<usize> { let k = self.inner.read(b)?; self.n += k as u64; Ok(k) }
}

/// The replay unpacked. With "Compress Replay" 0 rF2 writes it plain, starting with "//".
enum Src<R: Read> { Packed(MultiGzDecoder<BufReader<Counted<R>>>), Plain(BufReader<Counted<R>>) }
impl<R: Read> Src<R> {
    fn new(r: R) -> std::io::Result<(Self, bool)> {
        let mut b = BufReader::with_capacity(1 << 20, Counted { inner: r, n: 0 });
        let packed = b.fill_buf()?.starts_with(&[0x1f, 0x8b]);
        Ok((if packed { Src::Packed(MultiGzDecoder::new(b)) } else { Src::Plain(b) }, !packed))
    }
    fn done(&self) -> u64 { match self { Src::Packed(g) => g.get_ref().get_ref().n, Src::Plain(b) => b.get_ref().n } }
}
impl<R: Read> Read for Src<R> {
    fn read(&mut self, b: &mut [u8]) -> std::io::Result<usize> { match self { Src::Packed(g) => g.read(b), Src::Plain(p) => p.read(b) } }
}

fn f32at(d: &[u8], o: usize) -> f32 { f32::from_le_bytes([d[o], d[o + 1], d[o + 2], d[o + 3]]) }

#[derive(Default)]
struct Out {
    ev: Vec<u8>,
    rows: Vec<Vec<u8>>,
    last: Vec<Option<f64>>,
    bits: Vec<u32>,
    pos: Vec<(u8, [u8; 8])>, // in the order the cars first appear
    total: f64,
}

impl Out {
    fn put(&mut self, t: f32, cid: u8, b2: u8, b3: u8, p: &[u8]) {
        self.ev.extend_from_slice(&t.to_le_bytes());
        self.ev.extend_from_slice(&[cid, b2, b3]);
        self.ev.extend_from_slice(&(p.len() as u16).to_le_bytes());
        self.ev.extend_from_slice(p);
    }

    fn car(&mut self, t: f32, cid: u8, b2: u8, b3: u8, p: &[u8]) {
        let c = cid as usize;
        let (x, z) = (f32at(p, 41), f32at(p, 49));
        if (x as f64).abs() < 1e5 && (z as f64).abs() < 1e5 {
            let mut xz = [0u8; 8];
            xz[..4].copy_from_slice(&p[41..45]);
            xz[4..].copy_from_slice(&p[49..53]);
            match self.pos.iter_mut().find(|q| q.0 == cid) { Some(q) => q.1 = xz, None => self.pos.push((cid, xz)) }
            let td = t as f64;
            if self.last[c].map_or(true, |l| td - l >= STEP) {
                self.last[c] = Some(td);
                let mut v = 0u64;
                for i in 0..5 { v |= (p[8 + i] as u64) << (8 * i); }
                let s = |v: u64, n: u32| -> f64 { let v = v as i64; (v - ((v >> (n - 1)) << n)) as f64 };
                let (a, b, d) = (s(v & 0x3fff, 14) / 32.0, s(v >> 14 & 0xfff, 12) / 20.0, s(v >> 26 & 0x3fff, 14) / 32.0);
                let kmh = 3.6 * (a * a + b * b + d * d).sqrt();
                let i = u32::from_le_bytes([p[0], p[1], p[2], p[3]]);
                let r = &mut self.rows[c];
                r.extend_from_slice(&t.to_le_bytes());
                r.extend_from_slice(&xz);
                r.extend_from_slice(&kmh.to_le_bytes());
                r.extend_from_slice(&[((b2 >> 1) as i8 - 8) as u8, (i >> 11 & 63) as u8, p[36] & 63]);
                r.extend_from_slice(&p[57..61]);
            }
        }
        let bits = (p[4] as u32 | (p[5] as u32) << 8 | (p[6] as u32) << 16) & 0x3FFFF | (p[38] as u32 >> 4 & 1) << 18;
        if bits != self.bits[c] {
            self.bits[c] = bits;
            self.put(t, cid, b2, b3, p);
        }
    }

    /// One tick at o: the offset after it, or None if it is cut short.
    fn tick(&mut self, d: &[u8], mut o: usize) -> Option<usize> {
        let t = f32at(d, o);
        let n = u16::from_le_bytes([d[o + 4], d[o + 5]]);
        o += 6;
        let start = o;
        for _ in 0..n {                       // whole tick there? (a half one must not be taken twice)
            if o + 5 > d.len() { return None; }
            o += 5 + (d[o + 1] as usize | ((d[o + 2] & 1) as usize) << 8);
            if o > d.len() { return None; }
        }
        o = start;
        for _ in 0..n {
            let (cid, b2, b3) = (d[o], d[o + 2] & 0x7f, (d[o + 3] & 0xf8) | 5);
            let ln = d[o + 1] as usize | ((b2 & 1) as usize) << 8;
            let p = &d[o + 5..o + 5 + ln];
            o += 5 + ln;
            let k = b2 >> 1;
            if b3 == 0x05 && ln == 65 && cid != 255 { self.car(t, cid, b2, b3, p); continue; }
            let contact = b3 == 0x25 && b2 == 0x0c && ln == 10 && cid != 255;
            let want = contact
                || (cid != 255 && ((b3 == 0x45 && b2 == 0x22 && ln == 33)
                    || (b3 == 0xa5 && k == 2 && (ln == 1 || ln == 6))
                    || (b3 == 0x45 && b2 == 0x20 && ln == 4)
                    || (b3 == 0x45 && b2 == 0x34)
                    || (b3 == 0x7d && b2 == 0x0c && (ln == 16 || ln == 19))))
                || (cid == 255 && ((b3 >> 5 == 3 && b2 == 0x10)
                    || (b3 == 0x2d && b2 == 0x14 && ln == 3)
                    || (b3 == 0x7d && k == 0x30 && ln >= 21)));
            if contact {
                let all: Vec<u8> = self.pos.iter().flat_map(|q| std::iter::once(q.0).chain(q.1)).collect();
                self.put(t, 0, 0, 0xff, &all); // not a replay record: b3 is never 0xff
            }
            if want { self.put(t, cid, b2, b3, p); }
        }
        self.total = t as f64;
        Some(o)
    }
}

/// Unpacks the replay and gives its ticks to `tick`: (bytes, offset) -> the offset after the tick, None if it is not all there yet.
fn pump(path: &str, start: usize, mut tick: impl FnMut(&[u8], usize) -> Result<Option<usize>, String>) -> Result<(), String> {
    let f = File::open(path).map_err(|e| e.to_string())?;
    let size = f.metadata().map_err(|e| e.to_string())?.len().max(1);
    let (mut gz, plain) = Src::new(f).map_err(|e| e.to_string())?;
    let (tx, rx) = sync_channel::<Result<(Vec<u8>, f64), String>>(4);
    std::thread::spawn(move || {               // unpacking on one core, reading the records on another
        loop {
            let mut b = vec![0u8; 8 << 20];
            let mut n = 0;
            while n < b.len() {
                match gz.read(&mut b[n..]) {
                    Ok(0) => break,
                    Ok(k) => n += k,
                    Err(e) => { let _ = tx.send(Err(e.to_string())); return; }
                }
            }
            b.truncate(n);
            if tx.send(Ok((b, gz.done() as f64 / size as f64))).is_err() || n == 0 { return; }
        }
    });
    let (mut buf, mut o, mut skip): (Vec<u8>, usize, usize) = (vec![], 0, start);
    for m in rx {
        let (b, share) = m?;
        if b.is_empty() { break; }
        let k = skip.min(b.len());
        skip -= k;
        buf.drain(..o);
        o = 0;
        buf.extend_from_slice(&b[k..]);
        while o + 6 <= buf.len() { match tick(&buf, o)? { Some(e) => o = e, None => break } }
        println!("P {:.3}", share);
    }
    if plain && o < buf.len() { return Err("cut short".to_string()); } // Python reads it then, and says so
    Ok(())
}

fn run(path: &str, start: usize, out: &str) -> Result<(), String> {
    let mut s = Out { rows: vec![vec![]; 256], last: vec![None; 256], bits: vec![0; 256], ..Default::default() };
    pump(path, start, |b, o| Ok(s.tick(b, o)))?;
    let mut w = BufWriter::with_capacity(4 << 20, File::create(out).map_err(|e| e.to_string())?);
    let mut put = |b: &[u8]| w.write_all(b).map_err(|e| e.to_string());
    put(b"SKRR1")?;
    put(&s.total.to_le_bytes())?;
    put(&(s.ev.len() as u64).to_le_bytes())?;
    put(&s.ev)?;
    let cars: Vec<usize> = s.pos.iter().map(|q| q.0 as usize).collect();
    put(&[cars.len() as u8])?;
    for c in cars {
        put(&[c as u8])?;
        put(&((s.rows[c].len() / 27) as u32).to_le_bytes())?;
        put(&s.rows[c])?;
    }
    w.flush().map_err(|e| e.to_string())
}

// ---------------------------------------------------------------- mode "full"

const ROW: usize = 35;                                            // bytes of one record in the .rows file
const COLS: [usize; 11] = [8, 4, 4, 4, 4, 4, 2, 2, 1, 1, 1];      // t, x, y, z, speed, yaw, steering, engine, gear, throttle, brake
const CHUNK: usize = 4096;                                        // records of one car written at a time

#[derive(Default, Clone)]
struct FullCar { buf: Vec<u8>, chunks: Vec<(u64, usize)>, n: u64, first: f64, last: f64, unplaced: u64, back: u64 }

struct Full { cars: Vec<FullCar>, spool: File, at: u64, total: f64 }

impl Full {
    fn flush(&mut self, c: usize) -> std::io::Result<()> {
        let q = &mut self.cars[c];
        if q.buf.is_empty() { return Ok(()); }
        self.spool.write_all(&q.buf)?;
        q.chunks.push((self.at, q.buf.len() / ROW));
        self.at += q.buf.len() as u64;
        q.buf.clear();
        Ok(())
    }

    fn car(&mut self, t: f32, c: usize, b2: u8, b4: u8, p: &[u8]) -> std::io::Result<()> {
        let q = &mut self.cars[c];
        if !((f32at(p, 41) as f64).abs() < 1e5 && (f32at(p, 49) as f64).abs() < 1e5) { q.unplaced += 1; return Ok(()); }
        let t = t as f64 + (b4 / 10) as f64 * 0.0025 + (b4 % 10) as f64 * 0.0002;      // vcrdecode.read_stream
        if q.n == 0 { q.first = t; } else if t <= q.last { q.back += 1; }
        q.last = t;
        q.n += 1;
        let mut v = 0u64;
        for i in 0..5 { v |= (p[8 + i] as u64) << (8 * i); }
        let s = |v: u64, n: u32| -> f64 { let v = v as i64; (v - ((v >> (n - 1)) << n)) as f64 };
        let (a, b, d) = (s(v & 0x3fff, 14) / 32.0, s(v >> 14 & 0xfff, 12) / 20.0, s(v >> 26 & 0x3fff, 14) / 32.0);
        let kmh = (3.6 * (a * a + b * b + d * d).sqrt()) as f32;
        let i = u32::from_le_bytes([p[0], p[1], p[2], p[3]]);
        let r = &mut q.buf;
        r.extend_from_slice(&t.to_le_bytes());
        r.extend_from_slice(&p[41..53]);
        r.extend_from_slice(&kmh.to_le_bytes());
        r.extend_from_slice(&p[57..61]);
        r.extend_from_slice(&((i & 0x7ff) as u16).to_le_bytes());
        r.extend_from_slice(&((i >> 18) as u16).to_le_bytes());
        r.extend_from_slice(&[((b2 >> 1) as i8 - 8) as u8, (i >> 11 & 63) as u8, p[36] & 63]);
        if r.len() == CHUNK * ROW { self.flush(c)?; }
        Ok(())
    }

    fn tick(&mut self, d: &[u8], mut o: usize) -> std::io::Result<Option<usize>> {
        let t = f32at(d, o);
        let n = u16::from_le_bytes([d[o + 4], d[o + 5]]);
        o += 6;
        let start = o;
        for _ in 0..n {
            if o + 5 > d.len() { return Ok(None); }
            o += 5 + (d[o + 1] as usize | ((d[o + 2] & 1) as usize) << 8);
            if o > d.len() { return Ok(None); }
        }
        o = start;
        for _ in 0..n {
            let ln = d[o + 1] as usize | ((d[o + 2] & 1) as usize) << 8;
            if ln == 65 && d[o + 3] & 0xf8 == 0 && d[o] != 255 { self.car(t, d[o] as usize, d[o + 2] & 0x7f, d[o + 4], &d[o + 5..o + 70])?; }
            o += 5 + ln;
        }
        self.total = t as f64;
        Ok(Some(o))
    }

    /// The .rows file turned into columns, one car after the other.
    fn finish(&mut self, out: &str) -> std::io::Result<()> {
        for c in 0..256 { self.flush(c)?; }
        let ids: Vec<usize> = (0..256).filter(|&c| self.cars[c].n > 0).collect();
        let up = |v: u64| (v + 7) & !7;                           // every column begins at a multiple of 8
        let mut end = 32 + 56 * ids.len() as u64;
        let mut head = vec![];
        let mut cols = vec![];
        for &c in &ids {
            let q = &self.cars[c];
            head.extend_from_slice(&(c as u64).to_le_bytes());
            for v in [q.n, end] { head.extend_from_slice(&v.to_le_bytes()); }
            for v in [q.first, q.last] { head.extend_from_slice(&v.to_le_bytes()); }
            for v in [q.unplaced, q.back] { head.extend_from_slice(&v.to_le_bytes()); }
            let mut at = [0u64; 11];
            for k in 0..11 { at[k] = end; end = up(end + q.n * COLS[k] as u64); }
            cols.push(at);
        }
        let mut f = File::create(out)?;
        f.set_len(end)?;
        f.write_all(b"SKRFULL1")?;
        f.write_all(&self.total.to_le_bytes())?;
        f.write_all(&(ids.len() as u64).to_le_bytes())?;
        f.write_all(&end.to_le_bytes())?;
        f.write_all(&head)?;
        let mut b = vec![0u8; CHUNK * ROW];
        let mut col = Vec::with_capacity(CHUNK * 8);
        for (&c, at) in ids.iter().zip(&mut cols) {
            for &(from, n) in &self.cars[c].chunks {
                self.spool.seek(SeekFrom::Start(from))?;
                self.spool.read_exact(&mut b[..n * ROW])?;
                let mut o = 0;
                for k in 0..11 {
                    col.clear();
                    for r in b[..n * ROW].chunks_exact(ROW) { col.extend_from_slice(&r[o..o + COLS[k]]); }
                    f.seek(SeekFrom::Start(at[k]))?;
                    f.write_all(&col)?;
                    at[k] += col.len() as u64;
                    o += COLS[k];
                }
            }
        }
        f.flush()
    }
}

fn full(path: &str, start: usize, out: &str) -> Result<(), String> {
    let rows = format!("{}.rows", out);
    let r = (|| {
        let spool = File::options().read(true).write(true).create(true).truncate(true).open(&rows).map_err(|e| e.to_string())?;
        let mut s = Full { cars: vec![FullCar::default(); 256], spool, at: 0, total: 0.0 };
        pump(path, start, |b, o| s.tick(b, o).map_err(|e| e.to_string()))?;
        s.finish(out).map_err(|e| e.to_string())
    })();
    let _ = std::fs::remove_file(&rows);
    r
}

fn main() {
    let a: Vec<String> = std::env::args().collect();
    let r = if a.len() == 5 && a[1] == "full" { a[3].parse().map_err(|_| "bad start".to_string()).and_then(|s| full(&a[2], s, &a[4])) }
            else if a.len() == 4 { a[2].parse().map_err(|_| "bad start".to_string()).and_then(|s| run(&a[1], s, &a[3])) }
            else { Err("skrread <replay.Vcr> <stream start> <out file>".to_string()) };
    match r { Ok(()) => println!("OK"), Err(e) => { eprintln!("{}", e); std::process::exit(1); } }
}
