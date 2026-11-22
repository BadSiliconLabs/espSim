//! An SD card in SPI mode, backed by an image file (espSim addition).
//!
//! Byte-stream model: every byte the master clocks in produces the byte the card drives on MISO.
//! Commands are 6-byte frames (0x40 | index, 32-bit argument, CRC7); responses follow after one
//! filler byte. Modelled: CMD0, CMD8, CMD9/CMD10 (CSD v2 / CID data blocks), CMD12, CMD13, CMD16,
//! CMD17/CMD18 (single and multiple block read, data token 0xFE, CRC16), CMD24/CMD25 (single and
//! multiple block write, tokens 0xFE / 0xFC / 0xFD stop, data response 0x05, busy), CMD55 +
//! ACMD41 / ACMD13 / ACMD23, CMD58 (OCR: SDHC, block addressing), CMD59 (CRC on/off). The card is
//! SDHC whatever the image size; writes go straight to the file.
use std::collections::VecDeque;
use std::fs::File;
use std::io::{Read, Seek, SeekFrom, Write};

pub fn crc16(data: &[u8]) -> u16 {
    let mut crc: u16 = 0;
    for &b in data {
        crc ^= (b as u16) << 8;
        for _ in 0..8 { crc = if crc & 0x8000 != 0 { (crc << 1) ^ 0x1021 } else { crc << 1 }; }
    }
    crc
}

fn crc7(data: &[u8]) -> u8 {
    let mut crc: u8 = 0;
    for &b in data {
        let mut d = b;
        for _ in 0..8 {
            crc <<= 1;
            if (d ^ crc) & 0x80 != 0 { crc ^= 0x09; }
            d <<= 1;
        }
    }
    (crc << 1) | 1
}

#[derive(Clone, Copy, PartialEq, Debug)]
enum Rx { Cmd, WriteToken { multi: bool }, WriteData { multi: bool } }

pub struct SdCard {
    /// espSim fault: every block write fails (a worn-out or write-protected card)
    pub write_fail: bool,
    file: Option<File>,
    pub blocks: u64,
    pub path: String,
    idle: bool,
    app_cmd: bool,
    cmd: Vec<u8>,
    out: VecDeque<u8>,
    rx: Rx,
    wbuf: Vec<u8>,
    waddr: u64,
    /// multiple block read in progress: the next block to send
    reading: Option<u64>,
    pub reads: u64,
    pub writes: u64,
    pub error: Option<String>,
}

impl SdCard {
    pub fn open(path: &str) -> Self {
        let (file, blocks, error) = match std::fs::OpenOptions::new().read(true).write(true).open(path) {
            Ok(f) => { let n = f.metadata().map(|m| m.len()).unwrap_or(0) / 512; (Some(f), n, None) }
            Err(e) => (None, 0, Some(format!("{path}: {e}"))),
        };
        if let Some(e) = &error { eprintln!("[sdcard] {e}"); }
        SdCard { write_fail: false, file, blocks, path: path.to_string(), idle: true, app_cmd: false, cmd: Vec::new(), out: VecDeque::new(), rx: Rx::Cmd,
                 wbuf: Vec::new(), waddr: 0, reading: None, reads: 0, writes: 0, error }
    }
    pub fn present(&self) -> bool { self.file.is_some() }

    /// The card is deselected: an unfinished command is dropped (the stream state stays).
    pub fn deselect(&mut self) { self.cmd.clear(); }

