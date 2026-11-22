"""Import a Wokwi project: its diagram.json (parts and wires) becomes espSim parts wired to GPIOs, and the sketch
next to it (sketch.ino, plus other .ino/.cpp/.h files and libraries.txt) is copied in.

Wires are followed through the diagram as nets, so a part pin connected to a board pin directly or through other
wires gets that GPIO. Parts espSim doesn't have are listed as skipped."""
from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

# wokwi type -> (espSim type, {wokwi pin: espSim pin}, extra properties)
PARTS: dict[str, tuple[str, dict[str, str], dict]] = {
    "wokwi-led": ("led", {"A": "a"}, {}),
    "wokwi-rgb-led": ("rgb_led", {"R": "r", "G": "g", "B": "b"}, {}),
    "wokwi-pushbutton": ("button", {"1.l": "io", "1.r": "io", "2.l": "io", "2.r": "io"}, {}),
    "wokwi-pushbutton-6mm": ("button", {"1.l": "io", "1.r": "io", "2.l": "io", "2.r": "io"}, {}),
    "wokwi-slide-switch": ("switch", {"1": "io", "2": "io", "3": "io"}, {}),
    "wokwi-potentiometer": ("potentiometer", {"SIG": "sig"}, {}),
    "wokwi-slide-potentiometer": ("potentiometer", {"SIG": "sig"}, {}),
    "wokwi-photoresistor-sensor": ("ldr", {"AO": "sig"}, {}),
    "wokwi-servo": ("servo", {"PWM": "pwm"}, {}),
    "wokwi-buzzer": ("buzzer", {"1": "io", "2": "io"}, {}),
    "wokwi-relay-module": ("relay", {"IN": "in"}, {}),
    "wokwi-ili9341": ("ili9341", {"SCK": "sclk", "MOSI": "mosi", "MISO": "miso", "CS": "cs", "D/C": "dc", "RST": "rst", "LED": "bl"}, {}),
    "board-ssd1306": ("ssd1306", {"SDA": "sda", "SCL": "scl"}, {}),
    "wokwi-ssd1306": ("ssd1306", {"SDA": "sda", "SCL": "scl", "DATA": "sda", "CLK": "scl"}, {}),
    "wokwi-lcd1602": ("lcd1602", {"SDA": "sda", "SCL": "scl"}, {}),
    "wokwi-lcd2004": ("lcd2004", {"SDA": "sda", "SCL": "scl"}, {}),
    "wokwi-dht22": ("dht22", {"SDA": "data"}, {}),
    "wokwi-ds18b20": ("ds18b20", {"DQ": "data"}, {}),
    "board-ds18b20": ("ds18b20", {"DQ": "data"}, {}),
    "wokwi-hc-sr04": ("hcsr04", {"TRIG": "trig", "ECHO": "echo"}, {}),
    "wokwi-mpu6050": ("mpu6050", {"SDA": "sda", "SCL": "scl"}, {}),
    "board-bme280": ("bme280", {"SDA": "sda", "SCL": "scl"}, {}),
    "wokwi-neopixel": ("ws2812", {"DIN": "din"}, {"count": 1}),
    "wokwi-led-ring": ("ws2812", {"DIN": "din"}, {}),
    "wokwi-led-strip": ("ws2812", {"DIN": "din"}, {}),
    "wokwi-neopixel-matrix": ("ws2812", {"DIN": "din"}, {}),
    "wokwi-ky-040": ("rotary_encoder", {"CLK": "clk", "DT": "dt", "SW": "sw"}, {}),
    "wokwi-membrane-keypad": ("keypad", {**{f"R{i}": f"r{i}" for i in range(1, 5)}, **{f"C{i}": f"c{i}" for i in range(1, 5)}}, {}),
    "wokwi-max7219-matrix": ("max7219", {"DIN": "din", "CS": "cs", "CLK": "clk"}, {}),
    "wokwi-tm1637-7segment": ("tm1637", {"CLK": "clk", "DIO": "dio"}, {}),
    "wokwi-a4988": ("a4988", {"STEP": "step", "DIR": "dir", "ENABLE": "en"}, {}),
    "wokwi-microsd-card": ("sd_card", {"SCK": "sclk", "DI": "mosi", "DO": "miso", "CS": "cs"}, {}),
}

BOARDS = {
    "wokwi-esp32-devkit-v1": "esp32-devkitc", "board-esp32-devkit-c-v4": "esp32-devkitc",
    "board-esp32-s3-devkitc-1": "esp32s3-devkitc-1", "board-esp32-c3-devkitm-1": "esp32c3-devkitm-1",
}


