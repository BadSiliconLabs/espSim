# espSim to-do

Roughly in order of priority. espOS has its own list in `examples/espos/TODO.md`.

## Before going public

- [ ] Choose a licence for espSim and add `LICENSE`. The esp32sim engine, Lua and Tabler Icons keep their own
      licences; see `CREDITS.md`.
- [ ] Check the large files the engine brings with it. Look at `engine/esp32sim/hw/atech` (8 MB flash dumps) and
      the demo firmware in `engine/esp32sim/web/wasm/fw/public`, and drop what espSim doesn't need.

## Quality

- [ ] **CI:** run the tests on GitHub Actions. The full suite takes about 11 minutes, so split it into a fast set for
      every push and the slow integration tests for nightly runs.
- [ ] **Flashing:** test against a real board. It has only been tested against esptool's error paths.
- [ ] **Faster tests:** cache firmware builds between tests and share one engine where the tests allow it.

## The app

- [ ] **"Check my circuit" panel:** show the results of `validate_circuit` in the GUI (pin conflicts, missing pull-ups,
      wrong voltages, parts on the same bus address) with a link to each part.
- [ ] **I2S speaker part,** with audio out on the PC, for a music player in espOS.
- [ ] **Analyzer:**
  - UART and 1-Wire decoding.
  - Export to PulseView/sigrok (`.sr`) next to VCD.
- [ ] **Light sleep** in the engine (deep sleep works), so firmware power saving can be tried in espSim.
- [ ] **More boards:** ESP32-C6 and ESP32-P4. The engine has them, but they aren't offered yet.
- [ ] **More project types:** PlatformIO projects and MicroPython projects next to Arduino and ESP-IDF.

## Engine

- [ ] Send espSim's engine changes upstream to mikroverk/esp32sim as pull requests. These are the custom board from
      JSON, the part models, display RAM read-back and the protocol extensions.
- [ ] Update to newer upstream commits from time to time (`engine/ESP32SIM_UPSTREAM_COMMIT`).
- [ ] Hardware SPI and I2C at bit level in the analyzer, not only as decoded transactions.

## Install and release

- [ ] **Prebuilt release:** a download with the engine already built, so there's no Rust or compile step.
- [ ] **start.sh:** support other package managers besides apt (dnf, pacman, zypper).
- [ ] **macOS and Windows** (WSL at least).
