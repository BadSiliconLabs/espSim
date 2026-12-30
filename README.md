# espSim

> [!WARNING]
> **espSim is in open beta.** The current versions are not finished: features are still changing, some parts and
> boards are incomplete, and you will meet bugs. Please report what breaks in
> [Issues](https://github.com/BadSiliconLabs/espSim/issues), and if espSim is useful to you, a star helps others find it.

**Develop ESP32 projects without the hardware on your desk.** Wire the circuit, write the firmware, build it, and
run it on an emulated chip: the real, unmodified firmware, with live displays, LEDs, buttons, sensors, Wi-Fi and
radios. Watch its pins in a logic analyzer, open its web pages, step through it in a debugger, then flash the
same build to the real board. Everything you can do in the window, an AI agent can do too (MCP), while you watch.

![espSim running a sketch with a TFT, an OLED, an LCD, NeoPixels, a servo and a potentiometer](docs/images/circuit.png)

Website: **https://badsiliconlabs.github.io/espSim/**. The promo video (1:55, with sound): [light](docs/promo/espsim-promo-light.mp4) or [dark](docs/promo/espsim-promo-dark.mp4)
(music: "Raving Energy" Kevin MacLeod, incompetech.com, CC BY 4.0). A 71-second tour: [docs/promo/espSim-demo.mp4](docs/promo/espSim-demo.mp4). Pictures for posts and link previews are in
[docs/promo](docs/promo).

- **Real firmware, emulated chip:** ESP32-S3, classic ESP32, ESP32-C3 and ESP32-C6. Arduino, ESP-IDF and
  MicroPython projects.
- **70+ parts that react:** TFT and OLED displays, LCDs, NeoPixels, servos, motors, keypads and keyboards, sensors (I2C,
  SPI, 1-Wire, analog), an SD card, GPS, an I2S speaker you hear, an SX1262 LoRa radio.
- **Board presets** that boot ready to use: M5Stack Cardputer and Cardputer-Adv, LilyGO T-Deck and T-Display S3,
  ESP32-S3-BOX-3, the Cheap Yellow Display, Heltec WiFi LoRa 32 V3, Seeed XIAO ESP32-S3.
- **Several boards at once,** talking over UART, ESP-NOW, Wi-Fi or LoRa.
- **See inside:**
  - a logic analyzer with UART, I2C, SPI and 1-Wire decoding;
  - hardware bus transactions;
  - a debugger (breakpoints, stepping, variables) and a GDB server for VS Code;
  - a profiler with line coverage;
  - decoded crash backtraces.
- **Change time:**
  - run at x0.1 to x10;
  - step in milliseconds;
  - save a state and rewind;
  - inject faults (brown-out, weak Wi-Fi, a dead I2C chip, a failing SD card).
- **Check the circuit before you solder:** pin conflicts, strapping pins, 5 V parts on 3.3 V pins, missing pull-ups,
  pin current.
- **Test it:** headless runs for CI (`./espsim.sh run --expect REGEX`), recorded tests with screen checks.
- **Then the real thing:** flash to the board over USB, with its files kept, and use the serial monitor.
- **For agents:** an MCP server with the whole app as tools (build, wire, run, press buttons, read displays, measure
  signals).

| | |
| --- | --- |
| ![The code editor](docs/images/code.png) **Code:** the sketch, build errors in place, the console. | ![The logic analyzer](docs/images/analyzer.png) **Analyzer:** every GPIO edge and bus transaction, decoded. |
| ![The browser tab](docs/images/browser.png) **Browser:** the firmware's own web server, in the app. | ![MicroPython in the dark theme](docs/images/micropython.png) **MicroPython**, and a dark theme. |
| ![espOS](docs/images/espos.png) **espOS**, a whole handheld operating system (a separate project), runs in it. | ![Two boards](docs/images/system.png) **Systems:** two boards wired TX to RX, each in its window. |

![The board presets](docs/images/presets.png)

### Quick start

**Linux:**

```sh
tar -xJf espSim-VERSION.tar.xz && cd espSim-VERSION   # a release (Releases on the right), or a git clone
./start.sh                                             # installs what is missing on the first run, then starts
```

**Windows (beta):** install [Python 3.11 or newer](https://www.python.org/downloads/) (tick "Add python.exe to
PATH"), unzip `espSim-VERSION-windows.zip` from the release, and double-click `start.bat`. The first start downloads
the ESP32 toolchain (a few GB) into the folder.

Then pick an example on the start page (or File > New project > a template) and press **Run** (F5).

![The start page](docs/images/start.png)

## Install

**Windows (beta, x86_64):** `start.bat` runs `tools\setup.py` on the first start (a Python environment in `.venv`,
the mask ROMs, arduino-cli and the ESP32 core with its libraries, all inside the folder; the release carries the
engine built for Windows), then opens the app. `espsim.bat` is the command line (`espsim.bat run PROJECT`,
`espsim.bat doctor`) and `espsim-mcp.bat` the MCP server. Not on Windows yet: SD card images and ESP-IDF projects
(Linux, or WSL2, has them). Arduino and MicroPython projects, the analyzer, the debugger, systems and the MCP server
work.

**Linux** (x86_64 or arm64). Needs `python3` (3.11+), `git`, `curl`, a C toolchain and optionally `ffmpeg`.

The quickest way: `./start.sh` installs what is missing (system packages through apt, dnf, pacman or zypper, then everything below) on its first
run and starts the app on its start page (with your own projects, the examples and the board presets); later runs rebuild what changed in the engine (a second or two when
nothing did) and start it. To update, unpack a new package over the folder (or `git pull --recurse-submodules`) and run
`./start.sh` again: the installed toolchains are kept. `./espsim.sh doctor` checks an installation: Python and its packages, the
engine (built, and current with its sources), ROMs, arduino-cli and the ESP32 core, GDB, mtools, ffmpeg, a display,
the usual ports and engines left running; each line says what to do.

```sh
tools/setup.sh            # Python venv, Rust + engine build, ROMs, arduino-cli + ESP32 core 3.3.8, base libraries
tools/setup.sh --desktop  # same, plus an application-menu entry
tools/setup.sh --idf      # same, plus ESP-IDF v5.5.4 for ESP-IDF projects (about 5 GB, inside tools/)
./espsim.sh               # start the app (optionally: ./espsim.sh path/to/project)
```

A release package (`espSim-VERSION.tar.xz`) carries the engine already built (`engine/prebuilt`, for glibc 2.34 or
newer: Ubuntu 22.04, Debian 12 and later): no Rust and no engine build on its first run. `ESPSIM_BUILD_ENGINE=1
./start.sh --setup` builds it from source instead (a source checkout always does).

Everything installs inside this folder (`.venv`, `tools/`, `engine/esp32sim/target`), except Rust (`~/.cargo`).

## The app

Started without a project, espSim opens on its **start page**: recent projects (with their board and description),
New project, New system, Open project, the examples (projects and multi-board systems), Open system, a shared zip or
a Wokwi project, and Check installation. Recent lists projects and systems (right-click: remove from the list). An
example opens as your own copy in `~/espsim-projects` (open it again: your copy, or a fresh one), so the shipped
example stays as it came. Untick "Show at startup" to reopen the last project instead; File > Start page brings it
back.

| Area | What it does |
| --- | --- |
| **Circuit** tab | The dev board with its headers and the parts. Drag parts from the **Parts** panel (or double-click: free pins are chosen for you). Wire a pin by dragging from the part's pin square onto a board pin, or choose GPIOs in **Properties**. Wires are colour-coded (blue output, green input, orange analog, purple bus). While the simulation runs the same canvas is live: displays draw, LEDs glow with PWM brightness, NeoPixels, LCD text, servo arms; click buttons (or press their key), toggle switches, drag pot sliders, click touch panels. |
| **Edit** menu | Undo / Redo (Ctrl+Z, Ctrl+Y) of every project change (parts, wiring, positions, board, simulation settings, also an agent's or an outside edit of espsim.json); Copy / Paste part (Ctrl+C, Ctrl+V, through the clipboard, also between projects: new name, free place, free pins), Duplicate (Ctrl+D), Delete. The shortcuts act on the canvas; the code editor keeps its own. MCP: `undo`, `redo`, `paste_parts`. |
| **Properties** | The selected part's wiring and properties; click the board (or the empty canvas) for the board: its type, its details (chip, CPU clock, flash, PSRAM, GPIOs, ADC pins, default I2C/SPI pins, the pins to take care with and why), its place in a system, the Wi-Fi access point, port forwards, faults and the circuit check. Each pin shows where it goes (`GPIO12 - tft.sclk`); its menu connects it to a **Board GPIO** or to **another part's pin** (parts listed by their unique id and type, highlighted on the canvas while you point at them; a pin without a GPIO gets a free one for both), or disconnects it. **Advanced...** opens a searchable table of every port (`sclk`, `tft`, `gpio12`, `free`...) for big circuits. Links that are not GPIOs (keypad controller, touch layer) are listed and clickable. Part ids are unique; renaming updates the parts that refer to it. |
| **Code** tab | The sketch and its files: highlighting, line numbers, build errors underlined with tooltips, find (Ctrl+F). Files changed on disk (by an agent) reload. The **Project** panel's right-click menu makes a new file (`sensors.h`, `sensors.cpp`), renames or deletes one (not the main sketch, whose name follows its folder) and shows the folder. |
| **Analyzer** tab | Logic analyzer over every GPIO edge, named after the parts on the pin; hardware I2C/SPI transactions per device, decoded (register reads/writes, TFT commands by name) in lanes and a table; analog channels (pot voltages, servo angle, LED brightness, buzzer tone). Follow live or freeze, cursors (dt, 1/dt), measure frequency / duty / pulse width, decode UART / I2C / SPI, export VCD for GTKWave or PulseView. |
| **Browser** tab | Chromium (Qt WebEngine) with DevTools. The firmware's web server is reachable through the port forwards (e.g. `8080:80`) and listed in the drop-down. |
| **Hardware** tab | Serial ports (likely ESP32 boards first), build and flash with esptool (bootloader, partition table and app where the table puts them, so the board's files survive; MicroPython's firmware whole, then the project's files), erase, chip info, serial monitor (Console > Device). |
| **Output** panel | Console (simulated UART0 + USB-Serial/JTAG, input line, line endings, timestamps), Device (real board), Build log, Problems (compiler + circuit), Activity (every action by you, the agent or a file change). |

Keys: F5 run (saves, builds when needed), Shift+F5 stop, Ctrl+F5 restart, Ctrl+Shift+F5 run all boards of a system, F6 pause/resume, Ctrl+R reset (EN),
Ctrl+B build, F9 screenshot, Ctrl+F10 record video (MP4), Ctrl+Shift+D debug (F8 continue, F10 step over, F11 step into, Shift+F11 step out), Ctrl+U hardware, Ctrl+wheel zoom, Del delete part, F1 guide.

**Live update** (Simulation menu): when `espsim.json` changes (from the UI, an agent, or any editor) the
project reloads and a running simulation restarts with the new wiring; when a source file changes, the firmware
rebuilds and the simulation restarts.

**Syntax highlighting** in the editor for C/C++ and Arduino sketches, Lua (espOS apps), Python, JSON, CMake, Kconfig and
sdkconfig, shell scripts, YAML, INI, CSV and Markdown; strings and comments are recognised first, so a `//` or `--`
inside a string stays part of the string.

**Crashes, decoded:** when the firmware panics (Guru Meditation, `abort()`, a failed `assert`, a watchdog), the
backtrace is turned into function, file and line with the toolchain's addr2line: in the console, as a Problems
entry (double-click a line to open it) and in `get_sim_state` for agents. Xtensa chips from the backtrace, RISC-V
chips from MEPC and RA.

**The debugger** (the Debug menu and the Debug tab): click in the editor's margin to set a breakpoint (a red dot;
click again to clear it; they are kept per project), then **Debug > Start debugging** (Ctrl+Shift+D). The sketch is
built for debugging (`-Og`: variables are not optimized away and steps follow the lines), the simulation runs in
debug mode (slower) and the board starts from reset, so a breakpoint in `setup()` is reached too. Where it stops,
the editor shows an arrow on the line and the Debug tab shows the call stack (click a frame for its variables and
line), the arguments and locals with their types (double-click a value to change it, in memory or in a register)
and watch expressions (`counter`, `last.volts`, `buf[3]`, `x * 2`). **Continue** F8, **Step over** F10, **Step
into** F11, **Step out** Shift+F11, **Pause** stops a running firmware where it is, **Restart under the debugger**
resets the board with the breakpoints kept, **Stop debugging** (Shift+F8) leaves debug mode. Breakpoints can be set
and cleared while it runs. It is the toolchain's own GDB behind the panel (GDB/MI), so it reads the firmware's
debug information exactly as GDB does; the S3, the classic ESP32, the C3 and the C6.

**A GDB server for your own tools** (Debug > GDB server; `start_gdb` for agents): the simulation restarts in debug
mode (much slower) and a GDB server listens on localhost:3333. The Build tab shows the toolchain GDB's command line
and a VS Code `launch.json` (C/C++ extension): breakpoints, steps, the backtrace, variables and memory, on the S3,
the classic ESP32, the C3 and the C6, with watchpoints (`watch VAR`) and `set var`. With `-batch` and `-ex` commands GDB also works from scripts:

```sh
xtensa-esp32s3-elf-gdb build/sketch.ino.elf -batch -ex "target remote :3333" -ex "break loop" -ex continue -ex bt
```

**VS Code** (File > Set up VS Code; `setup_vscode` for agents): writes the project's `.vscode` files: a launch
configuration that debugs through espSim's GDB server (start Debug > GDB server first, then Run > espSim
(GDB) in VS Code, with the C/C++ extension), IntelliSense from the build's own `compile_commands.json` (the same
includes and defines as the real build), and a task for a headless run. Entries of your own stay.

**Faults** (Properties with nothing selected, while running; also for agents and recorded tests): noise on the
ADC, a weak Wi-Fi signal (seen in scans and `WiFi.RSSI()`), lost packets (TCP retries, UDP and DNS timeouts; joining
the network still works), a brown-out (the detector's message, then a reset with `ESP_RST_BROWNOUT`); per part, an
I2C chip that stops answering and an SD card whose writes fail.

**Profiler** (Simulation > Profile, the Profile tab; `profile` for agents): which functions the CPU spends its
time in, by their share of the instructions run, refreshed live; Reset counts from now on. It restarts the
simulation with the engine's block profiler, about 25 % slower at full speed. **Line coverage** (the Profile tab's checkbox; `coverage`
for agents) marks the sketch's lines in the editor: green ran (the tooltip says how often), red has code that never
ran.

**Saved states and rewind** (Simulation > Saved states; `save_state`, `restore_state`, `rewind`, `list_states`
for agents): keep a moment of the simulation and come back to it, or step back 1, 5 or 30 seconds. A state is the
run's starting flash and input levels plus every input given since (buttons, typing, sensors, serial, resets), each
at its emulated time; restoring restarts the same firmware and replays them at their exact times, as fast as the
engine goes - the same serial output and the same displays at the same moment (a test checks it). Kept in the
project's `.espsim/states`. Not rewound: the SD card image and traffic from outside the simulation (a PC talking to a
forwarded port, the internet). A state needs the same firmware: a rebuild makes the old ones unusable.

