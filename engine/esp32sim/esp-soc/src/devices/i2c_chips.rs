//! More I2C parts, each the way its usual Arduino library talks to it:
//!   bh1750   light (lux), commands then 2 bytes
//!   sht31    temperature/humidity, 16-bit commands then 6 bytes with CRC-8
//!   aht20    temperature/humidity, 0xAC trigger, 7 bytes with CRC-8
//!   ds3231   real-time clock (BCD registers), running on emulated time, plus its temperature
//!   ina219   bus voltage, current and power (16-bit big-endian registers)
//!   ads1115  4-channel 16-bit ADC (config register starts a conversion)
//!   at24c32  4 KB EEPROM (2-byte addresses, 32-byte pages)
//!   mcp4725  12-bit DAC (fast and register writes)
//!   pcf8574  8-bit quasi-bidirectional I/O expander
//! A chip lives behind a mutex so the board's state and controls see what the firmware wrote.
use crate::json::Json;
use esp_periph::i2c::I2cDevice;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, Mutex};

/// emulated time for chips that keep time
#[derive(Clone)]
pub struct Clock { pub cycles: Arc<AtomicU64>, pub hz: f64 }
impl Clock { pub fn seconds(&self) -> f64 { self.cycles.load(Ordering::Relaxed) as f64 / self.hz } }

pub trait Chip: Send {
    fn start(&mut self, read: bool) -> bool { let _ = read; true }
    fn write(&mut self, b: u8) -> bool;
    fn read(&mut self) -> u8;
    fn stop(&mut self) {}
    /// the inside of a JSON object for the host
    fn state(&self) -> String;
    fn input(&mut self, msg: &Json);
}

pub type Shared = Arc<Mutex<Box<dyn Chip>>>;

/// the I2C front end of a shared chip (one per controller it may sit on)
pub struct ChipI2c { pub chip: Shared, pub pins: Option<(u8, u8)> }
impl I2cDevice for ChipI2c {
    fn pins(&self) -> Option<(u8, u8)> { self.pins }
    fn start(&mut self, read: bool) -> bool { self.chip.lock().unwrap().start(read) }
    fn write(&mut self, b: u8) -> bool { self.chip.lock().unwrap().write(b) }
    fn read(&mut self) -> u8 { self.chip.lock().unwrap().read() }
    fn stop(&mut self) { self.chip.lock().unwrap().stop() }
}

fn f(msg: &Json, k: &str) -> Option<f64> { msg.get(k).and_then(Json::as_f64) }

/// Sensirion CRC-8 (poly 0x31, init 0xFF), also used by the AHT20
pub fn crc8(data: &[u8]) -> u8 {
    let mut c = 0xFFu8;
    for &b in data { c ^= b; for _ in 0..8 { c = if c & 0x80 != 0 { (c << 1) ^ 0x31 } else { c << 1 }; } }
    c
}

/// bytes queued for the next read
#[derive(Default)]
struct Out { buf: Vec<u8>, pos: usize }
impl Out {
    fn set(&mut self, b: Vec<u8>) { self.buf = b; self.pos = 0; }
    fn next(&mut self) -> u8 { let v = self.buf.get(self.pos).copied().unwrap_or(0xFF); self.pos += 1; v }
}

// ---------------------------------------------------------------- BH1750
pub struct Bh1750 { pub lux: f64, pub reads: u64, out: Out, mtreg: u8, half: bool }
impl Bh1750 { pub fn new(lux: f64) -> Self { Self { lux, reads: 0, out: Out::default(), mtreg: 69, half: false } } }
impl Chip for Bh1750 {
    fn start(&mut self, read: bool) -> bool {
        if read {
            // high resolution: count = lux * 1.2 * (MTreg / 69); mode 2 counts half-lux steps
            let mut v = self.lux * 1.2 * self.mtreg as f64 / 69.0;
            if self.half { v *= 2.0; }
            let v = v.round().clamp(0.0, 65535.0) as u16;
            self.out.set(v.to_be_bytes().to_vec());
            self.reads += 1;
        }
        true
    }
    fn write(&mut self, b: u8) -> bool {
        match b {
            0x11 | 0x21 => self.half = true,
            0x10 | 0x20 | 0x13 | 0x23 => self.half = false,
            0x40..=0x47 => self.mtreg = (self.mtreg & 0x1F) | ((b & 7) << 5),
            0x60..=0x7F => self.mtreg = (self.mtreg & 0xE0) | (b & 0x1F),
            _ => {}
        }
        true
    }
    fn read(&mut self) -> u8 { self.out.next() }
    fn state(&self) -> String { format!("\"lux\":{:.1},\"reads\":{}", self.lux, self.reads) }
    fn input(&mut self, m: &Json) { if let Some(v) = f(m, "lux") { self.lux = v.clamp(0.0, 65535.0); } }
}

