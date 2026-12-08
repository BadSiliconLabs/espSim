//! Register-file sensors and touch controllers for JSON-wired boards (espSim addition):
//! BME280 / BMP280, MPU6050 and XPT2046. The host sets the physical quantities; the models
//! produce the raw register values the drivers turn back into them.
use esp_periph::i2c::I2cDevice;
use std::sync::{Arc, Mutex};

/// A device seen as a register file behind an I2C pointer.
pub trait RegDevice {
    fn read_reg(&mut self, reg: u8) -> u8;
    fn write_reg(&mut self, reg: u8, v: u8);
    /// Called at a read START: latch a measurement.
    fn latch(&mut self) {}
    /// Bosch burst writes alternate register and data bytes.
    fn paired_writes(&self) -> bool { false }
}

/// I2C front end of a `RegDevice`: the first written byte sets the pointer, then data
/// (auto-incrementing, or register/data pairs), reads auto-increment.
pub struct RegI2c<T: RegDevice> { pub state: Arc<Mutex<T>>, pins: Option<(u8, u8)>, ptr: u8, first: bool, pair_reg: bool }
impl<T: RegDevice> RegI2c<T> {
    pub fn new(state: Arc<Mutex<T>>, pins: Option<(u8, u8)>) -> Self { RegI2c { state, pins, ptr: 0, first: true, pair_reg: false } }
}
impl<T: RegDevice> I2cDevice for RegI2c<T> {
    fn pins(&self) -> Option<(u8, u8)> { self.pins }
    fn start(&mut self, read: bool) -> bool {
        if read { self.state.lock().unwrap().latch(); } else { self.first = true; }
        true
    }
    fn write(&mut self, b: u8) -> bool {
        let mut s = self.state.lock().unwrap();
        if self.first { self.ptr = b; self.first = false; self.pair_reg = false; return true; }
        if s.paired_writes() {
            if self.pair_reg { self.ptr = b; self.pair_reg = false; return true; }
            s.write_reg(self.ptr, b);
            self.pair_reg = true;
        } else {
            s.write_reg(self.ptr, b);
            self.ptr = self.ptr.wrapping_add(1);
        }
        true
    }
    fn read(&mut self) -> u8 {
        let v = self.state.lock().unwrap().read_reg(self.ptr);
        self.ptr = self.ptr.wrapping_add(1);
        v
    }
}

// ----------------------------------------------------------------------------- BME280 / BMP280
/// Calibration of a real BME280 (datasheet example values for T/P, typical ones for H).
const T1: i64 = 27504; const T2: i64 = 26435; const T3: i64 = -1000;
const P1: i64 = 36477; const P2: i64 = -10685; const P3: i64 = 3024; const P4: i64 = 2855; const P5: i64 = 140;
const P6: i64 = -7; const P7: i64 = 15500; const P8: i64 = -14600; const P9: i64 = 6000;
const H1: i64 = 75; const H2: i64 = 362; const H3: i64 = 0; const H4: i64 = 313; const H5: i64 = 50; const H6: i64 = 30;

pub struct Bme280 {
    pub bmp: bool,
    /// degrees Celsius, %RH, hPa
    pub temperature: f64, pub humidity: f64, pub pressure: f64,
    regs: [u8; 256],
    pub reads: u64,
    dirty: bool,
}

fn t_fine(adc_t: i64) -> i64 {
    let v1 = (((adc_t >> 3) - (T1 << 1)) * T2) >> 11;
    let v2 = (((((adc_t >> 4) - T1) * ((adc_t >> 4) - T1)) >> 12) * T3) >> 14;
    v1 + v2
}
fn comp_p(adc_p: i64, tf: i64) -> i64 {          // Pa * 256
    let mut v1 = tf - 128000;
    let mut v2 = v1 * v1 * P6;
    v2 += (v1 * P5) << 17;
    v2 += P4 << 35;
    v1 = ((v1 * v1 * P3) >> 8) + ((v1 * P2) << 12);
    v1 = ((1i64 << 47) + v1) * P1 >> 33;
    if v1 == 0 { return 0; }
    let mut p = 1048576 - adc_p;
    p = (((p << 31) - v2) * 3125) / v1;
    let v1 = (P9 * (p >> 13) * (p >> 13)) >> 25;
    let v2 = (P8 * p) >> 19;
    ((p + v1 + v2) >> 8) + (P7 << 4)
}
fn comp_h(adc_h: i64, tf: i64) -> i64 {          // %RH * 1024
    let v = tf - 76800;
    let mut v = ((((adc_h << 14) - (H4 << 20) - (H5 * v)) + 16384) >> 15)
        * (((((((v * H6) >> 10) * (((v * H3) >> 11) + 32768)) >> 10) + 2097152) * H2 + 8192) >> 14);
    v -= ((((v >> 15) * (v >> 15)) >> 7) * H1) >> 4;
    v.clamp(0, 419430400) >> 12
}
/// The raw value in [lo, hi) whose compensated output is closest to `target` (monotonic `f`).
fn search(lo: i64, hi: i64, target: i64, f: impl Fn(i64) -> i64) -> i64 {
    let increasing = f(hi - 1) >= f(lo);
    let (mut a, mut b) = (lo, hi - 1);
    while a < b {
        let m = (a + b) / 2;
        if (f(m) < target) == increasing { a = m + 1 } else { b = m }
    }
    a
}

