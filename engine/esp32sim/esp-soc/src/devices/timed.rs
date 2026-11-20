//! Sensors that talk through pulse timing on GPIOs (espSim addition): DHT11/DHT22, HC-SR04 and
//! DS18B20 (1-Wire). Each sees the MCU's drive of its line (driven low, or released / driven
//! high) at a bus cycle and answers with input levels scheduled at exact future cycles, which
//! the board hands to the SoC as `BoardEdge`s. `cpu` is cycles per microsecond.

/// A scheduled input level: (cycle, level) on the sensor's data/echo pin.
pub type Edge = (u64, bool);

fn us(cpu: f64, v: f64) -> u64 { (v * cpu) as u64 }

// ----------------------------------------------------------------------------- DHT11 / DHT22
pub struct Dht {
    pub dht11: bool,
    pub temperature: f64,
    pub humidity: f64,
    low_since: Option<u64>,
    busy_until: u64,
    pub reads: u64,
}
impl Dht {
    pub fn new(dht11: bool, temperature: f64, humidity: f64) -> Self {
        Dht { dht11, temperature, humidity, low_since: None, busy_until: 0, reads: 0 }
    }
    fn bytes(&self) -> [u8; 5] {
        let mut d = [0u8; 5];
        if self.dht11 {
            let h = self.humidity.clamp(0.0, 99.0);
            let t = self.temperature.clamp(0.0, 50.0);
            d[0] = h as u8; d[1] = 0; d[2] = t as u8; d[3] = ((t - t.floor()) * 10.0).round().min(9.0) as u8;
        } else {
            let h = (self.humidity.clamp(0.0, 100.0) * 10.0).round() as u16;
            let t = self.temperature.clamp(-40.0, 80.0);
            let mut tv = (t.abs() * 10.0).round() as u16;
            if t < 0.0 { tv |= 0x8000; }
            d[0] = (h >> 8) as u8; d[1] = h as u8; d[2] = (tv >> 8) as u8; d[3] = tv as u8;
        }
        d[4] = d[0].wrapping_add(d[1]).wrapping_add(d[2]).wrapping_add(d[3]);
        d
    }
    /// The MCU's drive changed: `low` = it pulls the line low now.
    pub fn line(&mut self, cycle: u64, low: bool, cpu: f64, out: &mut Vec<Edge>) {
        if low {
            self.low_since.get_or_insert(cycle);
            return;
        }
        let Some(t0) = self.low_since.take() else { return };
        if cycle < self.busy_until || (cycle - t0) < us(cpu, 400.0) { return; }
        // start signal seen: respond 30 us after the release
        self.reads += 1;
        let mut t = cycle + us(cpu, 30.0);
        out.push((t, false)); t += us(cpu, 80.0);
        out.push((t, true)); t += us(cpu, 80.0);
        for byte in self.bytes() {
            for i in (0..8).rev() {
                out.push((t, false)); t += us(cpu, 50.0);
                out.push((t, true)); t += us(cpu, if byte >> i & 1 != 0 { 70.0 } else { 26.0 });
            }
        }
        out.push((t, false)); t += us(cpu, 50.0);
        out.push((t, true));
        self.busy_until = t;
    }
}

// ----------------------------------------------------------------------------- HC-SR04
pub struct HcSr04 { pub distance_cm: f64, high_since: Option<u64>, busy_until: u64, pub pings: u64 }
impl HcSr04 {
    pub fn new(distance_cm: f64) -> Self { HcSr04 { distance_cm, high_since: None, busy_until: 0, pings: 0 } }
    /// TRIG went high (`high`) or low at `cycle`; schedules ECHO.
    pub fn trig(&mut self, cycle: u64, high: bool, cpu: f64, out: &mut Vec<Edge>) {
        if high { self.high_since.get_or_insert(cycle); return; }
        let Some(t0) = self.high_since.take() else { return };
        if cycle < self.busy_until || cycle - t0 < us(cpu, 5.0) { return; }
        self.pings += 1;
        let start = cycle + us(cpu, 250.0);      // the 8-cycle 40 kHz burst
        let width = if self.distance_cm > 400.0 || self.distance_cm < 2.0 { 38000.0 } else { self.distance_cm * 58.31 };
        let end = start + us(cpu, width);
        out.push((start, true));
        out.push((end, false));
        self.busy_until = end;
    }
}

// ----------------------------------------------------------------------------- DS18B20 (1-Wire)
pub fn crc8(data: &[u8]) -> u8 {
    let mut crc = 0u8;
    for &b in data {
        let mut v = b;
        for _ in 0..8 {
            let mix = (crc ^ v) & 1;
            crc >>= 1;
            if mix != 0 { crc ^= 0x8c; }
            v >>= 1;
        }
    }
    crc
}

#[derive(Clone, Copy, PartialEq, Debug)]
enum Phase { Idle, RomCmd, FuncCmd, MatchRom, Search, WriteScratch, Send }