// ---------------------------------------------------------------- SHT31
pub struct Sht31 { pub temperature: f64, pub humidity: f64, pub reads: u64, cmd: Vec<u8>, out: Out, heater: bool }
impl Sht31 { pub fn new(t: f64, h: f64) -> Self { Self { temperature: t, humidity: h, reads: 0, cmd: Vec::new(), out: Out::default(), heater: false } } }
impl Chip for Sht31 {
    fn start(&mut self, read: bool) -> bool { if !read { self.cmd.clear(); } true }
    fn write(&mut self, b: u8) -> bool {
        self.cmd.push(b);
        if self.cmd.len() == 2 {
            let c = u16::from_be_bytes([self.cmd[0], self.cmd[1]]);
            match c {
                0x2400 | 0x240B | 0x2416 | 0x2C06 | 0x2C0D | 0x2C10 | 0xE000 => {
                    let t = (((self.temperature + 45.0) / 175.0) * 65535.0).round().clamp(0.0, 65535.0) as u16;
                    let h = ((self.humidity / 100.0) * 65535.0).round().clamp(0.0, 65535.0) as u16;
                    let (tb, hb) = (t.to_be_bytes(), h.to_be_bytes());
                    self.out.set(vec![tb[0], tb[1], crc8(&tb), hb[0], hb[1], crc8(&hb)]);
                    self.reads += 1;
                }
                0xF32D => { let s = (if self.heater { 0x2000u16 } else { 0 }).to_be_bytes(); self.out.set(vec![s[0], s[1], crc8(&s)]); }
                0x306D => self.heater = true,
                0x3066 => self.heater = false,
                _ => {}
            }
        }
        true
    }
    fn read(&mut self) -> u8 { self.out.next() }
    fn state(&self) -> String { format!("\"temperature\":{:.2},\"humidity\":{:.1},\"reads\":{}", self.temperature, self.humidity, self.reads) }
    fn input(&mut self, m: &Json) {
        if let Some(v) = f(m, "temperature") { self.temperature = v.clamp(-40.0, 125.0); }
        if let Some(v) = f(m, "humidity") { self.humidity = v.clamp(0.0, 100.0); }
    }
}

// ---------------------------------------------------------------- MAX30102 / MAX30105 (pulse oximeter)
/// A finger on the sensor gives a large reflected-light level with a pulse on it at `bpm`; the red/IR ratio of the
/// pulse follows `spo2` (R = (110 - SpO2) / 25, the usual linear fit). The FIFO fills at the configured sample rate
/// in emulated time and holds 32 samples, as on the chip.
pub struct Max30102 {
    clock: Clock, regs: [u8; 256], ptr: u8, first: bool,
    pub finger: bool, pub bpm: f64, pub spo2: f64, pub temperature: f64,
    last_t: f64, frac: f64, seq: u64, unread: u32, rd: u8, byte: usize, cur: [u32; 3], pub samples: u64,
}
impl Max30102 {
    pub fn new(clock: Clock, finger: bool, bpm: f64, spo2: f64, t: f64) -> Self {
        let now = clock.seconds();
        let mut m = Self { clock, regs: [0; 256], ptr: 0, first: true, finger, bpm, spo2, temperature: t,
                           last_t: now, frac: 0.0, seq: 0, unread: 0, rd: 0, byte: 0, cur: [0; 3], samples: 0 };
        m.reset();
        m
    }
    fn reset(&mut self) { self.regs = [0; 256]; self.regs[0xFF] = 0x15; self.regs[0xFE] = 0x03; self.regs[0x00] = 0x01; self.unread = 0; self.rd = 0; }
    fn leds(&self) -> usize { match self.regs[0x09] & 7 { 2 => 1, 3 => 2, 7 => 3, _ => 0 } }
    fn rate(&self) -> f64 {
        const SR: [f64; 8] = [50.0, 100.0, 200.0, 400.0, 800.0, 1000.0, 1600.0, 3200.0];
        SR[((self.regs[0x0A] >> 2) & 7) as usize] / (1u32 << ((self.regs[0x08] >> 5) & 7).min(5)) as f64
    }
    /// the samples taken since the last look
    fn sync(&mut self) {
        let now = self.clock.seconds();
        let dt = (now - self.last_t).max(0.0);
        self.last_t = now;
        if self.leds() == 0 || self.regs[0x09] & 0x80 != 0 { return; }
        self.frac += dt * self.rate();
        let n = self.frac.floor();
        self.frac -= n;
        let n = n as u64;
        self.seq += n;
        self.samples += n;
        self.unread = (self.unread as u64 + n).min(31) as u32;
        if n > 0 { self.regs[0x00] |= 0x40; }                    // PPG_RDY
    }
    fn wr(&self) -> u8 { ((self.rd as u32 + self.unread) % 32) as u8 }
    /// one sample (red, IR, green) at sample number `seq`
    fn sample(&self, seq: u64) -> [u32; 3] {
        if !self.finger { return [600, 700, 500]; }
        let t = seq as f64 / self.rate();
        let p = (t * self.bpm / 60.0).fract();
        // a pulse: a fast systolic peak and a smaller notch, as light absorbed by the blood (the level dips)
        let wave = (-((p - 0.15) / 0.07).powi(2)).exp() + 0.35 * (-((p - 0.45) / 0.1).powi(2)).exp();
        let r = ((110.0 - self.spo2) / 25.0).max(0.1);
        let (dc_ir, dc_red) = (90000.0, 60000.0);
        let ac_ir = dc_ir * 0.012;
        let ac_red = dc_red * 0.012 * r;
        [(dc_red - ac_red * wave) as u32 & 0x3FFFF, (dc_ir - ac_ir * wave) as u32 & 0x3FFFF, 20000]
    }
}
impl Chip for Max30102 {
    fn start(&mut self, read: bool) -> bool { if !read { self.first = true; } else { self.byte = 0; } true }
    fn write(&mut self, b: u8) -> bool {
        if self.first { self.ptr = b; self.first = false; self.byte = 0; return true; }
        self.sync();
        match self.ptr {
            0x09 if b & 0x40 != 0 => { self.reset(); }
            0x04 => { self.unread = 0; }
            0x06 => { let wr = self.wr(); self.rd = b & 31; self.unread = ((wr as i32 - self.rd as i32).rem_euclid(32)) as u32; }
            0x21 => {
                if b & 1 != 0 {
                    let t = self.temperature;
                    self.regs[0x1F] = t.floor() as i8 as u8;
                    self.regs[0x20] = ((t - t.floor()) * 16.0) as u8 & 0x0F;
                    self.regs[0x01] |= 0x02;
                }
            }
            r => { self.regs[r as usize] = b; }
        }
        if self.ptr != 0x07 { self.ptr = self.ptr.wrapping_add(1); }
        true
    }
    fn read(&mut self) -> u8 {
        self.sync();
        let r = self.ptr;
        let v = match r {
            0x00 => { let v = self.regs[0]; self.regs[0] &= !0x41; v }
            0x01 => { let v = self.regs[1]; self.regs[1] = 0; v }
            0x04 => self.wr(),
            0x05 => 0,
            0x06 => self.rd,
            0x07 => {
                // the FIFO: 3 bytes per LED per sample, the oldest sample first
                let leds = self.leds().max(1);
                if self.byte == 0 { self.cur = self.sample(self.seq.saturating_sub(self.unread as u64)); }
                let ch = self.cur[(self.byte / 3).min(2)];
                let v = (ch >> (8 * (2 - self.byte % 3))) as u8;
                self.byte += 1;
                if self.byte == leds * 3 { self.byte = 0; if self.unread > 0 { self.unread -= 1; self.rd = (self.rd + 1) % 32; } }
                v
            }
            0x20 => { self.regs[0x01] &= !0x02; self.regs[0x20] }
            _ => self.regs[r as usize],
        };
        if r != 0x07 { self.ptr = self.ptr.wrapping_add(1); }
        v
    }
    fn state(&self) -> String {
        format!("\"finger\":{},\"bpm\":{:.0},\"spo2\":{:.1},\"temperature\":{:.2},\"mode\":{},\"rate\":{:.0},\"samples\":{}",
                self.finger, self.bpm, self.spo2, self.temperature, self.regs[0x09] & 7, self.rate(), self.samples)
    }
    fn input(&mut self, m: &Json) {
        if let Some(v) = m.get("finger") { self.finger = v.as_bool().unwrap_or_else(|| v.as_f64().unwrap_or(0.0) >= 0.5); }
        if let Some(v) = f(m, "bpm") { self.bpm = v.clamp(30.0, 220.0); }
        if let Some(v) = f(m, "spo2") { self.spo2 = v.clamp(70.0, 100.0); }
        if let Some(v) = f(m, "temperature") { self.temperature = v.clamp(-10.0, 60.0); }
    }
}

