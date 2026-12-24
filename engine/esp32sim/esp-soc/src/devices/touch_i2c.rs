//! Two more capacitive touch controllers on I2C, fed the same fingers as the FT5x06
//! (`Ft5x06Points`, placed by the board from touches on the display):
//!
//! * Goodix **GT911** (address 0x5D, or 0x14): 16-bit register addresses, high byte first, auto-
//!   incrementing. Product ID "911" at 0x8140, firmware 0x8144/45, the configuration from 0x8047
//!   (X and Y resolution at 0x8048-0x804B, little-endian), the status at 0x814E (bit 7: buffer
//!   ready, bits 3:0: points) and eight bytes per point from 0x814F: track ID, X, Y (each
//!   little-endian), size, reserved. Drivers write 0 to 0x814E once they have read a report, and
//!   may write a configuration (0x8047-0x80FF, then 0x8100); written registers are kept and read
//!   back. As Espressif's `esp_lcd_touch_gt911`, TAMC_GT911 and bb_captouch read it.
//! * Hynitron **CST816S/T/D** (address 0x15): 8-bit register pointer, auto-incrementing. Gesture
//!   at 0x01, points (0 or 1) at 0x02, then X 11:8 with the event in bits 7:6, X 7:0, Y 11:8, Y 7:0
//!   (0x03-0x06); chip ID at 0xA7 (0xB4 for the CST816S), project ID 0xA8, firmware 0xA9. One
//!   point, as the chip reports. As Espressif's `esp_lcd_touch_cst816s` and the CST816S Arduino
//!   library read it.
//!
//! A report is taken when the guest starts reading, so the bytes of one read always belong
//! together. A finger that was down at a read and is lifted before the next one reads once as an
//! "up" event (CST816), as on the chips.
use std::collections::HashMap;
use esp_periph::i2c::I2cDevice;
use super::ft5x06::{Ft5x06Points, FT5X06_POINTS};

pub const GT911_ADDRESS: u8 = 0x5d;
pub const CST816_ADDRESS: u8 = 0x15;

pub struct Gt911 {
    points: Ft5x06Points,
    w: u16,
    h: u16,
    ptr: u16,
    phase: u8,
    written: HashMap<u16, u8>,
    report: [u8; 1 + 8 * FT5X06_POINTS],
    pub reads: u64,
}

impl Gt911 {
    /// `w` x `h`: the panel's resolution, as its configuration says.
    pub fn new(points: Ft5x06Points, w: u16, h: u16) -> Self {
        Gt911 { points, w, h, ptr: 0, phase: 0, written: HashMap::new(), report: [0; 1 + 8 * FT5X06_POINTS], reads: 0 }
    }

    fn latch(&mut self) {
        let points = *self.points.lock().unwrap();
        self.report = [0; 1 + 8 * FT5X06_POINTS];
        let mut n = 0;
        for (id, p) in points.iter().enumerate() {
            let Some((x, y)) = *p else { continue };
            let r = 1 + 8 * n;
            self.report[r] = id as u8;
            self.report[r + 1..r + 3].copy_from_slice(&x.to_le_bytes());
            self.report[r + 3..r + 5].copy_from_slice(&y.to_le_bytes());
            self.report[r + 5] = 0x20;                                   // size
            n += 1;
        }
        self.report[0] = 0x80 | n as u8;                                // buffer ready, n points
    }

    fn reg(&self, a: u16) -> u8 {
        if (0x814e..0x814e + self.report.len() as u16).contains(&a) {
            return self.report[(a - 0x814e) as usize];
        }
        if let Some(&v) = self.written.get(&a) {
            return v;
        }
        match a {
            0x8140 => b'9', 0x8141 => b'1', 0x8142 => b'1', 0x8143 => 0,
            0x8144 => 0x60, 0x8145 => 0x10,                              // firmware 0x1060
            0x8146 => self.w as u8, 0x8147 => (self.w >> 8) as u8,      // resolution, as the info block has it
            0x8148 => self.h as u8, 0x8149 => (self.h >> 8) as u8,
            0x814a => 0,                                                 // vendor ID
            0x8047 => 0x41,                                              // config version
            0x8048 => self.w as u8, 0x8049 => (self.w >> 8) as u8,
            0x804a => self.h as u8, 0x804b => (self.h >> 8) as u8,
            0x804c => FT5X06_POINTS as u8,                               // touch number
            0x804d => 0x0d,                                              // module switch 1: INT falling edge
            _ => 0,
        }
    }
}

