"""The part and board catalog: what can be placed in a circuit, which pins it has, which
properties it takes, and the dev boards (chip + header pinout) a project is built on.

This is the single source of truth shared by the builder UI, the MCP tools, validation and
the export to the engine's circuit JSON. A part in a project is a dict:

    {"id": "led1", "type": "led", "pins": {"a": 5}, "color": "#ff0000", "x": 40, "y": 60}

`pins` maps the part's pin names to GPIO numbers; every other key except `x`/`y` is a
property passed through to the engine unchanged.
"""
from __future__ import annotations

import math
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
class ControlSpec:
    """A physical quantity the user or an agent sets while the simulation runs."""
    name: str
    label: str
    min: float
    max: float
    default: float
    unit: str = ""
    step: float = 0.1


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
    controls: tuple[ControlSpec, ...] = ()  # live sensor inputs (also initial-value properties)
    touch: bool = False                    # a touch controller overlaying a display

    def prop_defaults(self) -> dict:
        d = {p.name: p.default for p in self.props}
        d.update({c.name: c.default for c in self.controls})
        return d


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
_add(PartSpec("ili9488", "ILI9488 TFT 3.5\" 320x480", "Displays",
              "SPI colour TFT of the usual 3.5\" modules. Over SPI it takes 18-bit pixels (3 bytes each): GFX Library for "
              "Arduino (Arduino_ILI9488_18bit), TFT_eSPI (ILI9488_DRIVER), LovyanGFX.", SPI_DISPLAY_PINS,
              TFT_PROPS + (PropSpec("width", "int", 320), PropSpec("height", "int", 480)),
              size=(220, 300), display=True, arduino_libs=("GFX Library for Arduino",)))
_add(PartSpec("st7796", "ST7796 TFT 3.5\"/4\" 320x480", "Displays",
              "SPI colour TFT of many 3.5\" and 4\" modules (16-bit pixels): GFX Library for Arduino (Arduino_ST7796), "
              "TFT_eSPI (ST7796_DRIVER), LovyanGFX.", SPI_DISPLAY_PINS,
              TFT_PROPS + (PropSpec("width", "int", 320), PropSpec("height", "int", 480)),
              size=(220, 300), display=True, arduino_libs=("GFX Library for Arduino",)))
_add(PartSpec("st7789", "ST7789 TFT (240x240, 135x240, 170x320...)", "Displays",
              "SPI IPS colour TFT. Set width/height/offsets for the module's visible window.", SPI_DISPLAY_PINS,
              (PropSpec("rotation", "choice", "auto", "", ("auto", "0", "90", "180", "270")),
               PropSpec("width", "int", 240), PropSpec("height", "int", 240),
               PropSpec("x_offset", "int", 0), PropSpec("y_offset", "int", 0),
               PropSpec("bgr", "bool", False), PropSpec("ips", "bool", True)),
              size=(160, 160), display=True, arduino_libs=("Adafruit ST7735 and ST7789 Library", "Adafruit GFX Library")))
_add(PartSpec("st7789_par8", "ST7789 TFT on an 8-bit parallel bus (T-Display S3)", "Displays",
              "ST7789 on an 8080 parallel bus driven from GPIOs (TFT_eSPI's and Arduino_GFX's parallel drivers): a byte "
              "is latched from D0..D7 on WR's rising edge while CS is low. (esp_lcd's LCD_CAM i80 mode is not modelled.)",
              tuple(PinSpec(f"d{i}", "out", desc=f"data bit {i}") for i in range(8)) + (
                  PinSpec("wr", "out", desc="write strobe: data latched on its rising edge"),
                  PinSpec("dc", "out", desc="data/command"),
                  PinSpec("cs", "out", required=False, desc="chip select, active low"),
                  PinSpec("rd", "out", required=False, desc="read strobe (held high)"),
                  PinSpec("rst", "out", required=False, desc="reset, active low"),
                  PinSpec("bl", "out", required=False, desc="backlight")),
              (PropSpec("rotation", "choice", "auto", "", ("auto", "0", "90", "180", "270")),
               PropSpec("width", "int", 170), PropSpec("height", "int", 320),
               PropSpec("x_offset", "int", 35), PropSpec("y_offset", "int", 0),
               PropSpec("bgr", "bool", False), PropSpec("ips", "bool", True)),
              size=(130, 200), display=True))
_add(PartSpec("gc9a01", "GC9A01 round TFT 1.28\" 240x240", "Displays",
              "A round 240x240 SPI display (Adafruit GC9A01A); the corners outside the circle are not on the glass.",
              SPI_DISPLAY_PINS, (PropSpec("rotation", "choice", "auto", "", ("auto", "0", "90", "180", "270")),
                                 PropSpec("bgr", "bool", True), PropSpec("ips", "bool", True)), size=(260, 260), display=True,
              arduino_libs=("Adafruit GC9A01A", "Adafruit GFX Library")))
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
_add(PartSpec("led_matrix", "LED matrix (single LEDs, multiplexed)", "Basic I/O",
              "A grid of single LEDs driven straight from GPIOs and multiplexed by the firmware (a clock's 8x5, a homemade "
              "display): LED (r, c) lights while row r and column c are at their active levels. Wire as many rows (r1..r8) and "
              "columns (c1..c16) as the grid has. Each LED's brightness is the time it is lit, and with `resistors` set to "
              "rows or cols the LEDs on one resistor share its current, as in the real circuit (a scan that lights a whole "
              "row on a row resistor makes busy rows dimmer).",
              (PinSpec("r1", "out", desc="row 1"),) + tuple(PinSpec(f"r{i}", "out", required=False, desc=f"row {i}") for i in range(2, 9))
              + (PinSpec("c1", "out", desc="column 1"),) + tuple(PinSpec(f"c{i}", "out", required=False, desc=f"column {i}") for i in range(2, 17)),
              (PropSpec("row_active", "choice", "high", "the level that lights a row", ("high", "low")),
               PropSpec("col_active", "choice", "low", "the level that lights a column", ("low", "high")),
               PropSpec("resistors", "choice", "each", "which LEDs share a resistor: each its own, a row's, a column's", ("each", "rows", "cols")),
               PropSpec("color", "color", "#ff2020")), size=(200, 150)))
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
_add(PartSpec("voltage_divider", "Voltage divider", "Basic I/O", "Two resistors from Vin to ground. The ADC sees Vin x R2 / (R1 + R2).",
              (PinSpec("sig", "analog", desc="junction of R1 and R2 to an ADC-capable GPIO"),),
              (PropSpec("vin", "float", 5.0, "supply voltage (V)"),
               PropSpec("r1", "float", 10000.0, "Vin to sig (ohms)"),
               PropSpec("r2", "float", 10000.0, "sig to ground (ohms)"))))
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