// ---------------------------------------------------------------- SCD40 (CO2, temperature, humidity)
pub struct Scd40 { pub co2: f64, pub temperature: f64, pub humidity: f64, pub reads: u64, running: bool, cmd: Vec<u8>, out: Out }
impl Scd40 { pub fn new(co2: f64, t: f64, h: f64) -> Self { Self { co2, temperature: t, humidity: h, reads: 0, running: false, cmd: Vec::new(), out: Out::default() } } }
fn words(ws: &[u16]) -> Vec<u8> { let mut v = Vec::new(); for w in ws { let b = w.to_be_bytes(); v.extend_from_slice(&b); v.push(crc8(&b)); } v }
impl Chip for Scd40 {
    fn start(&mut self, read: bool) -> bool { if !read { self.cmd.clear(); } true }
    fn write(&mut self, b: u8) -> bool {
        self.cmd.push(b);
        if self.cmd.len() == 2 {
            match u16::from_be_bytes([self.cmd[0], self.cmd[1]]) {
                0x21b1 | 0x21ac => self.running = true,                      // periodic (or low-power periodic)
                0x3f86 => self.running = false,
                0xe4b8 => self.out.set(words(&[if self.running { 0x8006 } else { 0x8000 }])),
                0xec05 => {
                    let t = (((self.temperature + 45.0) / 175.0) * 65535.0).round().clamp(0.0, 65535.0) as u16;
                    let h = ((self.humidity / 100.0) * 65535.0).round().clamp(0.0, 65535.0) as u16;
                    self.out.set(words(&[self.co2.round().clamp(0.0, 40000.0) as u16, t, h]));
                    self.reads += 1;
                }
                0x3682 => self.out.set(words(&[0x1a2b, 0x3c4d, 0x5e6f])),     // the serial number
                0x2318 => self.out.set(words(&[0x0000])),                     // temperature offset
                _ => {}
            }
        }
        true
    }
    fn read(&mut self) -> u8 { self.out.next() }
    fn state(&self) -> String { format!("\"co2\":{:.0},\"temperature\":{:.2},\"humidity\":{:.1},\"running\":{},\"reads\":{}", self.co2, self.temperature, self.humidity, self.running, self.reads) }
    fn input(&mut self, m: &Json) {
        if let Some(v) = f(m, "co2") { self.co2 = v.clamp(400.0, 5000.0); }
        if let Some(v) = f(m, "temperature") { self.temperature = v.clamp(-10.0, 60.0); }
        if let Some(v) = f(m, "humidity") { self.humidity = v.clamp(0.0, 100.0); }
    }
}

// ---------------------------------------------------------------- AHT20
pub struct Aht20 { pub temperature: f64, pub humidity: f64, pub reads: u64, cmd: Vec<u8>, out: Out }
impl Aht20 { pub fn new(t: f64, h: f64) -> Self { Self { temperature: t, humidity: h, reads: 0, cmd: Vec::new(), out: Out::default() } } }
impl Chip for Aht20 {
    fn start(&mut self, read: bool) -> bool {
        if !read { self.cmd.clear(); }
        else if self.out.buf.is_empty() || self.out.pos >= self.out.buf.len() { self.out.set(vec![0x18]); }    // status: calibrated, idle
        else { self.out.pos = 0; }                     // each read starts with the status byte
        true
    }
    fn write(&mut self, b: u8) -> bool {
        self.cmd.push(b);
        if self.cmd[0] == 0xAC && self.cmd.len() == 3 {
            let h = ((self.humidity / 100.0) * 1048576.0).round().clamp(0.0, 1048575.0) as u32;
            let t = (((self.temperature + 50.0) / 200.0) * 1048576.0).round().clamp(0.0, 1048575.0) as u32;
            let mut d = vec![0x18, (h >> 12) as u8, (h >> 4) as u8, (((h & 0xF) << 4) | (t >> 16)) as u8, (t >> 8) as u8, t as u8];
            d.push(crc8(&d));
            self.out.set(d);
            self.reads += 1;
        } else if self.cmd.len() == 1 && (self.cmd[0] == 0x71) { self.out.set(vec![0x18]); }
        true
    }
    fn read(&mut self) -> u8 { self.out.next() }
    fn state(&self) -> String { format!("\"temperature\":{:.2},\"humidity\":{:.1},\"reads\":{}", self.temperature, self.humidity, self.reads) }
    fn input(&mut self, m: &Json) {
        if let Some(v) = f(m, "temperature") { self.temperature = v.clamp(-40.0, 85.0); }
        if let Some(v) = f(m, "humidity") { self.humidity = v.clamp(0.0, 100.0); }
    }
}

