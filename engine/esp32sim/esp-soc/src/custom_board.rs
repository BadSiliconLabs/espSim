//! A board described by a JSON circuit file instead of Rust code (espSim addition).
//!
//! `--board custom:<path>` builds a `CustomBoard` from a circuit:
//!
//! ```json
//! {"parts": [
//!   {"id": "led1",  "type": "led",     "pins": {"a": 5}},
//!   {"id": "btn1",  "type": "button",  "pins": {"io": 0}, "active": "low"},
//!   {"id": "tft",   "type": "ili9341", "pins": {"sclk": 12, "mosi": 11, "cs": 10, "dc": 9, "rst": 8}},
//!   {"id": "oled",  "type": "ssd1306", "addr": 60, "pins": {"sda": 8, "scl": 9}, "height": 64},
//!   {"id": "lcd",   "type": "lcd1602", "addr": 39, "pins": {"sda": 8, "scl": 9}},
//!   {"id": "strip", "type": "ws2812",  "pins": {"din": 48}, "count": 8},
//!   {"id": "servo", "type": "servo",   "pins": {"pwm": 4}},
//!   {"id": "bz",    "type": "buzzer",  "pins": {"io": 7}}
//! ]}
//! ```
//!
//! The board is chip-neutral: it only uses the generic `BoardModel` events (GPIO edges with
//! their bus cycle, pin-routed SPI transactions, RMT bit streams, pin-bound I2C devices), so
//! every chip's `make_board` can offer it. Analog parts (potentiometers, light sensors) need no
//! board model: the host sets the pad voltage through the web protocol's `adc` message.
//!
//! For the host it adds three things to the web protocol (see `machine/web.rs`): one binary
//! frame per display (type 6), a `parts` JSON message with every part's state, and `edges`, the
//! timestamped GPIO transitions the logic analyzer draws.
use crate::board::{BoardEdge, BoardModel, SpiPins, VirtualCycle};
use crate::devices::{DcsPanel, Hd44780, Oled, OledI2c, OledKind, Pcf8574Lcd, SpiBitBang, Ws2812Chain};
use crate::json::{parse_json, Json};
use esp_periph::i2c::I2cDevice;
use std::fmt::Write as _;
use std::sync::{Arc, Mutex};

/// Most edges kept between two host pushes; the rest are counted as dropped.
const EDGE_CAP: usize = 200_000;

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
enum Active { High, Low }

/// Pins of a display on a 4-wire SPI bus.
#[derive(Clone, Copy, Default)]
struct SpiWiring { sclk: Option<u8>, mosi: Option<u8>, cs: Option<u8>, dc: Option<u8>, rst: Option<u8>, bl: Option<u8> }

enum Kind {
    Led { pin: u8, active: Active },
    RgbLed { pins: [u8; 3], active: Active },
    Button { pin: u8, active: Active, pressed: bool },
    Gpio { pin: u8 },                   // relay, generic digital output
    Servo { pin: u8 },
    Buzzer { pin: u8 },
    Ws2812 { pin: u8, chain: Ws2812Chain, w: usize, h: usize },
    Tft { panel: DcsPanel, spi: SpiWiring, bb: Option<SpiBitBang>, win: (usize, usize, usize, usize), native_mirror: (bool, bool),
          panel_bgr: bool, native_invert: bool, rotation: Option<u16>, frame_ver: u64 },
    Oled { state: Arc<Mutex<Oled>>, i2c: Option<(u8, Option<(u8, u8)>)>, spi: Option<(SpiWiring, Option<SpiBitBang>)>, color: u16 },
    Lcd { state: Arc<Mutex<Hd44780>>, addr: u8, pins: Option<(u8, u8)> },
}

struct Part { id: String, kind: Kind }

pub struct CustomBoard {
    parts: Vec<Part>,
    /// GPIO output latch and output enables as the SoC last reported them
    out: u64, oe: u64,
    /// host-driven input levels (buttons, switches, scripts)
    inputs: u64, inputs_known: u64,
    edges: Vec<(u64, u8, bool)>, edges_dropped: u64,
    probe_mask: u64,
    gpio_events: u64,
    spi_bytes: u64,
    errors: Vec<String>,
}

