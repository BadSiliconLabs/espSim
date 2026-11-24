"""The system editor: make or change a system (several boards, each an espSim project, and the links between them)
without writing system.json by hand. Boards: a new one from a template, or an existing project (copied in);
links: UART (TX to RX), ESP-NOW (one radio channel), Wi-Fi (one network, an address each)."""
from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog,
                               QFormLayout, QGroupBox, QHBoxLayout, QHeaderView, QInputDialog, QLabel, QLineEdit,
                               QListWidget, QListWidgetItem, QMessageBox, QPushButton, QTableWidget,
                               QTableWidgetItem, QVBoxLayout)

from .. import catalog
from ..system import FILE_NAME, UARTS, System, SystemError_
from ..templates import TEMPLATES

NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,31}$")


def describe_link(link: dict) -> tuple[str, str]:
    """(kind, what) for the links list."""
    if "uart" in link:
        a, b = link["uart"]
        return "UART", f"{a}  TX/RX  {b}"
    if "espnow" in link:
        return "ESP-NOW", ", ".join(link["espnow"])
    if "wifi" in link:
        pw = " (password)" if link.get("psk") else " (open)"
        return "Wi-Fi", f"{', '.join(link['wifi'])}  on \"{link.get('ssid') or 'espsim'}\"{pw}"
    return "?", json.dumps(link)


def links_of(board: str, links: list[dict]) -> list[str]:
    """One line per link this board is on, for its Properties."""
    out = []
    for link in links:
        kind, what = describe_link(link)
        ends = (link.get("uart") and [e.split(":")[0] for e in link["uart"]]) or link.get("espnow") or link.get("wifi") or []
        if board in ends:
            out.append(f"{kind}: {what}")
    return out


class _BoardsPicker(QDialog):
    """Pick boards (two or more) for a group link, and for Wi-Fi its network name and password."""

    def __init__(self, title: str, names: list[str], wifi: bool, parent=None, link: dict | None = None):
        super().__init__(parent)
        self.setWindowTitle(title)
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel("The boards on it (two or more):"))
        self.list = QListWidget()
        chosen = set((link or {}).get("wifi" if wifi else "espnow", names))
        for n in names:
            it = QListWidgetItem(n)
            it.setFlags(it.flags() | Qt.ItemIsUserCheckable)
            it.setCheckState(Qt.Checked if n in chosen else Qt.Unchecked)
            self.list.addItem(it)
        lay.addWidget(self.list)
        self.ssid = self.psk = None
        if wifi:
            f = QFormLayout()
            self.ssid = QLineEdit((link or {}).get("ssid") or "espsim")
            self.psk = QLineEdit((link or {}).get("psk") or "")
            self.psk.setPlaceholderText("open network")
            f.addRow("Network name (SSID)", self.ssid)
            f.addRow("Password", self.psk)
            note = QLabel("Each board joins this network (unless its own project names an access point), gets its "
                          "own address, 10.0.2.15, .16, ... in this list's order, and reaches the others by address. "
                          "The sketches call WiFi.begin() with this name.")
            note.setWordWrap(True)
            note.setStyleSheet("color: #666")
            f.addRow(note)
            lay.addLayout(f)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(self._ok)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    def boards(self) -> list[str]:
        return [self.list.item(i).text() for i in range(self.list.count()) if self.list.item(i).checkState() == Qt.Checked]

    def _ok(self) -> None:
        if len(self.boards()) < 2:
            QMessageBox.information(self, self.windowTitle(), "Pick two boards or more.")
            return
        if self.psk is not None and self.psk.text() and len(self.psk.text()) < 8:
            QMessageBox.information(self, self.windowTitle(), "A Wi-Fi password has 8 characters or more (or none).")
            return
        self.accept()