// ---------------------------------------------------------------- DS3231
pub struct Ds3231 { clock: Clock, /// Unix time at emulated second 0
                    epoch: f64, regs: [u8; 19], ptr: u8, first: bool, pending: Vec<(u8, u8)>, pub temperature: f64 }
fn bcd(v: u32) -> u8 { (((v / 10) << 4) | (v % 10)) as u8 }
fn unbcd(v: u8) -> u32 { ((v >> 4) as u32) * 10 + (v & 15) as u32 }
fn civil(days: i64) -> (i64, u32, u32) {
    let z = days + 719_468; let era = z.div_euclid(146_097); let doe = z - era * 146_097;
    let yoe = (doe - doe / 1460 + doe / 36_524 - doe / 146_096) / 365; let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153; let d = (doy - (153 * mp + 2) / 5 + 1) as u32; let m = if mp < 10 { mp + 3 } else { mp - 9 } as u32;
    (yoe + era * 400 + if m <= 2 { 1 } else { 0 }, m, d)
}
fn days_from_civil(y: i64, m: u32, d: u32) -> i64 {
    let y = if m <= 2 { y - 1 } else { y }; let era = y.div_euclid(400); let yoe = y - era * 400;
    let mp = (m as i64 + 9) % 12; let doy = (153 * mp + 2) / 5 + d as i64 - 1; let doe = yoe * 365 + yoe / 4 - yoe / 100 + doy;
    era * 146_097 + doe - 719_468
}
impl Ds3231 {
    pub fn new(clock: Clock, epoch: Option<f64>, temperature: f64) -> Self {
        let epoch = epoch.unwrap_or_else(|| std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map(|d| d.as_secs_f64()).unwrap_or(0.0));
        let mut regs = [0u8; 19]; regs[0x0E] = 0x1C; regs[0x0F] = 0x00;
        Self { clock, epoch, regs, ptr: 0, first: true, pending: Vec::new(), temperature }
    }
    fn now(&self) -> i64 { (self.epoch + self.clock.seconds()).floor() as i64 }
    fn time_regs(&self) -> [u8; 7] {
        let t = self.now();
        let (y, mo, d) = civil(t.div_euclid(86_400));
        let s = t.rem_euclid(86_400);
        let wd = ((t.div_euclid(86_400) + 4).rem_euclid(7) + 1) as u32;          // 1 = Sunday
        [bcd((s % 60) as u32), bcd((s / 60 % 60) as u32), bcd((s / 3600) as u32), bcd(wd), bcd(d), bcd(mo) | if y >= 2100 { 0x80 } else { 0 }, bcd((y % 100) as u32)]
    }
    fn apply_time_write(&mut self) {
        // the firmware wrote seconds..year: the clock now reads that
        let mut r = self.time_regs();
        for &(reg, v) in &self.pending { if (reg as usize) < 7 { r[reg as usize] = v; } }
        self.pending.clear();
        let (s, mi, h) = (unbcd(r[0] & 0x7F), unbcd(r[1] & 0x7F), if r[2] & 0x40 != 0 { unbcd(r[2] & 0x1F) % 12 + if r[2] & 0x20 != 0 { 12 } else { 0 } } else { unbcd(r[2] & 0x3F) });
        let (d, mo, y) = (unbcd(r[4] & 0x3F), unbcd(r[5] & 0x1F), 2000 + unbcd(r[6]) as i64 + if r[5] & 0x80 != 0 { 100 } else { 0 });
        let t = days_from_civil(y, mo.max(1), d.max(1)) * 86_400 + (h * 3600 + mi * 60 + s) as i64;
        self.epoch = t as f64 - self.clock.seconds().floor();
    }
}
impl Chip for Ds3231 {
    fn start(&mut self, read: bool) -> bool { if !read { self.first = true; } true }
    fn write(&mut self, b: u8) -> bool {
        if self.first { self.ptr = b; self.first = false; return true; }
        if self.ptr < 7 { self.pending.push((self.ptr, b)); }
        else if (self.ptr as usize) < self.regs.len() { self.regs[self.ptr as usize] = b; }
        self.ptr = (self.ptr + 1) % 19;
        true
    }
    fn read(&mut self) -> u8 {
        let v = match self.ptr {
            0..=6 => self.time_regs()[self.ptr as usize],
            0x11 => self.temperature.floor() as i8 as u8,
            0x12 => (((self.temperature - self.temperature.floor()) * 4.0) as u8) << 6,
            p => self.regs[p as usize],
        };
        self.ptr = (self.ptr + 1) % 19;
        v
    }
    fn stop(&mut self) { if !self.pending.is_empty() { self.apply_time_write(); } }
    fn state(&self) -> String {
        let r = self.time_regs();
        format!("\"time\":\"20{:02x}-{:02x}-{:02x} {:02x}:{:02x}:{:02x}\",\"temperature\":{:.2}", r[6], r[5] & 0x1F, r[4], r[2], r[1], r[0], self.temperature)
    }
    fn input(&mut self, m: &Json) {
        if let Some(v) = f(m, "temperature") { self.temperature = v.clamp(-40.0, 85.0); }
        if let Some(v) = f(m, "utc") { self.epoch = v - self.clock.seconds(); }
    }
}

