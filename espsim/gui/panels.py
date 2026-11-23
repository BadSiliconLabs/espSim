"""Bottom panels: serial console, build output, problems, activity log."""
from __future__ import annotations

import re

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QFont, QTextCursor
from PySide6.QtWidgets import (QCheckBox, QComboBox, QHBoxLayout, QLineEdit, QPlainTextEdit, QPushButton, QToolButton,
                               QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from .common import MONO, icon

ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


class Console(QWidget):
    """A serial terminal: output, an input line, line-ending choice, clear, timestamps, autoscroll."""
    send = Signal(str, str)        # text, line ending

    def __init__(self, title: str = "", show_source: bool = False, parent=None):
        super().__init__(parent)
        v = QVBoxLayout(self)
        v.setContentsMargins(2, 2, 2, 2)
        self.out = QPlainTextEdit()
        self.out.setReadOnly(True)
        self.out.setMaximumBlockCount(20000)
        self.out.setFont(QFont(MONO, 9))
        self.out.setStyleSheet("QPlainTextEdit { background: #1e1e1e; color: #e4e4e4; }")
        v.addWidget(self.out)
        row = QHBoxLayout()
        self.input = QLineEdit()
        self.input.setPlaceholderText("Type a line for the firmware and press Enter")
        self.input.returnPressed.connect(self._send)
        self.history: list[str] = []
        self.ending = QComboBox()
        for label, val in (("LF", "\n"), ("CR", "\r"), ("CR+LF", "\r\n"), ("none", "")):
            self.ending.addItem(label, val)
        self.ts = QCheckBox("time")
        self.ts.setToolTip("prefix lines with the emulated time")
        self.auto = QCheckBox("autoscroll")
        self.auto.setChecked(True)
        clear = QToolButton()
        clear.setIcon(icon("eraser"))
        clear.setToolTip("Clear")
        clear.clicked.connect(self.out.clear)
        b = QPushButton(icon("arrow-right"), "Send")
        b.clicked.connect(self._send)
        for w in (self.input, self.ending, b, self.ts, self.auto, clear):
            row.addWidget(w)
        row.setStretch(0, 1)
        v.addLayout(row)
        self._at_line_start = True
        self.sim_time = 0.0

    def _send(self) -> None:
        t = self.input.text()
        self.history.append(t)
        self.send.emit(t, self.ending.currentData())
        self.input.clear()

    def write(self, data: str, t: float | None = None) -> None:
        data = ANSI.sub("", data).replace("\r\n", "\n").replace("\r", "")
        if not data:
            return
        if self.ts.isChecked():
            stamp = f"[{(t if t is not None else self.sim_time):9.3f}] "
            out = []
            for ch in data.split("\n"):
                out.append((stamp if self._at_line_start and ch else "") + ch)
                self._at_line_start = True
            if not data.endswith("\n"):
                self._at_line_start = False
            data = "\n".join(out)
        sb = self.out.verticalScrollBar()
        at_bottom = sb.value() >= sb.maximum() - 4
        c = self.out.textCursor()
        c.movePosition(QTextCursor.End)
        c.insertText(data)
        if self.auto.isChecked() and at_bottom:
            sb.setValue(sb.maximum())

    def note(self, text: str) -> None:
        self.write(f"\n-- {text} --\n")


class BuildOutput(QPlainTextEdit):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setReadOnly(True)
        self.setMaximumBlockCount(30000)
        self.setFont(QFont(MONO, 9))

    def add(self, line: str) -> None:
        self.appendPlainText(line)


class Problems(QTreeWidget):
    jump = Signal(str, int, int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setHeaderLabels(["", "Message", "File", "Line"])
        self.setRootIsDecorated(False)
        self.setColumnWidth(0, 28)
        self.setColumnWidth(1, 560)
        self.itemDoubleClicked.connect(lambda it, _c: it.data(0, Qt.UserRole) and self.jump.emit(*it.data(0, Qt.UserRole)))

    def set_items(self, diags: list[dict], issues: list[dict]) -> None:
        self.clear()
        for d in diags:
            it = QTreeWidgetItem(["", d["message"], d["file"].split("/")[-1], str(d["line"])])
            it.setIcon(0, icon("alert-triangle", "#c03030" if d["level"] == "error" else "#a07000"))
            it.setData(0, Qt.UserRole, (d["file"], d["line"], d.get("col", 0)))
            it.setToolTip(1, d["message"])
            self.addTopLevelItem(it)
        for i in issues:
            it = QTreeWidgetItem(["", (f"{i['part']}: " if i.get("part") else "") + i["message"], "circuit", ""])
            it.setIcon(0, icon("plug", "#c03030" if i["level"] == "error" else "#a07000"))
            self.addTopLevelItem(it)

    def add_crash(self, c: dict) -> None:
        """A decoded firmware crash: the reason, then the backtrace (each line with a source file opens it)."""
        head = c["text"].splitlines()[0]
        top = QTreeWidgetItem(["", head, "firmware", f"{c.get('sim_time', 0):.2f} s"])
        top.setIcon(0, icon("alert-triangle", "#c03030"))
        top.setToolTip(1, c["text"])
        for f in c.get("frames", []):
            name = f["file"].split("/")[-1] if f.get("file") else ""
            ch = QTreeWidgetItem(["", ("(inlined) " if f.get("inlined") else "") + f"{f['function']}  {f['addr']}", name,
                                  str(f["line"]) if f.get("line") else ""])
            if f.get("file") and f.get("line"):
                ch.setData(0, Qt.UserRole, (f["file"], f["line"], 0))
            top.addChild(ch)
        self.insertTopLevelItem(0, top)
        top.setExpanded(True)


class Activity(QTreeWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setHeaderLabels(["Time", "By", "Action", "Detail"])
        self.setRootIsDecorated(False)
        self.setColumnWidth(0, 70)
        self.setColumnWidth(1, 60)
        self.setColumnWidth(2, 200)

    def add(self, e: dict) -> None:
        it = QTreeWidgetItem([e["time"], e["origin"], e["action"], e.get("detail", "")])
        if e["origin"] == "agent":
            for c in range(4):
                it.setBackground(c, QColor("#e6efff"))
            it.setIcon(1, icon("robot", "#2f5fb5"))
        elif e["origin"] == "file":
            it.setIcon(1, icon("file-text", "#666"))
        if "FAILED" in e["action"]:
            it.setForeground(2, QColor("#b03030"))
        it.setToolTip(3, e.get("detail", ""))
        self.addTopLevelItem(it)
        self.scrollToBottom()
        while self.topLevelItemCount() > 1000:
            self.takeTopLevelItem(0)
