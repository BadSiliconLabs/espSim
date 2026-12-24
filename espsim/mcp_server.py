"""espSim MCP server (stdio).

    python -m espsim.mcp_server

When the espSim app is open, every tool drives the app (the user watches the agent work: parts
appear in the builder, the simulation starts, the activity log fills). When it is not, the tools
run a headless workspace in this process. Either way the same operations and results.
"""
from __future__ import annotations

import base64
import json
import sys
from typing import Any

from mcp.server.mcpserver import Image, MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from . import __version__
from .rpc import RpcClient

INSTRUCTIONS = """espSim simulates ESP32 projects (ESP32-S3 first) with real, unmodified firmware: displays,
LEDs, buttons, potentiometers, NeoPixels, servos, I2C LCDs, Wi-Fi.

Typical loop:
1. get_status, then open_project(path) or new_project(path, template).
2. list_catalog to see part types, their pins and the board's usable GPIOs.
3. add_part / update_part to wire parts (pins map part pin names to GPIO numbers). validate_circuit.
4. write_file("sketch/sketch.ino", code) (the sketch dir name and .ino name must match), then build.
   Build errors come back with file:line diagnostics.
5. start_simulation, then observe: wait_for_serial (regex), read_serial, screenshot (board or one display),
   get_sim_state (every part's state: LED on/brightness, servo angle, LCD text, NeoPixel colours...).
6. interact: press_button, set_switch, set_voltage (pots/sensors), send_serial, touch.
7. signals: list_signals / measure_signal (frequency, duty) / decode_signal (uart, i2c, spi on GPIO edges) /
   export_vcd. Hardware I2C is on the GPIO edges at bit level (ESP32-S3: decode it like a bit-banged bus); hardware
   SPI is not (bus_log has its transactions); bit-banged and plain GPIO is.
8. flash_firmware writes the same build to a real board over USB.
Editing espsim.json directly also works: the app reloads it and restarts a running simulation.
Times are emulated seconds. The simulation runs in real time while started.
Several boards wired together (UART, ESP-NOW): start_system(folder with system.json), then on_board(board, method,
args) for each board, and stop_system.
If the firmware crashes (Guru Meditation, abort, assert, watchdog), get_sim_state has "crash": the reason in words
and the backtrace decoded to function, file and line, newest first.
"""

mcp = MCPServer("espsim", instructions=INSTRUCTIONS, version=__version__)


class Backend:
    def __init__(self):
        self.client: RpcClient | None = None
        self.local = None

    def mode(self) -> str:
        return "app" if self._client() else "headless"

    def _client(self) -> RpcClient | None:
        if self.client:
            try:
                self.client.call("ping", timeout=1.5)
                return self.client
            except Exception:
                self.client = None
        self.client = RpcClient.discover()
        if self.client and self.local and self.local.session:
            self.local.stop_sim()          # the app took over
        return self.client

    def _workspace(self):
        if self.local is None:
            from .service import Workspace
            self.local = Workspace(headless=True)
        return self.local

    def call(self, method: str, **params) -> Any:
        """Run a workspace method; failures reach the agent as a readable tool error."""
        try:
            return self._call(method, **params)
        except ToolError:
            raise
        except Exception as e:
            msg = str(e)
            for prefix in ("WorkspaceError: ", "RuntimeError: "):
                msg = msg.replace(prefix, "")
            raise ToolError(msg or type(e).__name__) from None

    def _call(self, method: str, **params) -> Any:
        params = {k: v for k, v in params.items() if v is not None}
        c = self._client()
        if c:
            return c.call(method, **params)
        ws = self._workspace()
        if method == "activity_log":
            return ws.activity[-int(params.get("limit", 50)):]
        from .rpc import METHODS
        if METHODS.get(method):
            params["origin"] = "agent"
        return getattr(ws, method)(**params)


B = Backend()


def _j(x: Any) -> str:
    return json.dumps(x, indent=1, default=str)


# ---------------------------------------------------------------------- project and circuit
@mcp.tool()
def get_status() -> str:
    """Where we are: app or headless mode, the open project (board, parts, issues, files, last build) and the simulation state."""
    out: dict = {"mode": B.mode()}
    try:
        out["project"] = B.call("project_info")
        out["simulation"] = B.call("sim_state")
    except Exception as e:
        out["project"] = None
        out["note"] = str(e)
        out["recent_projects"] = B.call("recent_projects")
    return _j(out)


