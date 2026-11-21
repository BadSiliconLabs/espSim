//! espSim: a single-cell LiPo battery with a charger and a fuel gauge.
//!
//! - The cell: capacity (mAh), state of charge, a load current while on battery, a charge current
//!   while USB is present (tapering above 80 % like a CC/CV charger), and a `speed` factor that runs
//!   battery time faster than simulated time (60 = an hour of battery life per simulated minute).
//! - Its terminal voltage: a typical LiPo open-circuit curve, minus the load times the internal
//!   resistance (plus the charge current while charging, capped at 4.2 V).
//! - A TP4056-style charger's open-drain status outputs: CHRG low while charging, STDBY low when
//!   charged (both high, i.e. released, without USB).
//! - A MAX17048 fuel gauge (I2C 0x36): VCELL, SOC, CRATE, VERSION 0x0012, CONFIG, STATUS (RI after a
//!   reset); the reset command (0x5400 to CMD) is not acknowledged, as on the real chip.

use esp_periph::i2c::I2cDevice;
use std::sync::{Arc, Mutex};

/// Open-circuit voltage at each 10 % of charge (typical 1-cell LiPo).
const OCV: [f64; 11] = [3.00, 3.45, 3.68, 3.74, 3.77, 3.80, 3.84, 3.90, 3.97, 4.06, 4.18];
const R_INT: f64 = 0.12;                       // internal resistance, ohms

pub struct Battery {
    pub capacity_mah: f64,
    /// 0.0 ..= 1.0
    pub soc: f64,
    pub load_ma: f64,
    pub charge_ma: f64,
    pub usb: bool,
    pub speed: f64,
    /// simulated seconds of the last step
    last_s: Option<f64>,
    /// the current into (+) or out of (-) the cell during the last step, mA
    pub current_ma: f64,
    // MAX17048 registers that the firmware writes (CONFIG, MODE, HIBRT, VALRT, STATUS, ...)
    regs: [u8; 256],
}

impl Battery {
    pub fn new(capacity_mah: f64, soc: f64) -> Self {
        let mut regs = [0u8; 256];
        regs[0x0C] = 0x97; regs[0x0D] = 0x1C;   // CONFIG: RCOMP 0x97, ALRT clear, ATHD 4 %
        regs[0x0A] = 0x80; regs[0x0B] = 0x30;   // HIBRT
        regs[0x14] = 0x00; regs[0x15] = 0xFF;   // VALRT: min 0, max 5.1 V
        regs[0x18] = 0x96;                      // VRESET 3.0 V
        regs[0x19] = 0x5A;                      // ID
        regs[0x1A] = 0x01;                      // STATUS: RI (reset indicator) after power-up
        Battery { capacity_mah: capacity_mah.max(1.0), soc: soc.clamp(0.0, 1.0), load_ma: 120.0, charge_ma: 500.0,
                  usb: false, speed: 60.0, last_s: None, current_ma: 0.0, regs }
    }

    pub fn charging(&self) -> bool { self.usb && self.soc < 0.995 }
    pub fn full(&self) -> bool { self.usb && self.soc >= 0.995 }

    /// Advance to `now_s` simulated seconds.
    pub fn step(&mut self, now_s: f64) {
        let last = self.last_s.replace(now_s).unwrap_or(now_s);
        let dt_h = ((now_s - last).max(0.0) * self.speed) / 3600.0;
        self.current_ma = if self.usb {
            // CC up to 80 %, then the current tapers off (CV); the load runs from USB
            if self.soc >= 0.995 { 0.0 } else if self.soc < 0.8 { self.charge_ma } else { (self.charge_ma * (1.0 - self.soc) / 0.2).max(self.charge_ma * 0.05) }
        } else { -self.load_ma };
        if dt_h > 0.0 {
            self.soc = (self.soc + self.current_ma * dt_h / self.capacity_mah).clamp(0.0, 1.0);
            if self.usb && self.soc >= 0.995 { self.soc = 1.0; }
        }
    }

    pub fn ocv(&self) -> f64 {
        let x = self.soc * 10.0;
        let i = (x.floor() as usize).min(9);
        OCV[i] + (OCV[i + 1] - OCV[i]) * (x - i as f64)
    }

    /// The voltage at the cell's terminals.
    pub fn voltage(&self) -> f64 {
        let v = self.ocv() + self.current_ma / 1000.0 * R_INT;
        if self.usb { v.min(4.2) } else { v.max(2.8) }
    }

    /// Charge rate in % per hour of simulated time (what CRATE reports).
    pub fn rate_pct_h(&self) -> f64 { self.current_ma / self.capacity_mah * 100.0 * self.speed }