def _gpio(pin: str) -> int | None:
    """A board pin name -> GPIO number: 2, D2, GPIO2, IO2; None for power pins (3V3, GND, VIN, 5V...)."""
    m = re.fullmatch(r"(?:GPIO|IO|D)?(\d+)(?:\.\w)?", pin.strip(), re.I)
    return int(m.group(1)) if m else None


def import_diagram(diagram: Path, dest: Path, board: str | None = None):
    """Create an espSim project in dest from a Wokwi diagram.json; returns (project, notes)."""
    from .project import Project
    data = json.loads(Path(diagram).read_text())
    parts = data.get("parts", [])
    boards = [p for p in parts if p.get("type", "").startswith(("board-esp32", "wokwi-esp32"))]
    if not boards:
        raise ValueError("no ESP32 board in the diagram")
    bpart = boards[0]
    board = board or BOARDS.get(bpart["type"], "esp32s3-devkitc-1")
    # nets: union-find over "part:pin" ends
    parent: dict[str, str] = {}

    def find(a):
        parent.setdefault(a, a)
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a
    for c in data.get("connections", []):
        if len(c) >= 2:
            parent[find(str(c[0]))] = find(str(c[1]))
    # a series resistor joins its two ends (an LED behind one still finds its GPIO)
    for p in parts:
        if p.get("type") == "wokwi-resistor":
            a, b = f"{p['id']}:1", f"{p['id']}:2"
            parent[find(a)] = find(b)
    nets: dict[str, list[str]] = {}
    for end in list(parent):
        nets.setdefault(find(end), []).append(end)

    def gpio_of(part_id: str, pin: str) -> int | None:
        end = f"{part_id}:{pin}"
        if end not in parent:
            return None
        for other in nets[find(end)]:
            pid, _, opin = other.partition(":")
            if pid == bpart["id"]:
                g = _gpio(opin)
                if g is not None:
                    return g
        return None

    proj = Project.create(dest, None, board, "empty")
    notes = []
    for p in parts:
        if p is bpart or p.get("type", "").startswith(("board-esp32", "wokwi-esp32")) or p.get("type") == "wokwi-resistor":
            continue
        spec = PARTS.get(p.get("type", ""))
        if not spec:
            notes.append(f"skipped {p.get('id')} ({p.get('type')}): no espSim part for it")
            continue
        ty, pinmap, extra = spec
        pins = {}
        for wpin, epin in pinmap.items():
            g = gpio_of(p["id"], wpin)
            if g is not None and epin not in pins:
                pins[epin] = g
        pid = re.sub(r"[^\w]", "_", p["id"])
        try:
            part = proj.add_part(ty, pins, pid, None, int(p.get("left", 0)) + 400, int(p.get("top", 0)) + 40)
        except Exception as e:                   # an id clash or a bad pin: keep going
            notes.append(f"skipped {p['id']}: {e}")
            continue
        attrs = p.get("attrs", {})
        part.update(extra)
        if ty == "led" and attrs.get("color"):
            part["color"] = attrs["color"]
        if ty == "ws2812" and attrs.get("pixels"):
            part["count"] = int(attrs["pixels"])
        if ty == "ws2812" and attrs.get("rows") and attrs.get("cols"):
            part["width"], part["height"] = int(attrs["cols"]), int(attrs["rows"])
        if ty == "lcd1602" and attrs.get("pins") != "i2c" and "sda" not in pins:
            notes.append(f"{p['id']}: only the I2C (PCF8574) LCD is simulated; wire it with pins=i2c")
        if not pins:
            notes.append(f"{p['id']} ({ty}): no wire to a GPIO found")
    # the sketch and its friends
    src = Path(diagram).parent
    sk = proj.sketch_dir
    sk.mkdir(parents=True, exist_ok=True)
    inos = sorted(src.glob("*.ino"))
    if inos:
        shutil.copy(inos[0], proj.sketch_main())
        for f in inos[1:] + sorted(src.glob("*.cpp")) + sorted(src.glob("*.h")) + sorted(src.glob("*.c")):
            shutil.copy(f, sk / f.name)
    else:
        notes.append("no .ino next to diagram.json: the sketch is empty")
    libs = src / "libraries.txt"
    if libs.exists():
        wanted = [l.split("@")[0].strip() for l in libs.read_text().splitlines() if l.strip() and not l.startswith("#")]
        if wanted:
            notes.append("libraries.txt lists: " + ", ".join(wanted) + " (install them with Libraries...)")
    proj.save()
    return proj, notes
