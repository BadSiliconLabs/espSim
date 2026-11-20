//! LED drivers and motors for JSON-wired boards (espSim addition): MAX7219 chains (8x8 matrices
//! or 7-segment digits), TM1637 4/6-digit displays, A4988 step/dir stepper drivers and the
//! 28BYJ-48 stepper on a ULN2003 board. They watch GPIO levels (bit-banged or not) and keep the
//! state the host draws.

// ----------------------------------------------------------------------------- MAX7219
/// A daisy chain of MAX7219s fed 16-bit words MSB first; LOAD (CS) rising latches the last word
/// shifted into each device. Device 0 is the one wired to the MCU.
pub struct Max7219Chain {
    pub devices: Vec<Max7219>,
    shift: Vec<u16>,          // words since LOAD went low, oldest first
    cur: u16, bits: u8,
    pub updates: u64,
}
#[derive(Clone, Default)]
pub struct Max7219 { pub digits: [u8; 8], pub decode: u8, pub intensity: u8, pub scan_limit: u8, pub shutdown: bool, pub test: bool }
impl Max7219Chain {
    pub fn new(n: usize) -> Self {
        Max7219Chain { devices: vec![Max7219 { shutdown: true, scan_limit: 7, ..Default::default() }; n.max(1)], shift: Vec::new(), cur: 0, bits: 0, updates: 0 }
    }
    /// One bit clocked in (rising CLK while LOAD is low).
    pub fn bit(&mut self, b: bool) {
        self.cur = (self.cur << 1) | b as u16;
        self.bits += 1;
        if self.bits == 16 { self.shift.push(self.cur); self.bits = 0; self.cur = 0; }
    }
    pub fn byte(&mut self, b: u8) { for i in (0..8).rev() { self.bit(b >> i & 1 != 0); } }
    pub fn load_low(&mut self) { self.shift.clear(); self.bits = 0; self.cur = 0; }
    /// LOAD rising: the last word reached device 0, the one before it device 1, ...
    pub fn latch(&mut self) {
        let n = self.devices.len();
        let words: Vec<u16> = self.shift.iter().rev().take(n).copied().collect();
        for (i, w) in words.into_iter().enumerate() {
            let d = &mut self.devices[i];
            let (reg, v) = ((w >> 8) as u8 & 0x0f, w as u8);
            match reg {
                1..=8 => d.digits[(reg - 1) as usize] = v,
                9 => d.decode = v,
                10 => d.intensity = v & 0x0f,
                11 => d.scan_limit = v & 7,
                12 => d.shutdown = v & 1 == 0,
                15 => d.test = v & 1 != 0,
                _ => {}
            }
        }
        self.shift.clear();
        self.updates += 1;
    }
}

// ----------------------------------------------------------------------------- TM1637
/// Two-wire (CLK, DIO) driver, LSB first, START = DIO falls while CLK high, STOP = DIO rises
/// while CLK high. Data command 0x40 (auto increment) / 0x44 (fixed), address 0xC0+n, display
/// control 0x80 | on << 3 | brightness.
pub struct Tm1637 { pub segments: [u8; 6], pub on: bool, pub brightness: u8, clk: bool, dio: bool, byte: u8, nbits: u8,
                    in_frame: bool, first: bool, addr: usize, fixed: bool, pub updates: u64 }
impl Tm1637 {
    pub fn new() -> Self {
        Tm1637 { segments: [0; 6], on: false, brightness: 7, clk: true, dio: true, byte: 0, nbits: 0, in_frame: false, first: true, addr: 0, fixed: false, updates: 0 }
    }
    /// The line levels after a GPIO change (open drain: released = high).
    pub fn lines(&mut self, clk: bool, dio: bool) {
        if clk && self.clk && dio != self.dio {
            if !dio { self.in_frame = true; self.first = true; self.nbits = 0; self.byte = 0; }
            else { self.in_frame = false; }
        } else if clk && !self.clk && self.in_frame {
            // rising CLK: sample DIO; the 9th clock is the ACK slot
            if self.nbits < 8 { self.byte |= (dio as u8) << self.nbits; }
            self.nbits += 1;
            if self.nbits == 9 { self.command(self.byte); self.nbits = 0; self.byte = 0; }
        }
        self.clk = clk;
        self.dio = dio;
    }
    fn command(&mut self, b: u8) {
        if self.first {
            self.first = false;
            match b & 0xc0 {
                0x40 => { self.fixed = b & 0x04 != 0; }
                0xc0 => { self.addr = (b & 0x07) as usize; }
                0x80 => { self.on = b & 0x08 != 0; self.brightness = b & 7; self.updates += 1; }
                _ => {}
            }
            return;
        }
        if self.addr < 6 { self.segments[self.addr] = b; self.updates += 1; }
        if !self.fixed { self.addr += 1; }
    }
}
impl Default for Tm1637 { fn default() -> Self { Self::new() } }