class _UartPicker(QDialog):
    def __init__(self, names: list[str], parent=None, link: dict | None = None):
        super().__init__(parent)
        self.setWindowTitle("UART link")
        f = QFormLayout(self)
        ends = [e.split(":") for e in (link or {}).get("uart", [])] or [[names[0], "uart1"], [names[min(1, len(names) - 1)], "uart1"]]
        self.combos = []
        for label, (b, port) in zip(("From", "To"), ends):
            row = QHBoxLayout()
            cb, pc = QComboBox(), QComboBox()
            cb.addItems(names)
            cb.setCurrentText(b)
            pc.addItems(UARTS)
            pc.setCurrentText(port)
            row.addWidget(cb, 1)
            row.addWidget(pc)
            f.addRow(label, row)
            self.combos.append((cb, pc))
        note = QLabel("TX of one to RX of the other, both ways, with a common ground. Use the same baud rate on both "
                      "(uart0 is the serial console; uart1 and uart2 are free for this).")
        note.setWordWrap(True)
        note.setStyleSheet("color: #666")
        f.addRow(note)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(self._ok)
        bb.rejected.connect(self.reject)
        f.addRow(bb)

    def ends(self) -> list[str]:
        return [f"{cb.currentText()}:{pc.currentText()}" for cb, pc in self.combos]

    def _ok(self) -> None:
        a, b = self.ends()
        if a.split(":")[0] == b.split(":")[0]:
            QMessageBox.information(self, "UART link", "A UART link joins two different boards.")
            return
        self.accept()