_add(PartSpec("max7219", "MAX7219 8x8 LED matrix / 7-segment", "Displays",
              "LED driver chain (MD_MAX72XX, or your own shiftOut code), bit-banged or hardware SPI. `chain` modules; `shape` matrix or digits.",
              (PinSpec("din", "out"), PinSpec("clk", "out"), PinSpec("cs", "out", desc="LOAD")),
              (PropSpec("chain", "int", 1, "modules in the chain"), PropSpec("shape", "choice", "matrix", "", ("matrix", "digits")),
               PropSpec("color", "color", "#ff2a2a")), size=(120, 120), arduino_libs=("MD_MAX72XX",)))
_add(PartSpec("tm1637", "TM1637 4-digit 7-segment", "Displays", "Two-wire LED display (TM1637Display / TM1637 library).",
              (PinSpec("clk", "out"), PinSpec("dio", "bus", desc="data (open drain)")),
              (PropSpec("digits", "int", 4, choices=(4, 6)), PropSpec("color", "color", "#ff2a2a")), size=(170, 60),
              arduino_libs=("TM1637",)))
_add(PartSpec("rotary_encoder", "Rotary encoder (KY-040)", "Basic I/O",
              "Quadrature encoder with push switch. Turn it with the mouse wheel or the arrows on the canvas; click to press.",
              (PinSpec("clk", "in", desc="A"), PinSpec("dt", "in", desc="B"), PinSpec("sw", "in", required=False)), (),
              size=(80, 70), interactive="encoder"))
_add(PartSpec("a4988", "Stepper motor on A4988 / DRV8825", "Motors", "STEP/DIR driver; the shaft angle follows the steps.",
              (PinSpec("step", "out"), PinSpec("dir", "out"), PinSpec("en", "out", required=False, desc="active low")),
              (PropSpec("steps_per_rev", "int", 200), PropSpec("microsteps", "int", 1, choices=(1, 2, 4, 8, 16, 32))),
              size=(90, 80), arduino_libs=("AccelStepper",)))
_add(PartSpec("uln2003", "28BYJ-48 stepper on ULN2003", "Motors", "Four-coil unipolar stepper, 4096 half-steps per turn.",
              (PinSpec("in1", "out"), PinSpec("in2", "out"), PinSpec("in3", "out"), PinSpec("in4", "out")), (),
              size=(90, 80), arduino_libs=("AccelStepper",)))

_add(PartSpec("keypad", "Keypad (button matrix, 4x4)", "Basic I/O",
              "Matrix keypad: a pressed key connects its row and column (Keypad library, or your own scan). Click keys on "
              "the canvas, or press_key / type_keys over MCP. `keys` lists the labels row by row.",
              tuple(PinSpec(f"r{i}", "bus", desc=f"row {i}") for i in range(1, 5)) + tuple(PinSpec(f"c{i}", "bus", desc=f"column {i}") for i in range(1, 5)),
              (PropSpec("keys", "str", "123A456B789C*0#D", "labels row by row: one character per key, or words separated by spaces"),
               PropSpec("ctrl", "str", "", "a keypad controller part (tca8418) to wire to instead of GPIOs"),
               PropSpec("row0", "int", 0, "first controller row this keypad uses"),
               PropSpec("col0", "int", 0, "first controller column this keypad uses")),
              size=(130, 130), interactive="keypad", arduino_libs=("Keypad",)))
_add(PartSpec("tca8418", "TCA8418 I2C keypad controller", "Basic I/O",
              "Scans up to 8x10 keys and queues press/release events (Adafruit_TCA8418). Keypads connect to it with their "
              "`ctrl`, `row0`, `col0` properties: two or three GPIOs for a whole keyboard.",
              I2C_PINS + (PinSpec("int", "in", required=False, desc="INT, low while an event waits"),),
              (PropSpec("addr", "int", 0x34),), size=(90, 60), arduino_libs=("Adafruit TCA8418",)))
_add(PartSpec("sd_card", "microSD card (SPI)", "Storage",
              "SD card in SPI mode (SD library) backed by a FAT image file in the project, created on first run. Files persist "
              "between runs; the image can be mounted on the host.",
              (PinSpec("sclk", "out"), PinSpec("mosi", "out"), PinSpec("miso", "in"), PinSpec("cs", "out")),
              (PropSpec("image", "str", "sd/sd.img", "image file, relative to the project"),
               PropSpec("size_mb", "int", 64, "size when the image is created"),
               PropSpec("seed", "str", "", "folder copied into the card when the image is created")),
              size=(90, 60), arduino_libs=("SD",)))

# ---- power --------------------------------------------------------------------------------
_add(PartSpec("battery", "LiPo battery + charger + fuel gauge", "Power",
              "A 1-cell LiPo with a TP4056-style charger and a MAX17048 fuel gauge (I2C 0x36, Adafruit_MAX1704X / "
              "SparkFun MAX1704x). Wire any of: SDA/SCL for the gauge (voltage, %, charge rate), CHRG and STDBY (open drain, "
              "low = charging / charged; use INPUT_PULLUP), ADC (the cell through a divider, `divider` x V). The charge "
              "drains with `load_ma`, or charges with `charge_ma` while USB is in (click the battery while running). "
              "`speed` runs battery time faster: 60 = an hour of battery per simulated minute.",
              (PinSpec("sda", "bus", required=False, desc="fuel gauge I2C data"),
               PinSpec("scl", "bus", required=False, desc="fuel gauge I2C clock"),
               PinSpec("chrg", "in", required=False, desc="charger CHRG: low while charging (open drain)"),
               PinSpec("stdby", "in", required=False, desc="charger STDBY: low when charged (open drain)"),
               PinSpec("adc", "analog", required=False, desc="battery voltage through a divider (ADC pin)")),
              (PropSpec("capacity_mah", "int", 2000, "capacity, mAh"),
               PropSpec("divider", "float", 0.5, "ADC divider ratio: the ADC pin gets divider x the cell voltage"),
               PropSpec("gauge", "bool", True, "fit the MAX17048 fuel gauge"),
               PropSpec("addr", "int", 0x36, "fuel gauge I2C address")),
              size=(150, 80), arduino_libs=("Adafruit MAX1704X",),
              controls=(ControlSpec("soc", "Charge", 0, 100, 80.0, "%", 1),
                        ControlSpec("usb", "USB power", 0, 1, 0.0, "", 1),
                        ControlSpec("load_ma", "Load", 0, 2000, 120.0, "mA", 5),
                        ControlSpec("charge_ma", "Charge current", 0, 2000, 500.0, "mA", 10),
                        ControlSpec("speed", "Time speed", 0, 3600, 60.0, "x", 1))))

