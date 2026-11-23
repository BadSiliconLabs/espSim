//! A Meshtastic radio as a companion on a UART: what a Heltec WiFi LoRa 32 V3 running Meshtastic
//! with the Serial module in PROTO mode looks like from the other end of the wire. It speaks the
//! client API (0x94 0xC3, a 16-bit length, then a protobuf `FromRadio` / `ToRadio`), and stands in
//! for a small mesh of made-up nodes that send messages, positions and telemetry, answer direct
//! messages and acknowledge what the client sends.
//!
//! Field numbers are from meshtastic/protobufs (mesh.proto, portnums.proto, telemetry.proto,
//! channel.proto). Only what a client needs is encoded.
use super::serial::SerialDevice;
use crate::json::Json;
use std::collections::VecDeque;

// ---------------------------------------------------------------- protobuf, by hand
#[derive(Default, Clone)]
pub struct Pb(pub Vec<u8>);
impl Pb {
    fn varint(&mut self, mut v: u64) { loop { let b = (v & 0x7f) as u8; v >>= 7; if v == 0 { self.0.push(b); break; } self.0.push(b | 0x80); } }
    fn key(&mut self, field: u32, wt: u8) { self.varint(((field as u64) << 3) | wt as u64); }
    pub fn uint(mut self, field: u32, v: u64) -> Self { self.key(field, 0); self.varint(v); self }
    pub fn sint(mut self, field: u32, v: i64) -> Self { self.key(field, 0); self.varint(v as u64); self }   // int32: two's complement, 10 bytes if negative
    pub fn fixed32(mut self, field: u32, v: u32) -> Self { self.key(field, 5); self.0.extend_from_slice(&v.to_le_bytes()); self }
    pub fn float(self, field: u32, v: f32) -> Self { self.fixed32(field, v.to_bits()) }
    pub fn bytes(mut self, field: u32, b: &[u8]) -> Self { self.key(field, 2); self.varint(b.len() as u64); self.0.extend_from_slice(b); self }
    pub fn str(self, field: u32, s: &str) -> Self { self.bytes(field, s.as_bytes()) }
    pub fn msg(self, field: u32, m: Pb) -> Self { self.bytes(field, &m.0) }
}

/// one decoded field: number and value (varint / fixed as u64, length-delimited as bytes)
#[derive(Debug, Clone)]
pub enum Val { Int(u64), Bytes(Vec<u8>) }
pub fn parse(mut b: &[u8]) -> Vec<(u32, Val)> {
    fn varint(b: &mut &[u8]) -> Option<u64> {
        let mut v = 0u64;
        for i in 0..10 { let (&x, rest) = b.split_first()?; *b = rest; v |= ((x & 0x7f) as u64) << (7 * i); if x & 0x80 == 0 { return Some(v); } }
        None
    }
    let mut out = Vec::new();
    while !b.is_empty() {
        let Some(k) = varint(&mut b) else { break };
        let (field, wt) = ((k >> 3) as u32, (k & 7) as u8);
        let v = match wt {
            0 => match varint(&mut b) { Some(v) => Val::Int(v), None => break },
            1 => { if b.len() < 8 { break; } let v = u64::from_le_bytes(b[..8].try_into().unwrap()); b = &b[8..]; Val::Int(v) }
            5 => { if b.len() < 4 { break; } let v = u32::from_le_bytes(b[..4].try_into().unwrap()) as u64; b = &b[4..]; Val::Int(v) }
            2 => { let Some(n) = varint(&mut b) else { break }; let n = n as usize; if b.len() < n { break; } let v = b[..n].to_vec(); b = &b[n..]; Val::Bytes(v) }
            _ => break,
        };
        out.push((field, v));
    }
    out
}
fn get_int(f: &[(u32, Val)], n: u32) -> Option<u64> { f.iter().find_map(|(k, v)| match v { Val::Int(x) if *k == n => Some(*x), _ => None }) }
fn get_bytes(f: &[(u32, Val)], n: u32) -> Option<&[u8]> { f.iter().find_map(|(k, v)| match v { Val::Bytes(x) if *k == n => Some(x.as_slice()), _ => None }) }

pub const PORT_TEXT: u64 = 1;
pub const PORT_POSITION: u64 = 3;
pub const PORT_NODEINFO: u64 = 4;
pub const PORT_ROUTING: u64 = 5;
pub const PORT_TELEMETRY: u64 = 67;
pub const BROADCAST: u32 = 0xffff_ffff;
const HW_HELTEC_V3: u64 = 43;