// ---------------------------------------------------------------- INA219
pub struct Ina219 { pub volts: f64, pub amps_ma: f64, shunt_ohm: f64, regs: [u16; 6], ptr: u8, first: bool, wbuf: Vec<u8>, pub reads: u64 }
impl Ina219 {
    pub fn new(volts: f64, ma: f64, shunt: f64) -> Self { Self { volts, amps_ma: ma, shunt_ohm: shunt.max(0.001), regs: [0x399F, 0, 0, 0, 0, 0], ptr: 0, first: true, wbuf: Vec::new(), reads: 0 } }
    fn reg(&self, r: u8) -> u16 {
        let shunt_raw = ((self.amps_ma / 1000.0) * self.shunt_ohm / 10e-6).round().clamp(-32768.0, 32767.0) as i16;
        match r {
            0 => self.regs[0],
            1 => shunt_raw as u16,
            2 => ((((self.volts / 0.004).round().clamp(0.0, 8191.0)) as u16) << 3) | 0x0002,   // CNVR set
            4 => ((shunt_raw as i32 * self.regs[5] as i32) / 4096) as i16 as u16,
            3 => {
                let cur = (shunt_raw as i32 * self.regs[5] as i32) / 4096;
                let bus = (self.volts / 0.004).round() as i32;
                ((cur * bus) / 5000).clamp(0, 65535) as u16
            }
            5 => self.regs[5],
            _ => 0,
        }
    }
}
impl Chip for Ina219 {
    fn start(&mut self, read: bool) -> bool { if !read { self.first = true; self.wbuf.clear(); } else { self.wbuf.clear(); self.reads += 1; } true }
    fn write(&mut self, b: u8) -> bool {
        if self.first { self.ptr = b; self.first = false; return true; }
        self.wbuf.push(b);
        if self.wbuf.len() == 2 {
            let v = u16::from_be_bytes([self.wbuf[0], self.wbuf[1]]);
            if self.ptr == 0 { self.regs[0] = if v & 0x8000 != 0 { 0x399F } else { v }; }
            if self.ptr == 5 { self.regs[5] = v & 0xFFFE; }
            self.wbuf.clear();
        }
        true
    }
    fn read(&mut self) -> u8 {
        let v = self.reg(self.ptr).to_be_bytes();
        let b = v[self.wbuf.len().min(1)];
        self.wbuf.push(b);
        b
    }
    fn state(&self) -> String { format!("\"volts\":{:.3},\"current_ma\":{:.1},\"power_mw\":{:.1},\"reads\":{}", self.volts, self.amps_ma, self.volts * self.amps_ma, self.reads) }
    fn input(&mut self, m: &Json) {
        if let Some(v) = f(m, "volts") { self.volts = v.clamp(0.0, 32.0); }
        if let Some(v) = f(m, "current_ma") { self.amps_ma = v.clamp(-3200.0, 3200.0); }
    }
}

// ---------------------------------------------------------------- ADS1115
pub struct Ads1115 { pub inputs: [f64; 4], config: u16, regs: [u16; 4], ptr: u8, first: bool, wbuf: Vec<u8>, rpos: usize, pub conversions: u64 }
impl Ads1115 {
    pub fn new(inputs: [f64; 4]) -> Self { Self { inputs, config: 0x8583, regs: [0, 0x8583, 0x8000, 0x7FFF], ptr: 0, first: true, wbuf: Vec::new(), rpos: 0, conversions: 0 } }
    fn convert(&mut self) {
        let mux = (self.config >> 12) & 7;
        let v = match mux {
            0 => self.inputs[0] - self.inputs[1], 1 => self.inputs[0] - self.inputs[3], 2 => self.inputs[1] - self.inputs[3],
            3 => self.inputs[2] - self.inputs[3], m => self.inputs[(m - 4) as usize],
        };
        let fs = [6.144, 4.096, 2.048, 1.024, 0.512, 0.256, 0.256, 0.256][((self.config >> 9) & 7) as usize];
        self.regs[0] = ((v / fs) * 32768.0).round().clamp(-32768.0, 32767.0) as i16 as u16;
        self.conversions += 1;
    }
}
impl Chip for Ads1115 {
    fn start(&mut self, read: bool) -> bool { if !read { self.first = true; self.wbuf.clear(); } else { self.rpos = 0; } true }
    fn write(&mut self, b: u8) -> bool {
        if self.first { self.ptr = b & 3; self.first = false; return true; }
        self.wbuf.push(b);
        if self.wbuf.len() == 2 {
            let v = u16::from_be_bytes([self.wbuf[0], self.wbuf[1]]);
            if self.ptr == 1 { self.config = v & 0x7FFF; if v & 0x8000 != 0 || v & 0x0100 == 0 { self.convert(); } }
            else { self.regs[self.ptr as usize] = v; }
            self.wbuf.clear();
        }
        true
    }
    fn read(&mut self) -> u8 {
        let v = match self.ptr { 1 => self.config | 0x8000, p => { if p == 0 && self.config & 0x0100 == 0 { self.convert(); } self.regs[p as usize] } }.to_be_bytes();
        let b = v[self.rpos.min(1)];
        self.rpos += 1;
        b
    }
    fn state(&self) -> String { format!("\"a0\":{:.4},\"a1\":{:.4},\"a2\":{:.4},\"a3\":{:.4},\"conversions\":{}", self.inputs[0], self.inputs[1], self.inputs[2], self.inputs[3], self.conversions) }
    fn input(&mut self, m: &Json) { for (i, k) in ["a0", "a1", "a2", "a3"].iter().enumerate() { if let Some(v) = f(m, k) { self.inputs[i] = v.clamp(-0.3, 5.5); } } }
}

