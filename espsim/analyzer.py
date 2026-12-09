"""Signal capture and analysis: GPIO edges from the simulation (and later from a real logic
analyzer), analog channels, VCD export, measurements and protocol decoders.

Times are emulated seconds. A digital channel is a sorted list of (t, level) transitions; its
level before the first transition is `initial[pin]` (the opposite of the first edge when unknown).
"""
from __future__ import annotations

import bisect
import threading
from dataclasses import dataclass
from pathlib import Path

import numpy as np


class SignalStore:
    def __init__(self, max_edges_per_pin: int = 400_000, max_samples: int = 200_000):
        self.max_edges = max_edges_per_pin
        self.max_samples = max_samples
        self._lock = threading.Lock()
        self.t: dict[int, list[float]] = {}
        self.v: dict[int, list[int]] = {}
        self.initial: dict[int, int] = {}
        self.analog: dict[str, tuple[list[float], list[float]]] = {}
        self.markers: list[tuple[float, str]] = []
        self.bus: list[dict] = []                 # hardware I2C/SPI transactions, in time order
        self.bus_dropped = 0
        self.dropped = 0
        self.end_time = 0.0
        self.version = 0

    def clear(self) -> None:
        with self._lock:
            self.t.clear(); self.v.clear(); self.initial.clear(); self.analog.clear(); self.markers.clear(); self.bus.clear()
            self.dropped = 0; self.end_time = 0.0; self.version += 1

    def add_edges(self, edges: list[tuple[float, int, int]], dropped: int = 0) -> None:
        with self._lock:
            self.dropped += dropped
            for t, pin, lvl in edges:
                ts, vs = self.t.setdefault(pin, []), self.v.setdefault(pin, [])
                if vs and vs[-1] == lvl:
                    continue                      # not a transition (re-write of the same level)
                if not vs:
                    self.initial.setdefault(pin, 1 - lvl)
                ts.append(t); vs.append(lvl)
                if len(ts) > self.max_edges:
                    cut = len(ts) // 4
                    self.initial[pin] = vs[cut - 1]
                    del ts[:cut]; del vs[:cut]
                if t > self.end_time:
                    self.end_time = t
            self.version += 1

    def add_sample(self, name: str, t: float, value: float) -> None:
        with self._lock:
            ts, vs = self.analog.setdefault(name, ([], []))
            if vs and vs[-1] == value and len(ts) > 1:
                ts[-1] = t                        # extend the flat segment instead of piling points
            else:
                ts.append(t); vs.append(value)
            if len(ts) > self.max_samples:
                del ts[: len(ts) // 4]; del vs[: len(vs) // 4]
            self.end_time = max(self.end_time, t)
            self.version += 1

    def add_bus(self, events: list[dict], dropped: int = 0, max_events: int = 150_000) -> None:
        with self._lock:
            self.bus.extend(events)
            self.bus_dropped += dropped
            if len(self.bus) > max_events:
                del self.bus[: len(self.bus) - max_events * 3 // 4]
            if events:
                self.end_time = max(self.end_time, events[-1]["t"])
            self.version += 1

    def bus_query(self, t0: float = 0.0, t1: float | None = None, device: str | None = None, bus: str | None = None,
                  limit: int = 500) -> list[dict]:
        with self._lock:
            ts = [e["t"] for e in self.bus]
            i0 = bisect.bisect_left(ts, t0)
            i1 = len(ts) if t1 is None else bisect.bisect_right(ts, t1)
            out = [e for e in self.bus[i0:i1] if (device is None or e["dev"] == device) and (bus is None or e["bus"] == bus)]
        return out[:limit]

    def bus_devices(self) -> list[tuple[str, str, int]]:
        """(bus, device, transactions) seen so far."""
        with self._lock:
            seen: dict[tuple[str, str], int] = {}
            for e in self.bus:
                k = (e["bus"], e["dev"] or f"cs{e['addr']}")
                seen[k] = seen.get(k, 0) + 1
        return [(b, d, n) for (b, d), n in sorted(seen.items())]

    def mark(self, t: float, text: str) -> None:
        with self._lock:
            self.markers.append((t, text))
            if len(self.markers) > 5000:
                del self.markers[:1000]
            self.version += 1

    def advance(self, t: float) -> None:
        with self._lock:
            if t > self.end_time:
                self.end_time = t

    # ------------------------------------------------------------------ queries
    def pins(self) -> list[int]:
        with self._lock:
            return sorted(self.t)

    def digital(self, pin: int) -> tuple[np.ndarray, np.ndarray, int]:
        with self._lock:
            return np.array(self.t.get(pin, []), dtype=np.float64), np.array(self.v.get(pin, []), dtype=np.int8), self.initial.get(pin, 0)

    def level_at(self, pin: int, t: float) -> int:
        with self._lock:
            ts = self.t.get(pin, [])
            i = bisect.bisect_right(ts, t)
            return self.v[pin][i - 1] if i > 0 else self.initial.get(pin, 0)

    def step_xy(self, pin: int, t0: float | None = None, t1: float | None = None) -> tuple[np.ndarray, np.ndarray]:
        """Points for a step plot of `pin` between t0 and t1."""
        ts, vs, init = self.digital(pin)
        end = self.end_time if t1 is None else t1
        start = 0.0 if t0 is None else t0
        if len(ts) == 0:
            return np.array([start, end]), np.array([init, init])
        i0 = max(0, np.searchsorted(ts, start) - 1)
        i1 = min(len(ts), np.searchsorted(ts, end) + 1)
        sts, svs = ts[i0:i1], vs[i0:i1]
        first = vs[i0 - 1] if i0 > 0 else init
        x = np.empty(2 * len(sts) + 2); y = np.empty(2 * len(sts) + 2)
        x[0], y[0] = start, first
        x[1:-1:2], x[2:-1:2] = sts, sts
        prev = np.concatenate(([first], svs[:-1]))
        y[1:-1:2], y[2:-1:2] = prev, svs
        x[-1], y[-1] = max(end, sts[-1] if len(sts) else end), svs[-1] if len(svs) else first
        return x, y

    # ------------------------------------------------------------------ measurements
    def measure(self, pin: int, t0: float = 0.0, t1: float | None = None) -> dict:
        ts, vs, init = self.digital(pin)
        t1 = self.end_time if t1 is None else t1
        sel = (ts >= t0) & (ts <= t1)
        e_t, e_v = ts[sel], vs[sel]
        rising = e_t[e_v == 1]
        falling = e_t[e_v == 0]
        out = {"pin": pin, "window": [t0, t1], "edges": int(len(e_t)), "rising": int(len(rising)), "falling": int(len(falling))}
        if len(rising) >= 2:
            periods = np.diff(rising)
            out["period_s"] = float(np.median(periods))
            out["freq_hz"] = 1.0 / out["period_s"] if out["period_s"] > 0 else None
            out["period_min_s"], out["period_max_s"] = float(periods.min()), float(periods.max())
        # duty: time high / window, integrating the step function
        x, y = self.step_xy(pin, t0, t1)
        if len(x) > 1 and x[-1] > x[0]:
            dt = np.diff(x)
            out["duty"] = float((dt * y[:-1]).sum() / (x[-1] - x[0]))
        if len(rising) and len(falling):
            highs = [f - r for r in rising for f in falling[falling > r][:1]]
            if highs:
                out["pulse_high_s"] = float(np.median(highs))
        return out

    # ------------------------------------------------------------------ export
    def to_vcd(self, path: str | Path, names: dict[int, str] | None = None, timescale_ns: int = 1) -> Path:
        names = names or {}
        with self._lock:
            pins = sorted(self.t)
            ids = {p: chr(33 + i) if i < 94 else f"p{p}" for i, p in enumerate(pins)}
            events: list[tuple[int, str]] = []
            for p in pins:
                for t, v in zip(self.t[p], self.v[p]):
                    events.append((int(round(t * 1e9 / timescale_ns)), f"{v}{ids[p]}"))
            init = {p: self.initial.get(p, 0) for p in pins}
        events.sort(key=lambda e: e[0])
        lines = ["$date espSim capture $end", f"$timescale {timescale_ns}ns $end", "$scope module esp32 $end"]
        for p in pins:
            label = names.get(p, f"GPIO{p}").replace(" ", "_")
            lines.append(f"$var wire 1 {ids[p]} {label} $end")
        lines += ["$upscope $end", "$enddefinitions $end", "#0", "$dumpvars"] + [f"{init[p]}{ids[p]}" for p in pins] + ["$end"]
        last = None
        for t, ch in events:
            if t != last:
                lines.append(f"#{t}"); last = t
            lines.append(ch)
        path = Path(path)
        path.write_text("\n".join(lines) + "\n")
        return path


    def to_sigrok(self, path: str | Path, names: dict[int, str] | None = None, samplerate: int = 1_000_000,
                  t0: float = 0.0, t1: float | None = None) -> Path:
        """A sigrok session file (.sr) that PulseView opens: every pin with edges as a logic channel, sampled at
        `samplerate` between t0 and t1 (the whole capture by default)."""
        import zipfile
        names = names or {}
        with self._lock:
            pins = sorted(self.t)[:64]
            data = {p: (list(self.t[p]), list(self.v[p]), self.initial.get(p, 0)) for p in pins}
            end = self.end_time if t1 is None else t1
        n = max(1, int((end - t0) * samplerate) + 1)
        if n > 64_000_000:
            raise ValueError(f"{n} samples is too many: lower the sample rate or shorten the window")
        unit = 1 if len(pins) <= 8 else 2 if len(pins) <= 16 else 4 if len(pins) <= 32 else 8
        words = np.zeros(n, dtype=np.uint64)
        for bit, p in enumerate(pins):
            ts, vs, init = data[p]
            level = np.full(n, init, dtype=np.uint64)
            idx = np.clip(np.round((np.asarray(ts) - t0) * samplerate).astype(np.int64), 0, n)
            # each edge sets the level from its sample on (later edges overwrite)
            for i, v in zip(idx, vs):
                if i < n:
                    level[i:] = v
            words |= level << np.uint64(bit)
        raw = words.astype({1: "<u1", 2: "<u2", 4: "<u4", 8: "<u8"}[unit]).tobytes()
        meta = ["[global]", "sigrok version=0.5.2", "", "[device 1]", "capturefile=logic-1", f"total probes={len(pins)}",
                f"samplerate={samplerate // 1000} kHz" if samplerate % 1000 == 0 else f"samplerate={samplerate} Hz",
                "total analog=0"]
        for i, p in enumerate(pins):
            meta.append(f"probe{i + 1}={names.get(p, f'GPIO{p}').replace(' ', '_')}")
        meta.append(f"unitsize={unit}")
        path = Path(path)
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("version", "2")
            z.writestr("metadata", "\n".join(meta) + "\n")
            z.writestr("logic-1-1", raw)
        return path


# ---------------------------------------------------------------------- bus transactions
DCS_COMMANDS = {0x01: "SWRESET", 0x04: "RDDID", 0x09: "RDDST", 0x10: "SLPIN", 0x11: "SLPOUT", 0x13: "NORON", 0x20: "INVOFF",
                0x21: "INVON", 0x26: "GAMSET", 0x28: "DISPOFF", 0x29: "DISPON", 0x2A: "CASET", 0x2B: "RASET", 0x2C: "RAMWR",
                0x2E: "RAMRD", 0x33: "VSCRDEF", 0x36: "MADCTL", 0x37: "VSCRSADD", 0x3A: "COLMOD", 0xB0: "RAMCTRL",
                0xB1: "FRMCTR1", 0xB6: "DFUNCTR", 0xC0: "PWCTR1", 0xC1: "PWCTR2", 0xC5: "VMCTR1", 0xC7: "VMCTR2",
                0xE0: "GMCTRP1", 0xE1: "GMCTRN1"}


def merge_register_reads(events: list[dict]) -> list[dict]:
    """An I2C pointer write followed by a read of the same device becomes one 'read reg' line."""
    out: list[dict] = []
    for e in events:
        prev = out[-1] if out else None
        if (prev and e["bus"] == "i2c" and e["dir"] == "r" and prev["bus"] == "i2c" and prev["dir"] == "w"
                and prev["dev"] == e["dev"] and prev["len"] == 1 and not prev.get("merged")):
            out[-1] = {**e, "t": prev["t"], "reg": prev["data"][:2], "merged": True}
            continue
        out.append(e)
    return out


def describe_bus(e: dict, part_type: str | None = None) -> str:
    """One line for a transaction, e.g. 'write reg 0xF4 = 27' or 'CASET 00 00 01 3F'."""
    data = bytes.fromhex(e["data"])
    more = f" (+{e['len'] - len(data)} bytes)" if e["len"] > len(data) else ""
    hx = lambda b: " ".join(f"{x:02X}" for x in b)
    if e["bus"] == "i2c":
        if e["dir"] == "r":
            if e.get("reg"):
                return f"read reg 0x{e['reg'].upper()} -> {hx(data)}{more}"
            return f"read {e['len']}: {hx(data)}{more}"
        if part_type in ("lcd1602", "lcd2004"):
            return f"expander out {hx(data)}{more}"
        if part_type in ("ssd1306", "sh1106") and data:
            kind = "data" if data[0] & 0x40 else "cmd"
            return f"{kind} {hx(data[1:])}{more}"
        if len(data) == 1:
            return f"set reg 0x{data[0]:02X}"
        if data:
            return f"write reg 0x{data[0]:02X} = {hx(data[1:])}{more}"
        return "probe (address only)"
    if e["dir"] == "c" and data:
        names = [DCS_COMMANDS.get(b, f"cmd {b:02X}") if part_type in ("ili9341", "st7789", "st7789_par8", "st7735", "ili9488") else f"{b:02X}" for b in data]
        return " ".join(names) + more
    if e["dir"] == "x" and e.get("rx"):
        return f"tx {hx(data)} / rx {hx(bytes.fromhex(e['rx']))}{more}"
    return f"{'data' if e['dir'] == 'd' else 'tx'} {e['len']} bytes: {hx(data[:12])}{' ...' if e['len'] > 12 else ''}"


# ---------------------------------------------------------------------- decoders
@dataclass
class Frame:
    t0: float
    t1: float
    text: str
    kind: str = "data"      # data, start, stop, ack, nack, error

    def as_dict(self) -> dict:
        return {"t0": self.t0, "t1": self.t1, "text": self.text, "kind": self.kind}


def decode_uart(store: SignalStore, pin: int, baud: int = 115200, t0: float = 0.0, t1: float | None = None,
                bits: int = 8, invert: bool = False) -> list[Frame]:
    ts, vs, init = store.digital(pin)
    t1 = store.end_time if t1 is None else t1
    bit = 1.0 / baud
    frames: list[Frame] = []
    idle = 0 if invert else 1
    level = lambda t: (store.level_at(pin, t) ^ (1 if invert else 0))
    starts = ts[(vs == (1 - idle)) & (ts >= t0) & (ts <= t1)]
    busy_until = -1.0
    for s in starts:
        if s < busy_until:
            continue
        if level(s + bit / 2) != 0:
            continue                               # glitch, not a start bit
        val = 0
        for i in range(bits):
            val |= level(s + bit * (1.5 + i)) << i
        stop = level(s + bit * (1.5 + bits))
        end = s + bit * (bits + 2)
        ch = chr(val) if 32 <= val < 127 else f"\\x{val:02x}"
        frames.append(Frame(float(s), float(end), ch if stop == 1 else f"{ch}?", "data" if stop == 1 else "error"))
        busy_until = end - bit / 2
    return frames


ONEWIRE_COMMANDS = {0x33: "READ ROM", 0x55: "MATCH ROM", 0xCC: "SKIP ROM", 0xF0: "SEARCH ROM", 0xEC: "ALARM SEARCH",
                    0x44: "CONVERT T", 0xBE: "READ SCRATCHPAD", 0x4E: "WRITE SCRATCHPAD", 0x48: "COPY SCRATCHPAD",
                    0xB8: "RECALL E2", 0xB4: "READ POWER SUPPLY"}


def decode_onewire(store: SignalStore, pin: int, t0: float = 0.0, t1: float | None = None) -> list[Frame]:
    """1-Wire on one pin (DS18B20 and friends): reset and presence pulses, then bytes LSB first from the time each
    slot's low pulse lasts (under 15 us: 1, longer: 0); the first byte after a reset is named as a ROM command, the
    next command as a function command."""
    ts, vs, init = store.digital(pin)
    t1 = store.end_time if t1 is None else t1
    frames: list[Frame] = []
    bits: list[tuple[float, float, int]] = []
    after_reset = 0          # bytes since the reset: 1 = the ROM command
    func_at = 0              # where the function command comes: after SKIP ROM (2) or MATCH ROM and its address (10)
    def flush():
        nonlocal after_reset, func_at
        while len(bits) >= 8:
            chunk = bits[:8]; del bits[:8]
            val = sum(b << i for i, (_, _, b) in enumerate(chunk))
            name = ""
            if after_reset == 1 and val in ONEWIRE_COMMANDS:
                name = " " + ONEWIRE_COMMANDS[val]
                func_at = {0xCC: 2, 0x55: 10}.get(val, 0)
            elif after_reset == func_at and val in ONEWIRE_COMMANDS:
                name = " " + ONEWIRE_COMMANDS[val]
            frames.append(Frame(chunk[0][0], chunk[-1][1], f"0x{val:02x}{name}", "data"))
            after_reset += 1
    level = init
    fall = None
    for t, v in zip(ts, vs):
        if t < t0 or t > t1:
            level = v
            continue
        if v == 0 and level == 1:
            fall = t
        elif v == 1 and level == 0 and fall is not None:
            low = t - fall
            if low >= 400e-6:                                   # reset
                flush(); bits.clear()
                frames.append(Frame(float(fall), float(t), "RESET", "start"))
                after_reset, func_at = 1, 0
            elif 55e-6 <= low < 400e-6 and frames and frames[-1].text == "RESET" and fall - frames[-1].t1 < 80e-6:
                frames.append(Frame(float(fall), float(t), "PRESENCE", "ack"))
            elif low < 120e-6:
                bits.append((float(fall), float(t), 1 if low < 15e-6 else 0))
                if len(bits) == 8:
                    flush()
            fall = None
        level = v
    flush()
    return frames


def decode_i2c(store: SignalStore, sda: int, scl: int, t0: float = 0.0, t1: float | None = None) -> list[Frame]:
    """Bit-banged / sampled I2C: START/STOP from SDA edges while SCL is high, bits on SCL rising."""
    t1 = store.end_time if t1 is None else t1
    ts_sda, vs_sda, _ = store.digital(sda)
    ts_scl, vs_scl, _ = store.digital(scl)
    events = [(float(t), "sda", int(v)) for t, v in zip(ts_sda, vs_sda) if t0 <= t <= t1]
    events += [(float(t), "scl", int(v)) for t, v in zip(ts_scl, vs_scl) if t0 <= t <= t1]
    events.sort()
    frames: list[Frame] = []
    bits: list[int] = []
    byte_t0 = 0.0
    in_frame = False
    first = True
    for t, line, v in events:
        if line == "sda" and store.level_at(scl, t) == 1:
            if v == 0:
                frames.append(Frame(t, t, "S", "start")); in_frame = True; bits = []; first = True
            else:
                frames.append(Frame(t, t, "P", "stop")); in_frame = False
            continue
        if line == "scl" and v == 1 and in_frame:
            if not bits:
                byte_t0 = t
            bits.append(store.level_at(sda, t))
            if len(bits) == 9:
                val = int("".join(map(str, bits[:8])), 2)
                ack = bits[8] == 0
                if first:
                    frames.append(Frame(byte_t0, t, f"addr 0x{val >> 1:02x} {'R' if val & 1 else 'W'}", "data"))
                    first = False
                else:
                    frames.append(Frame(byte_t0, t, f"0x{val:02x}", "data"))
                frames.append(Frame(t, t, "ACK" if ack else "NACK", "ack" if ack else "nack"))
                bits = []
    return frames


def decode_spi(store: SignalStore, sclk: int, mosi: int, cs: int | None = None, t0: float = 0.0, t1: float | None = None,
               cpol: int = 0, cpha: int = 0) -> list[Frame]:
    t1 = store.end_time if t1 is None else t1
    ts, vs, _ = store.digital(sclk)
    sample_edge = 1 if (cpol ^ cpha) == 0 else 0
    frames: list[Frame] = []
    bits: list[int] = []
    bt0 = 0.0
    for t, v in zip(ts, vs):
        if not (t0 <= t <= t1) or v != sample_edge:
            continue
        if cs is not None and store.level_at(cs, float(t)) != 0:
            bits = []
            continue
        if not bits:
            bt0 = float(t)
        bits.append(store.level_at(mosi, float(t)))
        if len(bits) == 8:
            val = int("".join(map(str, bits)), 2)
            frames.append(Frame(bt0, float(t), f"0x{val:02x}"))
            bits = []
    return frames


DECODERS = {"uart": decode_uart, "i2c": decode_i2c, "spi": decode_spi, "onewire": decode_onewire}