pub fn frame(payload: &[u8]) -> Vec<u8> {
    let mut v = vec![0x94, 0xc3, (payload.len() >> 8) as u8, payload.len() as u8];
    v.extend_from_slice(payload);
    v
}

// ---------------------------------------------------------------- the mesh
#[derive(Clone)]
pub struct Node { pub num: u32, pub long: String, pub short: String, pub lat: f64, pub lon: f64, pub alt: i32,
                  pub snr: f32, pub hops: u32, pub battery: u32, pub voltage: f32, pub last_heard: f64 }

struct Event { at: f64, what: Ev }
enum Ev { Text { from: u32, to: u32, text: String }, Position(u32), Telemetry(u32), Ack { id: u32, from: u32 } }

pub struct Companion {
    pub me: Node,
    pub nodes: Vec<Node>,
    pub channel: String,
    pub connected: bool,
    rx: Vec<u8>,
    out: Vec<u8>,
    events: Vec<Event>,
    next_chatter: f64,
    chatter_every: f64,
    line_no: usize,
    next_id: u32,
    pending_text: VecDeque<(u32, String)>,
    pub epoch: f64,
    pub configs: u64,
    pub sent: u64,
    pub received: u64,
    pub last_text: String,
    now: f64,
    /// espSim: restarts through its RESET line, and whether it is sitting in its bootloader
    pub resets: u64,
    pub bootloader: bool,
    quiet_until: f64,
}

const CHATTER: [(usize, &str); 8] = [
    (0, "Relay up, battery good"),
    (1, "Anyone copy? Testing from base camp"),
    (2, "On the move, heading north"),
    (3, "Temp 14 C, wind 12 km/h"),
    (1, "Coffee is ready at base"),
    (0, "Heard 6 nodes in the last hour"),
    (2, "Stopping for lunch at the bridge"),
    (3, "Rain expected after 18:00"),
];

impl Companion {
    pub fn new(p: &Json) -> Self {
        let f = |k: &str, d: f64| p.get(k).and_then(Json::as_f64).unwrap_or(d);
        let (lat, lon) = (f("lat", 45.4642), f("lon", 9.19));
        let n = |num: u32, long: &str, short: &str, dlat: f64, dlon: f64, snr: f32, hops: u32, bat: u32| Node {
            num, long: long.into(), short: short.into(), lat: lat + dlat, lon: lon + dlon, alt: 150, snr, hops, battery: bat,
            voltage: 3.3 + bat as f32 / 100.0 * 0.9, last_heard: 0.0 };
        let me = Node { num: 0x1a2b_3c4d, long: p.str_or("name", "espOS companion").into(), short: "ESPO".into(), lat, lon, alt: 120,
                        snr: 0.0, hops: 0, battery: 90, voltage: 4.05, last_heard: 0.0 };
        let nodes = vec![
            n(0x0a11_0001, "Hilltop relay", "HTR1", 0.021, 0.034, 9.5, 0, 100),
            n(0x0a11_0002, "Base camp", "BASE", -0.012, 0.008, 6.25, 1, 76),
            n(0x0a11_0003, "Mobile 7", "MOB7", 0.004, -0.027, -3.5, 2, 41),
            n(0x0a11_0004, "Weather station", "WX01", 0.033, -0.011, 2.0, 1, 88),
        ];
        let epoch = match p.get("utc").and_then(Json::as_f64) {
            Some(t) if t > 0.0 => t,
            _ => std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map(|d| d.as_secs_f64()).unwrap_or(0.0),
        };
        Self { me, nodes, channel: p.str_or("channel", "LongFast").into(), connected: false, rx: Vec::new(), out: Vec::new(),
               events: Vec::new(), next_chatter: f("chatter_first", 20.0), chatter_every: f("chatter", 45.0), line_no: 0,
               next_id: 0x5000_0000, pending_text: VecDeque::new(), epoch, configs: 0, sent: 0, received: 0, last_text: String::new(), now: 0.0,
               resets: 0, bootloader: false, quiet_until: 0.0 }
    }

    fn id(&mut self) -> u32 { self.next_id = self.next_id.wrapping_add(7); self.next_id }
    fn ts(&self, at: f64) -> u32 { (self.epoch + at) as u32 }
    fn send(&mut self, from_radio: Pb) { let b = frame(&from_radio.0); self.out.extend_from_slice(&b); }
    fn from_radio(&mut self, body: Pb) -> Pb { let id = self.id(); Pb::default().uint(1, id as u64).append(body) }

