"""The part and board catalog: what can be placed in a circuit, which pins it has, which
properties it takes, and the dev boards (chip + header pinout) a project is built on.

This is the single source of truth shared by the builder UI, the MCP tools, validation and
the export to the engine's circuit JSON. A part in a project is a dict:

    {"id": "led1", "type": "led", "pins": {"a": 5}, "color": "#ff0000", "x": 40, "y": 60}

`pins` maps the part's pin names to GPIO numbers; every other key except `x`/`y` is a
property passed through to the engine unchanged.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class PinSpec:
    name: str
    role: str            # "out" (chip drives it), "in" (part drives it), "analog", "bus"
    required: bool = True
    desc: str = ""


@dataclass(frozen=True)
class PropSpec:
    name: str
    kind: str            # "int", "float", "bool", "str", "color", "choice"
    default: Any
    desc: str = ""
    choices: tuple = ()


@dataclass(frozen=True)
class PartSpec:
    type: str
    label: str
    category: str
    desc: str
    pins: tuple[PinSpec, ...]
    props: tuple[PropSpec, ...] = ()
    size: tuple[int, int] = (80, 50)     # drawing size in the builder, px
    display: bool = False                 # produces a display frame
    interactive: str = ""                 # "button", "switch", "analog" ...
    arduino_libs: tuple[str, ...] = ()    # libraries the usual sketch needs

    def prop_defaults(self) -> dict:
        return {p.name: p.default for p in self.props}


SPI_DISPLAY_PINS = (
    PinSpec("sclk", "out", desc="SPI clock (SCK)"),
    PinSpec("mosi", "out", desc="SPI data in of the panel (SDA/DIN)"),
    PinSpec("miso", "in", required=False, desc="SPI data out (SDO), optional"),
    PinSpec("cs", "out", desc="chip select, active low"),
    PinSpec("dc", "out", desc="data/command (D/C, RS, A0)"),
    PinSpec("rst", "out", required=False, desc="reset, active low"),
    PinSpec("bl", "out", required=False, desc="backlight (LED)"),
)
I2C_PINS = (
    PinSpec("sda", "bus", desc="I2C data"),
    PinSpec("scl", "bus", desc="I2C clock"),
)
TFT_PROPS = (
    PropSpec("rotation", "choice", "auto", "how the module is mounted; auto follows the firmware's MADCTL", ("auto", "0", "90", "180", "270")),
    PropSpec("x_offset", "int", 0, "first visible RAM column"),
    PropSpec("y_offset", "int", 0, "first visible RAM row"),
    PropSpec("bgr", "bool", True, "the glass has BGR subpixel order"),
    PropSpec("ips", "bool", False, "IPS glass (shows inverted colours unless the firmware sends INVON)"),
)

PARTS: dict[str, PartSpec] = {}


def _add(spec: PartSpec) -> None:
    PARTS[spec.type] = spec


# ---- displays ---------------------------------------------------------------------------
_add(PartSpec("ili9341", "ILI9341 TFT 2.4\"/2.8\" 240x320", "Displays",
              "SPI colour TFT (Adafruit_ILI9341, TFT_eSPI, LovyanGFX).", SPI_DISPLAY_PINS,
              TFT_PROPS + (PropSpec("width", "int", 240), PropSpec("height", "int", 320)),
              size=(200, 160), display=True, arduino_libs=("Adafruit ILI9341", "Adafruit GFX Library")))
_add(PartSpec("st7789", "ST7789 TFT (240x240, 135x240, 170x320...)", "Displays",
              "SPI IPS colour TFT. Set width/height/offsets for the module's visible window.", SPI_DISPLAY_PINS,
              (PropSpec("rotation", "choice", "auto", "", ("auto", "0", "90", "180", "270")),
               PropSpec("width", "int", 240), PropSpec("height", "int", 240),
               PropSpec("x_offset", "int", 0), PropSpec("y_offset", "int", 0),
               PropSpec("bgr", "bool", False), PropSpec("ips", "bool", True)),
              size=(160, 160), display=True, arduino_libs=("Adafruit ST7735 and ST7789 Library", "Adafruit GFX Library")))
_add(PartSpec("st7735", "ST7735 TFT 1.8\" 128x160", "Displays",
              "SPI colour TFT.", SPI_DISPLAY_PINS,
              (PropSpec("rotation", "choice", "auto", "", ("auto", "0", "90", "180", "270")),
               PropSpec("width", "int", 128), PropSpec("height", "int", 160),
               PropSpec("x_offset", "int", 0), PropSpec("y_offset", "int", 0),
               PropSpec("bgr", "bool", False), PropSpec("ips", "bool", False)),
              size=(130, 150), display=True, arduino_libs=("Adafruit ST7735 and ST7789 Library", "Adafruit GFX Library")))
_add(PartSpec("ssd1306", "SSD1306 OLED 128x64 / 128x32", "Displays",
              "Monochrome OLED on I2C (address 0x3C/0x3D). For SPI wiring give sclk/mosi/cs/dc instead of sda/scl.",
              (PinSpec("sda", "bus", required=False), PinSpec("scl", "bus", required=False),
               PinSpec("sclk", "out", required=False), PinSpec("mosi", "out", required=False),
               PinSpec("cs", "out", required=False), PinSpec("dc", "out", required=False), PinSpec("rst", "out", required=False)),
              (PropSpec("addr", "int", 0x3C, "I2C address"), PropSpec("width", "int", 128), PropSpec("height", "int", 64, choices=(64, 32)),
               PropSpec("color", "color", "#ffffff", "pixel colour (white, blue, yellow modules)")),
              size=(150, 90), display=True, arduino_libs=("Adafruit SSD1306", "Adafruit GFX Library")))
_add(PartSpec("sh1106", "SH1106 OLED 1.3\" 128x64", "Displays",
              "Monochrome OLED on I2C, 132-column RAM.",
              (PinSpec("sda", "bus", required=False), PinSpec("scl", "bus", required=False),
               PinSpec("sclk", "out", required=False), PinSpec("mosi", "out", required=False),
               PinSpec("cs", "out", required=False), PinSpec("dc", "out", required=False), PinSpec("rst", "out", required=False)),
              (PropSpec("addr", "int", 0x3C), PropSpec("width", "int", 128), PropSpec("height", "int", 64), PropSpec("color", "color", "#ffffff")),
              size=(150, 90), display=True, arduino_libs=("U8g2",)))
_add(PartSpec("lcd1602", "LCD 16x2 (I2C backpack)", "Displays",
              "HD44780 character LCD behind a PCF8574 I2C backpack (LiquidCrystal_I2C).", I2C_PINS,
              (PropSpec("addr", "int", 0x27, "I2C address (0x27 or 0x3F)"),),
              size=(200, 70), arduino_libs=("LiquidCrystal I2C",)))
_add(PartSpec("lcd2004", "LCD 20x4 (I2C backpack)", "Displays",
              "HD44780 character LCD 20x4 behind a PCF8574 I2C backpack.", I2C_PINS,
              (PropSpec("addr", "int", 0x27),), size=(240, 110), arduino_libs=("LiquidCrystal I2C",)))

# ---- basic I/O ---------------------------------------------------------------------------
_add(PartSpec("led", "LED", "Basic I/O", "LED with series resistor to GND (active high) or to 3V3 (active low).",
              (PinSpec("a", "out", desc="anode side (GPIO)"),),
              (PropSpec("color", "color", "#ff2020"), PropSpec("active", "choice", "high", "", ("high", "low"))), size=(40, 50)))
_add(PartSpec("rgb_led", "RGB LED", "Basic I/O", "Common-cathode or common-anode RGB LED, one GPIO per colour (PWM gives mixing).",
              (PinSpec("r", "out"), PinSpec("g", "out"), PinSpec("b", "out")),
              (PropSpec("common", "choice", "cathode", "", ("cathode", "anode")),), size=(50, 50)))
_add(PartSpec("button", "Push button", "Basic I/O", "Momentary button. Active low: wired to GND, use INPUT_PULLUP.",
              (PinSpec("io", "in"),), (PropSpec("active", "choice", "low", "", ("low", "high")), PropSpec("key", "str", "", "keyboard shortcut while the simulation has focus")),
              size=(50, 50), interactive="button"))
_add(PartSpec("switch", "Slide switch", "Basic I/O", "Latching switch: toggles between the active and idle level.",
              (PinSpec("io", "in"),), (PropSpec("active", "choice", "low", "", ("low", "high")),), size=(50, 40), interactive="switch"))
_add(PartSpec("potentiometer", "Potentiometer", "Basic I/O", "Analog voltage 0..3.3 V on an ADC pin.",
              (PinSpec("sig", "analog", desc="wiper to an ADC-capable GPIO"),),
              (PropSpec("value", "float", 1.65, "initial voltage"),), size=(60, 60), interactive="analog"))
_add(PartSpec("ldr", "Light sensor (LDR divider)", "Basic I/O", "Analog voltage that follows the light level slider.",
              (PinSpec("sig", "analog"),), (PropSpec("value", "float", 1.0),), size=(50, 50), interactive="analog"))
_add(PartSpec("ws2812", "WS2812 / NeoPixel strip or matrix", "Basic I/O", "Addressable RGB LEDs on one data pin (RMT).",
              (PinSpec("din", "out"),),
              (PropSpec("count", "int", 8, "LEDs in a strip"), PropSpec("width", "int", 0, "matrix columns (0 = strip)"),
               PropSpec("height", "int", 0, "matrix rows"), PropSpec("serpentine", "bool", False, "matrix rows alternate direction")),
              size=(180, 30), arduino_libs=("Adafruit NeoPixel",)))
_add(PartSpec("servo", "Servo (SG90)", "Basic I/O", "Angle from the 50 Hz pulse width (500..2500 us = 0..180 deg).",
              (PinSpec("pwm", "out"),), (), size=(70, 50)))
_add(PartSpec("buzzer", "Buzzer", "Basic I/O", "Passive buzzer: tone from the PWM frequency (tone(), ledcWriteTone()).",
              (PinSpec("io", "out"),), (), size=(50, 50)))
_add(PartSpec("relay", "Relay module", "Basic I/O", "Relay coil driven by a GPIO.", (PinSpec("in", "out"),), (), size=(60, 50)))
_add(PartSpec("logic_probe", "Logic probe", "Basic I/O", "Shows a pin's level; adds a named channel to the analyzer.",
              (PinSpec("io", "out"),), (), size=(40, 30)))


@dataclass(frozen=True)
class BoardSpec:
    id: str
    label: str
    chip: str                          # engine --chip value: s3, esp32, c3, c6, p4
    fqbn: str                          # Arduino board id
    flash_mb: int
    psram_mb: int
    gpios: tuple[int, ...]             # usable GPIOs on the header
    adc: tuple[int, ...]
    reserved: dict = field(default_factory=dict)   # gpio -> warning
    header: tuple[tuple[str, ...], tuple[str, ...]] = ((), ())   # left / right header labels
    status: str = "stable"             # engine maturity for this chip
    i2c_default: tuple[int, int] = (8, 9)
    spi_default: dict = field(default_factory=dict)


BOARDS: dict[str, BoardSpec] = {}

BOARDS["esp32s3-devkitc-1"] = BoardSpec(
    "esp32s3-devkitc-1", "ESP32-S3-DevKitC-1 (N8)", "s3", "esp32:esp32:esp32s3", 8, 0,
    gpios=tuple(list(range(0, 22)) + list(range(35, 49))),
    adc=tuple(range(1, 21)),
    reserved={0: "strapping pin (BOOT button)", 3: "strapping pin (JTAG source)", 45: "strapping pin (VDD_SPI voltage)",
              46: "strapping pin (boot mode / ROM log)", 19: "native USB D-", 20: "native USB D+",
              43: "UART0 TX (serial console)", 44: "UART0 RX (serial console)",
              35: "used by octal PSRAM on N8R8/N16R8 modules", 36: "used by octal PSRAM on N8R8/N16R8 modules",
              37: "used by octal PSRAM on N8R8/N16R8 modules", 48: "on-board RGB LED (WS2812) on most revisions"},
    header=(("3V3", "3V3", "RST", "4", "5", "6", "7", "15", "16", "17", "18", "8", "3", "46", "9", "10", "11", "12", "13", "14", "5V", "GND"),
            ("GND", "43", "44", "1", "2", "42", "41", "40", "39", "38", "37", "36", "35", "0", "45", "48", "47", "21", "20", "19", "GND", "GND")),
    i2c_default=(8, 9), spi_default={"sclk": 12, "mosi": 11, "miso": 13, "cs": 10})
BOARDS["esp32s3-devkitc-1-n16r8"] = BoardSpec(
    "esp32s3-devkitc-1-n16r8", "ESP32-S3-DevKitC-1 (N16R8, octal PSRAM)", "s3", "esp32:esp32:esp32s3:PSRAM=opi,FlashSize=16M", 16, 8,
    gpios=tuple(list(range(0, 22)) + list(range(38, 49))), adc=tuple(range(1, 21)),
    reserved={0: "strapping pin (BOOT button)", 3: "strapping pin", 45: "strapping pin", 46: "strapping pin",
              19: "native USB D-", 20: "native USB D+", 43: "UART0 TX", 44: "UART0 RX", 48: "on-board RGB LED"},
    header=BOARDS["esp32s3-devkitc-1"].header, i2c_default=(8, 9), spi_default={"sclk": 12, "mosi": 11, "miso": 13, "cs": 10})
# groundwork for the other chips: the engine runs them, but they are less mature
BOARDS["esp32-devkitc"] = BoardSpec(
    "esp32-devkitc", "ESP32-DevKitC (classic ESP32) [early]", "esp32", "esp32:esp32:esp32", 4, 0,
    gpios=(0, 1, 2, 3, 4, 5, 12, 13, 14, 15, 16, 17, 18, 19, 21, 22, 23, 25, 26, 27, 32, 33, 34, 35, 36, 39),
    adc=(32, 33, 34, 35, 36, 39), reserved={0: "strapping pin", 2: "strapping pin", 12: "strapping pin (flash voltage)", 15: "strapping pin",
                                           1: "UART0 TX", 3: "UART0 RX", 34: "input only", 35: "input only", 36: "input only", 39: "input only"},
    status="early", i2c_default=(21, 22), spi_default={"sclk": 18, "mosi": 23, "miso": 19, "cs": 5})
BOARDS["esp32c3-devkitm-1"] = BoardSpec(
    "esp32c3-devkitm-1", "ESP32-C3-DevKitM-1 [draft, no custom parts yet]", "c3", "esp32:esp32:esp32c3", 4, 0,
    gpios=(0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 18, 19, 20, 21), adc=(0, 1, 2, 3, 4),
    reserved={2: "strapping pin", 8: "strapping pin (on-board LED)", 9: "strapping pin (BOOT)", 18: "USB D-", 19: "USB D+", 20: "UART0 RX", 21: "UART0 TX"},
    status="draft", i2c_default=(8, 9), spi_default={"sclk": 4, "mosi": 6, "miso": 5, "cs": 7})


def part_spec(type_: str) -> PartSpec:
    try:
        return PARTS[type_]
    except KeyError:
        raise ValueError(f"unknown part type '{type_}'. Known: {', '.join(sorted(PARTS))}") from None


def board_spec(board_id: str) -> BoardSpec:
    try:
        return BOARDS[board_id]
    except KeyError:
        raise ValueError(f"unknown board '{board_id}'. Known: {', '.join(sorted(BOARDS))}") from None


def describe_catalog() -> dict:
    """Machine-readable catalog (for the MCP `list_parts` tool and the docs)."""
    return {
        "parts": {t: {"label": s.label, "category": s.category, "description": s.desc,
                      "pins": [{"name": p.name, "role": p.role, "required": p.required, "description": p.desc} for p in s.pins],
                      "props": [{"name": p.name, "kind": p.kind, "default": p.default, "description": p.desc, "choices": list(p.choices)} for p in s.props],
                      "display": s.display, "interactive": s.interactive, "arduino_libs": list(s.arduino_libs)}
                  for t, s in PARTS.items()},
        "boards": {b.id: {"label": b.label, "chip": b.chip, "fqbn": b.fqbn, "flash_mb": b.flash_mb, "psram_mb": b.psram_mb,
                          "gpios": list(b.gpios), "adc_gpios": list(b.adc), "reserved": {str(k): v for k, v in b.reserved.items()},
                          "status": b.status, "i2c_default": list(b.i2c_default), "spi_default": b.spi_default}
                   for b in BOARDS.values()},
    }