_add(PartSpec("lipo", "LiPo cell (1S)", "Power",
              "A single LiPo cell: capacity, charge and the load the circuit draws from it. A `tp4056` charger and a "
              "`max17048` fuel gauge connect to it (their `cell` property); the optional ADC pin sees the cell through "
              "a divider. `speed` runs battery time faster (60 = an hour per simulated minute).",
              (PinSpec("adc", "analog", required=False, desc="the cell voltage through a divider (ADC pin)"),),
              (PropSpec("capacity_mah", "int", 2000, "capacity, mAh"),
               PropSpec("divider", "float", 0.5, "ADC divider ratio: the ADC pin gets divider x the cell voltage")),
              size=(150, 80),
              controls=(ControlSpec("soc", "Charge", 0, 100, 80.0, "%", 1),
                        ControlSpec("load_ma", "Load", 0, 2000, 120.0, "mA", 5),
                        ControlSpec("speed", "Time speed", 0, 3600, 60.0, "x", 1))))
_add(PartSpec("tp4056", "TP4056 LiPo charger", "Power",
              "USB charger for a `lipo` cell (its `cell` property): constant current, then constant voltage to 4.2 V. "
              "CHRG and STDBY are open drain (use INPUT_PULLUP): CHRG low while charging, STDBY low when charged; the "
              "module's red and blue LEDs show the same. Click it while running to plug USB in or out.",
              (PinSpec("chrg", "in", required=False, desc="CHRG: low while charging (open drain)"),
               PinSpec("stdby", "in", required=False, desc="STDBY: low when charged (open drain)")),
              (), size=(110, 70),
              controls=(ControlSpec("usb", "USB power", 0, 1, 0.0, "", 1),
                        ControlSpec("charge_ma", "Charge current", 0, 1000, 500.0, "mA", 10))))
_add(PartSpec("max17048", "MAX17048 LiPo fuel gauge", "Power",
              "Measures a `lipo` cell (its `cell` property): voltage, state of charge and charge rate over I2C at 0x36 "
              "(Adafruit_MAX1704X, SparkFun MAX1704x).",
              (PinSpec("sda", "bus", desc="I2C data"), PinSpec("scl", "bus", desc="I2C clock")),
              (PropSpec("addr", "int", 0x36, "I2C address"),), size=(110, 60), arduino_libs=("Adafruit MAX1704X",)))

# ---- sensors ------------------------------------------------------------------------------
TEMP = ControlSpec("temperature", "Temperature", -40, 85, 22.0, "C", 0.1)
_add(PartSpec("bme280", "BME280 temperature / humidity / pressure", "Sensors",
              "Bosch environmental sensor on I2C (0x76 or 0x77). Adafruit_BME280, SparkFun, Bosch API.", I2C_PINS,
              (PropSpec("addr", "int", 0x76, "I2C address"),), size=(90, 60), arduino_libs=("Adafruit BME280 Library",),
              controls=(TEMP, ControlSpec("humidity", "Humidity", 0, 100, 45.0, "%RH", 0.5),
                        ControlSpec("pressure", "Pressure", 300, 1100, 1013.25, "hPa", 0.5))))
_add(PartSpec("bmp280", "BMP280 temperature / pressure", "Sensors", "Bosch pressure sensor on I2C (0x76 or 0x77).", I2C_PINS,
              (PropSpec("addr", "int", 0x76),), size=(90, 60), arduino_libs=("Adafruit BMP280 Library",),
              controls=(TEMP, ControlSpec("pressure", "Pressure", 300, 1100, 1013.25, "hPa", 0.5))))
_add(PartSpec("mpu6050", "MPU6050 accelerometer / gyro", "Sensors", "6-axis IMU on I2C (0x68). Values in g and degrees/s.",
              I2C_PINS, (PropSpec("addr", "int", 0x68),), size=(90, 60), arduino_libs=("Adafruit MPU6050",),
              controls=(ControlSpec("ax", "Accel X", -4, 4, 0.0, "g", 0.01), ControlSpec("ay", "Accel Y", -4, 4, 0.0, "g", 0.01),
                        ControlSpec("az", "Accel Z", -4, 4, 1.0, "g", 0.01), ControlSpec("gx", "Gyro X", -500, 500, 0.0, "dps", 1),
                        ControlSpec("gy", "Gyro Y", -500, 500, 0.0, "dps", 1), ControlSpec("gz", "Gyro Z", -500, 500, 0.0, "dps", 1),
                        ControlSpec("temperature", "Die temp", -40, 85, 25.0, "C", 0.1))))
_add(PartSpec("dht22", "DHT22 / AM2302 temperature / humidity", "Sensors", "Single-wire sensor (data pin with pull-up).",
              (PinSpec("data", "bus", desc="data line (pulled up)"),), (), size=(70, 60), arduino_libs=("DHT sensor library", "Adafruit Unified Sensor"),
              controls=(ControlSpec("temperature", "Temperature", -40, 80, 22.0, "C", 0.1), ControlSpec("humidity", "Humidity", 0, 100, 45.0, "%RH", 0.5))))
_add(PartSpec("dht11", "DHT11 temperature / humidity", "Sensors", "Single-wire sensor, whole degrees and percent.",
              (PinSpec("data", "bus"),), (), size=(70, 60), arduino_libs=("DHT sensor library", "Adafruit Unified Sensor"),
              controls=(ControlSpec("temperature", "Temperature", 0, 50, 22.0, "C", 1), ControlSpec("humidity", "Humidity", 20, 90, 45.0, "%RH", 1))))
_add(PartSpec("ds18b20", "DS18B20 1-Wire thermometer", "Sensors", "Dallas 1-Wire temperature sensor (OneWire + DallasTemperature).",
              (PinSpec("data", "bus", desc="1-Wire bus (pulled up)"),), (), size=(70, 60), arduino_libs=("OneWire", "DallasTemperature"),
              controls=(ControlSpec("temperature", "Temperature", -55, 125, 22.0, "C", 0.0625),)))
_add(PartSpec("hcsr04", "HC-SR04 ultrasonic distance", "Sensors", "TRIG pulse in, ECHO pulse out (pulseIn); 2..400 cm.",
              (PinSpec("trig", "out"), PinSpec("echo", "in")), (), size=(100, 60),
              controls=(ControlSpec("distance", "Distance", 2, 450, 100.0, "cm", 1),)))

# ---- more I2C chips ----------------------------------------------------------------------
_add(PartSpec("bh1750", "BH1750 light sensor (I2C)", "Sensors", "Ambient light in lux on I2C 0x23 (BH1750 library).",
              I2C_PINS, (PropSpec("addr", "int", 0x23),), size=(90, 50), arduino_libs=("BH1750",),
              controls=(ControlSpec("lux", "Light", 0, 65000, 300.0, "lx", 1),)))
_add(PartSpec("sht31", "SHT31 temperature/humidity (I2C)", "Sensors", "Sensirion SHT3x on I2C 0x44, with CRC (Adafruit SHT31).",
              I2C_PINS, (PropSpec("addr", "int", 0x44),), size=(90, 60), arduino_libs=("Adafruit SHT31 Library",),
              controls=(ControlSpec("temperature", "Temperature", -40, 125, 22.0, "C", 0.1), ControlSpec("humidity", "Humidity", 0, 100, 45.0, "%RH", 0.5))))