fn pin_of(p: &Json, k: &str) -> Option<u8> { p.get("pins").and_then(|m| m.get(k)).and_then(Json::as_i64).and_then(|v| u8::try_from(v).ok()) }
fn active_of(p: &Json, default: Active) -> Active {
    match p.get("active").and_then(Json::as_str) { Some("low") => Active::Low, Some("high") => Active::High, _ => default }
}
fn rgb565(hex: &str) -> u16 {
    let v = u32::from_str_radix(hex.trim_start_matches('#'), 16).unwrap_or(0xffffff);
    let (r, g, b) = ((v >> 16) & 0xff, (v >> 8) & 0xff, v & 0xff);
    (((r >> 3) << 11) | ((g >> 2) << 5) | (b >> 3)) as u16
}

impl CustomBoard {
    pub fn from_file(path: &str) -> Result<Self, String> {
        let text = std::fs::read_to_string(path).map_err(|e| format!("{path}: {e}"))?;
        Self::from_json(&text)
    }

    pub fn from_json(text: &str) -> Result<Self, String> {
        let root = parse_json(text).map_err(|e| format!("circuit JSON: {e:?}"))?;
        let mut b = CustomBoard { parts: Vec::new(), out: 0, oe: 0, inputs: 0, inputs_known: 0, edges: Vec::new(), edges_dropped: 0,
                                  probe_mask: u64::MAX, gpio_events: 0, spi_bytes: 0, errors: Vec::new() };
        for p in root.get("parts").and_then(Json::as_arr).unwrap_or(&[]) {
            let id = p.str_or("id", "?").to_string();
            let ty = p.str_or("type", "");
            match Self::part(p, ty) {
                Ok(Some(kind)) => b.parts.push(Part { id, kind }),
                Ok(None) => {}                                   // host-only part (pot, ldr, ...)
                Err(e) => b.errors.push(format!("{id} ({ty}): {e}")),
            }
        }
        if let Some(m) = root.get("probe_mask").and_then(Json::as_str) { b.probe_mask = u64::from_str_radix(m, 16).unwrap_or(u64::MAX); }
        for e in &b.errors { eprintln!("[custom] {e}"); }
        Ok(b)
    }