// ---------------------------------------------------------------- AT24C32
pub struct At24 { mem: Vec<u8>, addr: usize, abytes: Vec<u8>, writing: bool, page: Vec<u8>, pub writes: u64 }
impl At24 { pub fn new(size: usize) -> Self { Self { mem: vec![0xFF; size.max(256)], addr: 0, abytes: Vec::new(), writing: false, page: Vec::new(), writes: 0 } } }
impl Chip for At24 {
    fn start(&mut self, read: bool) -> bool { if !read { self.abytes.clear(); self.writing = true; self.page.clear(); } true }
    fn write(&mut self, b: u8) -> bool {
        if self.abytes.len() < 2 { self.abytes.push(b); if self.abytes.len() == 2 { self.addr = (((self.abytes[0] as usize) << 8) | self.abytes[1] as usize) % self.mem.len(); } return true; }
        self.page.push(b);
        true
    }
    fn read(&mut self) -> u8 { let v = self.mem[self.addr]; self.addr = (self.addr + 1) % self.mem.len(); v }
    fn stop(&mut self) {
        if self.writing && !self.page.is_empty() {
            let base = self.addr & !31;                          // writes wrap inside the 32-byte page
            for (i, &b) in self.page.iter().enumerate() { let a = base + (self.addr - base + i) % 32; let n = self.mem.len(); self.mem[a % n] = b; }
            self.addr = base + (self.addr - base + self.page.len()) % 32;
            self.writes += 1;
        }
        self.writing = false; self.page.clear();
    }
    fn state(&self) -> String {
        let used = self.mem.iter().filter(|&&b| b != 0xFF).count();
        format!("\"size\":{},\"used\":{},\"writes\":{}", self.mem.len(), used, self.writes)
    }
    fn input(&mut self, _m: &Json) {}
}

// ---------------------------------------------------------------- MCP4725
pub struct Mcp4725 { pub value: u16, vref: f64, buf: Vec<u8>, eeprom: u16 }
impl Mcp4725 { pub fn new(vref: f64) -> Self { Self { value: 0, vref, buf: Vec::new(), eeprom: 0 } } }
impl Chip for Mcp4725 {
    fn start(&mut self, read: bool) -> bool { if !read { self.buf.clear(); } else { self.buf.clear(); } true }
    fn write(&mut self, b: u8) -> bool {
        self.buf.push(b);
        let c = self.buf[0];
        if c >> 6 == 0 && self.buf.len() == 2 { self.value = (((c & 0x0F) as u16) << 8) | self.buf[1] as u16; self.buf.clear(); }   // fast mode
        else if (c >> 5) & 3 >= 2 && self.buf.len() == 3 {                                                                            // write DAC (and EEPROM)
            self.value = ((self.buf[1] as u16) << 4) | (self.buf[2] >> 4) as u16;
            if (c >> 5) & 3 == 3 { self.eeprom = self.value; }
            self.buf.clear();
        }
        true
    }
    fn read(&mut self) -> u8 {
        let r = [0xC0, (self.value >> 4) as u8, (self.value << 4) as u8, (self.eeprom >> 8) as u8 & 0x0F, self.eeprom as u8];
        let v = r.get(self.buf.len()).copied().unwrap_or(0); self.buf.push(v); v
    }
    fn state(&self) -> String { format!("\"value\":{},\"volts\":{:.3}", self.value, self.value as f64 * self.vref / 4096.0) }
    fn input(&mut self, _m: &Json) {}
}

// ---------------------------------------------------------------- PCF8574
pub struct Pcf8574 { pub latch: u8, pub inputs: u8, pub writes: u64 }
impl Pcf8574 { pub fn new() -> Self { Self { latch: 0xFF, inputs: 0xFF, writes: 0 } } }
impl Default for Pcf8574 { fn default() -> Self { Self::new() } }
impl Chip for Pcf8574 {
    fn write(&mut self, b: u8) -> bool { self.latch = b; self.writes += 1; true }
    fn read(&mut self) -> u8 { self.latch & self.inputs }         // a pin written low reads low; a high one reads its input
    fn state(&self) -> String { format!("\"outputs\":{},\"pins\":{},\"writes\":{}", self.latch, self.latch & self.inputs, self.writes) }
    fn input(&mut self, m: &Json) {
        for i in 0..8 { if let Some(v) = f(m, &format!("p{i}")) { if v >= 0.5 { self.inputs |= 1 << i } else { self.inputs &= !(1 << i) } } }
    }
}