_add(PartSpec("max30102", "MAX30102 pulse oximeter (I2C)", "Sensors",
              "Heart rate and SpO2 sensor on I2C 0x57 (SparkFun MAX3010x library): a finger gives a pulse at the set rate.",
              I2C_PINS, (), size=(70, 60), arduino_libs=("SparkFun MAX3010x Pulse and Proximity Sensor Library",),
              controls=(ControlSpec("finger", "Finger on it", 0, 1, 1, "", 1), ControlSpec("bpm", "Heart rate", 30, 220, 72.0, "bpm", 1),
                        ControlSpec("spo2", "SpO2", 70, 100, 97.0, "%", 0.5), ControlSpec("temperature", "Temperature", -10, 60, 31.0, "C", 0.1))))
_add(PartSpec("scd40", "SCD40 CO2 sensor (I2C)", "Sensors", "Sensirion SCD40/SCD41 on I2C 0x62: CO2, temperature, humidity with CRC (Sensirion I2C SCD4x).",
              I2C_PINS, (PropSpec("addr", "int", 0x62),), size=(90, 60), arduino_libs=("Sensirion I2C SCD4x",),
              controls=(ControlSpec("co2", "CO2", 400, 5000, 600.0, "ppm", 10), ControlSpec("temperature", "Temperature", -10, 60, 22.0, "C", 0.1),
                        ControlSpec("humidity", "Humidity", 0, 100, 45.0, "%RH", 0.5))))
_add(PartSpec("aht20", "AHT20 temperature/humidity (I2C)", "Sensors", "ASAIR AHT20 on I2C 0x38 (Adafruit AHTX0).",
              I2C_PINS, (PropSpec("addr", "int", 0x38),), size=(90, 60), arduino_libs=("Adafruit AHTX0",),
              controls=(ControlSpec("temperature", "Temperature", -40, 85, 22.0, "C", 0.1), ControlSpec("humidity", "Humidity", 0, 100, 45.0, "%RH", 0.5))))
_add(PartSpec("ds3231", "DS3231 real-time clock (I2C)", "Sensors",
              "Battery-backed RTC on I2C 0x68 (RTClib). It runs on emulated time from the PC's clock (or `utc`); "
              "the firmware can set it. Its temperature is a control.",
              I2C_PINS, (PropSpec("addr", "int", 0x68), PropSpec("utc", "int", 0, "start time as Unix seconds; 0 = the PC's clock")),
              size=(90, 60), arduino_libs=("RTClib",),
              controls=(ControlSpec("temperature", "Temperature", -40, 85, 24.0, "C", 0.25),)))
_add(PartSpec("ina219", "INA219 current/power monitor (I2C)", "Power",
              "High-side current, bus voltage and power on I2C 0x40 with a 0.1 ohm shunt (Adafruit INA219).",
              I2C_PINS, (PropSpec("addr", "int", 0x40), PropSpec("shunt_ohm", "float", 0.1, "shunt resistor")), size=(90, 60),
              arduino_libs=("Adafruit INA219",),
              controls=(ControlSpec("volts", "Bus voltage", 0, 26, 5.0, "V", 0.01), ControlSpec("current_ma", "Current", -3200, 3200, 120.0, "mA", 1))))
_add(PartSpec("ads1115", "ADS1115 16-bit ADC (I2C)", "Sensors",
              "Four analog inputs (single-ended or differential), programmable gain, on I2C 0x48 (Adafruit ADS1X15).",
              I2C_PINS, (PropSpec("addr", "int", 0x48),), size=(100, 70), arduino_libs=("Adafruit ADS1X15",),
              controls=tuple(ControlSpec(f"a{i}", f"A{i}", 0, 5.0, 0.0, "V", 0.001) for i in range(4))))
_add(PartSpec("at24c32", "AT24C32 EEPROM 4 KB (I2C)", "Storage", "4 KB EEPROM on I2C 0x50: 2-byte addresses, 32-byte pages (Wire, RTClib boards).",
              I2C_PINS, (PropSpec("addr", "int", 0x50), PropSpec("size", "int", 4096, "bytes")), size=(90, 50)))
_add(PartSpec("mcp4725", "MCP4725 12-bit DAC (I2C)", "Basic I/O", "A 12-bit analog output on I2C 0x60 (Adafruit MCP4725); its voltage shows on the part.",
              I2C_PINS, (PropSpec("addr", "int", 0x60), PropSpec("vref", "float", 3.3, "supply = full scale, V")), size=(90, 50),
              arduino_libs=("Adafruit MCP4725",)))
_add(PartSpec("pcf8574", "PCF8574 8-bit I/O expander (I2C)", "Basic I/O",
              "Eight quasi-bidirectional pins on I2C 0x20 (Adafruit PCF8574): outputs show on the part, p0..p7 are inputs.",
              I2C_PINS, (PropSpec("addr", "int", 0x20),), size=(110, 60), arduino_libs=("Adafruit PCF8574",),
              controls=tuple(ControlSpec(f"p{i}", f"P{i} input", 0, 1, 1, "", 1) for i in range(8))))

_add(PartSpec("tdeck_keyboard", "T-Deck keyboard (I2C 0x55)", "Input",
              "The LilyGO T-Deck's keyboard controller: each I2C read returns the next typed character (0 = none). Type on it "
              "with type_on_part over MCP.",
              I2C_PINS, (PropSpec("addr", "int", 0x55),), size=(110, 50)))

_add(PartSpec("cardkb", "M5Stack CardKB (I2C 0x5F)", "Input",
              "M5Stack's 50-key card keyboard: each I2C read returns the next key (0 = none): ASCII, 27 ESC, 8 BKSP, 13 ENTER, "
              "180-183 arrows, FN+key from 128. Typing in espSim goes to it when there's no key matrix.",
              I2C_PINS, (PropSpec("addr", "int", 0x5F),), size=(120, 76)))

CARDPUTER_KEYS = ("` 1 2 3 4 5 6 7 8 9 0 - = BKSP TAB q w e r t y u i o p [ ] \\ "
                  "FN SHIFT a s d f g h j k l ; ' ENTER CTRL OPT ALT z x c v b n m , . / SPACE")
_add(PartSpec("cardputer_keyboard", "M5Stack Cardputer keyboard (74HC138 matrix)", "Input",
              "The Cardputer's 56 keys: three address pins drive a 74HC138 that selects one of 8 lines, seven inputs (pulled up) "
              "read it, low for a pressed key. On the Cardputer: a0..a2 = GPIO 8, 9, 11; c0..c6 = 13, 15, 3, 4, 5, 6, 7 "
              "(M5Cardputer's Keyboard library). press_key with the keycap's name (q, ENTER, FN, SPACE...).",
              (PinSpec("a0", "out"), PinSpec("a1", "out"), PinSpec("a2", "out")) + tuple(PinSpec(f"c{i}", "in") for i in range(7)),
              (), size=(200, 70)))

