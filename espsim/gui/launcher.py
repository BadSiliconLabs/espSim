"""The start page: what to open when espSim starts without a project. Recent projects, a new one, an existing folder,
the examples, several boards (a system), a shared zip or a Wokwi project, and the installation check."""
from __future__ import annotations

import json
import re
import time
from pathlib import Path

from PySide6.QtCore import QSettings, QSize, Qt
from PySide6.QtWidgets import (QCheckBox, QDialog, QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QPushButton,
                               QTabWidget, QVBoxLayout, QWidget)

from .. import catalog, paths
from .common import icon


def _describe_project(root: Path) -> tuple[str, str]:
    """(title, one line) for a project folder: its name and board, and the first comment of its sketch."""
    try:
        data = json.loads((root / "espsim.json").read_text())
    except (OSError, ValueError):
        return root.name, ""
    try:
        board = catalog.board_spec(data.get("board", "")).label
    except ValueError:
        board = data.get("board", "")
    sketch = root / data.get("sketch", "sketch")
    line = data.get("description", "")
    for f in [] if line else sorted(sketch.glob("*.ino")) + sorted(sketch.glob("main/*.c")):
        for raw in f.read_text(errors="replace").splitlines()[:5]:
            m = re.match(r"\s*//\s*(.+)", raw)
            if m:
                line = m.group(1).strip()
                break
        if line:
            break
    return f"{data.get('name') or root.name}  ({board})", line


def _describe_system(root: Path) -> tuple[str, str]:
    try:
        data = json.loads((root / "system.json").read_text())
    except (OSError, ValueError):
        return root.name, ""
    boards = ", ".join(data.get("boards", {}))
    return f"{root.name}  (system: {boards})", data.get("description", "")


def examples() -> list[tuple[str, str, Path, str]]:
    """(title, description, folder, kind "project" or "system") for each example shipped with espSim."""
    out = []
    for d in sorted((paths.ROOT / "examples").iterdir()):
        if (d / "system.json").exists():
            out.append((*_describe_system(d), d, "system"))
        elif (d / "espsim.json").exists():
            out.append((*_describe_project(d), d, "project"))
    return out


class StartPage(QDialog):
    """Returns with `choice` set: ("open", path), ("system", path), ("example", path, "project"|"system"), ("new",),
    ("new_system",), ("open_dialog",), ("system_dialog",),
    ("zip",), ("wokwi",), ("doctor",) or None (continue without a project)."""

    def __init__(self, recent: list[str], parent=None):
        super().__init__(parent)
        self.setWindowTitle("espSim")
        self.resize(860, 520)
        self.choice = None
        self.settings = QSettings("espsim", "espsim")
        lay = QHBoxLayout(self)

        side = QVBoxLayout()
        title = QLabel("<h2>espSim</h2><p>ESP32 projects, simulated.</p>")
        side.addWidget(title)
        for text, ic, choice, tip in (
                ("New project...", "file-plus", ("new",), "A new sketch from a template, on the board you pick"),
                ("Open project...", "folder-open", ("open_dialog",), "A folder with espsim.json"),
                ("New system...", "file-plus", ("new_system",), "Several boards, each with its own sketch, linked by UART, ESP-NOW or Wi-Fi"),
                ("Open system...", "folder-open", ("system_dialog",), "Several boards wired together: a folder with system.json"),
                ("Open a shared zip...", "download", ("zip",), "A project someone shared (File > Share as zip)"),
                ("Import a Wokwi project...", "download", ("wokwi",), "A diagram.json from Wokwi"),
                ("Check installation", "check", ("doctor",), "Python, the engine, toolchains, ports")):
            b = QPushButton(icon(ic), text)
            b.setIconSize(QSize(20, 20))
            b.setMinimumHeight(34)
            b.setStyleSheet("text-align: left; padding-left: 10px;")
            b.setToolTip(tip)
            b.clicked.connect(lambda _=False, c=choice: self._done(c))
            side.addWidget(b)
        side.addStretch(1)
        self.show_at_start = QCheckBox("Show at startup")
        self.show_at_start.setToolTip("Off: espSim reopens the last project (File > Start page shows this again)")
        self.show_at_start.setChecked(self.settings.value("start_page", True, type=bool))
        self.show_at_start.toggled.connect(lambda on: self.settings.setValue("start_page", on))
        side.addWidget(self.show_at_start)
        skip = QPushButton("Continue without a project")
        skip.clicked.connect(lambda: self._done(None))
        side.addWidget(skip)
        left = QWidget()
        left.setLayout(side)
        left.setFixedWidth(260)
        lay.addWidget(left)

        tabs = QTabWidget()
        self.recent = QListWidget()
        for r in recent:
            p = Path(r)
            system = (p / "system.json").exists()
            title, line = _describe_system(p) if system else _describe_project(p)
            try:
                when = time.strftime("%Y-%m-%d %H:%M", time.localtime((p / ("system.json" if system else "espsim.json")).stat().st_mtime))
            except OSError:
                when = ""
            self._add(self.recent, title, f"{line}\n{p}   changed {when}" if line else f"{p}   changed {when}",
                      ("system" if system else "open", r))
        self.recent.setContextMenuPolicy(Qt.CustomContextMenu)
        self.recent.customContextMenuRequested.connect(self._recent_menu)
        if not recent:
            empty = QListWidgetItem("No recent projects yet: start with an example, or a new project.")
            empty.setFlags(Qt.NoItemFlags)
            self.recent.addItem(empty)
        self.examples = QListWidget()
        for title, line, folder, kind in examples():
            self._add(self.examples, title, line or str(folder), ("example", str(folder), kind))
        for lst in (self.recent, self.examples):
            lst.setWordWrap(True)
            lst.setSpacing(2)
            lst.itemActivated.connect(lambda it: it.data(Qt.UserRole) and self._done(it.data(Qt.UserRole)))
        tabs.addTab(self.recent, icon("clock"), "Recent")
        tabs.addTab(self.examples, icon("folder-open"), "Examples")
        if not recent:
            tabs.setCurrentWidget(self.examples)
        right = QVBoxLayout()
        right.addWidget(tabs, 1)
        hint = QLabel("Double-click to open. An example opens as your own copy (in espsim-projects), so the original "
                      "stays as it came. Right-click a recent one to remove it from the list.")
        hint.setWordWrap(True)
        right.addWidget(hint)
        lay.addLayout(right, 1)

    def _recent_menu(self, pos) -> None:
        it = self.recent.itemAt(pos)
        choice = it.data(Qt.UserRole) if it else None
        if not choice:
            return
        from PySide6.QtWidgets import QMenu
        from ..service import Workspace
        m = QMenu(self)
        m.addAction("Open").triggered.connect(lambda: self._done(choice))
        def forget():
            Workspace.forget(choice[1])
            self.recent.takeItem(self.recent.row(it))
        m.addAction("Remove from the list").triggered.connect(forget)
        m.exec(self.recent.mapToGlobal(pos))

    @staticmethod
    def _add(lst: QListWidget, title: str, sub: str, choice) -> None:
        it = QListWidgetItem(f"{title}\n    {sub.replace(chr(10), chr(10) + '    ')}")
        it.setData(Qt.UserRole, choice)
        it.setToolTip(sub)
        lst.addItem(it)

    def _done(self, choice) -> None:
        self.choice = choice
        self.accept()
