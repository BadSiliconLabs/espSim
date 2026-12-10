# espSim to-do

Updated 2026-12-09. espOS has its own list in `examples/espos/TODO.md`. What changed in each release is in
`CHANGELOG.md`.

## Now (in this order)

1. [ ] **The GitHub page:** a README that opens with what espSim is, the main screenshots, and quick start; the
       repository's description and topics. The repositories stay private.
2. [ ] **Updated pictures:** every screenshot in `docs/` taken again from the current app (most date from 2026-11-20).
3. [ ] **Promotional material:** a one-page overview, social-media pictures, a short video.
4. [ ] **Release 0.6.0:** everything under "Unreleased" in `CHANGELOG.md` (MicroPython, LoRa, saved states, presets,
       the prebuilt engine). `tools/release.sh 0.6.0`, then the downloaded archive tested fresh.

## Next (features, roughly by value)

- [ ] **Breadboard view:** a second circuit view laid out like a breadboard, with wires you can drag. Large: new
      canvas, part footprints, and keeping both views in step.
- [ ] **Hardware SPI at bit level** in the analyzer. The engine completes CPU-driven SPI transfers at once, so it
      first needs each transfer's duration modelled; then the waveform the way I2C has it.
- [ ] **Hardware I2C at bit level on the C3, C6 and classic ESP32** (the S3 has it since 2026-12-08).
- [ ] **Touch controllers GT911 and CST816:** the S3-BOX-3 preset's touch (GT911) and many round displays (CST816).
- [ ] **MicroPython on more chips:** the classic ESP32 and the C3 (MicroPython's firmware for each; today: S3 only).
- [ ] **PlatformIO projects** next to Arduino, ESP-IDF and MicroPython (needed for the real Meshtastic firmware on the
      SX1262 part).
- [ ] **I2C and SPI between boards** in a system (UART, ESP-NOW and LoRa work today).
- [ ] **BLE:** advertising and GATT servers to connect to (today: scanning devices that are set up in the sim
      settings).
- [ ] **Wi-Fi monitor mode:** raw 802.11 frames for packet tools (the engine needs promiscuous mode).
- [ ] **ESP32-P4:** an Arduino P4 build loads its bootloader and prints nothing; the engine's P4 model runs ESP-IDF's
      hello_world only.
- [ ] **Light sleep wake by touch** (timer, ext0/ext1, GPIO and UART wake work).
- [ ] **Import a Fritzing file or a KiCad netlist** (Wokwi import exists).
- [ ] **VS Code extension:** open a project in espSim and show the board in a panel (File > Set up VS Code already
      writes launch.json, IntelliSense and a run task).
- [x] **Windows (beta)** (2026-12-10, release 0.6.1: start.bat, tools/setup.py, the engine built for Windows, tested
      in CI on Windows). Still to do there: SD card images (mtools), ESP-IDF projects.
- [ ] **macOS**.

## Waiting on a decision from you

- [ ] **Making the repositories public:** not before the check below and your say-so.
- [ ] **Before going public, the engine's large files:** `engine/esp32sim/hw/atech` (8 MB flash dumps) and the demo
      firmware in `engine/esp32sim/web/wasm/fw/public`; drop what espSim does not use.
- [ ] **Upstream pull requests** to mikroverk/esp32sim (the custom board from JSON, part models, display read-back,
      protocol extensions): they publish code, so only when you say so.
- [ ] **Updating the engine** to newer upstream commits (`engine/ESP32SIM_UPSTREAM_COMMIT`).

## Parts still to add

Each needs an engine model, a picture, properties, a test and an example.
- Audio: INMP441 I2S microphone (from a WAV or the PC microphone), a speaker on a DAC pin, DFPlayer Mini.
- Radio: SX1276, nRF24L01, CC1101, PN532 and RC522 NFC readers with virtual tags, an IR LED with a virtual remote.
- Displays: ILI9488 and ST7796 (480x320), SSD1351, e-paper (SSD1680) with its slow refresh, WS2812 matrices, HUB75
  panels, Nokia 5110.
- Input: trackball, PS/2 keyboard, USB HID keyboard on the S3's USB host, capacitive touch pads.
- Sensors: VEML7700, VL53L0X/VL53L1X, MPU9250/BNO055/ICM-20948, INA226, flow meter.
- Motors: L298N/TB6612/DRV8833 drivers with encoders, brushless ESC, TMC2209 steppers, solenoid, vibration motor.
- Storage and buses: W25Qxx SPI flash, FRAM, TCA9548A I2C mux, CD4051, CAN (TWAI) with a bus monitor, RS-485 with
  Modbus devices.
- Power: solar panel with a charge controller, buck/boost converters, a bench supply with a current limit, USB-C PD.
- Passives: resistor, capacitor and diode values the circuit check uses; a voltage divider part.

## Known limits (by design or for now)

- The SPI analyzer shows transactions, not bits (see above); esp_lcd's LCD_CAM i80 mode is not modelled (GPIO-driven
  parallel displays are).
- Saved states rewind what happens inside the emulation; traffic from outside (a PC on a forwarded port, the
  internet) and the SD card are not rewound.
- The S3-BOX-3 preset: display and BOOT only (no touch, no audio codec).
- The prebuilt engine in a release needs glibc 2.34 or newer (Ubuntu 22.04, Debian 12 and later); older systems
  build it from source.

## Done

The details are in `CHANGELOG.md`. In short:
- **2026-12-09:**
  - MicroPython projects, in the simulation and on a real board;
  - the SX1262 LoRa part, with packets between boards;
  - board pictures;
  - presets: T-Display S3 and ESP32-S3-BOX-3;
  - a prebuilt engine in releases;
  - parallel tests (6 minutes instead of 31);
  - CI on GitHub Actions.
- **2026-12-08:**
  - licence: PolyForm Noncommercial 1.0.0;
  - release 0.5.0;
  - flashing tested on a real ESP32-S3;
  - saved states and rewind;
  - bit-level hardware I2C;
  - circuit checks for pull-ups and pin current;
  - presets: Cardputer-Adv and XIAO ESP32-S3.
- **2026-11-24:**
  - a GDB server and a profiler with coverage;
  - systems of several boards (UART, ESP-NOW);
  - light sleep;
  - faults (brown-out, weak Wi-Fi, dropped packets);
  - ESP32-C6;
  - the headless runner;
  - decoded crash backtraces;
  - high-DPI icons;
  - start.sh for dnf, pacman and zypper.
- **Earlier:**
  - the app (circuit, code, analyzer, browser, hardware tabs);
  - MCP for agents;
  - 70+ parts;
  - Wi-Fi with access points to see and a pcap;
  - BLE scanning;
  - Wokwi import;
  - plotter;
  - speed control and stepping;
  - recorded tests with screen checks;
  - power estimate;
  - dark theme;
  - sharing projects as zip;
  - presets: Heltec V3, CYD, T-Deck, Cardputer.