# ---- simple sensors the host drives: a digital output, or an analog voltage ------------------
# type -> (label, pin, control name, control label, min, max, default, unit, how the value becomes the pin's level
#          ("high" = HIGH while the value is 1, "low" = LOW while it is 1) or volts ("v": value * k + b, clamped 0..3.3))
HOST_SENSORS = {
    "pir": ("PIR motion sensor (HC-SR501)", "out", "motion", "Motion", 0, 1, 0, "", "high", None),
    "reed_switch": ("Reed switch (magnet)", "out", "magnet", "Magnet near", 0, 1, 0, "", "low", None),
    "hall_sensor": ("Hall sensor, digital (A3144)", "out", "magnet", "Magnet near", 0, 1, 0, "", "low", None),
    "tilt_switch": ("Tilt switch (SW-520D)", "out", "tilted", "Tilted", 0, 1, 0, "", "low", None),
    "flame_sensor": ("Flame sensor, digital out", "out", "flame", "Flame", 0, 1, 0, "", "low", None),
    "soil_moisture": ("Soil moisture sensor (capacitive, analog)", "ao", "moisture", "Moisture", 0, 100, 40, "%", "v", (-0.017, 2.8)),
    "rain_sensor": ("Rain sensor (analog)", "ao", "wetness", "Wetness", 0, 100, 0, "%", "v", (-0.03, 3.3)),
    "mq2_gas": ("MQ-2 gas sensor (analog)", "ao", "ppm", "Gas", 200, 10000, 400, "ppm", "v", (0.00028, 0.2)),
    "sound_sensor": ("Sound sensor (analog level)", "ao", "level", "Loudness", 30, 120, 45, "dB", "v", (0.03, -0.8)),
    "uv_sensor": ("UV sensor GUVA-S12SD (analog)", "ao", "uv_index", "UV index", 0, 11, 3, "", "v", (0.1, 0.05)),
}
for ty, (label, pin, ctl, clabel, lo, hi, dflt, unit, mode, k) in HOST_SENSORS.items():
    desc = (f"Its {pin.upper()} pin goes {'HIGH' if mode == 'high' else 'LOW'} while {clabel.lower()} is 1 (set it live)."
            if mode != "v" else f"An analog voltage on an ADC pin that follows {clabel.lower()} ({unit or 'index'}).")
    _add(PartSpec(ty, label, "Sensors", desc, (PinSpec(pin, "in" if mode != "v" else "analog"),), (), size=(90, 50),
                  controls=(ControlSpec(ctl, clabel, lo, hi, dflt, unit, 1 if mode != "v" else max(0.1, (hi - lo) / 200)),)))
_add(PartSpec("joystick", "Analog joystick (KY-023)", "Input", "Two analog axes (0..3.3 V, 1.65 V in the middle) and a push "
              "button (LOW when pressed). Move it with the axis_x and axis_y controls (-1..1).",
              (PinSpec("vrx", "analog"), PinSpec("vry", "analog"), PinSpec("sw", "in", required=False)), (), size=(90, 70),
              controls=(ControlSpec("axis_x", "X", -1, 1, 0.0, "", 0.05), ControlSpec("axis_y", "Y", -1, 1, 0.0, "", 0.05),
                        ControlSpec("pressed", "Button", 0, 1, 0, "", 1))))

_add(PartSpec("ir_receiver", "IR receiver (VS1838B / TSOP, 38 kHz)", "Input",
              "The demodulated output of an IR remote receiver: HIGH when idle, LOW in the light pulses. Setting code "
              "sends one NEC frame (code = address * 256 + command), as a TV remote's button would (IRremote library).",
              (PinSpec("out", "in", desc="to any GPIO"),), (), size=(80, 50), arduino_libs=("IRremote",),
              controls=(ControlSpec("code", "NEC code", 0, 65535, 0, "", 1),)))
_add(PartSpec("hx711", "HX711 load cell amplifier", "Sensors",
              "A load cell's weight as the HX711's 24-bit reading (HX711 library): grams * scale + offset. DOUT is LOW "
              "when a reading is ready; the firmware clocks it out on SCK.",
              (PinSpec("dout", "in"), PinSpec("sck", "out")),
              (PropSpec("scale", "float", 420.0, "counts per gram"), PropSpec("offset", "float", 8000.0, "the reading with nothing on it")),
              size=(90, 60), arduino_libs=("HX711",),
              controls=(ControlSpec("grams", "Weight", -1000, 20000, 0.0, "g", 1),)))

_add(PartSpec("mcp23017", "MCP23017 16-bit I/O expander (I2C)", "Basic I/O",
              "Sixteen pins on I2C 0x20 (Adafruit MCP23017): outputs show on the part, p0..p15 are inputs.",
              I2C_PINS, (PropSpec("addr", "int", 0x20),), size=(120, 60), arduino_libs=("Adafruit MCP23017 Arduino Library",),
              controls=tuple(ControlSpec(f"p{i}", f"P{i} input", 0, 1, 1, "", 1) for i in range(16))))
_add(PartSpec("pca9685", "PCA9685 16-channel PWM / servo driver (I2C)", "Motors",
              "Sixteen PWM outputs on I2C 0x40 (Adafruit PWM Servo Driver): each channel's duty and, for servos, the angle.",
              I2C_PINS, (PropSpec("addr", "int", 0x40),), size=(130, 60), arduino_libs=("Adafruit PWM Servo Driver Library",)))
_add(PartSpec("74hc595", "74HC595 shift register (8 outputs, chainable)", "Basic I/O",
              "Shift in on SRCLK (shiftOut), latch with RCLK: the outputs show on the part; `chain` registers in a row.",
              (PinSpec("ser", "out", desc="serial data in (DS)"), PinSpec("srclk", "out", desc="shift clock (SH_CP)"),
               PinSpec("rclk", "out", desc="latch clock (ST_CP)")),
              (PropSpec("chain", "int", 1, "how many in a row"),), size=(120, 50)))
_add(PartSpec("dc_motor", "DC motor with a driver (L298N / TB6612 / DRV8833 channel)", "Motors",
              "IN1/IN2 set the direction (both high: brake), EN's PWM duty the speed; the part shows the signed speed and rpm.",
              (PinSpec("in1", "out"), PinSpec("in2", "out"), PinSpec("en", "out", required=False, desc="PWM speed (or tie high)")),
              (PropSpec("rpm", "float", 200.0, "rpm at full speed"),), size=(100, 60)))