// ---------------------------------------------------------------- MCP23017 (16-bit I/O expander, IOCON.BANK = 0)
pub struct Mcp23017 { regs: [u8; 0x16], ptr: u8, first: bool, pub inputs: u16, pub writes: u64 }
impl Mcp23017 {
    pub fn new() -> Self { let mut regs = [0u8; 0x16]; regs[0] = 0xFF; regs[1] = 0xFF; Self { regs, ptr: 0, first: true, inputs: 0xFFFF, writes: 0 } }
    fn port(&self, b: usize) -> u8 {
        // GPIO: an output pin reads its latch, an input pin its level (pulled up if GPPU, else the host's input)
        let dir = self.regs[b]; let olat = self.regs[0x14 + b];
        let ins = (self.inputs >> (8 * b)) as u8;
        (olat & !dir) | (ins & dir)
    }
}
impl Default for Mcp23017 { fn default() -> Self { Self::new() } }
impl Chip for Mcp23017 {
    fn start(&mut self, read: bool) -> bool { if !read { self.first = true; } true }
    fn write(&mut self, b: u8) -> bool {
        if self.first { self.ptr = b % 0x16; self.first = false; return true; }
        let r = self.ptr as usize;
        match r { 0x12 | 0x13 => self.regs[0x14 + (r - 0x12)] = b, 0x0E | 0x0F | 0x10 | 0x11 => {}, _ => self.regs[r] = b }
        self.writes += 1;
        self.ptr = (self.ptr + 1) % 0x16;
        true
    }
    fn read(&mut self) -> u8 {
        let r = self.ptr as usize;
        let v = match r { 0x12 | 0x13 => self.port(r - 0x12), _ => self.regs[r] };
        self.ptr = (self.ptr + 1) % 0x16;
        v
    }
    fn state(&self) -> String {
        let out = (self.regs[0x14] as u16 & !self.regs[0] as u16) | (((self.regs[0x15] as u16) & !(self.regs[1] as u16)) << 8);
        format!("\"outputs\":{},\"dir\":{},\"pins\":{},\"writes\":{}", out, self.regs[0] as u16 | (self.regs[1] as u16) << 8,
                self.port(0) as u16 | (self.port(1) as u16) << 8, self.writes)
    }
    fn input(&mut self, m: &Json) {
        for i in 0..16 { if let Some(v) = f(m, &format!("p{i}")) { if v >= 0.5 { self.inputs |= 1 << i } else { self.inputs &= !(1 << i) } } }
    }
}

// ---------------------------------------------------------------- PCA9685 (16-channel PWM, servos and LEDs)
pub struct Pca9685 { regs: Vec<u8>, ptr: u8, first: bool, pub writes: u64 }
impl Pca9685 { pub fn new() -> Self { let mut regs = vec![0u8; 256]; regs[0] = 0x11; regs[0xFE] = 0x1E; Self { regs, ptr: 0, first: true, writes: 0 } } }
impl Default for Pca9685 { fn default() -> Self { Self::new() } }
impl Pca9685 {
    pub fn freq(&self) -> f64 { 25_000_000.0 / (4096.0 * (self.regs[0xFE] as f64 + 1.0)) }
    /// a channel's duty 0..1
    pub fn duty(&self, ch: usize) -> f64 {
        let b = 6 + 4 * ch;
        let on = u16::from_le_bytes([self.regs[b], self.regs[b + 1]]); let off = u16::from_le_bytes([self.regs[b + 2], self.regs[b + 3]]);
        if on & 0x1000 != 0 { return 1.0; }
        if off & 0x1000 != 0 { return 0.0; }
        let (on, off) = (on & 0xFFF, off & 0xFFF);
        (((off as i32 - on as i32).rem_euclid(4096)) as f64) / 4096.0
    }
}
impl Chip for Pca9685 {
    fn start(&mut self, read: bool) -> bool { if !read { self.first = true; } true }
    fn write(&mut self, b: u8) -> bool {
        if self.first { self.ptr = b; self.first = false; return true; }
        // the prescaler only takes while SLEEP is set; good enough to accept it always
        self.regs[self.ptr as usize] = b;
        self.writes += 1;
        if self.regs[0] & 0x20 != 0 || self.ptr < 0xFA { self.ptr = self.ptr.wrapping_add(1); }
        true
    }
    fn read(&mut self) -> u8 { let v = self.regs[self.ptr as usize]; self.ptr = self.ptr.wrapping_add(1); v }
    fn state(&self) -> String {
        let hz = self.freq();
        let ch: Vec<String> = (0..16).map(|c| format!("{:.4}", self.duty(c))).collect();
        // a servo's angle from its pulse width (0.5..2.5 ms = 0..180 deg)
        let ang: Vec<String> = (0..16).map(|c| { let us = self.duty(c) / hz * 1e6; format!("{:.1}", ((us - 500.0) / 2000.0 * 180.0).clamp(0.0, 180.0)) }).collect();
        format!("\"hz\":{:.1},\"duty\":[{}],\"servo_deg\":[{}],\"writes\":{}", hz, ch.join(","), ang.join(","), self.writes)
    }
    fn input(&mut self, _m: &Json) {}
}

// ---------------------------------------------------------------- LilyGO T-Deck keyboard
/// The T-Deck's keyboard: an ESP32-C3 on I2C 0x55 that answers each read with the next typed character
/// (ASCII; 0 when none). Typed keys come from the host as {"text": "..."} or {"key": "a"}.
pub struct TdeckKbd { queue: std::collections::VecDeque<u8>, pub typed: u64, backlight: u8 }
impl TdeckKbd { pub fn new() -> Self { Self { queue: Default::default(), typed: 0, backlight: 0 } } }
impl Default for TdeckKbd { fn default() -> Self { Self::new() } }
impl Chip for TdeckKbd {
    fn write(&mut self, b: u8) -> bool { self.backlight = b; true }     // 0x01 then a level sets the key backlight
    fn read(&mut self) -> u8 { self.queue.pop_front().unwrap_or(0) }
    fn state(&self) -> String { format!("\"queued\":{},\"typed\":{}", self.queue.len(), self.typed) }
    fn input(&mut self, m: &Json) {
        let mut add = |s: &str| for b in s.bytes() { self.queue.push_back(if b == b'\n' { 0x0D } else { b }); self.typed += 1; };
        if let Some(t) = m.get("text").and_then(Json::as_str) { add(t); }
        if let Some(k) = m.get("key").and_then(Json::as_str) {
            match k { "ENTER" => add("\r"), "BKSP" => add("\x08"), "ESC" => add("\x1b"), "SPACE" => add(" "), k => add(k) }
        }
    }
}

