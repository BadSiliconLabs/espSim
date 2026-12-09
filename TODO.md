# espSim to-do

## Plan 2026-12-08 (the user: "go on with everything"; a cron job resumes it every 4 hours)

- [x] Licence: PolyForm Noncommercial 1.0.0 for espSim and espOS (non-commercial use with credit; companies ask)
- [x] Flashing from espSim on the real board (and its serial monitor)
- [x] Release 0.5.0 (2026-12-08, with espOS 1.3; the downloaded archive tested fresh)
- [x] Simulation: saved states and rewind; bit-level hardware I2C in the analyzer (SPI: see Engine); more circuit checks
- [ ] App: breadboard view; board pictures; presets (Cardputer ADV, T-Display S3, XIAO S3); SX1262 LoRa part
- [ ] Speed and infrastructure: faster tests (a shared engine), CI on GitHub Actions, a prebuilt release
- [ ] MicroPython projects (the user said go on with everything: downloading MicroPython's firmware is OK)
- [ ] The GitHub page: README, description, topics (the repositories stay private)
- [ ] Promotional material: screenshots, a short video, a one-page overview

Roughly in order of priority. espOS has its own list in `examples/espos/TODO.md`.

## Tonight (2026-11-23 to 24, overnight run)

- [x] **Faster tests:** cache firmware builds between tests (same sketch + board = same build); then split a fast set.
- [x] **Crash backtraces decoded:** a firmware panic's `Backtrace: 0x... 0x...` shown with function, file and line
      (addr2line on the build's ELF) in the console, the Problems panel and over MCP.
- [x] **Headless runner:** `./espsim.sh run PROJECT [--expect REGEX] [--fail REGEX] [--timeout S] [--junit FILE]`,
      exit code 0/1 for CI and scripts; builds, runs, prints the serial output.
- [x] **Circuit check, more:** 5 V modules on 3.3 V pins (HC-SR04 echo, LCD backpacks, CardKB, MQ-2, WS2812,
      MAX7219) with the fix in words and a `supply` property. Not done: I2C pull-ups (no resistor part to add) and
      current per pin (the high-current parts come with their drivers).
- [x] **More faults:** brown-out (supply sag resets the chip), weak Wi-Fi signal, dropped packets.
- [x] **ESP32-C6 and ESP32-P4 boards** in the board list: the C6 is in (tested with I2C parts and crash decoding).
      The P4 is not: an Arduino build loads its bootloader (offset 0x2000, fixed) and then prints nothing; the engine's
      P4 model runs ESP-IDF's hello_world only.
- [ ] **MicroPython projects** (needs the user's OK to download MicroPython's firmware): a project type with `main.py` and friends, run on MicroPython's firmware.
- [x] **Console "both":** the ROM and the panic handler print the same text on UART0 and USB, so it shows twice;
      show one copy. Done as console "auto" (the default): the port the build's Serial uses, as on a real board.
- [x] **start.sh** for dnf, pacman and zypper (dry-run tested; not on the real distributions).
- [x] **High-DPI icons:** pre-rendered at every pixel size 1x to 3x displays need (exact matches, no blur).
- [x] Stretch: two boards in one project, wired by UART; ESP-NOW between them (system.json, headless).
- [x] Systems in the app: File > Open system, a window per board side by side, Run all boards.
- [x] A CPU profiler (Profile tab, `profile` tool).
- [x] A GDB server (2026-11-24): Simulation > Debug with GDB, port 3333, VS Code launch.json; S3, ESP32, C3, C6.

## Before going public

- [x] Licence: PolyForm Noncommercial 1.0.0 (LICENSE.md, NOTICE; 2026-12-08). The esp32sim engine, Lua and
      Tabler Icons keep their own licences; see `CREDITS.md`.
- [ ] Check the large files the engine brings with it. Look at `engine/esp32sim/hw/atech` (8 MB flash dumps) and
      the demo firmware in `engine/esp32sim/web/wasm/fw/public`, and drop what espSim doesn't need.

## Quality

- [x] **CI:** run the tests on GitHub Actions (done: a fast job on every push, the full suite by hand). The full suite takes about 11 minutes, so split it into a fast set for
      every push and the slow integration tests for nightly runs.
- [x] **Flashing:** tested on a real ESP32-S3 (2026-12-08): espOS (ESP-IDF) and an Arduino sketch, files kept; tests/test_flash_device.py.
- [ ] **Faster tests:** share one engine where the tests allow it (builds are cached since 2026-11-24).

## The app

- [x] **Circuit check:**
  - It was already there: the Problems panel and "Circuit check" in the properties.
  - It covers pin conflicts, bus versus single-wire use, I2C addresses, strapping and USB pins, ADC pins, missing
    wires and unknown pins.
  - Added: outputs on input-only pins.
- [x] Circuit check, more: missing I2C pull-ups for bare chips, 5 V parts on 3.3 V pins, current per pin (2026-12-08).
- [x] **I2S speaker part** (`max98357a`): the engine's I2S audio stream plays on the PC (Qt Multimedia) and
      `save_audio` writes a WAV; `get_sim_state` shows the rate, samples and level.
- [x] **Analyzer:**
  - UART was already there; 1-Wire added: reset, presence, bytes, DS18B20 commands.
  - The engine records 1-Wire and DHT lines as open-drain lines, so pulses made only by the output enable show up.
  - Export to PulseView/sigrok (`.sr`) next to VCD: in the GUI, and `export_sigrok` over MCP.
- [x] **Light sleep** in the engine (2026-11-24, S3): timer, ext0/ext1, GPIO and UART wake; touch wake not yet.
- [ ] **More boards:** ESP32-P4 (the C6 is in since 2026-11-24): needs the engine to run an Arduino P4 build.
- [ ] **More project types:** PlatformIO projects and MicroPython projects next to Arduino and ESP-IDF.

## New parts

The catalog has 38 parts today. Each new part needs a model in the engine, a picture, properties, tests and an
example. Roughly by usefulness:
- **Audio:**
  - [x] I2S DAC and amplifier (MAX98357A), with sound on the PC speakers.
  - I2S microphone (INMP441), fed from a WAV file or the PC microphone.
  - A passive speaker on a DAC pin.
  - A DFPlayer Mini on UART.
- **Radio and position:**
  - [x] GPS module: NEO-6M style, NMEA on a UART, along a route (`gps`).
  - LoRa: SX1276/SX1262 on SPI, with two simulated boards able to talk.
  - [x] A Meshtastic companion that speaks the serial API: a part for espOS's companion port (see espOS
    `docs/companion.md`), with made-up nodes and messages (`meshtastic`; `radio_say` over MCP).
  - A Heltec WiFi LoRa 32 V3 board preset (ESP32-S3, SX1262, SSD1306), so the real Meshtastic `heltec-v3` firmware
    can run as a second board.
  - nRF24L01.
  - CC1101 (sub-GHz).
  - PN532 and RC522 NFC/RFID readers with virtual tags.
  - IR receiver and IR LED, with a virtual remote.
- **Displays:**
  - ILI9488 and ST7796 (480x320), GC9A01 (round), SSD1351 (colour OLED).
  - E-paper (SSD1680, 2.9" and 4.2") with its slow refresh shown.
  - 8x8 and 16x16 LED matrices (WS2812).
  - HUB75 RGB panels.
  - Nokia 5110 (PCD8544).
- **Input:**
  - Joystick (two pots and a button), capacitive touch pads (the ESP32's touch pins), membrane keypads already exist.
  - [x] M5 Cardputer keyboard matrix (74HC138).
  - Trackball (T-Deck style).
  - PS/2 keyboard.
  - USB HID keyboard on the S3's USB host.
  - GT911 and CST816 touch controllers.
- **Sensors:**
  - SHT31 / SHT4x / AHT20 (humidity), BH1750 / VEML7700 (light), VL53L0X / VL53L1X (distance), MPU9250 / BNO055 /
    ICM-20948 (IMU with compass).
  - HX711 (load cell), INA219 / INA226 (current and power), MAX30102 (pulse), MQ gas sensors (analog), PIR motion,
    soil moisture, rain, sound level, hall sensor, reed switch, flow meter (pulses).
  - SCD40 (CO2).
  - DS3231 RTC (I2C, with its own battery).
- **Motors and output:**
  - DC motors on L298N / TB6612 / DRV8833 with an encoder.
  - Brushless ESC (servo pulses).
  - TMC2209 steppers on UART.
  - Solenoid.
  - Vibration motor.
- **Storage and buses:**
  - 24Cxx I2C EEPROM, W25Qxx SPI flash, FRAM.
  - MCP23017 / PCF8574 I/O expanders, PCA9685 PWM driver, TCA9548A I2C mux.
  - ADS1115 ADC, MCP4725 DAC.
  - 74HC595 shift register, CD4051 analog mux.
  - CAN (TWAI) with a transceiver and a CAN bus monitor; RS-485 (MAX485) with Modbus devices.
- **Power:**
  - Solar panel with a charge controller.
  - Buck/boost converters with efficiency.
  - A bench supply with current limit.
  - USB-C power delivery trigger.
- **Passives and simple parts:** resistor, capacitor and diode values that the circuit check uses; a voltage divider
  part; a buzzer with tones (exists) heard on the PC.

Done so far from this list: `cardkb` (M5Stack CardKB keyboard), `max30102` (pulse oximeter), `gc9a01` (round display), `scd40`, `mcp23017`, `pca9685`, `74hc595`, `dc_motor`, `ir_receiver` (NEC frames, IRremote), `hx711` (HX711 library), `joystick`, `pir`, `reed_switch`, `hall_sensor`, `tilt_switch`, `flame_sensor`,
`soil_moisture`, `rain_sensor`, `mq2_gas`, `sound_sensor`, `uv_sensor` (driven from the host), `gps`, `meshtastic`,
`max98357a`, and the I2C chips `bh1750`, `sht31`, `aht20`,
`ds3231`, `ina219`, `ads1115`, `at24c32`, `mcp4725` and `pcf8574` (each tested with its usual Arduino library).

## Radios in the simulation

- [x] **Wi-Fi access points to see:** `wifi_nearby` in the project's sim settings (and `set_sim_config`), passed
      to the engine's `--wifi-nearby`.
- [x] The firmware's Wi-Fi traffic as a pcap for Wireshark (Simulation > Save Wi-Fi capture, `save_pcap`).
- [ ] Wi-Fi monitor mode and raw 802.11 frames for packet tools (the engine would need promiscuous mode).
- [x] **BLE scanning:** `ble` and `ble_nearby` in the sim settings turn on the engine's virtual controller with
      devices to hear.
- [ ] BLE advertising and GATT servers to connect to (the engine has one virtual central on the C3 only).
- [x] **ESP-NOW between two simulated boards** (2026-11-24, `{"espnow": [...]}` in system.json).
- [x] **Several boards in one project** (2026-11-24: system.json, UART and ESP-NOW links; I2C/SPI between boards not yet), wired to each other (UART, I2C, SPI) and on the same Wi-Fi, LoRa or ESP-NOW
      network. This is what the Meshtastic companion and two-player games need.

## Boards and devices

- [x] **Board presets** (templates): Heltec WiFi LoRa 32 V3 (`heltec-v3`: OLED, PRG button, LED) and the cheap
      yellow display (`cyd`: TFT, touch, RGB LED, light sensor).
- [x] LilyGO T-Deck preset (`t-deck`: ST7789, its I2C keyboard as the `tdeck_keyboard` part, the trackball as
      buttons; `type_on_part` over MCP).
- [x] M5Stack Cardputer preset (`cardputer`): the StampS3 board, the 135x240 ST7789 and the 56-key keyboard as the
      `cardputer_keyboard` part (74HC138 matrix, the M5Cardputer library's layout and scan).
- [x] Presets: Cardputer-Adv (TCA8418 keyboard, typing checked) and XIAO ESP32-S3 (2026-12-08; the console follows each
      board's cdc_on_boot from boards.txt). T-Display S3 too (2026-12-09: st7789_par8, GPIO-driven; LCD_CAM i80 not modelled). Still to do:
      ESP32-S3-Box.
- [x] Typing on a `tdeck_keyboard` from the GUI, and making a mesh node speak (a text box in the properties).
- [x] The SX1262 LoRa radio as a part (2026-12-09: RadioLib 8 runs on it; packets between boards; on the Heltec
      preset). Real Meshtastic firmware on it: not tried yet (it builds with PlatformIO).
- [x] **Board pictures:** the boards as they look, not just the DevKit (2026-12-09: each board's PCB, module, USB,
      buttons and LEDs on the canvas, from its spec's `look`).

## The app, more

- [ ] **Breadboard view:** next to the schematic-like view, with wires you can drag.
- [x] **Import a Wokwi project:** `diagram.json` and its sketch (File > Import a Wokwi project, `import_wokwi`):
      30 Wokwi part types, wires followed as nets (through resistors), unknown parts listed.
- [ ] Import a Fritzing file or a KiCad netlist.
- [x] **Serial plotter:** the Plotter tab graphs numbers printed on the serial port (Arduino plotter format).
- [x] **Speed control:** x0.1 to x10 in the toolbar (`set_speed` over MCP); the engine paces to the chosen factor.
- [x] Stepping: Simulation > Step 1/10/100 ms (F6), `step` over MCP; it pauses again at the end.
- [x] **Saved states:** snapshot and restore the whole simulation, with a "rewind" of the last seconds (2026-12-08: replayed inputs, exact).
- [x] **Faults:** an I2C part that stops answering (`inject_fault part nack/none` over MCP).
- [x] The I2C fault from the GUI (a checkbox in the part's properties).
- [x] ADC noise (Simulation > ADC noise, `adc_noise`) and an SD card whose writes fail (`inject_fault sd write_fail`).
- [x] More faults: brown-out, a weak Wi-Fi signal or dropped packets (2026-11-24).
- [x] **Power estimate:** typical current per part from its live state and per chip state, with battery life
      (Simulation > Power estimate, `power_estimate` over MCP).
- [x] **Debugging:** a GDB server for the simulated chip (breakpoints in VS Code), and crash backtraces decoded with
      source lines.
- [x] **Profiling and coverage** (2026-11-24): the Profile tab by function; line coverage in the editor's gutter.
- [x] **Recorded tests:** Simulation > Record a test (`record_test`, `save_recorded_test`): the inputs with their
      times, written as a pytest file that replays them and checks the firmware's last lines.
- [x] Screen checks in recorded tests (each display at the end, compared with a saved picture).
- [ ] **VS Code extension** that opens a project in espSim and shows the board in a panel. (Since 2026-11-24: File >
      Set up VS Code writes launch.json for debugging, IntelliSense and a run task.)
- [x] **Share a project:** File > Share as zip / Open a shared zip (`export_project` / `import_project` over MCP).
- [x] **Dark theme:** View > Dark theme (from the next start): the windows, editor, plots and icons; the
      circuit canvas stays a light sheet.
- [x] High-DPI icons (2026-11-24).

## Engine

- [ ] Send espSim's engine changes upstream to mikroverk/esp32sim as pull requests. These are the custom board from
      JSON, the part models, display RAM read-back and the protocol extensions.
- [ ] Update to newer upstream commits from time to time (`engine/ESP32SIM_UPSTREAM_COMMIT`).
- [x] Hardware I2C at bit level in the analyzer (ESP32-S3, 2026-12-08: the controller's SDA/SCL waveform from its
      programmed timing, on the routed pins; decoded like a bit-banged bus).
- [ ] Hardware SPI at bit level: the engine completes CPU-driven SPI transfers at once (only SPI2 DMA has a wire-time
      model), so it first needs the transfer's duration modelled; then the waveform like I2C's. I2C on the C3/C6/ESP32.

## Install and release

- [x] **Prebuilt release:** a download with the engine already built, so there's no Rust or compile step (2026-12-09:
      engine/prebuilt in the release archive; start.sh and setup.sh skip Rust).
- [x] **start.sh:** support other package managers besides apt (dnf, pacman, zypper), 2026-11-24.
- [ ] **macOS and Windows** (WSL at least).
