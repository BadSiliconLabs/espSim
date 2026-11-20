"""Real hardware: choose the port, flash the build, erase, read chip info, serial monitor."""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (QCheckBox, QComboBox, QFormLayout, QGroupBox, QHBoxLayout, QLabel, QPlainTextEdit,
                               QProgressBar, QPushButton, QVBoxLayout, QWidget)

from .. import flasher
from .common import MONO, icon


class HardwareView(QWidget):
    flashRequested = Signal(str, int, bool)
    monitorRequested = Signal(str, int)
    monitorStop = Signal()
    eraseRequested = Signal(str)
    infoRequested = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        v = QVBoxLayout(self)
        box = QGroupBox("Board connection")
        f = QFormLayout(box)
        row = QHBoxLayout()
        self.port = QComboBox()
        self.port.setMinimumWidth(320)
        self.port.setEditable(True)
        ref = QPushButton(icon("refresh"), "Refresh")
        ref.clicked.connect(self.refresh)
        row.addWidget(self.port, 1)
        row.addWidget(ref)
        f.addRow("Serial port", row)
        self.baud = QComboBox()
        for b in (115200, 460800, 921600, 1500000, 2000000):
            self.baud.addItem(str(b), b)
        self.baud.setCurrentIndex(2)
        f.addRow("Flash baud", self.baud)
        self.mon_baud = QComboBox()
        for b in (9600, 57600, 115200, 230400, 460800, 921600):
            self.mon_baud.addItem(str(b), b)
        self.mon_baud.setCurrentIndex(2)
        f.addRow("Monitor baud", self.mon_baud)
        self.erase = QCheckBox("Erase the whole flash first")
        f.addRow(self.erase)
        v.addWidget(box)
        btns = QHBoxLayout()
        self.flash_btn = QPushButton(icon("bolt"), "Build and flash")
        self.flash_btn.clicked.connect(lambda: self.flashRequested.emit(self.port.currentText().split(" ")[0], self.baud.currentData(), self.erase.isChecked()))
        self.mon_btn = QPushButton(icon("terminal-2"), "Open serial monitor")
        self.mon_btn.setCheckable(True)
        self.mon_btn.toggled.connect(self._monitor)
        info = QPushButton(icon("info-circle"), "Chip info")
        info.clicked.connect(lambda: self.infoRequested.emit(self.port.currentText().split(" ")[0]))
        er = QPushButton(icon("eraser"), "Erase flash")
        er.clicked.connect(lambda: self.eraseRequested.emit(self.port.currentText().split(" ")[0]))
        for b in (self.flash_btn, self.mon_btn, info, er):
            btns.addWidget(b)
        btns.addStretch(1)
        v.addLayout(btns)
        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        v.addWidget(self.progress)
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setFont(QFont(MONO, 9))
        v.addWidget(self.log, 1)
        note = QLabel("The serial monitor output appears in the Console panel, tab \"Device\". Flashing closes it first.")
        note.setStyleSheet("color: #555")
        v.addWidget(note)
        self.refresh()

    def refresh(self) -> None:
        cur = self.port.currentText()
        self.port.clear()
        ports = flasher.list_ports()
        for p in ports:
            self.port.addItem(f"{p['device']}  {p['description']}" + ("  (ESP?)" if p["likely_esp"] else ""), p["device"])
        if not ports:
            self.port.addItem("(no serial ports found - connect the board)")
        i = self.port.findText(cur)
        if i >= 0:
            self.port.setCurrentIndex(i)

    def _monitor(self, on: bool) -> None:
        if on:
            self.monitorRequested.emit(self.port.currentText().split(" ")[0], self.mon_baud.currentData())
            self.mon_btn.setText("Close serial monitor")
        else:
            self.monitorStop.emit()
            self.mon_btn.setText("Open serial monitor")

    def add_line(self, line: str) -> None:
        import re
        m = re.search(r"\((\d+)\s*%\)|(\d+)\s*%", line)
        if m:
            self.progress.setValue(int(m.group(1) or m.group(2)))
            if "Writing at" in line:
                return
        self.log.appendPlainText(line)