impl I2cDevice for Gt911 {
    fn start(&mut self, read: bool) -> bool {
        if read {
            if self.ptr <= 0x814e { self.latch(); }
        } else {
            self.phase = 0;
        }
        true
    }
    fn write(&mut self, b: u8) -> bool {
        match self.phase {
            0 => { self.ptr = (b as u16) << 8; self.phase = 1; }
            1 => { self.ptr |= b as u16; self.phase = 2; }
            _ => {
                if self.ptr == 0x814e {
                    self.report[0] = 0;                                  // the driver clears "buffer ready"
                } else {
                    self.written.insert(self.ptr, b);
                }
                self.ptr = self.ptr.wrapping_add(1);
            }
        }
        true
    }
    fn read(&mut self) -> u8 {
        if self.ptr == 0x814e { self.reads += 1; }
        let v = self.reg(self.ptr);
        self.ptr = self.ptr.wrapping_add(1);
        v
    }
}

pub struct Cst816 {
    points: Ft5x06Points,
    chip_id: u8,
    ptr: u8,
    first: bool,
    was_down: Option<(u16, u16)>,
    report: [u8; 7],
    regs: [u8; 256],
    pub reads: u64,
}

impl Cst816 {
    /// `chip_id`: 0xB4 (CST816S), 0xB5 (CST816T), 0xB6 (CST816D).
    pub fn new(points: Ft5x06Points, chip_id: u8) -> Self {
        let mut regs = [0u8; 256];
        regs[0xa7] = chip_id;
        regs[0xa8] = 0x01;                                               // project ID
        regs[0xa9] = 0x02;                                               // firmware version
        regs[0xec] = 0x00;                                               // MotionMask
        regs[0xfa] = 0x60;                                               // IrqCtl: report on touch and change
        Cst816 { points, chip_id, ptr: 0, first: true, was_down: None, report: [0; 7], regs, reads: 0 }
    }

    fn latch(&mut self) {
        let now = self.points.lock().unwrap()[0];
        self.report = [0; 7];
        match (now, self.was_down) {
            (Some((x, y)), _) => {
                self.report[2] = 1;
                self.report[3] = 0x80 | (x >> 8 & 0x0f) as u8;           // event 2: contact
                self.report[4] = x as u8;
                self.report[5] = (y >> 8 & 0x0f) as u8;
                self.report[6] = y as u8;
            }
            (None, Some((x, y))) => {                                    // lifted since the last read: "up" once
                self.report[3] = 0x40 | (x >> 8 & 0x0f) as u8;
                self.report[4] = x as u8;
                self.report[5] = (y >> 8 & 0x0f) as u8;
                self.report[6] = y as u8;
            }
            (None, None) => {}
        }
        self.was_down = now;
    }
}