// ---------------------------------------------------------------- M5Stack CardKB (I2C 0x5F)
/// Each read gives one byte: the next key's code, or 0. Codes as in M5Stack's firmware: ASCII, 27 ESC, 8 BKSP,
/// 127 DEL (SHIFT+BKSP), 9 TAB, 13 ENTER, 180-183 LEFT UP DOWN RIGHT, and FN+key = 128 + the key's place in its map.
pub struct CardKb { queue: std::collections::VecDeque<u8>, pub typed: u64, fresh: bool }
impl CardKb { pub fn new() -> Self { Self { queue: Default::default(), typed: 0, fresh: false } } }
impl Default for CardKb { fn default() -> Self { Self::new() } }
/// the keys in the order of the CardKB firmware's KeyMap (FN+key = 128 + index); "" is a gap
const CARDKB_KEYS: [&str; 48] = ["ESC", "1", "2", "3", "4", "5", "6", "7", "8", "9", "0", "BKSP",
    "TAB", "q", "w", "e", "r", "t", "y", "u", "i", "o", "p", "",
    "LEFT", "UP", "a", "s", "d", "f", "g", "h", "j", "k", "l", "ENTER",
    "DOWN", "RIGHT", "z", "x", "c", "v", "b", "n", "m", ",", ".", "SPACE"];
impl Chip for CardKb {
    fn start(&mut self, read: bool) -> bool { if read { self.fresh = true; } true }
    fn write(&mut self, _b: u8) -> bool { true }
    fn read(&mut self) -> u8 {
        // one key per read transaction, as the CardKB's firmware answers
        if self.fresh { self.fresh = false; self.queue.pop_front().unwrap_or(0) } else { 0 }
    }
    fn state(&self) -> String { format!("\"queued\":{},\"typed\":{}", self.queue.len(), self.typed) }
    fn input(&mut self, m: &Json) {
        let push = |b: u8, q: &mut std::collections::VecDeque<u8>| { q.push_back(b); };
        if let Some(t) = m.get("text").and_then(Json::as_str) {
            for b in t.bytes() { push(if b == b'\n' { 13 } else { b }, &mut self.queue); self.typed += 1; }
        }
        if let Some(k) = m.get("key").and_then(Json::as_str) {
            let code = if let Some(f) = k.strip_prefix("FN+") {
                CARDKB_KEYS.iter().position(|x| x.eq_ignore_ascii_case(f)).map(|i| 128 + i as u8)
            } else {
                match k {
                    "ESC" => Some(27), "BKSP" => Some(8), "DEL" => Some(127), "TAB" => Some(9), "ENTER" => Some(13),
                    "SPACE" => Some(b' '), "LEFT" => Some(180), "UP" => Some(181), "DOWN" => Some(182), "RIGHT" => Some(183),
                    k if k.len() == 1 => Some(k.as_bytes()[0]),
                    _ => None,
                }
            };
            if let Some(c) = code { push(c, &mut self.queue); self.typed += 1; }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn cardkb_gives_one_key_per_read() {
        let mut k = CardKb::new();
        k.input(&crate::json::parse_json(r#"{"text":"ab"}"#).unwrap());
        k.input(&crate::json::parse_json(r#"{"key":"UP"}"#).unwrap());
        k.input(&crate::json::parse_json(r#"{"key":"FN+ESC"}"#).unwrap());
        let mut got = vec![];
        for _ in 0..5 { k.start(true); got.push(k.read()); k.read(); }
        assert_eq!(got, vec![b'a', b'b', 181, 128, 0]);
    }

    #[test]
    fn sht31_measurement_has_valid_crc_and_values() {
        let mut s = Sht31::new(23.5, 41.0);
        s.start(false); s.write(0x24); s.write(0x00);
        s.start(true);
        let d: Vec<u8> = (0..6).map(|_| s.read()).collect();
        assert_eq!(crc8(&d[0..2]), d[2]); assert_eq!(crc8(&d[3..5]), d[5]);
        let t = -45.0 + 175.0 * u16::from_be_bytes([d[0], d[1]]) as f64 / 65535.0;
        let h = 100.0 * u16::from_be_bytes([d[3], d[4]]) as f64 / 65535.0;
        assert!((t - 23.5).abs() < 0.01 && (h - 41.0).abs() < 0.01);
        assert_eq!(crc8(&[0xBE, 0xEF]), 0x92);                    // the datasheet's example
    }

    #[test]
    fn ds3231_counts_emulated_seconds_and_takes_a_new_time() {
        let cycles = Arc::new(AtomicU64::new(0));
        let mut r = Ds3231::new(Clock { cycles: cycles.clone(), hz: 1e6 }, Some(1767225600.0), 25.0);   // 2026-01-01 00:00:00
        let regs = |r: &mut Ds3231| { r.start(false); r.write(0); r.start(true); (0..7).map(|_| r.read()).collect::<Vec<u8>>() };
        assert_eq!(regs(&mut r), vec![0x00, 0x00, 0x00, 0x05, 0x01, 0x01, 0x26]);      // a Thursday
        cycles.store(3_725_000_000, Ordering::Relaxed);                                    // 1 h 2 min 5 s later
        assert_eq!(&regs(&mut r)[..3], &[0x05, 0x02, 0x01]);
        r.start(false); for b in [0, 0x30, 0x45, 0x12, 0x01, 0x24, 0x12, 0x26] { r.write(b); } r.stop();   // 2026-12-24 12:45:30
        assert_eq!(regs(&mut r), vec![0x30, 0x45, 0x12, 0x05, 0x24, 0x12, 0x26]);
    }

    #[test]
    fn ads1115_single_shot_on_channel_two() {
        let mut a = Ads1115::new([0.0, 0.0, 1.5, 0.0]);
        a.start(false); for b in [1, 0xE3, 0x83] { a.write(b); }      // OS, AIN2 vs GND, +-4.096 V, single shot
        a.start(false); a.write(0); a.start(true);
        let v = i16::from_be_bytes([a.read(), a.read()]);
        assert!((v as f64 * 4.096 / 32768.0 - 1.5).abs() < 0.001, "{v}");
    }
}
