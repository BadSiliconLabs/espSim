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
use crate::devices::{Battery, Max17048I2c, Tca8418, SdCard, Max7219Chain, StepDir, Tm1637, Uln2003, Bme280, DcsPanel, Dht, Ds18b20, Ft5x06, Ft5x06Points, HcSr04, Hd44780, Mpu6050, Oled, OledI2c, OledKind, Pcf8574Lcd,
                     RegI2c, SpiBitBang, Ws2812Chain, Xpt2046};
use crate::json::{parse_json, Json};
use crate::devices::serial::{Gps, SerialLine};
use esp_periph::i2c::I2cDevice;
use std::fmt::Write as _;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, Mutex};

/// Most edges kept between two host pushes; the rest are counted as dropped.
const EDGE_CAP: usize = 200_000;
/// Bus transactions kept between two pushes, and the bytes kept of each.
const BUS_CAP: usize = 20_000;
const BUS_DATA: usize = 32;

/// One transaction of a hardware I2C or SPI controller with a part.
#[derive(Clone, Debug)]
pub struct BusEvent {
    pub cycle: u64,
    pub bus: &'static str,
    pub dev: String,
    /// I2C address, or the SPI chip-select GPIO (-1 when unknown)
    pub addr: i32,
    /// 'w' I2C write, 'r' I2C read, 'c' SPI command bytes (D/C low), 'd' SPI data, 'x' SPI full duplex
    pub dir: char,
    pub data: Vec<u8>,
    pub rx: Vec<u8>,
    pub len: usize,
}
type BusLog = Arc<Mutex<(Vec<BusEvent>, u64)>>;

fn log_bus(log: &BusLog, e: BusEvent) {
    let mut l = log.lock().unwrap();
    if l.0.len() < BUS_CAP { l.0.push(e) } else { l.1 += 1 }
}

/// Records the transactions of an I2C device it wraps: START with the address the device
/// acknowledged, the bytes either way, STOP or a repeated START ends it.
struct Tap { inner: Box<dyn I2cDevice>, id: String, log: BusLog, clock: Arc<AtomicU64>, cur: Option<BusEvent>,
             /// a fault the host injected: the part stops answering (no ACK), as with a loose wire
             dead: Arc<std::sync::atomic::AtomicBool> }
impl Tap {
    fn flush(&mut self) { if let Some(e) = self.cur.take() { log_bus(&self.log, e); } }
    fn note(&mut self, b: u8) {
        if let Some(e) = &mut self.cur { e.len += 1; if e.data.len() < BUS_DATA { e.data.push(b); } }
    }
}
impl I2cDevice for Tap {
    fn address(&self, configured: u8) -> u8 { self.inner.address(configured) }
    fn start_address(&mut self, configured: u8, address: u8, read: bool) -> bool {
        self.flush();
        if self.dead.load(Ordering::Relaxed) { return false; }
        let ack = self.inner.start_address(configured, address, read);
        if ack {
            self.cur = Some(BusEvent { cycle: self.clock.load(Ordering::Relaxed), bus: "i2c", dev: self.id.clone(), addr: address as i32,
                                       dir: if read { 'r' } else { 'w' }, data: Vec::new(), rx: Vec::new(), len: 0 });
        }
        ack
    }
    fn pins(&self) -> Option<(u8, u8)> { self.inner.pins() }
    fn start(&mut self, read: bool) -> bool { self.inner.start(read) }
    fn write(&mut self, b: u8) -> bool { let r = self.inner.write(b); self.note(b); r }
    fn read(&mut self) -> u8 { let v = self.inner.read(); self.note(v); v }
    fn stop(&mut self) { self.inner.stop(); self.flush(); }
}

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
enum Active { High, Low }

/// Pins of a display on a 4-wire SPI bus.
#[derive(Clone, Copy, Default)]
/// espSim: an 8-bit parallel (8080) panel bus driven from GPIOs (TFT_eSPI's and Arduino_GFX's parallel drivers):
/// a byte is latched from D0..D7 on WR's rising edge while CS is low, D/C telling command from data.
struct Par8 { data: [u8; 8], wr: u8, cs: Option<u8>, last_wr: bool, latch: bool }

struct SpiWiring { sclk: Option<u8>, mosi: Option<u8>, cs: Option<u8>, dc: Option<u8>, rst: Option<u8>, bl: Option<u8> }

enum Kind {
    Led { pin: u8, active: Active },
    /// A matrix of single LEDs multiplexed from GPIOs: LED (r, c) lights while row r is at `row_on` and column c at
    /// `col_on` (both driven). `share`: which LEDs share a resistor, and so its current (0 each its own, 1 a row's,
    /// 2 a column's). The meter adds up each LED's lit time at every GPIO change.
    LedMatrix { rows: Vec<u8>, cols: Vec<u8>, row_on: bool, col_on: bool, share: u8, meter: Mutex<MatrixMeter> },
    RgbLed { pins: [u8; 3], active: Active },
    Button { pin: u8, active: Active, pressed: bool },
    Gpio { pin: u8 },                   // relay, generic digital output
    Servo { pin: u8 },
    Buzzer { pin: u8 },
    Ws2812 { pin: u8, chain: Ws2812Chain, w: usize, h: usize },
    /// espSim: an SX1262 LoRa radio on hardware SPI (devices/sx1262.rs); DIO1 is driven to the MCU, BUSY held low
    Lora { radio: crate::devices::sx1262::Sx1262, cs: u8, dio1: Option<u8>, busy: Option<u8>, rst: Option<u8>, dio1_level: bool, armed: Option<u64> },
    Tft { panel: DcsPanel, spi: SpiWiring, bb: Option<SpiBitBang>, win: (usize, usize, usize, usize), native_mirror: (bool, bool),
          panel_bgr: bool, native_invert: bool, rotation: Option<u16>, frame_ver: u64, par: Option<Par8> },
    Oled { state: Arc<Mutex<Oled>>, i2c: Option<(u8, Option<(u8, u8)>)>, spi: Option<(SpiWiring, Option<SpiBitBang>)>, color: u16 },
    Lcd { state: Arc<Mutex<Hd44780>>, addr: u8, pins: Option<(u8, u8)> },
    Bme { state: Arc<Mutex<Bme280>>, addr: u8, pins: Option<(u8, u8)> },
    Mpu { state: Arc<Mutex<Mpu6050>>, addr: u8, pins: Option<(u8, u8)> },
    Dht { pin: u8, dev: Dht },
    Sonar { trig: u8, echo: u8, dev: HcSr04 },
    OneWire { pin: u8, dev: Ds18b20 },
    Xpt { dev: Xpt2046, cs: u8, irq: Option<u8>, display: String },
    Ft { points: Ft5x06Points, addr: u8, pins: Option<(u8, u8)>, irq: Option<u8>, display: String, chip: TouchChip },
    Max { chain: Max7219Chain, din: u8, clk: u8, cs: u8, last_clk: bool, last_cs: bool },
    Tm { dev: Tm1637, clk: u8, dio: u8 },
    Encoder { clk: u8, dt: u8, sw: Option<u8>, position: i64, pressed: bool, next_free: u64 },
    Stepper { dev: StepDir, step: u8, dir: u8, en: Option<u8> },
    Uln { dev: Uln2003, pins: [u8; 4] },
    Sd { card: SdCard, cs: u8, last_cs: bool },
    Keypad { rows: Vec<u8>, cols: Vec<u8>, keys: Vec<String>, pressed: Vec<bool>, ncols: usize, ctrl: Option<(String, u8, u8)> },
    Tca { state: Arc<Mutex<Tca8418>>, addr: u8, pins: Option<(u8, u8)>, irq: Option<u8>, irq_low: bool },
    /// a LiPo cell with a TP4056-style charger (CHRG/STDBY outputs), a MAX17048 fuel gauge on I2C and
    /// a voltage divider to an ADC pin; each of the three is optional
    Battery { state: Arc<Mutex<Battery>>, gauge: Option<(u8, Option<(u8, u8)>)>, chrg: Option<u8>, stdby: Option<u8>,
              adc: Option<u8>, ratio: f64, levels: (bool, bool), adc_sent: f32 },
    /// a TP4056-style charger between USB and a `lipo` cell (named by `cell`): CHRG/STDBY outputs
    Charger { cell: String, usb: bool, charge_ma: f64, chrg: Option<u8>, stdby: Option<u8>, levels: (bool, bool), charging: bool, full: bool },
    /// a MAX17048 fuel gauge on I2C measuring a `lipo` cell (named by `cell`)
    Gauge { cell: String, addr: u8, pins: Option<(u8, u8)> },
    /// a device on a UART (GPS, radio companion...): `rx`/`tx` are the device's own pins
    Serial { line: SerialLine, detect: Option<u8>, reset: Option<u8>, boot: Option<u8>, reset_low: bool },
    /// the M5Stack Cardputer keyboard: a 74HC138 decodes three address pins into 8 row lines, 7 inputs read them
    /// (pulled up, low for a pressed key on the selected line). Keys are named as on the keycaps, 4 rows of 14.
    Hc138Kbd { addr: [u8; 3], ins: [u8; 7], keys: Vec<String>, pressed: Vec<bool>, applied: [Option<bool>; 7] },
    /// an IR receiver module (VS1838B, TSOP): its output is HIGH when idle and LOW while it sees the 38 kHz light;
    /// {"code": N} sends an NEC frame (N = address << 8 | command)
    IrRx { pin: u8, next_free: u64, sent: u64 },
    /// an HX711 load-cell amplifier: DOUT low = a reading is ready; 24 SCK pulses clock it out MSB first,
    /// 1..3 more set the gain for the next one. `grams` * `scale` + `offset` is the reading.
    Hx711 { dout: u8, sck: u8, grams: f64, scale: f64, offset: f64, count: u32, last_sck: bool, value: i32, reads: u64, last_rise: u64 },
    /// 74HC595 shift registers (chained): SER shifts in on SRCLK rises, RCLK rises copy them to the outputs
    Hc595 { ser: u8, srclk: u8, rclk: u8, shift: Vec<u8>, outputs: Vec<u8>, last_srclk: bool, last_rclk: bool, latches: u64 },
    /// a DC motor driver channel (L298N, TB6612, DRV8833): IN1/IN2 set the direction, EN (PWM) the speed
    Motor { in1: u8, in2: u8, en: Option<u8>, rpm_max: f64 },
    /// an I2C chip from devices::i2c_chips (sensors, RTC, ADC, DAC, EEPROM, expander)
    Chip { chip: crate::devices::i2c_chips::Shared, addr: u8, pins: Option<(u8, u8)> },
}

struct Part { id: String, kind: Kind }

/// An LED matrix's light: each LED's lit time (weighted by the current it gets) since the last report, and the
/// brightness the last report gave (0..1 of a lone, always-lit LED).
#[derive(Default)]
struct MatrixMeter { acc: Vec<f64>, last: u64, win_start: u64, out: u64, oe: u64, bright: Vec<f32>, measured: bool }

