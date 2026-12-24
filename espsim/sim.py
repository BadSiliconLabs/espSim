"""A running simulation: the engine process plus a live WebSocket link to it.

`SimSession` is Qt-free and thread-safe. It keeps the latest state (consoles, display frames,
part states, statistics), feeds GPIO edges into a `SignalStore`, and offers the inputs (buttons,
switches, voltages, serial, touch, pause/resume/reset) and the waits an agent needs
(`wait_serial`, `run_for`). Listeners get events from the reader thread; the GUI marshals them
onto its own thread.
"""
from __future__ import annotations

import contextlib
import json
import re
import socket
import struct
import subprocess
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

import numpy as np

from . import paths
from .analyzer import SignalStore
from .builder import Firmware

try:
    from websockets.sync.client import connect as ws_connect
except ImportError:  # pragma: no cover
    ws_connect = None

Listener = Callable[[str, object], None]


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def rgb565_to_rgb888(raw: bytes, w: int, h: int) -> np.ndarray:
    px = np.frombuffer(raw, dtype="<u2", count=w * h).reshape(h, w)
    r = ((px >> 11) & 0x1F).astype(np.uint8)
    g = ((px >> 5) & 0x3F).astype(np.uint8)
    b = (px & 0x1F).astype(np.uint8)
    return np.dstack(((r << 3) | (r >> 2), (g << 2) | (g >> 4), (b << 3) | (b >> 2)))


@dataclass
class SerialLine:
    t: float
    src: str
    text: str


@dataclass
class SimOptions:
    chip: str = "s3"
    flash_mb: int | None = None
    psram_mb: int | None = None
    console: str = "both"                       # resolved ("auto" is decided by the workspace)
    profile: bool = False                       # the engine's block profiler (about 25 % slower at full speed)
    gdb: bool = False                           # breakpoints and steps for the GDB server (much slower)
    wifi: list = field(default_factory=list)          # [{"ssid": .., "psk": ..}]
    hostfwd: list = field(default_factory=list)       # ["8080:80"]
    ble: bool = False                                  # the engine's virtual BLE controller (needs the app ELF)
    ble_nearby: list = field(default_factory=list)    # [{"name": "Thermo", "rssi": -60}, {"adv": "hex", ...}]
    wifi_nearby: list = field(default_factory=list)   # [{"ssid": "Home", "chan": 1, "rssi": -60, "secure": 1}]
    realtime: bool = True
    max_seconds: float | None = None
    extra_args: list = field(default_factory=list)
    flash_image: Path | None = None        # a whole-flash image to boot (persisted between runs)


_supports: dict = {}


ROM_ELF = {"s3": "esp32s3_rev0_rom.elf", "esp32": "esp32_rev300_rom.elf", "c3": "esp32c3_rev3_rom.elf",
           "c6": "esp32c6_rev0_rom.elf", "p4": "esp32p4_rev300_rom.elf"}


def rom_elf(chip: str) -> Path | None:
    """The chip's mask ROM as an ELF file (code the engine runs, symbols the debugger needs), when installed."""
    name = ROM_ELF.get(chip)
    f = paths.rom_dir() / name if name else None
    return f if f and f.exists() else None


def _engine_supports(flag: str) -> bool:
    """The engine binary knows this option (an engine built before it was added rejects it: "unknown arg")."""
    b = paths.engine_binary()
    try:
        key = (str(b), b.stat().st_mtime, flag)
    except OSError:
        return False
    if key not in _supports:
        try:
            _supports[key] = flag.encode() in b.read_bytes()
        except OSError:
            _supports[key] = False
    return _supports[key]