impl Bme280 {
    pub fn new(bmp: bool, temperature: f64, humidity: f64, pressure: f64) -> Self {
        let mut regs = [0u8; 256];
        regs[0xd0] = if bmp { 0x58 } else { 0x60 };
        let cal: [i64; 12] = [T1, T2, T3, P1, P2, P3, P4, P5, P6, P7, P8, P9];
        for (i, v) in cal.iter().enumerate() { let b = (*v as i16 as u16).to_le_bytes(); regs[0x88 + 2 * i] = b[0]; regs[0x89 + 2 * i] = b[1]; }
        if !bmp {
            regs[0xa1] = H1 as u8;
            let h2 = (H2 as i16).to_le_bytes(); regs[0xe1] = h2[0]; regs[0xe2] = h2[1];
            regs[0xe3] = H3 as u8;
            regs[0xe4] = (H4 >> 4) as u8; regs[0xe5] = ((H4 & 0x0f) | ((H5 & 0x0f) << 4)) as u8; regs[0xe6] = (H5 >> 4) as u8;
            regs[0xe7] = H6 as i8 as u8;
        }
        let mut b = Bme280 { bmp, temperature, humidity, pressure, regs, reads: 0, dirty: true };
        b.update();
        b
    }
    pub fn set(&mut self, t: Option<f64>, h: Option<f64>, p: Option<f64>) {
        if let Some(t) = t { self.temperature = t.clamp(-40.0, 85.0); }
        if let Some(h) = h { self.humidity = h.clamp(0.0, 100.0); }
        if let Some(p) = p { self.pressure = p.clamp(300.0, 1100.0); }
        self.dirty = true;
    }
    fn update(&mut self) {
        if !self.dirty { return; }
        self.dirty = false;
        let target_t = (self.temperature * 100.0).round() as i64;
        let adc_t = search(0, 1 << 20, target_t, |a| (t_fine(a) * 5 + 128) >> 8);
        let tf = t_fine(adc_t);
        let adc_p = search(0, 1 << 20, (self.pressure * 100.0 * 256.0).round() as i64, |a| comp_p(a, tf));
        let adc_h = search(0, 1 << 16, (self.humidity * 1024.0).round() as i64, |a| comp_h(a, tf));
        for (base, v) in [(0xf7, adc_p), (0xfa, adc_t)] {
            self.regs[base] = (v >> 12) as u8; self.regs[base + 1] = (v >> 4) as u8; self.regs[base + 2] = ((v & 0xf) << 4) as u8;
        }
        if !self.bmp { self.regs[0xfd] = (adc_h >> 8) as u8; self.regs[0xfe] = adc_h as u8; } else { self.regs[0xfd] = 0x80; self.regs[0xfe] = 0; }
    }
}
impl RegDevice for Bme280 {
    fn read_reg(&mut self, reg: u8) -> u8 {
        if reg == 0xf7 || reg == 0xfa { self.reads += 1; }
        if reg == 0xf3 { return 0; }        // never measuring, NVM copy done
        self.regs[reg as usize]
    }
    fn write_reg(&mut self, reg: u8, v: u8) {
        match reg {
            0xe0 if v == 0xb6 => {}          // soft reset: the calibration stays
            0xf2 | 0xf4 | 0xf5 => self.regs[reg as usize] = v,
            _ => {}
        }
    }
    fn latch(&mut self) { self.update(); }
    fn paired_writes(&self) -> bool { true }
}