// ----------------------------------------------------------------------------- steppers
/// A4988 / DRV8825: one step per STEP rising edge, direction from DIR, idle while EN is high.
pub struct StepDir { pub position: i64, pub steps_per_rev: u32, last_step: bool, pub steps: u64 }
impl StepDir {
    pub fn new(steps_per_rev: u32) -> Self { StepDir { position: 0, steps_per_rev: steps_per_rev.max(1), last_step: false, steps: 0 } }
    pub fn update(&mut self, step: bool, dir: bool, enabled: bool) {
        if step && !self.last_step && enabled {
            self.position += if dir { 1 } else { -1 };
            self.steps += 1;
        }
        self.last_step = step;
    }
    pub fn angle(&self) -> f64 { (self.position.rem_euclid(self.steps_per_rev as i64)) as f64 * 360.0 / self.steps_per_rev as f64 }
}

/// 28BYJ-48 on a ULN2003: the four coil inputs walk the 8-phase half-step sequence; 4096
/// half-steps per output turn (64:1 gearbox).
pub struct Uln2003 { pub position: i64, phase: Option<usize>, pub steps: u64 }
const HALF_STEP: [u8; 8] = [0b0001, 0b0011, 0b0010, 0b0110, 0b0100, 0b1100, 0b1000, 0b1001];
impl Uln2003 {
    pub fn new() -> Self { Uln2003 { position: 0, phase: None, steps: 0 } }
    pub fn coils(&mut self, mask: u8) {
        let Some(p) = HALF_STEP.iter().position(|&m| m == mask) else { return };
        if let Some(old) = self.phase {
            let d = (p as i64 - old as i64).rem_euclid(8);
            let delta = match d { 0 => 0, 1..=3 => d, 5..=7 => d - 8, _ => 0 };     // 4 = ambiguous, ignore
            self.position += delta;
            if delta != 0 { self.steps += 1; }
        }
        self.phase = Some(p);
    }
    pub fn angle(&self) -> f64 { self.position.rem_euclid(4096) as f64 * 360.0 / 4096.0 }
}
impl Default for Uln2003 { fn default() -> Self { Self::new() } }

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn max7219_chain_latches_words_in_order() {
        let mut c = Max7219Chain::new(2);
        c.load_low();
        c.byte(0x01); c.byte(0xAA);      // goes on to device 1
        c.byte(0x01); c.byte(0x55);      // stays in device 0
        c.latch();
        assert_eq!((c.devices[0].digits[0], c.devices[1].digits[0]), (0x55, 0xAA));
        c.load_low(); c.byte(0x0c); c.byte(0x01); c.latch();
        assert!(!c.devices[0].shutdown);
    }
    #[test]
    fn tm1637_writes_segments() {
        let mut t = Tm1637::new();
        let send = |t: &mut Tm1637, bytes: &[u8]| {
            t.lines(true, true); t.lines(true, false);              // START
            for &b in bytes {
                for i in 0..8 { t.lines(false, false); t.lines(false, b >> i & 1 != 0); t.lines(true, b >> i & 1 != 0); }
                t.lines(false, true); t.lines(true, true);           // ACK slot
            }
            t.lines(false, false); t.lines(true, false); t.lines(true, true);   // STOP
        };
        send(&mut t, &[0x40]);
        send(&mut t, &[0xc0, 0x3f, 0x06]);
        send(&mut t, &[0x8f]);
        assert_eq!(&t.segments[..2], &[0x3f, 0x06]);
        assert!(t.on && t.brightness == 7);
    }
    #[test]
    fn uln2003_counts_half_steps_both_ways() {
        let mut u = Uln2003::new();
        for i in 0..16 { u.coils(HALF_STEP[i % 8]); }
        assert_eq!(u.position, 15);
        for i in (0..8).rev() { u.coils(HALF_STEP[i]); }
        assert_eq!(u.position, 8);
    }
}
