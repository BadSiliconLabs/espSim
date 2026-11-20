//! SSD1306 / SH1106 monochrome OLED controllers (espSim addition).
//!
//! The controller is fed command and data bytes; the I2C transport (control byte 0x00 / 0x40,
//! Co bit) and the 4-wire SPI transport (D/C line) both end up in `command` / `data`.
//! Modelled: horizontal, vertical and page addressing (SSD1306), page addressing with the
//! 132-column RAM (SH1106), column/page windows, segment remap, COM scan direction, display
//! on/off, inversion, entire-display-on, contrast and start line. Scrolling is accepted and ignored.
use esp_periph::i2c::I2cDevice;
use std::sync::{Arc, Mutex};

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum OledKind { Ssd1306, Sh1106 }

pub struct Oled {
    pub kind: OledKind,
    pub width: usize,
    pub height: usize,
    /// RAM: `pages` rows of `ram_cols` bytes, bit 0 = top row of the page
    pub ram: Vec<u8>,
    ram_cols: usize,
    pub on: bool,
    pub inverted: bool,
    pub entire_on: bool,
    pub contrast: u8,
    pub seg_remap: bool,
    pub com_flip: bool,
    pub start_line: u8,
    mode: u8,               // 0 horizontal, 1 vertical, 2 page
    col: usize, page: usize,
    col0: usize, col1: usize, page0: usize, page1: usize,
    pending: Vec<u8>,       // a multi-byte command being collected
    need: usize,
    /// bytes of display data written; a change counter for the UI
    pub writes: u64,
}

impl Oled {
    pub fn new(kind: OledKind, width: usize, height: usize) -> Self {
        let ram_cols = if kind == OledKind::Sh1106 { 132 } else { width.max(1) };
        let pages = height.div_ceil(8).max(1);
        Oled { kind, width, height, ram: vec![0; ram_cols * pages], ram_cols, on: false, inverted: false, entire_on: false, contrast: 0x7f,
               seg_remap: false, com_flip: false, start_line: 0, mode: 2, col: 0, page: 0, col0: 0, col1: ram_cols - 1, page0: 0, page1: pages - 1,
               pending: Vec::new(), need: 0, writes: 0 }
    }
    fn pages(&self) -> usize { self.ram.len() / self.ram_cols }

    pub fn command(&mut self, b: u8) {
        if self.need > 0 {
            self.pending.push(b); self.need -= 1;
            if self.need == 0 { self.finish(); }
            return;
        }
        self.pending.clear(); self.pending.push(b);
        // SH1106 has no addressing-mode / window commands: 0x20-0x22 are not multi-byte there
        let sh = self.kind == OledKind::Sh1106;
        self.need = match b {
            0x81 | 0xa8 | 0xd3 | 0xd5 | 0xd9 | 0xda | 0xdb | 0x8d | 0xad => 1,
            0x20 if !sh => 1,
            0x21 | 0x22 if !sh => 2,
            0x26 | 0x27 => 6, 0x29 | 0x2a => 5, 0xa3 => 2,
            _ => 0,
        };
        if self.need == 0 { self.finish(); }
    }

    fn finish(&mut self) {
        let p = std::mem::take(&mut self.pending);
        let pages = self.pages();
        match p[0] {
            0x00..=0x0f => { self.col = (self.col & 0xf0) | (p[0] as usize & 0x0f); }
            0x10..=0x1f => { self.col = (self.col & 0x0f) | ((p[0] as usize & 0x0f) << 4); }
            0x20 => { self.mode = p[1] & 3; if self.mode == 3 { self.mode = 2; } }
            0x21 => { self.col0 = p[1] as usize % self.ram_cols; self.col1 = (p[2] as usize).min(self.ram_cols - 1); self.col = self.col0; }
            0x22 => { self.page0 = p[1] as usize % pages; self.page1 = (p[2] as usize).min(pages - 1); self.page = self.page0; }
            0x40..=0x7f => self.start_line = p[0] & 0x3f,
            0x81 => self.contrast = p[1],
            0xa0 => self.seg_remap = false, 0xa1 => self.seg_remap = true,
            0xa4 => self.entire_on = false, 0xa5 => self.entire_on = true,
            0xa6 => self.inverted = false, 0xa7 => self.inverted = true,
            0xae => self.on = false, 0xaf => self.on = true,
            0xb0..=0xb7 => self.page = (p[0] & 7) as usize % pages,
            0xc0 => self.com_flip = false, 0xc8 => self.com_flip = true,
            _ => {}
        }
        self.writes += 1;
    }