    fn user(n: &Node) -> Pb {
        Pb::default().str(1, &format!("!{:08x}", n.num)).str(2, &n.long).str(3, &n.short).uint(5, HW_HELTEC_V3)
    }
    fn position(&self, n: &Node, at: f64) -> Pb {
        Pb::default().fixed32(1, (n.lat * 1e7).round() as i32 as u32).fixed32(2, (n.lon * 1e7).round() as i32 as u32)
            .sint(3, n.alt as i64).fixed32(4, self.ts(at))
    }
    fn metrics(n: &Node, at: f64) -> Pb {
        Pb::default().uint(1, n.battery as u64).float(2, n.voltage).float(3, 4.5).float(4, 0.8).uint(5, at as u64 + 3600)
    }
    fn node_info(&self, n: &Node, at: f64, me: bool) -> Pb {
        let mut p = Pb::default().uint(1, n.num as u64).msg(2, Self::user(n)).msg(3, self.position(n, at))
            .msg(6, Self::metrics(n, at));
        if !me { p = p.float(4, n.snr).fixed32(5, self.ts(n.last_heard.max(at - 300.0))).uint(9, n.hops as u64); }
        p
    }
    fn packet(&mut self, from: u32, to: u32, port: u64, payload: &[u8], at: f64, request_id: Option<u32>) -> Pb {
        let snr = self.nodes.iter().find(|n| n.num == from).map_or(0.0, |n| n.snr);
        let hops = self.nodes.iter().find(|n| n.num == from).map_or(0, |n| n.hops);
        let mut data = Pb::default().uint(1, port).bytes(2, payload);
        if let Some(r) = request_id { data = data.fixed32(6, r); }
        let id = self.id();
        Pb::default().fixed32(1, from).fixed32(2, to).msg(4, data).fixed32(6, id).fixed32(7, self.ts(at))
            .float(8, snr).uint(9, 3 - hops.min(3) as u64).sint(12, (-60.0 - 4.0 * (10.0 - snr as f64)) as i64).uint(15, 3)
    }

    fn handle(&mut self, payload: &[u8]) {
        let f = parse(payload);
        if let Some(cfg) = get_int(&f, 3) {
            self.connected = true;
            self.configs += 1;
            self.send_config(cfg as u32);
        } else if let Some(pkt) = get_bytes(&f, 1) {
            let pf = parse(pkt);
            let to = get_int(&pf, 2).unwrap_or(BROADCAST as u64) as u32;
            let mut id = get_int(&pf, 6).unwrap_or(0) as u32;
            if id == 0 { id = self.id(); }
            let Some(data) = get_bytes(&pf, 4) else { return };
            let df = parse(data);
            if get_int(&df, 1) == Some(PORT_TEXT) {
                let text = String::from_utf8_lossy(get_bytes(&df, 2).unwrap_or(&[])).into_owned();
                self.sent += 1;
                self.last_text = text.clone();
                // delivered: an ACK from the node it went to (or, for a broadcast, our own radio)
                let acker = if to == BROADCAST { self.me.num } else { to };
                let known = to == BROADCAST || self.nodes.iter().any(|n| n.num == to);
                if known { self.events.push(Event { at: self.now + 1.5, what: Ev::Ack { id, from: acker } }); }
                if to != BROADCAST && known {
                    self.events.push(Event { at: self.now + 4.0, what: Ev::Text { from: to, to: self.me.num, text: format!("Got it: {text}") } });
                }
            }
        }
    }

    fn send_config(&mut self, cfg: u32) {
        let now = self.now;
        let my = Pb::default().uint(1, self.me.num as u64).uint(8, 3).uint(11, 30200).str(13, "heltec-v3");
        let m = self.from_radio(Pb::default().msg(3, my)); self.send(m);
        let meta = Pb::default().str(1, "2.7.15.sim").uint(2, 23).bool_(3, true).bool_(4, true).uint(9, HW_HELTEC_V3);
        let m = self.from_radio(Pb::default().msg(13, meta)); self.send(m);
        let me = self.me.clone();
        let ni = self.node_info(&me, now, true);
        let m = self.from_radio(Pb::default().msg(4, ni)); self.send(m);
        for n in self.nodes.clone() {
            let ni = self.node_info(&n, now, false);
            let m = self.from_radio(Pb::default().msg(4, ni)); self.send(m);
        }
        let ch = Pb::default().uint(1, 0).msg(2, Pb::default().bytes(2, &[1]).str(3, &self.channel.clone())).uint(3, 1);
        let m = self.from_radio(Pb::default().msg(10, ch)); self.send(m);
        let m = self.from_radio(Pb::default().uint(7, cfg as u64)); self.send(m);
    }

