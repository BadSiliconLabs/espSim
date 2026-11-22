"""The logic analyzer: digital GPIO traces from the simulation, analog channels, cursors,
measurements, protocol decoders and VCD export."""
from __future__ import annotations

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont
from PySide6.QtWidgets import (QCheckBox, QComboBox, QFormLayout, QGroupBox, QHBoxLayout, QHeaderView, QLabel,
                               QPushButton, QSpinBox, QSplitter, QTableWidget, QTableWidgetItem, QTabWidget, QToolBar,
                               QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from ..analyzer import DECODERS, describe_bus, merge_register_reads
from .common import MONO, icon

from .common import is_dark as _is_dark
pg.setConfigOptions(antialias=False, background="#1e1f22" if _is_dark() else "w", foreground="#cfcfcf" if _is_dark() else "#333")
SPANS = [("1 ms", 1e-3), ("10 ms", 1e-2), ("100 ms", 0.1), ("1 s", 1.0), ("5 s", 5.0), ("10 s", 10.0), ("30 s", 30.0), ("all", 0)]
COLORS = ["#1f5fbf", "#c0392b", "#16a085", "#8e44ad", "#d35400", "#2c3e50", "#27ae60", "#b7950b"]


def fmt_t(s: float) -> str:
    a = abs(s)
    if a >= 1:
        return f"{s:.4f} s"
    if a >= 1e-3:
        return f"{s * 1e3:.4f} ms"
    if a >= 1e-6:
        return f"{s * 1e6:.3f} us"
    return f"{s * 1e9:.1f} ns"


def fmt_hz(f: float) -> str:
    if f >= 1e6:
        return f"{f / 1e6:.4f} MHz"
    if f >= 1e3:
        return f"{f / 1e3:.4f} kHz"
    return f"{f:.4f} Hz"


class AnalyzerView(QWidget):
    exportRequested = Signal()
    exportSigrokRequested = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.session = None
        self.pin_names: dict[int, str] = {}
        self._version = -1
        self._annotations: list = []
        v = QVBoxLayout(self)
        v.setContentsMargins(2, 2, 2, 2)
        tb = QToolBar()
        tb.setIconSize(tb.iconSize() * 0.8)
        self.live = QCheckBox("Follow live")
        self.live.setChecked(True)
        tb.addWidget(self.live)
        tb.addWidget(QLabel("  Window "))
        self.span = QComboBox()
        for label, s in SPANS:
            self.span.addItem(label, s)
        self.span.setCurrentIndex(3)
        tb.addWidget(self.span)
        tb.addSeparator()
        a = tb.addAction(icon("zoom-reset"), "Fit all")
        a.triggered.connect(self.fit_all)
        self.cursors = tb.addAction(icon("ruler-measure"), "Cursors")
        self.cursors.setCheckable(True)
        self.cursors.toggled.connect(self.toggle_cursors)
        tb.addSeparator()
        tb.addAction(icon("eraser"), "Clear capture").triggered.connect(self.clear)
        tb.addAction(icon("download"), "Export VCD").triggered.connect(self.exportRequested)
        tb.addAction(icon("download"), "Export for PulseView (.sr)").triggered.connect(self.exportSigrokRequested)
        self.readout = QLabel("")
        self.readout.setFont(QFont(MONO, 9))
        tb.addSeparator()
        tb.addWidget(self.readout)
        v.addWidget(tb)

        split = QSplitter(Qt.Horizontal)
        self.channels = QTreeWidget()
        self.channels.setHeaderLabels(["Channel", "Edges"])
        self.channels.setColumnWidth(0, 210)
        self.dig_root = QTreeWidgetItem(["Digital (GPIO)", ""])
        self.ana_root = QTreeWidgetItem(["Analog", ""])
        self.bus_root = QTreeWidgetItem(["Bus (hardware I2C / SPI)", ""])
        self.channels.addTopLevelItems([self.dig_root, self.bus_root, self.ana_root])
        self.bus_root.setExpanded(True)
        self.dig_root.setExpanded(True)
        self.ana_root.setExpanded(True)
        self.channels.itemChanged.connect(lambda *_: self.redraw(force=True))
        self.channels.currentItemChanged.connect(lambda *_: self.update_measure())
        split.addWidget(self.channels)

        plots = QWidget()
        pv = QVBoxLayout(plots)
        pv.setContentsMargins(0, 0, 0, 0)
        self.dplot = pg.PlotWidget()
        self.dplot.setMouseEnabled(x=True, y=False)
        self.dplot.showGrid(x=True, y=False, alpha=0.25)
        self.dplot.setLabel("bottom", "emulated time", units="s")
        self.dplot.getPlotItem().hideButtons()
        self.aplot = pg.PlotWidget()
        self.aplot.setXLink(self.dplot)
        self.aplot.showGrid(x=True, y=True, alpha=0.25)
        self.aplot.addLegend(offset=(10, 5))
        self.aplot.setMaximumHeight(200)
        self.aplot.getPlotItem().hideButtons()
        pv.addWidget(self.dplot, 3)
        pv.addWidget(self.aplot, 1)
        split.addWidget(plots)

        side = QWidget()
        sv = QVBoxLayout(side)
        sv.setContentsMargins(2, 0, 2, 0)
        mbox = QGroupBox("Measure (selected channel, visible window)")
        mf = QVBoxLayout(mbox)
        self.measure_label = QLabel("Select a digital channel.")
        self.measure_label.setFont(QFont(MONO, 9))
        self.measure_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        mf.addWidget(self.measure_label)
        sv.addWidget(mbox)
        dbox = QGroupBox("Decode")
        df = QFormLayout(dbox)
        self.proto = QComboBox()
        self.proto.addItems(list(DECODERS))
        self.proto.currentTextChanged.connect(self._proto_fields)
        df.addRow("Protocol", self.proto)
        self.pin_boxes: dict[str, QComboBox] = {}
        self.pin_rows = QWidget()
        self.pin_form = QFormLayout(self.pin_rows)
        self.pin_form.setContentsMargins(0, 0, 0, 0)
        df.addRow(self.pin_rows)
        self.baud = QSpinBox()
        self.baud.setRange(300, 5_000_000)
        self.baud.setValue(115200)
        df.addRow("Baud (UART)", self.baud)
        run = QPushButton(icon("player-play"), "Decode visible window")
        run.clicked.connect(self.decode)
        df.addRow(run)
        sv.addWidget(dbox)
        self.frames = QTableWidget(0, 3)
        self.frames.setHorizontalHeaderLabels(["Time", "Data", "Kind"])
        self.frames.verticalHeader().setVisible(False)
        self.frames.cellDoubleClicked.connect(self._goto_frame)
        self.bus_table = QTableWidget(0, 3)
        self.bus_table.setHorizontalHeaderLabels(["Time", "Device", "Transaction"])
        self.bus_table.verticalHeader().setVisible(False)
        self.bus_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.Stretch)
        self.bus_table.setWordWrap(False)
        self.bus_table.setColumnWidth(0, 86)
        self.bus_table.setColumnWidth(1, 56)
        self.bus_table.verticalHeader().setDefaultSectionSize(20)
        self.bus_table.cellDoubleClicked.connect(lambda r, c: self._goto_frame(r, c, self.bus_table))
        self.side_tabs = QTabWidget()
        self.side_tabs.addTab(self.bus_table, "Bus transactions")
        self.side_tabs.addTab(self.frames, "Decoded frames")
        sv.addWidget(self.side_tabs, 1)
        self.part_types: dict[str, str] = {}
        split.addWidget(side)
        split.setSizes([280, 860, 300])
        v.addWidget(split)

        self.cur_a = pg.InfiniteLine(angle=90, movable=True, pen=pg.mkPen("#d35400", width=1.5), label="A")
        self.cur_b = pg.InfiniteLine(angle=90, movable=True, pen=pg.mkPen("#16a085", width=1.5), label="B")
        for c in (self.cur_a, self.cur_b):
            c.sigPositionChanged.connect(self._cursor_readout)
        self.dplot.getViewBox().sigXRangeChanged.connect(lambda *_: (not self.live.isChecked()) and self.update_measure())
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.redraw)
        self.timer.start(120)
        self._proto_fields(self.proto.currentText())

    # ------------------------------------------------------------------ data
    def set_session(self, session, pin_names: dict[int, str]) -> None:
        self.session = session
        self.pin_names = pin_names
        self._version = -1
        self.redraw(force=True)

    def clear(self) -> None:
        if self.session:
            self.session.signals.clear()
        self.redraw(force=True)

    def _sync_channels(self) -> None:
        st = self.session.signals
        have = {self.dig_root.child(i).data(0, Qt.UserRole): self.dig_root.child(i) for i in range(self.dig_root.childCount())}
        self.channels.blockSignals(True)
        for pin in st.pins():
            it = have.get(pin)
            if it is None:
                name = self.pin_names.get(pin, "")
                it = QTreeWidgetItem([f"GPIO{pin}" + (f"  {name}" if name else ""), "0"])
                it.setData(0, Qt.UserRole, pin)
                it.setCheckState(0, Qt.Checked if (name or len(have) < 8) else Qt.Unchecked)
                self.dig_root.addChild(it)
                self._refresh_pin_boxes()
            it.setText(1, str(len(st.t.get(pin, []))))
        have_bus = {self.bus_root.child(i).data(0, Qt.UserRole): self.bus_root.child(i) for i in range(self.bus_root.childCount())}
        for b, dev, n in st.bus_devices():
            it = have_bus.get(dev)
            if it is None:
                it = QTreeWidgetItem([f"{dev}  ({b})", "0"])
                it.setData(0, Qt.UserRole, dev)
                it.setCheckState(0, Qt.Checked)
                self.bus_root.addChild(it)
            it.setText(1, str(n))
        names = {self.ana_root.child(i).text(0) for i in range(self.ana_root.childCount())}
        for name in sorted(st.analog):
            if name not in names:
                it = QTreeWidgetItem([name, ""])
                it.setCheckState(0, Qt.Checked)
                self.ana_root.addChild(it)
        self.channels.blockSignals(False)

    def checked_pins(self) -> list[int]:
        return [self.dig_root.child(i).data(0, Qt.UserRole) for i in range(self.dig_root.childCount())
                if self.dig_root.child(i).checkState(0) == Qt.Checked]

    def redraw(self, force: bool = False) -> None:
        if not self.isVisible() and not force:
            return
        if not self.session:
            return
        st = self.session.signals
        if st.version == self._version and not force and not self.live.isChecked():
            return
        self._version = st.version
        self._sync_channels()
        end = st.end_time
        span = self.span.currentData()
        if self.live.isChecked():
            x0 = 0.0 if not span else max(0.0, end - span)
            x1 = max(end, x0 + (span or 1e-3))
        else:
            (x0, x1) = self.dplot.getViewBox().viewRange()[0]
        pins = self.checked_pins()
        self.dplot.clear()
        ticks = []
        for i, pin in enumerate(pins):
            x, y = st.step_xy(pin, x0 - (x1 - x0) * 0.1, x1 + (x1 - x0) * 0.1)
            off = -i * 1.6
            self.dplot.plot(x, y.astype(float) + off, pen=pg.mkPen(COLORS[i % len(COLORS)], width=1.4))
            ticks.append((off + 0.5, f"GPIO{pin} {self.pin_names.get(pin, '')}"[:26]))
        lanes = [self.bus_root.child(i).data(0, Qt.UserRole) for i in range(self.bus_root.childCount())
                 if self.bus_root.child(i).checkState(0) == Qt.Checked]
        in_view = merge_register_reads(st.bus_query(x0, x1, limit=20000))
        n_dig = len(pins)
        for j, dev in enumerate(lanes):
            off = -(n_dig + j) * 1.6
            evs = [e for e in in_view if (e["dev"] or f"cs{e['addr']}") == dev]
            ticks.append((off + 0.5, f"bus {dev}"[:26]))
            self.dplot.plot([x0, x1], [off + 0.5, off + 0.5], pen=pg.mkPen("#d0d0d0", width=1))
            if not evs:
                continue
            xs = [e["t"] for e in evs]
            brushes = [pg.mkBrush({"r": "#16a085", "w": "#1f5fbf", "c": "#c0392b", "d": "#7f8c8d", "x": "#8e44ad"}.get(e["dir"], "#555")) for e in evs]
            self.dplot.addItem(pg.ScatterPlotItem(xs, [off + 0.5] * len(xs), symbol="s", size=7, pen=None, brush=brushes))
            if len(evs) <= 60:
                gap = (x1 - x0) / 7          # label a transaction only where its text has room
                last = -1e9
                for e in evs:
                    if e["t"] - last < gap:
                        continue
                    last = e["t"]
                    t = pg.TextItem(describe_bus(e, self.part_types.get(e["dev"]))[:34], color="#333", anchor=(0, 1))
                    t.setFont(QFont(MONO, 7))
                    t.setPos(e["t"], off + 0.75)
                    self.dplot.addItem(t)
        self._fill_bus_table(in_view)
        self.dplot.getAxis("left").setTicks([ticks])
        self.dplot.getAxis("left").setWidth(170)
        rows = len(pins) + len(lanes)
        if rows:
            self.dplot.setYRange(-(rows - 1) * 1.6 - 0.3, 1.3, padding=0)
        for a in self._annotations:
            self.dplot.addItem(a)
        if self.cursors.isChecked():
            self.dplot.addItem(self.cur_a)
            self.dplot.addItem(self.cur_b)
        self.aplot.clear()
        self.aplot.addLegend(offset=(10, 5))
        for j in range(self.ana_root.childCount()):
            it = self.ana_root.child(j)
            if it.checkState(0) != Qt.Checked:
                continue
            name = it.text(0)
            with st._lock:
                ts, vs = st.analog.get(name, ([], []))
                ts, vs = list(ts), list(vs)
            if not ts:
                continue
            ts.append(end)
            vs.append(vs[-1])
            self.aplot.plot(np.array(ts), np.array(vs), stepMode=None, pen=pg.mkPen(COLORS[(j + 3) % len(COLORS)], width=1.4), name=name)
        if self.live.isChecked():
            self.dplot.setXRange(x0, x1, padding=0)
            self.update_measure()

    def _fill_bus_table(self, events: list[dict]) -> None:
        if not self.isVisible() or self.side_tabs.currentWidget() is not self.bus_table:
            return
        import time as _t
        key = (len(events), events[-1]["t"] if events else 0)
        if key == getattr(self, "_bus_key", None) or (self.live.isChecked() and _t.time() - getattr(self, "_bus_at", 0) < 0.5):
            return
        self._bus_key, self._bus_at = key, _t.time()
        shown = events[-1500:]
        self.bus_table.setUpdatesEnabled(False)
        self.bus_table.setRowCount(len(shown))
        for r, e in enumerate(shown):
            it = QTableWidgetItem(fmt_t(e["t"]))
            it.setData(Qt.UserRole, e["t"])
            self.bus_table.setItem(r, 0, it)
            dev = QTableWidgetItem(e["dev"] or f"cs{e['addr']}")
            dev.setToolTip(f"{e['bus'].upper()} " + (f"address 0x{e['addr']:02X}" if e["bus"] == "i2c" else f"CS GPIO{e['addr']}"))
            self.bus_table.setItem(r, 1, dev)
            what = QTableWidgetItem(describe_bus(e, self.part_types.get(e["dev"])))
            what.setToolTip(what.text())
            self.bus_table.setItem(r, 2, what)
        self.bus_table.setUpdatesEnabled(True)
        if self.live.isChecked():
            self.bus_table.scrollToBottom()

    def fit_all(self) -> None:
        self.live.setChecked(False)
        if self.session:
            self.dplot.setXRange(0, max(self.session.signals.end_time, 1e-3), padding=0.02)
        self.redraw(force=True)

    # ------------------------------------------------------------------ cursors and measurement
    def toggle_cursors(self, on: bool) -> None:
        if on:
            x0, x1 = self.dplot.getViewBox().viewRange()[0]
            self.cur_a.setValue(x0 + (x1 - x0) * 0.3)
            self.cur_b.setValue(x0 + (x1 - x0) * 0.6)
        self.redraw(force=True)
        self._cursor_readout()

    def _cursor_readout(self) -> None:
        if not self.cursors.isChecked():
            self.readout.setText("")
            return
        a, b = self.cur_a.value(), self.cur_b.value()
        dt = abs(b - a)
        self.readout.setText(f"  A {fmt_t(a)}   B {fmt_t(b)}   dt {fmt_t(dt)}" + (f"   1/dt {fmt_hz(1 / dt)}" if dt > 0 else ""))

    def update_measure(self) -> None:
        it = self.channels.currentItem()
        if not self.session or not it or it.parent() is not self.dig_root:
            return
        pin = it.data(0, Qt.UserRole)
        x0, x1 = self.dplot.getViewBox().viewRange()[0]
        m = self.session.signals.measure(pin, max(0.0, x0), x1)
        lines = [f"GPIO{pin}  {self.pin_names.get(pin, '')}", f"edges     {m['edges']} ({m['rising']} rising)"]
        if m.get("freq_hz"):
            lines.append(f"frequency {fmt_hz(m['freq_hz'])}")
            lines.append(f"period    {fmt_t(m['period_s'])}")
        if "duty" in m:
            lines.append(f"duty      {m['duty'] * 100:.2f} %")
        if "pulse_high_s" in m:
            lines.append(f"high      {fmt_t(m['pulse_high_s'])}")
        self.measure_label.setText("\n".join(lines))

    # ------------------------------------------------------------------ decoding
    def _proto_fields(self, proto: str) -> None:
        while self.pin_form.rowCount():
            self.pin_form.removeRow(0)
        self.pin_boxes = {}
        names = {"uart": ["pin"], "i2c": ["sda", "scl"], "spi": ["sclk", "mosi", "cs"], "onewire": ["pin"]}[proto]
        for n in names:
            cb = QComboBox()
            self.pin_boxes[n] = cb
            self.pin_form.addRow(n, cb)
        self.baud.setEnabled(proto == "uart")
        self._refresh_pin_boxes()

    def _refresh_pin_boxes(self) -> None:
        pins = [self.dig_root.child(i).data(0, Qt.UserRole) for i in range(self.dig_root.childCount())]
        for n, cb in self.pin_boxes.items():
            cur = cb.currentData()
            cb.clear()
            if n == "cs":
                cb.addItem("(none)", None)
            for p in pins:
                cb.addItem(f"GPIO{p} {self.pin_names.get(p, '')}", p)
            i = cb.findData(cur)
            if i >= 0:
                cb.setCurrentIndex(i)

    def decode(self) -> None:
        if not self.session:
            return
        proto = self.proto.currentText()
        args = {n: cb.currentData() for n, cb in self.pin_boxes.items()}
        if any(v is None for k, v in args.items() if k != "cs"):
            self.measure_label.setText("Choose the decoder's pins first.")
            return
        if proto == "spi" and args.get("cs") is None:
            args.pop("cs")
        x0, x1 = self.dplot.getViewBox().viewRange()[0]
        kw = {"baud": self.baud.value()} if proto == "uart" else {}
        frames = DECODERS[proto](self.session.signals, **args, t0=max(0.0, x0), t1=x1, **kw)
        self.frames.setRowCount(len(frames))
        self._annotations = []
        for r, f in enumerate(frames[:2000]):
            self.frames.setItem(r, 0, QTableWidgetItem(fmt_t(f.t0)))
            self.frames.setItem(r, 1, QTableWidgetItem(f.text))
            self.frames.setItem(r, 2, QTableWidgetItem(f.kind))
            self.frames.item(r, 0).setData(Qt.UserRole, f.t0)
            if r < 300:
                t = pg.TextItem(f.text, color="#7a1f1f", anchor=(0, 1))
                t.setPos(f.t0, 1.35)
                self._annotations.append(t)
        self.live.setChecked(False)
        self.redraw(force=True)

    def _goto_frame(self, row: int, _col: int, table=None) -> None:
        it = (table or self.frames).item(row, 0)
        if it:
            t = it.data(Qt.UserRole)
            x0, x1 = self.dplot.getViewBox().viewRange()[0]
            w = (x1 - x0) / 2
            self.live.setChecked(False)
            self.dplot.setXRange(t - w / 4, t + w / 4, padding=0)
