# Credits

espSim is built on other people's work. This file lists what it contains from others and what it
downloads or uses. Each item keeps its own licence. The licence texts that ship with the code are
in the paths given below.

## Included in this repository

| What | Where | Authors | Licence |
|---|---|---|---|
| **esp32sim**, the ESP32 emulator engine | `engine/esp32sim` | Joakim Eriksson, RISE ([@joakimeriksson](https://github.com/joakimeriksson)), Alice ([@aliceisjustplaying](https://github.com/aliceisjustplaying)), Mattia Fiumara, Schematik ([@mfiumara](https://github.com/mfiumara)) and [other contributors](https://github.com/mikroverk/esp32sim/graphs/contributors) | MIT, `engine/esp32sim/LICENSE` |
| **Lua 5.4.7**, the language espOS apps are written in | in espOS (`examples/espos`, a separate project, not in this repository) | Roberto Ierusalimschy, Luiz Henrique de Figueiredo, Waldemar Celes; Lua.org, PUC-Rio ([lua.org](https://www.lua.org)) | MIT, the notice at the end of `lua.h` |
| **Tabler Icons**, the app's toolbar and part icons | `espsim/gui/icons` | Paweł Kuna ([tabler/tabler-icons](https://github.com/tabler/tabler-icons)) | MIT, `espsim/gui/icons/LICENSE.txt` (the three `debug-step-*.svg` are espSim's own, in the same style) |
| **"Raving Energy"**, the music of the promo video | `docs/promo/espsim-promo-light.mp4`, `docs/promo/espsim-promo-dark.mp4` | Kevin MacLeod ([incompetech.com](https://incompetech.com)) | [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) |
| **X11 misc-fixed 6x9 font**, the glyphs for characters beyond ASCII on espOS | in espOS (`examples/espos`, a separate project, not in this repository) | The X.Org / XFree86 misc-fixed font authors (Markus Kuhn's Unicode extension) | Public domain |

**About the esp32sim engine:**
- `engine/esp32sim` is [mikroverk/esp32sim](https://github.com/mikroverk/esp32sim) at commit
  `d043ff1dd3e53aca18a23f4f2b18bfb038a57667`, recorded in `engine/ESP32SIM_UPSTREAM_COMMIT`. That
  commit was added to this repository unchanged, in the commit "Vendor esp32sim upstream at d043ff1d".
  espSim's changes to the engine are the commits after it; `git log -- engine/esp32sim` lists them.
- The engine includes third-party firmware, demo files and data with their own licences: pocket-tank,
  the st7789py driver and fonts, ESP-IDF ADC calibration data, and demo firmware with NOTICE files in
  `engine/esp32sim/web/wasm/fw/public/`. They are listed under "Credits and license" in
  `engine/esp32sim/README.md`.

## Downloaded or used, not included

**Python packages, installed by `tools/setup.sh` from `requirements.txt`:**

| Package | Licence |
|---|---|
| Qt for Python (PySide6), The Qt Company | LGPL-3.0 |
| pyqtgraph | MIT |
| NumPy | BSD-3-Clause |
| Pillow | MIT-CMU |
| pySerial | BSD-3-Clause |
| esptool, Espressif Systems | GPL-2.0-or-later, run as a separate program |
| MCP Python SDK, Anthropic | MIT |
| websockets | BSD-3-Clause |

**Tools, downloaded by `tools/setup.sh` and `start.sh`:**

| Tool | Licence |
|---|---|
| Rust toolchain, through rustup | MIT / Apache-2.0 |
| arduino-cli, Arduino | GPL-3.0 |
| Arduino-ESP32 core 3.3.8 and ESP-IDF, Espressif Systems | LGPL-2.1 / Apache-2.0 |
| Espressif mask ROM images ([espressif/esp-rom-elfs](https://github.com/espressif/esp-rom-elfs)), which the engine runs | Apache-2.0 |

**Arduino libraries, used by the example sketches and installed by `tools/setup.sh`:**
- **Adafruit:** Adafruit GFX Library, Adafruit ILI9341, Adafruit SSD1306, Adafruit ST7735 and ST7789
  Library, Adafruit NeoPixel, Adafruit BME280 Library, Adafruit BMP280 Library, Adafruit MPU6050,
  Adafruit Unified Sensor, Adafruit FT6206 Library, Adafruit TCA8418, Adafruit MAX1704X, and DHT
  sensor library.
- **Paul Stoffregen:** OneWire, XPT2046_Touchscreen.
- **Others:**
  - LiquidCrystal I2C (Frank de Brabander)
  - DallasTemperature (Miles Burton and contributors)
  - MD_MAX72XX (MajicDesigns)
  - TM1637 (Avishay Orpaz)
  - AccelStepper (Mike McCauley)
  - ESP32Encoder (Kevin Harrington and contributors)
  - Keypad (Mark Stanley, Alexander Brevig)

Each library is used under its own licence, as published with it.

## Trademarks

ESP32 is a trademark of Espressif Systems. espSim and esp32sim are not affiliated with or endorsed
by Espressif Systems.
