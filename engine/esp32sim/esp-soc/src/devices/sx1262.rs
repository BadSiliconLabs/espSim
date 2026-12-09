//! espSim: a Semtech SX1262 LoRa radio on SPI, enough of it for RadioLib and Meshtastic-style firmware: the command
//! set (SX1261/2 datasheet rev 2.1, section 13), its 256-byte buffer, registers, IRQ flags with DIO1, and the time a
//! packet takes on the air. What it sends goes to the host (`take_tx`) for the other boards' radios; a packet from
//! the host is received when the radio listens on the same frequency, spreading factor, bandwidth and sync word.
//! BUSY stays low: commands complete at once (timing that matters - the air time, RX timeouts - is modelled).

pub const IRQ_TX_DONE: u16 = 0x0001;
pub const IRQ_RX_DONE: u16 = 0x0002;
pub const IRQ_PREAMBLE: u16 = 0x0004;
pub const IRQ_SYNC_VALID: u16 = 0x0008;
pub const IRQ_HEADER_VALID: u16 = 0x0010;
pub const IRQ_CAD_DONE: u16 = 0x0080;
pub const IRQ_TIMEOUT: u16 = 0x0200;

#[derive(Clone, Copy, PartialEq, Debug)]
pub enum Mode { Sleep, StbyRc, StbyXosc, Fs, Tx, Rx }

/// One packet on the air: what a receiver needs to decide whether it hears it.
#[derive(Clone, Debug)]
pub struct Air { pub data: Vec<u8>, pub freq_hz: u64, pub sf: u8, pub bw_hz: u32, pub sync: u16, pub rssi: i16, pub snr: f32 }

pub struct Sx1262 {
    pub mode: Mode,
    buf: [u8; 256],
    regs: std::collections::HashMap<u16, u8>,
    tx_base: u8, rx_base: u8,
    pub packet_type: u8,
    pub freq_hz: u64,
    pub sf: u8, pub bw_code: u8, pub cr: u8, pub ldro: u8,
    preamble: u16, implicit: bool, payload_len: u8, crc: bool, iq_inv: bool,
    pub power_dbm: i8,
    irq: u16, irq_mask: u16, dio1_mask: u16,
    /// emulated cycle at which TX ends / an RX times out / a received packet completes
    tx_end: Option<u64>, rx_timeout: Option<u64>, rx_done: Option<(u64, Air)>, cad_end: Option<u64>,
    rx_continuous: bool,
    rx_len: u8, rx_start: u8, pkt_rssi: i16, pkt_snr: f32,
    cpu_hz: f64,
    /// packets sent, for the host
    pub sent: Vec<(u64, Air)>,
    pub received: u64,
    errors: u16,
    /// the command being clocked in (CS low): bytes so far
    cmd: Vec<u8>,
}

impl Sx1262 {
    pub fn new(cpu_mhz: f64) -> Self {
        let mut regs = std::collections::HashMap::new();
        regs.insert(0x0740, 0x14); regs.insert(0x0741, 0x24);          // LoRa sync word: private network (0x1424)
        regs.insert(0x08E7, 0x18);                                      // OCP
        for (i, b) in b"SX1261 V2D 2D02\0".iter().enumerate() { regs.insert(0x0320 + i as u16, *b); }   // the version string
        Sx1262 { mode: Mode::StbyRc, buf: [0; 256], regs, tx_base: 0, rx_base: 0, packet_type: 1, freq_hz: 868_000_000,
                 sf: 7, bw_code: 4, cr: 1, ldro: 0, preamble: 8, implicit: false, payload_len: 255, crc: true, iq_inv: false,
                 power_dbm: 14, irq: 0, irq_mask: 0, dio1_mask: 0, tx_end: None, rx_timeout: None, rx_done: None, cad_end: None,
                 rx_continuous: false, rx_len: 0, rx_start: 0, pkt_rssi: 0, pkt_snr: 0.0, cpu_hz: cpu_mhz * 1e6, sent: Vec::new(),
                 received: 0, errors: 0, cmd: Vec::new() }
    }