    fn fire(&mut self, ev: Ev, at: f64) {
        match ev {
            Ev::Text { from, to, text } => {
                if let Some(n) = self.nodes.iter_mut().find(|n| n.num == from) { n.last_heard = at; }
                let pkt = self.packet(from, to, PORT_TEXT, text.as_bytes(), at, None);
                self.received += 1;
                let m = self.from_radio(Pb::default().msg(2, pkt)); self.send(m);
            }
            Ev::Position(num) => {
                let Some(n) = self.nodes.iter_mut().find(|n| n.num == num) else { return };
                n.last_heard = at;
                if n.short == "MOB7" { n.lat += 0.0004; }                   // the mobile one moves
                let n = n.clone();
                let pos = self.position(&n, at);
                let pkt = self.packet(num, BROADCAST, PORT_POSITION, &pos.0, at, None);
                let m = self.from_radio(Pb::default().msg(2, pkt)); self.send(m);
            }
            Ev::Telemetry(num) => {
                let Some(n) = self.nodes.iter_mut().find(|n| n.num == num) else { return };
                n.last_heard = at;
                if n.battery > 5 && n.short == "MOB7" { n.battery -= 1; }
                let n = n.clone();
                let t = Pb::default().fixed32(1, self.ts(at)).msg(2, Self::metrics(&n, at));
                let pkt = self.packet(num, BROADCAST, PORT_TELEMETRY, &t.0, at, None);
                let m = self.from_radio(Pb::default().msg(2, pkt)); self.send(m);
            }
            Ev::Ack { id, from } => {
                let routing = Pb::default().uint(3, 0);                    // error_reason NONE
                let me = self.me.num;
                let pkt = self.packet(from, me, PORT_ROUTING, &routing.0, at, Some(id));
                let m = self.from_radio(Pb::default().msg(2, pkt)); self.send(m);
            }
        }
    }
}

impl Pb {
    fn append(mut self, other: Pb) -> Pb { self.0.extend_from_slice(&other.0); self }
    pub fn bool_(self, field: u32, v: bool) -> Self { self.uint(field, v as u64) }
}