@mcp.tool()
def list_catalog() -> str:
    """Every part type (pins with roles, properties with defaults), every board (usable GPIOs, ADC pins, reserved pins,
    default I2C/SPI pins) and the project templates."""
    return _j(B.call("catalog"))


@mcp.tool()
def open_project(path: str) -> str:
    """Open the project in `path` (a directory with espsim.json)."""
    return _j(B.call("open_project", path=path))


@mcp.tool()
def new_project(path: str, template: str = "blink", board: str = "esp32s3-devkitc-1", name: str | None = None) -> str:
    """Create and open a project. Arduino templates: empty, blink, oled, tft, neopixel, webserver.
    ESP-IDF templates (CMake project in firmware/, main/main.c): idf-hello, idf-blink."""
    return _j(B.call("new_project", path=path, template=template, board=board, name=name))


@mcp.tool()
def add_part(type: str, pins: dict[str, int] | None = None, id: str | None = None, props: dict[str, Any] | None = None) -> str:
    """Place a part and wire it. `pins` maps the part's pin names to GPIO numbers, e.g. type="ssd1306",
    pins={"sda": 8, "scl": 9}, props={"addr": 60}. Omit `pins` to auto-assign free GPIOs (board I2C/SPI defaults
    for bus lines, ADC pins for analog parts); the chosen pins are in the result. Returns the part and validation issues."""
    return _j(B.call("add_part", type=type, pins=pins, id=id, props=props))


@mcp.tool()
def update_part(id: str, pins: dict[str, int | None] | None = None, props: dict[str, Any] | None = None, new_id: str | None = None) -> str:
    """Rewire or reconfigure a part. A pin set to null disconnects it."""
    return _j(B.call("update_part", id=id, pins=pins, props=props, new_id=new_id))


@mcp.tool()
def remove_part(id: str) -> str:
    """Remove a part from the circuit."""
    return _j(B.call("remove_part", id=id))


@mcp.tool()
def undo() -> str:
    """Undo the last change to the project (parts, wiring, positions, board, simulation settings), whoever made it
    (the user in the app, an agent, an edit of espsim.json)."""
    return _j(B.call("undo"))


@mcp.tool()
def redo() -> str:
    """Redo the change that undo took back."""
    return _j(B.call("redo"))


@mcp.tool()
def paste_parts(parts: list[dict]) -> str:
    """Add copies of parts given as they appear in espsim.json ({"type": ..., properties...}); each gets a new id, a free
    place on the canvas and free pins (wire them afterwards with update_part)."""
    return _j(B.call("paste_parts", parts=parts))


@mcp.tool()
def arrange_parts() -> str:
    """Re-place all parts on the canvas without overlaps (layout only, wiring unchanged)."""
    return _j(B.call("arrange"))


@mcp.tool()
def set_board(board: str) -> str:
    """Change the dev board (see list_catalog for ids)."""
    return _j(B.call("set_board", board=board))


@mcp.tool()
def set_sim_config(wifi: list[dict] | None = None, hostfwd: list[str] | None = None, flash_mb: int | None = None,
                   psram_mb: int | None = None, wifi_nearby: list[dict] | None = None, ble: bool | None = None,
                   ble_nearby: list[dict] | None = None, profile: bool | None = None, gdb: bool | None = None) -> str:
    """Simulation settings. wifi: access points the firmware can join, e.g. [{"ssid": "espsim", "psk": "espsim-pass"}]
    (DHCP, DNS, NTP and NAT to the real network). hostfwd: ["8080:80"] exposes the firmware's port 80 on localhost:8080.
    wifi_nearby: networks a scan sees but can't join, [{"ssid": "Home", "chan": 6, "rssi": -70, "secure": 1}].
    ble: the virtual Bluetooth LE controller (S3, C3, C6); ble_nearby: devices a BLE scan hears,
    [{"name": "Thermo", "rssi": -60}] or [{"adv": "hex advertising data", "rssi": -50}].
    profile: run the CPU profiler from the next start (see the profile tool). gdb: debug mode for start_gdb."""
    return _j(B.call("set_sim_config", wifi=wifi, hostfwd=hostfwd, flash_mb=flash_mb, psram_mb=psram_mb,
                     wifi_nearby=wifi_nearby, ble=ble, ble_nearby=ble_nearby, profile=profile, gdb=gdb))