    pub fn set_cpu(&mut self, mhz: f64) { self.cpu_hz = mhz * 1e6; }

    pub fn bw_hz(&self) -> u32 {
        match self.bw_code { 0x00 => 7_810, 0x08 => 10_420, 0x01 => 15_630, 0x09 => 20_830, 0x02 => 31_250, 0x0A => 41_670,
                             0x03 => 62_500, 0x04 => 125_000, 0x05 => 250_000, 0x06 => 500_000, _ => 125_000 }
    }
    pub fn sync_word(&self) -> u16 {
        (u16::from(*self.regs.get(&0x0740).unwrap_or(&0x14)) << 8) | u16::from(*self.regs.get(&0x0741).unwrap_or(&0x24))
    }

    /// LoRa time on air, seconds (datasheet 6.1.4): the preamble and the payload's symbols.
    pub fn airtime(&self, len: usize) -> f64 {
        let sf = f64::from(self.sf.clamp(5, 12));
        let tsym = 2f64.powf(sf) / f64::from(self.bw_hz());
        let de = if self.ldro != 0 { 1.0 } else { 0.0 };
        let ih = if self.implicit { 1.0 } else { 0.0 };
        let crc = if self.crc { 1.0 } else { 0.0 };
        let cr = f64::from(self.cr.clamp(1, 4));
        let base = if self.sf <= 6 { 6.25 } else { 4.25 };
        let n = ((8.0 * len as f64 - 4.0 * sf + 28.0 + 16.0 * crc - 20.0 * ih) / (4.0 * (sf - 2.0 * de))).ceil().max(0.0);
        (f64::from(self.preamble) + base) * tsym + (8.0 + n * (cr + 4.0)) * tsym
    }

    fn cycles(&self, secs: f64) -> u64 { (secs * self.cpu_hz) as u64 }

    fn status(&self) -> u8 {
        let mode = match self.mode { Mode::StbyRc | Mode::Sleep => 2, Mode::StbyXosc => 3, Mode::Fs => 4, Mode::Rx => 5, Mode::Tx => 6 };
        let cmd = if self.irq & IRQ_RX_DONE != 0 { 2 } else if self.irq & IRQ_TX_DONE != 0 { 6 } else { 1 };
        (mode << 4) | (cmd << 1)
    }

    /// Bring the time-driven events up to `now`; true when DIO1's level may have changed.
    pub fn advance(&mut self, now: u64) -> bool {
        let before = self.dio1();
        if let Some(t) = self.tx_end { if now >= t { self.tx_end = None; self.irq |= IRQ_TX_DONE; self.mode = Mode::StbyRc; } }
        if let Some((t, _)) = &self.rx_done {
            if now >= *t {
                let (_, air) = self.rx_done.take().unwrap();
                let n = air.data.len().min(256);
                let start = self.rx_base;
                for (i, &b) in air.data.iter().take(n).enumerate() { self.buf[(start as usize + i) & 255] = b; }
                self.rx_len = n as u8; self.rx_start = start;
                self.pkt_rssi = air.rssi; self.pkt_snr = air.snr;
                self.irq |= IRQ_RX_DONE | IRQ_PREAMBLE | IRQ_SYNC_VALID | IRQ_HEADER_VALID;
                self.received += 1;
                if !self.rx_continuous { self.mode = Mode::StbyRc; self.rx_timeout = None; }
            }
        }
        if let Some(t) = self.rx_timeout { if now >= t && self.rx_done.is_none() { self.rx_timeout = None; self.irq |= IRQ_TIMEOUT; self.mode = Mode::StbyRc; } }
        if let Some(t) = self.cad_end { if now >= t { self.cad_end = None; self.irq |= IRQ_CAD_DONE; self.mode = Mode::StbyRc; } }
        self.dio1() != before
    }
    /// The next time something happens by itself (for the board's deadline).
    pub fn next_event(&self) -> Option<u64> {
        [self.tx_end, self.rx_timeout, self.rx_done.as_ref().map(|r| r.0), self.cad_end].into_iter().flatten().min()
    }
    pub fn dio1(&self) -> bool { self.irq & self.dio1_mask != 0 }
    /// When DIO1 will rise by itself next: the earliest coming event whose IRQ is routed to DIO1.
    pub fn dio1_rise_at(&self) -> Option<u64> {
        let m = self.dio1_mask;
        [(self.tx_end, IRQ_TX_DONE), (self.rx_done.as_ref().map(|r| r.0), IRQ_RX_DONE), (self.rx_timeout, IRQ_TIMEOUT), (self.cad_end, IRQ_CAD_DONE)]
            .into_iter().filter(|(_, bit)| m & bit != 0).filter_map(|(t, _)| t).min()
    }

