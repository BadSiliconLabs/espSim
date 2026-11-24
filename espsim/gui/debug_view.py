"""The Debug tab: the in-app debugger's controls (continue, pause, step over / into / out, restart, stop), the call
stack, the stopped frame's variables (values editable) and watch expressions. The debugging itself is
espsim.debugger.Debugger; the main window wires it to this panel and to the editor's breakpoints."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QAbstractItemView, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QListWidget,
                               QListWidgetItem, QPushButton, QSplitter, QTableWidget, QTableWidgetItem, QToolBar,
                               QVBoxLayout, QWidget)

from .common import icon


class DebugView(QWidget):
    frameSelected = Signal(int)                 # a call-stack level: show its variables and its line
    variableEdited = Signal(str, str)           # expression, new value
    watchesChanged = Signal()

    def __init__(self, actions: dict, parent=None):
        super().__init__(parent)
        v = QVBoxLayout(self)
        v.setContentsMargins(2, 2, 2, 2)
        tb = QToolBar()
        for k in ("start", "continue", "pause", "over", "into", "out", "restart", "stop"):
            if k in actions:
                tb.addAction(actions[k])
        v.addWidget(tb)
        self.status = QLabel("Not debugging. Click in the editor's margin to set breakpoints, then Start debugging "
                             "(Ctrl+Shift+D).")
        self.status.setWordWrap(True)
        v.addWidget(self.status)

        split = QSplitter(Qt.Horizontal)
        left = QWidget()
        lv = QVBoxLayout(left)
        lv.setContentsMargins(0, 0, 0, 0)
        lv.addWidget(QLabel("<b>Call stack</b>"))
        self.stack = QListWidget()
        self.stack.currentRowChanged.connect(lambda r: r >= 0 and not self._filling and self.frameSelected.emit(r))
        lv.addWidget(self.stack)
        split.addWidget(left)

        mid = QWidget()
        mv = QVBoxLayout(mid)
        mv.setContentsMargins(0, 0, 0, 0)
        mv.addWidget(QLabel("<b>Variables</b> (double-click a value to change it)"))
        self.vars = QTableWidget(0, 3)
        self.vars.setHorizontalHeaderLabels(["Name", "Value", "Type"])
        self.vars.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        self.vars.verticalHeader().setVisible(False)
        self.vars.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.vars.itemChanged.connect(self._var_edited)
        mv.addWidget(self.vars)
        split.addWidget(mid)

        right = QWidget()
        rv = QVBoxLayout(right)
        rv.setContentsMargins(0, 0, 0, 0)
        rv.addWidget(QLabel("<b>Watch</b>"))
        self.watch = QTableWidget(0, 2)
        self.watch.setHorizontalHeaderLabels(["Expression", "Value"])
        self.watch.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        self.watch.verticalHeader().setVisible(False)
        rv.addWidget(self.watch)
        row = QHBoxLayout()
        self.watch_edit = QLineEdit()
        self.watch_edit.setPlaceholderText("an expression: counter, last.volts, buf[3]")
        self.watch_edit.returnPressed.connect(self._add_watch)
        add = QPushButton(icon("plus"), "")
        add.setToolTip("Watch this expression")
        add.clicked.connect(self._add_watch)
        rm = QPushButton(icon("trash"), "")
        rm.setToolTip("Stop watching the selected expression")
        rm.clicked.connect(self._remove_watch)
        row.addWidget(self.watch_edit, 1)
        row.addWidget(add)
        row.addWidget(rm)
        rv.addLayout(row)
        split.addWidget(right)
        split.setSizes([260, 420, 300])
        v.addWidget(split, 1)
        self.watches: list[str] = []
        self._filling = False

    # ------------------------------------------------------------------ fill
    def show_status(self, text: str) -> None:
        self.status.setText(text)

    def show_stack(self, frames: list[dict], current: int = 0) -> None:
        self._filling = True
        self.stack.clear()
        for f in frames:
            where = f"{Path(f['file']).name}:{f['line']}" if f.get("file") and f.get("line") else (f.get("addr") or "")
            it = QListWidgetItem(f"{f.get('func', '??')}   {where}")
            it.setToolTip(f"{f.get('file') or ''}:{f.get('line') or ''}  {f.get('addr') or ''}")
            self.stack.addItem(it)
        if frames:
            self.stack.setCurrentRow(current)
        self._filling = False

    def show_variables(self, variables: list[dict]) -> None:
        self._filling = True
        self.vars.setRowCount(len(variables))
        for r, var in enumerate(variables):
            name = QTableWidgetItem(var["name"] + (" (arg)" if var.get("arg") else ""))
            name.setData(Qt.UserRole, var["name"])
            name.setFlags(name.flags() & ~Qt.ItemIsEditable)
            val = QTableWidgetItem(str(var.get("value", "")))
            val.setToolTip(str(var.get("value", "")))
            if str(var.get("value", "")).startswith("{") or "optimized out" in str(var.get("value", "")):
                val.setFlags(val.flags() & ~Qt.ItemIsEditable)
            ty = QTableWidgetItem(var.get("type", ""))
            ty.setFlags(ty.flags() & ~Qt.ItemIsEditable)
            for c, it in enumerate((name, val, ty)):
                self.vars.setItem(r, c, it)
        self.vars.resizeColumnToContents(0)
        self._filling = False

    def show_watches(self, values: dict[str, str]) -> None:
        self.watch.setRowCount(len(self.watches))
        for r, expr in enumerate(self.watches):
            for c, text in enumerate((expr, values.get(expr, ""))):
                it = QTableWidgetItem(text)
                it.setFlags(it.flags() & ~Qt.ItemIsEditable)
                self.watch.setItem(r, c, it)

    def clear(self) -> None:
        self._filling = True
        self.stack.clear()
        self.vars.setRowCount(0)
        self._filling = False
        self.show_watches({})

    # ------------------------------------------------------------------ edits
    def _var_edited(self, item: QTableWidgetItem) -> None:
        if self._filling or item.column() != 1:
            return
        name = self.vars.item(item.row(), 0).data(Qt.UserRole)
        self.variableEdited.emit(name, item.text())

    def _add_watch(self) -> None:
        e = self.watch_edit.text().strip()
        if e and e not in self.watches:
            self.watches.append(e)
            self.watch_edit.clear()
            self.watchesChanged.emit()

    def _remove_watch(self) -> None:
        r = self.watch.currentRow()
        if 0 <= r < len(self.watches):
            del self.watches[r]
            self.watchesChanged.emit()