@mcp.tool()
def export_project(path: str = "", with_card: bool = False) -> str:
    """Zip the open project to share it: the circuit, the sketch, SD seed folders (not builds or the simulated
    flash; the SD card image only with with_card). Returns the zip's path."""
    return _j(B.call("export_project", path=path or None, with_card=with_card))


@mcp.tool()
def import_project(zip_path: str, dest: str) -> str:
    """Unpack a shared espSim project zip into dest (a new folder) and open it."""
    return _j(B.call("import_project", zip_path=zip_path, dest=dest))


@mcp.tool()
def import_wokwi(diagram: str, dest: str, board: str = "") -> str:
    """Make an espSim project in dest (a new folder) from a Wokwi project's diagram.json: its parts become espSim
    parts wired to the same GPIOs, and the sketch next to it is copied. The result lists parts it skipped."""
    return _j(B.call("import_wokwi", diagram=diagram, dest=dest, board=board or None))


@mcp.tool()
def validate_circuit() -> str:
    """Check the wiring: missing pins, pin conflicts, non-ADC analog pins, reserved/strapping pins, I2C address clashes."""
    return _j(B.call("validate"))


# ---------------------------------------------------------------------- files and build
@mcp.tool()
def list_files() -> str:
    """Files of the project (relative paths)."""
    return _j(B.call("list_files"))


@mcp.tool()
def read_file(path: str) -> str:
    """Read a project file (relative path, e.g. sketch/sketch.ino or espsim.json)."""
    return B.call("read_file", path=path)


@mcp.tool()
def write_file(path: str, content: str) -> str:
    """Create or overwrite a project file. Writing espsim.json reloads the project."""
    return _j(B.call("write_file", path=path, content=content))


@mcp.tool()
def build(clean: bool = False) -> str:
    """Compile the firmware. Returns ok, diagnostics (file, line, level, message), flash/RAM size and the log tail."""
    return _j(B.call("build", clean=clean))


@mcp.tool()
def search_libraries(query: str) -> str:
    """Search the Arduino library index."""
    return _j(B.call("lib_search", query=query))


@mcp.tool()
def install_library(name: str) -> str:
    """Install an Arduino library by name (optionally name@version)."""
    return _j(B.call("lib_install", name=name))


@mcp.tool()
def list_libraries() -> str:
    """Installed Arduino libraries."""
    return _j(B.call("lib_list"))


# ---------------------------------------------------------------------- simulation control
@mcp.tool()
def start_simulation(build_first: bool = True) -> str:
    """Start (or restart) the simulation, building first when sources changed. Runs in real time until stopped."""
    return _j(B.call("start_sim", build_first=build_first))


@mcp.tool()
def stop_simulation() -> str:
    """Stop the simulation."""
    return _j(B.call("stop_sim"))


@mcp.tool()
def erase_sim_flash() -> str:
    """Erase the simulated board's flash (saved Wi-Fi, LittleFS/SPIFFS files, NVS). The flash otherwise persists
    between runs like a real board's; SD card images persist separately."""
    return _j(B.call("erase_sim_flash"))


@mcp.tool()
def rebuild_and_restart() -> str:
    """Build, then restart the simulation with the new firmware."""
    return _j(B.call("rebuild_and_restart"))


@mcp.tool()
def pause_simulation() -> str:
    """Freeze emulated time."""
    return _j(B.call("pause"))


@mcp.tool()
def resume_simulation() -> str:
    """Continue after pause."""
    return _j(B.call("resume"))


@mcp.tool()
def reset_board() -> str:
    """Press the board's reset (EN) button: the firmware reboots from the ROM."""
    return _j(B.call("reset"))


@mcp.tool()
def get_sim_state() -> str:
    """Emulated time, GPIO levels, and every part's state: LED on/brightness, RGB values, button pressed, servo angle and
    pulse, buzzer tone, NeoPixel colours, LCD text lines, display on/off. Also `serial_offset` for wait_for_serial."""
    return _j(B.call("sim_state"))


@mcp.tool()
def run_for(seconds: float) -> str:
    """Wait until `seconds` of emulated time have passed."""
    return _j(B.call("run_for", seconds=seconds))


