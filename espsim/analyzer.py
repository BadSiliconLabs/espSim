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
        self.dropped = 0
        self.end_time = 0.0
        self.version = 0

    def clear(self) -> None:
        with self._lock:
            self.t.clear(); self.v.clear(); self.initial.clear(); self.analog.clear(); self.markers.clear()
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


DECODERS = {"uart": decode_uart, "i2c": decode_i2c, "spi": decode_spi}