# ---- serial modules ----------------------------------------------------------------------
_add(PartSpec("gps", "GPS module (NEO-6M, NMEA)", "Sensors",
              "u-blox NEO-6M style GPS on a UART: NMEA sentences (RMC, VTG, GGA, GSA, GSV) once a second at 9600 baud. "
              "Wire its TX to the ESP32's RX pin (Serial1/Serial2 begin(9600, SERIAL_8N1, rx, tx)). It stands at "
              "lat/lon, or drives along `route` ([[lat, lon], ...], round and round) at `speed`. `fix` 0 sends empty "
              "sentences, as before it finds satellites. UTC time is the PC's clock, or `utc` (Unix seconds).",
              (PinSpec("tx", "in", desc="module TX: NMEA out, to an ESP32 RX pin"),
               PinSpec("rx", "out", required=False, desc="module RX: configuration in, from an ESP32 TX pin")),
              (PropSpec("baud", "int", 9600, "serial speed"), PropSpec("route", "str", "", "[[lat, lon], ...] to drive along"),
               PropSpec("utc", "int", 0, "start time as Unix seconds; 0 = the PC's clock")),
              size=(120, 90), arduino_libs=("TinyGPSPlus",),
              controls=(ControlSpec("lat", "Latitude", -90, 90, 45.4642, "deg", 0.0001),
                        ControlSpec("lon", "Longitude", -180, 180, 9.19, "deg", 0.0001),
                        ControlSpec("alt", "Altitude", -100, 9000, 120.0, "m", 1),
                        ControlSpec("speed", "Speed", 0, 300, 0.0, "km/h", 1),
                        ControlSpec("sats", "Satellites", 0, 12, 9, "", 1),
                        ControlSpec("fix", "Fix", 0, 1, 1, "", 1))))

_add(PartSpec("sx1262", "SX1262 LoRa radio (SPI; Heltec V3, T-Beam...)", "Radio",
              "Semtech SX1262 on SPI as RadioLib drives it: LoRa packets with their real time on air, DIO1 interrupts, "
              "receive timeouts. What it sends reaches the SX1262 radios of the other boards in a system (and the LoRa "
              "log); lora_send makes a packet arrive. BUSY is always ready.",
              (PinSpec("sclk", "out"), PinSpec("mosi", "out"), PinSpec("miso", "in"), PinSpec("cs", "out", desc="NSS, active low"),
               PinSpec("rst", "out", required=False, desc="NRESET, active low"),
               PinSpec("busy", "in", required=False, desc="BUSY (low: ready)"),
               PinSpec("dio1", "in", required=False, desc="DIO1: the interrupt line")),
              (), size=(90, 60), arduino_libs=("RadioLib",)))
_add(PartSpec("meshtastic", "LoRa companion (Meshtastic, Heltec V3)", "Radio",
              "A Heltec WiFi LoRa 32 V3 running Meshtastic with the Serial module in PROTO mode: the Meshtastic client API "
              "(0x94 0xC3 frames with protobufs) at 115200 baud. It stands in for a small mesh: four made-up nodes send "
              "messages, positions and telemetry, answer direct messages and acknowledge what is sent. DETECT is tied low "
              "while it is plugged in. Live input: {\"say\": \"text\", \"from\": \"BASE\"} makes a node speak.",
              (PinSpec("tx", "in", desc="companion TX: API frames out, to an ESP32 RX pin"),
               PinSpec("rx", "out", desc="companion RX: API frames in, from an ESP32 TX pin"),
               PinSpec("detect", "in", required=False, desc="tied to GND on the adapter: low while plugged in"),
               PinSpec("reset", "out", required=False, desc="its EN (open drain): pulled low, the radio restarts"),
               PinSpec("boot", "out", required=False, desc="its GPIO0 (open drain): low across a reset = its bootloader")),
              (PropSpec("baud", "int", 115200, "serial speed"), PropSpec("channel", "str", "LongFast", "primary channel name"),
               PropSpec("name", "str", "espOS companion", "the companion's long name"),
               PropSpec("lat", "float", 45.4642, "where the mesh is"), PropSpec("lon", "float", 9.19, "where the mesh is")),
              size=(130, 70),
              controls=(ControlSpec("chatter", "Chatter every", 1, 600, 45.0, "s", 1),)))

# ---- audio -------------------------------------------------------------------------------
_add(PartSpec("max98357a", "I2S speaker (MAX98357A amplifier)", "Audio",
              "A class-D I2S amplifier with a small speaker. The firmware plays through the I2S peripheral (ESP_I2S, "
              "ESP8266Audio, ESP32-audioI2S...); the app plays the sound on the PC speakers, save_audio writes a WAV. "
              "Wire BCLK, LRC (word select) and DIN to the pins the firmware sets.",
              (PinSpec("bclk", "out", desc="bit clock"), PinSpec("lrc", "out", desc="word select (LRCLK, WS)"),
               PinSpec("din", "out", desc="data in (from the ESP32's DOUT)")),
              (PropSpec("volume", "int", 80, "PC playback volume, %"),), size=(110, 70)))

# ---- touch -------------------------------------------------------------------------------
_add(PartSpec("xpt2046", "XPT2046 resistive touch (TFT modules)", "Touch",
              "Touch controller of the usual ILI9341 modules, on the TFT's SPI bus with its own CS. Clicks on the display "
              "named in `display` become touches. Raw X/Y run 200..3900 across the glass.",
              (PinSpec("sclk", "out"), PinSpec("mosi", "out"), PinSpec("miso", "in", required=False), PinSpec("cs", "out"),
               PinSpec("irq", "in", required=False, desc="T_IRQ, low while touched")),
              (PropSpec("display", "str", "", "id of the display it covers"),), size=(90, 50), touch=True,
              arduino_libs=("XPT2046_Touchscreen",)))
_add(PartSpec("ft6206", "FT6206 capacitive touch (I2C)", "Touch",
              "Capacitive touch controller on I2C 0x38 (Adafruit 2.8\" capacitive TFT). Reports glass pixel coordinates.",
              I2C_PINS + (PinSpec("irq", "in", required=False),),
              (PropSpec("display", "str", "", "id of the display it covers"), PropSpec("addr", "int", 0x38)), size=(90, 50), touch=True,
              arduino_libs=("Adafruit FT6206 Library",)))
_add(PartSpec("gt911", "GT911 capacitive touch (I2C)", "Touch",
              "Goodix capacitive touch controller on I2C 0x5D (0x14 on some boards): ESP32-S3-BOX-3, many 4\" to 7\" "
              "RGB panels. Up to 5 points in glass pixel coordinates; its configuration reports the covered display's "
              "size. irq pulses low for each report.",
              I2C_PINS + (PinSpec("irq", "in", required=False, desc="INT, a short low pulse per report"),
                          PinSpec("rst", "out", required=False, desc="RESET (the driver's reset sequence)")),
              (PropSpec("display", "str", "", "id of the display it covers"),
               PropSpec("addr", "int", 0x5D, choices=(0x5D, 0x14))), size=(90, 50), touch=True,
              arduino_libs=("TAMC_GT911",)))