# ---------------------------------------------------------------------- interaction
@mcp.tool()
def press_button(part: str, ms: int = 150) -> str:
    """Press a button part (by id) for `ms` milliseconds of emulated time; ms=0 holds it until release_button."""
    return _j(B.call("press", part=part, ms=ms or None))


@mcp.tool()
def release_button(part: str) -> str:
    """Release a held button."""
    return _j(B.call("release", part=part))


@mcp.tool()
def set_switch(part: str, on: bool) -> str:
    """Set a slide switch on or off."""
    return _j(B.call("set_switch", part=part, on=on))


@mcp.tool()
def set_voltage(part_or_pin: str, volts: float) -> str:
    """Put a voltage (0..3.3 V) on a potentiometer / light sensor part or an ADC GPIO number."""
    return _j(B.call("set_voltage", part_or_pin=part_or_pin, volts=volts))


@mcp.tool()
def set_gpio_input(pin: int, level: int) -> str:
    """Drive a GPIO input pad high (1) or low (0) from outside."""
    return _j(B.call("set_input", pin=pin, level=level))


@mcp.tool()
def send_serial(text: str, newline: bool = True) -> str:
    """Type into the firmware's UART0 console (Serial)."""
    return _j(B.call("serial_send", text=text, newline=newline))


@mcp.tool()
def touch(x: int, y: int, down: bool = True, display: str | None = None) -> str:
    """Touch a display at pixel (x, y) of the picture screenshot shows; down=false releases. Needs a touch
    controller part (xpt2046, ft6206, gt911 or cst816) whose `display` is that display. `display` defaults to the first one."""
    return _j(B.call("touch", part=display, x=x, y=y, down=down))


@mcp.tool()
def press_key(part: str, key: str, ms: int = 120) -> str:
    """Press one key of a keypad part (by its label, e.g. "5", "#", "A") for `ms` emulated milliseconds."""
    return _j(B.call("press_key", part=part, key=key, ms=ms))


@mcp.tool()
def type_keys(part: str, keys: str, ms: int = 120, gap_ms: int = 120) -> str:
    """Type a sequence of keypad keys, e.g. "1234#", each held `ms` with `gap_ms` between presses."""
    return _j(B.call("type_keys", part=part, keys=keys, ms=ms, gap_ms=gap_ms))


@mcp.tool()
def type_text(text: str, enter: bool = False) -> str:
    """Type text on the simulated keyboard (a keyboard built from keypad parts with SHIFT/FN layers), pressing the
    modifiers as needed. "{ESC}", "{UP}", "{LEFT}", "{TAB}"... press named keys; "\n" or enter=true presses ENTER."""
    return _j(B.call("type_text", text=text, enter=enter))


@mcp.tool()
def turn_encoder(part: str, detents: int) -> str:
    """Turn a rotary encoder part by `detents` (positive clockwise). Press its switch with press_button(part)."""
    return _j(B.call("turn_encoder", part=part, detents=detents))


@mcp.tool()
def set_sensor(part: str, values: dict[str, float], persist: bool = False) -> str:
    """Set a sensor's physical values while the simulation runs, e.g. part="bme1", values={"temperature": 31.5,
    "humidity": 70}; hcsr04: {"distance": 42}; mpu6050: {"ax": 0, "ay": 0, "az": 1, "gx": 0, ...}; ds18b20/dht22:
    {"temperature": ..}; gps: {"lat": .., "lon": .., "alt": .., "speed": .., "sats": .., "fix": 0/1}. persist=true also makes them the start values in espsim.json. The firmware reads them through
    its normal driver; get_sim_state shows how often it read the sensor."""
    return _j(B.call("set_sensor", part=part, values=values, persist=persist))


@mcp.tool()
def type_on_part(part: str, text: str) -> str:
    """Type text on a part with its own keyboard controller (type tdeck_keyboard): the firmware reads it over I2C,
    one character at a time ("\n" is ENTER)."""
    return _j(B.call("type_on_part", part=part, text=text))


@mcp.tool()
def radio_say(part: str, text: str, sender: str = "") -> str:
    """Make a made-up node of a LoRa companion part (type meshtastic) send `text` to the channel now, e.g.
    part="lora", text="hello", sender="BASE" (short or long name; empty = the first node). The firmware receives it
    as a Meshtastic text message from that node."""
    return _j(B.call("radio_say", part=part, text=text, sender=sender))