    fn part(p: &Json, ty: &str) -> Result<Option<Kind>, String> {
        let need = |k: &str| pin_of(p, k).ok_or_else(|| format!("missing pin '{k}'"));
        let spi = || SpiWiring { sclk: pin_of(p, "sclk"), mosi: pin_of(p, "mosi"), cs: pin_of(p, "cs"), dc: pin_of(p, "dc"), rst: pin_of(p, "rst"), bl: pin_of(p, "bl") };
        let num = |k: &str, d: i64| p.i64_or(k, d).max(0) as usize;
        let bool_or = |k: &str, d: bool| match p.get(k) { Some(Json::Bool(v)) => *v, _ => d };
        Ok(Some(match ty {
            "led" => Kind::Led { pin: need("a")?, active: active_of(p, Active::High) },
            "rgb_led" => Kind::RgbLed { pins: [need("r")?, need("g")?, need("b")?], active: if p.str_or("common", "cathode") == "anode" { Active::Low } else { Active::High } },
            "button" | "switch" => Kind::Button { pin: need("io")?, active: active_of(p, Active::Low), pressed: false },
            "relay" | "gpio_out" | "logic_probe" => Kind::Gpio { pin: need("in").or_else(|_| need("io"))? },
            "servo" => Kind::Servo { pin: need("pwm")? },
            "buzzer" => Kind::Buzzer { pin: need("io")? },
            "ws2812" | "neopixel" => {
                let (w, h) = (num("width", 0), num("height", 0));
                let count = if w * h > 0 { w * h } else { num("count", 8).max(1) };
                // chain order; a matrix's serpentine layout is the host's to draw
                let chain = Ws2812Chain::new(count);
                Kind::Ws2812 { pin: need("din")?, chain, w, h }
            }
            "ili9341" | "st7789" | "st7735" | "ili9488" => {
                let s = spi();
                if s.dc.is_none() { return Err("missing pin 'dc'".into()); }
                let (panel, dw, dh, mirror, bgr, inv) = match ty {
                    "ili9341" => (DcsPanel::new(240, 320), 240, 320, (true, false), true, false),
                    "ili9488" => (DcsPanel::new(320, 480), 320, 480, (true, false), true, false),
                    "st7735" => (DcsPanel::st7735(), 128, 160, (false, false), false, false),
                    _ => (DcsPanel::st7789(), 240, 320, (false, false), false, true),
                };
                let (w, h) = (num("width", dw), num("height", dh));
                let win = (num("x_offset", 0), num("y_offset", 0), w.min(panel.cols), h.min(panel.rows));
                let bb = match (s.sclk, s.mosi, s.cs) { (Some(c), Some(m), Some(cs)) => Some(SpiBitBang::new(c, m, cs)), _ => None };
                let rotation = match p.get("rotation") { Some(Json::Int(r)) => Some((*r as u16 / 90 % 4) * 90), _ => None };
                Kind::Tft { panel, spi: s, bb, win, native_mirror: (bool_or("mirror_x", mirror.0), bool_or("mirror_y", mirror.1)),
                            panel_bgr: bool_or("bgr", bgr), native_invert: bool_or("ips", inv), rotation, frame_ver: 0 }
            }
            "ssd1306" | "sh1106" => {
                let kind = if ty == "sh1106" { OledKind::Sh1106 } else { OledKind::Ssd1306 };
                let state = Arc::new(Mutex::new(Oled::new(kind, num("width", 128), num("height", 64))));
                let color = rgb565(p.str_or("color", "#ffffff"));
                let s = spi();
                if s.dc.is_some() {
                    let bb = match (s.sclk, s.mosi, s.cs) { (Some(c), Some(m), Some(cs)) => Some(SpiBitBang::new(c, m, cs)), _ => None };
                    Kind::Oled { state, i2c: None, spi: Some((s, bb)), color }
                } else {
                    let pins = pin_of(p, "sda").zip(pin_of(p, "scl"));
                    Kind::Oled { state, i2c: Some((p.i64_or("addr", 0x3c) as u8, pins)), spi: None, color }
                }
            }
            "lcd1602" | "lcd2004" => {
                let (c, r) = if ty == "lcd2004" { (20, 4) } else { (16, 2) };
                Kind::Lcd { state: Arc::new(Mutex::new(Hd44780::new(c, r))), addr: p.i64_or("addr", 0x27) as u8, pins: pin_of(p, "sda").zip(pin_of(p, "scl")) }
            }
            "potentiometer" | "pot" | "ldr" | "analog" | "slide_pot" | "joystick" | "resistor" | "label" => return Ok(None),
            other => return Err(format!("unknown part type '{other}'")),
        }))
    }

    fn level(&self, pin: u8) -> bool { (self.out >> pin) & 1 != 0 }
    fn driven(&self, pin: u8) -> bool { (self.oe >> pin) & 1 != 0 }

    fn push_edge(&mut self, cycle: u64, pin: u8, level: bool) {
        if (self.probe_mask >> (pin & 63)) & 1 == 0 { return; }
        if self.edges.len() >= EDGE_CAP { self.edges_dropped += 1; return; }
        self.edges.push((cycle, pin, level));
    }

    /// Host input (button, switch, script): `level` is the pad level.
    pub fn note_input(&mut self, cycle: u64, pin: u8, level: bool) {
        if pin >= 64 { return; }
        let old_known = (self.inputs_known >> pin) & 1 != 0;
        let old = (self.inputs >> pin) & 1 != 0;
        self.inputs_known |= 1 << pin;
        if level { self.inputs |= 1 << pin } else { self.inputs &= !(1 << pin) }
        if !old_known || old != level { self.push_edge(cycle, pin, level); }
        for p in &mut self.parts { if let Kind::Button { pin: bp, active, pressed } = &mut p.kind { if *bp == pin { *pressed = level == (*active == Active::High); } } }
    }