impl SerialDevice for Companion {
    fn receive(&mut self, now: f64, byte: u8) {
        self.now = now;
        if self.bootloader || now < self.quiet_until { return; }      // starting up, or in its bootloader: deaf
        self.rx.push(byte);
        loop {
            // find the start of a frame; anything before it is not ours (log text, noise)
            match self.rx.windows(2).position(|w| w == [0x94, 0xc3]) {
                Some(0) => {}
                Some(i) => { self.rx.drain(..i); }
                None => { let keep = self.rx.last() == Some(&0x94); self.rx.clear(); if keep { self.rx.push(0x94); } return; }
            }
            if self.rx.len() < 4 { return; }
            let len = ((self.rx[2] as usize) << 8) | self.rx[3] as usize;
            if len > 512 { self.rx.drain(..2); continue; }
            if self.rx.len() < 4 + len { return; }
            let payload: Vec<u8> = self.rx[4..4 + len].to_vec();
            self.rx.drain(..4 + len);
            self.handle(&payload);
        }
    }
    fn poll(&mut self, now: f64, out: &mut Vec<u8>) {
        self.now = now;
        if self.bootloader || now < self.quiet_until { return; }
        if self.connected {
            while now >= self.next_chatter {
                let at = self.next_chatter;
                let (who, text) = CHATTER[self.line_no % CHATTER.len()];
                self.line_no += 1;
                let from = self.nodes[who % self.nodes.len()].num;
                self.events.push(Event { at, what: Ev::Text { from, to: BROADCAST, text: text.into() } });
                let k = self.line_no;
                self.events.push(Event { at: at + 5.0, what: Ev::Position(self.nodes[k % self.nodes.len()].num) });
                self.events.push(Event { at: at + 9.0, what: Ev::Telemetry(self.nodes[(k + 1) % self.nodes.len()].num) });
                self.next_chatter += self.chatter_every.max(1.0);
            }
            while let Some((from, text)) = self.pending_text.pop_front() {
                self.events.push(Event { at: now, what: Ev::Text { from, to: BROADCAST, text } });
            }
        }
        self.events.sort_by(|a, b| a.at.total_cmp(&b.at));
        while self.events.first().is_some_and(|e| e.at <= now) {
            let e = self.events.remove(0);
            self.fire(e.what, e.at);
        }
        out.append(&mut self.out);
    }
    fn state(&self) -> String {
        let names: Vec<String> = self.nodes.iter().map(|n| format!("\"{}\"", n.short)).collect();
        format!("\"connected\":{},\"node\":\"!{:08x}\",\"nodes\":[{}],\"configs\":{},\"sent\":{},\"received\":{},\"last_text\":\"{}\",\"resets\":{},\"bootloader\":{}",
                self.connected, self.me.num, names.join(","), self.configs, self.sent, self.received, crate::web::json_escape(&self.last_text),
                self.resets, self.bootloader)
    }
    fn input(&mut self, msg: &Json) {
        // {"say": "text", "from": "BASE"}: a node sends a message to the channel now
        if let Some(text) = msg.get("say").and_then(Json::as_str) {
            let from = msg.get("from").and_then(Json::as_str).unwrap_or("");
            let num = self.nodes.iter().find(|n| n.short.eq_ignore_ascii_case(from) || n.long.eq_ignore_ascii_case(from))
                .unwrap_or(&self.nodes[0]).num;
            self.pending_text.push_back((num, text.to_string()));
        }
        if let Some(v) = msg.get("chatter").and_then(Json::as_f64) { self.chatter_every = v.max(1.0); self.next_chatter = self.now + v.max(1.0); }
    }
    fn reset(&mut self, now: f64, boot: bool) {
        // a restart: the link is gone, nothing half-sent survives; Meshtastic takes ~2 s to boot. With BOOT low it
        // stays in the ESP32-S3's ROM bootloader (it would take a firmware upload over USB) until the next reset.
        self.connected = false;
        self.rx.clear(); self.out.clear(); self.events.clear(); self.pending_text.clear();
        self.resets += 1;
        self.bootloader = boot;
        self.quiet_until = now + 2.0;
        self.next_chatter = now + 2.0 + self.chatter_every.max(1.0);
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::json::parse_json;

    fn frames(mut b: &[u8]) -> Vec<Vec<(u32, Val)>> {
        let mut v = Vec::new();
        while b.len() >= 4 && b[0] == 0x94 && b[1] == 0xc3 {
            let n = ((b[2] as usize) << 8) | b[3] as usize;
            v.push(parse(&b[4..4 + n]));
            b = &b[4 + n..];
        }
        assert!(b.is_empty(), "only whole frames");
        v
    }

    #[test]
    fn config_handshake_lists_the_nodes_and_ends_with_the_id() {
        let mut c = Companion::new(&parse_json(r#"{"utc": 1767225600}"#).unwrap());
        for b in b"boot log text\r\n" { c.receive(0.0, *b); }
        for b in frame(&Pb::default().uint(3, 4242).0) { c.receive(0.1, b); }
        let mut out = Vec::new();
        c.poll(0.2, &mut out);
        let fr = frames(&out);
        assert!(get_bytes(&fr[0], 3).is_some(), "my_info first");
        let infos: Vec<_> = fr.iter().filter_map(|f| get_bytes(f, 4)).collect();
        assert_eq!(infos.len(), 5, "me and four nodes");
        let user = parse(get_bytes(&parse(infos[1]), 2).unwrap());
        assert_eq!(get_bytes(&user, 2), Some(&b"Hilltop relay"[..]));
        assert_eq!(get_int(fr.last().unwrap(), 7), Some(4242));
    }

    #[test]
    fn a_direct_message_is_acknowledged_and_answered() {
        let mut c = Companion::new(&parse_json("{}").unwrap());
        for b in frame(&Pb::default().uint(3, 1).0) { c.receive(0.0, b); }
        let mut out = Vec::new();
        c.poll(0.0, &mut out);
        let data = Pb::default().uint(1, PORT_TEXT).str(2, "ciao è");
        let pkt = Pb::default().fixed32(2, 0x0a11_0002).msg(4, data).fixed32(6, 777).bool_(10, true);
        for b in frame(&Pb::default().msg(1, pkt).0) { c.receive(1.0, b); }
        out.clear();
        c.poll(6.0, &mut out);
        let pkts: Vec<_> = frames(&out).iter().filter_map(|f| get_bytes(f, 2).map(parse)).collect();
        let ack = pkts.iter().find(|p| get_bytes(p, 4).map(parse).is_some_and(|d| get_int(&d, 1) == Some(PORT_ROUTING))).unwrap();
        assert_eq!(get_int(&parse(get_bytes(ack, 4).unwrap()), 6), Some(777), "request_id = our packet");
        let reply = pkts.iter().find(|p| get_bytes(p, 4).map(parse).is_some_and(|d| get_int(&d, 1) == Some(PORT_TEXT))).unwrap();
        assert_eq!(get_int(reply, 1), Some(0x0a11_0002));
        assert_eq!(get_bytes(&parse(get_bytes(reply, 4).unwrap()), 2), Some("Got it: ciao è".as_bytes()));
    }
}
