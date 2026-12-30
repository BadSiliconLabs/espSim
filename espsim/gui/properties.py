"""The inspector: the selected part's wiring and properties, or the board and simulation
settings when nothing is selected. Every edit applies at once (and saves espsim.json)."""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QSlider, QCheckBox, QColorDialog, QComboBox, QDoubleSpinBox, QFormLayout, QGroupBox, QHBoxLayout,
                               QLabel, QLineEdit, QListWidget, QListWidgetItem, QPushButton, QScrollArea, QSpinBox,
                               QVBoxLayout, QWidget)

from .. import catalog
from . import wiring as wiring_ui
from .common import icon


def c_name_of(w) -> str:
    return w.property("control")


class Inspector(QScrollArea):
    pinChanged = Signal(str, str, int)          # part, pin, gpio (-1 = none)
    connectPin = Signal(str, str, object)       # part, pin, wiring target (see gui.wiring)
    highlightPart = Signal(object)              # part id to highlight on the canvas, or None
    advancedWiring = Signal(str, str)
    selectPart = Signal(str)                    # show another part (a link was clicked)           # part, pin: open the port search dialog
    propChanged = Signal(str, str, object)      # part, prop, value
    idChanged = Signal(str, str)
    deleteRequested = Signal(str)
    boardChanged = Signal(str)
    simConfigChanged = Signal(dict)
    faultRequested = Signal(str, object)        # "adc_noise" mV, "wifi" (signal dBm, loss %), "brownout" None
    sensorChanged = Signal(str, str, float)     # part, value name, value
    sdBrowse = Signal(str)
    partText = Signal(str, str, str)          # part id, what ("type" or "say"), the text
    editSystem = Signal()
    simSettings = Signal()
    nameChanged = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.project = None
        self.pid: str | None = None
        self.system_info_fn = lambda: None      # this board's place in an open system (MainWindow._system_info)
        self._building = False
        self.inner = QWidget()
        self.setWidget(self.inner)
        self.lay = QVBoxLayout(self.inner)
        self.lay.setContentsMargins(6, 6, 6, 6)

    def _clear(self) -> None:
        while self.lay.count():
            it = self.lay.takeAt(0)
            w = it.widget()
            if w:
                w.hide()
                w.setParent(None)
                w.deleteLater()

    def show_project(self, project, pid: str | None) -> None:
        self.project = project
        self.pid = pid
        self._building = True
        try:
            self._clear()
            if project is None:
                self.lay.addWidget(QLabel("No project open."))
            elif pid:
                try:
                    self._part_view(project.part(pid))
                except KeyError:
                    self.pid = None
                    self._board_view()
            else:
                self._board_view()
            self.lay.addStretch(1)
            from .common import guard_wheel
            guard_wheel(self)
        finally:
            self._building = False

    # ------------------------------------------------------------------ part
    def _part_view(self, part: dict) -> None:
        spec = catalog.PARTS.get(part.get("type"))
        head = QGroupBox(spec.label if spec else part.get("type", "?"))
        f = QFormLayout(head)
        idedit = QLineEdit(part["id"])
        idedit.editingFinished.connect(lambda: idedit.text() != part["id"] and self.idChanged.emit(part["id"], idedit.text().strip()))
        f.addRow("Id", idedit)
        if spec:
            d = QLabel(spec.desc)
            d.setWordWrap(True)
            d.setStyleSheet("color: #555")
            f.addRow(d)
        self.lay.addWidget(head)
        if spec:
            wiring = QGroupBox("Wiring")
            wf = QFormLayout(wiring)
            via = part.get("ctrl") if part.get("type") == "keypad" else None
            if part.get("type") in ("tp4056", "max17048"):
                cb = wiring_ui.CellButton(self.project, part)
                cb.changed.connect(lambda pid, c: self.propChanged.emit(pid, "cell", c))
                cb.highlight.connect(self.highlightPart)
                wf.addRow(QLabel("cell"), cb)
            if part.get("type") == "keypad":
                cb = wiring_ui.ControllerButton(self.project, part)
                cb.changed.connect(lambda pid, c: self.propChanged.emit(pid, "ctrl", c))
                cb.highlight.connect(self.highlightPart)
                wf.addRow(QLabel("matrix"), cb)
            for ps in ([] if via else spec.pins):
                lab = QLabel(f"{ps.name}{'' if ps.required else ' (opt)'}")
                lab.setToolTip(ps.desc or ps.role)
                b = wiring_ui.PinButton(self.project, part, ps)
                b.connectRequested.connect(self.connectPin)
                b.highlight.connect(self.highlightPart)
                b.advancedRequested.connect(self.advancedWiring)
                wf.addRow(lab, b)
            for what, other in wiring_ui.links(self.project, part):
                lk = QLabel(f'{what} <a href="{other}">{other}</a>')
                lk.linkActivated.connect(self.selectPart)
                lk.linkHovered.connect(lambda h: self.highlightPart.emit(h or None))
                wf.addRow(QLabel("link"), lk)
            self.lay.addWidget(wiring)
            if spec.props:
                props = QGroupBox("Properties")
                pf = QFormLayout(props)
                for pr in spec.props:
                    w = self._prop_editor(part, pr)
                    w.setToolTip(pr.desc)
                    pf.addRow(pr.name, w)
                if spec.display:
                    sc = QSpinBox(); sc.setRange(1, 6); sc.setValue(int(part.get("scale", 0) or (2 if part["type"] in ("ssd1306", "sh1106") else 1)))
                    sc.valueChanged.connect(lambda v: self.propChanged.emit(part["id"], "scale", v))
                    sc.setToolTip("zoom of the display on the canvas")
                    pf.addRow("view zoom", sc)
                self.lay.addWidget(props)
            if spec.controls:
                self.lay.addWidget(self._controls_box(part, spec))
            if any(ps.name == "sda" for ps in spec.pins):
                fault = QCheckBox("Stops answering on I2C (a fault, while running)")
                fault.setToolTip("Test how the firmware copes with a loose wire or a dead sensor")
                fault.toggled.connect(lambda on: self.partText.emit(part["id"], "fault", "nack" if on else "none"))
                self.lay.addWidget(fault)
            if spec.type == "sd_card":
                fault = QCheckBox("Writes fail (a fault, while running)")
                fault.setToolTip("Every block write is refused, as on a worn-out card")
                fault.toggled.connect(lambda on: self.partText.emit(part["id"], "fault", "write_fail" if on else "none"))
                self.lay.addWidget(fault)
            if spec.type in ("tdeck_keyboard", "cardkb", "meshtastic"):
                box = QGroupBox("A node says" if spec.type == "meshtastic" else "Type on it")
                bl = QVBoxLayout(box)
                line = QLineEdit()
                line.setPlaceholderText("text, then Enter (while the simulation runs)")
                what = "say" if spec.type == "meshtastic" else "type"
                def send(line=line, what=what):
                    t = line.text()
                    if t:
                        self.partText.emit(part["id"], what, t + ("\n" if what == "type" else ""))
                        line.clear()
                line.returnPressed.connect(send)
                bl.addWidget(line)
                self.lay.addWidget(box)
            if spec.type == "sd_card":
                b = QPushButton(icon("folder-open"), "Files on the card...")
                b.clicked.connect(lambda: self.sdBrowse.emit(part["id"]))
                self.lay.addWidget(b)
            if spec.arduino_libs:
                libs = QLabel("Arduino libraries usually used: " + ", ".join(spec.arduino_libs))
                libs.setWordWrap(True)
                libs.setStyleSheet("color: #555")
                self.lay.addWidget(libs)
        issues = [i for i in self.project.validate() if i.part == part["id"]]
        if issues:
            box = QGroupBox("Problems")
            v = QVBoxLayout(box)
            for i in issues:
                l = QLabel(i.message)
                l.setWordWrap(True)
                l.setStyleSheet("color: #b03030" if i.level == "error" else "color: #8a6000")
                v.addWidget(l)
            self.lay.addWidget(box)
        delete = QPushButton(icon("trash"), "Delete part")
        delete.clicked.connect(lambda: self.deleteRequested.emit(part["id"]))
        self.lay.addWidget(delete)

    def _controls_box(self, part: dict, spec) -> QGroupBox:
        """A slider and an exact entry per physical value. While the simulation runs they act live;
        otherwise they set the values the next run starts with."""
        box = QGroupBox("Sensor values")
        f = QFormLayout(box)
        self.live_values = getattr(self, "live_values", {})
        for c in spec.controls:
            row = QWidget()
            h = QHBoxLayout(row)
            h.setContentsMargins(0, 0, 0, 0)
            k = 1 / c.step
            sl = QSlider(Qt.Horizontal)
            sl.setRange(int(c.min * k), int(c.max * k))
            sb = QDoubleSpinBox()
            sb.setRange(c.min, c.max)
            sb.setSingleStep(c.step)
            sb.setDecimals(0 if c.step >= 1 else (1 if c.step >= 0.1 else 3))
            sb.setSuffix(f" {c.unit}" if c.unit else "")
            sb.setMinimumWidth(96)
            sl.setMinimumWidth(60)
            v = float(part.get(c.name, c.default))
            sl.setValue(int(round(v * k)))
            sb.setValue(v)
            def from_slider(i, sb=sb, k=k):
                sb.blockSignals(True); sb.setValue(i / k); sb.blockSignals(False)
                if not self._building: self.sensorChanged.emit(part["id"], c_name_of(sb), i / k)
            def from_box(x, sl=sl, k=k, sb=sb):
                sl.blockSignals(True); sl.setValue(int(round(x * k))); sl.blockSignals(False)
                if not self._building: self.sensorChanged.emit(part["id"], c_name_of(sb), x)
            sb.setProperty("control", c.name)
            sl.valueChanged.connect(from_slider)
            sb.valueChanged.connect(from_box)
            h.addWidget(sl, 1)
            h.addWidget(sb)
            f.addRow(c.label, row)
            self.live_values[(part["id"], c.name)] = (sl, sb, k)
        note = QLabel("Live while the simulation runs; otherwise the values the next run starts with.")
        note.setWordWrap(True)
        note.setStyleSheet("color: #555")
        f.addRow(note)
        return box

    def _prop_editor(self, part: dict, pr: catalog.PropSpec) -> QWidget:
        val = part.get(pr.name, pr.default)
        emit = lambda v, n=pr.name: (not self._building) and self.propChanged.emit(part["id"], n, v)
        if pr.kind == "bool":
            w = QCheckBox(); w.setChecked(bool(val)); w.toggled.connect(emit); return w
        if pr.kind == "int" and not pr.choices:
            w = QSpinBox(); w.setRange(-1, 100000)
            if pr.name == "addr":
                w.setDisplayIntegerBase(16); w.setPrefix("0x"); w.setRange(0, 127)
            w.setValue(int(val)); w.valueChanged.connect(emit); return w
        if pr.kind == "float" and part["type"] == "voltage_divider":
            # The supply and resistances aren't limited to the ADC range. Leave
            # malformed values from a hand-edited project editable as text below.
            try:
                number = float(val)
            except (TypeError, ValueError, OverflowError):
                number = None
            if number is not None and 0 <= number <= 1e9:
                w = QDoubleSpinBox(); w.setDecimals(3); w.setRange(0, 1e9)
                w.setSingleStep(0.1 if pr.name == "vin" else 100); w.setValue(number)
                w.valueChanged.connect(emit); return w
        elif pr.kind == "float":
            w = QDoubleSpinBox(); w.setRange(0, 3.3); w.setSingleStep(0.05); w.setDecimals(2); w.setValue(float(val))
            w.valueChanged.connect(emit); return w
        if pr.kind in ("choice",) or pr.choices:
            w = QComboBox()
            for c in pr.choices:
                w.addItem(str(c), c)
            i = w.findText(str(val)); w.setCurrentIndex(max(0, i))
            w.currentIndexChanged.connect(lambda _i, w=w: emit(w.currentData()))
            return w
        if pr.kind == "color":
            b = QPushButton(str(val))
            b.setStyleSheet(f"background: {val}; color: {'#000' if QColor(val).lightness() > 128 else '#fff'}")
            def pick():
                c = QColorDialog.getColor(QColor(str(b.text())), self, "Colour")
                if c.isValid():
                    b.setText(c.name()); b.setStyleSheet(f"background: {c.name()}"); emit(c.name())
            b.clicked.connect(pick)
            return b
        w = QLineEdit(str(val))
        w.editingFinished.connect(lambda: emit(w.text()))
        return w

    # ------------------------------------------------------------------ board
    @staticmethod
    def _ranges(nums) -> str:
        """1, 2, 3, 5, 7, 8 -> "1-3, 5, 7-8"."""
        out, run = [], []
        for n in sorted(nums):
            if run and n == run[-1] + 1:
                run.append(n)
                continue
            if run:
                out.append(f"{run[0]}-{run[-1]}" if len(run) > 1 else str(run[0]))
            run = [n]
        if run:
            out.append(f"{run[0]}-{run[-1]}" if len(run) > 1 else str(run[0]))
        return ", ".join(out)

    def _board_details(self, spec) -> QGroupBox:
        box = QGroupBox("Board details")
        f = QFormLayout(box)
        def val(text, tip=None):
            l = QLabel(text)
            l.setWordWrap(True)
            l.setTextInteractionFlags(Qt.TextSelectableByMouse)
            if tip:
                l.setToolTip(tip)
            return l
        f.addRow("Chip", val(f"ESP32-{spec.chip.upper()}" if spec.chip != "esp32" else "ESP32",
                             f"engine maturity: {spec.status}"))
        f.addRow("CPU", val(f"{spec.cpu_hz // 1_000_000} MHz"))
        f.addRow("Flash", val(f"{spec.flash_mb} MB"))
        f.addRow("PSRAM", val(f"{spec.psram_mb} MB" if spec.psram_mb else "none"))
        f.addRow("GPIOs", val(f"{len(spec.gpios)}: {self._ranges(spec.gpios)}"))
        f.addRow("ADC pins", val(self._ranges(spec.adc) or "none"))
        f.addRow("I2C default", val(f"SDA {spec.i2c_default[0]}, SCL {spec.i2c_default[1]}"))
        if spec.spi_default:
            f.addRow("SPI default", val(", ".join(f"{k.upper()} {v}" for k, v in spec.spi_default.items())))
        if spec.reserved:
            res = "\n".join(f"GPIO{g}: {why}" for g, why in sorted(spec.reserved.items()))
            f.addRow("Take care", val(res))
        f.addRow("Engine", val(spec.status, "stable: the chip is fully modelled; beta: most of it, see the README's known limits"))
        return box

    def _system_box(self, info: dict) -> QGroupBox:
        box = QGroupBox(f"This board in the system \"{info['system']}\"")
        f = QFormLayout(box)
        f.addRow("Name", QLabel(info["name"]))
        f.addRow("MAC address", QLabel(info["mac"]))
        if info.get("ip"):
            f.addRow("Network address", QLabel(f"{info['ip']} (Wi-Fi \"{info['ssid']}\")"))
        links = QLabel("\n".join(info["links"]) or "no links")
        links.setWordWrap(True)
        f.addRow("Links", links)
        b = QPushButton("Edit system...")
        b.clicked.connect(lambda: self.editSystem.emit())
        f.addRow("", b)
        return box

    def _board_view(self) -> None:
        p = self.project
        g = QGroupBox("Board")
        f = QFormLayout(g)
        cb = QComboBox()
        cb.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        cb.setMinimumContentsLength(12)
        for b in catalog.BOARDS.values():
            cb.addItem(b.label, b.id)
        cb.setCurrentIndex(max(0, cb.findData(p.data["board"])))
        cb.currentIndexChanged.connect(lambda _i: (not self._building) and self.boardChanged.emit(cb.currentData()))
        name = QLineEdit(p.name)
        name.setToolTip("The project's name (title bar, Recent, start page); the folder keeps its name")
        name.editingFinished.connect(lambda: (not self._building) and self.nameChanged.emit(name.text()))
        f.addRow("Project", name)
        f.addRow("Board", cb)
        f.addRow("Arduino FQBN", QLabel(p.fqbn))
        f.addRow("Sketch", QLabel(str(p.sketch_main().relative_to(p.root))))
        self.lay.addWidget(g)
        self.lay.addWidget(self._board_details(p.board))
        info = self.system_info_fn()
        if info:
            self.lay.addWidget(self._system_box(info))

        s = p.data["sim"]
        sim = QGroupBox("Simulation")
        sf = QFormLayout(sim)
        wifi = (s.get("wifi") or [{}])[0] if s.get("wifi") else {}
        ssid = QLineEdit(wifi.get("ssid", "")); ssid.setPlaceholderText("no Wi-Fi access point")
        psk = QLineEdit(wifi.get("psk", "")); psk.setPlaceholderText("open network")
        fwd = QLineEdit(", ".join(s.get("hostfwd", []))); fwd.setPlaceholderText("e.g. 8080:80")
        def commit():
            if self._building:
                return
            cfg = {"wifi": [{"ssid": ssid.text().strip(), "psk": psk.text()}] if ssid.text().strip() else [],
                   "hostfwd": [x.strip() for x in fwd.text().split(",") if x.strip()]}
            self.simConfigChanged.emit(cfg)
        for w in (ssid, psk, fwd):
            w.editingFinished.connect(commit)
        sf.addRow("Wi-Fi SSID", ssid)
        sf.addRow("Wi-Fi password", psk)
        sf.addRow("Port forwards", fwd)
        note = QLabel("The firmware joins this virtual access point (DHCP, DNS, NTP, internet through the host). "
                      "A forward host:guest makes the firmware's TCP port reachable at localhost:host (Browser tab).")
        note.setWordWrap(True); note.setStyleSheet("color: #555")
        sf.addRow(note)
        more = QPushButton("More settings...")
        more.setToolTip("Several access points, networks and Bluetooth devices around, the console, flash and PSRAM")
        more.clicked.connect(lambda: self.simSettings.emit())
        sf.addRow("", more)
        self.lay.addWidget(sim)

        # faults for the running simulation: how does the firmware cope?
        fl = getattr(self, "_faults", None) or {"adc": 0.0, "signal": -40, "loss": 0}
        self._faults = fl
        faults = QGroupBox("Faults (while running)")
        ff = QFormLayout(faults)
        noise = QDoubleSpinBox(); noise.setRange(0, 500); noise.setSuffix(" mV"); noise.setValue(fl["adc"])
        noise.setToolTip("Random noise on every ADC reading (standard deviation): does the firmware filter it?")
        signal = QSpinBox(); signal.setRange(-100, -20); signal.setSuffix(" dBm"); signal.setValue(fl["signal"])
        signal.setToolTip("The access points' signal strength: -40 strong (the default), -70 fair, -85 weak, -95 barely there")
        loss = QSpinBox(); loss.setRange(0, 100); loss.setSuffix(" %"); loss.setValue(fl["loss"])
        loss.setToolTip("Data packets lost each way: TCP retries, UDP and DNS time out (joining the network still works)")
        def adc(v):
            fl["adc"] = v; self.faultRequested.emit("adc_noise", v)
        def wifi(*_):
            fl["signal"], fl["loss"] = signal.value(), loss.value()
            self.faultRequested.emit("wifi", (signal.value(), loss.value()))
        noise.editingFinished.connect(lambda: adc(noise.value()))
        signal.editingFinished.connect(wifi)
        loss.editingFinished.connect(wifi)
        ff.addRow("ADC noise", noise)
        ff.addRow("Wi-Fi signal", signal)
        ff.addRow("Packet loss", loss)
        bo = QPushButton("Brown-out")
        bo.setToolTip("The supply sags (a weak battery, a motor starting): the chip resets with the brown-out cause")
        bo.clicked.connect(lambda: self.faultRequested.emit("brownout", None))
        ff.addRow("", bo)
        self.lay.addWidget(faults)

        issues = p.validate()
        box = QGroupBox(f"Circuit check ({len(issues)})")
        v = QVBoxLayout(box)
        if not issues:
            v.addWidget(QLabel("No problems."))
        lst = QListWidget()
        for i in issues:
            it = QListWidgetItem(icon("alert-triangle", "#b03030" if i.level == "error" else "#a07000"), str(i).split(": ", 1)[1])
            lst.addItem(it)
        if issues:
            lst.setMinimumHeight(min(220, 24 * len(issues) + 8))
            v.addWidget(lst)
        self.lay.addWidget(box)
        hint = QLabel("Select a part to wire it. Drag parts from the palette onto the canvas; drag from a part's pin "
                      "square onto a board pin to connect it.")
        hint.setWordWrap(True); hint.setStyleSheet("color: #555")
        self.lay.addWidget(hint)