# ---------------------------------------------------------------------- observation
@mcp.tool()
def read_serial(since: int = 0, limit: int = 8000) -> str:
    """Console output from byte offset `since` (0 = everything kept). Returns text and the new offset."""
    return _j(B.call("serial_read", since=since, limit=limit))


@mcp.tool()
def wait_for_serial(pattern: str, timeout: float = 10.0, since: int | None = None) -> str:
    """Wait for a regex on the console. `since` = offset from get_sim_state/read_serial to only match newer output
    (default: only output from now on). Returns found, match, groups, sim_time, offset, context."""
    return _j(B.call("wait_serial", pattern=pattern, timeout=timeout, since=since))


@mcp.tool()
def screenshot(target: str = "board", scale: int = 0) -> list:
    """See the simulation: target="board" composes every display and part; a display part id (e.g. "tft", "oled")
    returns that display's exact pixels (scale>1 enlarges small panels)."""
    r = B.call("screenshot", target=target, scale=scale)
    data = base64.b64decode(r["png_base64"])
    return [Image(data=data, format="png"), f"{r['width']}x{r['height']} saved to {r['path']}"]


@mcp.tool()
def start_recording(path: str | None = None, fps: int = 20, target: str = "board") -> str:
    """Record the board (or one display) to an .mp4 (or .gif) until stop_recording."""
    return _j(B.call("start_recording", path=path, fps=fps, target=target))


@mcp.tool()
def stop_recording() -> str:
    """Finish the recording; returns the file path and frame count."""
    return _j(B.call("stop_recording"))


@mcp.tool()
def list_signals() -> str:
    """Captured channels: GPIOs with edges (and what they are wired to), analog channels (servo angle, LED brightness,
    voltages set), capture end time."""
    return _j(B.call("signals"))


@mcp.tool()
def measure_signal(pin: int, t0: float = 0.0, t1: float | None = None) -> str:
    """Frequency, period, duty cycle, pulse width and edge counts of a GPIO between t0 and t1 (emulated seconds)."""
    return _j(B.call("measure", pin=pin, t0=t0, t1=t1))


@mcp.tool()
def decode_signal(protocol: str, pins: dict[str, int], t0: float = 0.0, t1: float | None = None,
                  options: dict[str, Any] | None = None) -> str:
    """Decode GPIO edges: protocol "uart" pins={"pin": 17} options={"baud": 9600}; "i2c" pins={"sda": .., "scl": ..};
    "spi" pins={"sclk": .., "mosi": .., "cs": ..}; "onewire" pins={"pin": ..} (reset, presence, bytes, DS18B20 commands).
    Works on bit-banged buses and plain GPIO."""
    return _j(B.call("decode", protocol=protocol, pins=pins, t0=t0, t1=t1, options=options))


@mcp.tool()
def bus_log(t0: float = 0.0, t1: float | None = None, device: str | None = None, bus: str | None = None, limit: int = 200) -> str:
    """Hardware I2C and SPI transactions between the firmware and the parts, one decoded line each
    (I2C register reads/writes, TFT commands like CASET/RAMWR, touch controller exchanges), plus a count per device.
    Filter by device (part id) or bus ("i2c", "spi") and emulated time window."""
    return _j(B.call("bus_log", t0=t0, t1=t1, device=device, bus=bus, limit=limit))


@mcp.tool()
def export_vcd(path: str | None = None) -> str:
    """Write the captured GPIO edges to a VCD file (GTKWave, PulseView)."""
    return _j(B.call("export_vcd", path=path))


# ---------------------------------------------------------------------- SD card image
@mcp.tool()
def lora_log(limit: int = 50) -> str:
    """LoRa packets the SX1262 radio parts sent (time, bytes, text, frequency, SF, bandwidth)."""
    return _j(B.call("lora_log", limit=limit))


@mcp.tool()
def lora_send(part: str, text: str | None = None, hex: str | None = None, rssi: float = -70.0, snr: float = 8.0,
              freq_mhz: float | None = None, sf: int | None = None, bw_khz: float | None = None) -> str:
    """Make a LoRa packet arrive at an SX1262 part (text or hex bytes); it is received if the radio listens with
    the same frequency, SF and bandwidth (by default the radio's own)."""
    return _j(B.call("lora_send", part=part, text=text, hex=hex, rssi=rssi, snr=snr, freq_mhz=freq_mhz, sf=sf, bw_khz=bw_khz))