// ----------------------------------------------------------------------------- MPU6050
pub struct Mpu6050 {
    /// g, degrees per second, degrees Celsius
    pub accel: [f64; 3], pub gyro: [f64; 3], pub temperature: f64,
    regs: [u8; 128],
    pub reads: u64,
}
impl Mpu6050 {
    pub fn new() -> Self {
        let mut regs = [0u8; 128];
        regs[0x75] = 0x68;
        regs[0x6b] = 0x40;                   // asleep after power-on
        Mpu6050 { accel: [0.0, 0.0, 1.0], gyro: [0.0; 3], temperature: 25.0, regs, reads: 0 }
    }
}
impl Default for Mpu6050 { fn default() -> Self { Self::new() } }
impl RegDevice for Mpu6050 {
    fn read_reg(&mut self, reg: u8) -> u8 {
        if reg == 0x3b || reg == 0x43 { self.reads += 1; }
        self.regs[(reg & 0x7f) as usize]
    }
    fn write_reg(&mut self, reg: u8, v: u8) {
        let r = (reg & 0x7f) as usize;
        if r == 0x75 || (0x3b..=0x48).contains(&r) { return; }
        // DEVICE_RESET and the SIGNAL_PATH_RESET bits clear themselves
        self.regs[r] = match r { 0x6b => v & 0x7f, 0x68 | 0x6a => v & !0x07, _ => v };
    }
    fn latch(&mut self) {
        let afs = (self.regs[0x1c] >> 3) & 3;
        let gfs = (self.regs[0x1b] >> 3) & 3;
        let a_lsb = 16384.0 / f64::from(1u32 << afs);
        let g_lsb = 131.0 / f64::from(1u32 << gfs);
        let put = |regs: &mut [u8; 128], at: usize, v: f64| {
            let x = v.round().clamp(-32768.0, 32767.0) as i16;
            regs[at] = (x >> 8) as u8; regs[at + 1] = x as u8;
        };
        for i in 0..3 { put(&mut self.regs, 0x3b + 2 * i, self.accel[i] * a_lsb); put(&mut self.regs, 0x43 + 2 * i, self.gyro[i] * g_lsb); }
        put(&mut self.regs, 0x41, (self.temperature - 36.53) * 340.0);
    }
}

// ----------------------------------------------------------------------------- TCA8418
/// I2C keypad scan controller (TI TCA8418): up to 8 rows x 10 columns. The host reports key
/// presses by matrix position; the chip queues them as events (code = row*10 + col + 1, bit 7 set
/// on release) in a 10-entry FIFO, counts them in KEY_LCK_EC, and asserts INT (active low) while
/// INT_STAT.K_INT is set and CFG.KE_IEN enables it. Writing 1s to INT_STAT clears those bits.
pub struct Tca8418 { regs: [u8; 0x30], fifo: std::collections::VecDeque<u8>, pub events: u64 }
impl Tca8418 {
    pub fn new() -> Self { Tca8418 { regs: [0; 0x30], fifo: Default::default(), events: 0 } }
    pub fn key(&mut self, row: u8, col: u8, down: bool) {
        if row > 7 || col > 9 { return; }
        // TI SCPS215G (TCA8418), KEY_EVENT_A: bit 7 is 1 for a press, 0 for a release (espSim had it inverted)
        let code = (row * 10 + col + 1) | if down { 0x80 } else { 0 };
        if self.fifo.len() < 10 { self.fifo.push_back(code); self.regs[2] |= 0x01; self.events += 1; }
        else { self.regs[2] |= 0x08; }                    // OVR_FLOW_INT
    }
    /// INT is asserted (low) now.
    pub fn irq(&self) -> bool { self.regs[2] & 0x01 != 0 && self.regs[1] & 0x01 != 0 }
    pub fn queued(&self) -> usize { self.fifo.len() }
}
impl Default for Tca8418 { fn default() -> Self { Self::new() } }
impl RegDevice for Tca8418 {
    fn read_reg(&mut self, reg: u8) -> u8 {
        match reg {
            0x03 => (self.regs[3] & 0xf0) | self.fifo.len() as u8,
            0x04 => self.fifo.pop_front().unwrap_or(0),
            r if (r as usize) < self.regs.len() => self.regs[r as usize],
            _ => 0,
        }
    }
    fn write_reg(&mut self, reg: u8, v: u8) {
        match reg {
            0x02 => self.regs[2] &= !v,
            0x03 | 0x04..=0x0d => {}
            r if (r as usize) < self.regs.len() => self.regs[r as usize] = v,
            _ => {}
        }
    }
}

