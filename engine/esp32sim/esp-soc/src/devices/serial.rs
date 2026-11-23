//! Devices on a UART: a board feeds them the bytes the chip transmits and sends what they answer
//! back at the line's own pace (10 bit times per byte), so the chip's 128-byte RX FIFO sees
//! characters arrive the way a real wire delivers them.
use std::collections::VecDeque;
use std::fmt::Write as _;
use crate::json::Json;

/// A serial device. Times are seconds since the simulation started.
pub trait SerialDevice: Send {
    /// a byte from the chip
    fn receive(&mut self, now: f64, byte: u8);
    /// bytes the device has to send by `now`, appended to `out`
    fn poll(&mut self, now: f64, out: &mut Vec<u8>);
    /// the part's state for the host: the inside of a JSON object, without braces
    fn state(&self) -> String;
    /// a control change from the host (sliders, buttons)
    fn input(&mut self, msg: &Json);
    /// its RESET line pulled low by the chip; `boot`: its BOOT line held low too (it starts in its bootloader)
    fn reset(&mut self, _now: f64, _boot: bool) {}
}

/// The wire between a device and the chip: what is waiting to go out and when the line is free.
pub struct SerialLine {
    pub dev: Box<dyn SerialDevice>,
    /// the device's RX = a chip TX pin; the device's TX = a chip RX pin
    pub rx: Option<u8>,
    pub tx: Option<u8>,
    pub baud: u32,
    queue: VecDeque<u8>,
    next_free: u64,
    pub bytes_in: u64,
    pub bytes_out: u64,
}

impl SerialLine {
    /// the device was reset: nothing more of what it was sending goes out
    pub fn reset(&mut self, now: f64, boot: bool) { self.queue.clear(); self.dev.reset(now, boot); }

    pub fn new(dev: Box<dyn SerialDevice>, rx: Option<u8>, tx: Option<u8>, baud: u32) -> Self {
        Self { dev, rx, tx, baud: baud.max(300), queue: VecDeque::new(), next_free: 0, bytes_in: 0, bytes_out: 0 }
    }
    /// a byte the chip sent (on any pin; the caller checks it is ours)
    pub fn from_chip(&mut self, now: f64, byte: u8) { self.bytes_in += 1; self.dev.receive(now, byte); }
    /// the characters that have finished arriving at the chip by `cycle` (`cpu`: cycles per microsecond)
    pub fn to_chip(&mut self, cycle: u64, cpu: f64) -> Vec<u8> {
        let now = cycle as f64 / (cpu * 1e6);
        let mut fresh = Vec::new();
        self.dev.poll(now, &mut fresh);
        if self.queue.is_empty() && !fresh.is_empty() { self.next_free = self.next_free.max(cycle); }   // the line was idle
        self.queue.extend(fresh);
        let char_cycles = ((cpu * 1e6) * 10.0 / self.baud as f64).max(1.0) as u64;
        let mut out = Vec::new();
        while !self.queue.is_empty() && self.next_free + char_cycles <= cycle {
            self.next_free += char_cycles;
            out.push(self.queue.pop_front().unwrap());
        }
        self.bytes_out += out.len() as u64;
        out
    }
    pub fn state(&self) -> String {
        let inner = self.dev.state();
        format!("{{{}{}\"bytes_in\":{},\"bytes_out\":{},\"baud\":{}}}", inner, if inner.is_empty() { "" } else { "," }, self.bytes_in, self.bytes_out, self.baud)
    }
}

// ---------------------------------------------------------------- GPS (NMEA 0183)

/// A GPS module such as the u-blox NEO-6M: NMEA sentences once a second (GGA, GSA, GSV, RMC, VTG).
/// It stands still at `lat`/`lon`, or drives along `route` at `speed` km/h, round and round.
/// `fix` false sends empty sentences, as a module does before it has satellites.
pub struct Gps {
    pub lat: f64,
    pub lon: f64,
    pub alt: f64,
    pub speed_kmh: f64,
    pub course: f64,
    pub sats: u32,
    pub fix: bool,
    pub route: Vec<(f64, f64)>,
    leg: usize,
    leg_pos: f64,
    /// UTC seconds since 1970 at simulation time 0
    epoch: f64,
    next_fix: f64,
    last_move: f64,
    pub sentences: u64,
    line: Vec<u8>,
    pub commands: u64,
}

fn haversine_m(a: (f64, f64), b: (f64, f64)) -> f64 {
    let (la1, la2) = (a.0.to_radians(), b.0.to_radians());
    let (dla, dlo) = (la2 - la1, (b.1 - a.1).to_radians());
    let h = (dla / 2.0).sin().powi(2) + la1.cos() * la2.cos() * (dlo / 2.0).sin().powi(2);
    2.0 * 6_371_000.0 * h.sqrt().asin()
}
fn bearing(a: (f64, f64), b: (f64, f64)) -> f64 {
    let (la1, la2, dlo) = (a.0.to_radians(), b.0.to_radians(), (b.1 - a.1).to_radians());
    let y = dlo.sin() * la2.cos();
    let x = la1.cos() * la2.sin() - la1.sin() * la2.cos() * dlo.cos();
    (y.atan2(x).to_degrees() + 360.0) % 360.0
}

