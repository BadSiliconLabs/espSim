"""Dialogs and the parts palette."""
from __future__ import annotations

import json
import sys
from pathlib import Path

from PySide6.QtCore import QMimeData, Qt
from PySide6.QtGui import QDrag, QFont, QGuiApplication
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout, QHBoxLayout,
                               QHeaderView, QLabel, QLineEdit, QMessageBox, QPlainTextEdit, QPushButton, QTableWidget,
                               QTableWidgetItem, QTabWidget, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from .. import catalog, paths
from ..templates import TEMPLATES
from .circuit import MIME_PART
from .common import MONO, icon, run_async


class Palette(QTreeWidget):
    """Part types by category. Drag onto the canvas, or double-click to add with auto-wiring."""

    def __init__(self, on_add, parent=None):
        super().__init__(parent)
        self.on_add = on_add
        self.setHeaderHidden(True)
        self.setDragEnabled(True)
        cats: dict[str, QTreeWidgetItem] = {}
        for t, s in catalog.PARTS.items():
            cat = cats.get(s.category)
            if cat is None:
                cat = cats[s.category] = QTreeWidgetItem([s.category])
                cat.setFlags(Qt.ItemIsEnabled)
                f = cat.font(0); f.setBold(True); cat.setFont(0, f)
                self.addTopLevelItem(cat)
            it = QTreeWidgetItem([s.label])
            it.setData(0, Qt.UserRole, t)
            it.setToolTip(0, s.desc + "\nDrag onto the canvas, or double-click.")
            it.setIcon(0, icon({"Displays": "layout-grid"}.get(s.category, "circle-dot")))
            cat.addChild(it)
        self.expandAll()
        self.itemDoubleClicked.connect(lambda it, _c: it.data(0, Qt.UserRole) and self.on_add(it.data(0, Qt.UserRole)))

    def startDrag(self, actions) -> None:
        it = self.currentItem()
        t = it.data(0, Qt.UserRole) if it else None
        if not t:
            return
        md = QMimeData()
        md.setData(MIME_PART, t.encode())
        d = QDrag(self)
        d.setMimeData(md)
        d.exec(Qt.CopyAction)


class NewProjectDialog(QDialog):
    def __init__(self, parent=None, default_dir: str | None = None):
        super().__init__(parent)
        self.setWindowTitle("New project")
        f = QFormLayout(self)
        self.name = QLineEdit("my_project")
        self.where = QLineEdit(default_dir or str(Path.home() / "espsim-projects"))
        b = QPushButton(icon("folder-open"), "")
        b.clicked.connect(self._browse)
        row = QHBoxLayout(); row.addWidget(self.where, 1); row.addWidget(b)
        self.board = QComboBox()
        for bs in catalog.BOARDS.values():
            self.board.addItem(bs.label, bs.id)
        self.template = QComboBox()
        for k, desc in TEMPLATES.items():
            self.template.addItem(f"{k} - {desc}", k)
        self.template.setCurrentIndex(1)
        f.addRow("Name", self.name)
        f.addRow("Location", row)
        f.addRow("Board", self.board)
        f.addRow("Start from", self.template)
        self.path_label = QLabel()
        self.path_label.setStyleSheet("color: #555")
        f.addRow(self.path_label)
        for w in (self.name, self.where):
            w.textChanged.connect(self._upd)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        f.addRow(bb)
        self._upd()

    def _browse(self) -> None:
        d = QFileDialog.getExistingDirectory(self, "Location", self.where.text())
        if d:
            self.where.setText(d)

    def _upd(self) -> None:
        self.path_label.setText(f"Creates {self.path()}")

    def path(self) -> str:
        return str(Path(self.where.text()).expanduser() / self.name.text().strip())