    pub fn data(&mut self, b: u8) {
        let i = self.page * self.ram_cols + self.col.min(self.ram_cols - 1);
        if i < self.ram.len() { self.ram[i] = b; }
        self.writes += 1;
        match self.mode {
            0 => { // horizontal: column, then page, within the window
                if self.col >= self.col1 { self.col = self.col0; self.page = if self.page >= self.page1 { self.page0 } else { self.page + 1 }; } else { self.col += 1; }
            }
            1 => { // vertical: page, then column
                if self.page >= self.page1 { self.page = self.page0; self.col = if self.col >= self.col1 { self.col0 } else { self.col + 1 }; } else { self.page += 1; }
            }
            _ => { if self.col + 1 < self.ram_cols { self.col += 1; } }
        }
    }

    /// Whether pixel (x, y) of the glass is lit.
    pub fn pixel(&self, x: usize, y: usize) -> bool {
        if !self.on { return false; }
        if self.entire_on { return true; }
        let off = if self.kind == OledKind::Sh1106 { (self.ram_cols - self.width) / 2 } else { 0 };
        // modules mount the glass so the usual init (A1 segment remap, C8 COM scan reversed)
        // shows the RAM upright; without them the picture is mirrored, as on the real module
        let col = if self.seg_remap { x + off } else { self.ram_cols - 1 - (x + off) };
        let row = if self.com_flip { y } else { self.height - 1 - y };
        let row = (row + self.start_line as usize) % (self.pages() * 8);
        let b = self.ram.get((row / 8) * self.ram_cols + col).copied().unwrap_or(0);
        ((b >> (row % 8)) & 1 != 0) != self.inverted
    }

    /// The glass as RGB565: lit pixels in `color`, dimmed by contrast.
    pub fn frame(&self, color: u16) -> Vec<u16> {
        let mut out = Vec::with_capacity(self.width * self.height);
        for y in 0..self.height { for x in 0..self.width { out.push(if self.pixel(x, y) { color } else { 0 }); } }
        out
    }
}

/// The I2C side of an OLED: a control byte selects command or data for the bytes after it.
pub struct OledI2c { pub state: Arc<Mutex<Oled>>, pins: Option<(u8, u8)>, first: bool, co: bool, dc: bool }
impl OledI2c {
    pub fn new(state: Arc<Mutex<Oled>>, pins: Option<(u8, u8)>) -> Self { OledI2c { state, pins, first: true, co: false, dc: false } }
}
impl I2cDevice for OledI2c {
    fn pins(&self) -> Option<(u8, u8)> { self.pins }
    fn start(&mut self, _read: bool) -> bool { self.first = true; true }
    fn write(&mut self, b: u8) -> bool {
        if self.first { self.co = b & 0x80 != 0; self.dc = b & 0x40 != 0; self.first = false; return true; }
        let mut s = self.state.lock().unwrap();
        if self.dc { s.data(b) } else { s.command(b) }
        if self.co { self.first = true; }      // Co=1: another control byte follows this one
        true
    }
    fn read(&mut self) -> u8 { let s = self.state.lock().unwrap(); if s.on { 0x03 } else { 0x43 } }   // status: display off bit
    fn stop(&mut self) { self.first = true; }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn horizontal_mode_fills_the_window() {
        let mut o = Oled::new(OledKind::Ssd1306, 128, 64);
        for c in [0xaf, 0xa1, 0xc8, 0x20, 0x00, 0x21, 0, 127, 0x22, 0, 7] { o.command(c); }
        o.data(0x01); o.data(0x80);
        assert!(o.pixel(0, 0) && o.pixel(1, 7) && !o.pixel(1, 0));
        for _ in 2..128 { o.data(0); }
        o.data(0x01);
        assert!(o.pixel(0, 8), "wrapped to page 1");
    }
    #[test]
    fn i2c_control_byte_selects_data() {
        let st = Arc::new(Mutex::new(Oled::new(OledKind::Ssd1306, 128, 32)));
        let mut d = OledI2c::new(st.clone(), None);
        d.start(false); d.write(0x00); d.write(0xaf); d.write(0xa1); d.write(0xc8); d.stop();
        d.start(false); d.write(0x40); d.write(0xff); d.stop();
        let s = st.lock().unwrap();
        assert!(s.on && s.pixel(0, 0) && s.pixel(0, 7));
    }
}
