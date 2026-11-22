"""Serial plotter: numbers the firmware prints are drawn as lines over time, like the Arduino IDE's plotter.

A line of numbers is one sample: "12 7.5 3" or "12,7.5,3" (series 1, 2, 3), or labelled "temp:21.5 hum:40"
(series by name). Other lines are ignored. Time is the emulated time the line arrived."""
from __future__ import annotations

import re
from collections import deque

import pyqtgraph as pg
from PySide6.QtWidgets import QCheckBox, QHBoxLayout, QLabel, QPushButton, QSpinBox, QVBoxLayout, QWidget

NUM = r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?"
LABELLED = re.compile(rf"([A-Za-z_][\w.\-]*)\s*[:=]\s*({NUM})")
PLAIN = re.compile(rf"^\s*{NUM}(?:\s*[,;\s\t]\s*{NUM})*\s*$")
COLOURS = ["#1f77b4", "#d62728", "#2ca02c", "#ff7f0e", "#9467bd", "#8c564b", "#e377c2", "#17becf"]


def parse(line: str) -> dict[str, float]:
    """The values on one serial line: {"temp": 21.5, ...} or {"1": .., "2": ..}; {} when it isn't a sample."""
    pairs = LABELLED.findall(line)
    if pairs:
        return {k: float(v) for k, v in pairs}
    if PLAIN.match(line):
        return {str(i + 1): float(v) for i, v in enumerate(re.findall(NUM, line))}
    return {}


class Plotter(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        v = QVBoxLayout(self); v.setContentsMargins(2, 2, 2, 2)
        bar = QHBoxLayout()
        self.pause = QCheckBox("Pause")
        self.window = QSpinBox(); self.window.setRange(1, 600); self.window.setValue(10); self.window.setSuffix(" s")
        clear = QPushButton("Clear"); clear.clicked.connect(self.clear)
        self.info = QLabel("print numbers on the serial port: 1 2 3, or temp:21.5 hum:40")
        self.info.setStyleSheet("color: #666")
        bar.addWidget(QLabel("last")); bar.addWidget(self.window); bar.addWidget(self.pause); bar.addWidget(clear)
        bar.addWidget(self.info, 1)
        v.addLayout(bar)
        from .common import is_dark
        self.plot = pg.PlotWidget(background="#1e1f22" if is_dark() else "w")
        self.plot.showGrid(x=True, y=True, alpha=0.3)
        self.plot.addLegend(offset=(5, 5))
        self.plot.setLabel("bottom", "emulated time", "s")
        v.addWidget(self.plot, 1)
        self.series: dict[str, tuple[deque, deque, pg.PlotDataItem]] = {}
        self._partial = ""
        self.t = 0.0

    def clear(self) -> None:
        for _, _, item in self.series.values():
            self.plot.removeItem(item)
        self.series.clear()
        self.plot.clear()
        self.plot.addLegend(offset=(5, 5))

    def feed(self, text: str, t: float) -> None:
        if self.pause.isChecked():
            return
        self.t = t
        text = self._partial + text
        lines = text.split("\n")
        self._partial = lines.pop()
        changed = False
        for line in lines:
            vals = parse(line.strip("\r"))
            for k, val in vals.items():
                if k not in self.series:
                    if len(self.series) >= len(COLOURS) * 2:
                        continue
                    pen = pg.mkPen(COLOURS[len(self.series) % len(COLOURS)], width=2)
                    self.series[k] = (deque(maxlen=20000), deque(maxlen=20000), self.plot.plot([], [], pen=pen, name=k))
                xs, ys, _ = self.series[k]
                xs.append(t); ys.append(val)
                changed = True
        if changed:
            self.redraw()

    def redraw(self) -> None:
        lo = self.t - self.window.value()
        for xs, ys, item in self.series.values():
            while xs and xs[0] < lo - 1:
                xs.popleft(); ys.popleft()
            item.setData(list(xs), list(ys))
        self.plot.setXRange(max(0.0, lo), max(self.t, 0.1), padding=0)
        self.info.setText(f"{len(self.series)} series")