**Build cache:** a finished build is kept by what went into it (the sketch folder, board options, core and
libraries) in `~/.cache/espsim/builds` (the last 30). Building the same sources again, in this project or a copy of
it, takes no time. `ESPSIM_BUILD_CACHE=0` turns it off; Clean build always compiles.

## Projects

File > Import a Wokwi project turns a Wokwi `diagram.json` (and the sketch next to it) into an espSim project with the
same parts on the same GPIOs. File > Share as zip packs a project to send to someone; File > Save a copy as... copies
the project (or the whole system) to a new folder and goes on there. File > Export wiring list... writes the parts
(a bill of materials) and every connection, pin by pin, as Markdown, with the circuit check: what you need to build
it for real. The project's name is in Properties (with the board selected); the folder keeps its own.

**Simulation > Settings...** (or More settings... in Properties) holds what the Properties panel has no room for:
several access points, the networks around (a scan lists them, nothing joins), Bluetooth LE and the devices a BLE
scan hears, which ports the console shows, and the flash and PSRAM sizes. The Console's right-click menu saves its
text to a file.

Templates for a new project include board presets with their parts already wired:
- `heltec-v3`: Heltec WiFi LoRa 32 V3, with the OLED, PRG button, LED and its SX1262 LoRa radio.
- `cyd`: the ESP32-2432S028 "cheap yellow display", with the TFT, touch, RGB LED and light sensor.
- `t-deck`: LilyGO T-Deck, with the ST7789, the I2C keyboard and the trackball.
- `cardputer`: M5Stack Cardputer, with the 135x240 ST7789 and its 56-key keyboard.
- `cardputer-adv`: M5Stack Cardputer-Adv, the same screen and its keyboard on a TCA8418 (I2C 0x34, INT on GPIO11):
  the 7x8 matrix folded onto the 4x14 keys as the board does, Shift and the Fn arrows included.
