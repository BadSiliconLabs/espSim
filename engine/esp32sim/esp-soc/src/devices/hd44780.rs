//! HD44780 character LCD (16x2, 20x4) behind a PCF8574 I2C backpack (espSim addition).
//!
//! The backpack maps P0 = RS, P1 = RW, P2 = E, P3 = backlight, P4..P7 = D4..D7 (the common
//! "LCM1602 IIC" wiring LiquidCrystal_I2C uses). The controller latches on E's falling edge, in
//! 4-bit mode after the usual init dance. DDRAM, CGRAM (custom characters), display/cursor/blink
//! flags, entry mode and shifting are modelled; busy flag reads return not-busy.
use esp_periph::i2c::I2cDevice;
use std::sync::{Arc, Mutex};

pub struct Hd44780 {
    pub cols: usize,
    pub rows: usize,
    pub ddram: [u8; 128],
    pub cgram: [u8; 64],
    pub display_on: bool, pub cursor_on: bool, pub blink_on: bool,
    pub backlight: bool,
    pub addr: u8,
    cg: bool,
    increment: bool, shift_display: bool,
    pub shift: i32,
    four_bit: bool,
    nibble: Option<u8>,
    pub writes: u64,
}

impl Hd44780 {
    pub fn new(cols: usize, rows: usize) -> Self {
        Hd44780 { cols, rows, ddram: [b' '; 128], cgram: [0; 64], display_on: false, cursor_on: false, blink_on: false, backlight: false, addr: 0,
                  cg: false, increment: true, shift_display: false, shift: 0, four_bit: false, nibble: None, writes: 0 }
    }

    /// A full 8-bit transfer to the controller.
    pub fn transfer(&mut self, rs: bool, v: u8) {
        self.writes += 1;
        if rs { self.write_data(v); } else { self.instruction(v); }
    }

    fn instruction(&mut self, v: u8) {
        if v & 0x80 != 0 { self.cg = false; self.addr = v & 0x7f; }
        else if v & 0x40 != 0 { self.cg = true; self.addr = v & 0x3f; }
        else if v & 0x20 != 0 { self.four_bit = v & 0x10 == 0; }
        else if v & 0x10 != 0 {
            let right = v & 0x04 != 0;
            if v & 0x08 != 0 { self.shift += if right { 1 } else { -1 }; } else { self.move_addr(right); }
        }
        else if v & 0x08 != 0 { self.display_on = v & 4 != 0; self.cursor_on = v & 2 != 0; self.blink_on = v & 1 != 0; }
        else if v & 0x04 != 0 { self.increment = v & 2 != 0; self.shift_display = v & 1 != 0; }
        else if v & 0x02 != 0 { self.addr = 0; self.shift = 0; self.cg = false; }
        else if v & 0x01 != 0 { self.ddram = [b' '; 128]; self.addr = 0; self.shift = 0; self.increment = true; self.cg = false; }
    }

    fn move_addr(&mut self, inc: bool) {
        if self.cg { self.addr = if inc { (self.addr + 1) & 0x3f } else { self.addr.wrapping_sub(1) & 0x3f }; }
        else { self.addr = if inc { (self.addr + 1) & 0x7f } else { self.addr.wrapping_sub(1) & 0x7f }; }
    }

    fn write_data(&mut self, v: u8) {
        if self.cg { self.cgram[self.addr as usize & 0x3f] = v & 0x1f; } else { self.ddram[self.addr as usize & 0x7f] = v; }
        self.move_addr(self.increment);
        if !self.cg && self.shift_display { self.shift += if self.increment { -1 } else { 1 }; }
    }

    /// One nibble or byte as the bus delivers it on an E falling edge.
    pub fn bus(&mut self, rs: bool, d: u8) {
        if !self.four_bit { self.transfer(rs, d); return; }   // 8-bit mode (also the init sequence's 0x3x)
        match self.nibble.take() { None => self.nibble = Some(d & 0xf0), Some(hi) => self.transfer(rs, hi | (d >> 4)) }
    }

    /// DDRAM address of row `r`, column 0.
    pub fn row_addr(&self, r: usize) -> usize { [0x00, 0x40, self.cols, 0x40 + self.cols][r.min(3)] }

    /// The visible characters, one string of raw codes per row (codes 0..7 are CGRAM glyphs).
    pub fn lines(&self) -> Vec<Vec<u8>> {
        (0..self.rows).map(|r| {
            let base = self.row_addr(r) as i32;
            let span = if self.rows > 1 { 40 } else { 80 };
            (0..self.cols).map(|c| {
                let off = (c as i32 - self.shift).rem_euclid(span);
                self.ddram[((base + off) & 0x7f) as usize]
            }).collect()
        }).collect()
    }
}

/// PCF8574 expander wired as the LCD backpack.
pub struct Pcf8574Lcd { pub state: Arc<Mutex<Hd44780>>, pins: Option<(u8, u8)>, last: u8 }
impl Pcf8574Lcd {
    pub fn new(state: Arc<Mutex<Hd44780>>, pins: Option<(u8, u8)>) -> Self { Pcf8574Lcd { state, pins, last: 0 } }
}
impl I2cDevice for Pcf8574Lcd {
    fn pins(&self) -> Option<(u8, u8)> { self.pins }
    fn write(&mut self, b: u8) -> bool {
        let mut s = self.state.lock().unwrap();
        s.backlight = b & 0x08 != 0;
        let e_fall = self.last & 0x04 != 0 && b & 0x04 == 0;
        if e_fall && self.last & 0x02 == 0 { s.bus(self.last & 0x01 != 0, self.last & 0xf0); }
        self.last = b;
        true
    }
    fn read(&mut self) -> u8 { self.last & 0x0f }   // busy flag (D7) clear
}

#[cfg(test)]
mod tests {
    use super::*;
    fn send(d: &mut Pcf8574Lcd, rs: bool, v: u8) {
        for n in [v & 0xf0, v << 4] { let b = n | 0x08 | rs as u8; d.write(b | 0x04); d.write(b); }
    }
    #[test]
    fn four_bit_init_and_text() {
        let st = Arc::new(Mutex::new(Hd44780::new(16, 2)));
        let mut d = Pcf8574Lcd::new(st.clone(), None);
        for _ in 0..3 { d.write(0x30 | 0x0c); d.write(0x38); }
        d.write(0x20 | 0x0c); d.write(0x28);                    // 4-bit
        send(&mut d, false, 0x28); send(&mut d, false, 0x0c); send(&mut d, false, 0x01);
        for c in b"Hi" { send(&mut d, true, *c); }
        send(&mut d, false, 0xc0); send(&mut d, true, b'!');
        let s = st.lock().unwrap();
        assert!(s.display_on && s.backlight);
        assert_eq!(&s.lines()[0][..2], b"Hi");
        assert_eq!(s.lines()[1][0], b'!');
    }
}