    /// A packet from another radio, arriving now: heard when listening with the same settings.
    pub fn hear(&mut self, now: u64, air: Air) -> bool {
        if self.mode != Mode::Rx || self.packet_type != 1 || self.rx_done.is_some() { return false; }
        let close = (air.freq_hz as i64 - self.freq_hz as i64).abs() < i64::from(self.bw_hz()) / 2;
        if !close || air.sf != self.sf || air.bw_hz != self.bw_hz() || air.sync != self.sync_word() { return false; }
        let t = now + self.cycles(self.airtime(air.data.len()));
        self.rx_done = Some((t, air));
        true
    }

    /// Commands that only read (their answer is clocked out while they are sent; nothing to do at the end).
    fn reads(op: u8) -> bool { matches!(op, 0x1D | 0x1E | 0x12 | 0x13 | 0x14 | 0x15 | 0x17 | 0x11 | 0x10 | 0xC0) }
    /// CS low: a command begins.
    pub fn begin(&mut self) { self.cmd.clear(); }
    /// One byte clocked in (and the byte clocked out meanwhile), as RadioLib sends them: one SPI transfer a byte.
    pub fn byte(&mut self, now: u64, b: u8) -> u8 {
        self.cmd.push(b);
        let i = self.cmd.len() - 1;
        if Self::reads(self.cmd[0]) {
            let cmd = self.cmd.clone();
            return self.transaction(now, &cmd)[i];
        }
        self.advance(now);
        self.status()
    }
    /// CS high: the command takes effect.
    pub fn end(&mut self, now: u64) {
        let cmd = std::mem::take(&mut self.cmd);
        if let Some(&op) = cmd.first() { if !Self::reads(op) { self.transaction(now, &cmd); } }
    }

