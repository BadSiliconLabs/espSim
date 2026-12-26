# Changelog

Each release is on the repository's Releases page as `espSim-VERSION.tar.xz` (with its SHA-256): unpack it and run
`./start.sh`, which installs what is missing on the first run. `tools/release.sh VERSION` makes one.

## Unreleased

- **LED matrix part** (`led_matrix`): a grid of single LEDs multiplexed straight from GPIOs, as in homemade clocks
  and displays. Each LED's brightness is measured from the time it is lit, and with one resistor per row or column
  the LEDs on it share its current, so the simulation shows a scan's uneven brightness as the real circuit has it.
- **3.5" displays ILI9488 and ST7796** (320x480, SPI). The ILI9488 takes 18-bit colour over SPI (3 bytes a pixel,
  its only SPI mode): the display model now takes 18-bit pixels whenever the firmware selects them. Tested with GFX
  Library for Arduino, now installed with espSim.
- Board screenshots show every kind of display (the round GC9A01 showed "no frame yet").
- The library list is complete and exact: dependencies are pinned too and installed without pulling newer versions
  (a fresh 0.6.3 install still got Adafruit GFX 2.0 through the ILI9341 library's dependency), and it now has
  RadioLib (the lora_pair example did not build on a fresh install), TinyGPSPlus and U8g2.

## 0.6.3 (2026-12-25), open beta

Touch controllers GT911 and CST816 (and the ESP32-S3-BOX-3's touch), MicroPython on the classic ESP32, C3 and C6.

- **Touch controllers GT911 and CST816:** the GT911 (up to 5 points, I2C 0x5D or 0x14) of the ESP32-S3-BOX-3 and of
  most 4" to 7" RGB panels, and the CST816 (one point with its down/contact/up event, I2C 0x15) of small round
  displays and watches. Both report glass pixel coordinates like the FT6206 and pulse their interrupt line for each
  report, as the chips do (the CST816S library reads only on that interrupt). Tested with TAMC_GT911 and the CST816S
  library, both now installed with espSim.
- The **ESP32-S3-BOX-3 preset** has its touch: the sketch draws a dot where you touch the screen.
- **MicroPython on the classic ESP32, the ESP32-C3 and the ESP32-C6**, besides the S3: MicroPython's own release for each chip,
  in the simulation and on a real board (on the classic ESP32 its image goes at 0x1000, where the bootloader goes).
  The MicroPython test runs on all four.
- The Arduino libraries espSim installs are pinned to fixed versions (`tools/arduino-libraries.txt`): every install
  builds the same way. Without it, setup took each library's newest release, and Adafruit GFX 2.0 (headers moved
  into `src/`) broke ESP-IDF projects that compile Arduino libraries themselves.
- `start.sh` and `start.bat` install the Arduino libraries a new version adds (a git pull no longer leaves them out).

## 0.6.2 (2026-12-24), open beta

Bug fixes and polish, from two debugging passes. On Windows, compiler errors now show in the editor and in Problems.

Fixes:

- Changing the board (or the framework, or debug mode) now rebuilds before the next run: the last build, made for the
  old board, was run on the new one.
- **Flash to board** never writes an out-of-date build: it rebuilds when a source changed since. When that build
  fails, it says why.
- A build that fails without file:line errors (the linker's) now shows the end of its log; the message was empty.
- On Windows, compiler errors are found in the build output again (their paths start with the drive, `C:\`), so the
  editor marks them and Problems lists them.
- Source files created after a project was opened (a new header saved from another editor) are watched too, and
  restart a running simulation like any edit. In MicroPython projects the `.py` files are watched.
- An agent's `write_file` of `espsim.json` is checked first (broken JSON is refused, not written over the project),
  is an undo step, and restarts a running simulation when the circuit changed.
- Saved-state names are checked in `delete_state` and `restore_state` (a name with `../` reached files outside the
  states folder), and deleting a state that doesn't exist says so.
- `decode_signal` with the wrong pin names says which ones the protocol takes; `touch` with no touch display in the
  circuit says so; `set_voltage` reports the voltage the ADC gets (0 to 3.3 V).
- Stopping the simulation no longer fails over a recording (a recording started at 0 frames a second made the stop
  fail and left the engine running); recordings take 1 to 60 fps and a display that exists.
- Parts take only pins they have and GPIOs the board has (`add_part`, `update_part`): a typo used to be saved and the
  next run refused to start. Simulation settings that would stop the next start are refused (`flash_mb` 2 to 32 MB,
  port forwards as "8080:80", networks with an SSID); the Simulation settings dialog offers the sizes chips come in.
- `press`, `release` and `set_switch` work on buttons, switches and encoders (on a display they drove its SPI clock);
  `touch` stays on the display's pixels and on parts that can be touched; GPIO numbers are checked everywhere.
- Clearer errors: a missing part lists the parts there are; a folder given as a file, a bad regular expression in
  `wait_serial`, a missing decoder pin, a window that ends before it starts, an unknown power state.
- `./espsim.sh --help` and `--version` print instead of opening the app, and a project that is not there is reported
  instead of an empty window. `espsim-mcp.sh --help` explains the server, and started by hand it says it waits for an
  agent.
- Screenshots taken without a path keep the newest 50; the recent projects list is written safely.

## 0.6.1 (2026-12-10), open beta

- **Windows (beta):** a native Windows build. `start.bat` sets everything up on the first start (`tools/setup.py`,
  the Python version of `tools/setup.sh`) and opens the app; `espsim.bat` and `espsim-mcp.bat` match the Linux
  launchers. The engine is built for Windows and dies with espSim (a job object, where Linux uses
  `--exit-with-parent`). Not on Windows yet: SD card images and ESP-IDF projects. Tested on GitHub's Windows
  machines: the core tests, the setup, a sketch run headless and in the app.
- The Arduino libraries espSim installs are listed once, in `tools/arduino-libraries.txt`.

## 0.6.0 (2026-12-09), open beta

espSim is public, in open beta: the current versions are not finished, features are still changing and there will be
bugs. Please report them in Issues.

- **A website** (https://badsiliconlabs.github.io/espSim/), drawn like the app, with the promo video.
- The release archive leaves out espOS (a separate project); `start.sh` tries once to fetch it and goes on without.
- Fixed: a long start-up step in the status bar was drawn over the project's labels; it is elided now.
- **MicroPython on a real board:** Flash to board writes MicroPython's firmware, then the project's files over the
  serial port; a file system left by other firmware is formatted first, and an existing one is kept.
- Fixed: the status bar crashed after an ESP-IDF build (no RAM figure) and named MicroPython projects "Arduino";
  a second MicroPython run waited for a prompt its looping main.py never printed.
- Tests run in parallel (`pytest -n 8`): the full suite in about 6 minutes instead of 31.
- **ESP32-S3-BOX-3 preset** (`s3-box-3`): its 320x240 display and BOOT button.
- **MicroPython projects** (`micropython-blink` template): `main.py` and its modules on MicroPython v1.29.0 for the
  ESP32-S3 (downloaded on first use, checked). Build checks the syntax; Run writes the files through the raw REPL and
  soft-resets; the REPL is on the console.
- **Release packages carry the engine built** (`engine/prebuilt`, 5 MB): the first run needs no Rust and no engine
  build. `ESPSIM_BUILD_ENGINE=1` builds it from source instead; `doctor` says which one is used.
- **SX1262 LoRa radio** (`sx1262` part, on the Heltec V3 preset): RadioLib 8 initialises it, sends with the real
  time on air and receives with DIO1 interrupts, RSSI and SNR. Packets travel between the boards of a system
  (`examples/lora_pair`); `lora_log` and `lora_send` for agents. An engine device model with its own tests.
- **Board pictures:** each board is drawn as it looks - its PCB colour, module (a WROOM can with its antenna, a mini
  module, a Stamp), USB connectors, buttons and LEDs, its name in a band under the pins.
- **T-Display S3 preset** and the `st7789_par8` part: an ST7789 on an 8-bit parallel bus driven from GPIOs (TFT_eSPI's
  and Arduino_GFX's parallel drivers), each byte latched on WR's rising edge.
- **The console follows the board definition:** whether Serial is on USB comes from the core's boards.txt (the
  board's default and what its CDCOnBoot option sets), so boards with USB on by default (the XIAO ESP32-S3) show
  their output.
- **Fixed: the TCA8418 model reported presses as releases** (bit 7 of a key event is 1 for a press, per TI's
  datasheet); espOS read it the same wrong way, which would have broken a real TCA8418 keyboard. Both fixed.
- **Presets:** M5Stack Cardputer-Adv (its keyboard on a TCA8418, typed from the GUI or MCP) and Seeed XIAO ESP32-S3
  (a new board).
- **Hardware I2C at bit level** on the analyzer (ESP32-S3): the I2C controller's SDA/SCL waveform, timed from its
  programmed SCL periods, on the routed pins - the I2C decoder and VCD exports see it like a bit-banged bus (an
  engine change in the I2C model and the S3's bus; engine tests added).
- **Saved states and rewind** (Simulation > Saved states; MCP `save_state`, `restore_state`, `rewind`): back to a
  saved moment, or 1, 5 or 30 s back. The firmware restarts with that run's flash and input levels and its inputs are
  replayed at their exact emulated times at full speed: the same output and displays at the same moment.
- **Circuit check:** I2C buses with no pull-up resistors (bare chips; each I2C part has a `pullups` property), and
  LEDs taking too much current from their pin (a `resistor` property: over 20 mA a warning, over 40 mA or none an error).

## 0.5.0

- **espOS 1.3** included (its own release: BadSiliconLabs/espOS v1.3): mail, background jobs, Italian, power
  saving, store ratings, lab pipeline and exercises, and more - see examples/espos/CHANGES.md.
- **Flashing tested on a real board** (ESP32-S3 N16R8): espOS (ESP-IDF) and an Arduino sketch, the board's files kept
  across both; the serial monitor reads it. `tests/test_flash_device.py` (on demand, `ESPSIM_FLASH_DEVICE=PORT`).
- **Licence:** PolyForm Noncommercial 1.0.0 (LICENSE.md, NOTICE): free for noncommercial use with credit;
  commercial use needs a licence from Bad Silicon Labs. The esp32sim engine stays MIT.
- **Flash keeps the board's files:** it writes the bootloader, the partition table, an erased OTA selection and the
  app at the partition table's offsets, as the Arduino IDE does. It used to write Arduino's merged image, which covers
  the whole 16 MB and wiped a LittleFS or SPIFFS partition at every flash.
- **ESP-IDF builds are cached** like Arduino builds (a test's fresh copy, a reopened project: no rebuild). New
  project keys `build_inputs` and `prebuild`; builds see `ESPSIM_TOOLS`.
- espOS builds with ESP-IDF and Arduino as a component (examples/espos/idf): about 52 KB more free internal RAM.

- espOS: apps run about twice as fast (see its CHANGES.md), and espos-link no longer resets a board connected
  through its UART USB port. A new test covers Ctrl-C in tight loops and inside coroutines.
- espOS bug sweep (see its CHANGES.md): a one-liner's error() rebooted the board, and more; a test for each.
- Unused imports removed (pyflakes clean).
- espOS app store server (examples/espos/tools/appstore) with a static security scanner; tests/test_appstore.py
  (pure Python, fine for the fast CI job) and an integration test of the device's store app against it.
- espOS QA and UI/UX sweeps 3 and 4 (see its CHANGES.md): a gfx call that hung the board, Lua stack overflows that
  rebooted it, Bluetooth memory, selected value prompts, the clock and time zone from espos-link.

## 0.4.0

- Debugger: step over / out no longer stops inside the chip's ROM (soft-float and other ROM routines on the C3, C6
  and classic ESP32): the ROM's symbols are loaded, as Espressif's own GDB setup does. Checked on the S3, ESP32, C3,
  C6 and an ESP-IDF project.
- Debugger: the simulation's own Stop (or a crash) ends debugging cleanly (it used to leave the debugger stuck on the
  last line with debug mode on).
- The doctor and messages name the Debug menu (no more "Simulation > Debug with GDB").
- Sessions report the exact bytes of the console UART too (`uart_raw` for UART0), for binary protocols on the
  console such as espOS's PC link (espos-link); its integration test runs espOS in espSim.
- espOS 1.2 is included (`examples/espos`): double-buffered drawing for apps, a clipboard and select mode for every
  app, apps that keep their state, compiled apps cached on flash, espos-link (the device on a PC: screen, console,
  keyboard, clipboard, folder sync), and new apps - calc as a maths workbench (optimisation, statistics,
  probability, FFT, matrices...), a spreadsheet, a physics solver, a circuit simulator, machines (Turing machines,
  automata, Life). Its `CHANGES.md` has the details.
- New integration tests run those espOS features in espSim: the clipboard and select mode, sessions, the compiled
  cache, the link's clipboard and sync protocol, calc's tools against closed-form answers, sheet, physics, circuit
  (against hand calculations) and machines.

## 0.3.0

- A debugger in the app: breakpoints in the editor's margin (kept per project, set and cleared while running),
  Debug > Start debugging (Ctrl+Shift+D) from reset, an arrow on the line where it stopped, the call stack, the
  arguments and locals (values editable, in memory or in a register), watch expressions; continue F8, step over F10,
  step into F11, step out Shift+F11, pause, restart under the debugger, stop (Shift+F8). The toolchain's GDB/MI
  behind it; debug builds use -Og so variables are not optimized away.
- The GDB server takes register writes (GDB's `set var` on a variable held in a register).
- Record video moves to Ctrl+F10 (F10 is step over); the GDB server for your own tools is Debug > GDB server.

## 0.2.0

Things you could not do before, from a review of the whole app.

- The headless runner's summary counts the Wi-Fi packets carried between boards.
- Examples open as your own copy in ~/espsim-projects: the shipped example stays as it came. File > Save a copy as...
  for any project or system.
- Recent lists systems too (as one entry, not their boards); the start page removes an entry on right-click.
- The Project panel's right-click menu: new file, rename, delete, show in the file manager.
- Simulation > Settings...: several access points, networks and BLE devices around, Bluetooth LE, the console's
  ports, flash and PSRAM sizes (until now for agents and hand-edited espsim.json only).
- File > Export wiring list...: the parts and every connection as Markdown, to build the circuit for real.
- The project's name is editable in Properties; the Console saves its text (right-click > Save as...).
- Delete and Copy act on every selected part (a rubber band selects several), not only one.
- Stop all boards for systems. Fixed: closing one board's window in a system left it running hidden, and Run all
  boards started it again.

## 0.1.0

The first published release.

**Simulation**
- ESP32-S3 (stable), classic ESP32, C3 and C6 (beta) running unmodified Arduino or ESP-IDF firmware, built for you.
- 70+ parts: displays (ILI9341, ST7789, ST7735, GC9A01, SSD1306, SH1106, LCD1602/2004, MAX7219, TM1637), LEDs,
  NeoPixels, buttons, switches, pots, servos, steppers, encoders, keypads, sensors (BME280, MPU6050, DHT22, DS18B20,
  HC-SR04 and more), SD cards, a battery, Wi-Fi (DHCP, DNS, NTP, internet through the host, port forwards), BLE.
- Several boards in one system, each with its own sketch, linked by UART, ESP-NOW or a shared Wi-Fi network (an
  address each: TCP, UDP, HTTP, MQTT between boards). File > New system / Edit system make and change them in the app.
- Light and deep sleep with timer, GPIO and UART wake; an energy meter (average current, battery life).
- Faults on demand: ADC noise, a weak Wi-Fi signal, packet loss, brown-out, an I2C chip that stops answering, an SD
  card whose writes fail.

**Debugging**
- Crashes decoded to function, file and line (Problems tab).
- A GDB server (breakpoints, steps, watchpoints), and Set up VS Code for debugging from the editor.
- A live profiler and line coverage in the editor's gutter.
- Logic analyzer with UART/I2C/SPI decoding, VCD export, serial plotter.

**The app**
- A start page (recent projects, examples, new project or system, shared zips, Wokwi imports).
- A circuit canvas wired by drag and drop; click the board for its properties (chip, memory, GPIOs, pins to take
  care with); a code editor with syntax highlighting for C/C++, Lua, Python, JSON, CMake, Kconfig and more.
- Flash the same build to a real board over USB.

**Automation**
- 83 MCP tools for AI agents (build, wire, run, press, read, screenshot, several boards).
- `./espsim.sh run PROJECT --expect REGEX` for scripts and CI (exit codes, JUnit).
- `./espsim.sh doctor` checks the installation.

**Install**
- `./start.sh` installs what is missing (apt, dnf, pacman or zypper), builds the engine and opens the start page.
  espOS (examples/espos) is included when available; espSim works the same without it.
- Sound (the firmware's I2S audio on the PC) is optional: without the PulseAudio client library espSim runs silent
  and `./espsim.sh doctor` says what to install.