impl MatrixMeter {
    fn lit(rows: &[u8], cols: &[u8], row_on: bool, col_on: bool, share: u8, out: u64, oe: u64) -> Vec<f64> {
        let act = |g: u8, on: bool| g < 64 && (oe >> g) & 1 == 1 && ((out >> g) & 1 == 1) == on;
        let ra: Vec<bool> = rows.iter().map(|&g| act(g, row_on)).collect();
        let ca: Vec<bool> = cols.iter().map(|&g| act(g, col_on)).collect();
        let nr: Vec<usize> = ra.iter().map(|&r| if r { ca.iter().filter(|&&c| c).count() } else { 0 }).collect();   // lit per row
        let nc: Vec<usize> = ca.iter().map(|&c| if c { ra.iter().filter(|&&r| r).count() } else { 0 }).collect();   // lit per column
        let mut w = vec![0.0; rows.len() * cols.len()];
        for (r, &rr) in ra.iter().enumerate() {
            for (c, &cc) in ca.iter().enumerate() {
                if rr && cc {
                    w[r * cols.len() + c] = match share { 1 => 1.0 / nr[r] as f64, 2 => 1.0 / nc[c] as f64, _ => 1.0 };
                }
            }
        }
        w
    }
    /// The lit time up to `upto`, with the levels since the last update.
    fn integrate(&mut self, rows: &[u8], cols: &[u8], row_on: bool, col_on: bool, share: u8, upto: u64) {
        if self.acc.len() != rows.len() * cols.len() { self.acc = vec![0.0; rows.len() * cols.len()]; }
        if upto > self.last {
            let dt = (upto - self.last) as f64;
            for (a, w) in self.acc.iter_mut().zip(Self::lit(rows, cols, row_on, col_on, share, self.out, self.oe)) { *a += dt * w; }
            self.last = upto;
        }
    }
    /// The brightness since the last report; with no GPIO change since, the last one (or the levels now, at first).
    fn report(&mut self, rows: &[u8], cols: &[u8], row_on: bool, col_on: bool, share: u8) -> Vec<f32> {
        let window = self.last.saturating_sub(self.win_start);
        if window > 0 && self.acc.len() == rows.len() * cols.len() {
            self.bright = self.acc.iter().map(|&a| (a / window as f64) as f32).collect();
            self.acc.iter_mut().for_each(|a| *a = 0.0);
            self.win_start = self.last;
            self.measured = true;
        } else if !self.measured {
            self.bright = Self::lit(rows, cols, row_on, col_on, share, self.out, self.oe).into_iter().map(|x| x as f32).collect();
        }
        self.bright.clone()
    }
}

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
    /// cycles per microsecond of the chip running the board (from the circuit's `cpu_hz`)
    cpu: f64,
    /// input edges the parts scheduled, in cycle order, and the bus time they were last advanced to
    pending: Vec<BoardEdge>,
    now: u64,
    /// hardware bus transactions for the analyzer, and the bus time the I2C taps read
    bus_log: BusLog,
    clock: Arc<AtomicU64>,
    /// input levels last given to keypad wires (all keypads together)
    keypad_applied: Vec<(u8, bool)>,
    /// open-drain lines (1-Wire, DHT): the level the chip leaves on each, recorded for the analyzer as the
    /// line's level, low only while it drives low; libraries release these lines by turning the output off
    od_pins: u64, od_level: u64,
    /// injected faults by part id: true = the part doesn't answer on its bus
    faults: std::collections::HashMap<String, Arc<std::sync::atomic::AtomicBool>>,
    /// a radio heard a packet from the host: its DIO1 resynced at the next time step
    lora_due: bool,
}

/// the Cardputer's keycaps, top row first (M5Cardputer's Keyboard.h order)
const CARDPUTER_KEYS: &str = "` 1 2 3 4 5 6 7 8 9 0 - = BKSP \
                              TAB q w e r t y u i o p [ ] \\ \
                              FN SHIFT a s d f g h j k l ; ' ENTER \
                              CTRL OPT ALT z x c v b n m , . / SPACE";