- `t-display-s3`: LilyGO T-Display S3, its 170x320 ST7789 on an 8-bit parallel bus (the `st7789_par8` part: a byte
  latched on WR's rising edge, as TFT_eSPI and Arduino_GFX drive it from GPIOs; esp_lcd's LCD_CAM i80 mode is not
  modelled) and its two buttons.
- `s3-box-3`: Espressif ESP32-S3-BOX-3, its 2.4" 320x240 ILI9342C (as an ILI9341 in landscape: same commands) on
  SPI 7/6, CS 5, DC 4, RST 48, backlight 47, its GT911 touch (I2C 8/18, INT 3: the sketch draws a dot where you touch)
  and the BOOT button. Its audio codec is not simulated.
- `xiao-s3`: Seeed XIAO ESP32-S3 (a board of its own: 8 MB octal PSRAM, D0-D10), its user LED (GPIO21, on when low)
  and BOOT button; Serial is on its USB port, as the board's definition says.


A project is a folder:

```
my_project/
  espsim.json          board, parts and wiring, simulation and flash settings
  sketch/sketch.ino    the Arduino sketch (folder and .ino names match, as Arduino wants)
  build/               firmware images (bootloader, partitions, app, merged, elf)
  recordings/ captures/ .espsim/   videos, VCD captures, screenshots, engine circuit, build cache
```