    fn tft_frame(panel: &DcsPanel, win: (usize, usize, usize, usize), mirror: (bool, bool), panel_bgr: bool, native_invert: bool, rotation: Option<u16>) -> (u32, u32, Vec<u16>) {
        let (xo, yo, w, h) = win;
        let blank = !panel.on || panel.sleeping;
        let exchange = panel_bgr != (panel.madctl & 0x08 != 0);
        let invert = panel.inverted != native_invert;
        let glass = |gx: usize, gy: usize| -> u16 {
            if blank { return 0; }
            let c = xo + if mirror.0 { w - 1 - gx } else { gx };
            let r = yo + if mirror.1 { h - 1 - gy } else { gy };
            let mut px = panel.gram.get(r.min(panel.rows - 1) * panel.cols + c.min(panel.cols - 1)).copied().unwrap_or(0);
            if invert { px = !px; }
            if exchange { px = (px & 0x07e0) | ((px & 0xf800) >> 11) | ((px & 0x001f) << 11); }
            px
        };
        // how the module is mounted: explicit, or the rotation that shows the firmware's x axis
        // running left to right (from MADCTL's MV/MX/MY and the glass's own mirror)
        let rot = rotation.unwrap_or_else(|| {
            let mv = panel.madctl & 0x20 != 0;
            let (mut dx, mut dy) = if mv { (0i32, 1i32) } else { (1, 0) };
            if panel.madctl & 0x40 != 0 { dx = -dx; }
            if panel.madctl & 0x80 != 0 { dy = -dy; }
            if mirror.0 { dx = -dx; }
            if mirror.1 { dy = -dy; }
            match (dx, dy) { (1, 0) => 0, (0, 1) => 270, (-1, 0) => 180, _ => 90 }
        });
        let (ow, oh) = if rot % 180 == 0 { (w, h) } else { (h, w) };
        let mut out = Vec::with_capacity(ow * oh);
        for y in 0..oh { for x in 0..ow {
            // display (x, y) -> glass (gx, gy) for a module turned `rot` degrees counter-clockwise
            let (gx, gy) = match rot { 0 => (x, y), 90 => (y, h - 1 - x), 180 => (w - 1 - x, h - 1 - y), _ => (w - 1 - y, x) };
            out.push(glass(gx, gy));
        } }
        (ow as u32, oh as u32, out)
    }

    fn json_str(s: &str) -> String { crate::web::json_escape(s) }
}

/// Every pin a part is wired to, for the report and the UI.
impl CustomBoard {
    pub fn part_ids(&self) -> Vec<String> { self.parts.iter().map(|p| p.id.clone()).collect() }
}

impl BoardModel for CustomBoard {
    fn name(&self) -> &'static str { "custom" }

    fn gpio_output_at(&mut self, cycle: VirtualCycle, changes: &[(u8, bool)], enabled: u64, output: u64) {
        self.oe = enabled;
        for &(pin, level) in changes {
            self.gpio_events += 1;
            if pin < 64 { if level { self.out |= 1 << pin } else { self.out &= !(1 << pin) } }
            self.push_edge(cycle, pin, level);
            for p in &mut self.parts {
                match &mut p.kind {
                    Kind::Tft { panel, spi, bb, .. } => {
                        if Some(pin) == spi.dc { panel.dc = level; }
                        if Some(pin) == spi.rst && !level { panel.reset(); }
                        if let Some(bb) = bb { if let Some(byte) = bb.pin(pin, level) { panel.byte(byte); } }
                    }
                    Kind::Oled { state, spi: Some((s, bb)), .. } => {
                        if Some(pin) == s.rst && !level { let mut o = state.lock().unwrap(); let (k, w, h) = (o.kind, o.width, o.height); *o = Oled::new(k, w, h); }
                        if let Some(bb) = bb { if let Some(byte) = bb.pin(pin, level) {
                            let dc = s.dc.is_some_and(|d| (output >> d) & 1 != 0);
                            let mut o = state.lock().unwrap(); if dc { o.data(byte) } else { o.command(byte) }
                        } }
                    }
                    _ => {}
                }
            }
        }
        self.out = output;
    }

    fn rmt_frame(&mut self, pin: u8, bits: &[bool]) {
        for p in &mut self.parts { if let Kind::Ws2812 { pin: dp, chain, .. } = &mut p.kind { if *dp == pin { chain.from_bits(bits); } } }
    }

    fn uses_spi_pins(&self) -> bool { true }