@mcp.tool()
def save_state(name: str | None = None) -> str:
    """Save the running simulation's state under a name (default: its time). restore_state comes back to it."""
    return _j(B.call("save_state", name=name))


@mcp.tool()
def restore_state(name: str, resume: bool = True) -> str:
    """Back to a saved state: the firmware restarts with the flash and inputs of that run and replays its inputs at
    their exact emulated times, at full speed, up to the saved time (resume=false: paused there). The SD card and
    traffic from outside the simulation are not rewound."""
    return _j(B.call("restore_state", name=name, resume=resume))


@mcp.tool()
def rewind(seconds: float = 5.0, resume: bool = True) -> str:
    """Back by some seconds of emulated time in the current run (replayed from its start, as restore_state)."""
    return _j(B.call("rewind", seconds=seconds, resume=resume))


@mcp.tool()
def list_states() -> str:
    """The saved states of this project: name, emulated time, inputs."""
    return _j(B.call("list_states"))


@mcp.tool()
def record_test(on: bool = True) -> str:
    """Record the inputs given to the running simulation (buttons, keys, sensors, serial, touch...) with their
    emulated times; record_test(false) stops, then save_recorded_test writes them as a pytest file."""
    return _j(B.call("record_test", on=on))


@mcp.tool()
def save_recorded_test(path: str = "") -> str:
    """Write the last recording as a pytest file (default tests/test_recorded.py in the project): the same inputs at
    the same times, and checks that the firmware's last printed lines appear again."""
    return _j(B.call("save_recorded_test", path=path or None))


@mcp.tool()
def power_estimate(chip_state: str = "") -> str:
    """A rough power budget: the chip's and each part's typical current from what they do now (LEDs lit, backlight,
    Wi-Fi...), the total, and how many hours the project's battery (a lipo part) would last. chip_state: active,
    wifi, ble, light_sleep or deep_sleep to see another case. Datasheet-typical values: a guide, not a measurement."""
    return _j(B.call("power", chip_state=chip_state or None))


@mcp.tool()
def inject_fault(part: str, fault: str = "nack") -> str:
    """Test how the firmware copes with a failing part: fault="nack" makes an I2C part stop answering (as a loose wire
    or a dead sensor would), "write_fail" makes an sd_card's writes fail (a worn-out card), "none" brings it back."""
    return _j(B.call("inject_fault", part=part, fault=fault))


@mcp.tool()
def adc_noise(mv: float = 20.0) -> str:
    """Add random noise to every ADC reading (standard deviation in millivolts; 0 turns it off), to test filtering."""
    return _j(B.call("adc_noise", mv=mv))


@mcp.tool()
def wifi_conditions(signal_dbm: float | None = None, loss_pct: float = 0) -> str:
    """Make the Wi-Fi worse, to test how the firmware copes: signal_dbm is the access points' signal strength
    (-30 strong, -70 fair, -85 weak, -95 barely there; omit for the default -40), loss_pct the share of data packets
    lost each way (0-100). The firmware sees the signal in scans and WiFi.RSSI(); lost packets mean TCP retries and
    UDP/DNS timeouts. Joining the network always works."""
    return _j(B.call("wifi_conditions", signal_dbm=signal_dbm, loss_pct=loss_pct))


@mcp.tool()
def coverage() -> str:
    """Line coverage of the sketch: for each source file, the lines that ran (line: times) and the lines with code
    that never ran, since the start or the last profile(reset=True). Needs the profiler like profile does. Use it to
    check a test reached a branch, or to find code that never runs."""
    return _j(B.call("coverage"))


@mcp.tool()
def start_gdb(port: int = 3333) -> str:
    """A GDB server for the running simulation (it must run in debug mode: set_sim_config(gdb=True) and restart;
    much slower). Returns the port, the ELF file and the toolchain GDB's command line: run GDB in batch mode with
    -ex commands (break FUNC, continue, bt, print VAR, next, detach) to inspect the firmware."""
    return _j(B.call("start_gdb", port=port))


@mcp.tool()
def energy(reset: bool = False) -> str:
    """What the board used since the simulation started (or the last reset): average current, mAh, the share of time
    active / with Wi-Fi / in light or deep sleep, and the battery life at that average (with a battery part). From
    typical datasheet currents: compare designs (sleeping more, a dimmer display), don't take it as a measurement."""
    return _j(B.call("energy", reset=reset))