```json
{
  "espsim": 1,
  "name": "kitchen_sink",
  "board": "esp32s3-devkitc-1",
  "framework": "arduino",
  "sketch": "sketch",
  "fqbn": null,
  "parts": [
    {"id": "tft",  "type": "ili9341", "pins": {"sclk": 12, "mosi": 11, "cs": 10, "dc": 9, "rst": 14}, "x": 330, "y": 20},
    {"id": "oled", "type": "ssd1306", "pins": {"sda": 8, "scl": 7}, "addr": 60},
    {"id": "btn1", "type": "button",  "pins": {"io": 0}, "active": "low", "key": "b"},
    {"id": "pot",  "type": "potentiometer", "pins": {"sig": 1}, "value": 1.65}
  ],
  "sim": {"wifi": [{"ssid": "espsim", "psk": "espsim-pass"}], "hostfwd": ["8080:80"]},
  "flash": {"port": null, "baud": 921600}
}
```

`pins` maps the part's pin names to GPIO numbers; other keys are part properties; `x`, `y`, `scale` are layout.
`sim` also takes `console`: `auto` (the default: the port the build's `Serial` uses, as you would watch on a real
board), `usb`, `uart0`, `both` (the ROM and a panic print on both, so those lines come twice) or `all` (with UART1/2);
`profile` and `gdb` (true: the profiler, the GDB debug mode); `wifi_nearby`, `ble`, `ble_nearby`, `extra_args`.