    fn spi_transfer_pins(&mut self, _host: u8, pins: SpiPins, tx: &[u8], rx_len: usize) -> Vec<u8> {
        let out = self.out;
        let selected = |s: &SpiWiring| -> bool {
            match s.cs { Some(cs) => (pins.cs >> cs) & 1 != 0, None => s.sclk.is_some_and(|c| (pins.sclk >> c) & 1 != 0) }
        };
        let mut hit = false;
        for p in &mut self.parts {
            match &mut p.kind {
                Kind::Tft { panel, spi, .. } if selected(spi) => {
                    hit = true;
                    if let Some(dc) = spi.dc { panel.dc = (out >> dc) & 1 != 0; }
                    for &b in tx { panel.byte(b); }
                }
                Kind::Oled { state, spi: Some((s, _)), .. } if selected(s) => {
                    hit = true;
                    let dc = s.dc.is_some_and(|d| (out >> d) & 1 != 0);
                    let mut o = state.lock().unwrap();
                    for &b in tx { if dc { o.data(b) } else { o.command(b) } }
                }
                _ => {}
            }
        }
        if hit { self.spi_bytes += tx.len() as u64; }
        vec![0xff; rx_len]
    }

    fn i2c_devices(&mut self) -> Vec<(u8, u8, Box<dyn I2cDevice>)> {
        let mut v: Vec<(u8, u8, Box<dyn I2cDevice>)> = Vec::new();
        for p in &self.parts {
            match &p.kind {
                // with pins, attach to both controllers: the one the firmware routes to those pins answers
                Kind::Oled { state, i2c: Some((addr, pins)), .. } => {
                    let buses: &[u8] = if pins.is_some() { &[0, 1] } else { &[0] };
                    for &bus in buses { v.push((bus, *addr, Box::new(OledI2c::new(state.clone(), *pins)))); }
                }
                Kind::Lcd { state, addr, pins } => {
                    let buses: &[u8] = if pins.is_some() { &[0, 1] } else { &[0] };
                    for &bus in buses { v.push((bus, *addr, Box::new(Pcf8574Lcd::new(state.clone(), *pins)))); }
                }
                _ => {}
            }
        }
        v
    }

    fn display(&self) -> Option<(u32, u32, Vec<u16>, u64)> {
        self.displays().into_iter().next().map(|(_, w, h, px, v)| (w, h, px, v))
    }
    fn display_version(&self) -> u64 { self.displays_version() }
    fn display_frames(&self) -> u64 {
        self.parts.iter().map(|p| match &p.kind { Kind::Tft { panel, .. } => panel.frames, _ => 0 }).sum()
    }
    fn display_quiet_push(&self) -> bool { true }

    fn leds(&self) -> Option<(&[[u8; 3]], u64)> {
        self.parts.iter().find_map(|p| match &p.kind { Kind::Ws2812 { chain, .. } => Some((&chain.leds[..], chain.updates)), _ => None })
    }

    fn input_levels(&self) -> Vec<(u8, bool)> {
        // idle level of every button: released
        self.parts.iter().filter_map(|p| match &p.kind {
            Kind::Button { pin, active, pressed } => Some((*pin, (*active == Active::High) == *pressed)),
            _ => None,
        }).collect()
    }

    fn named_pin(&self, name: &str) -> Option<u8> {
        self.parts.iter().find(|p| p.id == name).and_then(|p| match &p.kind {
            Kind::Button { pin, .. } | Kind::Led { pin, .. } | Kind::Gpio { pin } | Kind::Servo { pin } | Kind::Buzzer { pin } => Some(*pin),
            _ => None,
        })
    }

    fn gpio_events(&self) -> u64 { self.gpio_events }

    fn report(&self) -> String {
        let mut s = format!("[custom] {} parts, {} gpio events, {} spi bytes to parts, {} edges dropped", self.parts.len(), self.gpio_events, self.spi_bytes, self.edges_dropped);
        for e in &self.errors { let _ = write!(s, "\n[custom] error: {e}"); }
        s
    }