    pub fn xfer(&mut self, b: u8) -> u8 {
        if self.file.is_none() { return 0xff; }
        let out = self.out.pop_front().unwrap_or(0xff);
        match self.rx {
            Rx::Cmd => {
                if self.cmd.is_empty() {
                    if b & 0xc0 == 0x40 { self.cmd.push(b); }
                } else {
                    self.cmd.push(b);
                    if self.cmd.len() == 6 { let c = std::mem::take(&mut self.cmd); self.command(&c); }
                }
                if self.out.is_empty() { if let Some(next) = self.reading { self.queue_block(next); self.reading = Some(next + 1); } }
            }
            Rx::WriteToken { multi } => match b {
                0xfe | 0xfc => { self.rx = Rx::WriteData { multi }; self.wbuf.clear(); }
                0xfd if multi => { self.rx = Rx::Cmd; self.out.extend([0xff, 0x00, 0x00, 0xff]); }      // stop: busy, then ready
                _ => {}
            },
            Rx::WriteData { multi } => {
                self.wbuf.push(b);
                if self.wbuf.len() == 514 {
                    let data: Vec<u8> = self.wbuf[..512].to_vec();
                    let ok = self.write_block(self.waddr, &data);
                    self.waddr += 1;
                    self.out.extend([if ok { 0x05 } else { 0x0d }, 0x00, 0x00, 0x00, 0xff]);
                    self.rx = if multi { Rx::WriteToken { multi } } else { Rx::Cmd };
                }
            }
        }
        out
    }

    fn r1(&self) -> u8 { self.idle as u8 }

    fn command(&mut self, c: &[u8]) {
        let idx = c[0] & 0x3f;
        let arg = u32::from_be_bytes([c[1], c[2], c[3], c[4]]);
        let app = std::mem::take(&mut self.app_cmd);
        self.out.clear();
        self.out.push_back(0xff);                     // NCR: one filler byte before the response
        match (app, idx) {
            (_, 0) => { self.idle = true; self.reading = None; self.out.push_back(0x01); }
            (_, 8) => { self.out.extend([self.r1(), 0x00, 0x00, (arg >> 8) as u8 & 0x0f, arg as u8]); }
            (_, 9) => { let csd = self.csd(); self.out.push_back(self.r1()); self.queue_data(&csd); }
            (_, 10) => { let cid = self.cid(); self.out.push_back(self.r1()); self.queue_data(&cid); }
            (_, 12) => { self.reading = None; self.out.extend([0xff, 0x00, 0x00, 0xff]); }
            (true, 13) => { self.out.extend([self.r1(), 0x00]); self.queue_data(&[0u8; 64]); }
            (_, 13) => { self.out.extend([self.r1(), 0x00]); }
            (_, 16) | (_, 59) | (true, 23) | (true, 42) => self.out.push_back(self.r1()),
            // SCR: SD 3.0, 1- and 4-bit bus, CMD23 support
            (true, 51) => { self.out.push_back(self.r1()); self.queue_data(&[0x02, 0x35, 0x80, 0x03, 0, 0, 0, 0]); }
            (true, 22) => { let n = (self.writes as u32).to_be_bytes(); self.out.push_back(self.r1()); self.queue_data(&n); }
            (_, 17) => { self.out.push_back(self.r1()); self.queue_block(arg as u64); }
            (_, 18) => { self.out.push_back(self.r1()); self.queue_block(arg as u64); self.reading = Some(arg as u64 + 1); }
            (_, 24) | (_, 25) => { self.out.push_back(self.r1()); self.waddr = arg as u64; self.rx = Rx::WriteToken { multi: idx == 25 }; }
            (_, 55) => { self.app_cmd = true; self.out.push_back(self.r1()); }
            (true, 41) => { self.idle = false; self.out.push_back(0x00); }
            (_, 1) => { self.idle = false; self.out.push_back(0x00); }
            (_, 58) => { self.out.extend([self.r1(), 0xc0, 0xff, 0x80, 0x00]); }    // powered up, SDHC, 2.7-3.6 V
            _ => self.out.push_back(self.r1() | 0x04),                            // illegal command
        }
    }

    fn queue_data(&mut self, data: &[u8]) {
        self.out.push_back(0xff);
        self.out.push_back(0xfe);
        self.out.extend(data.iter().copied());
        let c = crc16(data);
        self.out.extend([(c >> 8) as u8, c as u8]);
    }

