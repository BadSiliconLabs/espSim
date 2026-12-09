"""The main window."""
from __future__ import annotations

import json

import subprocess
from pathlib import Path

from PySide6.QtCore import QSettings, Qt, QTimer, QUrl
from PySide6.QtGui import QAction, QDesktopServices, QIcon, QKeySequence
from PySide6.QtWidgets import (QApplication, QComboBox, QDockWidget, QFileDialog, QInputDialog, QLabel, QMainWindow, QMessageBox,
                               QTabWidget, QToolBar, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from .. import __version__, catalog, flasher
from ..rpc import RpcServer
from ..service import Workspace, WorkspaceError
from .analyzer_view import AnalyzerView
from .browser import BrowserView
from .circuit import CircuitView
from .common import Bridge, icon, run_async
from .dialogs import AgentDialog, LibrariesDialog, NewProjectDialog, Palette, SdDialog, ask_float
from .editor import EditorTabs
from .hardware import HardwareView
from .panels import Activity, BuildOutput, Console, Problems
from .properties import Inspector

QUICK_GUIDE = """<h3>espSim quick guide</h3>
<ol>
<li><b>Project</b>: File &gt; New project creates a folder with <code>espsim.json</code> (board, parts, wiring, simulation
settings) and an Arduino sketch.</li>
<li><b>Circuit</b>: drag parts from the Parts panel onto the canvas (or double-click them: pins are auto-assigned).
Wire a pin by dragging from the part's small pin square onto a board pin, or pick GPIOs in the Properties panel.
Problems (conflicts, strapping pins, non-ADC analog pins) show in Properties and in the Problems tab.</li>
<li><b>Code</b>: edit the sketch in the Code tab. Ctrl+S saves, Ctrl+B builds; errors are underlined.</li>
<li><b>Run</b>: F5 saves, builds when needed and starts the simulation. Click buttons on the canvas, drag pot sliders,
type in the Console. F6 pauses, Ctrl+F5 restarts, Shift+F5 stops.</li>
<li><b>Signals</b>: the Analyzer tab shows every GPIO edge with the part it drives; measure frequency and duty, place
cursors, decode UART / I2C / SPI, export VCD.</li>
<li><b>Web</b>: give the board a Wi-Fi access point and a port forward (Properties with nothing selected), then open the
firmware's page in the Browser tab.</li>
<li><b>Crashes</b>: a firmware panic is decoded to function, file and line: in the console and in Problems
(double-click opens the line).</li>
<li><b>Debug</b>: click in the editor's margin for a breakpoint, then Debug &gt; Start debugging (Ctrl+Shift+D): it
stops there with an arrow on the line; the Debug tab shows the call stack, variables (double-click to change one)
and watches. F8 continue, F10 step over, F11 step into, Shift+F11 step out, Shift+F8 stop. Debug &gt; GDB server
serves the toolchain's GDB or VS Code instead (File &gt; Set up VS Code writes launch.json and IntelliSense).</li>
<li><b>Profile</b>: Simulation &gt; Profile shows in the Profile tab which functions use the CPU; its checkbox marks
the lines that ran (green) and never ran (red) in the editor.</li>
<li><b>The board</b>: click it (or the empty canvas) for its properties: chip, clock, memory, GPIOs, ADC and
reserved pins; and the faults: ADC noise, a weak Wi-Fi signal, lost packets, a brown-out; per part, an I2C chip that
stops answering or an SD card whose writes fail.</li>
<li><b>Several boards</b>: File &gt; New system makes boards that work together, each with its own sketch; File &gt;
Open system opens one (a folder with <code>system.json</code>): every board in its own window, linked by UART,
ESP-NOW or a shared Wi-Fi network (an address each: TCP, UDP, HTTP between them). File &gt; Edit system adds boards
and links; Ctrl+Shift+F5 runs them all.</li>
<li><b>Scripts and CI</b>: <code>./espsim.sh run PROJECT --expect REGEX</code> builds, runs and exits 0 or 1, no
window needed.</li>
<li><b>Hardware</b>: the Hardware tab flashes the same build to a real board and opens its serial monitor.</li>
<li><b>Agents</b>: Agent &gt; Connect an agent shows how to register the MCP server. Agent actions appear in Activity.</li>
</ol>"""


class MainWindow(QMainWindow):
    def __init__(self, serve_agents: bool = True, board_name: str | None = None):
        """serve_agents: this window is the one the MCP server talks to (one per app). board_name: a board of an
        open system (its other boards in windows of their own), shown in the title."""
        super().__init__()
        self.board_name = board_name
        self.system = None                     # an open system (espsim.system.System), on its first window
        self.system_windows: list = []         # that system's other boards' windows
        self.system_of = None                  # the system this window's board is in (any of its windows)
        self.system_owner = None               # the window that opened it (holds `system`)
        self.setWindowTitle("espSim")
        self.resize(1500, 950)
        self.settings = QSettings("espsim", "espsim")
        self.ws = Workspace()
        self.bridge = Bridge()
        self.ws.add_listener(self.bridge)
        self.bridge.event.connect(self.on_event)
        from .audio import AudioOut
        self.audio = AudioOut(self)
        self.agent_calls = 0
        self.rpc = RpcServer(self.ws, on_call=lambda m, p: self.bridge.event.emit("agent_call", m)) if serve_agents else None
        self.selected: str | None = None
        self._serial_off = 0
        self.device = None
        self._build_widgets()
        self._build_actions()
        self._live = QTimer(self)
        self._live.timeout.connect(self._tick)
        self._live.start(33)
        self._restore()
        self.update_state()

    # ------------------------------------------------------------------ layout
    def _build_widgets(self) -> None:
        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        self.setCentralWidget(self.tabs)
        cw = QWidget()
        cl = QVBoxLayout(cw)
        cl.setContentsMargins(0, 0, 0, 0)
        self.circuit_bar = QToolBar()
        cl.addWidget(self.circuit_bar)
        self.circuit = CircuitView()
        cl.addWidget(self.circuit)
        self.tabs.addTab(cw, icon("circuit-resistor"), "Circuit")
        self.editors = EditorTabs()
        self.tabs.addTab(self.editors, icon("code"), "Code")
        self.analyzer = AnalyzerView()
        self.tabs.addTab(self.analyzer, icon("wave-square"), "Analyzer")
        self.browser = BrowserView()
        self.tabs.addTab(self.browser, icon("world"), "Browser")
        self.hardware = HardwareView()
        self.tabs.addTab(self.hardware, icon("usb"), "Hardware")

        self.files = QTreeWidget()
        self.files.setHeaderHidden(True)
        self.files.itemDoubleClicked.connect(self._open_file_item)
        self.files.setContextMenuPolicy(Qt.CustomContextMenu)
        self.files.customContextMenuRequested.connect(self._files_menu)
        self.palette = Palette(self._palette_add)
        self.inspector = Inspector()
        self.console = Console()
        self.device_console = Console()
        self.build_out = BuildOutput()
        self.problems = Problems()
        self.activity = Activity()
        self.bottom = QTabWidget()
        self.bottom.addTab(self.console, icon("terminal-2"), "Console")
        self.bottom.addTab(self.device_console, icon("usb"), "Device")
        self.bottom.addTab(self.build_out, icon("hammer"), "Build")
        self.bottom.addTab(self.problems, icon("alert-triangle"), "Problems")
        from .plotter import Plotter
        self.plotter = Plotter()
        self.bottom.addTab(self.plotter, icon("wave-square"), "Plotter")
        self.bottom.addTab(self.activity, icon("activity"), "Activity")
        from .panels import ProfileView
        self.profile_view = ProfileView()
        self.profile_view.resetRequested.connect(lambda: self.ws.session and self._safe(lambda: self.ws.profile(reset=True)))
        self.profile_view.enableRequested.connect(lambda: self.a_profile.setChecked(True))
        self.bottom.addTab(self.profile_view, icon("cpu"), "Profile")
        self._make_debugger_ui()
        self.profile_view.lines.toggled.connect(lambda on: None if on else self.editors.set_coverage(None))
        self._profile_at = 0.0

        def dock(title, w, area, name):
            d = QDockWidget(title, self)
            d.setObjectName(name)
            d.setWidget(w)
            self.addDockWidget(area, d)
            return d
        self.d_files = dock("Project", self.files, Qt.LeftDockWidgetArea, "files")
        self.d_parts = dock("Parts", self.palette, Qt.LeftDockWidgetArea, "parts")
        self.d_props = dock("Properties", self.inspector, Qt.RightDockWidgetArea, "props")
        self.d_bottom = dock("Output", self.bottom, Qt.BottomDockWidgetArea, "output")
        self.resizeDocks([self.d_files, self.d_props], [260, 330], Qt.Horizontal)
        self.resizeDocks([self.d_bottom], [260], Qt.Vertical)

        # signals from the widgets
        c = self.circuit
        c.partSelected.connect(self.select_part)
        c.boardSelected.connect(lambda: self.select_part(None))
        c.partMoved.connect(lambda pid, x, y: self._safe(lambda: self.ws.update_part(pid, x=int(x), y=int(y), layout_only=True)))
        c.wireRequested.connect(lambda pid, pin, g: self._safe(lambda: self.ws.update_part(pid, pins={pin: None if g < 0 else g})))
        c.addRequested.connect(lambda t, x, y: self._add_part(t, int(x), int(y)))
        c.deleteRequested.connect(self.delete_part)
        c.duplicateRequested.connect(self.duplicate_part)
        c.buttonChanged.connect(self._button)
        c.switchToggled.connect(self._switch)
        c.analogChanged.connect(lambda pid, v: self.ws.session and self.ws.session.running and self._safe(lambda: self.ws.set_voltage(pid, v)))
        c.keyChanged.connect(lambda pid, k, d: self.ws.session and self.ws.session.running and self._safe(lambda: self.ws.press_key(pid, k, down=d)))
        c.pcTyped.connect(self._pc_typed)
        c.sensorSet.connect(lambda pid, k, v: self.ws.session and self.ws.session.running and self._safe(lambda: self.ws.set_sensor(pid, {k: v})))
        c.encoderTurned.connect(lambda pid, n: self.ws.session and self.ws.session.running and self._safe(lambda: self.ws.turn_encoder(pid, n)))
        c.touched.connect(lambda pid, x, y, d: self.ws.session and self.ws.session.running and self._safe(lambda: self.ws.touch(pid, x, y, d)))
        ins = self.inspector
        ins.system_info_fn = self._system_info
        ins.editSystem.connect(self.edit_system)
        ins.simSettings.connect(self.sim_settings)
        ins.nameChanged.connect(self._rename_project)
        ins.pinChanged.connect(lambda pid, pin, g: self._safe(lambda: self.ws.update_part(pid, pins={pin: None if g < 0 else g})))
        ins.propChanged.connect(lambda pid, k, v: self._safe(lambda: self.ws.update_part(pid, props={k: v})))
        ins.idChanged.connect(self._rename)
        ins.connectPin.connect(self._connect_pin)
        ins.highlightPart.connect(self.circuit.highlight)
        ins.advancedWiring.connect(self._wiring_dialog)
        ins.selectPart.connect(self.select_part)
        ins.deleteRequested.connect(self.delete_part)
        ins.boardChanged.connect(lambda b: self._safe(lambda: self.ws.set_board(b)))
        ins.simConfigChanged.connect(lambda cfg: self._safe(lambda: self.ws.set_sim_config(**cfg)))
        ins.faultRequested.connect(lambda kind, v: self._safe(lambda: (
            self.ws.adc_noise(v) if kind == "adc_noise" else
            self.ws.wifi_conditions(v[0] if v[0] != -40 else None, v[1]) if kind == "wifi" else
            self.ws.brownout())))
        ins.sdBrowse.connect(lambda pid: SdDialog(self.ws, pid, self).exec())
        ins.partText.connect(lambda pid, what, text: self._safe(
            lambda: self.ws.type_on_part(pid, text) if what == "type" else
            self.ws.inject_fault(pid, text) if what == "fault" else self.ws.radio_say(pid, text)))
        ins.sensorChanged.connect(lambda pid, k, v: self._safe(lambda: self.ws.set_sensor(pid, {k: v})))
        self.console.send.connect(self._console_send)
        self.device_console.send.connect(lambda t, end: self.device and self.device.write(t + end))
        self.problems.jump.connect(lambda f, line, col: self.open_file(Path(f), line))
        self.editors.saved.connect(lambda p: self.statusBar().showMessage(f"Saved {Path(p).name}", 3000))
        self.analyzer.exportRequested.connect(self.export_vcd)
        self.analyzer.exportSigrokRequested.connect(self.export_sigrok)
        hw = self.hardware
        hw.flashRequested.connect(self.flash)
        hw.monitorRequested.connect(self.open_monitor)
        hw.monitorStop.connect(self.close_monitor)
        hw.eraseRequested.connect(lambda port: self._hw_task(lambda: flasher.erase_flash(port, self._chip(), lambda l: self.bridge.event.emit("flash_line", l))))
        hw.infoRequested.connect(lambda port: self._hw_task(lambda: flasher.chip_info(port, lambda l: self.bridge.event.emit("flash_line", l))))

        sb = self.statusBar()
        self.st_project = QLabel()
        self.st_sim = QLabel()
        self.st_agent = QLabel()
        for w in (self.st_project, self.st_sim, self.st_agent):
            w.setContentsMargins(8, 0, 8, 0)
            sb.addPermanentWidget(w)
        from PySide6.QtWidgets import QProgressBar
        self.st_progress = QProgressBar()                   # starting a simulation: which step, how far
        self.st_progress.setRange(0, 100)
        self.st_progress.setFixedWidth(320)
        self.st_progress.setTextVisible(True)
        self.st_progress.hide()
        sb.insertPermanentWidget(1, self.st_progress)

    def _act(self, text, icon_name=None, shortcut=None, slot=None, tip=None, checkable=False) -> QAction:
        a = QAction(icon(icon_name) if icon_name else QIcon(), text, self)
        if shortcut:
            a.setShortcut(QKeySequence(shortcut))
        if slot:
            a.triggered.connect(slot)
        if tip:
            a.setToolTip(tip)
            a.setStatusTip(tip)
        a.setCheckable(checkable)
        return a

    # ------------------------------------------------------------------ the debugger
    def _make_debugger_ui(self) -> None:
        """The Debug tab and its actions; breakpoints live in the editor's margin."""
        from PySide6.QtCore import QObject, Signal as _Signal
        from .debug_view import DebugView

        class _Bridge(QObject):
            event = _Signal(str, object)
        self._dbg_bridge = _Bridge()
        self._dbg_bridge.event.connect(self._dbg_event)
        self.dbg = None
        self._dbg_wanted = False
        self._dbg_level = 0
        A = self._act
        self.a_dbg_start = A("Start debugging", "bug", "Ctrl+Shift+D", self.start_debugging,
                             "Run the firmware under the debugger: it stops at the breakpoints set in the editor's margin")
        self.a_dbg_cont = A("Continue", "player-play", "F8", lambda: self._dbg_do("cont"), "Run to the next breakpoint")
        self.a_dbg_pause = A("Pause", "player-pause", None, lambda: self._dbg_do("interrupt"), "Stop where it is")
        self.a_dbg_over = A("Step over", "debug-step-over", "F10", lambda: self._dbg_do("step_over"), "Run the line, calls included")
        self.a_dbg_into = A("Step into", "debug-step-into", "F11", lambda: self._dbg_do("step_into"), "Into the function the line calls")
        self.a_dbg_out = A("Step out", "debug-step-out", "Shift+F11", lambda: self._dbg_do("step_out"), "Run to the end of this function")
        self.a_dbg_restart = A("Restart under the debugger", "refresh", None, self.debug_restart,
                               "Reset the board: the firmware starts again from setup(), breakpoints kept")
        self.a_dbg_stop = A("Stop debugging", "player-stop", "Shift+F8", self.stop_debugging)
        self.debug_view = DebugView({"start": self.a_dbg_start, "continue": self.a_dbg_cont, "pause": self.a_dbg_pause,
                                     "over": self.a_dbg_over, "into": self.a_dbg_into, "out": self.a_dbg_out,
                                     "restart": self.a_dbg_restart, "stop": self.a_dbg_stop})
        self.bottom.addTab(self.debug_view, icon("bug"), "Debug")
        self.debug_view.frameSelected.connect(self._dbg_frame)
        self.debug_view.variableEdited.connect(self._dbg_set_var)
        self.debug_view.watchesChanged.connect(self._dbg_refresh_watches)
        self.editors.breakpointToggled.connect(self._bp_toggled)
        self._dbg_update_actions()

    def _dbg_update_actions(self) -> None:
        d = self.dbg
        on = d is not None
        stopped = on and d.state == "stopped"
        self.a_dbg_start.setEnabled(not on and self.ws.project is not None and not self._dbg_wanted)
        for a in (self.a_dbg_cont, self.a_dbg_over, self.a_dbg_into, self.a_dbg_out):
            a.setEnabled(stopped)
        self.a_dbg_pause.setEnabled(on and d.state == "running")
        self.a_dbg_restart.setEnabled(on)
        self.a_dbg_stop.setEnabled(on or self._dbg_wanted)

    def _bp_file(self) -> Path | None:
        return self.ws.project.root / ".espsim" / "breakpoints.json" if self.ws.project else None

    def _load_breakpoints(self) -> None:
        f = self._bp_file()
        bps = {}
        try:
            raw = json.loads(f.read_text())
            bps = {str(self.ws.project.root / rel): set(lines) for rel, lines in raw.items()}
        except (OSError, ValueError, AttributeError):
            pass
        self.editors.set_all_breakpoints(bps)

    def _save_breakpoints(self) -> None:
        f = self._bp_file()
        if f is None:
            return
        root = self.ws.project.root.resolve()
        out = {}
        for path, lines in self.editors.breakpoints.items():
            try:
                out[str(Path(path).relative_to(root))] = sorted(lines)
            except ValueError:
                out[path] = sorted(lines)
        try:
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(json.dumps(out, indent=1))
        except OSError:
            pass

    def _bp_toggled(self, path: str, line: int, on: bool) -> None:
        self._save_breakpoints()
        d = self.dbg
        if d is None:
            return
        try:
            resume = d.state == "running"
            if resume:                                       # GDB changes breakpoints while the target is stopped
                d.interrupt()
                self._dbg_quiet_stop = True
                import time as _t
                end = _t.time() + 3
                while d.state == "running" and _t.time() < end:
                    _t.sleep(0.02)
            if on:
                r = d.set_breakpoint(path, line)
                if r.get("line") and r["line"] != line:            # moved to the next line with code
                    self.statusBar().showMessage(f"breakpoint at line {line} moved to {r['line']} (the next line with code)", 6000)
            else:
                d.clear_breakpoint(path, line)
            if resume:
                d.cont()
        except Exception as e:
            self.statusBar().showMessage(f"breakpoint: {e}", 8000)

    def clear_breakpoints(self) -> None:
        for path, lines in list(self.editors.breakpoints.items()):
            for line in list(lines):
                for ed in self.editors.editors():
                    if str(ed.path) == path:
                        ed.toggle_breakpoint(line)
                        break
                else:
                    self.editors._bp_toggled(type("E", (), {"path": Path(path)})(), line, False)
        self.editors.set_all_breakpoints({})
        self._save_breakpoints()

    def start_debugging(self) -> None:
        """Debug mode, a GDB server, the toolchain's GDB behind the Debug tab; the breakpoints set, then the board
        reset so the firmware starts from setup() and stops at the first one it reaches."""
        if not self.ws.project or self.dbg is not None:
            return
        from ..gdbserver import gdb_for
        if gdb_for(self.ws.project.board.chip) is None:
            QMessageBox.warning(self, "Start debugging", "The toolchain's GDB for this chip is not installed "
                                "(./start.sh --setup installs the ESP32 core with it).")
            return
        self.save_all()
        self._dbg_wanted = True
        self.debug_view.show_status("Starting: building if needed, then the simulation in debug mode (slower)...")
        self.d_bottom.show()
        self.bottom.setCurrentWidget(self.debug_view)
        if not self.ws.project.data["sim"].get("gdb"):
            self._safe(lambda: self.ws.set_sim_config(gdb=True))
        if getattr(self.ws, "gdb_server", None):
            self.ws.gdb_server.close()
            self.ws.gdb_server = None
        self.run(restart=bool(self.ws.session and self.ws.session.running))
        self._dbg_update_actions()

    def _attach_debugger(self, r: dict) -> None:
        from ..debugger import Debugger
        self.debug_view.show_status(f"Connecting the debugger (GDB server on port {r['port']})...")
        d = Debugger(r["gdb"], r["elf"], r["port"], on_event=lambda k, v: self._dbg_bridge.event.emit(k, v),
                     source_map=r.get("source_map"), rom_elf=r.get("rom_elf"))
        self._dbg_attaching = True

        def started(_):
            self.dbg = d
            self._dbg_attaching = False
            for path, lines in self.editors.breakpoints.items():
                for line in sorted(lines):
                    try:
                        d.set_breakpoint(path, line)
                    except Exception as e:
                        self.debug_view.show_status(f"breakpoint {Path(path).name}:{line}: {e}")
            try:
                d.cont()
                self.ws.reset()                               # from the start: breakpoints in setup() are reached
            except Exception as e:
                self.debug_view.show_status(f"could not run: {e}")
            n = sum(len(v) for v in self.editors.breakpoints.values())
            self.debug_view.show_status(f"Running under the debugger ({n} breakpoint(s)). Pause stops it where it is.")
            self._dbg_update_actions()

        def failed(e):
            self._dbg_attaching = False
            d.close()
            self.debug_view.show_status(f"The debugger could not connect: {e}")
            self._dbg_update_actions()
        run_async(lambda: d.start(), started, failed)

    def _dbg_event(self, kind: str, data) -> None:
        d = self.dbg
        if kind == "output":
            return
        if kind == "stopped":
            if data.get("reason") == "attached" or getattr(self, "_dbg_attaching", False):
                return                                        # the connect's own stop: it runs on at once
            if getattr(self, "_dbg_quiet_stop", False):       # a pause to change a breakpoint
                self._dbg_quiet_stop = False
                return
            self._dbg_level = 0
            file, line = data.get("file"), data.get("line")
            self.editors.set_exec(file, line)
            if file and line and Path(file).exists():
                self.tabs.setCurrentWidget(self.editors)
            self.d_bottom.show()
            self.bottom.setCurrentWidget(self.debug_view)
            why = {"breakpoint-hit": "breakpoint", "end-stepping-range": "step", "function-finished": "step out",
                   "watchpoint-trigger": "watchpoint", "signal-received": "paused"}.get(data.get("reason"), data.get("reason"))
            where = f"{Path(file).name}:{line}" if file and line else data.get("addr", "")
            self.debug_view.show_status(f"Stopped ({why}) in {data.get('func') or '??'}  {where}")
            self._dbg_refresh()
        elif kind == "running":
            self.editors.set_exec(None, None)
            self.debug_view.show_status("Running under the debugger. Pause stops it where it is.")
        elif kind == "exited":
            if d is not None:
                self._dbg_cleanup("The debugger disconnected (the simulation stopped).")
        self._dbg_update_actions()
        self.a_pause.setEnabled(self.dbg is None and bool(self.ws.session and self.ws.session.running))

    def _dbg_refresh(self) -> None:
        d = self.dbg
        if not d or d.state != "stopped":
            return
        try:
            self.debug_view.show_stack(d.stack(), self._dbg_level)
            self.debug_view.show_variables(d.variables(self._dbg_level))
        except Exception as e:
            self.debug_view.show_status(f"{self.debug_view.status.text()}  ({e})")
        self._dbg_refresh_watches()

    def _dbg_refresh_watches(self) -> None:
        d = self.dbg
        vals = {}
        if d and d.state == "stopped":
            vals = {e: d.evaluate(e, self._dbg_level) for e in self.debug_view.watches}
        self.debug_view.show_watches(vals)

    def _dbg_frame(self, level: int) -> None:
        d = self.dbg
        if not d or d.state != "stopped":
            return
        self._dbg_level = level
        try:
            f = d.stack()[level]
            if f.get("file") and f.get("line") and Path(f["file"]).exists():
                self.open_file(Path(f["file"]), f["line"])
            self.debug_view.show_variables(d.variables(level))
        except Exception as e:
            self.statusBar().showMessage(f"frame {level}: {e}", 6000)
        self._dbg_refresh_watches()

    def _dbg_set_var(self, name: str, value: str) -> None:
        d = self.dbg
        if not d or d.state != "stopped":
            return
        try:
            d.cmd(f"-stack-select-frame {self._dbg_level}")
            d.set_variable(name, value)
            self.statusBar().showMessage(f"{name} = {d.evaluate(name, self._dbg_level)}", 5000)
        except Exception as e:
            self.statusBar().showMessage(f"{name} = {value}: {e}", 8000)
        self._dbg_refresh()

    def _dbg_do(self, what: str) -> None:
        d = self.dbg
        if not d:
            return
        try:
            getattr(d, what)()
        except Exception as e:
            self.statusBar().showMessage(f"debugger: {e}", 6000)
        self._dbg_update_actions()

    def debug_restart(self) -> None:
        d = self.dbg
        if not d:
            return
        try:
            if d.state == "stopped":
                d.cont()
            self.ws.reset()
        except Exception as e:
            self.statusBar().showMessage(f"restart: {e}", 6000)

    def _dbg_cleanup(self, message: str) -> None:
        d, self.dbg = self.dbg, None
        if d is not None:
            try:
                d.close()
            except Exception:
                pass
        self.editors.set_exec(None, None)
        self.debug_view.clear()
        self.debug_view.show_status(message)
        self._dbg_update_actions()

    def stop_debugging(self, message: str = "Not debugging. Breakpoints stay in the editor's margin for the next time.") -> None:
        """Detach, leave debug mode and stop the simulation (Run starts it again at full speed)."""
        self._dbg_wanted = False
        self._dbg_cleanup(message)
        if getattr(self.ws, "gdb_server", None):
            self.ws.gdb_server.close()
            self.ws.gdb_server = None
        if self.ws.project and self.ws.project.data["sim"].get("gdb"):
            self._safe(lambda: self.ws.set_sim_config(gdb=False))
        if self.ws.session and self.ws.session.running:
            self._safe(self.ws.stop_sim)
        self.update_state()

    def _build_actions(self) -> None:
        A = self._act
        self.a_start = A("Start page", "home", None, self.show_start_page, "Recent projects, examples, a new project...")
        self.a_new = A("New project...", "file-plus", "Ctrl+N", self.new_project)
        self.a_open = A("Open project...", "folder-open", "Ctrl+O", self.open_project_dialog)
        self.a_vscode = A("Set up VS Code", "code", None, self.setup_vscode,
                          "Debugging through espSim's GDB server and IntelliSense for this project (.vscode)")
        self.a_open_system = A("Open system (several boards)...", "folder-open", None, self.open_system_dialog,
                               "A folder with system.json: every board in a window of its own, wired to each other")
        self.a_run_all = A("Run all boards", "player-play", "Ctrl+Shift+F5", self.run_all_boards, "Start every board of the open system")
        self.a_stop_all = A("Stop all boards", "player-stop", None, self.stop_all_boards, "Stop every board of the open system")
        self.a_new_system = A("New system (several boards)...", "file-plus", None, self.new_system,
                              "Boards that work together, each with its own sketch, linked by UART, ESP-NOW or Wi-Fi")
        self.a_edit_system = A("Edit system...", "settings", None, self.edit_system,
                               "Add or remove boards, change the links between them")
        self.a_save = A("Save all", "device-floppy", "Ctrl+Shift+S", self.save_all)
        self.a_save_copy = A("Save a copy as...", "copy", None, self.save_copy_as,
                             "The project (or the whole system) in a new folder, then work on the copy")
        self.a_close = A("Close project", None, None, self.close_project)
        self.a_export = A("Share as zip...", "download", None, self.export_project, "The project in one zip file to share")
        self.a_wiring = A("Export wiring list...", "list", None, self.export_wiring,
                          "The parts and every connection as a Markdown table, to build the circuit for real")
        self.a_sim_settings = A("Settings...", "settings", None, self.sim_settings,
                                "Access points, networks and Bluetooth devices around, the console, flash and PSRAM")
        self.a_import = A("Open a shared zip...", "folder-open", None, self.import_project)
        self.a_wokwi = A("Import a Wokwi project...", "folder-open", None, self.import_wokwi)
        self.a_quit = A("Quit", None, "Ctrl+Q", self.close)
        self.a_build = A("Build", "hammer", "Ctrl+B", lambda: self.build(False), "Compile the firmware")
        self.a_clean = A("Clean build", None, None, lambda: self.build(True))
        self.a_cancel = A("Cancel build", "x", None, self.ws.cancel_build)
        self.a_libs = A("Libraries...", "books", "Ctrl+Shift+L", lambda: LibrariesDialog(self.ws, self).exec())
        self.a_menuconfig = A("menuconfig (ESP-IDF)...", "adjustments-horizontal", None, self.menuconfig,
                              "Configure the ESP-IDF project (sdkconfig) in a terminal")
        self.a_run = A("Run", "player-play", "F5", self.run, "Save, build if needed and start the simulation")
        self.a_stop = A("Stop", "player-stop", "Shift+F5", lambda: self._safe(self.ws.stop_sim))
        self.a_restart = A("Restart", "refresh", "Ctrl+F5", lambda: self.run(restart=True), "Restart the simulation")
        self.a_pause = A("Pause", "player-pause", "F6", self.toggle_pause, checkable=True)
        self.a_reset = A("Reset board (EN)", "power", "Ctrl+R", lambda: self._safe(self.ws.reset))
        self.a_runfor = A("Run for...", "player-track-next", None, self.run_for)
        self.a_profile = A("Profile", "cpu", None, None, "Count where the CPU's time goes, by function (restarts the "
                           "simulation; about 25 % slower). The Profile tab shows it.", checkable=True)
        self.a_profile.toggled.connect(self._set_profiling)
        self.a_gdb = A("GDB server (for a terminal or VS Code)", "terminal-2", None, None, "The toolchain's GDB or VS Code "
                       "debugs through it (restarts the simulation in debug mode, which runs much slower). The Debug "
                       "menu's own debugger needs nothing else", checkable=True)
        self.a_gdb.toggled.connect(self._set_gdb)
        self.a_erase = A("Erase simulated flash", "eraser", None, self._erase_flash,
                         "Forget the board's flash (saved settings, LittleFS files); SD images are kept")
        self.a_shot = A("Screenshot", "camera", "F9", self.screenshot, "Save a picture of the board")
        self.a_rec = A("Record video", "player-record", "Ctrl+F10", self.toggle_record, "Record the board to MP4", checkable=True)
        self.a_auto_restart = A("Restart on circuit change", None, None, lambda on: setattr(self.ws, "auto_restart", on), checkable=True)
        self.a_auto_rebuild = A("Rebuild on source change", None, None, lambda on: setattr(self.ws, "auto_rebuild", on), checkable=True)
        self.a_auto_restart.setChecked(True)
        self.a_auto_rebuild.setChecked(True)
        self.a_flash = A("Flash to board", "bolt", "Ctrl+U", lambda: self.tabs.setCurrentWidget(self.hardware), "Open the Hardware tab")
        self.a_agent = A("Connect an agent (MCP)...", "robot", None, lambda: AgentDialog(self.rpc.port, self).exec())
        self.a_guide = A("Quick guide", "help", "F1", lambda: QMessageBox.information(self, "espSim", QUICK_GUIDE))
        self.a_about = A("About", "info-circle", None, self.about)
        # circuit editing: the shortcuts act on the canvas only (the code editor keeps its own undo/copy/paste)
        self.a_undo = A("Undo", "arrow-back-up", "Ctrl+Z", lambda: self._safe(lambda: self.ws.undo()), "Undo the last change to the circuit")
        self.a_redo = A("Redo", "arrow-forward-up", "Ctrl+Y", lambda: self._safe(lambda: self.ws.redo()), "Redo")
        self.a_copy = A("Copy part", "copy", "Ctrl+C", self.copy_part, "Copy the selected part (it can be pasted in another project too)")
        self.a_paste = A("Paste part", "clipboard", "Ctrl+V", self.paste_part, "Paste a copied part: new name, free place, free pins")
        self.a_dup = A("Duplicate part", None, "Ctrl+D", lambda: self.selected and self.duplicate_part(self.selected))
        self.a_del = A("Delete part", "trash", "Delete", self.delete_selected, "Delete the selected part(s)")
        for a in (self.a_undo, self.a_redo, self.a_copy, self.a_paste, self.a_dup, self.a_del):
            a.setShortcutContext(Qt.WidgetWithChildrenShortcut)
            self.circuit.addAction(a)
        self.a_redo.setShortcuts([QKeySequence("Ctrl+Y"), QKeySequence("Ctrl+Shift+Z")])
        self.a_folder = A("Open project folder", "folder-open", None, lambda: self.ws.project and QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.ws.project.root))))

        m = self.menuBar()
        f = m.addMenu("&File")
        for a in (self.a_start, self.a_new, self.a_open, self.a_new_system, self.a_open_system, self.a_edit_system):
            f.addAction(a)
        self.recent_menu = f.addMenu("Open recent")
        self.recent_menu.aboutToShow.connect(self._fill_recent)
        f.addSeparator()
        for a in (self.a_save, self.a_save_copy, self.a_folder, self.a_vscode, self.a_close):
            f.addAction(a)
        f.addSeparator()
        for a in (self.a_export, self.a_wiring, self.a_import, self.a_wokwi):
            f.addAction(a)
        f.addSeparator()
        f.addAction(self.a_quit)
        e = m.addMenu("&Edit")
        for a in (self.a_undo, self.a_redo):
            e.addAction(a)
        e.addSeparator()
        for a in (self.a_copy, self.a_paste, self.a_dup, self.a_del):
            e.addAction(a)
        b = m.addMenu("&Build")
        for a in (self.a_build, self.a_clean, self.a_cancel):
            b.addAction(a)
        b.addSeparator()
        b.addAction(self.a_libs)
        b.addAction(self.a_menuconfig)
        s = m.addMenu("&Simulation")
        for a in (self.a_run, self.a_run_all, self.a_stop_all, self.a_pause, self.a_restart, self.a_stop, self.a_reset, self.a_runfor, self.a_erase,
                  self.a_profile, self.a_sim_settings):
            s.addAction(a)
        nz = s.addMenu("ADC noise")
        for mv in (0, 5, 20, 100):
            nz.addAction(A("off" if mv == 0 else f"{mv} mV", None, None, lambda _=False, mv=mv: self.ws.session and self._safe(lambda: self.ws.adc_noise(mv)),
                           "Random noise on every ADC reading"))
        st = s.addMenu("Step (then pause)")
        for ms, key in ((1, "F6"), (10, "Shift+F6"), (100, "Ctrl+F6")):
            st.addAction(A(f"{ms} ms", None, key, lambda _=False, ms=ms: self.ws.session and self._safe(lambda: self.ws.step(ms)),
                           f"Run {ms} emulated ms and pause"))
        s.addSeparator()
        s.addAction(self.a_shot)
        s.addAction(self.a_rec)
        s.addAction(A("Save Wi-Fi capture (pcap)...", "download", None, self.save_pcap, "The firmware's network traffic, for Wireshark"))
        self.a_dark = A("Dark theme", None, None, self.toggle_dark, "Dark colours (from the next start)", checkable=True)
        from .common import is_dark
        self.a_dark.setChecked(is_dark())
        self.a_rectest = A("Record a test", None, None, self.toggle_record_test,
                           "Note the inputs you give the simulation, then save them as a pytest file", checkable=True)
        s.addAction(self.a_rectest)
        sv = s.addMenu("Saved states")
        sv.addAction(A("Save state...", None, "Ctrl+Alt+S", self.save_state, "Keep this moment of the simulation to come back to"))
        sv.addAction(A("Restore state...", None, "Ctrl+Alt+R", self.restore_state, "Back to a saved moment (the run replayed to it)"))
        for secs in (1, 5, 30):
            sv.addAction(A(f"Rewind {secs} s", None, "Ctrl+Alt+Left" if secs == 5 else None,
                           lambda _=False, secs=secs: self._rewind(secs), f"Back {secs} emulated seconds in this run"))
        s.addAction(A("Power estimate...", None, None, self.power_estimate, "Typical currents of the chip and the parts, battery life"))
        lu = s.addMenu("Live update")
        lu.addAction(self.a_auto_restart)
        lu.addAction(self.a_auto_rebuild)
        dm = m.addMenu("&Debug")
        for a in (self.a_dbg_start, self.a_dbg_cont, self.a_dbg_pause, self.a_dbg_over, self.a_dbg_into, self.a_dbg_out,
                  self.a_dbg_restart, self.a_dbg_stop):
            dm.addAction(a)
        dm.addSeparator()
        dm.addAction(A("Clear all breakpoints", "trash", None, self.clear_breakpoints))
        dm.addAction(self.a_gdb)
        h = m.addMenu("&Hardware")
        h.addAction(self.a_flash)
        v = m.addMenu("&View")
        for d in (self.d_files, self.d_parts, self.d_props, self.d_bottom):
            v.addAction(d.toggleViewAction())
        v.addSeparator()
        v.addAction(self.a_dark)
        ag = m.addMenu("&Agent")
        ag.addAction(self.a_agent)
        ag.addAction(A("Show activity", "activity", None, lambda: (self.d_bottom.show(), self.bottom.setCurrentWidget(self.activity))))
        hm = m.addMenu("&Help")
        hm.addAction(self.a_guide)
        hm.addAction(A("Check installation", "check", None, self.doctor,
                       "Python, the engine, toolchains, ports and engines left running (as ./espsim.sh doctor)"))
        hm.addAction(self.a_about)

        tb = QToolBar("Main")
        tb.setObjectName("main-toolbar")
        tb.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.addToolBar(tb)
        for a in (self.a_new, self.a_open, self.a_save, None, self.a_build, self.a_run, self.a_pause, self.a_stop,
                  self.a_restart, self.a_reset, None, self.a_shot, self.a_rec, None, self.a_flash, self.a_agent):
            tb.addSeparator() if a is None else tb.addAction(a)
        self.speed_box = QComboBox()
        for v in (0.1, 0.25, 0.5, 1, 2, 5, 10):
            self.speed_box.addItem(f"x{v:g}", v)
        self.speed_box.setCurrentIndex(3)
        self.speed_box.setToolTip("Simulation speed: emulated time per real second")
        self.speed_box.currentIndexChanged.connect(lambda _: self.ws.session and self._safe(lambda: self.ws.set_speed(self.speed_box.currentData())))
        tb.addWidget(self.speed_box)
        cb = self.circuit_bar
        cb.addAction(A("Zoom in", "zoom-in", "Ctrl+=", lambda: self.circuit.zoom(1.2)))
        cb.addAction(A("Zoom out", "zoom-out", "Ctrl+-", lambda: self.circuit.zoom(1 / 1.2)))
        cb.addAction(A("Actual size", "zoom-reset", "Ctrl+0", self.circuit.zoom_reset))
        cb.addAction(A("Fit", "arrows-maximize", None, self.circuit.fit))
        cb.addAction(A("Auto arrange", "layout-grid", None, lambda: self._safe(self.ws.arrange) and QTimer.singleShot(50, self.circuit.fit)))
        cb.addSeparator()
        cb.addAction(A("Board settings", "settings", None, lambda: self.select_part(None)))
        hint = QLabel("  Drag parts from the Parts panel. Drag a pin square onto a board pin to wire it. Ctrl+wheel zooms.")
        hint.setStyleSheet("color: #666")
        cb.addWidget(hint)

    # ------------------------------------------------------------------ state
    def _restore(self) -> None:
        g = self.settings.value("geometry")
        if g:
            self.restoreGeometry(g)
        st = self.settings.value("state")
        if st:
            self.restoreState(st)

    def update_state(self) -> None:
        has = self.ws.project is not None
        s = self.ws.session
        running = bool(s and s.running)
        for a in (self.a_erase, self.a_save, self.a_save_copy, self.a_wiring, self.a_sim_settings, self.a_close, self.a_build, self.a_clean, self.a_run, self.a_restart, self.a_folder, self.a_libs):
            a.setEnabled(has)
        for a in (self.a_stop, self.a_pause, self.a_reset, self.a_runfor, self.a_shot, self.a_rec):
            a.setEnabled(running)
        self.d_parts.setEnabled(has)
        idf = has and self.ws.project.framework == "esp-idf"
        self.a_libs.setEnabled(has and not idf)
        self.a_run_all.setEnabled(bool(self.system or self.system_of))
        self.a_stop_all.setEnabled(bool(self.system or self.system_of))
        self.a_edit_system.setEnabled(bool(self.system_of))
        self.a_gdb.blockSignals(True)
        self.a_gdb.setChecked(bool(has and self.ws.project.data["sim"].get("gdb")))
        self.a_gdb.setEnabled(has)
        self.a_gdb.blockSignals(False)
        if hasattr(self, "debug_view"):
            self._dbg_update_actions()
            if self.dbg is not None:                  # the debugger holds the chip: its own Pause/Continue only
                self.a_pause.setEnabled(False)
        self.a_profile.blockSignals(True)
        self.a_profile.setChecked(bool(has and self.ws.project.data["sim"].get("profile")))
        self.a_profile.setEnabled(has)
        self.a_profile.blockSignals(False)
        self.a_agent.setEnabled(self.rpc is not None)
        self.a_menuconfig.setEnabled(idf)
        if has:
            p = self.ws.project
            self.setWindowTitle((f"[{self.board_name}] " if self.board_name else "") + f"{p.name} - espSim")
            self.st_project.setText(f"{p.name}  |  {p.board.label}  |  { {'esp-idf': 'ESP-IDF', 'micropython': 'MicroPython'}.get(p.framework, 'Arduino') }")
        else:
            self.setWindowTitle("espSim")
            self.st_project.setText("no project")
        if not running:
            self.st_sim.setText("simulation stopped")
        self.st_agent.setText(f"agent: {self.agent_calls} calls" if self.agent_calls else "agent: idle")

    def _set_profiling(self, on: bool) -> None:
        if not self.ws.project or bool(self.ws.project.data["sim"].get("profile")) == on:
            return
        self._safe(lambda: self.ws.set_sim_config(profile=on))
        if self.ws.session and self.ws.session.running:
            self.run(restart=True)
        if on:
            self.d_bottom.show()
            self.bottom.setCurrentWidget(self.profile_view)

    def _set_gdb(self, on: bool) -> None:
        if not self.ws.project or bool(self.ws.project.data["sim"].get("gdb")) == on:
            return
        self._safe(lambda: self.ws.set_sim_config(gdb=on))
        if on:
            self._gdb_pending = True                       # the server starts when the debug-mode run is up
            self.run(restart=bool(self.ws.session and self.ws.session.running))
        elif getattr(self.ws, "gdb_server", None):
            self.ws.gdb_server.close()
            self.ws.gdb_server = None
            if self.ws.session and self.ws.session.running:
                self.run(restart=True)

    def _gdb_ready(self) -> None:
        """The debug-mode run is up: start the server and say how to connect."""
        self._gdb_pending = False
        import socket
        port = 3333
        for cand in range(3333, 3353):                     # the usual port, or the next free one
            with socket.socket() as t:
                try:
                    t.bind(("127.0.0.1", cand))
                    port = cand
                    break
                except OSError:
                    continue
        r = self._safe(lambda: self.ws.start_gdb(port))
        if not r:
            self._dbg_wanted = False
            return
        if getattr(self, "_dbg_wanted", False):          # Start debugging: the in-app debugger connects to it
            self._dbg_wanted = False
            self._attach_debugger(r)
            return
        launch = ('{\n  "name": "espSim",\n  "type": "cppdbg",\n  "request": "launch",\n  "program": "%s",\n'
                  '  "MIMode": "gdb",\n  "miDebuggerPath": "%s",\n  "miDebuggerServerAddress": "localhost:%d",\n'
                  '  "cwd": "%s"%s\n}') % (r["elf"], r["gdb"], r["port"], self.ws.project.root,
                                          "".join(f',\n  "sourceFileMap": {{"{a}": "{b}"}}' for a, b in r.get("source_map", {}).items()))
        self.build_out.add(f"GDB server on port {r['port']}. In a terminal:\n  {r['command']}\n"
                           f"VS Code (C/C++ extension), launch.json:\n{launch}")
        self.d_bottom.show()
        self.bottom.setCurrentWidget(self.build_out)
        self.statusBar().showMessage(f"GDB server on localhost:{r['port']} (the Build tab says how to connect)", 15000)

    def _refresh_profile(self) -> None:
        import time as _time
        if self.bottom.currentWidget() is not self.profile_view or _time.time() - self._profile_at < 2.0:
            return
        self._profile_at = _time.time()
        s = self.ws.session
        if not (s and s.running and s.opt.profile):
            self.profile_view.set_profile(None)
            return
        run_async(lambda: s.profile(), self.profile_view.set_profile, lambda e: print("profile refresh:", e))
        if self.profile_view.lines.isChecked():
            run_async(lambda: self.ws.coverage(), self.editors.set_coverage, lambda e: print("coverage:", e))

    def _tick(self) -> None:
        s = self.ws.session
        if not s:
            return
        self._refresh_profile()
        self.circuit.update_live(s)
        text, off = s.serial_text(self._serial_off)
        if text:
            self.console.sim_time = s.sim_time
            self.console.write(text, s.sim_time)
            self.plotter.feed(text, s.sim_time)
        self._serial_off = off
        if s.running:
            st = s.stat
            sp = st.get("speed")
            sleep = {1: "  light sleep", 2: "  deep sleep"}.get(int((s.stat or {}).get("sleep") or 0), "")
            self.st_sim.setText(f"{'PAUSED' if s.paused else 'running'}  t = {s.sim_time:8.2f} s" + (f"  x{sp:.2f}" if sp else "") + sleep)

    # ------------------------------------------------------------------ events
    def on_event(self, kind: str, payload) -> None:
        if kind == "project":
            self._update_undo()
            reason = (payload or {}).get("reason")
            if reason == "layout":
                return
            self.reload_project_views()
            if reason == "external":
                self.statusBar().showMessage("espsim.json changed on disk: reloaded", 4000)
        elif kind == "activity":
            self.activity.add(payload)
            if payload["origin"] == "agent":
                self.statusBar().showMessage(f"Agent: {payload['action']} {payload.get('detail', '')}"[:160], 5000)
        elif kind == "agent_call":
            self.agent_calls += 1
            self.update_state()
        elif kind == "build_start":
            if not self.st_progress.isVisible():            # a build of its own; during a start keep the start's lines
                self.build_out.clear()
            self.d_bottom.show()
            self.bottom.setCurrentWidget(self.build_out)
            self.statusBar().showMessage("Building...")
        elif kind == "build_line":
            self.build_out.add(payload)
        elif kind == "build_done":
            ok = payload["ok"]
            self.editors.set_diagnostics(payload["diagnostics"])
            self.problems.set_items(payload["diagnostics"], self.ws.validate() if self.ws.project else [])
            size = payload.get("size") or {}                  # (IDF builds report flash only; MicroPython neither)
            use = ", ".join(f"{k} {size[f'{k.lower()}_pct']} %" for k in ("flash", "RAM") if f"{k.lower()}_pct" in size)
            self.statusBar().showMessage(("Build succeeded" if ok else "Build FAILED") + f" in {payload['seconds']:.1f} s"
                                         + (f"  ({use})" if use else ""), 8000)
            if not ok:
                self.bottom.setCurrentWidget(self.problems)
        elif kind == "start_progress":
            from PySide6.QtCore import QTimer
            frac = payload["frac"]
            self.st_progress.setValue(int(frac * 100))
            fm = self.st_progress.fontMetrics()                 # the bar's width: a long step is elided, not drawn past it
            self.st_progress.setFormat(fm.elidedText(payload["msg"], Qt.ElideRight, self.st_progress.width() - 16).replace("%", "%%"))
            self.st_progress.setToolTip(payload["msg"])
            self.st_progress.show()
            self.st_sim.setText("starting..." if frac < 1 else self.st_sim.text())
            self.build_out.add(payload["line"])
            if frac >= 1:
                QTimer.singleShot(3000, self.st_progress.hide)
        elif kind == "sim_started":
            s = self.ws.session
            self._serial_off = 0
            if self.speed_box.currentData() != 1:                 # a restart keeps the chosen speed
                self._safe(lambda: self.ws.set_speed(self.speed_box.currentData()))
            self.console.note(f"simulation started ({self.ws.project.board.label})")
            self.circuit.clear_live()
            self.circuit.set_running(True)
            self.analyzer.part_types = {q["id"]: q["type"] for q in self.ws.project.parts}
            self.analyzer.set_session(s, s.pin_names)
            self.browser.set_targets(s.opt.hostfwd, s.port)       # the ports really used (a busy one moves)
            self.a_pause.setChecked(False)
            if self.bottom.currentWidget() is not self.profile_view:     # someone watching the profile keeps it
                self.bottom.setCurrentWidget(self.console)
            if getattr(self, "_gdb_pending", False) or (s.opt.gdb and not getattr(self.ws, "gdb_server", None)):
                self._gdb_ready()
            self.update_state()
        elif kind == "sim_stopped":
            self.audio.close()
            if getattr(self, "dbg", None) is not None:      # the simulation went (Stop, a crash): so does debugging
                self.stop_debugging(message="The simulation stopped, so debugging ended. Breakpoints stay in the margin.")
            self.circuit.set_running(False)
            self.console.note("simulation stopped")
            self.a_rec.setChecked(False)
            self.update_state()
        elif kind == "sim":
            k, v = payload
            if k == "paused":
                self.a_pause.setChecked(bool(v))
                self.a_pause.setText("Resume" if v else "Pause")
            elif k == "exited":
                self.circuit.set_running(False)
                self.console.note(f"the engine exited (code {v})")
                self.update_state()
            elif k == "engine":
                self.build_out.add(f"[engine] {v}")
            elif k == "crash":                               # decoded panic: console, Problems, status bar
                self.console.note(v["text"])
                self.problems.add_crash(v)
                self.statusBar().showMessage("Firmware crashed: " + v["text"].splitlines()[0][7:] + "  (see Problems)", 15000)
            elif k == "audio" and self.ws.session and self.ws.project:
                spk = next((q for q in self.ws.project.parts if q.get("type") == "max98357a"), None)
                if spk:
                    self.audio.set_volume(float(spk.get("volume", 80)) / 100)
                    self.audio.feed(v, self.ws.session.audio_rate)
        elif kind in ("file_written", "source_changed"):
            path = payload["path"] if isinstance(payload, dict) else payload
            self.editors.file_changed_on_disk(path)
            self.refresh_files()
        elif kind == "error":
            self.statusBar().showMessage(str(payload)[:200], 8000)
            self.activity.add({"time": "", "origin": "app", "action": "error", "detail": str(payload)})
        elif kind == "flash_line":
            self.hardware.add_line(payload)
        elif kind == "flash_done":
            self.statusBar().showMessage("Flash done" if payload else "Flash FAILED", 8000)
        elif kind == "recording":
            self.a_rec.setChecked(bool(payload))
        elif kind == "device_data":
            self.device_console.write(payload)
        elif kind == "device_closed":
            self.device_console.note(f"port closed: {payload}")
            self.hardware.mon_btn.setChecked(False)

    # ------------------------------------------------------------------ project
    def reload_project_views(self) -> None:
        p = self.ws.project
        if p is None:
            self.circuit.scene().clear()
            self.circuit.items_by_id.clear()
            self.circuit.board = None
            self.files.clear()
            self.inspector.show_project(None, None)
            self.update_state()
            return
        self.circuit.load(p)
        if self.selected and self.selected not in self.circuit.items_by_id:
            self.selected = None
        self.circuit.select(self.selected)
        self.inspector.show_project(p, self.selected)
        self.refresh_files()
        self.problems.set_items(self.ws.last_build.as_dict()["diagnostics"] if self.ws.last_build else [], self.ws.validate())
        self.update_state()

    def refresh_files(self) -> None:
        if not self.ws.project:
            return
        self.files.clear()
        root = QTreeWidgetItem([self.ws.project.name])
        root.setIcon(0, icon("folder-open"))
        self.files.addTopLevelItem(root)
        nodes = {"": root}
        for rel in self.ws.list_files():
            parts = rel.split("/")
            for i in range(1, len(parts)):
                key = "/".join(parts[:i])
                if key not in nodes:
                    n = QTreeWidgetItem([parts[i - 1]])
                    n.setData(0, Qt.UserRole + 1, key)
                    n.setIcon(0, icon("folder-open", "#7a6a2a"))
                    nodes["/".join(parts[:i - 1])].addChild(n)
                    nodes[key] = n
            it = QTreeWidgetItem([parts[-1]])
            it.setData(0, Qt.UserRole, rel)
            it.setIcon(0, icon("file-code" if rel.endswith((".ino", ".cpp", ".h", ".c")) else "file-text", "#555"))
            nodes["/".join(parts[:-1])].addChild(it)
        self.files.expandAll()

    # ---- the project tree's menu: new file, rename, delete
    def _files_menu(self, pos) -> None:
        if not self.ws.project:
            return
        from PySide6.QtWidgets import QMenu
        p = self.ws.project
        it = self.files.itemAt(pos)
        rel = it.data(0, Qt.UserRole) if it else None
        folder_rel = (it.data(0, Qt.UserRole + 1) if it else None)
        if rel:
            folder_rel = str(Path(rel).parent) if str(Path(rel).parent) != "." else ""
        elif folder_rel is None:                     # the project itself, or empty space: the sketch folder
            folder_rel = str(p.sketch_dir.relative_to(p.root))
        m = QMenu(self)
        m.addAction(icon("file-plus"), f"New file in {folder_rel or p.name}/...").triggered.connect(
            lambda: self._new_file(folder_rel))
        if rel:
            m.addAction(icon("file-code"), "Open").triggered.connect(lambda: self.open_file(p.root / rel))
            main = (p.root / rel).resolve() == p.sketch_main().resolve() or rel == "espsim.json"
            a = m.addAction("Rename...")
            a.triggered.connect(lambda: self._rename_file(rel))
            a.setEnabled(not main)
            d = m.addAction(icon("trash"), "Delete")
            d.triggered.connect(lambda: self._delete_file(rel))
            d.setEnabled(not main)
            if main:
                a.setToolTip("The main sketch keeps its folder's name (Arduino needs that); espsim.json is the project")
        m.addSeparator()
        target = p.root / (rel or folder_rel)
        m.addAction(icon("folder-open"), "Show in the file manager").triggered.connect(
            lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(target if target.is_dir() else target.parent))))
        m.exec(self.files.viewport().mapToGlobal(pos))

    def _new_file(self, folder_rel: str) -> None:
        p = self.ws.project
        name, ok = QInputDialog.getText(self, "New file", f"File name in {folder_rel or p.name}/ (e.g. sensors.h, sensors.cpp):")
        name = name.strip()
        if not ok or not name:
            return
        if "/" in name or name.startswith("."):
            QMessageBox.warning(self, "New file", "A plain file name, without folders.")
            return
        f = p.root / folder_rel / name
        if f.exists():
            QMessageBox.warning(self, "New file", f"{f.name} exists already.")
            return
        body = (f"#pragma once\n// {name}\n\n" if f.suffix in (".h", ".hpp")
                else f'#include <Arduino.h>\n// {name}\n\n' if f.suffix == ".cpp" and p.framework != "esp-idf" else "")
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(body)
        self.refresh_files()
        self.open_file(f)

    def _rename_file(self, rel: str) -> None:
        p = self.ws.project
        old = p.root / rel
        name, ok = QInputDialog.getText(self, "Rename", f"New name for {old.name}:", text=old.name)
        name = name.strip()
        if not ok or not name or name == old.name:
            return
        new = old.with_name(name)
        if "/" in name or new.exists():
            QMessageBox.warning(self, "Rename", f"{name}: not a plain file name, or it exists already.")
            return
        if not self.editors.close_path(old):
            return
        old.rename(new)
        self.refresh_files()
        self.open_file(new)

    def _delete_file(self, rel: str) -> None:
        p = self.ws.project
        f = p.root / rel
        if QMessageBox.question(self, "Delete file", f"Delete {rel}? This cannot be undone.") != QMessageBox.Yes:
            return
        self.editors.close_path(f, ask=False)
        try:
            f.unlink()
        except OSError as e:
            QMessageBox.warning(self, "Delete file", str(e))
        self.refresh_files()

    def _open_file_item(self, it, _col) -> None:
        rel = it.data(0, Qt.UserRole)
        if rel:
            self.open_file(self.ws.project.root / rel)

    def open_file(self, path: Path, line: int | None = None) -> None:
        self.editors.open(path, line)
        self.tabs.setCurrentWidget(self.editors)

    def open_project(self, path: str) -> None:
        if not self._confirm_unsaved():
            return
        try:
            self.editors.close_all()
            self.selected = None
            self.ws.open_project(path)
            if self.rpc is not None:                    # the main window only (a system's other boards: not)
                self.settings.setValue("last_project", path)
            self._load_breakpoints()
            self.open_file(self.ws.project.sketch_main()) if self.ws.project.sketch_main().exists() else None
            self.tabs.setCurrentIndex(0)
            self.circuit.fit() if self.ws.project.parts else None
        except Exception as e:
            QMessageBox.warning(self, "Open project", str(e))

    def export_project(self) -> None:
        if not self.ws.project:
            return
        default = str(self.ws.project.root.parent / f"{self.ws.project.name}.zip")
        path, _ = QFileDialog.getSaveFileName(self, "Share the project as a zip", default, "zip (*.zip)")
        if path:
            r = self._safe(lambda: self.ws.export_project(path))
            if r:
                self.statusBar().showMessage(f"Saved {r['path']} ({r['files']} files)", 8000)

    def import_project(self) -> None:
        z, _ = QFileDialog.getOpenFileName(self, "Open a shared espSim project", str(Path.home()), "zip (*.zip)")
        if not z:
            return
        d = QFileDialog.getExistingDirectory(self, "Unpack it into a new, empty folder", str(Path.home()))
        if d:
            self.editors.close_all()
            if self._safe(lambda: self.ws.import_project(z, d)):
                self.settings.setValue("last_project", d)

    def import_wokwi(self) -> None:
        f, _ = QFileDialog.getOpenFileName(self, "A Wokwi project's diagram.json", str(Path.home()), "diagram.json (*.json)")
        if not f:
            return
        d = QFileDialog.getExistingDirectory(self, "The new espSim project's folder (empty)", str(Path.home()))
        if d:
            self.editors.close_all()
            r = self._safe(lambda: self.ws.import_wokwi(f, d))
            if r:
                self.settings.setValue("last_project", d)
                if r.get("notes"):
                    QMessageBox.information(self, "Imported", "\n".join(r["notes"]))

    def doctor(self) -> None:
        from ..doctor import checks
        lines = [text for _level, text in checks()]
        QMessageBox.information(self, "Check installation", "\n".join(lines))

    def setup_vscode(self) -> None:
        r = self._safe(lambda: self.ws.setup_vscode())
        if r:
            msg = f"VS Code: {', '.join(r['written'])} in {r['folder']}."
            if r["left_alone"]:
                msg += " Left alone: " + "; ".join(r["left_alone"]) + "."
            if r["note"]:
                msg += " " + r["note"][0].upper() + r["note"][1:] + "."
            msg += " Debug: Debug > GDB server, then Run > espSim (GDB) in VS Code."
            QMessageBox.information(self, "Set up VS Code", msg)

    def show_start_page(self) -> None:
        """The start page: open a recent project or an example, make a new one, import, check the installation."""
        from .launcher import StartPage
        while True:
            dlg = StartPage(Workspace.recent_projects(), self)
            dlg.exec()
            c = dlg.choice
            if c is None:
                return
            kind = c[0]
            if kind == "doctor":                       # then back to the start page
                self.doctor()
                continue
            if kind == "example":
                self.open_example(c[1], c[2])
            elif kind == "open":
                self.leave_system()
                self.open_project(c[1])
            elif kind == "system":
                self.open_system(c[1])
            elif kind == "new":
                self.leave_system()
                self.new_project()
            elif kind == "new_system":
                self.new_system()
            elif kind == "open_dialog":
                self.open_project_dialog()
            elif kind == "system_dialog":
                self.open_system_dialog()
            elif kind == "zip":
                self.import_project()
            elif kind == "wokwi":
                self.import_wokwi()
            if self.ws.project or kind in ("open", "system") or (kind in ("new_system", "example") and self.system):
                return                                     # something is open (a cancelled dialog: back to the page)

    def open_system_dialog(self) -> None:
        d = QFileDialog.getExistingDirectory(self, "Open a system: a folder with system.json", str(Path.home()))
        if d:
            self.open_system(d)

    def open_system(self, path: str) -> None:
        """Every board of the system in a window (this one takes the first), side by side, wired to each other."""
        from ..system import System, SystemError_
        try:
            sysm = System(path)
        except SystemError_ as e:
            QMessageBox.warning(self, "Open system", str(e))
            return
        for w in list(self.system_windows):
            w.close()
        self.system_windows = []
        names = list(sysm.boards)
        self.board_name = names[0]
        self.open_project(str(sysm.boards[names[0]]))
        windows = {names[0]: self}
        for n in names[1:]:
            w = MainWindow(serve_agents=False, board_name=n)
            w.open_project(str(sysm.boards[n]))
            w.show()
            windows[n] = w
            self.system_windows.append(w)
        sysm.attach({n: w.ws for n, w in windows.items()})
        self.system = sysm
        Workspace.remember(sysm.root, forget=sysm.boards.values())    # the system in Recent, not each of its boards
        for w in windows.values():
            w.system_of, w.system_owner = sysm, self
            w.update_state()
            if w.ws.project:
                w.inspector.show_project(w.ws.project, w.selected)
        screen = self.screen().availableGeometry() if self.screen() else None
        if screen:                                  # side by side
            width = screen.width() // len(windows)
            for i, w in enumerate(windows.values()):
                w.setGeometry(screen.x() + i * width, screen.y(), width, screen.height())
        self.update_state()
        self.statusBar().showMessage(f"system {sysm.root.name}: {len(windows)} boards, {len(sysm.links)} UART link(s), "
                                     f"{len(sysm.espnow)} ESP-NOW group(s), {len(sysm.wifi)} Wi-Fi network(s). "
                                     "Run all boards: Ctrl+Shift+F5", 15000)

    def stop_all_boards(self) -> None:
        owner = self.system_owner or self
        for w in [owner] + owner.system_windows:
            if w.ws.session:
                w._safe(w.ws.stop_sim)

    def run_all_boards(self) -> None:
        if not self.system and self.system_owner is not None and self.system_owner is not self:
            self.system_owner.run_all_boards()
            return
        if not self.system:
            self.run()
            return
        for w in [self] + self.system_windows:
            w.run()

    def open_project_dialog(self) -> None:
        d = QFileDialog.getExistingDirectory(self, "Open an espSim project folder", str(Path.home()))
        if d:
            self.leave_system()
            self.open_project(d)

    def leave_system(self) -> None:
        """Back to one board: the system's other windows close."""
        for w in list(self.system_windows):
            w.close()
        self.system_windows, self.system, self.board_name = [], None, None
        self.system_of = self.system_owner = None
        self.update_state()

    def _system_info(self) -> dict | None:
        """This board's place in the open system, for its Properties."""
        s = self.system_of
        if not s or not self.board_name or self.board_name not in s.boards:
            return None
        from .system_editor import links_of
        net = s.network_of(self.board_name)
        return {"system": s.root.name, "name": self.board_name, "mac": s.mac_for(self.board_name),
                "ip": s.ip_for(self.board_name), "ssid": net["ssid"] if net else None,
                "links": links_of(self.board_name, s.data.get("links") or [])}

    @staticmethod
    def _projects_dir() -> Path:
        return Path.home() / "espsim-projects"

    @staticmethod
    def _copy_tree(src: Path, dst: Path) -> None:
        import shutil
        shutil.copytree(src, dst, ignore=shutil.ignore_patterns("build", ".espsim", "captures", "recordings", "__pycache__"))

    def open_example(self, path: str, kind: str) -> None:
        """An example opens as the user's own copy in ~/espsim-projects: the shipped one stays as it came (and updates
        cleanly). A copy made before opens again, or a fresh one is made."""
        src = Path(path)
        base = self._projects_dir()
        dst = base / src.name
        if dst.exists():
            box = QMessageBox(QMessageBox.Question, "Open example",
                              f"You have a copy of {src.name} already ({dst}).", parent=self)
            mine = box.addButton("Open my copy", QMessageBox.AcceptRole)
            fresh = box.addButton("Fresh copy", QMessageBox.ActionRole)
            box.addButton(QMessageBox.Cancel)
            box.exec()
            if box.clickedButton() is fresh:
                k = 2
                while (base / f"{src.name}-{k}").exists():
                    k += 1
                dst = base / f"{src.name}-{k}"
            elif box.clickedButton() is not mine:
                return
        if not dst.exists():
            try:
                base.mkdir(parents=True, exist_ok=True)
                self._copy_tree(src, dst)
            except OSError as e:
                QMessageBox.warning(self, "Open example", f"Could not copy {src} to {dst}: {e}")
                return
        if kind == "system":
            self.open_system(str(dst))
        else:
            self.leave_system()
            self.open_project(str(dst))
        self.statusBar().showMessage(f"{src.name}: your copy in {dst} (the example itself is unchanged)", 10000)

    def _rename_project(self, name: str) -> None:
        """The project's name (espsim.json), shown in the title, Recent and the start page; the folder keeps its name."""
        name = name.strip()
        if not self.ws.project or not name or name == self.ws.project.name:
            return
        self.ws.project.data["name"] = name
        self._safe(lambda: self.ws.save_project())
        self.refresh_files()
        self.update_state()
        self.statusBar().showMessage(f"project renamed to {name} (its folder stays {self.ws.project.root.name})", 6000)

    def export_wiring(self) -> None:
        if not self.ws.project:
            return
        p = self.ws.project
        path, _ = QFileDialog.getSaveFileName(self, "Export wiring list", str(p.root / f"{p.name}-wiring.md"),
                                              "Markdown (*.md);;All files (*)")
        if path:
            Path(path).write_text(self.ws.wiring_list())
            self.statusBar().showMessage(f"wiring list: {path}", 8000)

    def sim_settings(self) -> None:
        if not self.ws.project:
            return
        from .sim_settings import SimSettings
        if SimSettings(self.ws, self).exec():
            self.inspector.show_project(self.ws.project, self.selected)
            self.statusBar().showMessage("simulation settings saved: they apply at the next run (Restart: now)", 8000)

    def save_copy_as(self) -> None:
        """The open project (or the whole system) copied to a new folder, then opened there."""
        s = self.system_of
        src = s.root if s else (self.ws.project.root if self.ws.project else None)
        if src is None:
            return
        self.save_all()
        name, ok = QInputDialog.getText(self, "Save a copy as", "The copy's name (a folder of that name is made):",
                                        text=f"{src.name}-copy")
        if not ok or not name.strip():
            return
        where = QFileDialog.getExistingDirectory(self, "Where the copy goes", str(src.parent))
        if not where:
            return
        dst = Path(where) / name.strip()
        if dst.exists():
            QMessageBox.warning(self, "Save a copy as", f"{dst} exists already: pick another name.")
            return
        try:
            self._copy_tree(src, dst)
        except OSError as e:
            QMessageBox.warning(self, "Save a copy as", str(e))
            return
        if s:
            (self.system_owner or self).open_system(str(dst))
        else:
            self.open_project(str(dst))
        self.statusBar().showMessage(f"working on the copy in {dst}", 8000)

    def new_system(self) -> None:
        """A new system: a folder, then its boards and links in the system editor."""
        name, ok = QInputDialog.getText(self, "New system", "The system's name (a folder of that name is made):",
                                        text="my_system")
        if not ok or not name.strip():
            return
        base = QFileDialog.getExistingDirectory(self, "Where the system's folder goes", str(Path.home() / "espsim-projects"))
        if not base:
            return
        root = Path(base) / name.strip()
        if (root / "system.json").exists() or (root.exists() and any(root.iterdir())):
            QMessageBox.warning(self, "New system", f"{root} exists and is not empty: pick another name or place.")
            return
        from .system_editor import SystemEditor
        root.mkdir(parents=True, exist_ok=True)
        dlg = SystemEditor(root, self, new=True)
        dlg.exec()
        if dlg.saved:
            self.open_system(str(root))
        elif not any(root.iterdir()):
            root.rmdir()

    def edit_system(self) -> None:
        s = self.system_of
        if not s:
            return
        owner = self.system_owner or self
        for w in [owner] + owner.system_windows:          # the editor may change projects: save what is open
            if w.ws.project:
                w.save_all()
        from .system_editor import SystemEditor
        dlg = SystemEditor(s.root, self)
        dlg.exec()
        if dlg.saved:
            running = any(w.ws.session and w.ws.session.running for w in [owner] + owner.system_windows)
            for w in [owner] + owner.system_windows:
                if w.ws.session:
                    w._safe(w.ws.stop_sim)
            owner.open_system(str(s.root))
            if running:
                owner.run_all_boards()

    def new_project(self) -> None:
        dlg = NewProjectDialog(self)
        if dlg.exec():
            try:
                self.editors.close_all()
                self.selected = None
                self.ws.new_project(dlg.path(), dlg.name.text().strip() or None, dlg.board.currentData(), dlg.template.currentData())
                self.settings.setValue("last_project", dlg.path())
                self.open_file(self.ws.project.sketch_main())
                self.tabs.setCurrentIndex(0)
            except Exception as e:
                QMessageBox.warning(self, "New project", str(e))

    def close_project(self) -> None:
        if self._confirm_unsaved():
            self.editors.close_all()
            self.ws.close_project()

    def _fill_recent(self) -> None:
        self.recent_menu.clear()
        for r in Workspace.recent_projects():
            if (Path(r) / "system.json").exists():
                self.recent_menu.addAction(f"{r}  (system)").triggered.connect(lambda _=False, r=r: self.open_system(r))
            else:
                self.recent_menu.addAction(r).triggered.connect(lambda _=False, r=r: (self.leave_system(), self.open_project(r)))
        if self.recent_menu.isEmpty():
            self.recent_menu.addAction("(none)").setEnabled(False)

    def save_all(self) -> None:
        n = self.editors.save_all()
        self.statusBar().showMessage(f"Saved {n} file(s)", 3000)

    def _confirm_unsaved(self) -> bool:
        un = self.editors.unsaved()
        if not un:
            return True
        r = QMessageBox.question(self, "Unsaved changes", "Save changes to " + ", ".join(e.path.name for e in un) + "?",
                                 QMessageBox.Save | QMessageBox.Discard | QMessageBox.Cancel)
        if r == QMessageBox.Cancel:
            return False
        if r == QMessageBox.Save:
            self.editors.save_all()
        return True

    # ------------------------------------------------------------------ circuit edits
    def _safe(self, fn):
        try:
            return fn()
        except (WorkspaceError, ValueError, KeyError) as e:
            self.statusBar().showMessage(str(e), 8000)
        return None

    def _connect_pin(self, pid: str, pin: str, target: tuple) -> None:
        """Wire a pin: to a board GPIO, to another part's pin (sharing its GPIO, or a free one for both),
        or nowhere."""
        from . import wiring
        p = self.ws.project
        self.circuit.highlight(None)
        if not p:
            return
        if target[0] == "none":
            changes, msg = [(pid, {pin: None})], f"{pid}.{pin} disconnected"
        elif target[0] == "gpio":
            g = target[1]
            others = wiring.net(p, g, (pid, pin))
            changes = [(pid, {pin: g})]
            msg = f"{pid}.{pin} on GPIO{g}" + (f", with {', '.join(others)}" if others else "")
        else:
            _, qid, qpin = target
            g = p.part(qid).get("pins", {}).get(qpin)
            changes = []
            if g is None:
                spec = catalog.PARTS.get(p.part(pid).get("type"))
                ps = next((x for x in spec.pins if x.name == pin), None) if spec else None
                g = p.free_gpio(analog=bool(ps and ps.role == "analog"))
                if g is None:
                    self.statusBar().showMessage("no free GPIO left on the board", 8000)
                    return
                changes.append((qid, {qpin: g}))
            changes.append((pid, {pin: g}))
            msg = f"{pid}.{pin} connected to {qid}.{qpin} (GPIO{g})"
        for part_id, pins in changes:
            if self._safe(lambda part_id=part_id, pins=pins: self.ws.update_part(part_id, pins=pins)) is None:
                return
        self.statusBar().showMessage(msg, 8000)
        self.select_part(pid)

    def _wiring_dialog(self, pid: str, pin: str) -> None:
        from .wiring import WiringDialog
        if not self.ws.project:
            return
        d = WiringDialog(self.ws.project, pid, pin, self)
        d.highlight.connect(self.circuit.highlight)
        if d.exec() and d.target:
            self._connect_pin(pid, pin, d.target)

    def select_part(self, pid: str | None) -> None:
        self.selected = pid
        self.circuit.select(pid)
        if self.ws.project:
            self.inspector.show_project(self.ws.project, pid)
        self.d_props.show()

    def _palette_add(self, type_: str) -> None:
        self._add_part(type_, None, None)

    def _add_part(self, type_: str, x, y) -> None:
        if not self.ws.project:
            return
        r = self._safe(lambda: self.ws.add_part(type_, x=x, y=y))
        if r:
            self.select_part(r["part"]["id"])
            self.tabs.setCurrentIndex(0)

    def _selection(self) -> list[str]:
        ids = self.circuit.selected_ids()
        return ids or ([self.selected] if self.selected else [])

    def delete_selected(self) -> None:
        ids = self._selection()
        if len(ids) == 1:
            self.delete_part(ids[0])
        elif ids and QMessageBox.question(self, "Delete parts", f"Delete {len(ids)} parts ({', '.join(ids)})?") == QMessageBox.Yes:
            self.selected = None
            for pid in ids:
                self._safe(lambda pid=pid: self.ws.remove_part(pid))

    def delete_part(self, pid: str) -> None:
        if QMessageBox.question(self, "Delete part", f"Delete {pid}?") == QMessageBox.Yes:
            if self.selected == pid:
                self.selected = None
            self._safe(lambda: self.ws.remove_part(pid))

    def copy_part(self) -> None:
        ids = self._selection()
        if not (self.ws.project and ids):
            return
        parts = [dict(self.ws.project.part(pid)) for pid in ids]
        QApplication.clipboard().setText(json.dumps({"espsim_parts": parts}, indent=1))
        self.statusBar().showMessage(f"copied {', '.join(ids)}", 4000)

    def paste_part(self) -> None:
        if not self.ws.project:
            return
        try:
            data = json.loads(QApplication.clipboard().text())
            parts = data["espsim_parts"] if isinstance(data, dict) else data
            assert isinstance(parts, list) and all(isinstance(p, dict) and p.get("type") for p in parts)
        except Exception:
            self.statusBar().showMessage("the clipboard holds no espSim part (copy one first)", 6000)
            return
        ids = self._safe(lambda: self.ws.paste_parts(parts))
        if ids:
            self.select_part(ids[-1])
            self.statusBar().showMessage("pasted " + ", ".join(ids), 6000)

    def _update_undo(self) -> None:
        st = self.ws.undo_state() if self.ws.project else {"can_undo": False, "can_redo": False}
        self.a_undo.setEnabled(st["can_undo"])
        self.a_redo.setEnabled(st["can_redo"])

    def duplicate_part(self, pid: str) -> None:
        p = self.ws.project.part(pid)
        props = {k: v for k, v in p.items() if k not in ("id", "type", "pins", "x", "y")}
        r = self._safe(lambda: self.ws.add_part(p["type"], None, None, props, p.get("x", 0) + 30, p.get("y", 0) + 30))
        if r:
            self.select_part(r["part"]["id"])

    def _rename(self, old: str, new: str) -> None:
        r = self._safe(lambda: self.ws.update_part(old, new_id=new))
        if r:
            self.selected = new
            self.reload_project_views()

    def _button(self, pid: str, down: bool) -> None:
        if not (self.ws.session and self.ws.session.running):
            return
        if down:
            self._safe(lambda: self.ws.press(pid, ms=None))
        else:
            self._safe(lambda: self.ws.release(pid))

    def _switch(self, pid: str) -> None:
        if not (self.ws.session and self.ws.session.running):
            return
        st = self.ws.session.parts.get(pid, {})
        self._safe(lambda: self.ws.set_switch(pid, not st.get("pressed", False)))

    def _pc_typed(self, text: str) -> None:
        """Keys typed on the PC while the canvas has focus go to the simulated keyboard, in order."""
        if not (self.ws.session and self.ws.session.running):
            return
        self._pc_queue = getattr(self, "_pc_queue", []) + [text]
        if getattr(self, "_pc_busy", False):
            return
        self._pc_busy = True

        def drain():
            while self._pc_queue:
                t = self._pc_queue.pop(0)
                self.ws.type_text(t, ms=40, origin="silent")

        def done(_=None):
            self._pc_busy = False
        run_async(drain, done, lambda e: (done(), self.statusBar().showMessage(e, 5000)))

    def _console_send(self, text: str, ending: str) -> None:
        if self.ws.session and self.ws.session.running:
            self.ws.serial_send(text + ending, newline=False)
            self.console.write(f"> {text}\n")
        else:
            self.statusBar().showMessage("The simulation is not running", 4000)

    # ------------------------------------------------------------------ build / run
    def build(self, clean: bool = False) -> None:
        if not self.ws.project:
            return
        self.editors.save_all()
        run_async(lambda: self.ws.build(clean=clean), None, self._task_error)

    def run(self, restart: bool = False) -> None:
        if not self.ws.project:
            return
        self.editors.save_all()
        self.st_sim.setText("starting...")
        self.st_progress.setValue(0)
        self.st_progress.setFormat("starting...")
        self.st_progress.show()
        self.d_bottom.show()
        self.bottom.setCurrentWidget(self.build_out)
        self.build_out.add("---- starting the simulation (also logged to .espsim/run.log in the project)")
        run_async(lambda: self.ws.start_sim(build_first=True), None, self._task_error)

    # ------------------------------------------------------------------ saved states
    def save_state(self) -> None:
        if not (self.ws.session and self.ws.session.running):
            self.statusBar().showMessage("start the simulation first", 5000)
            return
        t = self.ws.session.sim_time
        name, ok = QInputDialog.getText(self, "Save state", "A name for this moment:", text=f"t{t:.1f}s")
        if ok and name.strip():
            r = self._safe(lambda: self.ws.save_state(name.strip()))
            if r:
                self.statusBar().showMessage(f"state '{r['name']}' saved at {r['sim_time']:.2f} s ({r['inputs']} inputs)", 6000)

    def restore_state(self) -> None:
        if not self.ws.project:
            return
        states = self._safe(self.ws.list_states) or []
        if not states:
            QMessageBox.information(self, "Restore state", "No saved states yet: Simulation > Saved states > Save state.")
            return
        labels = [f"{st['name']}  -  {st['sim_time']:.2f} s, {st['inputs']} inputs" for st in states]
        item, ok = QInputDialog.getItem(self, "Restore state",
                                        "Back to which moment? (the firmware restarts and its inputs are replayed; the SD card "
                                        "and traffic from outside are not rewound)", labels + ["(delete one...)"], 0, False)
        if not ok:
            return
        if item == "(delete one...)":
            item, ok = QInputDialog.getItem(self, "Delete a saved state", "Which one?", labels, 0, False)
            if ok:
                self._safe(lambda: self.ws.delete_state(states[labels.index(item)]["name"]))
            return
        name = states[labels.index(item)]["name"]
        self.statusBar().showMessage(f"restoring '{name}'...")
        run_async(lambda: self.ws.restore_state(name),
                  lambda r: self.statusBar().showMessage(f"back at {r['sim_time']:.2f} s ('{name}', replayed in {r['replayed_in']} s)", 8000),
                  self._task_error)

    def _rewind(self, secs: float) -> None:
        if not (self.ws.session and self.ws.session.running):
            self.statusBar().showMessage("start the simulation first", 5000)
            return
        self.statusBar().showMessage(f"rewinding {secs:g} s...")
        run_async(lambda: self.ws.rewind(secs),
                  lambda r: self.statusBar().showMessage(f"back at {r['sim_time']:.2f} s (replayed in {r['replayed_in']} s)", 8000),
                  self._task_error)

    def _task_error(self, msg: str) -> None:
        self.statusBar().showMessage(msg.splitlines()[0][:200], 10000)
        self.build_out.add(msg)
        self.st_progress.hide()
        self.d_bottom.show()                                  # the whole message, where it can't be missed
        self.bottom.setCurrentWidget(self.build_out)
        self.update_state()
        if "build failed" in msg:
            self.bottom.setCurrentWidget(self.problems)
        elif "fix the circuit" in msg:
            QMessageBox.warning(self, "Circuit problems", msg)

    def menuconfig(self) -> None:
        import shlex
        import shutil
        try:
            cmd = self.ws.menuconfig_command()
            env = self.ws.builder.env()
        except Exception as e:
            QMessageBox.warning(self, "menuconfig", str(e))
            return
        line = " ".join(shlex.quote(c) for c in cmd)
        for term, args in (("x-terminal-emulator", ["-e", "bash", "-c", line]), ("gnome-terminal", ["--", *cmd]),
                           ("konsole", ["-e", "bash", "-c", line]), ("xfce4-terminal", ["-x", *cmd]), ("xterm", ["-e", "bash", "-c", line])):
            path = shutil.which(term)
            if path:
                subprocess.Popen([path, *args], env=env, cwd=str(self.ws.project.sketch_dir))
                self.statusBar().showMessage("menuconfig opened in a terminal; save there, then build", 8000)
                return
        QMessageBox.information(self, "menuconfig", "No terminal emulator found. Run this in a terminal:\n\n" + line)

    def _erase_flash(self) -> None:
        if QMessageBox.question(self, "Erase simulated flash", "Erase the simulated board's flash? Saved settings and "
                                "LittleFS/SPIFFS files are lost; SD card images are kept.") == QMessageBox.Yes:
            run_async(self.ws.erase_sim_flash, lambda r: self.statusBar().showMessage("Simulated flash erased", 5000), self._task_error)

    def toggle_pause(self, checked: bool) -> None:
        s = self.ws.session
        if not (s and s.running):
            return
        self._safe(self.ws.pause if checked else self.ws.resume)

    def run_for(self) -> None:
        v = ask_float(self, "Run for", "Emulated seconds to run, then pause:", 1.0, 0.001, 3600)
        if v is None:
            return
        def job():
            self.ws.resume()
            self.ws.run_for(v)
            self.ws.pause()
        run_async(job, None, self._task_error)

    def screenshot(self) -> None:
        r = self._safe(lambda: self.ws.screenshot("board"))
        if r:
            self.statusBar().showMessage(f"Screenshot saved: {r['path']}", 8000)

    def toggle_record(self, on: bool) -> None:
        if on and not (self.ws.recorder):
            r = self._safe(lambda: self.ws.start_recording())
            if not r:
                self.a_rec.setChecked(False)
            else:
                self.statusBar().showMessage(f"Recording to {r['path']}", 5000)
        elif not on and self.ws.recorder:
            def done(r):
                self.statusBar().showMessage(f"Video saved: {r['path']} ({r['frames']} frames)", 10000)
            run_async(self.ws.stop_recording, done, self._task_error)

    def export_vcd(self) -> None:
        if not self.ws.session:
            return
        default = str((self.ws.project.root / "captures" / "capture.vcd"))
        Path(default).parent.mkdir(exist_ok=True)
        path, _ = QFileDialog.getSaveFileName(self, "Export VCD", default, "VCD (*.vcd)")
        if path:
            r = self._safe(lambda: self.ws.export_vcd(path))
            if r:
                self.statusBar().showMessage(f"Exported {r['path']}", 6000)

    def toggle_dark(self, on: bool) -> None:
        self.settings.setValue("theme", "dark" if on else "light")
        QMessageBox.information(self, "espSim", "The theme changes when espSim starts again.")

    def toggle_record_test(self, on: bool) -> None:
        if on:
            if not self._safe(lambda: self.ws.record_test(True)):
                self.a_rectest.setChecked(False)
            else:
                self.statusBar().showMessage("Recording a test: use the simulation, then Simulation > Record a test again", 8000)
            return
        r = self._safe(lambda: self.ws.record_test(False))
        if not r:
            return
        default = str(self.ws.project.root / "tests" / "test_recorded.py")
        Path(default).parent.mkdir(exist_ok=True)
        path, _ = QFileDialog.getSaveFileName(self, f"Save the test ({r['steps']} inputs)", default, "Python (*.py)")
        if path:
            s = self._safe(lambda: self.ws.save_recorded_test(path))
            if s:
                self.statusBar().showMessage(f"Saved {s['path']}: {s['steps']} inputs, {s['checks']} checks (run it with pytest)", 10000)

    def power_estimate(self) -> None:
        if not self.ws.project:
            return
        r = self._safe(self.ws.power)
        if not r:
            return
        lines = [f"chip ({r['chip_state'].replace('_', ' ')}): {r['chip_ma']:.1f} mA"]
        for p in sorted(r["parts"], key=lambda q: -q["ma"]):
            if p["ma"] >= 0.05:
                lines.append(f"{p['id']} ({p['type']}): {p['ma']:.1f} mA" + (f"  - {p['note']}" if p["note"] else ""))
        lines.append(f"\ntotal from the board's supply: {r['total_ma']:.1f} mA")
        if r["battery"]:
            b = r["battery"]
            lines.append(f"{b['part']} {b['capacity_mah']:.0f} mAh at {b['soc']:.0f}%: about {b['hours']:.1f} h")
        if self.ws.session and self.ws.session.running:            # what the run used so far, sleep included
            try:
                e = self.ws.energy()
            except Exception:
                e = None
            if e and e["seconds"] > 0:
                share = ", ".join(f"{k.replace('_', ' ')} {100 * v / e['seconds']:.0f}%" for k, v in
                                  sorted(e["by_state"].items(), key=lambda kv: -kv[1]))
                lines.append(f"\nsince the start ({e['seconds']:.1f} s): average {e['average_ma']:.2f} mA, "
                             f"{e['mah'] * 1000:.2f} uAh ({share})")
                if e.get("battery_hours_at_average"):
                    lines.append(f"at that average the battery lasts about {e['battery_hours_at_average']:.1f} h")
        lines.append("\nTypical datasheet values for what the parts do now: a guide, not a measurement.")
        QMessageBox.information(self, "Power estimate", "\n".join(lines))

    def save_pcap(self) -> None:
        if not self.ws.session:
            return
        default = str(self.ws.project.root / "captures" / "wifi.pcap")
        Path(default).parent.mkdir(exist_ok=True)
        path, _ = QFileDialog.getSaveFileName(self, "Save the Wi-Fi capture", default, "pcap (*.pcap)")
        if path:
            r = self._safe(lambda: self.ws.save_pcap(path))
            if r:
                self.statusBar().showMessage(f"Saved {r['frames']} frames to {r['path']}", 8000)

    def export_sigrok(self) -> None:
        if not self.ws.session:
            return
        default = str((self.ws.project.root / "captures" / "capture.sr"))
        Path(default).parent.mkdir(exist_ok=True)
        path, _ = QFileDialog.getSaveFileName(self, "Export for PulseView", default, "sigrok session (*.sr)")
        if path:
            r = self._safe(lambda: self.ws.export_sigrok(path))
            if r:
                self.statusBar().showMessage(f"Exported {r['path']} (open it in PulseView)", 6000)

    # ------------------------------------------------------------------ hardware
    def _chip(self) -> str:
        return self.ws.project.board.chip if self.ws.project else "s3"

    def flash(self, port: str, baud: int, erase: bool) -> None:
        if not self.ws.project:
            return
        if not port or port.startswith("("):
            QMessageBox.information(self, "Flash", "No serial port selected. Connect the board over USB and press Refresh.")
            return
        self.close_monitor()
        self.hardware.log.clear()
        self.hardware.progress.setValue(0)
        self.editors.save_all()
        run_async(lambda: self.ws.flash(port, baud, erase), lambda r: self.hardware.add_line("Done." if r["ok"] else "FAILED."),
                  self._task_error)

    def _hw_task(self, fn) -> None:
        self.hardware.log.clear()
        run_async(fn, lambda r: self.hardware.add_line("Done." if r[0] else "FAILED."), self._task_error)

    def open_monitor(self, port: str, baud: int) -> None:
        try:
            self.device = flasher.SerialMonitor(port, baud, lambda t: self.bridge.event.emit("device_data", t),
                                                lambda why: self.bridge.event.emit("device_closed", why))
            self.device_console.note(f"connected to {port} at {baud}")
            self.d_bottom.show()
            self.bottom.setCurrentWidget(self.device_console)
        except Exception as e:
            QMessageBox.warning(self, "Serial monitor", str(e))
            self.hardware.mon_btn.setChecked(False)

    def close_monitor(self) -> None:
        if self.device:
            self.device.close()
            self.device = None

    # ------------------------------------------------------------------ misc
    def about(self) -> None:
        QMessageBox.about(self, "About espSim",
                          f"<b>espSim {__version__}</b><br>ESP32 development suite with simulation.<br><br>"
                          "Engine: esp32sim (MIT), extended with JSON-wired boards.<br>"
                          "Icons: Tabler Icons (MIT).<br>UI: Qt for Python (LGPL).")

    def closeEvent(self, e) -> None:
        if not self._confirm_unsaved():
            e.ignore()
            return
        if getattr(self, "dbg", None) is not None:
            self._dbg_cleanup("")
        self.settings.setValue("geometry", self.saveGeometry())
        self.settings.setValue("state", self.saveState())
        self.close_monitor()
        try:
            self.ws.stop_sim()
        except Exception:
            pass
        if self.rpc:
            self.rpc.close()
        self.ws.watcher.stop()
        for w in list(self.system_windows):         # a system's other boards go with it
            w.close()
        owner = self.system_owner
        if owner is not None and owner is not self and self in owner.system_windows:
            owner.system_windows.remove(self)      # one board's window closed: that board leaves the running system
            owner.statusBar().showMessage(f"{self.board_name} closed: it is out of the running system until the "
                                          "system is opened again (File > Open recent)", 12000)
        self.system_of = self.system_owner = None
        e.accept()