    fn displays(&self) -> Vec<(String, u32, u32, Vec<u16>, u64)> {
        let mut v = Vec::new();
        for p in &self.parts {
            match &p.kind {
                Kind::Tft { panel, win, native_mirror, panel_bgr, native_invert, rotation, frame_ver, .. } => {
                    let (w, h, px) = Self::tft_frame(panel, *win, *native_mirror, *panel_bgr, *native_invert, *rotation);
                    // the version also moves on state changes that alter the picture without pixels
                    let ver = panel.pixels_written ^ ((panel.madctl as u64) << 56) ^ ((panel.on as u64) << 55) ^ ((panel.inverted as u64) << 54) ^ ((panel.sleeping as u64) << 53) ^ frame_ver;
                    v.push((p.id.clone(), w, h, px, ver));
                }
                Kind::Oled { state, color, .. } => {
                    let o = state.lock().unwrap();
                    let ver = o.writes ^ ((o.on as u64) << 60) ^ ((o.inverted as u64) << 59);
                    v.push((p.id.clone(), o.width as u32, o.height as u32, o.frame(*color), ver));
                }
                _ => {}
            }
        }
        v
    }

    fn parts_json(&self, pwm: &dyn Fn(u8) -> Option<(f64, u32)>) -> Option<String> {
        let mut s = format!("{{\"t\":\"parts\",\"gpio_out\":\"{:x}\",\"gpio_oe\":\"{:x}\",\"parts\":{{", self.out, self.oe);
        let duty = |pin: u8| pwm(pin).map(|(hz, d)| (hz, d as f64 / 65535.0));
        for (i, p) in self.parts.iter().enumerate() {
            if i > 0 { s.push(','); }
            let _ = write!(s, "\"{}\":", Self::json_str(&p.id));
            match &p.kind {
                Kind::Led { pin, active } => {
                    let lvl = self.level(*pin) && self.driven(*pin);
                    let (on, br) = match duty(*pin) {
                        Some((_, d)) => { let d = if *active == Active::Low { 1.0 - d } else { d }; (d > 0.0, d) }
                        None => { let on = if *active == Active::High { lvl } else { self.driven(*pin) && !self.level(*pin) }; (on, if on { 1.0 } else { 0.0 }) }
                    };
                    let _ = write!(s, "{{\"on\":{on},\"brightness\":{br:.3}}}");
                }
                Kind::RgbLed { pins, active } => {
                    let ch: Vec<String> = pins.iter().map(|&pn| {
                        let v = match duty(pn) { Some((_, d)) => d, None => if self.driven(pn) && self.level(pn) { 1.0 } else { 0.0 } };
                        let v = if *active == Active::Low { 1.0 - v } else { v };
                        format!("{:.3}", if self.driven(pn) || pwm(pn).is_some() { v } else { 0.0 })
                    }).collect();
                    let _ = write!(s, "{{\"rgb\":[{}]}}", ch.join(","));
                }
                Kind::Button { pressed, .. } => { let _ = write!(s, "{{\"pressed\":{pressed}}}"); }
                Kind::Gpio { pin } => { let _ = write!(s, "{{\"level\":{},\"driven\":{}}}", self.level(*pin) as u8, self.driven(*pin)); }
                Kind::Servo { pin } => {
                    match duty(*pin) {
                        Some((hz, d)) if hz > 0.0 => {
                            let us = d * 1e6 / hz;
                            let angle = ((us - 500.0) / 2000.0 * 180.0).clamp(0.0, 180.0);
                            let _ = write!(s, "{{\"pulse_us\":{us:.1},\"angle\":{angle:.1},\"hz\":{hz:.2}}}");
                        }
                        _ => { let _ = write!(s, "{{\"pulse_us\":null,\"angle\":null}}"); }
                    }
                }
                Kind::Buzzer { pin } => {
                    match duty(*pin) {
                        Some((hz, d)) if d > 0.0 && d < 1.0 => { let _ = write!(s, "{{\"tone_hz\":{hz:.1},\"duty\":{d:.3}}}"); }
                        _ => { let _ = write!(s, "{{\"tone_hz\":null,\"level\":{}}}", self.level(*pin) as u8); }
                    }
                }
                Kind::Ws2812 { chain, w, h, .. } => {
                    let leds: Vec<String> = chain.leds.iter().map(|c| format!("[{},{},{}]", c[0], c[1], c[2])).collect();
                    let _ = write!(s, "{{\"leds\":[{}],\"width\":{w},\"height\":{h},\"updates\":{}}}", leds.join(","), chain.updates);
                }
                Kind::Tft { panel, spi, .. } => {
                    let bl = spi.bl.map_or(true, |b| self.level(b) || pwm(b).is_some_and(|(_, d)| d > 0));
                    let _ = write!(s, "{{\"on\":{},\"sleeping\":{},\"madctl\":{},\"frames\":{},\"backlight\":{bl}}}", panel.on, panel.sleeping, panel.madctl, panel.frames);
                }
                Kind::Oled { state, .. } => { let o = state.lock().unwrap(); let _ = write!(s, "{{\"on\":{},\"contrast\":{}}}", o.on, o.contrast); }
                Kind::Lcd { state, .. } => {
                    let l = state.lock().unwrap();
                    let lines: Vec<String> = l.lines().iter().map(|r| r.iter().map(|&c| c.to_string()).collect::<Vec<_>>().join(",")).map(|r| format!("[{r}]")).collect();
                    let cg: Vec<String> = l.cgram.iter().map(|b| b.to_string()).collect();
                    let _ = write!(s, "{{\"cols\":{},\"rows\":{},\"lines\":[{}],\"cgram\":[{}],\"display\":{},\"cursor\":{},\"blink\":{},\"backlight\":{},\"addr\":{}}}",
                                   l.cols, l.rows, lines.join(","), cg.join(","), l.display_on, l.cursor_on, l.blink_on, l.backlight, l.addr);
                }
            }
        }
        s.push_str("}}");
        Some(s)
    }