/// key number (y * 14 + x) -> (decoder line 0..7, input 0..6), as the M5Cardputer library scans them
fn cardputer_line(idx: usize) -> (u8, usize) {
    let (y, x) = (idx / 14, idx % 14);
    let j = x / 2;
    let line = if x % 2 == 0 { 4 + (3 - y) } else { 3 - y };
    (line as u8, j)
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
                                  probe_mask: u64::MAX, gpio_events: 0, spi_bytes: 0, errors: Vec::new(),
                                  cpu: root.get("cpu_hz").and_then(Json::as_f64).unwrap_or(240e6) / 1e6, pending: Vec::new(), now: 0,
                                  bus_log: Default::default(), clock: Default::default(), keypad_applied: Vec::new(),
                                  od_pins: 0, od_level: u64::MAX, faults: Default::default(), lora_due: false };
        for p in root.get("parts").and_then(Json::as_arr).unwrap_or(&[]) {
            let id = p.str_or("id", "?").to_string();
            let ty = p.str_or("type", "");
            let made = match Self::chip(p, ty, &b.clock, b.cpu) { Some(k) => Ok(Some(k)), None => Self::part(p, ty) };
            match made {
                Ok(Some(kind)) => b.parts.push(Part { id, kind }),
                Ok(None) => {}                                   // host-only part (pot, ldr, ...)
                Err(e) => b.errors.push(format!("{id} ({ty}): {e}")),
            }
        }
        for p in &b.parts { if let Kind::Dht { pin, .. } | Kind::OneWire { pin, .. } = &p.kind { if *pin < 64 { b.od_pins |= 1 << pin; } } }
        let cpu = b.cpu;
        for p in &mut b.parts { if let Kind::Lora { radio, .. } = &mut p.kind { radio.set_cpu(cpu); } }
        if let Some(m) = root.get("probe_mask").and_then(Json::as_str) { b.probe_mask = u64::from_str_radix(m, 16).unwrap_or(u64::MAX); }
        for e in &b.errors { eprintln!("[custom] {e}"); }
        Ok(b)
    }

    /// the I2C chips of devices::i2c_chips (they need the board's clock)
    fn chip(p: &Json, ty: &str, clock: &Arc<AtomicU64>, cpu: f64) -> Option<Kind> {
        use crate::devices::i2c_chips::*;
        let fv = |k: &str, d: f64| p.get(k).and_then(Json::as_f64).unwrap_or(d);
        let (chip, addr): (Box<dyn Chip>, i64) = match ty {
            "bh1750" => (Box::new(Bh1750::new(fv("lux", 300.0))), 0x23),
            "sht31" => (Box::new(Sht31::new(fv("temperature", 22.0), fv("humidity", 45.0))), 0x44),
            "max30102" | "max30105" => (Box::new(Max30102::new(Clock { cycles: clock.clone(), hz: cpu * 1e6 }, p.get("finger").and_then(Json::as_bool).unwrap_or(true),
                                                               fv("bpm", 72.0), fv("spo2", 97.0), fv("temperature", 31.0))), 0x57),
            "scd40" | "scd41" => (Box::new(Scd40::new(fv("co2", 600.0), fv("temperature", 22.0), fv("humidity", 45.0))), 0x62),
            "aht20" => (Box::new(Aht20::new(fv("temperature", 22.0), fv("humidity", 45.0))), 0x38),
            "ds3231" => (Box::new(Ds3231::new(Clock { cycles: clock.clone(), hz: cpu * 1e6 }, p.get("utc").and_then(Json::as_f64).filter(|v| *v > 0.0), fv("temperature", 24.0))), 0x68),
            "ina219" => (Box::new(Ina219::new(fv("volts", 5.0), fv("current_ma", 120.0), fv("shunt_ohm", 0.1))), 0x40),
            "ads1115" => (Box::new(Ads1115::new([fv("a0", 0.0), fv("a1", 0.0), fv("a2", 0.0), fv("a3", 0.0)])), 0x48),
            "at24c32" => (Box::new(At24::new(p.i64_or("size", 4096) as usize)), 0x50),
            "mcp4725" => (Box::new(Mcp4725::new(fv("vref", 3.3))), 0x60),
            "tdeck_keyboard" => (Box::new(TdeckKbd::new()), 0x55),
            "cardkb" => (Box::new(CardKb::new()), 0x5F),
            "mcp23017" => {
                let mut x = Mcp23017::new();
                for i in 0..16 { if fv(&format!("p{i}"), 1.0) < 0.5 { x.inputs &= !(1 << i); } }
                (Box::new(x), 0x20)
            }
            "pca9685" => (Box::new(Pca9685::new()), 0x40),
            "pcf8574" => {
                let mut x = Pcf8574::new();
                for i in 0..8 { if fv(&format!("p{i}"), 1.0) < 0.5 { x.inputs &= !(1 << i); } }
                (Box::new(x), 0x20)
            }
            _ => return None,
        };
        Some(Kind::Chip { chip: Arc::new(Mutex::new(chip)), addr: p.i64_or("addr", addr) as u8, pins: pin_of(p, "sda").zip(pin_of(p, "scl")) })
    }

    fn part(p: &Json, ty: &str) -> Result<Option<Kind>, String> {
        let need = |k: &str| pin_of(p, k).ok_or_else(|| format!("missing pin '{k}'"));
        let spi = || SpiWiring { sclk: pin_of(p, "sclk"), mosi: pin_of(p, "mosi"), cs: pin_of(p, "cs"), dc: pin_of(p, "dc"), rst: pin_of(p, "rst"), bl: pin_of(p, "bl") };
        let num = |k: &str, d: i64| p.i64_or(k, d).max(0) as usize;
        let fnum = |k: &str, d: f64| p.get(k).and_then(Json::as_f64).unwrap_or(d);
        let bool_or = |k: &str, d: bool| match p.get(k) { Some(Json::Bool(v)) => *v, _ => d };
        Ok(Some(match ty {
            "led" => Kind::Led { pin: need("a")?, active: active_of(p, Active::High) },
            "led_matrix" => {
                let rows: Vec<u8> = (1..=16).filter_map(|i| pin_of(p, &format!("r{i}"))).collect();
                let cols: Vec<u8> = (1..=32).filter_map(|i| pin_of(p, &format!("c{i}"))).collect();
                if rows.is_empty() || cols.is_empty() { return Err("needs row pins r1.. and column pins c1..".into()); }
                let share = match p.str_or("resistors", "each") { "rows" => 1, "cols" => 2, _ => 0 };
                Kind::LedMatrix { rows, cols, row_on: p.str_or("row_active", "high") != "low",
                                  col_on: p.str_or("col_active", "low") == "high", share, meter: Mutex::new(MatrixMeter::default()) }
            }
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
            "sx1262" => Kind::Lora { radio: crate::devices::sx1262::Sx1262::new(240.0), cs: need("cs")?, dio1: pin_of(p, "dio1"),
                                      busy: pin_of(p, "busy"), rst: pin_of(p, "rst"), dio1_level: false, armed: None },
            "ili9341" | "st7789" | "st7735" | "ili9488" | "st7796" | "gc9a01" | "st7789_par8" => {
                let s = spi();
                if s.dc.is_none() { return Err("missing pin 'dc'".into()); }
                let (panel, dw, dh, mirror, bgr, inv) = match ty {
                    "ili9341" => (DcsPanel::new(240, 320), 240, 320, (true, false), true, false),
                    "ili9488" => (DcsPanel::new(320, 480), 320, 480, (true, false), true, false),
                    // upright with MADCTL BGR alone (GFX Library for Arduino's rotation 0); modules that want MX
                    // set mirror_x
                    "st7796" => (DcsPanel::new(320, 480), 320, 480, (false, false), true, false),
                    "gc9a01" => (DcsPanel::new(240, 240), 240, 240, (false, true), true, true),
                    "st7735" => (DcsPanel::st7735(), 128, 160, (false, false), false, false),
                    "st7789_par8" => (DcsPanel::st7789(), 170, 320, (false, false), false, true),
                    _ => (DcsPanel::st7789(), 240, 320, (false, false), false, true),
                };
                let (w, h) = (num("width", dw), num("height", dh));
                let win = (num("x_offset", 0), num("y_offset", 0), w.min(panel.cols), h.min(panel.rows));
                let bb = match (s.sclk, s.mosi, s.cs) { (Some(c), Some(m), Some(cs)) => Some(SpiBitBang::new(c, m, cs)), _ => None };
                let rotation = match p.get("rotation") { Some(Json::Int(r)) => Some((*r as u16 / 90 % 4) * 90), _ => None };
                let par = if ty == "st7789_par8" {
                    let mut data = [0u8; 8];
                    for (i, d) in data.iter_mut().enumerate() { *d = need(&format!("d{i}"))?; }
                    Some(Par8 { data, wr: need("wr")?, cs: pin_of(p, "cs"), last_wr: true, latch: false })
                } else { None };
                Kind::Tft { panel, spi: s, bb, win, native_mirror: (bool_or("mirror_x", mirror.0), bool_or("mirror_y", mirror.1)),
                            panel_bgr: bool_or("bgr", bgr), native_invert: bool_or("ips", inv), rotation, frame_ver: 0, par }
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
            "bme280" | "bmp280" => {
                let state = Bme280::new(ty == "bmp280", fnum("temperature", 22.0), fnum("humidity", 45.0), fnum("pressure", 1013.25));
                Kind::Bme { state: Arc::new(Mutex::new(state)), addr: p.i64_or("addr", 0x76) as u8, pins: pin_of(p, "sda").zip(pin_of(p, "scl")) }
            }
            "mpu6050" => {
                let mut m = Mpu6050::new();
                m.accel = [fnum("ax", 0.0), fnum("ay", 0.0), fnum("az", 1.0)];
                m.gyro = [fnum("gx", 0.0), fnum("gy", 0.0), fnum("gz", 0.0)];
                m.temperature = fnum("temperature", 25.0);
                Kind::Mpu { state: Arc::new(Mutex::new(m)), addr: p.i64_or("addr", 0x68) as u8, pins: pin_of(p, "sda").zip(pin_of(p, "scl")) }
            }
            "dht22" | "dht11" => Kind::Dht { pin: need("data")?, dev: Dht::new(ty == "dht11", fnum("temperature", 22.0), fnum("humidity", 45.0)) },
            "hcsr04" => Kind::Sonar { trig: need("trig")?, echo: need("echo")?, dev: HcSr04::new(fnum("distance", 100.0)) },
            "ds18b20" => {
                let serial = p.str_or("id", "x").bytes().fold(0x9e37u64, |a, b| a.wrapping_mul(31).wrapping_add(b as u64));
                Kind::OneWire { pin: need("data")?, dev: Ds18b20::new(fnum("temperature", 22.0), serial) }
            }
            "xpt2046" => Kind::Xpt { dev: Xpt2046::new(), cs: need("cs")?, irq: pin_of(p, "irq"), display: p.str_or("display", "").to_string() },
            "ft6206" | "ft6236" | "gt911" | "cst816" => {
                let (chip, addr) = match ty {
                    "ft6236" => (TouchChip::Focal(0x36), 0x38),
                    "gt911" => (TouchChip::Gt911, crate::devices::touch_i2c::GT911_ADDRESS as i64),
                    "cst816" => (TouchChip::Cst816(match p.str_or("variant", "s") { "t" => 0xb5, "d" => 0xb6, _ => 0xb4 }),
                                 crate::devices::touch_i2c::CST816_ADDRESS as i64),
                    _ => (TouchChip::Focal(0x06), 0x38),
                };
                Kind::Ft { points: Default::default(), addr: p.i64_or("addr", addr) as u8, pins: pin_of(p, "sda").zip(pin_of(p, "scl")),
                           irq: pin_of(p, "irq"), display: p.str_or("display", "").to_string(), chip }
            }
            "sd_card" => {
                let image = p.str_or("image", "");
                if image.is_empty() { return Err("no 'image' file".into()); }
                Kind::Sd { card: SdCard::open(image), cs: need("cs")?, last_cs: true }
            }
            "keypad" => {
                let rows: Vec<u8> = (1..=16).filter_map(|i| pin_of(p, &format!("r{i}"))).collect();
                let cols: Vec<u8> = (1..=16).filter_map(|i| pin_of(p, &format!("c{i}"))).collect();
                // wired to GPIOs, or to a keypad controller's matrix lines ("ctrl", "row0", "col0")
                let ctrl = p.get("ctrl").and_then(Json::as_str).filter(|c| !c.is_empty())
                    .map(|c| (c.to_string(), p.i64_or("row0", 0) as u8, p.i64_or("col0", 0) as u8));
                // behind a controller the keypad's own row/column pins are not used (a stray GPIO would
                // otherwise change the key layout)
                let (rows, cols) = if ctrl.is_some() { (Vec::new(), Vec::new()) } else { (rows, cols) };
                if ctrl.is_none() && (rows.is_empty() || cols.is_empty()) { return Err("needs row pins r1.. and column pins c1.., or a 'ctrl'".into()); }
                let ncols = if cols.is_empty() { num("cols", 4).max(1) } else { cols.len() };
                // labels: a JSON array, words separated by spaces, or one character per key
                let keys: Vec<String> = match p.get("keys") {
                    Some(Json::Arr(a)) => a.iter().filter_map(|k| k.as_str().map(str::to_string)).collect(),
                    Some(Json::Str(s)) if s.contains(' ') => s.split_whitespace().map(str::to_string).collect(),
                    Some(Json::Str(s)) => s.chars().map(|c| c.to_string()).collect(),
                    _ => "123A456B789C*0#D".chars().map(|c| c.to_string()).collect(),
                };
                let n = keys.len().max(rows.len() * cols.len());
                Kind::Keypad { rows, cols, keys, pressed: vec![false; n], ncols, ctrl }
            }
            "tp4056" | "charger" => {
                let usb = match p.get("usb") { Some(Json::Bool(u)) => *u, Some(v) => v.as_f64().map_or(false, |x| x >= 0.5), None => false };
                Kind::Charger { cell: p.str_or("cell", "").to_string(), usb, charge_ma: p.get("charge_ma").and_then(Json::as_f64).unwrap_or(500.0),
                                chrg: pin_of(p, "chrg"), stdby: pin_of(p, "stdby"), levels: (true, true), charging: false, full: false }
            }
            "max17048" | "fuel_gauge" => Kind::Gauge { cell: p.str_or("cell", "").to_string(), addr: p.i64_or("addr", 0x36) as u8,
                                                       pins: pin_of(p, "sda").zip(pin_of(p, "scl")) },
            "battery" | "lipo" => {
                let cell_only = p.str_or("type", "") == "lipo";      // a bare cell: charger and gauge are parts of their own
                let fv = |k: &str, d: f64| p.get(k).and_then(Json::as_f64).unwrap_or(d);
                let mut b = Battery::new(fv("capacity_mah", 2000.0), fv("soc", 80.0) / 100.0);
                b.load_ma = fv("load_ma", 120.0); b.charge_ma = fv("charge_ma", 500.0); b.speed = fv("speed", 60.0).max(0.0);
                b.usb = match p.get("usb") { Some(Json::Bool(u)) => *u, Some(v) => v.as_f64().map_or(false, |x| x >= 0.5), None => false };
                let gauge = !cell_only && !matches!(p.get("gauge"), Some(Json::Bool(false)) | Some(Json::Int(0)));
                Kind::Battery { state: Arc::new(Mutex::new(b)), gauge: gauge.then(|| (p.i64_or("addr", 0x36) as u8, pin_of(p, "sda").zip(pin_of(p, "scl")))),
                                chrg: if cell_only { None } else { pin_of(p, "chrg") }, stdby: if cell_only { None } else { pin_of(p, "stdby") }, adc: pin_of(p, "adc"), ratio: fv("divider", 0.5).clamp(0.01, 1.0),
                                levels: (true, true), adc_sent: -1.0 }
            }
            "tca8418" => {
                Kind::Tca { state: Arc::new(Mutex::new(Tca8418::new())), addr: p.i64_or("addr", 0x34) as u8,
                            pins: pin_of(p, "sda").zip(pin_of(p, "scl")), irq: pin_of(p, "int"), irq_low: false }
            }
            "74hc595" => { let n = num("chain", 1).max(1); Kind::Hc595 { ser: need("ser")?, srclk: need("srclk")?, rclk: need("rclk")?,
                           shift: vec![0; n], outputs: vec![0; n], last_srclk: false, last_rclk: false, latches: 0 } }
            "dc_motor" => Kind::Motor { in1: need("in1")?, in2: need("in2")?, en: pin_of(p, "en"), rpm_max: fnum("rpm", 200.0) },
            "ir_receiver" => Kind::IrRx { pin: need("out")?, next_free: 0, sent: 0 },
            "hx711" => Kind::Hx711 { dout: need("dout")?, sck: need("sck")?, grams: fnum("grams", 0.0), scale: fnum("scale", 420.0),
                                     offset: fnum("offset", 8000.0), count: 0, last_sck: false, value: 0, reads: 0, last_rise: 0 },
            "cardputer_keyboard" => {
                let keys: Vec<String> = CARDPUTER_KEYS.split_whitespace().map(str::to_string).collect();
                let n = keys.len();
                Kind::Hc138Kbd { addr: [need("a0")?, need("a1")?, need("a2")?],
                                 ins: [need("c0")?, need("c1")?, need("c2")?, need("c3")?, need("c4")?, need("c5")?, need("c6")?],
                                 keys, pressed: vec![false; n], applied: [None; 7] }
            }
            "max7219" => Kind::Max { chain: Max7219Chain::new(num("chain", 1).max(1)), din: need("din")?, clk: need("clk")?, cs: need("cs")?,
                                     last_clk: false, last_cs: true },
            "tm1637" => Kind::Tm { dev: Tm1637::new(), clk: need("clk")?, dio: need("dio")? },
            "rotary_encoder" => Kind::Encoder { clk: need("clk")?, dt: need("dt")?, sw: pin_of(p, "sw"), position: 0, pressed: false, next_free: 0 },
            "a4988" => Kind::Stepper { dev: StepDir::new((num("steps_per_rev", 200) * num("microsteps", 1).max(1)) as u32), step: need("step")?, dir: need("dir")?, en: pin_of(p, "en") },
            "uln2003" => Kind::Uln { dev: Uln2003::new(), pins: [need("in1")?, need("in2")?, need("in3")?, need("in4")?] },
            "meshtastic" | "lora_companion" => Kind::Serial { line: SerialLine::new(Box::new(crate::devices::meshtastic::Companion::new(p)), pin_of(p, "rx"), Some(need("tx")?), p.i64_or("baud", 115200) as u32), detect: pin_of(p, "detect"),
                                                   reset: pin_of(p, "reset"), boot: pin_of(p, "boot"), reset_low: false },
            "gps" => Kind::Serial { line: SerialLine::new(Box::new(Gps::new(p)), pin_of(p, "rx"), Some(need("tx")?), p.i64_or("baud", 9600) as u32), detect: None, reset: None, boot: None, reset_low: false },
            "potentiometer" | "pot" | "ldr" | "analog" | "slide_pot" | "joystick" | "resistor" | "label" => return Ok(None),
            // driven from the host (pin levels and ADC voltages): nothing to model in the engine
            "pir" | "reed_switch" | "hall_sensor" | "tilt_switch" | "flame_sensor" | "soil_moisture" | "rain_sensor"
            | "mq2_gas" | "sound_sensor" | "uv_sensor" => return Ok(None),
            // I2S output: the chip's I2S controller captures the samples itself (the audio stream)
            "max98357a" | "pcm5102" | "i2s_speaker" => return Ok(None),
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
        let rot = Self::tft_rot(panel, mirror, rotation);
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

    /// How the module is mounted: explicit, or the rotation that shows the firmware's x axis
    /// running left to right (from MADCTL's MV/MX/MY and the glass's own mirror).
    fn tft_rot(panel: &DcsPanel, mirror: (bool, bool), rotation: Option<u16>) -> u16 {
        rotation.unwrap_or_else(|| {
            let mv = panel.madctl & 0x20 != 0;
            let (mut dx, mut dy) = if mv { (0i32, 1i32) } else { (1, 0) };
            if panel.madctl & 0x40 != 0 { dx = -dx; }
            if panel.madctl & 0x80 != 0 { dy = -dy; }
            if mirror.0 { dx = -dx; }
            if mirror.1 { dy = -dy; }
            match (dx, dy) { (1, 0) => 0, (0, 1) => 270, (-1, 0) => 180, _ => 90 }
        })
    }

    /// A pressed key connects its row and column: a side the MCU drives sets the other side's
    /// input; undriven lines read high (pull-ups). Changed levels go out as edges at `cycle`.
    fn hc138_update(&mut self, cycle: u64, output: u64) {
        let mut sched = Vec::new();
        for p in &mut self.parts {
            let Kind::Hc138Kbd { addr, ins, pressed, applied, .. } = &mut p.kind else { continue };
            let line = addr.iter().enumerate().fold(0u8, |m, (i, &g)| m | ((((output >> g) & 1) as u8) << i));
            let mut low = [false; 7];
            for (idx, &down) in pressed.iter().enumerate() {
                if down { let (l, j) = cardputer_line(idx); if l == line { low[j] = true; } }
            }
            for j in 0..7 {
                let level = !low[j];
                if applied[j] != Some(level) { applied[j] = Some(level); sched.push((ins[j], level)); }
            }
        }
        for (g, v) in sched { self.schedule(g, &[(cycle, v)]); }
    }

    fn keypad_update(&mut self, cycle: u64, enabled: u64, output: u64) {
        // All keypads together: modules often share their row (or column) wires, so the level of
        // a wire is the AND of every pressed contact on it. Pull-ups keep undriven wires high.
        let driven = |g: u8| (enabled >> g) & 1 != 0;
        let lvl = |g: u8| (output >> g) & 1 != 0;
        let mut want: Vec<(u8, bool)> = Vec::new();
        let mut any = false;
        for p in &self.parts {
            let Kind::Keypad { rows, cols, pressed, .. } = &p.kind else { continue };
            any = true;
            for &g in rows.iter().chain(cols.iter()) { if !want.iter().any(|w| w.0 == g) { want.push((g, true)); } }
            for (r, &rg) in rows.iter().enumerate() {
                for (c, &cg) in cols.iter().enumerate() {
                    if !pressed.get(r * cols.len() + c).copied().unwrap_or(false) { continue; }
                    if driven(cg) && !lvl(cg) { if let Some(w) = want.iter_mut().find(|w| w.0 == rg) { w.1 = false; } }
                    if driven(rg) && !lvl(rg) { if let Some(w) = want.iter_mut().find(|w| w.0 == cg) { w.1 = false; } }
                }
            }
        }
        if !any { return; }
        let mut sched = Vec::new();
        for &(g, v) in &want {
            if driven(g) { continue; }                     // an output reads its own drive
            if self.keypad_applied.iter().find(|a| a.0 == g).map(|a| a.1) != Some(v) { sched.push((g, v)); }
        }
        self.keypad_applied = want;
        for (g, v) in sched { self.schedule(g, &[(cycle, v)]); }
    }

    /// Keypad controllers drive INT low while an event waits: follow their state with the pin.
    /// Advance the batteries to now; schedule CHRG/STDBY changes; return divider voltages that changed.
    /// A cell's shared state by part id (a `lipo` or an all-in-one `battery`).
    fn cell_state(&self, id: &str) -> Option<Arc<Mutex<Battery>>> {
        self.parts.iter().find(|p| p.id == id).and_then(|p| match &p.kind { Kind::Battery { state, .. } => Some(state.clone()), _ => None })
    }

    fn battery_sync(&mut self) -> Vec<(u8, f32)> {
        let now = self.now;
        let secs = now as f64 / (self.cpu * 1e6);
        let mut sched = Vec::new();
        let mut adc = Vec::new();
        // chargers feed their cell: USB present, charge current
        let feeds: Vec<(String, bool, f64)> = self.parts.iter().filter_map(|p| match &p.kind {
            Kind::Charger { cell, usb, charge_ma, .. } => Some((cell.clone(), *usb, *charge_ma)), _ => None }).collect();
        for (cell, usb, ma) in &feeds {
            if let Some(st) = self.cell_state(cell) { let mut b = st.lock().unwrap(); b.usb = *usb; b.charge_ma = *ma; }
        }
        for p in &mut self.parts {
            if let Kind::Battery { state, chrg, stdby, adc: apin, ratio, levels, adc_sent, .. } = &mut p.kind {
                let mut b = state.lock().unwrap();
                b.step(secs);
                let lv = (!b.charging(), !b.full());                       // open drain: low = active
                if let Some(g) = chrg { if lv.0 != levels.0 { sched.push((*g, lv.0)); } }
                if let Some(g) = stdby { if lv.1 != levels.1 { sched.push((*g, lv.1)); } }
                *levels = lv;
                if let Some(g) = apin {
                    let v = (b.voltage() * *ratio).min(3.3) as f32;
                    if (v - *adc_sent).abs() > 0.001 { *adc_sent = v; adc.push((*g, v)); }
                }
            }
        }
        // chargers' status outputs follow their cell
        let cells: Vec<(usize, Option<Arc<Mutex<Battery>>>)> = self.parts.iter().enumerate().filter_map(|(i, p)| match &p.kind {
            Kind::Charger { cell, .. } => Some((i, self.cell_state(cell))), _ => None }).collect();
        for (i, st) in cells {
            if let Kind::Charger { usb, chrg, stdby, levels, charging, full, .. } = &mut self.parts[i].kind {
                let (c, f) = st.map_or((false, false), |s| { let b = s.lock().unwrap(); (b.charging(), b.full()) });
                let (c, f) = (c && *usb, f && *usb);
                *charging = c; *full = f;
                let lv = (!c, !f);
                if let Some(g) = chrg { if lv.0 != levels.0 { sched.push((*g, lv.0)); } }
                if let Some(g) = stdby { if lv.1 != levels.1 { sched.push((*g, lv.1)); } }
                *levels = lv;
            }
        }
        for (pin, lvl) in sched { self.schedule(pin, &[(now, lvl)]); }
        adc
    }

    fn tca_irq_sync(&mut self) {
        let now = self.now;
        let mut sched = Vec::new();
        for p in &mut self.parts {
            if let Kind::Tca { state, irq: Some(pin), irq_low, .. } = &mut p.kind {
                let low = state.lock().unwrap().irq();
                if low != *irq_low { *irq_low = low; sched.push((*pin, !low)); }
            }
        }
        for (pin, lvl) in sched { self.schedule(pin, &[(now, lvl)]); }
    }

    /// Insert scheduled input edges for `pin`, keeping the queue in cycle order.
    /// A LoRa radio's DIO1 line brought in line with its state at `now`: later edges dropped (a cancelled receive
    /// must not raise it), the level now, and the next rise its pending events will cause.
    fn lora_resync(&mut self, i: usize, now: u64) {
        let Kind::Lora { radio, dio1: Some(pin), dio1_level, armed, .. } = &mut self.parts[i].kind else { return };
        let pin = *pin;
        radio.advance(now);
        let level = radio.dio1();
        let rise = if level { None } else { radio.dio1_rise_at() };
        let changed = level != *dio1_level;
        *dio1_level = level;
        *armed = rise;
        self.pending.retain(|e| !(e.pin == pin && e.cycle > now));
        if changed { self.schedule(pin, &[(now, level)]); }
        if let Some(t) = rise { self.schedule(pin, &[(t.max(now + 1), true)]); }
    }

    fn schedule(&mut self, pin: u8, edges: &[(u64, bool)]) {
        for &(cycle, level) in edges {
            let i = self.pending.partition_point(|e| e.cycle <= cycle);
            self.pending.insert(i, BoardEdge { cycle, pin, level });
        }
    }

    /// A point on a display (in the frame `displays()` shows) to the glass of that display:
    /// (glass x, glass y, glass width, glass height).
    fn display_to_glass(&self, display: &str, x: u16, y: u16) -> Option<(f64, f64, f64, f64)> {
        for p in &self.parts {
            if p.id != display { continue; }
            if let Kind::Tft { panel, win, native_mirror, rotation, .. } = &p.kind {
                let (w, h) = (win.2 as i64, win.3 as i64);
                let rot = Self::tft_rot(panel, *native_mirror, *rotation);
                let (x, y) = (x as i64, y as i64);
                let (gx, gy) = match rot { 0 => (x, y), 90 => (y, h - 1 - x), 180 => (w - 1 - x, h - 1 - y), _ => (w - 1 - y, x) };
                return Some((gx.clamp(0, w - 1) as f64, gy.clamp(0, h - 1) as f64, w as f64, h as f64));
            }
            if let Kind::Oled { state, .. } = &p.kind {
                let o = state.lock().unwrap();
                return Some((x as f64, y as f64, o.width as f64, o.height as f64));
            }
        }
        None
    }

    /// Touch on a display (or on the touch part itself): the touch controllers that overlay it.
    fn touch_at_display(&mut self, cycle: u64, target: &str, x: u16, y: u16, down: bool) {
        let mut irqs = Vec::new();
        let ids: Vec<(usize, String)> = self.parts.iter().enumerate().filter_map(|(i, p)| match &p.kind {
            Kind::Xpt { display, .. } | Kind::Ft { display, .. } if display == target || p.id == target => Some((i, display.clone())),
            _ => None,
        }).collect();
        for (i, display) in ids {
            let g = self.display_to_glass(&display, x, y);
            match &mut self.parts[i].kind {
                Kind::Xpt { dev, irq, .. } => {
                    let (gx, gy, w, h) = g.unwrap_or((x as f64, y as f64, 240.0, 320.0));
                    dev.set_point(gx, gy, w, h, down);
                    if let Some(pin) = irq { irqs.push((*pin, cycle, !down)); }
                }
                Kind::Ft { points, irq, chip, .. } => {
                    let (gx, gy) = g.map_or((x as f64, y as f64), |g| (g.0, g.1));
                    points.lock().unwrap()[0] = down.then_some((gx as u16, gy as u16));
                    if let Some(pin) = irq {
                        match chip {
                            // GT911 and CST816: a short low pulse for each report (down, moves, the lift), as
                            // on the chips; drivers take it on either edge
                            TouchChip::Gt911 | TouchChip::Cst816(_) => {
                                irqs.push((*pin, cycle, false));
                                irqs.push((*pin, cycle + (self.cpu * 100.0) as u64, true));     // 100 µs
                            }
                            TouchChip::Focal(_) => irqs.push((*pin, cycle, !down)),     // low while touched
                        }
                    }
                }
                _ => {}
            }
        }
        for (pin, at, level) in irqs { self.schedule(pin, &[(at, level)]); }
    }
}

/// Every pin a part is wired to, for the report and the UI.
impl CustomBoard {
    pub fn part_ids(&self) -> Vec<String> { self.parts.iter().map(|p| p.id.clone()).collect() }
}

impl BoardModel for CustomBoard {
    fn name(&self) -> &'static str { "custom" }

    fn gpio_output_at(&mut self, cycle: VirtualCycle, changes: &[(u8, bool)], enabled: u64, output: u64) {
        for p in &mut self.parts {                       // LED matrices: the lit time until now, then the new levels
            if let Kind::LedMatrix { rows, cols, row_on, col_on, share, meter } = &mut p.kind {
                let m = meter.get_mut().unwrap();
                m.integrate(rows, cols, *row_on, *col_on, *share, cycle);
                m.out = output; m.oe = enabled;
            }
        }
        self.oe = enabled;
        let cpu_mhz = self.cpu;
        let mut lora_changed = false;
        let now_s = cycle as f64 / (self.cpu * 1e6);
        // a companion's RESET (open drain): pulled low = output enabled and 0. Switching a pin that already holds 0
        // to an output changes only the enable bit, so this looks at the line's state on every update, not at edges.
        let pulled_low = |g: u8| (enabled >> g) & 1 != 0 && (output >> g) & 1 == 0;
        for p in &mut self.parts {
            if let Kind::Serial { line, reset: Some(r), boot, reset_low, .. } = &mut p.kind {
                let low = pulled_low(*r);
                if low && !*reset_low { line.reset(now_s, boot.is_some_and(|b| pulled_low(b))); }
                *reset_low = low;
            }
        }
        for &(pin, level) in changes {
            self.gpio_events += 1;
            if pin < 64 { if level { self.out |= 1 << pin } else { self.out &= !(1 << pin) } }
            if pin >= 64 || (self.od_pins >> pin) & 1 == 0 { self.push_edge(cycle, pin, level); }
            for p in &mut self.parts {
                match &mut p.kind {
                    Kind::Lora { radio, cs, rst, .. } => {
                        if pin == *cs { if level { radio.end(cycle) } else { radio.begin() } lora_changed = true; }
                        if Some(pin) == *rst && !level { *radio = crate::devices::sx1262::Sx1262::new(cpu_mhz); lora_changed = true; }
                    }
                    Kind::Tft { panel, spi, bb, par, .. } => {
                        if Some(pin) == spi.dc { panel.dc = level; }
                        if Some(pin) == spi.rst && !level { panel.reset(); }
                        if let Some(bb) = bb { if let Some(byte) = bb.pin(pin, level) { panel.byte(byte); } }
                        if let Some(par) = par {
                            if pin == par.wr {
                                // (the byte is read once this write's changes are all in: data and WR may change together)
                                if level && !par.last_wr { par.latch = true; }
                                par.last_wr = level;
                            }
                        }
                    }
                    // the companion's RESET pulled low (open drain): it restarts, into its bootloader if BOOT is low too
                    Kind::Sd { card, cs, last_cs } if pin == *cs => {
                        if level && !*last_cs { card.deselect(); }
                        *last_cs = level;
                    }
                    Kind::Max { chain, din, clk, cs, last_clk, last_cs } => {
                        if pin == *cs {
                            if !level && *last_cs { chain.load_low(); }
                            if level && !*last_cs { chain.latch(); }
                            *last_cs = level;
                        } else if pin == *clk {
                            if level && !*last_clk && !*last_cs { chain.bit((output >> *din) & 1 != 0); }
                            *last_clk = level;
                        }
                    }
                    Kind::Tm { dev, clk, dio } if pin == *clk || pin == *dio => {
                        let line = |g: u8| !((enabled >> g) & 1 != 0 && (output >> g) & 1 == 0);
                        dev.lines(line(*clk), line(*dio));
                    }
                    Kind::Stepper { dev, step, dir, en } if pin == *step => {
                        dev.update(level, (output >> *dir) & 1 != 0, en.map_or(true, |e| (output >> e) & 1 == 0));
                    }
                    Kind::Hc595 { ser, srclk, rclk, shift, outputs, last_srclk, last_rclk, latches } if pin == *srclk || pin == *rclk => {
                        if pin == *srclk {
                            if level && !*last_srclk {
                                // the chain: each register's bit 7 moves into the next one's bit 0
                                let mut carry = (output >> *ser) & 1 != 0;
                                for b in shift.iter_mut() { let out = *b & 0x80 != 0; *b = (*b << 1) | carry as u8; carry = out; }
                            }
                            *last_srclk = level;
                        } else {
                            if level && !*last_rclk { outputs.copy_from_slice(shift); *latches += 1; }
                            *last_rclk = level;
                        }
                    }
                    Kind::Uln { dev, pins } if pins.contains(&pin) => {
                        let mask = pins.iter().enumerate().fold(0u8, |m, (i, &g)| m | (((output >> g) & 1) as u8) << i);
                        dev.coils(mask);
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
        if lora_changed { for i in 0..self.parts.len() { self.lora_resync(i, cycle); } }
        for p in &mut self.parts {                          // parallel panels: the bytes WR latched in this write
            if let Kind::Tft { panel, spi, par: Some(par), .. } = &mut p.kind {
                if par.latch {
                    par.latch = false;
                    if par.cs.is_none_or(|c| (output >> c) & 1 == 0) {
                        panel.dc = spi.dc.is_some_and(|d| (output >> d) & 1 != 0);
                        let b = par.data.iter().enumerate().fold(0u8, |b, (i, &g)| b | (((output >> g) & 1) as u8) << i);
                        panel.byte(b);
                    }
                }
            }
        }
        let mut od = self.od_pins;
        while od != 0 {
            let pin = od.trailing_zeros() as u8;
            od &= od - 1;
            let level = !((enabled >> pin) & 1 != 0 && (output >> pin) & 1 == 0);
            if level != ((self.od_level >> pin) & 1 != 0) {
                if level { self.od_level |= 1 << pin } else { self.od_level &= !(1 << pin) }
                self.push_edge(cycle, pin, level);
            }
        }
        self.now = self.now.max(cycle);
        self.clock.store(self.now, Ordering::Relaxed);
        self.keypad_update(cycle, enabled, output);
        self.hc138_update(cycle, output);
        for p in &mut self.parts {
            if let Kind::Tm { dev, clk, dio } = &mut p.kind {
                let line = |g: u8| !((enabled >> g) & 1 != 0 && (output >> g) & 1 == 0);
                dev.lines(line(*clk), line(*dio));
            }
        }
        // pulse-timed sensors watch how the MCU drives their line
        let cpu = self.cpu;
        let mut sched: Vec<(u8, Vec<(u64, bool)>)> = Vec::new();
        for p in &mut self.parts {
            let mut out = Vec::new();
            let pin = match &mut p.kind {
                Kind::Dht { pin, dev } => { let low = (enabled >> *pin) & 1 != 0 && (output >> *pin) & 1 == 0; dev.line(cycle, low, cpu, &mut out); *pin }
                Kind::OneWire { pin, dev } => { let low = (enabled >> *pin) & 1 != 0 && (output >> *pin) & 1 == 0; dev.line(cycle, low, cpu, &mut out); *pin }
                Kind::Sonar { trig, echo, dev } => { let high = (enabled >> *trig) & 1 != 0 && (output >> *trig) & 1 != 0; dev.trig(cycle, high, cpu, &mut out); *echo }
                _ => continue,
            };
            if !out.is_empty() { sched.push((pin, out)); }
        }
        for (pin, edges) in sched { self.schedule(pin, &edges); }
        // HX711: a bit out on each SCK rise; after the last pulse, busy until the next reading is ready (80 per s)
        let mut hx: Vec<(u8, Vec<(u64, bool)>)> = Vec::new();
        for p in &mut self.parts {
            if let Kind::Hx711 { dout, sck, grams, scale, offset, count, last_sck, value, reads, last_rise } = &mut p.kind {
                let level = (output >> *sck) & 1 != 0 && (enabled >> *sck) & 1 != 0;
                if level && !*last_sck {
                    // a read's pulses come microseconds apart: a rise long after the last one starts a new read
                    // (a stray pulse while the pin is set up is not the start of one)
                    if *count < 24 && cycle.saturating_sub(*last_rise) > (cpu * 100.0) as u64 { *count = 0; }
                    *last_rise = cycle;
                    if *count == 0 { *value = ((*grams * *scale + *offset).round() as i64).clamp(-8388608, 8388607) as i32; }
                    if *count < 24 { hx.push((*dout, vec![(cycle, (*value >> (23 - *count)) & 1 != 0)])); }
                    else { hx.push((*dout, vec![(cycle, true)])); }
                    *count += 1;
                } else if !level && *last_sck && *count >= 25 {
                    *count = 0; *reads += 1;
                    hx.push((*dout, vec![(cycle, true), (cycle + (cpu * 12_500.0) as u64, false)]));
                }
                *last_sck = level;
            }
        }
        for (pin, edges) in hx { self.schedule(pin, &edges); }
    }

    fn next_deadline(&self) -> Option<VirtualCycle> { self.pending.first().map(|e| e.cycle) }
    fn advance_to(&mut self, cycle: VirtualCycle) {
        self.now = self.now.max(cycle); self.clock.store(self.now, Ordering::Relaxed);
        if self.lora_due { self.lora_due = false; let now = self.now; for i in 0..self.parts.len() { self.lora_resync(i, now); } }
    }
    fn take_edges(&mut self) -> Vec<BoardEdge> {
        self.tca_irq_sync();
        let n = self.pending.partition_point(|e| e.cycle <= self.now);
        let due: Vec<BoardEdge> = self.pending.drain(..n).collect();
        for e in &due { self.push_edge(e.cycle, e.pin, e.level); }
        due
    }

    fn touch(&mut self, x: u16, y: u16, down: bool) {
        let target = self.parts.iter().find_map(|p| match &p.kind { Kind::Xpt { display, .. } | Kind::Ft { display, .. } => Some(display.clone()), _ => None });
        if let Some(t) = target { let c = self.now; self.touch_at_display(c, &t, x, y, down); }
    }

    fn part_input(&mut self, cycle: VirtualCycle, id: &str, msg: &Json) {
        self.now = self.now.max(cycle);
        let f = |k: &str| msg.get(k).and_then(Json::as_f64);
        let mut sched_enc: Vec<(u8, u64, bool)> = Vec::new();
        let mut keypad_changed = false;
        let mut hc138_changed = false;
        let mut ir_frames: Vec<(u8, Vec<(u64, bool)>)> = Vec::new();
        let mut ctrl_events: Vec<(String, u8, u8, bool)> = Vec::new();
        if let (Some(x), Some(y)) = (f("x"), f("y")) {
            let down = matches!(msg.get("down"), Some(Json::Bool(true)) | Some(Json::Int(1)));
            self.touch_at_display(cycle, id, x.max(0.0) as u16, y.max(0.0) as u16, down);
            return;
        }
        // {"fault": "nack" | "none"}: the part stops (or starts again) answering on I2C
        if let Some(f) = msg.get("fault").and_then(Json::as_str) {
            self.faults.entry(id.to_string()).or_default().store(f != "none", Ordering::Relaxed);
        }
        for p in &mut self.parts {
            if p.id != id { continue; }
            match &mut p.kind {
                // {"lora_rx": hex, "freq": Hz, "sf", "bw": Hz, "sync", "rssi", "snr"}: a packet on the air reaches it
                Kind::Lora { radio, .. } => {
                    if let Some(h) = msg.get("lora_rx").and_then(Json::as_str) {
                        let data: Vec<u8> = (0..h.len() / 2).filter_map(|i| u8::from_str_radix(&h[2 * i..2 * i + 2], 16).ok()).collect();
                        let air = crate::devices::sx1262::Air {
                            data, freq_hz: f("freq").unwrap_or(radio.freq_hz as f64) as u64, sf: f("sf").unwrap_or(f64::from(radio.sf)) as u8,
                            bw_hz: f("bw").unwrap_or(f64::from(radio.bw_hz())) as u32, sync: f("sync").unwrap_or(f64::from(radio.sync_word())) as u16,
                            rssi: f("rssi").unwrap_or(-70.0) as i16, snr: f("snr").unwrap_or(8.0) as f32 };
                        radio.hear(cycle, air);
                        self.lora_due = true;
                    }
                }
                // {"fault": "write_fail" | "none"} on a card: its block writes fail
                Kind::Sd { card, .. } => { if let Some(f) = msg.get("fault").and_then(Json::as_str) { card.write_fail = f == "write_fail"; } }
                Kind::Bme { state, .. } => state.lock().unwrap().set(f("temperature"), f("humidity"), f("pressure")),
                Kind::Charger { usb, charge_ma, .. } => {
                    if let Some(v) = f("charge_ma") { *charge_ma = v.max(0.0); }
                    match msg.get("usb") { Some(Json::Bool(u)) => *usb = *u, Some(v) => if let Some(x) = v.as_f64() { *usb = x >= 0.5; }, None => {} }
                }
                Kind::Battery { state, .. } => {
                    let mut b = state.lock().unwrap();
                    if let Some(v) = f("soc") { b.soc = (v / 100.0).clamp(0.0, 1.0); }
                    if let Some(v) = f("load_ma") { b.load_ma = v.max(0.0); }
                    if let Some(v) = f("charge_ma") { b.charge_ma = v.max(0.0); }
                    if let Some(v) = f("speed") { b.speed = v.max(0.0); }
                    if let Some(v) = f("capacity_mah") { b.capacity_mah = v.max(1.0); }
                    match msg.get("usb") { Some(Json::Bool(u)) => b.usb = *u, Some(v) => if let Some(x) = v.as_f64() { b.usb = x >= 0.5; }, None => {} }
                }
                Kind::Mpu { state, .. } => {
                    let mut m = state.lock().unwrap();
                    for (i, k) in ["ax", "ay", "az"].iter().enumerate() { if let Some(v) = f(k) { m.accel[i] = v.clamp(-16.0, 16.0); } }
                    for (i, k) in ["gx", "gy", "gz"].iter().enumerate() { if let Some(v) = f(k) { m.gyro[i] = v.clamp(-2000.0, 2000.0); } }
                    if let Some(v) = f("temperature") { m.temperature = v; }
                }
                Kind::Dht { dev, .. } => { if let Some(v) = f("temperature") { dev.temperature = v; } if let Some(v) = f("humidity") { dev.humidity = v; } }
                Kind::Sonar { dev, .. } => { if let Some(v) = f("distance") { dev.distance_cm = v.max(0.0); } }
                Kind::Serial { line, .. } => line.dev.input(msg),
                Kind::Chip { chip, .. } => chip.lock().unwrap().input(msg),
                Kind::Hx711 { grams, scale, offset, .. } => {
                    if let Some(v) = f("grams") { *grams = v; }
                    if let Some(v) = f("scale") { *scale = v; }
                    if let Some(v) = f("offset") { *offset = v; }
                }
                Kind::IrRx { pin, next_free, sent } => {
                    if let Some(code) = f("code") {
                        // NEC: 9 ms mark, 4.5 ms space, 32 bits LSB first (address, ~address, command, ~command),
                        // each a 562 us mark and a 562 us (0) or 1687 us (1) space, then a final mark
                        let code = code as u32;
                        let (addr, cmd) = (((code >> 8) & 0xFF) as u8, (code & 0xFF) as u8);
                        let bytes = [addr, !addr, cmd, !cmd];
                        let us = |u: f64| (self.cpu * u) as u64;
                        let mut t = cycle.max(*next_free) + us(1000.0);
                        let mut e = vec![(t, false)]; t += us(9000.0); e.push((t, true)); t += us(4500.0);
                        for b in bytes { for i in 0..8 {
                            e.push((t, false)); t += us(562.5); e.push((t, true)); t += us(if (b >> i) & 1 != 0 { 1687.5 } else { 562.5 });
                        } }
                        e.push((t, false)); t += us(562.5); e.push((t, true));
                        *next_free = t + us(40_000.0);
                        *sent += 1;
                        let pin = *pin;
                        ir_frames.push((pin, e));
                    }
                }
                Kind::Hc138Kbd { keys, pressed, .. } => {
                    let down = !matches!(msg.get("down"), Some(Json::Bool(false)) | Some(Json::Int(0)));
                    if let Some(k) = msg.get("key").and_then(Json::as_str) {
                        if let Some(i) = keys.iter().position(|x| x == k) { pressed[i] = down; hc138_changed = true; }
                    }
                }
                Kind::OneWire { dev, .. } => { if let Some(v) = f("temperature") { dev.temperature = v; } }
                Kind::Keypad { keys, pressed, ncols, ctrl, .. } => {
                    let down = !matches!(msg.get("down"), Some(Json::Bool(false)) | Some(Json::Int(0)));
                    if let Some(k) = msg.get("key").and_then(Json::as_str) {
                        if let Some(i) = keys.iter().position(|x| x == k) {
                            if i < pressed.len() && pressed[i] != down {
                                pressed[i] = down;
                                keypad_changed = true;
                                if let Some((c, r0, c0)) = ctrl { ctrl_events.push((c.clone(), *r0 + (i / *ncols) as u8, *c0 + (i % *ncols) as u8, down)); }
                            }
                        }
                    }
                }
                Kind::Encoder { clk, dt, sw, position, pressed, next_free } => {
                    if let Some(n) = f("turn") {
                        // one detent = a full quadrature cycle, 2 ms per phase; CW: CLK leads
                        let n = (n as i64).clamp(-200, 200);
                        let phase = (self.cpu * 2000.0) as u64;
                        let mut t = cycle.max(*next_free) + phase;
                        let (a, b) = if n > 0 { (*clk, *dt) } else { (*dt, *clk) };
                        let mut edges = Vec::new();
                        for _ in 0..n.abs() {
                            for (pin, lvl) in [(a, false), (b, false), (a, true), (b, true)] { edges.push((pin, t, lvl)); t += phase; }
                            t += phase;
                        }
                        *next_free = t;
                        *position += n;
                        sched_enc.extend(edges);
                    }
                    if let (Some(pin), Some(Json::Bool(v))) = (sw, msg.get("pressed")) {
                        *pressed = *v;
                        sched_enc.push((*pin, cycle, !*v));
                    }
                }
                _ => {}
            }
        }
        for (pin, t, lvl) in sched_enc { self.schedule(pin, &[(t, lvl)]); }
        for (c, r, col, down) in ctrl_events {
            for p in &mut self.parts { if p.id == c { if let Kind::Tca { state, .. } = &p.kind { state.lock().unwrap().key(r, col, down); } } }
        }
        self.tca_irq_sync();
        if keypad_changed { let (oe, out) = (self.oe, self.out); self.keypad_update(cycle, oe, out); }
        if hc138_changed { let out = self.out; self.hc138_update(cycle, out); }
        for (pin, e) in ir_frames { self.schedule(pin, &e); }
    }

    fn rmt_frame(&mut self, pin: u8, bits: &[bool]) {
        for p in &mut self.parts { if let Kind::Ws2812 { pin: dp, chain, .. } = &mut p.kind { if *dp == pin { chain.from_bits(bits); } } }
    }

    fn uses_spi_pins(&self) -> bool { true }
    fn uses_uart_pins(&self) -> bool { self.parts.iter().any(|p| matches!(p.kind, Kind::Serial { .. })) }
    fn uart_tx(&mut self, cycle: VirtualCycle, route: crate::uart::UartRoute, byte: u8) {
        let now = cycle as f64 / (self.cpu * 1e6);
        for p in &mut self.parts {
            if let Kind::Serial { line, .. } = &mut p.kind {
                if line.rx.is_some_and(|r| route.transmits_on(r)) && route.matches_baud(line.baud) { line.from_chip(now, byte); }
            }
        }
    }
    fn uart_rx(&mut self, cycle: VirtualCycle) -> Vec<crate::uart::UartInput> {
        let cpu = self.cpu;
        let mut v = Vec::new();
        for p in &mut self.parts {
            if let Kind::Serial { line, .. } = &mut p.kind {
                let data = line.to_chip(cycle, cpu);
                if let (Some(tx), false) = (line.tx, data.is_empty()) { v.push(crate::uart::UartInput::new(tx, line.baud, data)); }
            }
        }
        v
    }

    fn spi_transfer_pins(&mut self, _host: u8, pins: SpiPins, tx: &[u8], rx_len: usize) -> Vec<u8> {
        let out = self.out;
        let selected = |s: &SpiWiring| -> bool {
            match s.cs { Some(cs) => (pins.cs >> cs) & 1 != 0, None => s.sclk.is_some_and(|c| (pins.sclk >> c) & 1 != 0) }
        };
        let mut hit = false;
        let mut rx = None;
        let mut who: Option<(String, i32, char)> = None;
        let mut lora_touched = false;
        for p in &mut self.parts {
            match &mut p.kind {
                Kind::Lora { radio, cs, .. } if (pins.cs >> *cs) & 1 != 0 => {
                    // a GPIO chip select (RadioLib) frames the command with its edges; a hardware one, this transfer
                    let gpio_cs = (out >> *cs) & 1 == 0;
                    if !gpio_cs { radio.begin(); }
                    let now = self.now;
                    let r: Vec<u8> = (0..tx.len().max(rx_len)).map(|i| radio.byte(now, tx.get(i).copied().unwrap_or(0))).collect();
                    if !gpio_cs { radio.end(now); }
                    rx = Some(r);
                    lora_touched = true;
                    who = Some((p.id.clone(), *cs as i32, 'x'));
                }
                Kind::Sd { card, cs, .. } if (pins.cs >> *cs) & 1 != 0 => {
                    let n = tx.len().max(rx_len);
                    let r: Vec<u8> = (0..n).map(|i| card.xfer(tx.get(i).copied().unwrap_or(0xff))).collect();
                    rx = Some(r);
                    who = Some((p.id.clone(), *cs as i32, 'x'));
                }
                Kind::Max { chain, cs, .. } if (pins.cs >> *cs) & 1 != 0 => {
                    for &b in tx { chain.byte(b); }
                    if (out >> *cs) & 1 != 0 { chain.latch(); }        // a hardware CS: no GPIO edge will latch it
                    who = Some((p.id.clone(), *cs as i32, 'd'));
                }
                Kind::Xpt { dev, cs, .. } if (pins.cs >> *cs) & 1 != 0 => {
                    rx = Some(dev.transfer(tx, rx_len));
                    who = Some((p.id.clone(), *cs as i32, 'x'));
                }
                Kind::Tft { panel, spi, .. } if selected(spi) => {
                    hit = true;
                    if let Some(dc) = spi.dc { panel.dc = (out >> dc) & 1 != 0; }
                    let r: Vec<u8> = (0..tx.len().max(rx_len)).map(|i| panel.xfer(tx.get(i).copied().unwrap_or(0xff))).collect();
                    if rx_len > 0 { rx = Some(r); }
                    who = Some((p.id.clone(), spi.cs.map_or(-1, i32::from), if panel.dc { 'd' } else { 'c' }));
                }
                Kind::Oled { state, spi: Some((s, _)), .. } if selected(s) => {
                    hit = true;
                    let dc = s.dc.is_some_and(|d| (out >> d) & 1 != 0);
                    let mut o = state.lock().unwrap();
                    for &b in tx { if dc { o.data(b) } else { o.command(b) } }
                    who = Some((p.id.clone(), s.cs.map_or(-1, i32::from), if dc { 'd' } else { 'c' }));
                }
                _ => {}
            }
        }
        if lora_touched { let now = self.now; for i in 0..self.parts.len() { self.lora_resync(i, now); } }
        let (dev, cs, dir) = who.unwrap_or_else(|| {
            let cs = if pins.cs == 0 { -1 } else { pins.cs.trailing_zeros() as i32 };
            (String::new(), cs, 'x')
        });
        if !tx.is_empty() || rx_len > 0 {
            log_bus(&self.bus_log, BusEvent { cycle: self.now, bus: "spi", dev, addr: cs, dir, data: tx[..tx.len().min(BUS_DATA)].to_vec(),
                                             rx: rx.as_ref().map(|r: &Vec<u8>| r[..r.len().min(BUS_DATA)].to_vec()).unwrap_or_default(), len: tx.len().max(rx_len) });
        }
        if hit { self.spi_bytes += tx.len() as u64; }
        match rx { Some(mut r) => { r.resize(rx_len, 0); r } None => vec![0xff; rx_len] }
    }

    fn i2c_devices(&mut self) -> Vec<(u8, u8, Box<dyn I2cDevice>)> {
        // every device behind a tap that records its transactions for the analyzer
        let (log, clock) = (self.bus_log.clone(), self.clock.clone());
        let parts = self.i2c_parts();
        parts.into_iter().map(|(bus, addr, id, dev)| {
            let dead = self.faults.entry(id.clone()).or_default().clone();
            (bus, addr, Box::new(Tap { inner: dev, id, log: log.clone(), clock: clock.clone(), cur: None, dead }) as Box<dyn I2cDevice>)
        }).collect()
    }

    fn take_analog(&mut self) -> Vec<(u8, f32)> { self.battery_sync() }

    fn take_host_messages(&mut self) -> Vec<String> {
        let mut out = Vec::new();
        for p in &mut self.parts {
            if let Kind::Lora { radio, .. } = &mut p.kind {
                for (cycle, a) in std::mem::take(&mut radio.sent) {
                    let hex: String = a.data.iter().map(|b| format!("{b:02x}")).collect();
                    out.push(format!("{{\"t\":\"lora\",\"id\":\"{}\",\"cycle\":{cycle},\"hex\":\"{hex}\",\"freq\":{},\"sf\":{},\"bw\":{},\"sync\":{},\"power\":{}}}",
                                     Self::json_str(&p.id), a.freq_hz, a.sf, a.bw_hz, a.sync, radio.power_dbm));
                }
            }
        }
        out
    }

    fn take_bus_json(&mut self) -> Option<String> {
        let (events, dropped) = { let mut l = self.bus_log.lock().unwrap(); (std::mem::take(&mut l.0), std::mem::take(&mut l.1)) };
        if events.is_empty() && dropped == 0 { return None; }
        let hex = |b: &[u8]| b.iter().map(|x| format!("{x:02x}")).collect::<String>();
        let ev: Vec<String> = events.iter().map(|e| format!("[{},\"{}\",\"{}\",{},\"{}\",\"{}\",{},\"{}\"]",
            e.cycle, e.bus, Self::json_str(&e.dev), e.addr, e.dir, hex(&e.data), e.len, hex(&e.rx))).collect();
        Some(format!("{{\"t\":\"bus\",\"dropped\":{dropped},\"ev\":[{}]}}", ev.join(",")))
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
            Kind::Button { pin, active, pressed } => Some(vec![(*pin, (*active == Active::High) == *pressed)]),
            Kind::Dht { pin, .. } | Kind::OneWire { pin, .. } => Some(vec![(*pin, true)]),      // pulled up
            Kind::Sonar { echo, .. } => Some(vec![(*echo, false)]),
            Kind::Serial { line, detect, .. } => Some(line.tx.map(|t| (t, true)).into_iter().chain(detect.map(|d| (d, false))).collect()),   // idle UART high; DETECT tied low
            Kind::Xpt { irq: Some(pin), dev, .. } => Some(vec![(*pin, !dev.down)]),
            Kind::Ft { irq: Some(pin), .. } => Some(vec![(*pin, true)]),
            Kind::Keypad { rows, cols, .. } => Some(rows.iter().chain(cols.iter()).map(|&g| (g, true)).collect()),
            Kind::Hc138Kbd { ins, .. } => Some(ins.iter().map(|&g| (g, true)).collect()),
            Kind::IrRx { pin, .. } => Some(vec![(*pin, true)]),
            Kind::Hx711 { dout, .. } => Some(vec![(*dout, false)]),          // a reading is ready
            Kind::Lora { dio1, busy, .. } => Some(dio1.iter().chain(busy.iter()).map(|&g| (g, false)).collect()),   // idle, ready
            Kind::Tca { irq: Some(pin), .. } => Some(vec![(*pin, true)]),
            Kind::Battery { chrg, stdby, .. } | Kind::Charger { chrg, stdby, .. } => Some(chrg.iter().chain(stdby.iter()).map(|&g| (g, true)).collect()),   // released
            Kind::Encoder { clk, dt, sw, pressed, .. } => Some([(*clk, true), (*dt, true)].into_iter().chain(sw.map(|s| (s, !*pressed))).collect()),
            _ => None,
        }).flatten().collect()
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
                Kind::LedMatrix { rows, cols, row_on, col_on, share, meter } => {
                    let b = meter.lock().unwrap().report(rows, cols, *row_on, *col_on, *share);
                    let lit = b.iter().filter(|&&x| x > 0.0).count();
                    let v: Vec<String> = b.iter().map(|x| format!("{:.4}", x)).collect();
                    let _ = write!(s, "{{\"rows\":{},\"cols\":{},\"lit\":{lit},\"leds\":[{}]}}", rows.len(), cols.len(), v.join(","));
                }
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
                    // a PWM-driven backlight is on when its duty is above 0 (the GPIO level is stale then)
                    let bl = spi.bl.map_or(true, |b| pwm(b).map_or(self.level(b), |(_, d)| d > 0));
                    // brightness: the backlight pin's PWM duty (a dimmed backlight), else on/off
                    let br = spi.bl.map_or(1.0, |b| pwm(b).map_or(if self.level(b) { 1.0 } else { 0.0 }, |(_, d)| d as f64 / 65535.0));
                    let _ = write!(s, "{{\"on\":{},\"sleeping\":{},\"madctl\":{},\"frames\":{},\"backlight\":{bl},\"brightness\":{br:.3}}}", panel.on, panel.sleeping, panel.madctl, panel.frames);
                }
                Kind::Oled { state, .. } => { let o = state.lock().unwrap(); let _ = write!(s, "{{\"on\":{},\"contrast\":{}}}", o.on, o.contrast); }
                Kind::Bme { state, .. } => {
                    let b = state.lock().unwrap();
                    let _ = write!(s, "{{\"temperature\":{:.2},\"humidity\":{:.2},\"pressure\":{:.2},\"reads\":{}}}", b.temperature, b.humidity, b.pressure, b.reads);
                }
                Kind::Mpu { state, .. } => {
                    let m = state.lock().unwrap();
                    let _ = write!(s, "{{\"ax\":{:.3},\"ay\":{:.3},\"az\":{:.3},\"gx\":{:.2},\"gy\":{:.2},\"gz\":{:.2},\"temperature\":{:.2},\"reads\":{}}}",
                                   m.accel[0], m.accel[1], m.accel[2], m.gyro[0], m.gyro[1], m.gyro[2], m.temperature, m.reads);
                }
                Kind::Dht { dev, .. } => { let _ = write!(s, "{{\"temperature\":{:.2},\"humidity\":{:.2},\"reads\":{}}}", dev.temperature, dev.humidity, dev.reads); }
                Kind::Sonar { dev, .. } => { let _ = write!(s, "{{\"distance\":{:.1},\"pings\":{}}}", dev.distance_cm, dev.pings); }
                Kind::Serial { line, .. } => s.push_str(&line.state()),
                Kind::Chip { chip, .. } => { let _ = write!(s, "{{{}}}", chip.lock().unwrap().state()); }
                Kind::IrRx { sent, .. } => { let _ = write!(s, "{{\"sent\":{sent}}}"); }
                Kind::Hc595 { outputs, latches, .. } => {
                    let o: Vec<String> = outputs.iter().map(|v| v.to_string()).collect();
                    let _ = write!(s, "{{\"outputs\":[{}],\"latches\":{latches}}}", o.join(","));
                }
                Kind::Motor { in1, in2, en, rpm_max } => {
                    let (a, b) = (self.level(*in1) && self.driven(*in1), self.level(*in2) && self.driven(*in2));
                    let speed = match en { Some(e) => duty(*e).map(|(_, d)| d).unwrap_or(if self.level(*e) && self.driven(*e) { 1.0 } else { 0.0 }), None => 1.0 };
                    let dir = if a && !b { 1.0 } else if b && !a { -1.0 } else { 0.0 };
                    let brake = a && b;
                    let _ = write!(s, "{{\"speed\":{:.3},\"rpm\":{:.1},\"brake\":{brake}}}", dir * speed, dir * speed * rpm_max);
                }
                Kind::Hx711 { grams, reads, .. } => { let _ = write!(s, "{{\"grams\":{grams:.1},\"reads\":{reads}}}"); }
                Kind::Lora { radio, .. } => {
                    let mode = format!("{:?}", radio.mode).to_lowercase();
                    let _ = write!(s, "{{\"mode\":\"{mode}\",\"freq\":{},\"sf\":{},\"bw\":{},\"power\":{},\"received\":{}}}",
                                   radio.freq_hz, radio.sf, radio.bw_hz(), radio.power_dbm, radio.received);
                }
                Kind::Hc138Kbd { keys, pressed, .. } => {
                    let down: Vec<String> = keys.iter().zip(pressed).filter(|(_, &d)| d).map(|(k, _)| format!("\"{}\"", Self::json_str(k))).collect();
                    let _ = write!(s, "{{\"pressed\":[{}]}}", down.join(","));
                }
                Kind::OneWire { dev, .. } => { let _ = write!(s, "{{\"temperature\":{:.3},\"conversions\":{}}}", dev.temperature, dev.conversions); }
                Kind::Xpt { dev, .. } => { let _ = write!(s, "{{\"down\":{},\"raw_x\":{},\"raw_y\":{},\"conversions\":{}}}", dev.down, dev.x, dev.y, dev.conversions); }
                Kind::Ft { points, .. } => {
                    let p0 = points.lock().unwrap()[0];
                    match p0 { Some((x, y)) => { let _ = write!(s, "{{\"down\":true,\"x\":{x},\"y\":{y}}}"); } None => { let _ = write!(s, "{{\"down\":false}}"); } }
                }
                Kind::Sd { card, .. } => {
                    let _ = write!(s, "{{\"present\":{},\"blocks\":{},\"reads\":{},\"writes\":{},\"error\":{}}}", card.present(), card.blocks, card.reads, card.writes,
                                   card.error.as_ref().map_or("null".to_string(), |e| format!("\"{}\"", Self::json_str(e))));
                }
                Kind::Battery { state, .. } => {
                    let b = state.lock().unwrap();
                    let _ = write!(s, "{{\"soc\":{:.2},\"voltage\":{:.3},\"current_ma\":{:.0},\"usb\":{},\"charging\":{},\"full\":{},\"load_ma\":{:.0},\"speed\":{}}}",
                                   b.soc * 100.0, b.voltage(), b.current_ma, b.usb, b.charging(), b.full(), b.load_ma, b.speed);
                }
                Kind::Charger { usb, charging, full, charge_ma, cell, .. } => {
                    let _ = write!(s, "{{\"usb\":{},\"charging\":{},\"full\":{},\"charge_ma\":{:.0},\"cell\":\"{}\"}}", usb, charging, full, charge_ma, Self::json_str(cell));
                }
                Kind::Gauge { cell, .. } => {
                    match self.cell_state(cell) {
                        Some(st) => { let b = st.lock().unwrap(); let _ = write!(s, "{{\"soc\":{:.2},\"voltage\":{:.3},\"cell\":\"{}\"}}", b.soc * 100.0, b.voltage(), Self::json_str(cell)); }
                        None => { let _ = write!(s, "{{\"cell\":null}}"); }
                    }
                }
                Kind::Tca { state, irq_low, .. } => {
                    let t = state.lock().unwrap();
                    let _ = write!(s, "{{\"queued\":{},\"events\":{},\"int\":{}}}", t.queued(), t.events, irq_low);
                }
                Kind::Keypad { keys, pressed, .. } => {
                    let down: Vec<String> = keys.iter().zip(pressed.iter()).filter(|(_, &p)| p).map(|(k, _)| format!("\"{}\"", Self::json_str(k))).collect();
                    let _ = write!(s, "{{\"pressed\":[{}]}}", down.join(","));
                }
                Kind::Max { chain, .. } => {
                    let devs: Vec<String> = chain.devices.iter().map(|d| format!("{{\"digits\":[{}],\"decode\":{},\"intensity\":{},\"on\":{},\"test\":{},\"scan\":{}}}",
                        d.digits.iter().map(|x| x.to_string()).collect::<Vec<_>>().join(","), d.decode, d.intensity, !d.shutdown, d.test, d.scan_limit)).collect();
                    let _ = write!(s, "{{\"devices\":[{}],\"updates\":{}}}", devs.join(","), chain.updates);
                }
                Kind::Tm { dev, .. } => {
                    let _ = write!(s, "{{\"segments\":[{}],\"on\":{},\"brightness\":{},\"updates\":{}}}",
                                   dev.segments.iter().map(|x| x.to_string()).collect::<Vec<_>>().join(","), dev.on, dev.brightness, dev.updates);
                }
                Kind::Encoder { position, pressed, .. } => { let _ = write!(s, "{{\"position\":{position},\"pressed\":{pressed}}}"); }
                Kind::Stepper { dev, .. } => { let _ = write!(s, "{{\"position\":{},\"angle\":{:.2},\"steps\":{}}}", dev.position, dev.angle(), dev.steps); }
                Kind::Uln { dev, .. } => { let _ = write!(s, "{{\"position\":{},\"angle\":{:.2},\"steps\":{}}}", dev.position, dev.angle(), dev.steps); }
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
        // (a hardware bus's waveform arrives after the batch it happened in: keep them in time order)
        if self.edges.windows(2).any(|w| w[0].0 > w[1].0) { self.edges.sort_by_key(|e| e.0); }
        (std::mem::take(&mut self.edges), std::mem::take(&mut self.edges_dropped))
    }
    fn wants_bus_wire(&self) -> bool { true }
    fn bus_wire(&mut self, edges: &[(VirtualCycle, u8, bool)]) {
        for &(cycle, pin, level) in edges { self.push_edge(cycle, pin, level); }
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
    fn led_matrix_measures_each_leds_light_and_shared_resistors() {
        // 2 rows (GPIO 1, 2; lit when LOW) x 3 columns (GPIO 3, 4, 5; lit when HIGH), one resistor per row
        let mk = |res: &str| CustomBoard::from_json(&format!(r#"{{"parts":[{{"id":"m","type":"led_matrix","row_active":"low","col_active":"high","resistors":"{res}","pins":{{"r1":1,"r2":2,"c1":3,"c2":4,"c3":5}}}}]}}"#)).unwrap();
        let oe = 0b111110u64;
        let leds = |b: &CustomBoard| -> Vec<f64> {
            let j = b.parts_json(&|_| None).unwrap();
            let i = j.find("\"leds\":[").unwrap() + 8; let k = j[i..].find(']').unwrap() + i;
            j[i..k].split(',').map(|x| x.parse().unwrap()).collect()
        };
        // a row scan: row 1 with columns 1-3 lit, then row 2 with column 1 only, half the time each
        let row_scan = |b: &mut CustomBoard| {
            for k in 0..10u64 {
                b.gpio_output_at(k * 200, &[], oe, 0b111100 | 0b100);        // row1 low (bit1=0), row2 high, cols 3,4,5 high
                b.gpio_output_at(k * 200 + 100, &[], oe, 0b001010);          // row1 high, row2 low, col 3 high
            }
            b.gpio_output_at(2000, &[], oe, 0b000110);                       // all dark
        };
        let mut b = mk("rows");
        row_scan(&mut b);
        let l = leds(&b);
        // row 1's three LEDs share its resistor: a third each, for half the time; row 2's single LED: all of it
        assert!((l[0] - 0.5 / 3.0).abs() < 0.01 && (l[3] - 0.5).abs() < 0.01 && l[4] == 0.0, "{l:?}");
        let mut b = mk("each");
        row_scan(&mut b);
        let l = leds(&b);
        assert!((l[0] - 0.5).abs() < 0.01 && (l[3] - 0.5).abs() < 0.01, "{l:?}");     // own resistors: even
    }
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
    fn keypads_sharing_rows_combine_their_contacts() {
        let mut b = CustomBoard::from_json(r#"{"parts":[
            {"id":"l","type":"keypad","pins":{"r1":4,"r2":5,"c1":15,"c2":16},"keys":"a b c d"},
            {"id":"r","type":"keypad","pins":{"r1":4,"r2":5,"c1":1,"c2":2},"keys":["ESC","x","ENTER","y"]}]}"#).unwrap();
        b.part_input(0, "r", &parse_json(r#"{"key":"ENTER","down":true}"#).unwrap());      // row 2, column 1 of 'r'
        // the scan drives column GPIO1 low: row 2 (GPIO5) must read low, row 1 high
        b.gpio_output_at(100, &[(1, false)], 1 << 1, 0);
        b.advance_to(100);
        let e = b.take_edges();
        assert!(e.iter().any(|e| e.pin == 5 && !e.level), "{e:?}");
        assert!(!e.iter().any(|e| e.pin == 4 && !e.level));
        // the other keypad's column driven low: nothing pressed there, rows stay high
        b.gpio_output_at(200, &[(1, true), (15, false)], 1 << 15, 1 << 1);
        b.advance_to(200);
        let e = b.take_edges();
        assert!(e.iter().any(|e| e.pin == 5 && e.level), "{e:?}");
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

impl CustomBoard {
    /// The I2C devices of the parts, with the id of the part each belongs to.
    fn i2c_parts(&self) -> Vec<(u8, u8, String, Box<dyn I2cDevice>)> {
        let mut v: Vec<(u8, u8, String, Box<dyn I2cDevice>)> = Vec::new();
        for p in &self.parts {
            match &p.kind {
                // with pins, attach to both controllers: the one the firmware routes to those pins answers
                Kind::Oled { state, i2c: Some((addr, pins)), .. } => {
                    let buses: &[u8] = if pins.is_some() { &[0, 1] } else { &[0] };
                    for &bus in buses { v.push((bus, *addr, p.id.clone(), Box::new(OledI2c::new(state.clone(), *pins)))); }
                }
                Kind::Bme { state, addr, pins } => {
                    let buses: &[u8] = if pins.is_some() { &[0, 1] } else { &[0] };
                    for &bus in buses { v.push((bus, *addr, p.id.clone(), Box::new(RegI2c::new(state.clone(), *pins)))); }
                }
                Kind::Gauge { cell, addr, pins } => {
                    if let Some(st) = self.cell_state(cell) {
                        let buses: &[u8] = if pins.is_some() { &[0, 1] } else { &[0] };
                        for &bus in buses { v.push((bus, *addr, p.id.clone(), Box::new(Max17048I2c::new(st.clone(), *pins)))); }
                    }
                }
                Kind::Battery { state, gauge: Some((addr, pins)), .. } => {
                    let buses: &[u8] = if pins.is_some() { &[0, 1] } else { &[0] };
                    for &bus in buses { v.push((bus, *addr, p.id.clone(), Box::new(Max17048I2c::new(state.clone(), *pins)))); }
                }
                Kind::Tca { state, addr, pins, .. } => {
                    let buses: &[u8] = if pins.is_some() { &[0, 1] } else { &[0] };
                    for &bus in buses { v.push((bus, *addr, p.id.clone(), Box::new(RegI2c::new(state.clone(), *pins)))); }
                }
                Kind::Mpu { state, addr, pins } => {
                    let buses: &[u8] = if pins.is_some() { &[0, 1] } else { &[0] };
                    for &bus in buses { v.push((bus, *addr, p.id.clone(), Box::new(RegI2c::new(state.clone(), *pins)))); }
                }
                Kind::Ft { points, addr, pins, chip, display, .. } => {
                    let buses: &[u8] = if pins.is_some() { &[0, 1] } else { &[0] };
                    for &bus in buses {
                        let inner: Box<dyn I2cDevice> = match chip {
                            TouchChip::Focal(id) => {
                                let mut d = Ft5x06::new(points.clone());
                                d.start(false); d.write(0xa3); d.write(*id);        // FT62x6 chip id
                                d.start(false); d.write(0xa8); d.write(0x11);       // FocalTech
                                Box::new(d)
                            }
                            TouchChip::Gt911 => {                                   // its configuration: the glass it covers
                                let (w, h) = self.display_to_glass(display, 0, 0).map_or((320, 240), |g| (g.2 as u16, g.3 as u16));
                                Box::new(crate::devices::touch_i2c::Gt911::new(points.clone(), w, h))
                            }
                            TouchChip::Cst816(id) => Box::new(crate::devices::touch_i2c::Cst816::new(points.clone(), *id)),
                        };
                        v.push((bus, *addr, p.id.clone(), Box::new(PinnedFt { inner, pins: *pins })));
                    }
                }
                Kind::Chip { chip, addr, pins } => {
                    let buses: &[u8] = if pins.is_some() { &[0, 1] } else { &[0] };
                    for &bus in buses { v.push((bus, *addr, p.id.clone(), Box::new(crate::devices::i2c_chips::ChipI2c { chip: chip.clone(), pins: *pins }))); }
                }
                Kind::Lcd { state, addr, pins } => {
                    let buses: &[u8] = if pins.is_some() { &[0, 1] } else { &[0] };
                    for &bus in buses { v.push((bus, *addr, p.id.clone(), Box::new(Pcf8574Lcd::new(state.clone(), *pins)))); }
                }
                _ => {}
            }
        }
        v
    }
}

/// The FT5x06 model with a pin binding, for boards that wire it to chosen I2C pins.
/// The capacitive touch controllers (Kind::Ft): the same fingers, each chip's own registers.
#[derive(Clone, Copy)]
enum TouchChip { Focal(u8), Gt911, Cst816(u8) }

struct PinnedFt { inner: Box<dyn I2cDevice>, pins: Option<(u8, u8)> }
impl I2cDevice for PinnedFt {
    fn pins(&self) -> Option<(u8, u8)> { self.pins }
    fn start(&mut self, read: bool) -> bool { self.inner.start(read) }
    fn write(&mut self, b: u8) -> bool { self.inner.write(b) }
    fn read(&mut self) -> u8 { self.inner.read() }
    fn stop(&mut self) { self.inner.stop() }
}
