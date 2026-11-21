"""The inspector: the selected part's wiring and properties, or the board and simulation
settings when nothing is selected. Every edit applies at once (and saves espsim.json)."""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QSlider, QCheckBox, QColorDialog, QComboBox, QDoubleSpinBox, QFormLayout, QGroupBox, QHBoxLayout,
                               QLabel, QLineEdit, QListWidget, QListWidgetItem, QPushButton, QScrollArea, QSpinBox,
                               QVBoxLayout, QWidget)

from .. import catalog
from .common import icon


def c_name_of(w) -> str:
    return w.property("control")


class Inspector(QScrollArea):
    pinChanged = Signal(str, str, int)          # part, pin, gpio (-1 = none)
    propChanged = Signal(str, str, object)      # part, prop, value
    idChanged = Signal(str, str)
    deleteRequested = Signal(str)
    boardChanged = Signal(str)
    simConfigChanged = Signal(dict)
    sensorChanged = Signal(str, str, float)     # part, value name, value
    sdBrowse = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.project = None
        self.pid: str | None = None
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
        finally:
            self._building = False

    # ------------------------------------------------------------------ part
    def _gpio_combo(self, part: dict, pin: catalog.PinSpec) -> QComboBox:
        b = self.project.board
        cb = QComboBox()
        cb.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        cb.setMinimumContentsLength(8)
        cb.addItem("(not connected)", -1)
        owners = {}
        for p in self.project.parts:
            for n, g in p.get("pins", {}).items():
                if p["id"] != part["id"] or n != pin.name:
                    owners.setdefault(g, []).append(f"{p['id']}.{n}")
        pool = b.adc if pin.role == "analog" else b.gpios
        for g in pool:
            label = f"GPIO{g}"
            notes = []
            if g in b.reserved:
                notes.append(b.reserved[g])
            if g in owners:
                notes.append("used by " + ", ".join(owners[g]))
            if notes:
                label += "  -  " + "; ".join(notes)
            cb.addItem(label, g)
            if g in owners and pin.name not in ("sda", "scl", "sclk", "mosi", "miso"):
                cb.setItemData(cb.count() - 1, QColor("#b03030"), Qt.ForegroundRole)
            elif g in b.reserved:
                cb.setItemData(cb.count() - 1, QColor("#9a6a00"), Qt.ForegroundRole)
        cur = part.get("pins", {}).get(pin.name)
        i = cb.findData(cur if cur is not None else -1)
        cb.setCurrentIndex(max(0, i))
        cb.currentIndexChanged.connect(lambda _i, cb=cb, n=pin.name: (not self._building) and self.pinChanged.emit(part["id"], n, cb.currentData()))
        return cb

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
            if via:
                note = QLabel(f"Scanned by the keypad controller <b>{via}</b> (rows from {part.get('row0', 0)}, "
                              f"columns from {part.get('col0', 0)}); no GPIO pins. Clear <i>ctrl</i> below to wire it to GPIOs.")
                note.setWordWrap(True)
                wf.addRow(note)
            for ps in ([] if via else spec.pins):
                lab = QLabel(f"{ps.name}{'' if ps.required else ' (opt)'}")
                lab.setToolTip(ps.desc or ps.role)
                wf.addRow(lab, self._gpio_combo(part, ps))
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
        if pr.kind == "float":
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
        f.addRow("Board", cb)
        f.addRow("Arduino FQBN", QLabel(p.fqbn))
        f.addRow("Sketch", QLabel(str(p.sketch_main().relative_to(p.root))))
        self.lay.addWidget(g)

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
        self.lay.addWidget(sim)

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
