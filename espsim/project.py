"""The project: one directory with an `espsim.json` and the firmware sources.

`espsim.json` is the contract between the user (through the UI), LLM agents (through MCP or by
editing the file directly) and the engine. The app watches it and reloads on every external
change, so an agent can edit the circuit with a plain file write and see it live.

    {
      "espsim": 1,
      "name": "weather_station",
      "board": "esp32s3-devkitc-1",
      "framework": "arduino",
      "sketch": "sketch",                    # firmware source dir, relative to the project
      "fqbn": null,                          # override the board's Arduino FQBN
      "parts": [ {"id": "led1", "type": "led", "pins": {"a": 5}, "x": 40, "y": 60}, ... ],
      "sim": {"wifi": [{"ssid": "espsim", "psk": ""}], "hostfwd": ["8080:80"], "console": "auto",
              "flash_mb": null, "psram_mb": null, "extra_args": []},
      "analyzer": {"channels": [{"pin": 5, "name": "LED"}]},
      "flash": {"port": null, "baud": 921600}
    }
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from . import catalog

FILE_NAME = "espsim.json"
SCHEMA_VERSION = 1

DEFAULT_SIM = {"wifi": [], "hostfwd": [], "console": "auto", "flash_mb": None, "psram_mb": None, "extra_args": []}
ID_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_\-]{0,31}$")
LAYOUT_KEYS = {"x", "y", "scale"}


@dataclass
class Issue:
    level: str          # "error" or "warning"
    part: str | None
    message: str

    def as_dict(self) -> dict:
        return {"level": self.level, "part": self.part, "message": self.message}

    def __str__(self) -> str:
        return f"{self.level}: {self.part + ': ' if self.part else ''}{self.message}"


def _hash(data: bytes) -> str:
    return hashlib.sha1(data).hexdigest()


class Project:
    def __init__(self, root: Path, data: dict):
        self.root = Path(root).resolve()
        self.data = data
        self._normalize()

    # ------------------------------------------------------------------ load / save
    @classmethod
    def load(cls, path: str | os.PathLike) -> "Project":
        p = Path(path).expanduser().resolve()
        f = p if p.is_file() else p / FILE_NAME
        if not f.exists():
            raise FileNotFoundError(f"no {FILE_NAME} in {p}")
        data = json.loads(f.read_text())
        return cls(f.parent, data)

    @classmethod
    def create(cls, root: str | os.PathLike, name: str | None = None, board: str = "esp32s3-devkitc-1",
               template: str = "blink", framework: str | None = None) -> "Project":
        root = Path(root).expanduser().resolve()
        if (root / FILE_NAME).exists():
            raise FileExistsError(f"{root / FILE_NAME} already exists")
        catalog.board_spec(board)
        root.mkdir(parents=True, exist_ok=True)
        name = name or root.name
        from .templates import IDF_TEMPLATES, MPY_TEMPLATES
        framework = framework or ("esp-idf" if template in IDF_TEMPLATES else "micropython" if template in MPY_TEMPLATES else "arduino")
        data = {"espsim": SCHEMA_VERSION, "name": name, "board": board, "framework": framework,
                "sketch": "firmware" if framework == "esp-idf" else "sketch",
                "fqbn": None, "parts": [], "sim": copy.deepcopy(DEFAULT_SIM), "analyzer": {"channels": []},
                "flash": {"port": None, "baud": 921600}}
        proj = cls(root, data)
        from .templates import apply_template
        apply_template(proj, template)
        proj.save()
        return proj

    @property
    def file(self) -> Path:
        return self.root / FILE_NAME

    def to_json(self) -> str:
        return json.dumps(self.data, indent=2) + "\n"

    def save(self) -> str:
        """Atomic write; returns the content hash so a watcher can ignore its own write."""
        text = self.to_json()
        tmp = self.file.with_suffix(".json.tmp")
        tmp.write_text(text)
        os.replace(tmp, self.file)
        return _hash(text.encode())

    def reload(self) -> None:
        self.data = json.loads(self.file.read_text())
        self._normalize()

    def _normalize(self) -> None:
        d = self.data
        d.setdefault("espsim", SCHEMA_VERSION)
        d.setdefault("name", self.root.name)
        d.setdefault("board", "esp32s3-devkitc-1")
        d.setdefault("framework", "arduino")
        d.setdefault("sketch", "sketch")
        d.setdefault("fqbn", None)
        d.setdefault("parts", [])
        sim = d.setdefault("sim", {})
        for k, v in DEFAULT_SIM.items():
            sim.setdefault(k, copy.deepcopy(v))
        d.setdefault("analyzer", {}).setdefault("channels", [])
        d.setdefault("flash", {}).setdefault("baud", 921600)
        d["flash"].setdefault("port", None)

    # ------------------------------------------------------------------ accessors
    @property
    def name(self) -> str: return self.data["name"]
    @property
    def board(self) -> catalog.BoardSpec: return catalog.board_spec(self.data["board"])
    @property
    def parts(self) -> list[dict]: return self.data["parts"]
    @property
    def sketch_dir(self) -> Path: return self.root / self.data["sketch"]
    @property
    def build_dir(self) -> Path: return self.root / "build"
    @property
    def fqbn(self) -> str: return self.data.get("fqbn") or self.board.fqbn

    @property
    def framework(self) -> str:
        return self.data.get("framework", "arduino")

    def sketch_main(self) -> Path:
        """The main source: the .ino Arduino compiles (<sketch>/<sketch>.ino), or IDF's main/main.c(pp)."""
        if self.framework == "micropython":
            return self.sketch_dir / "main.py"
        if self.framework == "esp-idf":
            for name in ("main.c", "main.cpp"):
                if (self.sketch_dir / "main" / name).exists():
                    return self.sketch_dir / "main" / name
            return self.sketch_dir / "main" / "main.c"
        return self.sketch_dir / f"{self.sketch_dir.name}.ino"

    def part(self, pid: str) -> dict:
        for p in self.parts:
            if p.get("id") == pid:
                return p
        raise NotFound(f"no part '{pid}'" + (f" (parts: {', '.join(q.get('id', '?') for q in self.parts)})" if self.parts else ""))

    def check_pins(self, type_: str, pins: dict | None) -> dict:
        """Pins as asked for by a person or an agent, checked: names the part has, GPIO numbers the board has (None or
        "" disconnects). Returns them with the numbers as ints; ValueError says what is wrong."""
        spec = catalog.part_spec(type_)
        names = {ps.name for ps in spec.pins}
        board = self.board
        out = {}
        for k, v in (pins or {}).items():
            if k not in names:
                raise ValueError(f"{type_} has no pin '{k}' (its pins: {', '.join(ps.name for ps in spec.pins)})")
            if v is None or v == "":
                out[k] = None
                continue
            try:
                g = int(v)
            except (TypeError, ValueError):
                raise ValueError(f"pin '{k}': a GPIO number, not {v!r}") from None
            if g not in board.gpios:
                raise ValueError(f"GPIO{g} is not a pin of the {board.label} (its GPIOs: "
                                 f"{', '.join(str(x) for x in board.gpios)})")
            out[k] = g
        return out

    def new_part_id(self, type_: str) -> str:
        base = {"potentiometer": "pot", "ws2812": "pixels", "rgb_led": "rgb", "ssd1306": "oled", "sh1106": "oled",
                "ili9341": "tft", "st7789": "tft", "st7789_par8": "tft", "gc9a01": "round", "st7735": "tft", "ili9488": "tft", "st7796": "tft", "led_matrix": "matrix", "lcd1602": "lcd", "lcd2004": "lcd", "button": "btn",
                "logic_probe": "probe", "xpt2046": "touch", "ft6206": "touch", "gt911": "touch", "cst816": "touch", "bme280": "bme", "bmp280": "bmp",
                "mpu6050": "imu", "ds18b20": "temp", "hcsr04": "sonar", "max7219": "matrix", "tm1637": "segs",
                "rotary_encoder": "knob", "a4988": "stepper", "uln2003": "stepper", "sd_card": "sd", "keypad": "keypad",
                "tca8418": "kbdctl", "gps": "gps", "meshtastic": "lora", "max98357a": "speaker", "bh1750": "light", "sht31": "sht", "aht20": "aht", "ds3231": "rtc", "ina219": "power", "ads1115": "adc", "at24c32": "eeprom", "mcp4725": "dac", "pcf8574": "io"}.get(type_, type_)
        used = {p.get("id") for p in self.parts}
        n = 1
        while f"{base}{n}" in used:
            n += 1
        return f"{base}{n}"

    # ------------------------------------------------------------------ edits
    SHARED_BUS = ("sda", "scl", "sclk", "mosi", "miso")

    def used_gpios(self, exclude: str | None = None) -> set[int]:
        """GPIOs owned by a part (shared bus lines excluded: several parts may sit on one bus)."""
        used = set()
        for p in self.parts:
            if p.get("id") == exclude:
                continue
            for name, g in p.get("pins", {}).items():
                if isinstance(g, int) and name not in self.SHARED_BUS:
                    used.add(g)
        return used

    def suggest_pins(self, type_: str) -> dict:
        """Free, sensible GPIOs for a new part: the board's I2C/SPI defaults for bus lines, ADC pins for
        analog inputs, then free non-reserved GPIOs."""
        spec = catalog.part_spec(type_)
        b = self.board
        used = self.used_gpios()
        bus_used = {g for p in self.parts for n, g in p.get("pins", {}).items() if n in self.SHARED_BUS}
        out: dict[str, int] = {}

        def take(pool) -> int | None:
            for g in pool:
                if g not in used and g not in bus_used and g not in out.values():
                    used.add(g)
                    return g
            return None
        free = [g for g in b.gpios if g not in b.reserved] + [g for g in b.gpios if g in b.reserved and g not in (19, 20, 43, 44)]
        has_i2c = any(ps.name == "sda" for ps in spec.pins)
        for ps in spec.pins:
            spi_display = spec.display and any(x.name == "dc" and x.required for x in spec.pins)
            want = ps.required or (ps.name == "rst" and spi_display) or (has_i2c and ps.name in ("sda", "scl"))
            if not want:
                continue
            if ps.name == "sda":
                out["sda"] = b.i2c_default[0]
            elif ps.name == "scl":
                out["scl"] = b.i2c_default[1]
            elif ps.name in ("sclk", "mosi", "miso") and ps.name in b.spi_default:
                out[ps.name] = b.spi_default[ps.name]
            elif ps.name == "cs" and b.spi_default.get("cs") not in used:
                out["cs"] = b.spi_default["cs"]
                used.add(out["cs"])
            elif ps.role == "analog":
                g = take(b.adc)
                if g is not None:
                    out[ps.name] = g
            else:
                g = take(free)
                if g is not None:
                    out[ps.name] = g
        return out

    def add_part(self, type_: str, pins: dict | None = None, pid: str | None = None, props: dict | None = None,
                 x: int | None = None, y: int | None = None) -> dict:
        spec = catalog.part_spec(type_)
        if pins is None:
            pins = {} if (type_ == "keypad" and (props or {}).get("ctrl")) else self.suggest_pins(type_)
        pid = pid or self.new_part_id(type_)
        if any(p.get("id") == pid for p in self.parts):
            raise ValueError(f"part id '{pid}' already used")
        if not ID_RE.match(pid):
            raise ValueError(f"bad part id '{pid}' (letters, digits, _ and -, starting with a letter)")
        part = {"id": pid, "type": type_, "pins": {k: int(v) for k, v in (pins or {}).items() if v is not None}}
        if type_ in ("tp4056", "max17048") and not (props or {}).get("cell"):
            cell = next((q["id"] for q in self.parts if q.get("type") == "lipo"), None)   # the first cell
            if cell:
                part["cell"] = cell
        part.update(spec.prop_defaults())
        for k, v in (props or {}).items():
            part[k] = v
        if spec.touch and not part.get("display"):
            # cover the first display that has no touch controller yet
            taken = {p.get("display") for p in self.parts if catalog.PARTS.get(p.get("type")) and catalog.PARTS[p["type"]].touch}
            part["display"] = next((p["id"] for p in self.parts if catalog.PARTS.get(p.get("type")) and catalog.PARTS[p["type"]].display
                                    and p["id"] not in taken), "")
        if x is None or y is None:
            x, y = self.free_spot(part)
        part["x"], part["y"] = int(x), int(y)
        self.parts.append(part)
        return part

    @staticmethod
    def footprint(part: dict) -> tuple[int, int]:
        """Approximate size of a part on the canvas (with its pin labels), for placement."""
        spec = catalog.PARTS.get(part.get("type"))
        if spec and spec.display:
            k = int(part.get("scale", 0) or (2 if part.get("type") in ("ssd1306", "sh1106") else 1))
            w, h = int(part.get("width", 128)) * k, int(part.get("height", 64)) * k
            return max(w, h) + 70, max(w, h) + 50     # rotation may swap the axes
        if part.get("type") in ("lcd1602", "lcd2004"):
            return 300, 160 if part.get("type") == "lcd2004" else 110
        if part.get("type") == "max7219":
            n = int(part.get("chain", 1) or 1)
            return (n * 8 * 12 + 80, 160) if part.get("shape", "matrix") == "matrix" else (n * 8 * 26 + 80, 110)
        if part.get("type") == "keypad":
            return 230, 230
        if part.get("type") in ("battery", "lipo"):
            return 240, 130
        if part.get("type") == "tp4056":
            return 200, 115
        if part.get("type") == "max17048":
            return 200, 90
        if part.get("type") == "tm1637":
            return int(part.get("digits", 4)) * 34 + 90, 110
        if part.get("type") == "ws2812":
            n = int(part.get("width") or 0) or int(part.get("count", 8))
            return max(160, n * 18 + 70), 70 + 18 * max(1, int(part.get("height") or 1))
        if spec and spec.controls:
            return 280, 34 + 12 * len(spec.controls) + 14 + 30
        w, h = spec.size if spec else (80, 50)
        return max(140, w + 80), max(100, h + 50)

    def free_spot(self, new: dict) -> tuple[int, int]:
        """The first free place right of the board, scanning rows, so parts never overlap."""
        w, h = self.footprint(new)
        rects = [(p.get("x", 0), p.get("y", 0), *self.footprint(p)) for p in self.parts if p is not new]
        right = max(1200 - w, 331)      # wrap into rows within a usual canvas width
        for y in range(30, 4000, 30):
            for x in range(330, right, 30):
                if all(x + w <= rx or rx + rw <= x or y + h <= ry or ry + rh <= y for rx, ry, rw, rh in rects):
                    return x + 44, y      # the pin labels sit left of the part's frame
        return 330, 30 + 200 * len(self.parts)

    def arrange(self) -> None:
        """Re-place every part without overlaps: displays first (largest), then the rest."""
        order = sorted(self.parts, key=lambda p: -self.footprint(p)[0] * self.footprint(p)[1])
        placed: list[dict] = []
        saved = self.data["parts"]
        for p in order:
            self.data["parts"] = placed
            p["x"], p["y"] = self.free_spot(p)
            placed.append(p)
        self.data["parts"] = [p for p in saved]

    def update_part(self, pid: str, pins: dict | None = None, props: dict | None = None,
                    x: int | None = None, y: int | None = None, new_id: str | None = None) -> dict:
        part = self.part(pid)
        if pins:
            for k, v in pins.items():
                if v is None or v == "":
                    part["pins"].pop(k, None)
                else:
                    part["pins"][k] = int(v)
        for k, v in (props or {}).items():
            if k in ("id", "type", "pins"):
                continue
            part[k] = v
        if x is not None:
            part["x"] = int(x)
        if y is not None:
            part["y"] = int(y)
        if new_id and new_id != pid:
            if not ID_RE.match(new_id) or any(p.get("id") == new_id for p in self.parts):
                raise ValueError(f"bad or duplicate id '{new_id}'")
            part["id"] = new_id
            for q in self.parts:                            # references by id follow the rename
                for ref in ("ctrl", "display", "cell"):
                    if q.get(ref) == pid:
                        q[ref] = new_id
        return part

    def free_gpio(self, analog: bool = False) -> int | None:
        """A GPIO no part uses, avoiding the board's reserved (strapping, flash, USB) pins when possible."""
        b = self.board
        used = {g for p in self.parts for g in p.get("pins", {}).values()}
        pool = [g for g in (b.adc if analog else b.gpios) if g not in used]
        return next((g for g in pool if g not in b.reserved), pool[0] if pool else None)

    def remove_part(self, pid: str) -> None:
        self.data["parts"] = [p for p in self.parts if p.get("id") != pid]

    # ------------------------------------------------------------------ validation
    def validate(self) -> list[Issue]:
        issues: list[Issue] = []
        try:
            board = self.board
        except ValueError as e:
            return [Issue("error", None, str(e))]
        if board.status != "stable":
            issues.append(Issue("warning", None, f"{board.label}: the engine's support for this chip is {board.status}"))
        seen_ids: set[str] = set()
        drivers: dict[int, list[str]] = {}       # gpio -> parts that drive / own it exclusively
        bus_pins: dict[int, list[str]] = {}
        i2c_addrs: dict[tuple, str] = {}
        for p in self.parts:
            pid, ty = p.get("id", "?"), p.get("type", "?")
            if pid in seen_ids:
                issues.append(Issue("error", pid, "duplicate part id"))
            seen_ids.add(pid)
            try:
                spec = catalog.part_spec(ty)
            except ValueError as e:
                issues.append(Issue("error", pid, str(e)))
                continue
            pins = p.get("pins", {})
            names = {ps.name for ps in spec.pins}
            for k in pins:
                if k not in names:
                    issues.append(Issue("error", pid, f"{ty} has no pin '{k}' (pins: {', '.join(sorted(names))})"))
            i2c_wired = "sda" in pins or "scl" in pins
            spi_wired = "dc" in pins
            if ty == "voltage_divider":
                try:
                    volts = catalog.divider_voltage(p)
                except ValueError as e:
                    issues.append(Issue("error", pid, str(e)))
                else:
                    if "sig" in pins and round(volts, 12) > 3.3:   # 4.4 * 0.75 rounds just above 3.3
                        issues.append(Issue("warning", pid, f"GPIO{pins['sig']}: voltage divider gives {volts:g} V, "
                                            "over the 3.3 V ADC range. Increase r1 or reduce r2."))
            if ty in ("tp4056", "max17048"):
                cell = next((q for q in self.parts if q.get("id") == p.get("cell")), None)
                if not p.get("cell"):
                    issues.append(Issue("error", pid, "not connected to a cell: set its cell to a lipo part"))
                elif not cell or cell.get("type") not in ("lipo", "battery"):
                    issues.append(Issue("error", pid, f"cell '{p.get('cell')}' is not a lipo part"))
            via_ctrl = ty == "keypad" and bool(p.get("ctrl"))
            if via_ctrl:
                ctrl = next((q for q in self.parts if q.get("id") == p["ctrl"]), None)
                if not ctrl or ctrl.get("type") != "tca8418":
                    issues.append(Issue("error", pid, f"ctrl '{p['ctrl']}' is not a tca8418 part"))
                nkeys = len(str(p.get("keys", "")).split()) if " " in str(p.get("keys", "")) else len(str(p.get("keys", "")))
                rows = max(1, (nkeys + 3) // 4)
                if int(p.get("row0", 0)) + rows > 8 or int(p.get("col0", 0)) + 4 > 10:
                    issues.append(Issue("error", pid, "does not fit the controller's 8x10 matrix at row0/col0"))
                if pins:
                    issues.append(Issue("warning", pid, f"wired through {p['ctrl']}: its GPIO pins ({', '.join(f'{k}={v}' for k, v in pins.items())}) are ignored"))
            for ps in spec.pins:
                if ps.required and ps.name not in pins and not via_ctrl:
                    issues.append(Issue("error", pid, f"pin '{ps.name}' is not connected ({ps.desc or ps.role})"))
            if ty in ("ssd1306", "sh1106") and not i2c_wired and not spi_wired:
                issues.append(Issue("error", pid, "connect sda/scl (I2C) or sclk/mosi/cs/dc (SPI)"))
            for name, g in pins.items():
                if not isinstance(g, int):
                    issues.append(Issue("error", pid, f"pin '{name}' must be a GPIO number"))
                    continue
                if g not in board.gpios:
                    issues.append(Issue("error", pid, f"GPIO{g} ({name}) is not available on {board.label}"))
                ps = next((x for x in spec.pins if x.name == name), None)
                if g in board.reserved and board.reserved[g] == "input only" and ps and ps.role in ("out", "bus"):
                    issues.append(Issue("error", pid, f"GPIO{g} ({name}) is input only on {board.label}: the chip can't drive it"))
                elif g in board.reserved:
                    issues.append(Issue("warning", pid, f"GPIO{g} ({name}): {board.reserved[g]}"))
                if ps and ps.role == "analog" and g not in board.adc:
                    issues.append(Issue("error", pid, f"GPIO{g} is not an ADC input on {board.label} (ADC pins: {', '.join(map(str, board.adc))})"))
                if ps and ps.role == "bus":
                    bus_pins.setdefault(g, []).append(f"{pid}.{name}")
                elif ps and ps.name not in ("sclk", "mosi", "miso"):
                    drivers.setdefault(g, []).append(f"{pid}.{name}")
                else:
                    bus_pins.setdefault(g, []).append(f"{pid}.{name}")
            if i2c_wired:
                key = (pins.get("sda"), pins.get("scl"), int(p.get("addr", 0)))
                if key in i2c_addrs:
                    issues.append(Issue("error", pid, f"I2C address 0x{key[2]:02x} already used by {i2c_addrs[key]} on the same bus"))
                i2c_addrs[key] = pid
            if ty in catalog.FIVE_VOLT and str(p.get("supply", "5V")) == "5V":
                lines, advice = catalog.FIVE_VOLT[ty]
                wired = [(n, pins[n]) for n in lines if isinstance(pins.get(n), int)]
                if wired:
                    where = ", ".join(f"{n} on GPIO{g}" for n, g in wired)
                    issues.append(Issue("warning", pid, f"5 V module ({where}): " + advice.format(g=wired[0][1])
                                        + ". If it is powered from 3.3 V or already level-shifted, set its supply."))
        issues += self._pullup_issues()
        issues += self._current_issues()
        for g, users in drivers.items():
            if len(users) > 1:
                issues.append(Issue("error", None, f"GPIO{g} is wired to {', '.join(users)}"))
            if g in bus_pins:
                issues.append(Issue("error", None, f"GPIO{g} is both a bus line ({', '.join(bus_pins[g])}) and {', '.join(users)}"))
        if not self.sketch_main().exists():
            issues.append(Issue("warning", None, f"sketch file {self.sketch_main().relative_to(self.root)} does not exist"))
        return issues

    def _pullup_issues(self) -> list[Issue]:
        """An I2C bus (an SDA/SCL pair) where no part brings pull-up resistors."""
        buses: dict[tuple, list[dict]] = {}
        for p in self.parts:
            pins = p.get("pins", {})
            if isinstance(pins.get("sda"), int) and isinstance(pins.get("scl"), int) and not p.get("ctrl"):
                buses.setdefault((pins["sda"], pins["scl"]), []).append(p)
        out = []
        for (sda, scl), parts in buses.items():
            def has(p):
                spec = catalog.PARTS.get(p.get("type"))
                default = next((pr.default for pr in spec.props if pr.name == "pullups"), True) if spec else True
                v = p.get("pullups", default)
                return v is True or str(v).lower() in ("1", "true", "yes")
            if not any(has(p) for p in parts):
                names = ", ".join(p.get("id", "?") for p in parts)
                out.append(Issue("warning", parts[0].get("id"), f"no pull-ups on the I2C bus SDA GPIO{sda} / SCL GPIO{scl} "
                                 f"({names}: bare chips): add 4.7 k from SDA and from SCL to 3.3 V - the ESP32's internal "
                                 "ones (about 45 k) are too weak. If a module there has them, set its pullups."))
        return out

    def _current_issues(self) -> list[Issue]:
        """LEDs straight on GPIOs: the current their series resistor lets through, per pin."""
        out = []
        for p in self.parts:
            ty = p.get("type")
            if ty not in ("led", "rgb_led"):
                continue
            try:
                r = int(p.get("resistor", 220))
            except (TypeError, ValueError):
                continue
            colours = {"a": p.get("color", "#ff2020")} if ty == "led" else {"r": "#ff0000", "g": "#00ff00", "b": "#0000ff"}
            for pin, colour in colours.items():
                g = p.get("pins", {}).get(pin)
                if not isinstance(g, int):
                    continue
                vf = catalog.led_forward_voltage(colour)
                if r <= 0:
                    out.append(Issue("error", p.get("id"), f"GPIO{g} ({pin}): no series resistor - the LED would take far more "
                                     f"than the pin's {catalog.PIN_MA_MAX:.0f} mA. Add one (220 ohm is typical)."))
                    continue
                ma = max(0.0, (3.3 - vf) / r * 1000)
                if ma > catalog.PIN_MA_MAX:
                    out.append(Issue("error", p.get("id"), f"GPIO{g} ({pin}): {ma:.0f} mA through {r} ohm, over the pin's "
                                     f"{catalog.PIN_MA_MAX:.0f} mA maximum: a bigger resistor"))
                elif ma > catalog.PIN_MA_OK:
                    out.append(Issue("warning", p.get("id"), f"GPIO{g} ({pin}): {ma:.0f} mA through {r} ohm, more than the "
                                     f"{catalog.PIN_MA_OK:.0f} mA a pin drives comfortably: {int((3.3 - vf) / 0.015)} ohm or more"))
        return out

    # ------------------------------------------------------------------ engine export
    def engine_circuit(self) -> dict:
        parts = []
        for p in self.parts:
            q = {k: v for k, v in p.items() if k not in LAYOUT_KEYS}
            # numbers given as text in the UI ("90") are numbers for the engine; "auto" stays text
            for k, v in list(q.items()):
                if isinstance(v, str) and re.fullmatch(r"-?\d+", v) and k not in ("id", "type"):
                    q[k] = int(v)
            if isinstance(q.get("route"), str):              # a GPS route typed as JSON text
                try:
                    q["route"] = json.loads(q["route"]) if q["route"].strip() else []
                except ValueError:
                    q["route"] = []
            if q.get("type") == "sd_card":
                q["image"] = str(self.ensure_sd_image(p))
            if q.get("type") == "voltage_divider":
                q["type"] = "analog"                       # host drives the ADC, no engine device
            if q.get("type") == "keypad" and q.get("ctrl"):
                q["pins"] = {}                              # scanned by its controller, not by GPIOs
            parts.append(q)
        return {"parts": parts, "probe_mask": "ffffffffffffffff", "cpu_hz": self.board.cpu_hz}

    def ensure_sd_image(self, part: dict) -> Path:
        """The SD card's image file, created and FAT-formatted on first use."""
        img = Path(part.get("image") or "sd/sd.img")
        if not img.is_absolute():
            img = self.root / img
        if not img.exists():
            import shutil
            import subprocess
            img.parent.mkdir(parents=True, exist_ok=True)
            size = max(32, int(part.get("size_mb", 64))) << 20
            tmp = img.with_name(img.name + ".new")              # formatted under another name: a failure never
            with open(tmp, "wb") as f:                          # leaves a blank, unformatted sd.img behind
                f.truncate(size)
            mkfs = shutil.which("mkfs.fat") or shutil.which("mkfs.vfat") or "/sbin/mkfs.fat"
            if os.name == "nt":
                raise RuntimeError("SD card images are not available on Windows yet (they need mkfs.fat and mtools)")
            try:
                subprocess.run([mkfs, "-F", "32" if size >= (256 << 20) else "16", "-n", "ESPSIM", str(tmp)],
                               check=True, capture_output=True, stdin=subprocess.DEVNULL, timeout=120)
            except BaseException:
                tmp.unlink(missing_ok=True)
                raise
            tmp.replace(img)
            self.sync_sd_seed(part, img)
        return img

    def sync_sd_seed(self, part: dict, img: Path | None = None) -> list[str]:
        """Bring the card's copy of the part's seed folder up to date (at every simulation start).

        .espsim/seed-<id>.json remembers what each seed file was when it was last copied in, so only
        the seed files changed since then are looked at. A card file that someone changed (it is
        neither the old seed nor the new one) is kept as /backup/<path> before the new one goes in;
        a seed file deleted from the card stays deleted. A file taken out of the seed folder (or renamed)
        leaves the card too, unless the card's copy was changed. Returns what was done, one line per file."""
        seed = part.get("seed")
        if not seed or not (self.root / seed).is_dir():
            return []
        import hashlib
        from . import sdimage
        img = img or self.ensure_sd_image(part)
        man_path = self.root / ".espsim" / f"seed-{part['id']}.json"
        try:
            manifest = json.loads(man_path.read_text())
        except (OSError, ValueError):
            manifest = {}
        h = lambda b: hashlib.sha1(b).hexdigest()
        todo = []
        for f in sorted((self.root / seed).rglob("*")):
            if f.is_file():
                rel = "/" + f.relative_to(self.root / seed).as_posix()
                data = f.read_bytes()
                if manifest.get(rel) != h(data):
                    todo.append((rel, data))
        removed = [rel for rel in manifest if not (self.root / seed / rel.lstrip("/")).is_file()]
        if not todo and not removed:
            return []
        on_card = {e["path"]: e for e in sdimage.listing(img, "/") if not e["dir"]}
        done = []
        try:
            self._sync_files(img, todo, removed, manifest, on_card, done, h)
        finally:                                                   # what was copied stays recorded, even after
            man_path.parent.mkdir(parents=True, exist_ok=True)     # a failure: the next start does the rest
            man_path.write_text(json.dumps(manifest, indent=1, sort_keys=True))
        return done

    @staticmethod
    def _sync_files(img, todo, removed, manifest, on_card, done, h) -> None:
        from . import sdimage
        for rel, data in todo:
            old = manifest.get(rel)
            if rel not in on_card:
                if old is None:                                    # new in the seed
                    sdimage.write(img, rel, data); done.append(f"added {rel}")
            else:
                cur = sdimage.read(img, rel)
                if cur != data:
                    if old is None or h(cur) != old:              # changed on the card: keep that copy
                        sdimage.write(img, "/backup" + rel, cur); done.append(f"updated {rel} (the card's copy is in /backup{rel})")
                    else:
                        done.append(f"updated {rel}")
                    sdimage.write(img, rel, data)
            manifest[rel] = h(data)
        for rel in removed:
            if rel in on_card and h(sdimage.read(img, rel)) == manifest[rel]:
                sdimage.delete(img, rel); done.append(f"removed {rel}")
            del manifest[rel]

    def sd_image(self, pid: str | None = None) -> Path:
        cards = [p for p in self.parts if p.get("type") == "sd_card" and (pid is None or p["id"] == pid)]
        if not cards:
            raise NotFound("no sd_card part" + (f" '{pid}'" if pid else "") + " in the circuit")
        return self.ensure_sd_image(cards[0])

    def write_engine_circuit(self) -> Path:
        out = self.root / ".espsim" / "circuit.json"
        out.parent.mkdir(exist_ok=True)
        out.write_text(json.dumps(self.engine_circuit(), indent=1))
        return out

    def pin_map(self) -> dict[int, list[str]]:
        """GPIO -> ["part.pin", ...] for labels in the analyzer and the board view."""
        m: dict[int, list[str]] = {}
        for p in self.parts:
            for name, g in p.get("pins", {}).items():
                if isinstance(g, int):
                    m.setdefault(g, []).append(f"{p['id']}.{name}")
        return m

    def summary(self) -> dict:
        return {"name": self.name, "root": str(self.root), "board": self.data["board"], "chip": self.board.chip,
                "fqbn": self.fqbn, "framework": self.data["framework"], "sketch": str(self.sketch_main()),
                "parts": self.parts, "sim": self.data["sim"], "issues": [i.as_dict() for i in self.validate()]}


class NotFound(KeyError):
    """A part (or SD card) that is not in the circuit. A KeyError, whose message reads as written (not quoted)."""

    def __str__(self) -> str:
        return str(self.args[0]) if self.args else "not found"


class FileWatcher:
    """Polls a set of files and calls back on external changes (content, not mtime, decides).

    `expect(path, hash)` marks a write of our own so it does not echo back as a change. `watch_tree(dir, wanted)`
    also picks up files created later in that folder (a new header saved from another editor)."""

    def __init__(self, callback: Callable[[Path], None], interval: float = 0.4):
        self.callback = callback
        self.interval = interval
        self._files: dict[Path, tuple[float, str]] = {}
        self._expected: dict[Path, str] = {}
        self._trees: list[tuple[Path, Callable[[Path], bool]]] = []
        self._ticks = 0
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="espsim-watch", daemon=True)
        self._thread.start()

    def watch(self, path: Path) -> None:
        path = Path(path)
        with self._lock:
            self._files[path] = self._stat(path)

    def watch_tree(self, root: Path, wanted: Callable[[Path], bool]) -> None:
        """Watch the files under `root` that `wanted` accepts, those there now and those created later (looked
        for every few polls; folders named build, .git or .espsim are not entered)."""
        root = Path(root)
        with self._lock:
            self._trees.append((root, wanted))
        for f in self._scan(root, wanted):
            self.watch(f)

    def adopt_new(self) -> None:
        """Take the files as they are now, without calling back: changes to watched files and files new in the watched
        folders since the last look (a build or run about to start takes them in anyway, and must not be restarted
        for them once it runs)."""
        with self._lock:
            trees = list(self._trees)
            known = [f for f in self._files if any(f.is_relative_to(r) for r, _ in trees)]   # (not espsim.json:
        for f in known:                                                                   # that one is reloaded)
            st = self._stat(f)
            with self._lock:
                if f in self._files:
                    self._files[f] = st
                    if self._expected.get(f) == st[1]:
                        self._expected.pop(f)
        for root, wanted in trees:
            try:
                found = self._scan(root, wanted)
            except OSError:
                continue
            for f in found:
                if f not in self._files:
                    st = self._stat(f)
                    with self._lock:
                        self._files.setdefault(f, st)

    @staticmethod
    def _scan(root: Path, wanted: Callable[[Path], bool]) -> list[Path]:
        out = []
        for d, dirs, files in os.walk(root):
            dirs[:] = [x for x in dirs if x not in ("build", ".git", ".espsim", "__pycache__", "managed_components")]
            out += [Path(d) / f for f in files if wanted(Path(d) / f)]
        return out

    def unwatch_all(self) -> None:
        with self._lock:
            self._files.clear()
            self._trees.clear()
            self._expected.clear()

    def expect(self, path: Path, content_hash: str) -> None:
        with self._lock:
            self._expected[Path(path)] = content_hash

    @staticmethod
    def _stat(path: Path) -> tuple[float, str]:
        try:
            st = path.stat()
            return (st.st_mtime, _hash(path.read_bytes()))
        except OSError:
            return (0.0, "")

    def _run(self) -> None:
        while not self._stop.wait(self.interval):
            self._ticks += 1
            if self._ticks % 5 == 0:                       # new files in the watched folders: a change too
                with self._lock:
                    trees = list(self._trees)
                for root, wanted in trees:
                    try:
                        new = [f for f in self._scan(root, wanted) if f not in self._files]
                    except OSError:
                        continue
                    for f in new:
                        with self._lock:
                            if (root, wanted) not in self._trees:      # unwatched meanwhile
                                break
                            st = self._files[f] = self._stat(f)
                            if st[1] and st[1] == self._expected.pop(f, None):
                                continue                   # our own write (write_file), already handled
                        try:
                            self.callback(f)
                        except Exception as e:
                            print(f"[watch] callback failed: {e}")
            with self._lock:
                items = list(self._files.items())
            for path, (mtime, h) in items:
                try:
                    m = path.stat().st_mtime
                except OSError:
                    continue
                if m == mtime:
                    continue
                new = self._stat(path)
                with self._lock:
                    if path not in self._files:            # unwatched meanwhile (another project opened)
                        continue
                    self._files[path] = new
                    expected = self._expected.pop(path, None)
                if new[1] != h and new[1] != expected:
                    try:
                        self.callback(path)
                    except Exception as e:      # a broken callback must not kill the watcher
                        print(f"[watch] callback failed: {e}")

    def stop(self) -> None:
        self._stop.set()
