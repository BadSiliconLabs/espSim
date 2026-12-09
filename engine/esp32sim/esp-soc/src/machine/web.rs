//! Browser input validation and publication of machine state.
use super::*;
use crate::web::{frame, json_escape};

/// `[[r,g,b],…]` for the web protocol.
fn leds_json(leds: &[[u8; 3]]) -> String {
    leds.iter().map(|c| format!("[{},{},{}]", c[0], c[1], c[2])).collect::<Vec<_>>().join(",")
}

fn display_message(width: u32, height: u32, pixels: &[u16]) -> Vec<u8> {
    let mut message = Vec::with_capacity(5 + pixels.len() * 2);
    message.extend_from_slice(&[1, width as u8, (width >> 8) as u8, height as u8, (height >> 8) as u8]);
    message.extend(pixels.iter().flat_map(|pixel| pixel.to_le_bytes()));
    message
}

fn camera_message(rgb: &[u8]) -> Vec<u8> {
    let mut message = Vec::with_capacity(5 + rgb.len());
    message.extend_from_slice(&[4, 64, 1, 240, 0]); // 320 by 240 preview, little-endian u16
    message.extend_from_slice(rgb);
    message
}

impl<S: Soc> Machine<S> {
    // ------------------------------------------------------------------ web UI
    /// Send display / audio / ring updates to the browser (called ~50x per emulated second).
    pub(super) fn web_push(&mut self) {
        if self.rt.log {
            let now = std::time::Instant::now();
            let (i0, i1) = (self.cores[0].insn_count(), self.cores.get(1).map_or(0, |c| c.insn_count()));
            if let Some(last) = self.rt.log_last {
                let dt = now.duration_since(last).as_secs_f64() * 1e3;
                if dt > 40.0 {
                    let (p0, p1) = (self.cores[0].pc(), self.cores.get(1).map_or(0, |c| c.pc()));
                    eprintln!("[rt] t={:.2}s window took {:.0} ms: core0 {} insns (pc {:08x} {}), core1 {} insns (pc {:08x} {})", self.seconds(), dt,
                              i0 - self.rt.log_insns.0, p0, self.sym(p0), i1 - self.rt.log_insns.1, p1, self.sym(p1));
                }
            }
            self.rt.log_last = Some(now); self.rt.log_insns = (i0, i1);
        }
        let Some(w) = self.web.clone() else { return };
        self.drain_console();
        let board = self.bus.board_ref();
        let displays = board.displays();
        let multi = !displays.is_empty();
        let ver = if multi { self.ws.px_sent } else { board.display_version() };
        // Prefer one quiet push interval for pixel streams, but never defer a changed frame
        // twice: continuous drawing must remain visible. This is a UI snapshot, not scanout.
        let changed = ver != self.ws.px_sent;
        let due = changed && (!board.display_quiet_push() || ver == self.ws.px_pending || self.ws.px_deferred);
        self.ws.px_pending = ver;
        self.ws.px_deferred = changed && !due;
        if due {
            if let Some((w_, h_, px, _)) = board.display() {
                self.ws.px_sent = ver;
                w.send_binary(&display_message(w_, h_, &px));
            }
        }
        // espSim: one type-6 frame per display of a custom board, `parts` state, probe edges
        self.ws.disp_sent.resize(displays.len(), u64::MAX);
        for (i, (_, dw, dh, px, v)) in displays.iter().enumerate() {
            if self.ws.disp_sent[i] == *v { continue; }
            self.ws.disp_sent[i] = *v;
            let mut m = Vec::with_capacity(6 + px.len() * 2);
            m.extend_from_slice(&[6, i as u8, *dw as u8, (*dw >> 8) as u8, *dh as u8, (*dh >> 8) as u8]);
            m.extend(px.iter().flat_map(|p| p.to_le_bytes()));
            w.send_binary(&m);
        }
        {
            let bus = &self.bus;
            let pwm = |pin: u8| bus.pwm_output(pin);
            if let Some(parts) = bus.board_ref().parts_json(&pwm) {
                if parts != self.ws.parts_last { w.send_text(&parts); self.ws.parts_last = parts; }
            }
        }
        if let Some(bus) = self.bus.board().take_bus_json() { w.send_text(&bus); }
        for m in self.bus.board().take_host_messages() { w.send_text(&m); }
        for (pin, v) in self.bus.board().take_analog() {               // a battery's divider and the like
            self.bus.analog_set(pin, esp_periph::AnalogSource::Const(v.clamp(0.0, 3.3)));
        }
        let (edges, dropped) = self.bus.board().take_probe_edges();
        if !edges.is_empty() || dropped > 0 {
            for chunk in edges.chunks(50_000) {
                let mut m = Vec::with_capacity(5 + chunk.len() * 10);
                m.push(7); m.extend_from_slice(&(dropped.min(u32::MAX as u64) as u32).to_le_bytes());
                for &(c, p, l) in chunk { m.extend_from_slice(&c.to_le_bytes()); m.push(p); m.push(l as u8); }
                w.send_binary(&m);
            }
            if edges.is_empty() { let mut m = vec![7]; m.extend_from_slice(&(dropped.min(u32::MAX as u64) as u32).to_le_bytes()); w.send_binary(&m); }
        }
        let board = self.bus.board_ref();
        if self.ws.cam_pushed != self.bus.camera_frames() / 20 || !self.ws.cam_sent {
            if let Some(rgb) = board.camera_preview(320, 240) {
                w.send_binary(&camera_message(&rgb)); self.ws.cam_sent = true;
            }
            self.ws.cam_pushed = self.bus.camera_frames() / 20;
        }
        let (pcm, rate) = self.bus.audio();
        if pcm.len() > self.ws.audio_sent {
            let chunk = &pcm[self.ws.audio_sent..];
            let mut b = vec![2u8];
            b.extend_from_slice(&rate.to_le_bytes());
            for s in chunk { b.extend_from_slice(&s.to_le_bytes()); }
            w.send_binary(&b);
            self.ws.audio_sent = pcm.len();
        }
        if let Some(tap) = &self.net_tap {
            let live = tap.lock().unwrap().take_live();
            // nobody to show them to: a page that connects later sees the frames from then on
            if w.needs_hello() && w.clients() == 0 { drop(live); } else { for m in live { w.send_binary(&m); } }
        }
        let board = self.bus.board_ref();
        let grids: Vec<(&'static str, Vec<[u8; 3]>, u64)> =
            board.led_grids().into_iter().map(|(id, leds, updates)| (id, leds.to_vec(), updates)).collect();
        self.ws.grid_updates.resize(grids.len(), u64::MAX);
        for (i, (id, leds, updates)) in grids.iter().enumerate() {
            if self.ws.grid_updates[i] == *updates { continue; }
            self.ws.grid_updates[i] = *updates;
            w.send_text(&format!("{{\"t\":\"grid\",\"id\":\"{}\",\"leds\":[{}]}}", id, leds_json(leds)));
        }
        let board = self.bus.board_ref();
        if let Some((leds, updates)) = board.leds() { if updates != self.ws.ring_updates {
            self.ws.ring_updates = updates;
            w.send_text(&format!("{{\"t\":\"ring\",\"leds\":[{}]}}", leds_json(leds)));
        } }
        // snapshot for late-joining clients: backlog, frame, ring
        if w.needs_hello() {
            let mut hello: Vec<Vec<u8>> = Vec::new();
            hello.push(frame(1, format!("{{\"t\":\"serial\",\"src\":\"uart0\",\"data\":\"{}\"}}", json_escape(&String::from_utf8_lossy(&self.console.uart0))).as_bytes()));
            hello.push(frame(1, format!("{{\"t\":\"serial\",\"src\":\"usb\",\"data\":\"{}\"}}", json_escape(&String::from_utf8_lossy(&self.console.usb))).as_bytes()));
            let ids: Vec<String> = board.displays().iter().map(|d| format!("\"{}\"", json_escape(&d.0))).collect();
            hello.push(frame(1, format!("{{\"t\":\"board\",\"name\":\"{}\",\"chip\":\"{}\",\"hz\":{},\"displays\":[{}],\"cycle\":{}}}", board.name(), S::NAME, S::CPU_HZ, ids.join(","), self.bus.cycles()).as_bytes()));
            for (i, (_, dw, dh, px, _)) in board.displays().iter().enumerate() {
                let mut m = vec![6, i as u8, *dw as u8, (*dw >> 8) as u8, *dh as u8, (*dh >> 8) as u8];
                m.extend(px.iter().flat_map(|p| p.to_le_bytes()));
                hello.push(frame(2, &m));
            }
            if !self.ws.parts_last.is_empty() { hello.push(frame(1, self.ws.parts_last.as_bytes())); }
            if self.net_tap.as_ref().is_some_and(|t| t.lock().unwrap().live_enabled()) { hello.push(frame(1, b"{\"t\":\"netmon\",\"linktype\":1}")); }
            if !multi { if let Some((w_, h_, px, _)) = board.display() { hello.push(frame(2, &display_message(w_, h_, &px))); } }
            if let Some(rgb) = board.camera_preview(320, 240) { hello.push(frame(2, &camera_message(&rgb))); }
            if let Some((leds, _)) = board.leds() { hello.push(frame(1, format!("{{\"t\":\"ring\",\"leds\":[{}]}}", leds_json(leds)).as_bytes())); }
            for (id, leds, _) in board.led_grids() { hello.push(frame(1, format!("{{\"t\":\"grid\",\"id\":\"{}\",\"leds\":[{}]}}", id, leds_json(leds)).as_bytes())); }
            w.set_hello(hello);
        }
        w.send_text(&format!("{{\"t\":\"stat\",\"time\":{:.2},\"insns\":{},\"frames\":{},\"behind\":{:.2},\"resyncs\":{},\"speed\":{},\"cam\":{},\"gpio_in\":\"{:x}\",\"cycle\":{},\"sleep\":{}}}", self.seconds(), self.insns(), board.display_frames(), self.rt.behind, self.rt.resyncs, self.rt.speed.map_or_else(|| "null".to_string(), |s| format!("{:.3}", s)), self.bus.camera_frames(), self.bus.gpio_input(), self.bus.cycles(), self.bus.sleep_state()));
    }

    pub(super) fn poll_camera_input(&mut self) {
        if let Some(input) = &self.camera_input {
            let picture = input.lock().unwrap().take();
            if let Some(picture) = picture {
                if let Err(error) = self.bus.board().set_camera_picture(picture) { eprintln!("[camera] {error}"); }
            }
        }
    }

    // Host input is accepted at run boundaries without advancing device time. The periodic
    // poll remains necessary for native callers that run continuously rather than in slices.
    pub(super) fn web_poll_input(&mut self) {
        self.poll_camera_input();
        let Some(w) = self.web.clone() else { return };
        use crate::json::{parse_json, Json};
        for b in w.poll_incoming_bin() {
            // type 3: camera picture from the browser — [3][w u16 le][h u16 le][RGBA...]
            if b.len() >= 5 && b[0] == 3 {
                let wd = u16::from_le_bytes([b[1], b[2]]) as u32;
                let ht = u16::from_le_bytes([b[3], b[4]]) as u32;
                if let Some(picture) = crate::picture::Picture::from_rgba(wd, ht, &b[5..]) {
                    if let Err(error) = self.bus.board().set_camera_picture(picture) {
                        w.send_text(&format!("{{\"t\":\"camera-error\",\"message\":\"{error}\"}}"));
                    }
                }
            }
        }
        if let Some(t) = self.ws.step_until {
            if self.bus.cycles() >= t {
                self.ws.step_until = None;
                self.ws.paused = true;
                w.send_text(&format!("{{\"t\":\"paused\",\"v\":true,\"time\":{:.6}}}", self.seconds()));
            }
        }
        loop {
        for m in w.poll_incoming() {
            let Ok(message) = parse_json(&m) else { continue };
            let field = |key| message.get(key).and_then(Json::scalar_text);
            let t = field("t").unwrap_or_default();
            match t.as_str() {
                "btn" => { let pin: u8 = field("pin").and_then(|x| x.parse().ok()).unwrap_or(0); let v = field("v").unwrap_or_default() == "1";
                           self.bus.gpio_set_input(pin, !v); *self.bus.irq_dirty() = true;
                           let c = self.bus.cycles(); self.bus.board().host_input(c, pin, !v); }
                // espSim: a pad level (switches, any GPIO), a pad voltage, the probe mask, pause
                "gpio" => { let pin: u8 = field("pin").and_then(|x| x.parse().ok()).unwrap_or(0); let l = matches!(field("level").as_deref(), Some("1" | "true"));
                            self.bus.gpio_set_input(pin, l); *self.bus.irq_dirty() = true;
                            let c = self.bus.cycles(); self.bus.board().host_input(c, pin, l); }
                "adc" => { let pin: u8 = field("pin").and_then(|x| x.parse().ok()).unwrap_or(0); let v: f32 = field("v").and_then(|x| x.parse().ok()).unwrap_or(0.0);
                           self.bus.analog_set(pin, esp_periph::AnalogSource::Const(v.clamp(0.0, 3.3))); }
                // espSim fault: noise on the ADC, {"t":"adc_noise","mv":N} (0 turns it off)
                "adc_noise" => { let mv: f32 = field("mv").and_then(|x| x.parse().ok()).unwrap_or(0.0); self.bus.analog_noise(mv / 1000.0); }
                // espSim faults: {"t":"wifi_conditions","signal":-85,"loss":20} (signal "" = the default -40 dBm, loss in %)
                "wifi_conditions" => {
                    let sig: Option<i8> = field("signal").and_then(|x| x.parse().ok());
                    let loss: u8 = field("loss").and_then(|x| x.parse().ok()).unwrap_or(0);
                    if let Err(e) = self.bus.wifi_conditions(sig, loss) { w.send_text(&format!("{{\"t\":\"error\",\"msg\":\"{}\"}}", json_escape(&e))); }
                }
                // {"t":"brownout"}: the supply sagged below the brown-out level: the message ESP-IDF's detector prints, then a
                // reset with the brown-out cause (esp_reset_reason() == ESP_RST_BROWNOUT, the ROM shows BROWNOUT_RST)
                // espSim's profiler (--profile-blocks): {"t":"profile","reset":true|false} answers with the report so far
                "profile" => {
                    let reset = matches!(field("reset").as_deref(), Some("1" | "true"));
                    let cx = crate::observe::Ctx { symbols: &self.symbols, cycles: self.bus.cycles(), cpu_hz: S::CPU_HZ };
                    let mut text = String::new();
                    let mut found = false;
                    for o in &mut self.observers {
                        if o.name() == "profile-blocks" { found = true; text += &o.report(&cx); if reset { o.reset(); } }
                    }
                    w.send_text(&format!("{{\"t\":\"profile\",\"available\":{},\"text\":\"{}\"}}", found, json_escape(&text)));
                }
                // {"t":"blocks"}: every block the profiler has seen, as "pc,insns,runs;..." (line coverage)
                "blocks" => {
                    let mut out = String::new();
                    for o in &self.observers {
                        if o.name() == "profile-blocks" {
                            for (pc, n, r) in o.blocks() { out += &format!("{:x},{},{};", pc, n, r); }
                        }
                    }
                    w.send_text(&format!("{{\"t\":\"blocks\",\"data\":\"{}\"}}", out));
                }
                // espSim's GDB server (--gdb): {"t":"dbg_break","pc":N,"on":true}, dbg_cont, dbg_step,
                // dbg_regs {"core":N}, dbg_mem {"addr":N,"len":N}
                "dbg_break" | "dbg_cont" | "dbg_step" | "dbg_regs" | "dbg_mem" | "dbg_watch" | "dbg_write" | "dbg_setreg" if self.gdb.is_some() => {
                    let num = |k: &'static str| field(k).and_then(|x| x.parse::<u64>().ok());
                    let ctl = self.gdb.clone().unwrap();
                    match t.as_str() {
                        "dbg_break" => {
                            let pc = num("pc").unwrap_or(0) as u32;
                            let mut c = ctl.lock().unwrap();
                            if matches!(field("on").as_deref(), Some("true" | "1")) { c.breaks.insert(pc); } else { c.breaks.remove(&pc); }
                        }
                        "dbg_cont" | "dbg_step" => {
                            {
                                let mut c = ctl.lock().unwrap();
                                c.skip = c.stopped.take();
                                c.step = if t == "dbg_step" { c.skip.map(|(core, _)| core).or(Some(num("core").unwrap_or(0) as usize)) } else { None };
                            }
                            if self.ws.paused { self.ws.paused = false; self.rt_resync(); }
                        }
                        "dbg_watch" => {                   // {"addr":N,"len":N,"on":true}
                            let addr = num("addr").unwrap_or(0) as u32;
                            let len = num("len").unwrap_or(4).clamp(1, 8) as u32;
                            let now: Vec<u8> = (0..len).map(|i| self.bus.read8_unpriced(addr.wrapping_add(i)).unwrap_or(0)).collect();
                            let mut c = ctl.lock().unwrap();
                            if matches!(field("on").as_deref(), Some("true" | "1")) { c.watches.insert(addr, (len, now)); } else { c.watches.remove(&addr); }
                        }
                        "dbg_write" => {                   // {"addr":N,"hex":"..."}
                            let addr = num("addr").unwrap_or(0) as u32;
                            let bytes = crate::web::hex_decode(&field("hex").unwrap_or_default()).unwrap_or_default();
                            let ok = bytes.iter().enumerate().all(|(i, b)| self.bus.write8_unpriced(addr.wrapping_add(i as u32), *b).is_ok());
                            w.send_text(&format!("{{\"t\":\"dbg_mem\",\"addr\":{},\"ok\":{},\"hex\":\"\"}}", addr, ok));
                        }
                        "dbg_setreg" => {                  // {"core":N,"name":"ar7","value":N}: a debugger's register write
                            let core = (num("core").unwrap_or(0) as usize).min(self.cores.len() - 1);
                            let name = field("name").unwrap_or_default();
                            let ok = self.cores[core].set_debug_reg(&name, num("value").unwrap_or(0) as u32);
                            w.send_text(&format!("{{\"t\":\"dbg_setreg\",\"ok\":{}}}", ok));
                        }
                        "dbg_regs" => {
                            let core = (num("core").unwrap_or(0) as usize).min(self.cores.len() - 1);
                            let mut regs = Vec::new();
                            self.cores[core].debug_regs(&mut regs);
                            let body: Vec<String> = regs.iter().map(|(n, v)| format!("\"{}\":{}", n, v)).collect();
                            w.send_text(&format!("{{\"t\":\"dbg_regs\",\"core\":{},\"regs\":{{{}}}}}", core, body.join(",")));
                        }
                        _ => {
                            let addr = num("addr").unwrap_or(0) as u32;
                            let len = num("len").unwrap_or(0).min(4096) as u32;
                            let mut hex = String::new();
                            let mut ok = true;
                            for i in 0..len {
                                match self.bus.read8_unpriced(addr.wrapping_add(i)) { Ok(b) => hex += &format!("{:02x}", b), Err(_) => { ok = false; break; } }
                            }
                            w.send_text(&format!("{{\"t\":\"dbg_mem\",\"addr\":{},\"ok\":{},\"hex\":\"{}\"}}", addr, ok, hex));
                        }
                    }
                }
                // {"t":"air","hex":...}: a frame another simulated board sent (ESP-NOW), heard next
                "air" => {
                    if let Some(raw) = crate::web::hex_decode(&field("hex").unwrap_or_default()) {
                        self.bus.inject_air_frame(&raw);
                        *self.bus.irq_dirty() = true;
                    }
                }
                // {"t":"lan","hex":...}: an IPv4 packet another board on the shared subnet sent here
                "lan" => {
                    if let Some(raw) = crate::web::hex_decode(&field("hex").unwrap_or_default()) {
                        self.bus.inject_lan_packet(&raw);
                        *self.bus.irq_dirty() = true;
                    }
                }
                "brownout" => {
                    w.send_text("{\"t\":\"serial\",\"src\":\"uart0\",\"data\":\"\\r\\nBrownout detector was triggered\\r\\n\\r\\n\"}");
                    self.button_reset = true;
                    self.bus.request_reset(15);
                    *self.bus.irq_dirty() = true;
                }
                // espSim: run faster or slower than real time (emulated seconds per wall second)
                "speed" => { if let Some(x) = field("x").and_then(|x| x.parse::<f64>().ok()) { self.rt.factor = x.clamp(0.01, 100.0); self.rt_resync(); } }
                "probe" => { if let Some(m) = field("mask").and_then(|m| u64::from_str_radix(m.trim_start_matches("0x"), 16).ok()) { self.bus.board().set_probe_mask(m); } }
                // espSim: a client (re)announces itself: resend the board, every display and the parts state
                "hello" => {
                    let board = self.bus.board_ref();
                    let ids: Vec<String> = board.displays().iter().map(|d| format!("\"{}\"", json_escape(&d.0))).collect();
                    w.send_text(&format!("{{\"t\":\"board\",\"name\":\"{}\",\"chip\":\"{}\",\"hz\":{},\"displays\":[{}],\"cycle\":{}}}", board.name(), S::NAME, S::CPU_HZ, ids.join(","), self.bus.cycles()));
                    self.ws.disp_sent.iter_mut().for_each(|v| *v = u64::MAX);
                    self.ws.parts_last.clear();
                }
                // espSim: a sensor value or a touch for one part of a custom board
                "part" => {
                    let id = field("id").unwrap_or_default();
                    let c = self.bus.cycles();
                    self.bus.board().part_input(c, &id, &message);
                    *self.bus.irq_dirty() = true;
                }
                // espSim: write the flash to a host file (the app keeps a board's flash between runs)
                "save_flash" => {
                    let path = field("path").unwrap_or_default();
                    let result = match self.bus.flash_contents() {
                        Some(data) if !path.is_empty() => std::fs::write(&path, data).map_err(|e| e.to_string()),
                        Some(_) => Err("no path".into()),
                        None => Err("this chip has no flash access".into()),
                    };
                    match result {
                        Ok(()) => w.send_text(&format!("{{\"t\":\"flash_saved\",\"ok\":true,\"path\":\"{}\"}}", json_escape(&path))),
                        Err(e) => w.send_text(&format!("{{\"t\":\"flash_saved\",\"ok\":false,\"error\":\"{}\"}}", json_escape(&e))),
                    }
                }
                "pause" => { self.ws.paused = true; w.send_text(&format!("{{\"t\":\"paused\",\"v\":true,\"time\":{:.6}}}", self.seconds())); }
                // espSim: run `us` emulated microseconds, then pause (the next push is moved to that moment)
                "step" => {
                    let us: f64 = field("us").and_then(|x| x.parse().ok()).unwrap_or(1000.0);
                    let target = self.bus.cycles() + (us.max(1.0) * S::CPU_HZ as f64 / 1e6) as u64;
                    self.ws.step_until = Some(target);
                    // a short step: the next push (and this check) comes exactly at its end; a long one ends at
                    // the first push after it (within one push interval, 20 ms)
                    if target.saturating_sub(self.bus.cycles()) < self.ws.push_interval { self.ws.last_push_cycles = target - self.ws.push_interval; }
                    if self.ws.paused { self.ws.paused = false; self.rt_resync(); w.send_text("{\"t\":\"paused\",\"v\":false}"); }
                }
                "resume" => { if self.ws.paused { self.ws.paused = false; self.rt_resync(); w.send_text("{\"t\":\"paused\",\"v\":false}"); } }
                "knobpress" => { let v = field("v").unwrap_or_default() == "1"; if let Some(sw) = self.bus.board_ref().named_pin("sw") { self.bus.gpio_set_input(sw, !v); *self.bus.irq_dirty() = true; } }
                "knob" => {
                    // Bound each browser message to about one second of encoder motion.
                    let d = field("d").and_then(|x| x.parse::<i32>().ok()).unwrap_or(1).clamp(-64, 64);
                    let Some((clk, dt)) = self.bus.board_ref().encoder() else { continue };
                    let step = S::CPU_HZ / 500;   // 2 ms per phase
                    let mut tc = (self.bus.cycles() + step).max(self.script.knob_next);   // queue detents back to back, never overlapping
                    for _ in 0..d.unsigned_abs() { for (pn, l) in Self::quadrature(clk, dt, d > 0) { self.script.events.push((tc, ScriptAction::Gpio(pn, l))); tc += step; } tc += step * 4; }
                    self.script.knob_next = tc;
                    // Keep already consumed events before the cursor; pending events at the
                    // current horizon have not necessarily run when input arrives at run entry.
                    self.script.events[self.script.pos..].sort_by_key(|e| e.0);
                }
                // a line with its newline, or `key`: bytes exactly as typed (a terminal on the console)
                "serial" | "key" => {
                    let data = if t == "key" { field("data").unwrap_or_default() } else { format!("{}\n", field("line").unwrap_or_default()) };
                    match field("src").as_deref() {
                        Some("uart0") => self.bus.uart_input(0, data.as_bytes()),
                        Some("uart1") => self.bus.uart_input(1, data.as_bytes()),
                        _ => self.bus.serial_input(data.as_bytes()),
                    }
                }
                // Raw bytes, hex-encoded, for binary protocols (esptool's SLIP over the ROM's UART download mode).
                // `key` carries a JSON string, which cannot hold arbitrary bytes: a byte >= 0x80 would arrive as
                // two UTF-8 bytes. At most 64 KiB per message; malformed hex is ignored.
                "bytes" => {
                    let Some(raw) = crate::web::hex_decode(&field("hex").unwrap_or_default()) else { continue };
                    if raw.len() > 64 << 10 { continue; }
                    match field("src").as_deref() {
                        Some("uart0") => self.bus.uart_input(0, &raw),
                        Some("uart1") => self.bus.uart_input(1, &raw),
                        Some("uart2") => self.bus.uart_input(2, &raw),
                        _ => self.bus.serial_input(&raw),
                    }
                }
                // The boot-mode pins (GPIO_STRAP_REG) the ROM samples at the next reset: what a board's auto-reset
                // circuit sets with DTR/RTS. "v" is a number or 0x-prefixed hex (classic ESP32: 0x13 = SPI flash boot,
                // 0x3 = UART download boot).
                "strap" => {
                    let v = field("v").unwrap_or_default();
                    let n = v.strip_prefix("0x").map(|h| u32::from_str_radix(h, 16).ok()).unwrap_or_else(|| v.parse().ok());
                    if let Some(n) = n { self.bus.set_strap(n); }
                }
                // the page's Restart on a native run: the board's reset button
                "reset" if self.web_restart => { self.button_reset = true; self.bus.request_reset(esp_periph::RST_POWERON); *self.bus.irq_dirty() = true; }
                "touch" => { let x: u16 = field("x").and_then(|v| v.parse().ok()).unwrap_or(0); let y: u16 = field("y").and_then(|v| v.parse().ok()).unwrap_or(0);
                             let down = field("down").unwrap_or_default() == "1"; self.bus.touch_input(x, y, down); }
                _ => {}
            }
        }
        if !self.ws.paused { break; }
        std::thread::sleep(std::time::Duration::from_millis(10));
        }
    }

}