pub struct Ds18b20 {
    pub temperature: f64,
    pub rom: [u8; 8],
    th: u8, tl: u8, config: u8,
    latched: i16,
    phase: Phase,
    rx: Vec<bool>, rx_need: usize,
    tx: std::collections::VecDeque<bool>, tx_idle: bool, after_tx: Phase,
    search_bit: usize, search_step: u8,
    slot_start: u64, low: bool, slot_read: bool,
    pub conversions: u64,
}
impl Ds18b20 {
    pub fn new(temperature: f64, serial: u64) -> Self {
        let mut rom = [0u8; 8];
        rom[0] = 0x28;
        rom[1..7].copy_from_slice(&serial.to_le_bytes()[..6]);
        rom[7] = crc8(&rom[..7]);
        let mut d = Ds18b20 { temperature, rom, th: 0x4b, tl: 0x46, config: 0x7f, latched: 0x0550, phase: Phase::Idle, rx: Vec::new(), rx_need: 0,
                              tx: Default::default(), tx_idle: true, after_tx: Phase::Idle, search_bit: 0, search_step: 0, slot_start: 0, low: false, slot_read: false, conversions: 0 };
        d.latched = 85 * 16;      // the power-on value, until a conversion
        d
    }
    fn scratchpad(&self) -> [u8; 9] {
        let mut s = [0u8; 9];
        s[0] = self.latched as u8; s[1] = (self.latched >> 8) as u8;
        s[2] = self.th; s[3] = self.tl; s[4] = self.config; s[5] = 0xff; s[6] = 0x0c; s[7] = 0x10;
        s[8] = crc8(&s[..8]);
        s
    }
    fn convert(&mut self) {
        let bits = 9 + ((self.config >> 5) & 3);
        let mut raw = (self.temperature.clamp(-55.0, 125.0) * 16.0).round() as i16;
        raw &= !((1i16 << (12 - bits)) - 1);
        self.latched = raw;
        self.conversions += 1;
    }
    fn send(&mut self, bytes: &[u8], idle: bool, then: Phase) {
        self.tx.clear();
        for b in bytes { for i in 0..8 { self.tx.push_back(b >> i & 1 != 0); } }
        self.tx_idle = idle;
        self.after_tx = then;
        self.phase = Phase::Send;
    }
    fn expect(&mut self, phase: Phase, bits: usize) { self.phase = phase; self.rx.clear(); self.rx_need = bits; }
    fn reading_slot(&self) -> bool {
        match self.phase { Phase::Send => true, Phase::Search => self.search_step < 2, _ => false }
    }
    /// The bit the device puts on the line in a read slot.
    fn next_tx(&mut self) -> bool {
        match self.phase {
            Phase::Search => {
                let b = self.rom[self.search_bit / 8] >> (self.search_bit % 8) & 1 != 0;
                let v = if self.search_step == 0 { b } else { !b };
                self.search_step += 1;
                v
            }
            _ => match self.tx.pop_front() {
                Some(b) => { if self.tx.is_empty() && self.after_tx != Phase::Send { let n = self.after_tx; if n == Phase::FuncCmd { self.expect(Phase::FuncCmd, 8); } else if n != Phase::Idle { self.phase = n; } } b }
                None => self.tx_idle,
            },
        }
    }
    fn rx_bit(&mut self, bit: bool) {
        if self.phase == Phase::Search {
            let b = self.rom[self.search_bit / 8] >> (self.search_bit % 8) & 1 != 0;
            self.search_step = 0;
            if bit != b { self.phase = Phase::Idle; return; }
            self.search_bit += 1;
            if self.search_bit == 64 { self.expect(Phase::FuncCmd, 8); }
            return;
        }
        if self.rx_need == 0 { return; }
        self.rx.push(bit);
        if self.rx.len() < self.rx_need { return; }
        let bytes: Vec<u8> = self.rx.chunks(8).map(|c| c.iter().enumerate().fold(0u8, |a, (i, &b)| a | (b as u8) << i)).collect();
        self.rx_need = 0;
        match self.phase {
            Phase::RomCmd => match bytes[0] {
                0xcc => self.expect(Phase::FuncCmd, 8),
                0x33 => { let rom = self.rom; self.send(&rom, true, Phase::FuncCmd); }
                0x55 => self.expect(Phase::MatchRom, 64),
                0xf0 => { self.phase = Phase::Search; self.search_bit = 0; self.search_step = 0; }
                _ => self.phase = Phase::Idle,
            },
            Phase::MatchRom => { if bytes[..] == self.rom[..] { self.expect(Phase::FuncCmd, 8); } else { self.phase = Phase::Idle; } }
            Phase::FuncCmd => match bytes[0] {
                0x44 => { self.convert(); self.send(&[], true, Phase::Send); }     // conversion done: read slots return 1
                0xbe => { let s = self.scratchpad(); self.send(&s, true, Phase::Send); }
                0x4e => self.expect(Phase::WriteScratch, 24),
                0xb4 => self.send(&[], true, Phase::Send),                        // externally powered
                0x48 | 0xb8 => self.phase = Phase::Idle,
                _ => self.phase = Phase::Idle,
            },
            Phase::WriteScratch => { self.th = bytes[0]; self.tl = bytes[1]; self.config = (bytes[2] & 0x60) | 0x1f; self.phase = Phase::Idle; }
            _ => {}
        }
    }
    /// The MCU's drive of the bus changed: `low` = pulled low by the MCU.
    pub fn line(&mut self, cycle: u64, low: bool, cpu: f64, out: &mut Vec<Edge>) {
        if low == self.low { return; }
        self.low = low;
        if low {
            self.slot_start = cycle;
            self.slot_read = self.reading_slot();
            if self.slot_read && !self.next_tx() {
                out.push((cycle, false));                       // hold the bus low through the sample point
                out.push((cycle + us(cpu, 30.0), true));
            }
            return;
        }
        let dur = cycle.saturating_sub(self.slot_start);
        if dur >= us(cpu, 400.0) {
            // reset: presence pulse
            out.push((cycle + us(cpu, 30.0), false));
            out.push((cycle + us(cpu, 150.0), true));
            self.tx.clear();
            self.expect(Phase::RomCmd, 8);
            return;
        }
        // a write slot: a short low is a 1, a long one a 0 (read slots were answered at their start)
        if !self.slot_read && matches!(self.phase, Phase::RomCmd | Phase::FuncCmd | Phase::MatchRom | Phase::WriteScratch | Phase::Search) {
            self.rx_bit(dur < us(cpu, 15.0));
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    const CPU: f64 = 240.0;
    /// Master side of the 1-Wire timing (OneWire library), against the model.
    struct Master { t: u64, edges: Vec<Edge>, d: Ds18b20 }
    impl Master {
        fn at(&mut self, us_: f64) { self.t += (us_ * CPU) as u64; }
        fn level(&self) -> bool { let mut l = true; for &(c, v) in &self.edges { if c <= self.t { l = v; } } l }
        fn reset(&mut self) -> bool { self.d.line(self.t, true, CPU, &mut self.edges); self.at(480.0); self.d.line(self.t, false, CPU, &mut self.edges); self.at(70.0); let p = !self.level(); self.at(410.0); p }
        fn write_bit(&mut self, b: bool) { self.d.line(self.t, true, CPU, &mut self.edges); self.at(if b { 10.0 } else { 65.0 }); self.d.line(self.t, false, CPU, &mut self.edges); self.at(if b { 55.0 } else { 5.0 }); }
        fn read_bit(&mut self) -> bool { self.d.line(self.t, true, CPU, &mut self.edges); self.at(3.0); self.d.line(self.t, false, CPU, &mut self.edges); self.at(10.0); let r = self.level(); self.at(53.0); r }
        fn write(&mut self, v: u8) { for i in 0..8 { self.write_bit(v >> i & 1 != 0); } }
        fn read(&mut self) -> u8 { (0..8).fold(0, |a, i| a | (self.read_bit() as u8) << i) }
    }
    #[test]
    fn ds18b20_converts_and_reads_scratchpad() {
        let mut m = Master { t: 0, edges: Vec::new(), d: Ds18b20::new(23.5, 0x1234) };
        assert!(m.reset());
        m.write(0xcc); m.write(0x44);
        assert!(m.read_bit(), "conversion done");
        assert!(m.reset());
        m.write(0xcc); m.write(0xbe);
        let s: Vec<u8> = (0..9).map(|_| m.read()).collect();
        assert_eq!(crc8(&s[..8]), s[8]);
        assert_eq!(i16::from_le_bytes([s[0], s[1]]), (23.5 * 16.0) as i16);
    }
    #[test]
    fn ds18b20_search_finds_the_rom() {
        let mut m = Master { t: 0, edges: Vec::new(), d: Ds18b20::new(20.0, 0xabcdef) };
        assert!(m.reset());
        m.write(0xf0);
        let mut rom = [0u8; 8];
        for i in 0..64 {
            let b = m.read_bit(); let nb = m.read_bit();
            assert_ne!(b, nb, "one device: no conflict at bit {i}");
            m.write_bit(b);
            if b { rom[i / 8] |= 1 << (i % 8); }
        }
        assert_eq!(rom, m.d.rom);
    }
    #[test]
    fn dht22_frame_has_a_valid_checksum() {
        let mut d = Dht::new(false, -3.4, 55.5);
        let b = d.bytes();
        assert_eq!(b[4], b[0].wrapping_add(b[1]).wrapping_add(b[2]).wrapping_add(b[3]));
        assert_eq!(u16::from_be_bytes([b[0], b[1]]), 555);
        assert_eq!(u16::from_be_bytes([b[2], b[3]]), 0x8000 | 34);
        let mut out = Vec::new();
        d.line(0, true, CPU, &mut out); d.line((1100.0 * CPU) as u64, false, CPU, &mut out);
        assert_eq!(out.len(), 2 + 80 + 2);
    }
    #[test]
    fn hcsr04_echo_width_follows_distance() {
        let mut s = HcSr04::new(100.0);
        let mut out = Vec::new();
        s.trig(0, true, CPU, &mut out); s.trig((10.0 * CPU) as u64, false, CPU, &mut out);
        let w = (out[1].0 - out[0].0) as f64 / CPU;
        assert!((w - 5831.0).abs() < 1.0);
    }
}