// ----------------------------------------------------------------------------- XPT2046
/// Resistive touch controller on SPI. A command byte (start bit 7, channel 6:4) loads a 12-bit
/// conversion that shifts out MSB first over the next 16 clocks (`value << 3`), overlapping the
/// next command as on the chip.
pub struct Xpt2046 { pub x: u16, pub y: u16, pub down: bool, shift: u32, pub conversions: u64 }
impl Xpt2046 {
    pub fn new() -> Self { Xpt2046 { x: 0, y: 0, down: false, shift: 0, conversions: 0 } }
    /// Glass coordinates (0..w, 0..h) to raw ADC counts, the way common modules read.
    pub fn set_point(&mut self, gx: f64, gy: f64, w: f64, h: f64, down: bool) {
        self.x = (200.0 + gx / w.max(1.0) * 3700.0) as u16;
        self.y = (200.0 + gy / h.max(1.0) * 3700.0) as u16;
        self.down = down;
    }
    pub fn transfer(&mut self, tx: &[u8], rx_len: usize) -> Vec<u8> {
        let mut out = Vec::with_capacity(tx.len().max(rx_len));
        for i in 0..tx.len().max(rx_len) {
            let b = tx.get(i).copied().unwrap_or(0);
            out.push((self.shift >> 8) as u8);
            self.shift = (self.shift << 8) & 0xffff;
            if b & 0x80 != 0 {
                self.conversions += 1;
                let v: u16 = if !self.down { match (b >> 4) & 7 { 3 => 0, 4 => 4095, 1 | 5 => 0, _ => 0 } } else {
                    match (b >> 4) & 7 { 5 => self.x, 1 => self.y, 3 => 1200, 4 => 2400, _ => 0 }
                };
                self.shift = u32::from(v & 0x0fff) << 3;
            }
        }
        out.truncate(rx_len.max(tx.len()));
        out
    }
}
impl Default for Xpt2046 { fn default() -> Self { Self::new() } }

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn bme280_round_trips_through_the_bosch_compensation() {
        let b = Bme280::new(false, 23.45, 41.2, 1003.7);
        let r = &b.regs;
        let adc_t = (i64::from(r[0xfa]) << 12) | (i64::from(r[0xfb]) << 4) | (i64::from(r[0xfc]) >> 4);
        let adc_p = (i64::from(r[0xf7]) << 12) | (i64::from(r[0xf8]) << 4) | (i64::from(r[0xf9]) >> 4);
        let adc_h = (i64::from(r[0xfd]) << 8) | i64::from(r[0xfe]);
        let tf = t_fine(adc_t);
        assert!((((tf * 5 + 128) >> 8) as f64 / 100.0 - 23.45).abs() < 0.011);
        assert!((comp_p(adc_p, tf) as f64 / 25600.0 - 1003.7).abs() < 0.02);
        assert!((comp_h(adc_h, tf) as f64 / 1024.0 - 41.2).abs() < 0.05);
    }
    #[test]
    fn mpu6050_scales_with_the_range() {
        let mut m = Mpu6050::new();
        m.accel = [0.5, 0.0, 1.0];
        m.write_reg(0x1c, 1 << 3);           // +-4 g
        m.latch();
        assert_eq!(i16::from_be_bytes([m.regs[0x3b], m.regs[0x3c]]), 4096);
        assert_eq!(m.read_reg(0x75), 0x68);
    }
    #[test]
    fn tca8418_queues_press_and_release_events() {
        let mut t = Tca8418::new();
        t.write_reg(0x01, 0x01);                          // KE_IEN
        t.key(4, 2, true); t.key(4, 2, false);
        assert!(t.irq());
        assert_eq!(t.read_reg(0x03) & 0x0f, 2);
        assert_eq!(t.read_reg(0x04), 43 | 0x80);          // the press: bit 7 set
        assert_eq!(t.read_reg(0x04), 43);                 // the release
        assert_eq!(t.read_reg(0x04), 0);
        t.write_reg(0x02, 0x01);
        assert!(!t.irq());
    }
    #[test]
    fn xpt2046_shifts_the_conversion_after_the_command() {
        let mut t = Xpt2046::new();
        t.set_point(0.0, 0.0, 240.0, 320.0, true);
        let r = t.transfer(&[0xd0, 0, 0], 3);
        assert_eq!(((u16::from(r[1]) << 8 | u16::from(r[2])) >> 3), 200);
    }
}