class SimSession:
    def __init__(self, firmware: Firmware, circuit_path: Path, options: SimOptions, pin_names: dict[int, str] | None = None):
        self.replaying = False                 # a saved state being replayed (run_for steps exactly)
        import collections
        self.lora_sent = collections.deque(maxlen=200)     # LoRa packets the SX1262 parts sent
        self.fw = firmware
        self.circuit_path = Path(circuit_path)
        self.opt = options
        self.pin_names = pin_names or {}
        self.port = free_port()
        self.proc: subprocess.Popen | None = None
        self.ws = None
        self.signals = SignalStore()
        self.listeners: list[Listener] = []
        self._lock = threading.RLock()
        self._send_lock = threading.Lock()
        self._stop = threading.Event()
        self._cond = threading.Condition(self._lock)
        # state
        self.hz = 240_000_000
        self.board_info: dict = {}
        self.display_ids: list[str] = []
        self.displays: dict[int, tuple[int, int, bytes, int]] = {}   # idx -> (w, h, rgb565, version)
        self.parts: dict = {}
        self.gpio_out = 0
        self.gpio_oe = 0
        self.stat: dict = {}
        self.sim_time = 0.0
        self.paused = False
        self.serial: deque[SerialLine] = deque(maxlen=20000)
        self._serial_text = {"uart0": "", "usb": ""}
        self.serial_total = 0                     # bytes ever received, for wait_serial cursors
        self._serial_all = ""                     # bounded tail of everything, for regex waits
        self._serial_base = 0                     # offset of _serial_all[0] in the total stream
        self.crashes: list = []                   # decoded firmware crashes (crash.Crash), oldest first
        self._dbg: dict = {}                      # GDB server replies by type (queues)
        self._crash_from = 0                      # stream offset after the last decoded crash
        self._crash_pending = False
        self.engine_log: deque[str] = deque(maxlen=5000)
        self.exit_code: int | None = None
        self.started_at = 0.0
        self.inputs: dict[int, int] = {}          # pin -> level the host drives
        # I2S audio from the engine (mono, the left channel): the last 10 minutes, and the rate
        self.audio = bytearray()
        self.audio_rate = 0
        self.audio_total = 0                       # samples ever received
        self.audio_peak = 0                        # loudest sample in the last chunk (0..32767)
        # the station's Ethernet frames (Wi-Fi): (emulated µs, 0 sent / 1 received, bytes), the last 20000
        self.frames: deque = deque(maxlen=20000)
        self.speed = 1.0
        self.analog_in: dict[int, float] = {}
        self.part_values: dict[str, dict] = {}    # live sensor values, re-applied after a restart
        self._recorders: list = []
        self._flash_saved = threading.Event()
        self.flash_save_result: dict = {}
        self._ws_stack = contextlib.ExitStack()

    # ------------------------------------------------------------------ lifecycle
    def command_line(self) -> list[str]:
        o = self.opt
        rom_chip = ROM_ELF.get(o.chip)
        cmd = [str(paths.engine_binary()), "--chip", o.chip, "--boot", "rom", "--console", o.console, "--no-dump"]
        if _engine_supports("--exit-with-parent"):             # no engine left running if espSim crashes
            cmd.append("--exit-with-parent")
        if o.profile:
            cmd.append("--profile-blocks")
        if o.gdb:
            cmd.append("--gdb")
        if o.flash_image:
            cmd += ["--flash-image", str(o.flash_image)]
        else:
            cmd += ["--bootloader", str(self.fw.bootloader), "--ptable", str(self.fw.partitions), "--app", str(self.fw.app)]
        cmd += ["--board", f"custom:{self.circuit_path}"]
        if rom_chip and (paths.rom_dir() / rom_chip).exists():
            cmd += ["--rom", str(paths.rom_dir() / rom_chip)]
        if self.fw.elf:
            cmd += ["--elf", str(self.fw.elf)]
        if o.flash_mb:
            cmd += ["--flash-mb", str(o.flash_mb)]
        if o.psram_mb is not None and o.chip in ("s3", "esp32"):
            cmd += ["--psram-mb", str(o.psram_mb)]
        for w in o.wifi:
            spec = f"ssid={w.get('ssid', 'espsim')}"
            if w.get("psk"):
                spec += f",psk={w['psk']}"
            cmd += ["--wifi", spec]
        for n in o.wifi_nearby:
            cmd += ["--wifi-nearby", ",".join(f"{k}={v}" for k, v in n.items())]
        if o.ble and self.fw.elf:
            cmd += ["--ble"]
            for n in o.ble_nearby:
                cmd += ["--ble-nearby", ",".join(f"{k}={v}" for k, v in n.items())]
        for fwd in o.hostfwd:
            host, _, guest = str(fwd).partition(":")
            cmd += ["--hostfwd", f"tcp:127.0.0.1:{host}-:{guest or host}"]
        if o.max_seconds:
            cmd += ["--max-seconds", str(o.max_seconds)]
        cmd += ["--web", str(self.port), "--web-dir", str(paths.engine_web_dir())]
        cmd += [str(a) for a in o.extra_args]
        return cmd

    def start(self, connect_timeout: float = 20.0, progress=None) -> None:
        """Start the engine and connect to it. `progress(fraction, message)` hears each step (and the engine's first
        output lines), so a start that hangs says where."""
        say = progress or (lambda f, m: None)
        if ws_connect is None:
            raise RuntimeError("the 'websockets' package is missing (pip install -r requirements.txt)")
        if not paths.engine_binary().exists():
            raise RuntimeError(f"engine not built: {paths.engine_binary()} (run tools/setup.sh)")
        cmd = self.command_line()
        self.engine_log.append("$ " + " ".join(cmd))
        say(0.05, "engine command: " + " ".join(cmd))
        self.proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, bufsize=0)
        from . import winjob
        winjob.adopt(self.proc)                          # Windows: the engine dies with espSim (Linux: --exit-with-parent)
        self.started_at = time.time()
        say(0.1, f"engine started (pid {self.proc.pid}); connecting to it on port {self.port}")
        threading.Thread(target=self._read_stdout, name="espsim-engine-out", daemon=True).start()
        deadline = time.time() + connect_timeout
        last_err = None
        shown, next_note = 1, time.time() + 1.0
        while time.time() < deadline:
            lines = list(self.engine_log)
            for l in lines[shown:shown + 20]:                      # its first output, for the log
                say(0.2, "engine: " + l)
            shown = max(shown, min(len(lines), 21))
            if self.proc.poll() is not None:
                time.sleep(0.5)                                     # let the reader collect its last words
                lines = list(self.engine_log)
                shown_lines = lines if len(lines) <= 30 else lines[:10] + ["..."] + lines[-15:]   # the cause is often first
                raise RuntimeError(f"the engine exited at start (code {self.proc.returncode}):\n" + "\n".join(shown_lines))
            try:
                self.ws = self._ws_stack.enter_context(
                    ws_connect(f"ws://127.0.0.1:{self.port}/", max_size=None, open_timeout=2, compression=None))
                break
            except OSError as e:
                last_err = e
                if time.time() >= next_note:
                    waited = time.time() - self.started_at
                    say(0.2 + 0.7 * waited / connect_timeout, f"waiting for the engine ({waited:.0f} s of {connect_timeout:.0f}): {e}")
                    next_note = time.time() + 1.0
                time.sleep(0.05)
        else:
            tail = "\n".join(list(self.engine_log)[-25:])
            self.stop()
            raise RuntimeError(f"could not connect to the engine on port {self.port} in {connect_timeout:.0f} s: {last_err}\n"
                               f"its output:\n{tail}")
        say(1.0, "connected to the engine")
        threading.Thread(target=self._read_ws, name="espsim-ws", daemon=True).start()
        self.send({"t": "hello"})
        for pin, lvl in self.inputs.items():
            self.send({"t": "gpio", "pin": pin, "level": lvl})
        for pin, v in self.analog_in.items():
            self.send({"t": "adc", "pin": pin, "v": v})
        for pid, vals in self.part_values.items():
            self.send({"t": "part", "id": pid, **vals})
        self._emit("started", {"port": self.port, "cmd": cmd})

    def save_flash(self, path: Path, timeout: float = 5.0) -> bool:
        """Ask the running engine to write its flash to `path`."""
        if not self.running:
            return False
        self._flash_saved.clear()
        self.send({"t": "save_flash", "path": str(path)})
        return self._flash_saved.wait(timeout) and bool(self.flash_save_result.get("ok"))

    def stop(self) -> None:
        self._stop.set()
        for r in list(self._recorders):
            r.stop()
        try:
            self._ws_stack.close()
        except Exception:
            pass
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(3)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        if self.proc:
            self.exit_code = self.proc.returncode
        with self._cond:
            self._cond.notify_all()
        self._emit("stopped", {"exit_code": self.exit_code})

    @property
    def running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None and not self._stop.is_set()

    # ------------------------------------------------------------------ readers
    def _read_stdout(self) -> None:
        assert self.proc and self.proc.stdout
        buf = b""
        while True:
            chunk = self.proc.stdout.read1(4096) if hasattr(self.proc.stdout, "read1") else self.proc.stdout.read(4096)
            if not chunk:
                break
            buf += chunk
            *lines, buf = buf.split(b"\n")
            for line in lines:
                s = line.decode("utf-8", "replace").rstrip("\r")
                # the console arrives through the WebSocket; keep only the emulator's own lines here, but everything
                # until it is connected (an error at start: "unknown arg", a missing file)
                if self.ws is None or s.startswith("[") or s.startswith("thread ") or "panicked" in s:
                    self.engine_log.append(s)
                    self._emit("engine", s)
        code = self.proc.wait()
        self.exit_code = code
        if not self._stop.is_set():
            self.engine_log.append(f"[espsim] engine exited with code {code}")
            self._emit("exited", code)
            with self._cond:
                self._cond.notify_all()

    def _read_ws(self) -> None:
        ws = self.ws
        while not self._stop.is_set():
            try:
                m = ws.recv(timeout=0.5)
            except TimeoutError:
                continue
            except Exception:
                break
            try:
                if isinstance(m, (bytes, bytearray)):
                    self._on_binary(bytes(m))
                else:
                    self._on_text(m)
            except Exception as e:  # keep the link alive whatever one message does
                self.engine_log.append(f"[espsim] bad message: {e}")
        if not self._stop.is_set():
            self._emit("disconnected", None)

    def _on_text(self, m: str) -> None:
        j = json.loads(m)
        t = j.get("t")
        if t == "stat":
            with self._cond:
                self.stat = j
                self.sim_time = float(j.get("time", 0))
                self._cond.notify_all()
            self.signals.advance(self.sim_time)
            self._emit("stat", j)
        elif t == "profile":
            with self._cond:
                self._profile_reply = j
                self._cond.notify_all()
        elif t in ("dbg_stop", "dbg_regs", "dbg_mem", "dbg_setreg"):     # for the GDB server
            import queue
            self._dbg.setdefault(t, queue.Queue()).put(j)
        elif t == "blocks":
            with self._cond:
                self._blocks_reply = j.get("data", "")
                self._cond.notify_all()
        elif t == "lan":                                   # an IPv4 packet for another board on a shared network
            try:
                self._emit("lan", bytes.fromhex(j.get("hex", "")))
            except ValueError:
                pass
        elif t == "lora":                                  # a LoRa packet an SX1262 part sent
            self.lora_sent.append(j)
            self._emit("lora", j)
        elif t == "air":                                   # an ESP-NOW frame for other boards (a system)
            try:
                self._emit("air", bytes.fromhex(j.get("hex", "")))
            except ValueError:
                pass
        elif t == "serial":
            data = j.get("data", "")
            src = j.get("src", "uart0")
            if not data:
                return
            # the exact bytes of every port: links between boards and parts (UART1/2), binary protocols on the
            # console (UART0: espOS's PC link)
            raw = bytes.fromhex(j["hex"]) if j.get("hex") else data.encode("utf-8")
            self._emit("uart_raw", {"src": src, "bytes": raw, "t": self.sim_time})
            # the console is the streams the project picked (usb, uart0, both, all): UART1/2 are usually wired to a
            # part (a LoRa companion, GPS) and carry its binary protocol, not text for the console
            want = {"usb": ("usb",), "uart": ("uart0",), "uart0": ("uart0",), "both": ("usb", "uart0"), "none": (),
                    "all": ("usb", "uart0", "uart1", "uart2")}.get(self.opt.console or "both", ("usb", "uart0"))
            if src not in want:
                self._emit("uart", {"src": src, "data": data, "t": self.sim_time})
                return
            with self._cond:
                self.serial_total += len(data)
                self._serial_all += data
                if len(self._serial_all) > 2_000_000:
                    cut = len(self._serial_all) - 1_000_000
                    self._serial_all = self._serial_all[cut:]
                    self._serial_base += cut
                pend = self._serial_text.get(src, "") + data
                *lines, rest = pend.split("\n")
                self._serial_text[src] = rest
                for line in lines:
                    self.serial.append(SerialLine(self.sim_time, src, line.rstrip("\r")))
                self._cond.notify_all()
            self._emit("serial", {"src": src, "data": data, "t": self.sim_time})
            if not self._crash_pending and ("Backtrace:" in data or "MEPC" in data):
                self._crash_pending = True             # decode once the panic output is complete
                threading.Timer(0.4, self._decode_crash).start()
        elif t == "parts":
            with self._lock:
                self.parts = j.get("parts", {})
                self.gpio_out = int(j.get("gpio_out", "0"), 16)
                self.gpio_oe = int(j.get("gpio_oe", "0"), 16)
            self._sample_analog(j.get("parts", {}))
            self._emit("parts", self.parts)
        elif t == "board":
            with self._lock:
                self.board_info = j
                self.hz = int(j.get("hz", self.hz))
                self.display_ids = list(j.get("displays", []))
            self._emit("board", j)
        elif t == "bus":
            hz = float(self.hz)
            evs = [{"t": c / hz, "bus": b, "dev": d, "addr": a, "dir": di, "data": data, "len": n, "rx": rx}
                   for c, b, d, a, di, data, n, rx in j.get("ev", [])]
            self.signals.add_bus(evs, int(j.get("dropped", 0)))
        elif t == "flash_saved":
            self.flash_save_result = j
            self._flash_saved.set()
        elif t == "paused":
            with self._cond:
                self.paused = bool(j.get("v"))
                if "time" in j:
                    self.sim_time = float(j["time"])
                self._cond.notify_all()
            self._emit("paused", self.paused)
        else:
            self._emit("message", j)

    def step(self, ms: float, timeout: float = 10.0) -> float:
        """Run `ms` emulated milliseconds and pause again (from a pause or while running). Returns the time."""
        with self._cond:
            self.paused = False                       # until the engine says it paused at the step's end
        self.send({"t": "step", "us": max(1.0, float(ms) * 1000.0)})
        deadline = time.time() + timeout
        with self._cond:
            while not self.paused and self.running and time.time() < deadline:
                self._cond.wait(0.05)
        return self.sim_time

    def set_speed(self, x: float) -> None:
        """Emulated seconds per wall second: 1 real time, 0.1 slow motion, 10 as fast as the PC allows up to 10x."""
        self.speed = max(0.01, min(100.0, float(x)))
        self.send({"t": "speed", "x": self.speed})

    def save_pcap(self, path) -> dict:
        """The Wi-Fi traffic so far as a pcap file (Ethernet) for Wireshark."""
        frames = list(self.frames)
        with open(path, "wb") as f:
            f.write(struct.pack("<IHHiIII", 0xA1B2C3D4, 2, 4, 0, 0, 65535, 1))
            for us, _dir, data in frames:
                f.write(struct.pack("<IIII", us // 1_000_000, us % 1_000_000, len(data), len(data)))
                f.write(data)
        return {"path": str(path), "frames": len(frames)}

    def save_wav(self, path, seconds: float | None = None) -> dict:
        """The captured audio (or its last `seconds`) as a 16-bit mono WAV."""
        import wave
        with self._lock:
            data = bytes(self.audio)
            rate = self.audio_rate or 44100
        if seconds:
            data = data[-int(seconds * rate) * 2:]
        with wave.open(str(path), "wb") as w:
            w.setnchannels(1); w.setsampwidth(2); w.setframerate(rate); w.writeframes(data)
        return {"path": str(path), "seconds": round(len(data) / 2 / rate, 3), "rate": rate}

    def _on_binary(self, m: bytes) -> None:
        kind = m[0]
        if kind == 5 and len(m) >= 10:                # a network frame: direction, emulated µs, the Ethernet frame
            self.frames.append((struct.unpack_from("<Q", m, 2)[0], m[1], bytes(m[10:])))
            return
        if kind == 2 and len(m) >= 5:                 # audio: rate (u32), then 16-bit samples
            rate = struct.unpack_from("<I", m, 1)[0]
            chunk = m[5:]
            if len(chunk) % 2:
                chunk = chunk[:-1]
            with self._lock:
                self.audio_rate = rate
                self.audio += chunk
                limit = max(1, rate) * 2 * 600
                if len(self.audio) > limit:
                    del self.audio[: len(self.audio) - limit]
                self.audio_total += len(chunk) // 2
                if chunk:
                    a = np.frombuffer(chunk, dtype="<i2")
                    self.audio_peak = int(np.abs(a.astype(np.int32)).max())
            self._emit("audio", chunk)
            return
        if kind == 6 and len(m) >= 6:
            idx = m[1]
            w, h = struct.unpack_from("<HH", m, 2)
            with self._lock:
                old = self.displays.get(idx)
                self.displays[idx] = (w, h, m[6:6 + w * h * 2], (old[3] + 1) if old else 1)
            self._emit("display", idx)
        elif kind == 7 and len(m) >= 5:
            dropped = struct.unpack_from("<I", m, 1)[0]
            n = (len(m) - 5) // 10
            if n:
                arr = np.frombuffer(m, dtype=np.dtype([("c", "<u8"), ("p", "u1"), ("l", "u1")]), count=n, offset=5)
                hz = float(self.hz)
                edges = [(float(c) / hz, int(p), int(l)) for c, p, l in zip(arr["c"], arr["p"], arr["l"])]
                self.signals.add_edges(edges, dropped)
            elif dropped:
                self.signals.add_edges([], dropped)
            self._emit("edges", n)
        elif kind == 1 and len(m) >= 5:
            w, h = struct.unpack_from("<HH", m, 1)
            with self._lock:
                old = self.displays.get(0)
                self.displays[0] = (w, h, m[5:5 + w * h * 2], (old[3] + 1) if old else 1)
            self._emit("display", 0)

    def _sample_analog(self, parts: dict) -> None:
        t = self.sim_time
        for pid, st in parts.items():
            if not isinstance(st, dict):
                continue
            if st.get("angle") is not None:
                self.signals.add_sample(f"{pid}.angle", t, float(st["angle"]))
            if "brightness" in st:
                self.signals.add_sample(f"{pid}.brightness", t, float(st["brightness"]))
            if st.get("tone_hz") is not None:
                self.signals.add_sample(f"{pid}.tone_hz", t, float(st["tone_hz"]))

    # ------------------------------------------------------------------ events
    def add_listener(self, fn: Listener) -> None:
        self.listeners.append(fn)

    def remove_listener(self, fn: Listener) -> None:
        if fn in self.listeners:
            self.listeners.remove(fn)

    def _emit(self, kind: str, payload) -> None:
        for fn in list(self.listeners):
            try:
                fn(kind, payload)
            except Exception as e:
                self.engine_log.append(f"[espsim] listener failed on {kind}: {e}")

    # ------------------------------------------------------------------ inputs
    def send(self, msg: dict) -> None:
        if not self.ws:
            return
        with self._send_lock:
            try:
                self.ws.send(json.dumps(msg))
            except Exception as e:
                self.engine_log.append(f"[espsim] send failed: {e}")

    def set_gpio(self, pin: int, level: int) -> None:
        self.inputs[int(pin)] = int(bool(level))
        self.send({"t": "gpio", "pin": int(pin), "level": int(bool(level))})
        self.signals.mark(self.sim_time, f"GPIO{pin}={int(bool(level))} (host)")

    def set_voltage(self, pin: int, volts: float) -> None:
        v = max(0.0, min(3.3, float(volts)))
        self.analog_in[int(pin)] = v
        self.send({"t": "adc", "pin": int(pin), "v": v})
        self.signals.add_sample(f"GPIO{pin}.volts", self.sim_time, v)

    def send_serial(self, text: str, src: str = "uart0", newline: bool = True) -> None:
        if newline:
            self.send({"t": "serial", "line": text, "src": src})
        else:
            self.send({"t": "key", "data": text, "src": src})

    def touch(self, x: int, y: int, down: bool, part: str | None = None) -> None:
        if part:
            self.send({"t": "part", "id": part, "x": int(x), "y": int(y), "down": bool(down)})
        else:
            self.send({"t": "touch", "x": int(x), "y": int(y), "down": 1 if down else 0})

    def set_part_values(self, part: str, values: dict) -> None:
        self.part_values.setdefault(part, {}).update(values)
        self.send({"t": "part", "id": part, **values})
        for k, v in values.items():
            self.signals.add_sample(f"{part}.{k}", self.sim_time, float(v))

    def pause(self) -> None:
        self.send({"t": "pause"})

    def resume(self) -> None:
        self.send({"t": "resume"})

    def reset(self) -> None:
        self.send({"t": "reset"})

    def profile(self, reset: bool = False, timeout: float = 5.0) -> dict:
        """Where the CPU's instructions went since the start (or the last reset), by function."""
        with self._cond:
            self._profile_reply = None
        self.send({"t": "profile", "reset": "true" if reset else "false"})
        deadline = time.time() + timeout
        with self._cond:
            while getattr(self, "_profile_reply", None) is None and time.time() < deadline and self.running:
                self._cond.wait(0.1)
            j = getattr(self, "_profile_reply", None)
        if not j:
            raise RuntimeError("the engine did not answer the profile request")
        if not j.get("available"):
            return {"available": False, "functions": [], "total_instructions": 0}
        funcs, total = [], 0
        for line in j.get("text", "").splitlines():
            m = re.match(r"\[profile-blocks\] top \d+ functions of (\d+) instructions", line)
            if m:
                total += int(m.group(1))
                continue
            m = re.match(r"\s*([\d.]+)%\s+(\d+)\s+(.+)$", line)
            if m:
                funcs.append({"function": m.group(3).strip(), "percent": float(m.group(1)), "instructions": int(m.group(2))})
        from .crash import demangle
        for f, name in zip(funcs, demangle([f["function"] for f in funcs], self.opt.chip)):
            f["function"] = name
        return {"available": True, "functions": funcs, "total_instructions": total}

    def blocks(self, timeout: float = 10.0) -> list[tuple[int, int, int]]:
        """Every code block the profiler has seen: (start address, instructions per run, runs)."""
        with self._cond:
            self._blocks_reply = None
        self.send({"t": "blocks"})
        deadline = time.time() + timeout
        with self._cond:
            while getattr(self, "_blocks_reply", None) is None and time.time() < deadline and self.running:
                self._cond.wait(0.1)
            data = getattr(self, "_blocks_reply", None)
        if data is None:
            raise RuntimeError("the engine did not answer the blocks request")
        out = []
        for item in data.split(";"):
            if item:
                pc, n, r = item.split(",")
                out.append((int(pc, 16), int(n), int(r)))
        return out

    def dbg_wait(self, kind: str, timeout: float | None = 10.0):
        """The next dbg_stop / dbg_regs / dbg_mem message from the engine (None after the timeout)."""
        import queue
        q = self._dbg.setdefault(kind, queue.Queue())
        try:
            return q.get(timeout=timeout)
        except queue.Empty:
            return None

    def air_input(self, frame: bytes) -> None:
        """A frame another simulated board sent (ESP-NOW), heard by this one's radio next."""
        self.send({"t": "air", "hex": bytes(frame).hex()})

    def lan_input(self, packet: bytes) -> None:
        """An IPv4 packet another board on the shared network sent to this one (or to everyone)."""
        self.send({"t": "lan", "hex": bytes(packet).hex()})

    def uart_input(self, src: str, data: bytes) -> None:
        """Bytes arriving at a UART's RX pin (uart0, uart1, uart2), as from another board's TX."""
        for i in range(0, len(data), 32 << 10):
            self.send({"t": "bytes", "src": src, "hex": data[i:i + (32 << 10)].hex()})

    # ------------------------------------------------------------------ queries and waits
    def _decode_crash(self) -> None:
        from . import crash
        try:
            with self._cond:
                start = max(self._crash_from, self._serial_base)
                text = self._serial_all[start - self._serial_base:]
                end = self._serial_base + len(self._serial_all)
            elf = Path(self.fw.elf) if self.fw.elf else None    # <project>/build/<sketch>.ino.elf
            sketch = elf.parent.parent / elf.name.split(".")[0] if elf else None
            c = crash.find_crash(text, self.fw.elf, self.opt.chip, sketch)
            if c is None:
                return
            c.sim_time = self.sim_time
            self.crashes.append(c)
            del self.crashes[:-20]
            self._crash_from = end
            self._emit("crash", c.as_dict() | {"text": c.text(self.fw.elf.parent.parent if self.fw.elf else None)})
        except Exception as e:                          # a decoding problem never stops the simulation
            self.engine_log.append(f"[espsim] could not decode a crash: {e}")
        finally:
            self._crash_pending = False

    def serial_text(self, since: int = 0, limit: int = 20000) -> tuple[str, int]:
        """Console text from byte offset `since` (as returned before), and the new offset."""
        with self._lock:
            start = max(since, self._serial_base)
            text = self._serial_all[start - self._serial_base:]
            total = self.serial_total
        if len(text) > limit:
            text = text[-limit:]
        return text, total

    def wait_serial(self, pattern: str, timeout: float = 10.0, since: int | None = None) -> dict:
        """Wait for a regex in the console output after offset `since` (default: now)."""
        try:
            rx = re.compile(pattern)
        except re.error as e:
            raise ValueError(f"not a valid regular expression ({e}): {pattern!r}") from None
        with self._cond:
            pos = self.serial_total if since is None else since
            deadline = time.time() + timeout
            while True:
                start = max(pos, self._serial_base)
                hay = self._serial_all[start - self._serial_base:]
                m = rx.search(hay)
                if m:
                    return {"found": True, "match": m.group(0), "groups": list(m.groups()), "sim_time": self.sim_time,
                            "offset": start + m.end(), "context": hay[max(0, m.start() - 200): m.end() + 200]}
                left = deadline - time.time()
                if left <= 0 or not self.running:
                    return {"found": False, "sim_time": self.sim_time, "running": self.running,
                            "tail": self._serial_all[-1500:], "offset": self.serial_total}
                self._cond.wait(min(left, 0.25))

    def run_for(self, seconds: float, timeout: float | None = None) -> float:
        """Block until emulated time advanced by `seconds` (resumes a paused run first). While a saved state is
        replayed (`replaying`), exactly `seconds` and paused again: an input that waits (typing) stays exact."""
        if self.replaying:
            return self.step(seconds * 1000.0, timeout=timeout if timeout is not None else seconds * 30 + 10) if seconds > 0 else self.sim_time
        if self.paused:
            self.resume()
        target = self.sim_time + seconds
        deadline = time.time() + (timeout if timeout is not None else seconds * 20 + 10)
        with self._cond:
            while self.sim_time < target and self.running and time.time() < deadline:
                self._cond.wait(0.1)
        return self.sim_time

    def display_image(self, idx: int = 0) -> np.ndarray | None:
        with self._lock:
            d = self.displays.get(idx)
        if not d:
            return None
        w, h, raw, _ = d
        return rgb565_to_rgb888(raw, w, h)

    def display_index(self, part_id: str) -> int | None:
        with self._lock:
            return self.display_ids.index(part_id) if part_id in self.display_ids else None

    def snapshot(self) -> dict:
        with self._lock:
            return {"running": self.running, "paused": self.paused, "sim_time": self.sim_time, "stat": dict(self.stat),
                    "parts": json.loads(json.dumps(self.parts)), "gpio_out": f"{self.gpio_out:x}", "gpio_oe": f"{self.gpio_oe:x}",
                    "gpio_in": self.stat.get("gpio_in"), "displays": {self.display_ids[i] if i < len(self.display_ids) else str(i): [d[0], d[1]]
                                                                       for i, d in self.displays.items()},
                    "web_port": self.port, "exit_code": self.exit_code}
