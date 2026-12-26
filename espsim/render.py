"""Headless pictures of the simulated board: every display and part state composed into one
image (what an agent "sees" and what a video records). The GUI draws its own live view with
Qt; this renderer needs only Pillow so it works without a display server."""
from __future__ import annotations

import subprocess
import threading
import time
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from . import catalog, paths

BG = (236, 236, 232)
PANEL = (255, 255, 255)
INK = (30, 30, 30)
MUTED = (110, 110, 110)


def _font(size: int = 12):
    for name in ("DejaVuSansMono.ttf", "LiberationMono-Regular.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default()


def _hex(c: str, default=(255, 40, 40)) -> tuple:
    try:
        c = c.lstrip("#")
        return tuple(int(c[i:i + 2], 16) for i in (0, 2, 4))
    except Exception:
        return default


def _scale_for(w: int, h: int, max_w: int = 360, max_h: int = 300) -> int:
    return max(1, min(max_w // max(w, 1), max_h // max(h, 1), 4))


SEG_CHARS = {0x3f: "0", 0x06: "1", 0x5b: "2", 0x4f: "3", 0x66: "4", 0x6d: "5", 0x7d: "6", 0x07: "7", 0x7f: "8", 0x6f: "9",
             0x77: "A", 0x7c: "b", 0x39: "C", 0x5e: "d", 0x79: "E", 0x71: "F", 0x40: "-", 0x00: " ", 0x76: "H", 0x38: "L",
             0x73: "P", 0x3e: "U", 0x63: "o"}


def _seg_char(v: int) -> str:
    """A 7-segment pattern (bit 0 = a, bit 7 = dp) as the character it shows."""
    return SEG_CHARS.get(v & 0x7f, "?") + ("." if v & 0x80 else "")


def _seg_text(dev: dict, i: int) -> str:
    v = (dev.get("digits") or [0] * 8)[i]
    if not dev.get("on"):
        return " "
    if dev.get("decode", 0) >> i & 1:
        return "0123456789-EHLP "[v & 0x0f] + ("." if v & 0x80 else "")
    tm = 0
    for k, bit in enumerate((6, 5, 4, 3, 2, 1, 0)):
        if v >> bit & 1:
            tm |= 1 << k
    return _seg_char(tm | (v & 0x80))


def render_part(part: dict, state: dict | None, session, scale_displays: bool = True) -> Image.Image:
    """One tile: a title strip and the part's current look."""
    from .catalog import PARTS
    DISPLAYS = {k for k, s in PARTS.items() if s.display}
    f, fs = _font(12), _font(11)
    ty, pid = part.get("type"), part.get("id")
    st = state or {}
    body: Image.Image
    if ty in DISPLAYS:                                   # (every display part: TFTs, round ones, OLEDs)
        idx = session.display_index(pid) if session else None
        img = session.display_image(idx) if (session and idx is not None) else None
        if img is None:
            body = Image.new("RGB", (160, 100), (0, 0, 0))
            ImageDraw.Draw(body).text((8, 40), "no frame yet", fill=(120, 120, 120), font=fs)
        else:
            body = Image.fromarray(img, "RGB")
            if scale_displays:
                k = _scale_for(body.width, body.height)
                body = body.resize((body.width * k, body.height * k), Image.NEAREST)
    elif ty in ("lcd1602", "lcd2004"):
        cols, rows = (20, 4) if ty == "lcd2004" else (16, 2)
        cw, ch = 12, 20
        bl = st.get("backlight", True)
        body = Image.new("RGB", (cols * cw + 16, rows * ch + 16), (120, 170, 40) if bl else (60, 80, 30))
        d = ImageDraw.Draw(body)
        lines = st.get("lines") or [[32] * cols] * rows
        if st.get("display", True):
            for r, line in enumerate(lines[:rows]):
                text = "".join(chr(c) if 32 <= c < 127 else ("#" if c < 8 else "?") for c in line[:cols])
                d.text((8, 8 + r * ch), text, fill=(20, 30, 10), font=_font(16))
    elif ty == "led":
        on, br = st.get("on", False), float(st.get("brightness", 0.0))
        c = _hex(part.get("color", "#ff2020"))
        col = tuple(int(30 + (x - 30) * br) for x in c) if on else (60, 60, 60)
        body = Image.new("RGB", (60, 60), PANEL)
        ImageDraw.Draw(body).ellipse((10, 10, 50, 50), fill=col, outline=INK)
    elif ty == "led_matrix":
        pins = part.get("pins") or {}
        rows = sum(1 for i in range(1, 9) if f"r{i}" in pins) or 5
        cols = sum(1 for i in range(1, 17) if f"c{i}" in pins) or 8
        leds = [float(x) for x in (st.get("leds") or [])]
        top = max(leds) if leds else 0.0
        c = _hex(part.get("color", "#ff2020"))
        body = Image.new("RGB", (cols * 22 + 8, rows * 22 + 8), (22, 22, 22))
        dr = ImageDraw.Draw(body)
        for i in range(rows * cols):
            v = leds[i] / top if top > 0 and i < len(leds) else 0.0
            col = tuple(int(25 + (x - 25) * v) for x in c) if v > 0.02 else (50, 30, 30)
            x, y = 4 + (i % cols) * 22, 4 + (i // cols) * 22
            dr.ellipse((x + 3, y + 3, x + 18, y + 18), fill=col)
    elif ty == "rgb_led":
        rgb = st.get("rgb", [0, 0, 0])
        body = Image.new("RGB", (60, 60), PANEL)
        ImageDraw.Draw(body).ellipse((10, 10, 50, 50), fill=tuple(int(255 * float(x)) for x in rgb), outline=INK)
    elif ty in ("ws2812", "neopixel"):
        leds = st.get("leds", [])
        w, h = int(part.get("width") or 0), int(part.get("height") or 0)
        if not (w and h):
            w, h = max(1, len(leds)), 1
        s = 18 if w * h <= 64 else 10
        body = Image.new("RGB", (w * s + 8, h * s + 8), (25, 25, 25))
        d = ImageDraw.Draw(body)
        for i, c in enumerate(leds[: w * h]):
            r_, c_ = divmod(i, w)
            if part.get("serpentine") and r_ % 2:
                c_ = w - 1 - c_
            d.ellipse((4 + c_ * s + 2, 4 + r_ * s + 2, 4 + c_ * s + s - 2, 4 + r_ * s + s - 2), fill=tuple(c), outline=(70, 70, 70))
    elif ty == "servo":
        body = Image.new("RGB", (120, 80), PANEL)
        d = ImageDraw.Draw(body)
        d.arc((10, 10, 110, 110), 180, 360, fill=MUTED)
        ang = st.get("angle")
        if ang is not None:
            import math
            a = math.radians(180 - float(ang))
            d.line((60, 60, 60 + 45 * math.cos(a), 60 - 45 * math.sin(a)), fill=(200, 60, 20), width=4)
            d.text((4, 64), f"{float(ang):.0f} deg", fill=INK, font=fs)
        else:
            d.text((4, 64), "no pulse", fill=MUTED, font=fs)
    elif ty == "max7219":
        devs = st.get("devices") or []
        n = int(part.get("chain", 1) or 1)
        matrix = part.get("shape", "matrix") == "matrix"
        col = _hex(part.get("color", "#ff2a2a"))
        if matrix:
            body = Image.new("RGB", (n * 8 * 10 + 8, 8 * 10 + 8), (20, 20, 20))
            d = ImageDraw.Draw(body)
            for k in range(n):
                dev = devs[k] if k < len(devs) else {}
                for r in range(8):
                    v = 0xff if dev.get("test") else (dev.get("digits") or [0] * 8)[r]
                    for c in range(8):
                        on = (dev.get("on") or dev.get("test")) and v >> (7 - c) & 1
                        d.ellipse((4 + k * 80 + c * 10, 4 + r * 10, 12 + k * 80 + c * 10, 12 + r * 10), fill=col if on else (60, 20, 20))
        else:
            txt = "".join(_seg_text(dev, i) for dev in devs[:n] for i in range(7, -1, -1))
            body = Image.new("RGB", (max(120, len(txt) * 14 + 12), 40), (20, 20, 20))
            ImageDraw.Draw(body).text((6, 8), txt, fill=col, font=_font(20))
    elif ty == "tm1637":
        segs = st.get("segments") or [0] * 6
        txt = "".join(_seg_char(v) for v in segs[: int(part.get("digits", 4))]) if st.get("on") else ""
        body = Image.new("RGB", (int(part.get("digits", 4)) * 22 + 16, 40), (20, 20, 20))
        ImageDraw.Draw(body).text((8, 6), txt, fill=_hex(part.get("color", "#ff2a2a")), font=_font(22))
    elif ty in ("a4988", "uln2003", "rotary_encoder"):
        import math
        body = Image.new("RGB", (120, 80), PANEL)
        d = ImageDraw.Draw(body)
        d.ellipse((30, 10, 90, 70), fill=(190, 190, 190), outline=INK)
        if ty == "rotary_encoder":
            pos = st.get("position", 0)
            a = math.radians(90 - pos * 18)
            label = f"pos {pos}" + (" pressed" if st.get("pressed") else "")
        else:
            ang = float(st.get("angle", 0.0))
            a = math.radians(90 - ang)
            label = f"{ang:.1f} deg, pos {st.get('position', 0)}"
        d.line((60, 40, 60 + 26 * math.cos(a), 40 - 26 * math.sin(a)), fill=(200, 80, 20), width=4)
        d.text((4, 66), label, fill=INK, font=_font(10))
    else:
        body = Image.new("RGB", (120, 40), PANEL)
        d = ImageDraw.Draw(body)
        if ty in ("button", "switch"):
            txt = "PRESSED" if st.get("pressed") else "released"
        elif ty == "buzzer":
            txt = f"{st['tone_hz']:.0f} Hz" if st.get("tone_hz") else "silent"
        elif ty in ("relay", "logic_probe"):
            txt = f"level {st.get('level', '?')}"
        elif ty in catalog.PARTS and catalog.PARTS[ty].controls:
            spec = catalog.PARTS[ty]
            vals = [f"{c.name}={float(st.get(c.name, part.get(c.name, c.default))):g}{c.unit}" for c in spec.controls]
            txt = ", ".join(vals[:3]) + ("..." if len(vals) > 3 else "")
            body = Image.new("RGB", (max(120, int(f.getlength(txt)) + 12), 40), PANEL)
            d = ImageDraw.Draw(body)
        elif ty in ("potentiometer", "ldr"):
            pin = part.get("pins", {}).get("sig")
            v = session.analog_in.get(pin) if session else None
            txt = f"{v:.2f} V" if v is not None else f"{part.get('value', 0)} V"
        else:
            txt = ty
        d.text((6, 12), txt, fill=INK, font=f)
    title = f"{pid} ({ty})"
    tw = max(body.width, int(f.getlength(title)) + 12)
    tile = Image.new("RGB", (tw + 8, body.height + 26), PANEL)
    ImageDraw.Draw(tile).text((6, 4), title, fill=INK, font=f)
    tile.paste(body, (4, 22))
    return tile


def render_board(project, session, title: str | None = None, max_width: int = 1100) -> Image.Image:
    parts = project.parts
    states = session.parts if session else {}
    tiles = [render_part(p, states.get(p.get("id")), session) for p in parts]
    f = _font(13)
    header = title or (f"{project.name}  |  t = {session.sim_time:.2f} s" + ("  (paused)" if session and session.paused else "")
                       if session else project.name)
    # simple shelf packing
    x, y, row_h, pos = 8, 30, 0, []
    for t in tiles:
        if x + t.width > max_width and x > 8:
            x, y, row_h = 8, y + row_h + 8, 0
        pos.append((x, y))
        x += t.width + 8
        row_h = max(row_h, t.height)
    W = max(400, min(max_width, max((p[0] + t.width for p, t in zip(pos, tiles)), default=400) + 8))
    H = y + row_h + 8 if tiles else 60
    img = Image.new("RGB", (W, H), BG)
    ImageDraw.Draw(img).text((8, 8), header, fill=INK, font=f)
    for (px, py), t in zip(pos, tiles):
        img.paste(t, (px, py))
    return img


class VideoRecorder:
    """Pipes rendered frames into ffmpeg at a fixed frame rate (wall clock)."""

    def __init__(self, path: Path, frame_fn, fps: int = 20):
        self.path = Path(path)
        self.frame_fn = frame_fn
        self.fps = fps
        self.frames = 0
        self._stop = threading.Event()
        self._proc: subprocess.Popen | None = None
        self._thread = threading.Thread(target=self._run, name="espsim-rec", daemon=True)
        self.error: str | None = None

    def start(self) -> None:
        if not paths.ffmpeg():
            raise RuntimeError("ffmpeg is not installed")
        self._thread.start()

    def _run(self) -> None:
        size = None
        try:
            while not self._stop.is_set():
                t0 = time.time()
                img: Image.Image = self.frame_fn()
                if size is None:
                    size = (img.width // 2 * 2, img.height // 2 * 2)
                    ext = self.path.suffix.lower()
                    codec = ["-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "veryfast", "-crf", "20"] if ext != ".gif" else []
                    self._proc = subprocess.Popen([paths.ffmpeg(), "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgb24",
                                                   "-s", f"{size[0]}x{size[1]}", "-r", str(self.fps), "-i", "-", *codec, str(self.path)],
                                                  stdin=subprocess.PIPE)
                if img.size != size:
                    canvas = Image.new("RGB", size, BG)
                    canvas.paste(img.crop((0, 0, min(img.width, size[0]), min(img.height, size[1]))), (0, 0))
                    img = canvas
                assert self._proc and self._proc.stdin
                self._proc.stdin.write(img.tobytes())
                self.frames += 1
                left = 1.0 / self.fps - (time.time() - t0)
                if left > 0:
                    self._stop.wait(left)
        except Exception as e:
            self.error = str(e)
        finally:
            if self._proc and self._proc.stdin:
                try:
                    self._proc.stdin.close()
                    self._proc.wait(20)
                except Exception:
                    pass

    def stop(self) -> dict:
        self._stop.set()
        if self._thread.is_alive():
            self._thread.join(25)
        return {"path": str(self.path), "frames": self.frames, "seconds": self.frames / self.fps if self.fps else 0, "error": self.error}