    fn queue_block(&mut self, block: u64) {
        let mut buf = vec![0u8; 512];
        if block >= self.blocks {
            self.out.push_back(0x08);                 // data error token: out of range
            self.reading = None;
            return;
        }
        if let Some(f) = &mut self.file {
            if f.seek(SeekFrom::Start(block * 512)).is_ok() { let _ = f.read_exact(&mut buf); }
        }
        self.reads += 1;
        self.queue_data(&buf);
    }

    fn write_block(&mut self, block: u64, data: &[u8]) -> bool {
        if block >= self.blocks || self.write_fail { return false; }
        let Some(f) = &mut self.file else { return false };
        let ok = f.seek(SeekFrom::Start(block * 512)).is_ok() && f.write_all(data).is_ok();
        if ok { self.writes += 1; }
        ok
    }

    fn csd(&self) -> [u8; 16] {
        let c_size = (self.blocks / 1024).saturating_sub(1).min(0x3f_ffff) as u32;
        let mut csd = [0x40, 0x0e, 0x00, 0x32, 0x5b, 0x59, 0x00, (c_size >> 16) as u8 & 0x3f, (c_size >> 8) as u8, c_size as u8,
                       0x7f, 0x80, 0x0a, 0x40, 0x00, 0];
        csd[15] = crc7(&csd[..15]);
        csd
    }

    fn cid(&self) -> [u8; 16] {
        let mut cid = [0x03, b'S', b'D', b'E', b'S', b'P', b'S', b'M', 0x10, 0x12, 0x34, 0x56, 0x78, 0x01, 0x6a, 0];
        cid[15] = crc7(&cid[..15]);
        cid
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    fn cmd(c: &mut SdCard, idx: u8, arg: u32) -> Vec<u8> {
        let a = arg.to_be_bytes();
        let mut out: Vec<u8> = [0x40 | idx, a[0], a[1], a[2], a[3], 0x95].iter().map(|&b| c.xfer(b)).collect();
        out.extend((0..8).map(|_| c.xfer(0xff)));
        out
    }
    fn image(blocks: usize) -> String {
        let p = std::env::temp_dir().join(format!("espsim-sd-{}-{blocks}.img", std::process::id()));
        let mut data = vec![0u8; blocks * 512];
        data[512 + 7] = 0x5a;
        std::fs::write(&p, data).unwrap();
        p.to_string_lossy().into_owned()
    }
    #[test]
    fn init_read_and_write_a_block() {
        let mut c = SdCard::open(&image(2048));
        assert!(cmd(&mut c, 0, 0).contains(&0x01));
        let r = cmd(&mut c, 8, 0x1aa);
        assert!(r.windows(2).any(|w| w == [0x01, 0xaa]));
        cmd(&mut c, 55, 0);
        assert!(cmd(&mut c, 41, 0x4000_0000).contains(&0x00));
        // read block 1
        let a = 1u32.to_be_bytes();
        for b in [0x51, a[0], a[1], a[2], a[3], 0xff] { c.xfer(b); }
        let mut got = Vec::new();
        for _ in 0..600 { got.push(c.xfer(0xff)); }
        let start = got.iter().position(|&b| b == 0xfe).unwrap() + 1;
        assert_eq!(got[start + 7], 0x5a);
        assert_eq!(u16::from_be_bytes([got[start + 512], got[start + 513]]), crc16(&got[start..start + 512]));
        // write block 2
        let a = 2u32.to_be_bytes();
        for b in [0x58, a[0], a[1], a[2], a[3], 0xff] { c.xfer(b); }
        for _ in 0..3 { c.xfer(0xff); }
        c.xfer(0xfe);
        for i in 0..512 { c.xfer(i as u8); }
        c.xfer(0); c.xfer(0);
        let resp: Vec<u8> = (0..6).map(|_| c.xfer(0xff)).collect();
        assert_eq!(resp[0] & 0x1f, 0x05);
        assert_eq!(c.writes, 1);
        let data = std::fs::read(&c.path).unwrap();
        assert_eq!(data[1024 + 3], 3);
    }
}