The **circuit check** (Properties with nothing selected, `validate_circuit` for agents) reports pins wired twice, input-only
or strapping pins, ADC pins, I2C address clashes, missing wiring, and 5 V modules on 3.3 V pins (HC-SR04 echo, LCD
backpacks, CardKB, MQ-2, WS2812, MAX7219) with the fix in words; a module's `supply` property (`5V`,
`5V, level-shifted`, `3.3V`) says how this one is powered. It also finds I2C buses with no pull-up resistors (bare
chips such as the MCP23017 or AT24C32; each I2C part's `pullups` property says whether it brings its own) and LEDs
taking too much current from their pin (the `resistor` property, 220 ohm by default: over 20 mA a warning, over the
pin's 40 mA maximum or no resistor an error).
Templates (File > New project): Arduino `empty`, `blink`, `oled`, `tft`, `neopixel`, `webserver`;
ESP-IDF `idf-hello`, `idf-blink`; MicroPython `micropython-blink`.

A **MicroPython project** (`"framework": "micropython"`) is `sketch/main.py` and whatever else is in `sketch/`
(modules, a `lib/` folder, data files). It runs on MicroPython's own firmware for the board's chip, ESP32-S3,
classic ESP32, ESP32-C3 or ESP32-C6 (v1.29.0 from micropython.org, downloaded into `tools/micropython` the first time and
checked; on the S3 the octal-PSRAM build for boards with it). Build checks the syntax; Run boots MicroPython, writes the files to its file system through the raw REPL (as
`mpremote` does) and soft-resets, so `main.py` runs; the REPL is on the serial console (UART0). The board's file
system stays between runs, like any board's flash. Flash to board does the same on a real board: MicroPython's
firmware (at 0x1000 on the classic ESP32, where its bootloader goes), then the files over the serial port (a file system another firmware left behind is formatted first). An ESP-IDF project has `"framework": "esp-idf"` and its CMake project in
`firmware/` (`firmware/main/main.c`, `sdkconfig.defaults`); Build > menuconfig opens IDF's configuration in a terminal.
Two optional keys help larger IDF projects: `build_inputs` (folders outside the CMake project that it compiles,
e.g. `["sketch"]` for sources shared with an Arduino build; they count for the build cache) and `prebuild` (a command
run in the project folder before each build, e.g. `["python3", "idf/prepare.py"]` to fetch components). Builds
get `ESPSIM_TOOLS`, espSim's tools folder, in their environment. IDF builds are cached like Arduino ones.
Flash writes the bootloader, the partition table, an erased OTA selection and the app where the partition table
puts them, never the whole-flash image: a board keeps its own files (LittleFS, SPIFFS) across flashes.
`examples/kitchen_sink` uses most parts at once.

### Parts

| Type | Pins | Notes |
| --- | --- | --- |
| `ili9341`, `st7789`, `st7735` | sclk, mosi, cs, dc, (miso, rst, bl) | SPI TFTs (hardware or bit-banged SPI). Rotation follows MADCTL or is fixed; visible window offsets, BGR, IPS. |
| `ili9488`, `st7796` | sclk, mosi, cs, dc, (miso, rst, bl) | 3.5"/4" 320x480 SPI TFTs. The ILI9488 takes 18-bit colour over SPI (3 bytes a pixel); the ST7796 16-bit. GFX Library for Arduino, TFT_eSPI, LovyanGFX. |
| `ssd1306`, `sh1106` | sda, scl (or sclk, mosi, cs, dc, rst) | Monochrome OLEDs, I2C or SPI, 128x64 / 128x32, pixel colour. |
| `lcd1602`, `lcd2004` | sda, scl | HD44780 behind a PCF8574 backpack (LiquidCrystal_I2C), custom characters. |
| `led`, `rgb_led` | a / r, g, b | Level or PWM brightness, active high or low, common anode or cathode. |
| `led_matrix` | r1..r8, c1..c16 | Single LEDs multiplexed from GPIOs: each LED's brightness from its lit time; `resistors` rows / cols makes the LEDs on one resistor share its current. |
| `button`, `switch` | io | Active low (INPUT_PULLUP) or high; keyboard shortcut. |
| `potentiometer`, `ldr` | sig | A voltage 0..3.3 V on an ADC pin. |
| `voltage_divider` | sig | `vin` (V) through `r1` to sig, `r2` from sig to ground (ohms). The default 5 V and two 10 kΩ resistors give 2.5 V. Problems warns above 3.3 V before the simulated input is clipped. |
| `ws2812` | din | Strip or matrix (serpentine). |
| `servo` | pwm | Angle from the 50 Hz pulse width. |
| `buzzer` | io | Tone from the PWM frequency. |
| `relay`, `logic_probe` | in / io | Level display. |
| `keypad` | r1..r4, c1..c4 | Button matrix: a pressed key connects its row and column, so any scan direction works (Keypad library); keypads may share row wires. Labels can be words (`ENTER`, `SHIFT`) with `shift`/`fn` layers. Or wired to a `tca8418` (`ctrl`, `row0`, `col0`). Click keys, type on the PC keyboard, or `press_key` / `type_keys` / `type_text`. |
| `lipo` | (adc) | A 1-cell LiPo: capacity, charge, the circuit's load, time `speed`; optional divider to an ADC pin. |
| `tp4056` | (chrg), (stdby) | Charger between USB and a `lipo` (its `cell`): CC/CV charging, CHRG/STDBY open-drain outputs, red/blue LEDs; click it to plug USB in or out. |
| `max17048` | sda, scl | Fuel gauge on a `lipo` (its `cell`): voltage, charge %, charge rate at I2C 0x36 (Adafruit_MAX1704X). |
| `battery` | (sda, scl), (chrg), (stdby), (adc) | All-in-one module: a 1-cell LiPo with a MAX17048 fuel gauge on I2C (Adafruit_MAX1704X), TP4056-style CHRG/STDBY outputs, a divider to an ADC pin; it drains with `load_ma` and charges while USB is in (click it while running, or `set_sensor`); `speed` runs battery time faster. |
| `tca8418` | sda, scl, (int) | I2C keypad controller (8x10): press/release event FIFO and INT (Adafruit_TCA8418). |
| `sx1262` | sclk, mosi, miso, cs, (rst, busy, dio1) | Semtech SX1262 LoRa radio as RadioLib drives it: commands, buffer, registers, IRQs on DIO1, each packet's time on air, RX timeouts. Its packets reach the other boards' SX1262s in a system (`examples/lora_pair`) and the LoRa log (`lora_log`); `lora_send` makes one arrive. Heard only with the same frequency, SF, bandwidth and sync word. |
| `st7789_par8` | d0..d7, wr, dc, (cs, rd, rst, bl) | ST7789 on an 8-bit parallel bus driven from GPIOs (T-Display S3). |
| `sd_card` | sclk, mosi, miso, cs | microSD in SPI mode (SD library), backed by `sd/sd.img` in the project: created and FAT-formatted on first run, kept between runs, mountable on the host (`mount -o loop`). |
| `max7219` | din, clk, cs | LED matrix or 7-segment chain (`chain`, `shape`), bit-banged or hardware SPI (MD_MAX72XX). |
| `tm1637` | clk, dio | 4/6-digit 7-segment display (TM1637 library). |
| `rotary_encoder` | clk, dt, (sw) | KY-040: turn with the mouse wheel or the arrows on the canvas, or `turn_encoder` over MCP. Works with polling code and the PCNT (ESP32Encoder: `attachHalfQuad(DT, CLK)`). |
| `a4988` | step, dir, (en) | Stepper driver; shaft angle from steps (`steps_per_rev`, `microsteps`). AccelStepper DRIVER. |
| `uln2003` | in1..in4 | 28BYJ-48, 4096 half-steps per turn. AccelStepper HALF4WIRE (pins IN1, IN3, IN2, IN4). |
| `bme280`, `bmp280` | sda, scl | Temperature, humidity, pressure. Real Bosch calibration: drivers compute exactly the values you set. |
| `mpu6050` | sda, scl | Acceleration (g) and rotation (deg/s), honours the configured ranges. |
| `dht22`, `dht11` | data | Single-wire timing protocol, negative temperatures (DHT22). |
| `ds18b20` | data | 1-Wire: reset/presence, Search/Read/Match/Skip ROM, conversion, scratchpad with CRC, resolution. |
| `hcsr04` | trig, echo | Echo pulse width from the distance (2..400 cm; out of range = 38 ms). |
| `max98357a` | bclk, lrc, din | I2S speaker: what the firmware plays comes out of the PC's speakers; `save_audio` writes a WAV. |
| `bh1750`, `sht31`, `aht20`, `scd40`, `max30102`, `ds3231`, `ina219`, `ads1115`, `at24c32`, `mcp4725`, `pcf8574`, `mcp23017`, `pca9685` | sda, scl | I2C chips as their usual libraries expect: light, humidity, RTC (emulated time), current, ADC, EEPROM, DAC, I/O expanders, 16-channel PWM. |
| `gc9a01` | sclk, mosi, cs, dc, (rst, bl) | Round 240x240 TFT (Adafruit GC9A01A). |
| `74hc595` | ser, srclk, rclk | Shift registers (`chain`), outputs shown on the part. |
| `dc_motor` | in1, in2, (en) | A motor driver channel: direction and PWM speed. |
| `joystick`, `pir`, `reed_switch`, `hall_sensor`, `tilt_switch`, `flame_sensor`, `soil_moisture`, `rain_sensor`, `mq2_gas`, `sound_sensor`, `uv_sensor` | (one pin; joystick three) | Simple sensors driven from the host: a level or a voltage from their controls. |
| `tdeck_keyboard`, `cardputer_keyboard` | I2C / 3+7 pins | The T-Deck's I2C keyboard and the Cardputer's 74HC138 matrix. |
| `cardkb` | sda, scl | M5Stack CardKB: I2C 0x5F, one key per read; typing goes to it when there's no key matrix. |
| `ir_receiver` | out | NEC frames from a remote (set `code`); works with IRremote. |
| `hx711` | dout, sck | Load cell reading from the weight (`grams`); works with the HX711 library (`begin(dout, sck, true)` on the ESP32). |
| `gps` | tx (rx) | NEO-6M style: NMEA (RMC, VTG, GGA, GSA, GSV) once a second on a UART, 9600 baud; position, speed, satellites and fix are live controls; `route` drives along a path. |
| `xpt2046` | sclk, mosi, miso, cs, (irq) | Resistive touch on the TFT's SPI bus; `display` names the screen it covers. |
| `ft6206` | sda, scl, (irq) | Capacitive touch (I2C 0x38), glass pixel coordinates. |
| `gt911` | sda, scl, (irq), (rst) | Capacitive touch (I2C 0x5D or 0x14), up to 5 points in glass pixel coordinates; irq pulses per report. TAMC_GT911, `esp_lcd_touch_gt911`. |
| `cst816` | sda, scl, (irq), (rst) | Capacitive touch of small round displays (I2C 0x15), one point and its event; irq pulses per report. CST816S library, `esp_lcd_touch_cst816s`. |

Sensor values are live controls: sliders in Properties (or `set_sensor` over MCP) change what the firmware reads
while it runs; when stopped they set the start values. Each sensor tile shows how often the firmware read it.
Clicking a display that has a touch controller touches it. `examples/sensors` uses all sensors with their usual
Arduino libraries. `examples/motion` uses the LED drivers, the encoder and both steppers.

`examples/espos` is the place of **espOS**, a separate project by Bad Silicon Labs that is not public: a small
operating environment for an ESP32-S3 handheld (a TFT, an SD card, a QWERTY keyboard behind a TCA8418, a rotary
encoder, a LiPo cell with a charger and a fuel gauge, LoRa and GPS), with a shell, a manual, Lua apps, mail, Wi-Fi and
games. It was developed in espSim, which is why it appears in the pictures and in some tests (they skip without it).
espSim's releases and this repository do not include it; espSim works the same without it.

SD card images can be seeded from a project folder (`seed` on the `sd_card` part), browsed and changed in the app
(Properties of the card: *Files on the card...*) and over MCP (`sd_list`, `sd_read`, `sd_write`, `sd_delete`); writes
during a run stop and restart the simulation, as the firmware caches the card's FAT.

The project's `sim` settings (also `set_sim_config` over MCP) describe the radio world:
- `wifi`: access points the firmware can join.
- `wifi_nearby`: networks a scan sees but can't join, `{"ssid": "Office", "chan": 6, "rssi": -71, "secure": 1}`.
- `ble` with `ble_nearby`: the engine's virtual Bluetooth LE controller, and the devices a scan hears, `{"name": "Thermo", "rssi": -60}` or `{"adv": "hex", "rssi": -64}`.

The simulated board keeps its flash between runs like a real one (`.espsim/flash.bin`: NVS, LittleFS, saved Wi-Fi);
each run writes the new bootloader, partition table and app over it, and blanks the OTA boot record (as the Arduino
uploader does), so the new build boots even after an over-the-air update test. Simulation > Erase simulated flash (or
`erase_sim_flash`) starts blank. On the virtual network, 10.0.2.2 is the host itself (as in QEMU), so firmware can
reach servers on the development machine, e.g. `http://10.0.2.2:8000/`.

Deep sleep works on the S3: `esp_deep_sleep_start()` stops the firmware until a wake source fires: ext0 or ext1
(a GPIO level, e.g. a button) or the RTC timer. The chip then boots again through the ROM with reset reason
DEEPSLEEP and `esp_sleep_get_wakeup_cause()` set; `RTC_DATA_ATTR` variables survive. Light sleep too:
`esp_light_sleep_start()` sleeps until the timer, an ext0/ext1 level, a GPIO armed with `gpio_wakeup_enable` or a
byte on UART0/UART1 (`esp_sleep_enable_uart_wakeup`) wakes it, then the firmware carries on; `millis()` and the
watchdogs behave as on silicon (their clocks stop while asleep), and the status bar shows the sleep. Touch wake is not
modelled: with only that, light sleep returns at once. Simulation > Power estimate (and `energy` for agents) adds what the run used
so far: the average current with the sleeps counted, the share of time in each state, and the battery life at that
average (sampled several times a second: an estimate for comparing designs, not a measurement). `examples/low_power` is
a battery sensor node that measures, reports and light-sleeps: about 3 mA on average instead of 45.

Boards: `esp32s3-devkitc-1` (N8), `esp32s3-devkitc-1-n16r8` (octal PSRAM), `m5stamp-s3`, `esp32-devkitc` (classic
ESP32, beta), `esp32c3-devkitm-1` (beta) and `esp32c6-devkitc-1` (beta). All parts and sensors run on these four
chips; the S3 is the most complete in the engine. The ESP32-P4 is not offered yet: the engine runs ESP-IDF's
hello_world on it, but not an Arduino build.

## Agents (MCP)

```sh
claude mcp add espsim -- /path/to/espSim/espsim-mcp.sh      # Claude Code, any directory
```

A Claude Code session started in this folder also finds it through `.mcp.json`. Other clients: run
`espsim-mcp.sh` as a stdio server (Agent > Connect an agent shows the JSON).

While the app is open the MCP tools drive it (RPC on 127.0.0.1 with a per-run token in `~/.espsim/app.json`):
the user sees each change, and the Activity panel marks agent actions. With the app closed, the tools run a
headless workspace with the same behaviour.

Tools (83), by what they are for:
- **Project:** `get_status`, `open_project`, `new_project`, `export_project`, `import_project`, `import_wokwi`,
  `list_files`, `read_file`, `write_file`, `undo`, `redo`.
- **Circuit:** `list_catalog`, `add_part`, `update_part`, `remove_part`, `paste_parts`, `arrange_parts`, `set_board`,
  `set_sim_config`, `validate_circuit`.
- **Build:** `build`, `search_libraries`, `install_library`, `list_libraries`.
- **Run:** `start_simulation`, `stop_simulation`, `rebuild_and_restart`, `pause_simulation`, `resume_simulation`,
  `reset_board`, `run_for`, `step`, `set_speed`, `erase_sim_flash`, `get_sim_state` (with a decoded `crash` when the
  firmware panicked).
- **Interact:** `press_button`, `release_button`, `set_switch`, `set_voltage`, `set_sensor`, `set_gpio_input`,
  `turn_encoder`, `touch`, `press_key`, `type_keys`, `type_text`, `type_on_part`, `send_serial`, `radio_say`.
- **Observe:** `read_serial`, `wait_for_serial`, `screenshot` (returns the image), `start_recording`,
  `stop_recording`, `list_signals`, `measure_signal`, `decode_signal`, `bus_log`, `export_vcd`, `export_sigrok`,
  `save_pcap`, `save_audio`, `get_activity_log`.
- **Test:** `record_test`, `save_recorded_test`, `inject_fault`, `adc_noise`, `wifi_conditions`, `brownout`.
- **LoRa:** `lora_log`, `lora_send`.
- **States:** `save_state`, `restore_state`, `rewind`, `list_states`.
- **Performance and power:** `profile`, `coverage`, `power_estimate`, `energy`.
- **Debug:** `start_gdb` (with `set_sim_config(gdb=true)`).
- **Several boards:** `start_system`, `on_board`, `stop_system`.
- **SD card and hardware:** `sd_list`, `sd_read`, `sd_write`, `sd_delete`, `list_serial_ports`, `flash_firmware`.

## How it works

```
 GUI (PySide6) ──┐                        ┌── arduino-cli (build)
 MCP server ─RPC─┼─> Workspace (espsim/) ─┼── esptool (flash, monitor)
 file watcher ───┘        │               └── ffmpeg (video)
                          │ WebSocket: display frames, part states, GPIO edges, serial, stats
                          v
          engine: esp32sim (Rust, vendored, MIT) + espSim custom board
          (runs the unmodified firmware: mask ROM, bootloader, app; Wi-Fi with NAT)
```

- `engine/esp32sim` is [mikroverk/esp32sim](https://github.com/mikroverk/esp32sim) at the commit in
  `engine/ESP32SIM_UPSTREAM_COMMIT`. The espSim changes are one reviewable commit on top: a chip-neutral
  board wired from JSON (`esp-soc/src/custom_board.rs`, `--board custom:<file>`), SSD1306/SH1106 and
  HD44780/PCF8574 models, sensors (BME280, MPU6050, DHT, DS18B20, HC-SR04) and touch controllers (XPT2046, FT6206, GT911, CST816),
  MAX7219/TM1637/encoder/stepper models, SD card (SPI mode, image file), keypad matrix, flash saving, the gateway as
  the host on the NAT, the FPU enabled out of reset (float code in C++ global constructors
  crashed before), and protocol messages for several displays, part states, probe edges, analog input, part input, pause/resume.
- `espsim/` is the Qt-free core (project, catalog, builder, sim session, analyzer, renderer, flasher, workspace,
  RPC, MCP); `espsim/gui/` is the app.

## Several boards

Boards that work together, each with its own sketch: a sensor node and a display, a remote and a lamp, a server and
its clients. **File > New system...** (or New system on the start page) makes one: name it, then add boards (a new
one from a template, or an existing project, copied in) and the links between them. **File > Edit system...** changes
it later, and each board's Properties show its place in it (name, MAC address, network address, links) with an Edit
system button.

The links:

- **UART**: two boards wired TX to RX, both ways, with a common ground (use the same baud rate on both, as on real
  wires; uart1 and uart2 are free for this, uart0 is the console).
- **ESP-NOW**: boards on one radio channel, no access point: what one sends (to a peer's MAC or to everyone) the others
  hear. Each board in a system has its own MAC address.
- **Wi-Fi**: boards on one network. Each joins the access point (its project's own, or the network named in the
  link), gets its own address (10.0.2.15, .16, ... in the link's order) and reaches the others by address: TCP, UDP,
  HTTP, MQTT, WebSockets; UDP broadcasts reach all of them. Each keeps the internet through its own NAT, as a single
  board does.

A system is a folder with a `system.json` naming the boards (each an ordinary espSim project) and the links; the editor
writes it, and it can be written by hand:

```json
{ "espsim_system": 1,
  "boards": {"server": "server", "client": "client", "display": "display"},
  "links": [{"wifi": ["server", "client"], "ssid": "espsim", "psk": ""},
            {"uart": ["client:uart1", "display:uart1"]},
            {"espnow": ["client", "display"]}] }
```

The examples: `examples/espnow`, a remote whose button switches a lamp board's LED; `examples/two_boards`, a sensor
board sending its knob over UART to a display board's OLED; `examples/wifi_lan`, a client that finds a server by its
UDP broadcast and calls its web page over HTTP each time its button is pressed.

```sh
./espsim.sh run examples/two_boards --expect "display:shows \d+"     # "board:REGEX", or a plain REGEX for any board
```

In the app every board opens in a window of its own, side by side, wired to the others; Simulation > Run all boards
(Ctrl+Shift+F5) starts them all and Stop all boards stops them; each can be stopped, changed and restarted on its
own (its links reconnect). Closing one board's window takes that board out of the running system until it is opened
again.
Headless: the runner above, or `espsim.system.System` from Python. Agents: `start_system` (its answer lists the
boards' network addresses), `on_board` (any board method: wait_serial, press, set_voltage...) and `stop_system`.

## Headless runs (CI, scripts)

```sh
./espsim.sh run examples/kitchen_sink --expect "tick 5" --timeout 20          # exit 0 when seen
./espsim.sh run myproject --expect "PASS" --fail "FAIL|ERROR" --junit report.xml --screenshot board.png
```

Builds, runs and prints the serial output. Exit 0 when every `--expect` pattern has appeared, 1 when a `--fail`
pattern appears, the firmware crashes (the backtrace is printed decoded) or the timeout (emulated seconds, default
30) runs out, 2 when the build fails or the simulation can't start. No display needed.

## Tests

```sh
.venv/bin/pip install pytest pytest-xdist
.venv/bin/python -m pytest -n 8 tests     # core + build-and-simulate tests: about 6 minutes on 8 workers (31 on one)
ESPSIM_FLASH_DEVICE=/dev/ttyACM0 .venv/bin/python -m pytest tests/test_flash_device.py   # a real ESP32-S3 board
(cd engine/esp32sim && cargo test --release -p esp-soc --lib -- custom_board ssd1306 hd44780)
```

## Known limits

- Hardware I2C is on the analyzer at bit level on the ESP32-S3: the controller's SDA/SCL waveform (start and stop
  conditions, every bit and ACK, timed from its programmed SCL periods) on the pins it is routed to, so the I2C
  decoder and a VCD export see it like a bit-banged bus. On the other chips, and for hardware SPI everywhere, traffic
  is shown as decoded transactions (bus lanes, transaction table, `bus_log`): the engine completes a CPU-driven SPI
  transfer at once, so a drawn waveform would show timing the emulation doesn't have. I2C transactions to addresses
  no part answers are not recorded.
- Engine maturity: ESP32-S3 is mature; the classic ESP32, C3 and C6 pass the same parts and sensor tests (beta); the
  P4 is not offered (the engine runs ESP-IDF's hello_world on it, not an Arduino build).
- Light sleep (S3) wakes on the timer, ext0/ext1, GPIO and UART; touch wake is not modelled.
- The debug mode (the debugger, the GDB server) checks every instruction and runs much slower; the profiler costs
  about 25 % at full speed.
- MicroPython projects run on the ESP32-S3, classic ESP32, ESP32-C3 and ESP32-C6 (MicroPython v1.29.0); not on the P4.
- Peripherals the engine lacks are listed by `--log-periph`; see `engine/esp32sim/docs/peripherals.md`.
- Arduino-ESP32 core 3.3.8 is the validated version. Some libraries have their own bugs: ESP32Servo 3.2.1 hangs on
  the S3 (it reads `timerCount[-1]` after taking an MCPWM timer); drive servos with `ledcAttach`/`ledcWrite`.
- LedControl 1.0.6 does not compile for the ESP32 (it includes `avr/pgmspace.h`); use MD_MAX72XX for MAX7219.
- XPT2046_Touchscreen and Adafruit_FT6206 both define `TS_Point`; a sketch can include only one of them.
- Flashing is tested on a real ESP32-S3 (N16R8, CH343 USB-serial) with Arduino and ESP-IDF projects: the board's
  own files survive a flash. `tests/test_flash_device.py` repeats it on demand (`ESPSIM_FLASH_DEVICE=PORT`).

Credits: espSim includes the esp32sim engine (MIT; Joakim Eriksson, Alice, Mattia Fiumara and contributors),
Lua 5.4.7 (MIT, Lua.org, PUC-Rio), Tabler Icons (MIT, Paweł Kuna) and glyphs from the X11 misc-fixed font
(public domain), and builds on Qt for Python, pyqtgraph, esptool, the Arduino-ESP32 core, ESP-IDF and many
Arduino libraries. [CREDITS.md](CREDITS.md) lists them all with their authors and licences.

## Licence

espSim is © 2026 Bad Silicon Labs, licensed under the
[PolyForm Noncommercial License 1.0.0](LICENSE.md): free to use, change and share for any **noncommercial**
purpose (personal projects, study, research, teaching, hobbies, charities, schools, public institutions), as long as
the credit in [NOTICE](NOTICE) goes along with every copy. **Commercial use** - by a company, for a product, for
paid work - needs a separate licence: contact [Bad Silicon Labs](https://github.com/BadSiliconLabs) to work out an
agreement. The parts made by others keep their own licences (the esp32sim engine, with espSim's changes to it, is
MIT); [NOTICE](NOTICE) and [CREDITS.md](CREDITS.md) list them. espSim is source-available, not open source in the
OSI sense.