_add(PartSpec("cst816", "CST816 capacitive touch (I2C)", "Touch",
              "Hynitron capacitive touch controller on I2C 0x15, on most small round displays (GC9A01 1.28\") and "
              "watches: one point in glass pixel coordinates, the event (down, contact, up). irq pulses low for each "
              "report: the CST816S library reads on that interrupt.",
              I2C_PINS + (PinSpec("irq", "in", required=False, desc="IRQ, a short low pulse per report"),
                          PinSpec("rst", "out", required=False, desc="RESET")),
              (PropSpec("display", "str", "", "id of the display it covers"),
               PropSpec("variant", "choice", "s", "chip ID it reports: S 0xB4, T 0xB5, D 0xB6", choices=("s", "t", "d")),
               PropSpec("addr", "int", 0x15)), size=(90, 50), touch=True,
              arduino_libs=("CST816S",)))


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
    cpu_hz: int = 240_000_000
    # how the board looks on the canvas: pcb colour, module ("wroom": a metal can with its PCB antenna, "mini": a
    # small shielded module, "stamp"), usb ("bottom" / "top", how many), buttons, an RGB LED, the maker's mark
    look: dict = field(default_factory=dict)

    @property
    def idf_target(self) -> str:
        return {"s3": "esp32s3", "esp32": "esp32", "c3": "esp32c3", "c6": "esp32c6", "p4": "esp32p4"}[self.chip]
    i2c_default: tuple[int, int] = (8, 9)
    spi_default: dict = field(default_factory=dict)


BOARDS: dict[str, BoardSpec] = {}


def replace_look(spec: BoardSpec, **look) -> BoardSpec:
    import dataclasses
    return dataclasses.replace(spec, look=look)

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
BOARDS["esp32s3-devkitc-1"] = replace_look(BOARDS["esp32s3-devkitc-1"], pcb="#1b1b1d", module="wroom", usb=("bottom", 2),
                                            buttons=("BOOT", "RST"), rgb=True, mark="ESP32-S3-DevKitC-1")
BOARDS["esp32s3-devkitc-1-n16r8"] = replace_look(BOARDS["esp32s3-devkitc-1-n16r8"], pcb="#1b1b1d", module="wroom", usb=("bottom", 2),
                                                 buttons=("BOOT", "RST"), rgb=True, mark="ESP32-S3-DevKitC-1")
BOARDS["m5stamp-s3"] = BoardSpec(
    "m5stamp-s3", "M5Stack StampS3 (Cardputer; 8 MB flash, no PSRAM)", "s3", "esp32:esp32:esp32s3", 8, 0,
    gpios=tuple(list(range(0, 22)) + list(range(33, 49))), adc=tuple(range(1, 21)),
    reserved={0: "strapping pin (BOOT button)", 3: "strapping pin", 45: "strapping pin", 46: "strapping pin",
              19: "native USB D-", 20: "native USB D+", 43: "UART0 TX", 44: "UART0 RX"},
    header=BOARDS["esp32s3-devkitc-1"].header, i2c_default=(2, 1), spi_default={"sclk": 36, "mosi": 35, "miso": 39, "cs": 37})
BOARDS["xiao-esp32s3"] = BoardSpec(
    "xiao-esp32s3", "Seeed XIAO ESP32-S3 (8 MB flash, 8 MB octal PSRAM)", "s3", "esp32:esp32:XIAO_ESP32S3:PSRAM=opi", 8, 8,
    gpios=(0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 21, 41, 42, 43, 44), adc=(1, 2, 3, 4, 5, 6, 7, 8, 9),
    reserved={0: "BOOT button", 21: "user LED (yellow, active low)", 43: "UART0 TX (D6)", 44: "UART0 RX (D7)",
              41: "pad on the back (D12)", 42: "pad on the back (D11)"},
    header=(("1", "2", "3", "4", "5", "6", "43"), ("5V", "GND", "3V3", "9", "8", "7", "44")),
    i2c_default=(5, 6), spi_default={"sclk": 7, "mosi": 9, "miso": 8, "cs": 4})
BOARDS["m5stamp-s3"] = replace_look(BOARDS["m5stamp-s3"], pcb="#2a2a2e", module="stamp", usb=("top", 1), buttons=("G0",),
                                     accent="#ff7a1a", mark="M5Stack StampS3")
BOARDS["xiao-esp32s3"] = replace_look(BOARDS["xiao-esp32s3"], pcb="#202024", module="mini", usb=("top", 1), buttons=("B", "R"),
                                      led="#ffcc00", mark="XIAO ESP32S3")
# groundwork for the other chips: the engine runs them, but they are less mature
BOARDS["esp32-devkitc"] = BoardSpec(
    "esp32-devkitc", "ESP32-DevKitC (classic ESP32) [beta]", "esp32", "esp32:esp32:esp32", 4, 0,
    gpios=(0, 1, 2, 3, 4, 5, 12, 13, 14, 15, 16, 17, 18, 19, 21, 22, 23, 25, 26, 27, 32, 33, 34, 35, 36, 39),
    adc=(32, 33, 34, 35, 36, 39), reserved={0: "strapping pin", 2: "strapping pin", 12: "strapping pin (flash voltage)", 15: "strapping pin",
                                           1: "UART0 TX", 3: "UART0 RX", 34: "input only", 35: "input only", 36: "input only", 39: "input only"},
    status="beta", i2c_default=(21, 22), spi_default={"sclk": 18, "mosi": 23, "miso": 19, "cs": 5})
BOARDS["esp32c3-devkitm-1"] = BoardSpec(
    "esp32c3-devkitm-1", "ESP32-C3-DevKitM-1 [beta]", "c3", "esp32:esp32:esp32c3", 4, 0,
    gpios=(0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 18, 19, 20, 21), adc=(0, 1, 2, 3, 4),
    reserved={2: "strapping pin", 8: "strapping pin (on-board LED)", 9: "strapping pin (BOOT)", 18: "USB D-", 19: "USB D+", 20: "UART0 RX", 21: "UART0 TX"},
    status="beta", i2c_default=(8, 9), spi_default={"sclk": 4, "mosi": 6, "miso": 5, "cs": 7}, cpu_hz=160_000_000)

# pins from the Arduino core's variants (esp32c6, esp32p4 pins_arduino.h, core 3.3.8)
BOARDS["esp32c6-devkitc-1"] = BoardSpec(
    "esp32c6-devkitc-1", "ESP32-C6-DevKitC-1 [beta]", "c6", "esp32:esp32:esp32c6", 8, 0,
    gpios=(0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 15, 16, 17, 18, 19, 20, 21, 22, 23), adc=(0, 1, 2, 3, 4, 5, 6),
    reserved={4: "strapping pin", 5: "strapping pin", 8: "strapping pin (RGB LED)", 9: "strapping pin (BOOT)",
              15: "strapping pin", 12: "USB D-", 13: "USB D+", 16: "UART0 TX", 17: "UART0 RX"},
    status="beta", i2c_default=(23, 22), spi_default={"sclk": 21, "mosi": 19, "miso": 20, "cs": 18}, cpu_hz=160_000_000)