_system = {"sys": None}


@mcp.tool()
def start_system(path: str, build: bool = True) -> str:
    """Several boards at once: `path` is a folder with system.json, naming the boards (each an espSim project) and
    their links: {"uart": ["a:uart1", "b:uart1"]} wires TX to RX both ways, {"espnow": ["a", "b"]} puts boards on one
    ESP-NOW radio (each board gets its own MAC). Builds and starts every board; then use on_board to watch and drive
    each one, and stop_system at the end. Runs on its own, beside any project the other tools have open."""
    from .system import System, SystemError_
    if _system["sys"]:
        _system["sys"].stop()
        _system["sys"] = None
    try:
        s = System(path)
        s.start(build=build)
    except SystemError_ as e:
        raise ToolError(str(e)) from None
    _system["sys"] = s
    return _j({"boards": {n: str(p) for n, p in s.boards.items()},
               "uart_links": [f"{a}:{pa} <-> {b}:{pb}" for a, pa, b, pb in s.links], "espnow_groups": s.espnow,
               "wifi_networks": [{"boards": {b: s.ip_for(b) for b in w["boards"]}, "ssid": w["ssid"]} for w in s.wifi]})


@mcp.tool()
def on_board(board: str, method: str, args: dict | None = None) -> str:
    """Call a workspace method on one board of the running system (start_system), for example
    on_board("lamp", "wait_serial", {"pattern": "lamp on", "timeout": 10}). Methods (as the other tools use them):
    serial_read {since}, wait_serial {pattern, timeout, since}, serial_send {text}, sim_state, press {part, ms},
    release {part}, set_switch {part, on}, set_voltage {part_or_pin, volts}, set_sensor {part, values},
    set_input {pin, level}, type_text {text}, run_for {seconds}, reset, screenshot {target}, profile,
    wifi_conditions {signal_dbm, loss_pct}, brownout, adc_noise {mv}. Returns that method's result, plus the
    UART bytes, ESP-NOW frames and Wi-Fi packets the links have carried so far."""
    s = _system["sys"]
    if s is None:
        raise ToolError("no system is running: start_system first")
    if board not in s.ws:
        raise ToolError(f"no board '{board}' (boards: {', '.join(s.ws)})")
    from .rpc import METHODS
    if method not in METHODS or method in ("open_project", "new_project", "import_project", "flash"):
        raise ToolError(f"'{method}' is not a method for a board here")
    ws = s.ws[board]
    try:
        r = getattr(ws, method)(**(args or {}))
    except TypeError as e:
        raise ToolError(f"{method}: {e}") from None
    except Exception as e:
        raise ToolError(str(e) or type(e).__name__) from None
    if method == "screenshot" and isinstance(r, dict):
        r = {k: v for k, v in r.items() if k != "png_base64"}
    return _j({"result": r, "links": {"uart_bytes": s.bytes_carried, "espnow_frames": s.frames_carried,
                                               "wifi_packets": s.packets_carried}})


@mcp.tool()
def stop_system() -> str:
    """Stop every board of the running system."""
    s = _system["sys"]
    if s is None:
        return _j({"stopped": False, "note": "no system was running"})
    s.stop()
    _system["sys"] = None
    return _j({"stopped": True})


@mcp.tool()
def profile(reset: bool = False) -> str:
    """Where the firmware spends its CPU time: the busiest functions with their share of the instructions run since
    the simulation started (or the last reset=True). Needs the profiler: set_sim_config(profile=True) and restart
    (it makes the engine about 25 % slower). Use it to find what makes a sketch slow or keeps the CPU from sleeping."""
    return _j(B.call("profile", reset=reset))


@mcp.tool()
def brownout() -> str:
    """Simulate a brown-out (the supply sagging, as a weak battery or a motor start does): the chip prints
    "Brownout detector was triggered" and resets; after the reboot esp_reset_reason() is ESP_RST_BROWNOUT."""
    return _j(B.call("brownout"))


@mcp.tool()
def step(ms: float = 1.0) -> str:
    """Run the simulation for `ms` emulated milliseconds and pause it there (pause_simulation first, then step to
    move through a moment: a short step ends exactly, a long one within 20 ms)."""
    return _j(B.call("step", ms=ms))