/// days since 1970-01-01 -> (year, month, day)
fn civil(days: i64) -> (i64, u32, u32) {
    let z = days + 719_468;
    let era = z.div_euclid(146_097);
    let doe = z - era * 146_097;
    let yoe = (doe - doe / 1460 + doe / 36_524 - doe / 146_096) / 365;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let d = (doy - (153 * mp + 2) / 5 + 1) as u32;
    let m = if mp < 10 { mp + 3 } else { mp - 9 } as u32;
    (yoe + era * 400 + if m <= 2 { 1 } else { 0 }, m, d)
}

fn nmea(body: &str) -> String {
    let sum = body.bytes().fold(0u8, |a, b| a ^ b);
    format!("${body}*{sum:02X}\r\n")
}

impl Gps {
    pub fn new(p: &Json) -> Self {
        let f = |k: &str, d: f64| p.get(k).and_then(Json::as_f64).unwrap_or(d);
        let route: Vec<(f64, f64)> = p.get("route").and_then(Json::as_arr).map(|a| a.iter().filter_map(|pt| {
            let v = pt.as_arr()?; Some((v.first()?.as_f64()?, v.get(1)?.as_f64()?))
        }).collect()).unwrap_or_default();
        let epoch = match p.get("utc").and_then(Json::as_f64) {
            Some(t) if t > 0.0 => t,
            _ => std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map(|d| d.as_secs_f64()).unwrap_or(0.0),
        };
        let (lat, lon) = route.first().copied().unwrap_or((f("lat", 45.4642), f("lon", 9.19)));
        Self { lat, lon, alt: f("alt", 120.0), speed_kmh: f("speed", 0.0), course: 0.0, sats: f("sats", 9.0) as u32,
               fix: match p.get("fix") { Some(Json::Bool(b)) => *b, Some(v) => v.as_f64().map_or(true, |x| x >= 0.5), None => true }, route, leg: 0, leg_pos: 0.0,
               epoch, next_fix: 1.0, last_move: 0.0, sentences: 0, line: Vec::new(), commands: 0 }
    }

    fn travel(&mut self, now: f64) {
        let dt = (now - self.last_move).max(0.0);
        self.last_move = now;
        if self.route.len() < 2 || self.speed_kmh <= 0.0 { return; }
        let mut left = self.speed_kmh / 3.6 * dt;
        for _ in 0..1000 {
            let a = self.route[self.leg];
            let b = self.route[(self.leg + 1) % self.route.len()];
            let len = haversine_m(a, b).max(0.01);
            if self.leg_pos + left < len {
                self.leg_pos += left;
                let k = self.leg_pos / len;
                self.lat = a.0 + (b.0 - a.0) * k;
                self.lon = a.1 + (b.1 - a.1) * k;
                self.course = bearing(a, b);
                return;
            }
            left -= len - self.leg_pos;
            self.leg_pos = 0.0;
            self.leg = (self.leg + 1) % self.route.len();
        }
    }

    fn sentences(&self, now: f64) -> String {
        let t = self.epoch + now;
        let secs = t.floor() as i64;
        let (y, mo, d) = civil(secs.div_euclid(86_400));
        let sod = secs.rem_euclid(86_400);
        let hms = format!("{:02}{:02}{:02}.00", sod / 3600, sod / 60 % 60, sod % 60);
        let date = format!("{:02}{:02}{:02}", d, mo, y % 100);
        let ll = |v: f64, pos: char, neg: char, w: usize| {
            let a = v.abs();
            let deg = a.floor();
            format!("{:0w$}{:08.5},{}", deg as i64, (a - deg) * 60.0, if v >= 0.0 { pos } else { neg }, w = w)
        };
        let knots = self.speed_kmh / 1.852;
        let mut s = String::new();
        if self.fix {
            let (la, lo) = (ll(self.lat, 'N', 'S', 2), ll(self.lon, 'E', 'W', 3));
            s += &nmea(&format!("GPRMC,{hms},A,{la},{lo},{knots:.2},{:.2},{date},,,A", self.course));
            s += &nmea(&format!("GPVTG,{:.2},T,,M,{knots:.2},N,{:.2},K,A", self.course, self.speed_kmh));
            s += &nmea(&format!("GPGGA,{hms},{la},{lo},1,{:02},0.9,{:.1},M,47.0,M,,", self.sats, self.alt));
            let ids: Vec<String> = (0..12).map(|i| if i < self.sats { format!("{:02}", 2 + i * 3) } else { String::new() }).collect();
            s += &nmea(&format!("GPGSA,A,3,{},1.6,0.9,1.3", ids.join(",")));
        } else {
            s += &nmea(&format!("GPRMC,{hms},V,,,,,,,{date},,,N"));
            s += &nmea("GPVTG,,,,,,,,,N");
            s += &nmea(&format!("GPGGA,{hms},,,,,0,00,99.99,,,,,,"));
            s += &nmea("GPGSA,A,1,,,,,,,,,,,,,99.99,99.99,99.99");
        }
        // satellites in view, four per sentence: number, elevation, azimuth, SNR
        let n = if self.fix { self.sats.max(1) } else { 0 };
        let pages = n.div_ceil(4).max(1);
        for page in 0..pages {
            let mut body = format!("GPGSV,{pages},{},{:02}", page + 1, n);
            for i in page * 4..((page + 1) * 4).min(n) {
                let _ = write!(body, ",{:02},{:02},{:03},{:02}", 2 + i * 3, 15 + (i * 17) % 70, (i * 47) % 360, 25 + (i * 7) % 20);
            }
            s += &nmea(&body);
        }
        s
    }
}