# ---- 5 V modules --------------------------------------------------------------------------------------------------
# Modules usually sold for 5 V. Powered from 5 V, these pins put 5 V on (or need 5 V levels from) a 3.3 V GPIO; the
# circuit check says what to do. Their `supply` property says how this one is powered.
FIVE_VOLT = {
    "hcsr04": (("echo",), "ECHO is a 5 V output and can damage GPIO{g}: a divider (1 k in series, 2 k to GND), or the "
                          "3.3 V version (HC-SR04P, RCWL-1601)"),
    "lcd1602": (("sda", "scl"), "the I2C backpack pulls SDA/SCL up to 5 V: a level shifter (or the backpack's pull-ups "
                                "removed and the bus pulled up to 3.3 V)"),
    "lcd2004": (("sda", "scl"), "the I2C backpack pulls SDA/SCL up to 5 V: a level shifter (or the backpack's pull-ups "
                                "removed and the bus pulled up to 3.3 V)"),
    "cardkb": (("sda", "scl"), "on 5 V (Grove) the CardKB pulls SDA/SCL up to 5 V: a level shifter"),
    "mq2_gas": (("ao",), "the analog output reaches 5 V, above what GPIO{g} takes: a divider (10 k / 20 k)"),
    "ws2812": (("din",), "a 5 V strip wants at least 3.5 V on DIN, more than the 3.3 V GPIO{g} gives: a level shifter "
                         "(74AHCT125) or the first LED on a lower supply"),
    "max7219": (("din", "clk", "cs"), "a 5 V MAX7219 wants 3.5 V highs, more than the 3.3 V GPIO{g} gives: it often works, "
                                      "a level shifter (74AHCT125) makes it sure"),
}


def _five_volt_props() -> None:
    import dataclasses
    supply = PropSpec("supply", "choice", "5V", "how the module is powered: 5 V needs a level shifter or divider to 3.3 V pins",
                      ("5V", "5V, level-shifted", "3.3V"))
    for ty in FIVE_VOLT:
        spec = PARTS[ty]
        if not any(p.name == "supply" for p in spec.props):
            PARTS[ty] = dataclasses.replace(spec, props=spec.props + (supply,))


_five_volt_props()

# I2C needs pull-up resistors on SDA and SCL. Modules (breakout boards) carry their own; these parts are usually used as
# bare chips. The ESP32's internal pull-ups (about 45 kOhm) are too weak to count on.
BARE_I2C_CHIPS = {"mcp23017", "at24c32", "tca8418"}


def _i2c_pullup_props() -> None:
    import dataclasses
    for ty, spec in list(PARTS.items()):
        if any(ps.name == "sda" for ps in spec.pins) and not any(p.name == "pullups" for p in spec.props):
            pr = PropSpec("pullups", "bool", ty not in BARE_I2C_CHIPS,
                          "the module has its own pull-up resistors on SDA and SCL (a bare chip doesn't: add 4.7 k to 3.3 V)")
            PARTS[ty] = dataclasses.replace(spec, props=spec.props + (pr,))


_i2c_pullup_props()

# The current an LED takes from its GPIO: (3.3 V - its forward voltage) / the series resistor. The ESP32-S3 drives
# 20 mA comfortably per pin; 40 mA is its absolute maximum.
LED_VF = {"red": 2.0, "orange": 2.0, "yellow": 2.1, "green": 3.0, "blue": 3.0, "white": 3.0}
PIN_MA_OK, PIN_MA_MAX = 20.0, 40.0


def divider_voltage(part: dict) -> float:
    """Unclipped voltage at the midpoint, shared by the circuit check and simulation."""
    props = PARTS["voltage_divider"].prop_defaults() | part
    try:
        vin, r1, r2 = (float(props[k]) for k in ("vin", "r1", "r2"))
    except (TypeError, ValueError, OverflowError):
        raise ValueError("vin (V), r1 and r2 (ohms) must be numbers") from None
    if not all(math.isfinite(v) and v >= 0 for v in (vin, r1, r2)) or not 0 < r1 + r2 < math.inf:
        raise ValueError("vin, r1 and r2 must be finite and non-negative, with a positive total resistance")
    return vin * (r2 / (r1 + r2))


def led_forward_voltage(color: str) -> float:
    """The forward voltage of an LED of this colour (#rrggbb): red-ish 2.0 V, the rest 3.0 V."""
    try:
        r, g, b = (int(color.lstrip("#")[i:i + 2], 16) for i in (0, 2, 4))
    except (ValueError, AttributeError):
        return 2.0
    if r > 150 and g < 120 and b < 120:
        return LED_VF["red"]
    if r > 150 and g > 120 and b < 100:
        return LED_VF["yellow"]
    return LED_VF["green"]


def _led_resistor_props() -> None:
    import dataclasses
    pr = PropSpec("resistor", "int", 220, "the series resistor, ohms (0: none - far too much current)")
    for ty in ("led", "rgb_led"):
        spec = PARTS[ty]
        if not any(p.name == "resistor" for p in spec.props):
            PARTS[ty] = dataclasses.replace(spec, props=spec.props + (pr,))


_led_resistor_props()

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
                      "display": s.display, "interactive": s.interactive, "arduino_libs": list(s.arduino_libs),
                      "controls": [{"name": c.name, "label": c.label, "min": c.min, "max": c.max, "default": c.default, "unit": c.unit}
                                   for c in s.controls], "touch": s.touch}
                  for t, s in PARTS.items()},
        "boards": {b.id: {"label": b.label, "chip": b.chip, "fqbn": b.fqbn, "flash_mb": b.flash_mb, "psram_mb": b.psram_mb,
                          "gpios": list(b.gpios), "adc_gpios": list(b.adc), "reserved": {str(k): v for k, v in b.reserved.items()},
                          "status": b.status, "i2c_default": list(b.i2c_default), "spi_default": b.spi_default}
                   for b in BOARDS.values()},
    }

# the other DevKits' looks (Espressif's: black boards, white silkscreen)
BOARDS["esp32-devkitc"] = replace_look(BOARDS["esp32-devkitc"], pcb="#1b1b1d", module="wroom", usb=("bottom", 1), usb_kind="micro",
                                       buttons=("EN", "BOOT"), mark="ESP32-DevKitC")
BOARDS["esp32c3-devkitm-1"] = replace_look(BOARDS["esp32c3-devkitm-1"], pcb="#1b1b1d", module="mini", usb=("bottom", 1), usb_kind="micro",
                                           buttons=("BOOT", "RST"), rgb=True, mark="ESP32-C3-DevKitM-1")
BOARDS["esp32c6-devkitc-1"] = replace_look(BOARDS["esp32c6-devkitc-1"], pcb="#1b1b1d", module="wroom", usb=("bottom", 2),
                                           buttons=("BOOT", "RST"), rgb=True, mark="ESP32-C6-DevKitC-1")