@mcp.tool()
def set_speed(speed: float) -> str:
    """Run the simulation faster or slower than real time: emulated seconds per wall second (0.1 slow motion, 1 real
    time, 10 ten times faster if the PC keeps up; get_sim_state's stat shows the speed reached)."""
    return _j(B.call("set_speed", speed=speed))


@mcp.tool()
def save_pcap(path: str = "") -> str:
    """Save the firmware's Wi-Fi traffic so far (Ethernet frames of the virtual network) as a pcap file for
    Wireshark. Returns the path and the number of frames."""
    return _j(B.call("save_pcap", path=path or None))


@mcp.tool()
def save_audio(path: str = "", seconds: float | None = None) -> str:
    """Save what the firmware played over I2S (a speaker part such as max98357a) as a 16-bit mono WAV; `seconds`: only
    the last part. get_sim_state shows the audio's rate, sample count and peak."""
    return _j(B.call("save_audio", path=path or None, seconds=seconds))


@mcp.tool()
def export_sigrok(path: str = "", samplerate: int = 1000000, t0: float = 0.0, t1: float | None = None) -> str:
    """Save the GPIO capture as a sigrok session (.sr) that PulseView opens, with every pin as a logic channel
    sampled at `samplerate` Hz between t0 and t1 (emulated seconds). Returns the file's path."""
    return _j(B.call("export_sigrok", path=path or None, samplerate=samplerate, t0=t0, t1=t1))


@mcp.tool()
def sd_list(path: str = "/", part: str | None = None) -> str:
    """Files on the simulated SD card (the project's image file), recursively below `path`."""
    return _j(B.call("sd_list", path=path, part=part))


@mcp.tool()
def sd_read(path: str, part: str | None = None) -> str:
    """Read a text file from the simulated SD card, e.g. /apps/calc.lua."""
    return B.call("sd_read", path=path, part=part)


@mcp.tool()
def sd_write(path: str, content: str, part: str | None = None) -> str:
    """Create or replace a file on the simulated SD card (directories are created). A running simulation is
    stopped and restarted around the write, because the firmware caches the card's FAT."""
    return _j(B.call("sd_write", path=path, content=content, part=part))


@mcp.tool()
def sd_delete(path: str, part: str | None = None) -> str:
    """Delete a file or directory on the simulated SD card."""
    return _j(B.call("sd_delete", path=path, part=part))


# ---------------------------------------------------------------------- hardware
@mcp.tool()
def list_serial_ports() -> str:
    """Serial ports, likely ESP32 boards first."""
    return _j(B.call("list_ports"))


@mcp.tool()
def flash_firmware(port: str | None = None, baud: int | None = None, erase: bool = False) -> str:
    """Write the last build to a real board over USB (builds first if needed). Ask the user before flashing."""
    return _j(B.call("flash", port=port, baud=baud, erase=erase))


@mcp.tool()
def get_activity_log(limit: int = 50) -> str:
    """Recent actions in the workspace by the user, the agent and file changes."""
    return _j(B.call("activity_log", limit=limit))


USAGE = """The espSim MCP server: tools for AI agents to build, run and test ESP32 projects in espSim.

  espsim-mcp.sh            over stdio, started by the agent. Register it with:
                             claude mcp add espsim -- /path/to/espsim-mcp.sh
  espsim-mcp.sh --http     over streamable HTTP
  espsim-mcp.sh --help     this text

With the espSim app open, the tools drive the app; otherwise they run their own simulation."""


def main() -> None:
    arg = sys.argv[1] if len(sys.argv) > 1 else ""
    if arg in ("-h", "--help", "help"):
        print(USAGE)
        return
    if arg == "--http":
        mcp.run("streamable-http")
        return
    if arg:
        print(f"espsim-mcp: unknown option {arg}\n\n{USAGE}", file=sys.stderr)
        sys.exit(2)
    if sys.stdin.isatty():           # started by hand: it waits for an agent on stdin (stdout carries the protocol)
        print("espSim MCP server on stdio: waiting for an agent (register it with claude mcp add espsim -- "
              "/path/to/espsim-mcp.sh; Ctrl+C to quit; --help for more).", file=sys.stderr)
    mcp.run("stdio")


if __name__ == "__main__":
    main()