class SystemEditor(QDialog):
    """Edit the system in `root` (created if new). After exec(), `saved` is True when system.json was written."""

    def __init__(self, root: str | Path, parent=None, new: bool = False):
        super().__init__(parent)
        self.root = Path(root).expanduser().resolve()
        self.saved = False
        self.setWindowTitle(f"{'New system' if new else 'Edit system'}: {self.root.name}")
        self.resize(820, 620)
        try:
            data = json.loads((self.root / FILE_NAME).read_text())
        except (OSError, ValueError):
            data = {"espsim_system": 1, "description": "", "boards": {}, "links": []}
        self.data = data
        self.boards: list[list[str]] = [[n, f] for n, f in (data.get("boards") or {}).items()]
        self.links: list[dict] = list(data.get("links") or [])

        lay = QVBoxLayout(self)
        top = QFormLayout()
        self.desc = QLineEdit(data.get("description", ""))
        self.desc.setPlaceholderText("what the boards do together (shown on the start page)")
        top.addRow("Folder", QLabel(str(self.root)))
        top.addRow("Description", self.desc)
        lay.addLayout(top)

        gb = QGroupBox("Boards (each one an espSim project with its own sketch)")
        v = QVBoxLayout(gb)
        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels(["Name", "Project folder", "Board"])
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.itemChanged.connect(self._renamed)
        v.addWidget(self.table)
        row = QHBoxLayout()
        for text, fn, tip in (("New board...", self._new_board, "A new project from a template, inside the system's folder"),
                              ("Add existing project...", self._add_existing, "Copied into the system's folder"),
                              ("Remove", self._remove_board, "Take the board out of the system (its folder stays)")):
            b = QPushButton(text)
            b.setToolTip(tip)
            b.clicked.connect(fn)
            row.addWidget(b)
        row.addStretch(1)
        v.addLayout(row)
        lay.addWidget(gb, 1)

        gl = QGroupBox("Links between the boards")
        v = QVBoxLayout(gl)
        self.link_list = QListWidget()
        self.link_list.itemDoubleClicked.connect(lambda _it: self._edit_link())
        v.addWidget(self.link_list)
        row = QHBoxLayout()
        for text, fn, tip in (("Add UART link...", self._add_uart, "Two boards wired TX to RX"),
                              ("Add ESP-NOW group...", self._add_espnow, "Boards on one radio channel, no access point"),
                              ("Add Wi-Fi network...", self._add_wifi, "Boards on one network, an address each: TCP, UDP, HTTP, MQTT"),
                              ("Edit...", self._edit_link, None), ("Remove", self._remove_link, None)):
            b = QPushButton(text)
            if tip:
                b.setToolTip(tip)
            b.clicked.connect(fn)
            row.addWidget(b)
        row.addStretch(1)
        v.addLayout(row)
        lay.addWidget(gl, 1)

        bb = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        bb.accepted.connect(self._save)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)
        self._fill()

    # ------------------------------------------------------------------ views
    def _board_label(self, folder: str) -> str:
        try:
            d = json.loads((self.root / folder / "espsim.json").read_text())
            return catalog.board_spec(d.get("board", "")).label
        except (OSError, ValueError):
            return "(no espsim.json)"

    def _fill(self) -> None:
        self.table.blockSignals(True)
        self.table.setRowCount(len(self.boards))
        for r, (name, folder) in enumerate(self.boards):
            self.table.setItem(r, 0, QTableWidgetItem(name))
            for c, text in ((1, folder), (2, self._board_label(folder))):
                it = QTableWidgetItem(text)
                it.setFlags(it.flags() & ~Qt.ItemIsEditable)
                self.table.setItem(r, c, it)
        self.table.resizeColumnToContents(0)
        self.table.resizeColumnToContents(2)
        self.table.blockSignals(False)
        self.link_list.clear()
        for link in self.links:
            kind, what = describe_link(link)
            self.link_list.addItem(f"{kind:8}  {what}")

    def names(self) -> list[str]:
        return [n for n, _f in self.boards]

    # ------------------------------------------------------------------ boards
    def _ask_name(self, suggested: str) -> str | None:
        while True:
            name, ok = QInputDialog.getText(self, "Board name", "The board's name in the system (letters, digits, - and _):",
                                            text=suggested)
            if not ok:
                return None
            name = name.strip()
            if not NAME_RE.match(name):
                QMessageBox.information(self, "Board name", "Start with a letter; letters, digits, - and _ only.")
            elif name in self.names():
                QMessageBox.information(self, "Board name", f"There is a board called {name} already.")
            else:
                return name

    def _free_folder(self, name: str) -> str:
        folder, k = name, 2
        while (self.root / folder).exists():
            folder, k = f"{name}{k}", k + 1
        return folder

    def _new_board(self) -> None:
        name = self._ask_name(f"board{len(self.boards) + 1}")
        if not name:
            return
        dlg = QDialog(self)
        dlg.setWindowTitle(f"New board: {name}")
        f = QFormLayout(dlg)
        board, tmpl = QComboBox(), QComboBox()
        for b in catalog.BOARDS.values():
            board.addItem(b.label, b.id)
        for k, d in TEMPLATES.items():
            tmpl.addItem(f"{k}: {d}", k)
        tmpl.setCurrentIndex(max(0, tmpl.findData("blink")))
        f.addRow("Board", board)
        f.addRow("Start from", tmpl)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(dlg.accept)
        bb.rejected.connect(dlg.reject)
        f.addRow(bb)
        if not dlg.exec():
            return
        from ..project import Project
        folder = self._free_folder(name)
        try:
            Project.create(self.root / folder, name, board.currentData(), tmpl.currentData())
        except (OSError, ValueError) as e:
            QMessageBox.warning(self, "New board", str(e))
            return
        self.boards.append([name, folder])
        self._fill()

    def _add_existing(self) -> None:
        src = QFileDialog.getExistingDirectory(self, "An espSim project folder (with espsim.json)", str(self.root.parent))
        if not src:
            return
        src_p = Path(src).resolve()
        if not (src_p / "espsim.json").exists():
            QMessageBox.warning(self, "Add a project", f"{src_p} has no espsim.json: not an espSim project.")
            return
        name = self._ask_name(re.sub(r"[^A-Za-z0-9_-]", "_", src_p.name) if src_p.name[:1].isalpha() else f"b_{src_p.name}")
        if not name:
            return
        if src_p.parent == self.root:                    # already inside: use it where it is
            folder = src_p.name
        else:
            folder = self._free_folder(name)
            try:
                shutil.copytree(src_p, self.root / folder, ignore=shutil.ignore_patterns("build", ".espsim", "captures"))
            except OSError as e:
                QMessageBox.warning(self, "Add a project", str(e))
                return
        self.boards.append([name, folder])
        self._fill()

    def _remove_board(self) -> None:
        r = self.table.currentRow()
        if r < 0:
            return
        name = self.boards[r][0]
        used = [describe_link(l)[0] for l in self.links if name in links_of_names(l)]
        msg = f"Take {name} out of the system? Its folder stays." + (f"\nIts {len(used)} link(s) go too." if used else "")
        if QMessageBox.question(self, "Remove board", msg) != QMessageBox.Yes:
            return
        del self.boards[r]
        self.links = [l for l in (_without(l, name) for l in self.links) if l]
        self._fill()

    def _renamed(self, item: QTableWidgetItem) -> None:
        if item.column() != 0:
            return
        r = item.row()
        old, new = self.boards[r][0], item.text().strip()
        if new == old:
            return
        if not NAME_RE.match(new) or new in self.names():
            QMessageBox.information(self, "Board name", "Start with a letter; letters, digits, - and _ only; not a name in use.")
            self._fill()
            return
        self.boards[r][0] = new
        self.links = [_renamed_in(l, old, new) for l in self.links]
        self._fill()

    # ------------------------------------------------------------------ links
    def _need_two(self) -> bool:
        if len(self.boards) < 2:
            QMessageBox.information(self, "Links", "Add two boards or more first.")
            return False
        return True

    def _add_uart(self) -> None:
        if self._need_two():
            d = _UartPicker(self.names(), self)
            if d.exec():
                self.links.append({"uart": d.ends()})
                self._fill()

    def _add_espnow(self) -> None:
        if self._need_two():
            d = _BoardsPicker("ESP-NOW group", self.names(), False, self)
            if d.exec():
                self.links.append({"espnow": d.boards()})
                self._fill()

    def _add_wifi(self) -> None:
        if self._need_two():
            d = _BoardsPicker("Wi-Fi network", self.names(), True, self)
            if d.exec():
                self.links.append({"wifi": d.boards(), "ssid": d.ssid.text().strip() or "espsim", "psk": d.psk.text()})
                self._fill()

    def _edit_link(self) -> None:
        r = self.link_list.currentRow()
        if r < 0:
            return
        link = self.links[r]
        if "uart" in link:
            d = _UartPicker(self.names(), self, link)
            if d.exec():
                self.links[r] = {"uart": d.ends()}
        else:
            wifi = "wifi" in link
            d = _BoardsPicker("Wi-Fi network" if wifi else "ESP-NOW group", self.names(), wifi, self, link)
            if d.exec():
                self.links[r] = ({"wifi": d.boards(), "ssid": d.ssid.text().strip() or "espsim", "psk": d.psk.text()}
                                 if wifi else {"espnow": d.boards()})
        self._fill()

    def _remove_link(self) -> None:
        r = self.link_list.currentRow()
        if r >= 0:
            del self.links[r]
            self._fill()

    # ------------------------------------------------------------------ save
    def to_json(self) -> dict:
        out = {k: v for k, v in self.data.items() if k not in ("boards", "links", "description")}
        out["espsim_system"] = 1
        out["description"] = self.desc.text().strip()
        out["boards"] = {n: f for n, f in self.boards}
        out["links"] = self.links
        return out

    def _save(self) -> None:
        if not self.boards:
            QMessageBox.information(self, "Save", "Add a board first.")
            return
        path = self.root / FILE_NAME
        old = path.read_text() if path.exists() else None
        self.root.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(self.to_json(), indent=2) + "\n")
        try:
            System(self.root)                             # the same check opening it does
        except SystemError_ as e:
            if old is None:
                path.unlink()
            else:
                path.write_text(old)
            QMessageBox.warning(self, "Save", f"Not saved: {e}")
            return
        self.saved = True
        self.accept()


def links_of_names(link: dict) -> list[str]:
    if "uart" in link:
        return [e.split(":")[0] for e in link["uart"]]
    return list(link.get("espnow") or link.get("wifi") or [])


def _without(link: dict, name: str) -> dict | None:
    """The link with a board taken out, or None when it is no link any more."""
    if "uart" in link:
        return None if name in links_of_names(link) else link
    key = "espnow" if "espnow" in link else "wifi"
    rest = [b for b in link[key] if b != name]
    return {**link, key: rest} if len(rest) >= 2 else None


def _renamed_in(link: dict, old: str, new: str) -> dict:
    if "uart" in link:
        return {**link, "uart": [f"{new}:{e.split(':')[1]}" if e.split(":")[0] == old else e for e in link["uart"]]}
    key = "espnow" if "espnow" in link else "wifi"
    return {**link, key: [new if b == old else b for b in link[key]]}