    fn take_probe_edges(&mut self) -> (Vec<(u64, u8, bool)>, u64) {
        (std::mem::take(&mut self.edges), std::mem::take(&mut self.edges_dropped))
    }
    fn set_probe_mask(&mut self, mask: u64) { self.probe_mask = mask; }
    fn host_input(&mut self, cycle: VirtualCycle, pin: u8, level: bool) { self.note_input(cycle, pin, level); }
}

impl CustomBoard {
    fn displays_version(&self) -> u64 {
        self.displays().iter().fold(0u64, |a, d| a.wrapping_mul(31).wrapping_add(d.4))
    }
}

// keep BoardEdge in scope for future timed inputs
#[allow(dead_code)]
fn _edge(_: BoardEdge) {}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn parses_parts_and_reports_errors() {
        let b = CustomBoard::from_json(r#"{"parts":[{"id":"l","type":"led","pins":{"a":5}},{"id":"x","type":"nope"},{"id":"p","type":"pot","pins":{"sig":1}}]}"#).unwrap();
        assert_eq!(b.part_ids(), vec!["l"]);
        assert_eq!(b.errors.len(), 1);
    }
    #[test]
    fn led_follows_gpio() {
        let mut b = CustomBoard::from_json(r#"{"parts":[{"id":"l","type":"led","pins":{"a":5}}]}"#).unwrap();
        b.gpio_output_at(10, &[(5, true)], 1 << 5, 1 << 5);
        let j = b.parts_json(&|_| None).unwrap();
        assert!(j.contains("\"l\":{\"on\":true"), "{j}");
        let (e, _) = b.take_probe_edges();
        assert_eq!(e, vec![(10, 5, true)]);
    }
    #[test]
    fn spi_tft_receives_bytes_on_its_cs() {
        let mut b = CustomBoard::from_json(r#"{"parts":[{"id":"t","type":"ili9341","pins":{"sclk":12,"mosi":11,"cs":10,"dc":9}}]}"#).unwrap();
        // DC low: command SLPOUT, DISPON
        b.spi_transfer_pins(2, SpiPins { sclk: 1 << 12, mosi: 1 << 11, miso: None, cs: 1 << 10 }, &[0x11, 0x29], 0);
        b.gpio_output_at(0, &[(9, true)], 1 << 9, 1 << 9);
        let d = b.displays();
        assert_eq!(d.len(), 1);
        assert_eq!((d[0].1, d[0].2), (240, 320));
        match &b.parts[0].kind { Kind::Tft { panel, .. } => assert!(panel.on && !panel.sleeping), _ => unreachable!() }
    }
}

/// `custom:<path>` as a `--board` value, for every chip's `make_board`. A circuit that does not
/// load is a usage error the CLI reports, not a silent bare module.
pub fn make(name: &str) -> Option<crate::board::Board> {
    let path = name.strip_prefix("custom:")?;
    match CustomBoard::from_file(path) {
        Ok(b) => Some(Box::new(b)),
        Err(e) => { eprintln!("[custom] {e}"); None }
    }
}