impl I2cDevice for Cst816 {
    fn start(&mut self, read: bool) -> bool {
        if read {
            if self.ptr <= 0x06 { self.latch(); }
        } else {
            self.first = true;
        }
        true
    }
    fn write(&mut self, b: u8) -> bool {
        if self.first {
            self.ptr = b;
            self.first = false;
        } else {
            if self.ptr != 0xa7 { self.regs[self.ptr as usize] = b; }   // settings kept; the chip ID stays
            self.ptr = self.ptr.wrapping_add(1);
        }
        true
    }
    fn read(&mut self) -> u8 {
        if self.ptr == 0x02 { self.reads += 1; }
        let v = if self.ptr <= 0x06 { self.report[self.ptr as usize] } else if self.ptr == 0xa7 { self.chip_id } else { self.regs[self.ptr as usize] };
        self.ptr = self.ptr.wrapping_add(1);
        v
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn gt_read(d: &mut Gt911, reg: u16, n: usize) -> Vec<u8> {
        d.start(false); d.write((reg >> 8) as u8); d.write(reg as u8); d.start(true);
        (0..n).map(|_| d.read()).collect()
    }
    fn cst_read(d: &mut Cst816, reg: u8, n: usize) -> Vec<u8> {
        d.start(false); d.write(reg); d.start(true);
        (0..n).map(|_| d.read()).collect()
    }

    #[test]
    fn gt911_identifies_itself_and_its_resolution() {
        let mut d = Gt911::new(Default::default(), 320, 240);
        assert_eq!(gt_read(&mut d, 0x8140, 4), b"911\0");
        let c = gt_read(&mut d, 0x8047, 6);
        assert_eq!((c[1] as u16 | (c[2] as u16) << 8, c[3] as u16 | (c[4] as u16) << 8, c[5]), (320, 240, 5));
    }

    #[test]
    fn gt911_reports_points_as_drivers_decode_them() {
        let points: Ft5x06Points = Default::default();
        let mut d = Gt911::new(points.clone(), 320, 240);
        assert_eq!(gt_read(&mut d, 0x814e, 1), [0x80]);                  // ready, no point
        points.lock().unwrap()[0] = Some((300, 17));
        points.lock().unwrap()[1] = Some((5, 230));
        let r = gt_read(&mut d, 0x814e, 1 + 16);
        assert_eq!(r[0], 0x82);
        // esp_lcd_touch_gt911: id = buf[0], x = buf[1] | buf[2] << 8, y = buf[3] | buf[4] << 8, per 8-byte point
        let p = |i: usize| (r[1 + 8 * i], r[2 + 8 * i] as u16 | (r[3 + 8 * i] as u16) << 8, r[4 + 8 * i] as u16 | (r[5 + 8 * i] as u16) << 8);
        assert_eq!((p(0), p(1)), ((0, 300, 17), (1, 5, 230)));
        // the driver clears the status after reading; a configuration it writes reads back
        d.start(false); d.write(0x81); d.write(0x4e); d.write(0);
        d.start(false); d.write(0x80); d.write(0x50); d.write(0x33);
        assert_eq!(gt_read(&mut d, 0x8050, 1), [0x33]);
        assert_eq!(gt_read(&mut d, 0x814e, 1), [0x82]);                  // a new read: a new report
        points.lock().unwrap()[0] = None;
        points.lock().unwrap()[1] = None;
        assert_eq!(gt_read(&mut d, 0x814e, 1), [0x80]);
    }

    #[test]
    fn cst816_reports_one_point_and_the_lift() {
        let points: Ft5x06Points = Default::default();
        let mut d = Cst816::new(points.clone(), 0xb4);
        assert_eq!(cst_read(&mut d, 0xa7, 3), [0xb4, 0x01, 0x02]);
        assert_eq!(cst_read(&mut d, 0x02, 1), [0]);
        points.lock().unwrap()[0] = Some((0x123, 0x0e5));
        // the CST816S Arduino library reads 6 bytes from 0x01: gesture, points, xh (event 7:6), xl, yh, yl
        let r = cst_read(&mut d, 0x01, 6);
        assert_eq!(r[1], 1);
        assert_eq!((r[2] >> 6, ((r[2] as u16 & 0x0f) << 8) | r[3] as u16, ((r[4] as u16 & 0x0f) << 8) | r[5] as u16), (2, 0x123, 0x0e5));
        points.lock().unwrap()[0] = None;
        let r = cst_read(&mut d, 0x01, 6);
        assert_eq!((r[1], r[2] >> 6, ((r[2] as u16 & 0x0f) << 8) | r[3] as u16), (0, 1, 0x123));   // "up" where it was
        assert_eq!(cst_read(&mut d, 0x02, 1), [0]);
        // a setting written (auto sleep off) reads back; the chip ID can't be written
        d.start(false); d.write(0xfe); d.write(1);
        d.start(false); d.write(0xa7); d.write(0);
        assert_eq!((cst_read(&mut d, 0xfe, 1), cst_read(&mut d, 0xa7, 1)), (vec![1], vec![0xb4]));
    }
}