    /// One SPI command (a CS-low transaction): the bytes sent, and the bytes the radio answers with.
    pub fn transaction(&mut self, now: u64, tx: &[u8]) -> Vec<u8> {
        self.advance(now);
        let mut rx = vec![0u8; tx.len()];
        let Some(&op) = tx.first() else { return rx };
        let st = self.status();
        rx.iter_mut().for_each(|b| *b = st);
        let a = |i: usize| tx.get(i).copied().unwrap_or(0);
        let u16_at = |i: usize| (u16::from(a(i)) << 8) | u16::from(a(i + 1));
        let u24_at = |i: usize| (u32::from(a(i)) << 16) | (u32::from(a(i + 1)) << 8) | u32::from(a(i + 2));
        let reply = |out: &mut Vec<u8>, at: usize, bytes: &[u8]| { for (k, &b) in bytes.iter().enumerate() { if at + k < out.len() { out[at + k] = b; } } };
        match op {
            0x80 => { self.mode = if a(1) & 1 != 0 { Mode::StbyXosc } else { Mode::StbyRc }; self.tx_end = None; self.rx_timeout = None; self.rx_done = None; }
            0x84 => self.mode = Mode::Sleep,
            0xC1 => self.mode = Mode::Fs,
            0x83 => {                                                         // SetTx
                let n = if self.implicit { self.payload_len } else { self.payload_len } as usize;
                let data: Vec<u8> = (0..n).map(|i| self.buf[(self.tx_base as usize + i) & 255]).collect();
                self.mode = Mode::Tx;
                self.tx_end = Some(now + self.cycles(self.airtime(n)));
                let air = Air { data, freq_hz: self.freq_hz, sf: self.sf, bw_hz: self.bw_hz(), sync: self.sync_word(), rssi: -60, snr: 9.0 };
                self.sent.push((now, air));
            }
            0x82 => {                                                         // SetRx: timeout in 15.625 us steps
                let t = u24_at(1);
                self.mode = Mode::Rx;
                self.rx_continuous = t == 0xFF_FFFF;
                self.rx_timeout = if t == 0 || t == 0xFF_FFFF { None } else { Some(now + self.cycles(f64::from(t) * 15.625e-6)) };
            }
            0xC5 => { self.mode = Mode::Rx; self.cad_end = Some(now + self.cycles(2.0 * 2f64.powf(f64::from(self.sf)) / f64::from(self.bw_hz()))); }
            0x0D => { let addr = u16_at(1); for (i, &b) in tx.iter().skip(3).enumerate() { self.regs.insert(addr.wrapping_add(i as u16), b); } }
            0x1D => {                                                         // ReadRegister: addr, a status byte, data
                let addr = u16_at(1);
                for i in 4..tx.len() { rx[i] = *self.regs.get(&addr.wrapping_add((i - 4) as u16)).unwrap_or(&0); }
            }
            0x0E => { let off = a(1); for (i, &b) in tx.iter().skip(2).enumerate() { self.buf[(off as usize + i) & 255] = b; } }
            0x1E => { let off = a(1); for i in 3..tx.len() { rx[i] = self.buf[(off as usize + i - 3) & 255]; } }
            0x08 => { self.irq_mask = u16_at(1); self.dio1_mask = u16_at(3) & self.irq_mask; }
            0x12 => reply(&mut rx, 2, &self.irq.to_be_bytes()),
            0x02 => self.irq &= !u16_at(1),
            0x86 => self.freq_hz = (u64::from(u32::from_be_bytes([a(1), a(2), a(3), a(4)])) * 32_000_000) >> 25,
            0x8A => self.packet_type = a(1),
            0x11 => reply(&mut rx, 2, &[self.packet_type]),
            0x8E => self.power_dbm = a(1) as i8,
            0x8B => { self.sf = a(1); self.bw_code = a(2); self.cr = a(3); self.ldro = a(4); }
            0x8C => { self.preamble = u16_at(1); self.implicit = a(3) != 0; self.payload_len = a(4); self.crc = a(5) != 0; self.iq_inv = a(6) != 0; }
            0x8F => { self.tx_base = a(1); self.rx_base = a(2); }
            0x13 => reply(&mut rx, 2, &[self.rx_len, self.rx_start]),
            0x14 => {                                                         // GetPacketStatus: -RSSI*2, SNR*4, -signal RSSI*2
                let r = (-(self.pkt_rssi.clamp(-127, 0)) * 2) as u8;
                reply(&mut rx, 2, &[r, (self.pkt_snr * 4.0).round().clamp(-128.0, 127.0) as i8 as u8, r]);   // SNR in 0.25 dB
            }
            0x15 => reply(&mut rx, 2, &[(-(-110i16) * 2) as u8]),           // GetRssiInst: the noise floor, -110 dBm
            0x17 => reply(&mut rx, 2, &self.errors.to_be_bytes()),
            0x07 => self.errors = 0,
            0x10 => reply(&mut rx, 2, &[0, (self.received.min(255)) as u8, 0, 0, 0, 0]),
            // configuration with nothing to model: calibration, regulator, PA config, TCXO/RF switch on DIO2/3,
            // fallback mode, symbol timeout, stop-on-preamble, image calibration
            _ => {}
        }
        rx
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn cmd(r: &mut Sx1262, now: u64, b: &[u8]) -> Vec<u8> { r.transaction(now, b) }

    /// Two radios with RadioLib's usual settings: one sends, the other (listening) gets the bytes after the time
    /// on air, with RxDone on DIO1; a radio on another spreading factor hears nothing.
    #[test]
    fn sends_and_receives_with_matching_settings() {
        let setup = |r: &mut Sx1262| {
            cmd(r, 0, &[0x8A, 1]);                                       // LoRa
            cmd(r, 0, &[0x86, 0x36, 0x40, 0x00, 0x00]);                  // 868 MHz: 868e6 * 2^25 / 32e6 = 0x36400000
            cmd(r, 0, &[0x8B, 9, 0x04, 1, 0]);                           // SF9, 125 kHz, 4/5
            cmd(r, 0, &[0x8C, 0, 8, 0, 5, 1, 0]);                        // preamble 8, explicit, 5 bytes, CRC
            cmd(r, 0, &[0x8F, 0, 0]);
            cmd(r, 0, &[0x08, 0x02, 0x03, 0x02, 0x03, 0, 0, 0, 0]);       // TxDone | RxDone | Timeout on DIO1
        };
        let mut a = Sx1262::new(240.0);
        let mut b = Sx1262::new(240.0);
        let mut c = Sx1262::new(240.0);
        setup(&mut a); setup(&mut b); setup(&mut c);
        cmd(&mut c, 0, &[0x8B, 10, 0x04, 1, 0]);                          // SF10: deaf to SF9
        assert_eq!(a.freq_hz, 868_000_000);
        cmd(&mut b, 0, &[0x82, 0xFF, 0xFF, 0xFF]);                        // listen, continuous
        cmd(&mut c, 0, &[0x82, 0xFF, 0xFF, 0xFF]);
        cmd(&mut a, 0, &[0x0E, 0, b'h', b'e', b'l', b'l', b'o']);
        cmd(&mut a, 100, &[0x83, 0, 0, 0]);
        let (_, air) = a.sent.pop().unwrap();
        assert_eq!(air.data, b"hello");
        let toa = a.airtime(5);
        assert!((0.08..0.2).contains(&toa), "SF9/125k, 5 bytes: about 0.1 s on air ({toa})");
        assert!(b.hear(100, air.clone()) && !c.hear(100, air));
        assert!(!b.advance(100 + (toa * 0.5 * 240e6) as u64) && !b.dio1());   // not yet
        assert!(b.advance(100 + (toa * 1.01 * 240e6) as u64) && b.dio1());
        let irq = cmd(&mut b, 0, &[0x12, 0, 0, 0]);
        assert_eq!(u16::from_be_bytes([irq[2], irq[3]]) & IRQ_RX_DONE, IRQ_RX_DONE);
        let st = cmd(&mut b, 0, &[0x13, 0, 0, 0]);
        assert_eq!((st[2], st[3]), (5, 0));
        let data = cmd(&mut b, 0, &[0x1E, 0, 0, 0, 0, 0, 0, 0]);
        assert_eq!(&data[3..8], b"hello");
        cmd(&mut b, 0, &[0x02, 0xFF, 0xFF]);
        assert!(!b.dio1());
        assert!(a.advance(100 + (toa * 1.01 * 240e6) as u64) && a.irq & IRQ_TX_DONE != 0 && a.mode == Mode::StbyRc);
        // a receive with a timeout and nothing on the air: Timeout
        cmd(&mut c, 0, &[0x82, 0x00, 0x10, 0x00]);                        // 4096 * 15.625 us = 64 ms
        assert!(c.advance((0.07 * 240e6) as u64) && c.irq & IRQ_TIMEOUT != 0);
    }
}