class LibrariesDialog(QDialog):
    def __init__(self, workspace, parent=None):
        super().__init__(parent)
        self.ws = workspace
        self.setWindowTitle("Arduino libraries")
        self.resize(820, 520)
        v = QVBoxLayout(self)
        tabs = QTabWidget()
        v.addWidget(tabs)
        s = QWidget(); sv = QVBoxLayout(s)
        row = QHBoxLayout()
        self.q = QLineEdit(); self.q.setPlaceholderText("Search the Arduino library index, e.g. ST7789, BME280, PubSubClient")
        self.q.returnPressed.connect(self.search)
        go = QPushButton(icon("search"), "Search"); go.clicked.connect(self.search)
        row.addWidget(self.q, 1); row.addWidget(go)
        sv.addLayout(row)
        self.res = QTableWidget(0, 3)
        self.res.setHorizontalHeaderLabels(["Name", "Version", "Description"])
        self.res.horizontalHeader().setSectionResizeMode(2, QHeaderView.Stretch)
        self.res.setSelectionBehavior(QTableWidget.SelectRows)
        self.res.verticalHeader().setVisible(False)
        sv.addWidget(self.res)
        inst = QPushButton(icon("download"), "Install selected"); inst.clicked.connect(self.install)
        sv.addWidget(inst)
        tabs.addTab(s, "Search")
        self.installed = QTableWidget(0, 2)
        self.installed.setHorizontalHeaderLabels(["Name", "Version"])
        self.installed.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        self.installed.verticalHeader().setVisible(False)
        tabs.addTab(self.installed, "Installed")
        self.status = QLabel("")
        v.addWidget(self.status)
        self.load_installed()

    def load_installed(self) -> None:
        def done(libs):
            self.installed.setRowCount(len(libs))
            for r, l in enumerate(libs):
                self.installed.setItem(r, 0, QTableWidgetItem(l["name"]))
                self.installed.setItem(r, 1, QTableWidgetItem(l["version"]))
        run_async(self.ws.lib_list, done, lambda e: self.status.setText(e))

    def search(self) -> None:
        self.status.setText("Searching...")
        def done(libs):
            self.status.setText(f"{len(libs)} results")
            self.res.setRowCount(len(libs))
            for r, l in enumerate(libs):
                for c, k in enumerate(("name", "version", "sentence")):
                    self.res.setItem(r, c, QTableWidgetItem(l.get(k) or ""))
        run_async(lambda: self.ws.lib_search(self.q.text()), done, lambda e: self.status.setText(e))

    def install(self) -> None:
        rows = {i.row() for i in self.res.selectedItems()}
        if not rows:
            return
        name = self.res.item(min(rows), 0).text()
        self.status.setText(f"Installing {name}...")
        def done(r):
            self.status.setText(("Installed " if r["ok"] else "Failed: ") + name)
            self.load_installed()
        run_async(lambda: self.ws.lib_install(name), done, lambda e: self.status.setText(e))


class AgentDialog(QDialog):
    """How to connect an LLM agent (MCP), and the file-based route."""

    def __init__(self, rpc_port: int | None, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Connect an AI agent (MCP)")
        self.resize(760, 520)
        v = QVBoxLayout(self)
        py = sys.executable
        root = str(paths.ROOT)
        cli = f"claude mcp add espsim -- {py} -m espsim.mcp_server"
        cfg = json.dumps({"mcpServers": {"espsim": {"command": py, "args": ["-m", "espsim.mcp_server"], "cwd": root,
                                                     "env": {"PYTHONPATH": root}}}}, indent=2)
        intro = QLabel("espSim ships an MCP server. While this window is open, the agent drives this app: you see "
                       "parts appear, builds run and the simulation start, and every agent action is listed in the "
                       "Activity panel (marked 'agent'). When the app is closed, the same tools run headless.")
        intro.setWordWrap(True)
        v.addWidget(intro)
        for title, text in (("Claude Code (run in a terminal, from any directory):", cli),
                            ("Other MCP clients (JSON configuration):", cfg)):
            v.addWidget(QLabel(f"<b>{title}</b>"))
            box = QPlainTextEdit(text)
            box.setReadOnly(True)
            box.setFont(QFont(MONO, 9))
            box.setMaximumHeight(60 if "\n" not in text else 200)
            v.addWidget(box)
            cp = QPushButton(icon("copy"), "Copy")
            cp.clicked.connect(lambda _=False, t=text: QGuiApplication.clipboard().setText(t))
            v.addWidget(cp, alignment=Qt.AlignLeft)
        note = QLabel("Without MCP, an agent can also edit the project's espsim.json and sketch files directly: the "
                      "app reloads them at once, restarts a running simulation for wiring changes and rebuilds for "
                      "source changes (Simulation > Live update)."
                      + (f"\n\nApp endpoint: 127.0.0.1:{rpc_port} (token in ~/.espsim/app.json)." if rpc_port else ""))
        note.setWordWrap(True)
        note.setStyleSheet("color: #444")
        v.addWidget(note)
        bb = QDialogButtonBox(QDialogButtonBox.Close)
        bb.rejected.connect(self.reject)
        v.addWidget(bb)


def ask_float(parent, title: str, label: str, value: float, lo: float, hi: float) -> float | None:
    from PySide6.QtWidgets import QInputDialog
    v, ok = QInputDialog.getDouble(parent, title, label, value, lo, hi, 3)
    return v if ok else None