    fn reg16(&self, reg: u8) -> u16 {
        match reg & 0xFE {
            0x02 => (self.voltage() / 78.125e-6).round().clamp(0.0, 65535.0) as u16,           // VCELL
            0x04 => (self.soc * 100.0 * 256.0).round().clamp(0.0, 65535.0) as u16,            // SOC
            0x08 => 0x0012,                                                                      // VERSION
            0x16 => ((self.rate_pct_h() / 0.208).round().clamp(-32768.0, 32767.0) as i16) as u16, // CRATE
            r => u16::from_be_bytes([self.regs[r as usize], self.regs[r as usize + 1]]),
        }
    }
    fn read_reg(&self, reg: u8) -> u8 {
        let v = self.reg16(reg);
        if reg & 1 == 0 { (v >> 8) as u8 } else { v as u8 }
    }
    fn write_reg(&mut self, reg: u8, v: u8) {
        match reg {
            0x02..=0x05 | 0x08 | 0x09 | 0x16 | 0x17 | 0x19 => {}                 // read-only
            _ => self.regs[reg as usize] = v,
        }
    }
    /// The power-on reset command: registers back to their defaults, RI set.
    fn reset(&mut self) {
        let keep = (self.capacity_mah, self.soc, self.load_ma, self.charge_ma, self.usb, self.speed, self.last_s, self.current_ma);
        *self = Battery::new(keep.0, keep.1);
        (self.load_ma, self.charge_ma, self.usb, self.speed, self.last_s, self.current_ma) = (keep.2, keep.3, keep.4, keep.5, keep.6, keep.7);
    }
}

/// The MAX17048 on the I2C bus, backed by the shared battery.
pub struct Max17048I2c { pub state: Arc<Mutex<Battery>>, pins: Option<(u8, u8)>, ptr: u8, first: bool, cmd: Vec<u8> }

impl Max17048I2c {
    pub fn new(state: Arc<Mutex<Battery>>, pins: Option<(u8, u8)>) -> Self { Max17048I2c { state, pins, ptr: 0, first: true, cmd: Vec::new() } }
}

impl I2cDevice for Max17048I2c {
    fn pins(&self) -> Option<(u8, u8)> { self.pins }
    fn start(&mut self, read: bool) -> bool { if !read { self.first = true; self.cmd.clear(); } true }
    fn write(&mut self, b: u8) -> bool {
        if self.first { self.ptr = b; self.first = false; return true; }
        if self.ptr == 0xFE || self.ptr == 0xFF {
            // CMD: 0x5400 resets the chip, which then does not acknowledge the last byte
            self.cmd.push(b);
            if self.cmd.len() == 2 && self.cmd == [0x54, 0x00] { self.state.lock().unwrap().reset(); return false; }
            self.ptr = self.ptr.wrapping_add(1);
            return true;
        }
        self.state.lock().unwrap().write_reg(self.ptr, b);
        self.ptr = self.ptr.wrapping_add(1);
        true
    }
    fn read(&mut self) -> u8 {
        let v = self.state.lock().unwrap().read_reg(self.ptr);
        self.ptr = self.ptr.wrapping_add(1);
        v
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn drains_charges_and_reports_like_a_max17048() {
        let mut b = Battery::new(1000.0, 0.5);
        b.load_ma = 100.0; b.speed = 3600.0;              // one battery hour per simulated second
        b.step(0.0); b.step(1.0);
        assert!((b.soc - 0.4).abs() < 1e-6, "{}", b.soc);
        assert!(b.voltage() < b.ocv());                    // sags under load
        let vcell = u16::from_be_bytes([b.read_reg(0x02), b.read_reg(0x03)]) as f64 * 78.125e-6;
        assert!((vcell - b.voltage()).abs() < 1e-3);
        assert_eq!(u16::from_be_bytes([b.read_reg(0x04), b.read_reg(0x05)]), (40.0 * 256.0) as u16);
        assert_eq!(u16::from_be_bytes([b.read_reg(0x08), b.read_reg(0x09)]) & 0xFFF0, 0x0010);
        let mut rt = Battery::new(1000.0, 0.5);              // real time: 100 mA from 1000 mAh is -10 %/h
        rt.load_ma = 100.0; rt.speed = 1.0; rt.step(0.0); rt.step(1.0);
        let crate_ = i16::from_be_bytes([rt.read_reg(0x16), rt.read_reg(0x17)]) as f64 * 0.208;
        assert!((crate_ + 10.0).abs() < 0.21, "{crate_}");
        b.usb = true; b.charge_ma = 1000.0;
        for s in 2..20 { b.step(s as f64); }
        assert!(b.full() && !b.charging() && b.soc == 1.0);
        let st = Arc::new(Mutex::new(Battery::new(1000.0, 0.5)));
        let mut dev = Max17048I2c::new(st.clone(), None);
        dev.start(false); assert!(dev.write(0x1A)); assert!(dev.write(0x00));      // clear RI
        assert_eq!(st.lock().unwrap().read_reg(0x1A), 0);
        dev.start(false); assert!(dev.write(0xFE)); assert!(dev.write(0x54)); assert!(!dev.write(0x00), "reset is not ACKed");
        assert_eq!(st.lock().unwrap().read_reg(0x1A), 1, "RI after the reset");
    }
}