impl SerialDevice for Gps {
    fn receive(&mut self, _now: f64, byte: u8) {
        // configuration sentences ($PMTK..., $PUBX...) are taken and ignored, like a module that keeps its defaults
        if byte == b'\n' { if self.line.starts_with(b"$") { self.commands += 1; } self.line.clear(); }
        else if self.line.len() < 120 { self.line.push(byte); }
    }
    fn poll(&mut self, now: f64, out: &mut Vec<u8>) {
        while now >= self.next_fix {
            self.travel(self.next_fix);
            out.extend_from_slice(self.sentences(self.next_fix).as_bytes());
            self.sentences += 1;
            self.next_fix += 1.0;
        }
    }
    fn state(&self) -> String {
        format!("\"lat\":{:.6},\"lon\":{:.6},\"alt\":{:.1},\"speed\":{:.1},\"course\":{:.1},\"sats\":{},\"fix\":{},\"fixes\":{}",
                self.lat, self.lon, self.alt, self.speed_kmh, self.course, self.sats, self.fix, self.sentences)
    }
    fn input(&mut self, msg: &Json) {
        let f = |k: &str| msg.get(k).and_then(Json::as_f64);
        if let Some(v) = f("lat") { self.lat = v.clamp(-90.0, 90.0); self.route.clear(); }
        if let Some(v) = f("lon") { self.lon = v.clamp(-180.0, 180.0); self.route.clear(); }
        if let Some(v) = f("alt") { self.alt = v; }
        if let Some(v) = f("speed") { self.speed_kmh = v.max(0.0); }
        if let Some(v) = f("sats") { self.sats = v.clamp(0.0, 12.0) as u32; }
        match msg.get("fix") { Some(Json::Bool(b)) => self.fix = *b, Some(v) => if let Some(x) = v.as_f64() { self.fix = x >= 0.5; }, None => {} }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::json::parse_json;

    #[test]
    fn gps_sends_valid_nmea_once_a_second() {
        let mut g = Gps::new(&parse_json(r#"{"lat": 45.5, "lon": -9.25, "utc": 1767225600}"#).unwrap());   // 2026-01-01 00:00:00
        let mut out = Vec::new();
        g.poll(0.5, &mut out);
        assert!(out.is_empty());
        g.poll(1.0, &mut out);
        let text = String::from_utf8(out).unwrap();
        let rmc = text.lines().find(|l| l.starts_with("$GPRMC")).unwrap();
        assert_eq!(rmc.split(',').nth(1), Some("000001.00"));
        assert!(rmc.contains(",A,4530.00000,N,00915.00000,W,"), "{rmc}");
        assert!(rmc.contains(",010126,"), "{rmc}");
        for l in text.lines() {
            let (body, sum) = l[1..].split_once('*').unwrap();
            assert_eq!(u8::from_str_radix(sum, 16).unwrap(), body.bytes().fold(0, |a, b| a ^ b), "{l}");
        }
    }

    #[test]
    fn gps_drives_along_its_route() {
        let mut g = Gps::new(&parse_json(r#"{"route": [[45.0, 9.0], [45.0, 9.01]], "speed": 36}"#).unwrap());
        let mut out = Vec::new();
        g.poll(10.0, &mut out);                            // 10 m/s for 10 s: 100 m east
        assert!((haversine_m((45.0, 9.0), (g.lat, g.lon)) - 100.0).abs() < 1.0);
        assert!((g.course - 90.0).abs() < 0.1);
    }

    #[test]
    fn a_line_paces_bytes_at_the_baud_rate() {
        struct Burst;
        impl SerialDevice for Burst {
            fn receive(&mut self, _: f64, _: u8) {}
            fn poll(&mut self, now: f64, out: &mut Vec<u8>) { if now == 0.0 { out.extend_from_slice(&[0u8; 50]); } }
            fn state(&self) -> String { String::new() }
            fn input(&mut self, _: &Json) {}
        }
        let mut line = SerialLine::new(Box::new(Burst), None, Some(4), 9600);
        let cpu = 240.0;                                   // cycles per microsecond
        assert!(line.to_chip(0, cpu).is_empty());
        let per_char = (cpu * 1e6 * 10.0 / 9600.0) as u64;
        assert_eq!(line.to_chip(per_char * 10, cpu).len(), 10);
        assert_eq!(line.to_chip(per_char * 1000, cpu).len(), 40);
    }
}
