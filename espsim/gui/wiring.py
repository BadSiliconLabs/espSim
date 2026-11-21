"""Wiring editor: a button per pin with a quick "component > pin" menu, and a searchable dialog of
every port in the project (for bigger circuits).

A connection is stored as a GPIO number on the part's pin; two parts are connected when their pins
share a GPIO (a bus, or a part driving another). Connecting a pin to another part's pin therefore
gives it that pin's GPIO, or a free GPIO for both when the other pin is not wired yet.
"""
from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QAction, QColor, QFont
from PySide6.QtWidgets import (QDialog, QDialogButtonBox, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QMenu,
                               QPushButton, QSizePolicy, QTreeWidget, QTreeWidgetItem, QVBoxLayout)

from .. import catalog

# targets passed to WiringActions.connect_pin
NONE = ("none",)


def gpio_target(g: int) -> tuple:
    return ("gpio", int(g))


def port_target(pid: str, pin: str) -> tuple:
    return ("port", pid, pin)


@dataclass
class Port:
    pid: str
    type: str
    label: str          # catalog label of the part type
    pin: str
    role: str
    desc: str
    gpio: int | None


def part_title(part: dict) -> str:
    """How a part is named in menus: its unique id, then what it is."""
    spec = catalog.PARTS.get(part.get("type"))
    return f"{part['id']}  ({spec.label if spec else part.get('type', '?')})"


def ports(project) -> list[Port]:
    out = []
    for p in project.parts:
        spec = catalog.PARTS.get(p.get("type"))
        if not spec or (p.get("type") == "keypad" and p.get("ctrl")):
            continue
        pins = p.get("pins", {})
        for ps in spec.pins:
            out.append(Port(p["id"], p["type"], spec.label, ps.name, ps.role, ps.desc, pins.get(ps.name)))
    return out


def net(project, gpio: int | None, exclude: tuple[str, str] | None = None) -> list[str]:
    """'part.pin' of everything on a GPIO."""
    if gpio is None:
        return []
    return [f"{p['id']}.{n}" for p in project.parts for n, g in p.get("pins", {}).items()
            if g == gpio and (p["id"], n) != exclude]


def links(project, part: dict) -> list[tuple[str, str]]:
    """Connections that are not GPIOs: (what, other part id), both directions."""
    out = []
    if part.get("type") == "keypad" and part.get("ctrl"):
        out.append(("scanned by", part["ctrl"]))
    if part.get("display"):
        out.append(("touch layer of", part["display"]))
    if part.get("cell"):
        out.append(("charges" if part.get("type") == "tp4056" else "measures", part["cell"]))
    for q in project.parts:
        if q is part:
            continue
        if q.get("ctrl") == part["id"]:
            out.append(("scans", q["id"]))
        if q.get("display") == part["id"]:
            out.append(("touch", q["id"]))
        if q.get("cell") == part["id"]:
            out.append(("charged by" if q.get("type") == "tp4056" else "measured by", q["id"]))
    return out


def gpio_note(project, g: int, exclude=None) -> str:
    b = project.board
    notes = []
    if g in b.reserved:
        notes.append(b.reserved[g])
    users = net(project, g, exclude)
    if users:
        notes.append(", ".join(users))
    return "; ".join(notes)


class PinButton(QPushButton):
    """Shows where a pin goes; the menu connects it to a board GPIO or to another part's pin."""
    connectRequested = Signal(str, str, object)     # part id, pin, target tuple
    highlight = Signal(object)                      # part id or None
    advancedRequested = Signal(str, str)

    def __init__(self, project, part: dict, pin: catalog.PinSpec, parent=None):
        super().__init__(parent)
        self.project, self.part, self.pin = project, part, pin
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setStyleSheet("QPushButton { text-align: left; padding: 3px 6px; }")
        g = part.get("pins", {}).get(pin.name)
        others = net(project, g, (part["id"], pin.name))
        if g is None:
            self.setText("not connected")
            if pin.required:
                self.setStyleSheet(self.styleSheet() + "QPushButton { color: #b03030; }")
        else:
            self.setText(f"GPIO{g}" + (f"  -  {', '.join(others)}" if others else ""))
        tip = [f"{part['id']}.{pin.name}: {pin.desc or pin.role}"]
        if g is not None:
            tip.append(f"GPIO{g}" + (": " + gpio_note(project, g, (part["id"], pin.name)) if gpio_note(project, g, (part["id"], pin.name)) else ""))
        self.setToolTip("\n".join(tip))
        self.menu_ = QMenu(self)
        self.menu_.aboutToShow.connect(self._fill)
        self.menu_.aboutToHide.connect(lambda: self.highlight.emit(None))
        self.setMenu(self.menu_)

    def _fill(self) -> None:
        m = self.menu_
        m.clear()
        pid, name = self.part["id"], self.pin.name
        cur = self.part.get("pins", {}).get(name)
        b = self.project.board
        # board GPIOs
        board = m.addMenu(f"Board GPIO  ({b.label})")
        pool = b.adc if self.pin.role == "analog" else b.gpios
        for g in pool:
            note = gpio_note(self.project, g, (pid, name))
            a = board.addAction(f"GPIO{g}" + (f"   {note}" if note else ""))
            a.setCheckable(True)
            a.setChecked(g == cur)
            a.triggered.connect(lambda _=False, g=g: self.connectRequested.emit(pid, name, gpio_target(g)))
        # other parts, by unique id; the pin with the same name first
        m.addSeparator()
        head = m.addAction("Components")
        head.setEnabled(False)
        for q in self.project.parts:
            spec = catalog.PARTS.get(q.get("type"))
            if q["id"] == pid or not spec or (q.get("type") == "keypad" and q.get("ctrl")) or not spec.pins:
                continue
            sub = m.addMenu(part_title(q))
            sub.menuAction().setData(q["id"])
            sub.aboutToShow.connect(lambda qid=q["id"]: self.highlight.emit(qid))
            pins = sorted(spec.pins, key=lambda ps: (ps.name != name, ps.role != self.pin.role))
            for ps in pins:
                g = q.get("pins", {}).get(ps.name)
                a = sub.addAction(f"{ps.name}   " + (f"GPIO{g}" if g is not None else "(not connected)"))
                if g is not None and g == cur:
                    a.setCheckable(True)
                    a.setChecked(True)
                if ps.name == name or ps.role == self.pin.role:
                    f = a.font(); f.setBold(ps.name == name); a.setFont(f)
                a.setToolTip(ps.desc)
                a.triggered.connect(lambda _=False, q=q["id"], n=ps.name: self.connectRequested.emit(pid, name, port_target(q, n)))
        m.hovered.connect(lambda a: self.highlight.emit(a.data() if isinstance(a.data(), str) else None))
        m.addSeparator()
        dis = m.addAction("Disconnect")
        dis.setEnabled(cur is not None)
        dis.triggered.connect(lambda: self.connectRequested.emit(pid, name, NONE))
        adv = m.addAction("Advanced...")
        adv.triggered.connect(lambda: self.advancedRequested.emit(pid, name))


class WiringDialog(QDialog):
    """Every port in the project, filtered by a search: pick where a pin goes."""
    highlight = Signal(object)

    COLS = ("Component", "Type", "Pin", "GPIO", "Connected with")

    def __init__(self, project, pid: str, pin: str, parent=None):
        super().__init__(parent)
        self.project, self.pid, self.pin = project, pid, pin
        self.target = None
        self.setWindowTitle(f"Connect {pid}.{pin}")
        self.resize(760, 520)
        lay = QVBoxLayout(self)
        part = project.part(pid)
        spec = catalog.PARTS.get(part.get("type"))
        ps = next((p for p in spec.pins if p.name == pin), None) if spec else None
        cur = part.get("pins", {}).get(pin)
        info = QLabel(f"<b>{pid}.{pin}</b> ({ps.desc or ps.role if ps else ''}) is "
                      + (f"on <b>GPIO{cur}</b>." if cur is not None else "<b>not connected</b>.")
                      + " Choose a board GPIO or another part's pin; connecting to a pin that has no GPIO yet gives both a free one.")
        info.setWordWrap(True)
        lay.addWidget(info)
        row = QHBoxLayout()
        row.addWidget(QLabel("Search:"))
        self.search = QLineEdit()
        self.search.setPlaceholderText("words in any column, e.g. 'sclk', 'tft', 'gpio12', 'free', 'i2c'")
        self.search.textChanged.connect(self._filter)
        row.addWidget(self.search, 1)
        lay.addLayout(row)
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(self.COLS)
        self.tree.setRootIsDecorated(False)
        self.tree.setAlternatingRowColors(True)
        self.tree.setSortingEnabled(True)
        self.tree.header().setSectionResizeMode(QHeaderView.ResizeToContents)
        self.tree.header().setStretchLastSection(True)
        self.tree.itemDoubleClicked.connect(lambda *_: self._accept())
        self.tree.currentItemChanged.connect(self._current)
        lay.addWidget(self.tree, 1)
        self._rows(cur, ps)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        self.disc = bb.addButton("Disconnect", QDialogButtonBox.ResetRole)
        self.disc.setEnabled(cur is not None)
        self.disc.clicked.connect(lambda: (setattr(self, "target", NONE), self.accept()))
        bb.accepted.connect(self._accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)
        self.search.setFocus()
        self.finished.connect(lambda *_: self.highlight.emit(None))

    def _rows(self, cur, ps) -> None:
        b = self.project.board
        bold = QFont(); bold.setBold(True)
        exclude = (self.pid, self.pin)
        pool = b.adc if ps is not None and ps.role == "analog" else b.gpios
        for g in pool:
            note = gpio_note(self.project, g, exclude)
            it = QTreeWidgetItem(["board", b.label, f"GPIO{g}", str(g), note or "free"])
            it.setData(0, Qt.UserRole, gpio_target(g))
            it.setData(3, Qt.DisplayRole, g)
            if g == cur:
                for c in range(5): it.setFont(c, bold)
            elif g in b.reserved:
                it.setForeground(4, QColor("#9a6a00"))
            self.tree.addTopLevelItem(it)
        for p in ports(self.project):
            if (p.pid, p.pin) == exclude:
                continue
            with_ = net(self.project, p.gpio, (p.pid, p.pin))
            it = QTreeWidgetItem([p.pid, p.label, p.pin, "" if p.gpio is None else str(p.gpio),
                                  ", ".join(with_) if with_ else ("" if p.gpio is not None else "not connected")])
            it.setToolTip(2, p.desc or p.role)
            it.setData(0, Qt.UserRole, port_target(p.pid, p.pin))
            if p.gpio is not None:
                it.setData(3, Qt.DisplayRole, p.gpio)
            if p.gpio is not None and p.gpio == cur:
                for c in range(5): it.setFont(c, bold)
            self.tree.addTopLevelItem(it)
        self.tree.sortItems(0, Qt.AscendingOrder)

    def _filter(self, text: str) -> None:
        words = text.lower().split()
        first = None
        for i in range(self.tree.topLevelItemCount()):
            it = self.tree.topLevelItem(i)
            hay = " ".join(it.text(c) for c in range(5)).lower() + (f" gpio{it.text(3)}" if it.text(3) else "")
            show = all(w in hay for w in words)
            it.setHidden(not show)
            if show and first is None:
                first = it
        if first is not None and (self.tree.currentItem() is None or self.tree.currentItem().isHidden()):
            self.tree.setCurrentItem(first)

    def _current(self, it, _prev) -> None:
        t = it.data(0, Qt.UserRole) if it else None
        self.highlight.emit(t[1] if t and t[0] == "port" else None)

    def _accept(self) -> None:
        it = self.tree.currentItem()
        if it is None or it.isHidden():
            return
        self.target = it.data(0, Qt.UserRole)
        self.accept()


class ControllerButton(QPushButton):
    """For a keypad: which keypad controller scans it (or none: wired to GPIOs)."""
    changed = Signal(str, object)       # keypad id, controller id or "" for GPIO wiring
    highlight = Signal(object)

    def __init__(self, project, part: dict, parent=None):
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setStyleSheet("QPushButton { text-align: left; padding: 3px 6px; }")
        ctrl = part.get("ctrl") or ""
        self.setText(f"{ctrl}  (rows from {part.get('row0', 0)}, columns from {part.get('col0', 0)})" if ctrl else "GPIO pins (no controller)")
        m = QMenu(self)
        for q in project.parts:
            if q.get("type") == "tca8418":
                a = m.addAction(part_title(q))
                a.setData(q["id"])
                a.setCheckable(True); a.setChecked(q["id"] == ctrl)
                a.triggered.connect(lambda _=False, c=q["id"]: self.changed.emit(part["id"], c))
        if not m.actions():
            na = m.addAction("(no tca8418 keypad controller in the project)"); na.setEnabled(False)
        m.addSeparator()
        g = m.addAction("GPIO pins (no controller)")
        g.setCheckable(True); g.setChecked(not ctrl)
        g.triggered.connect(lambda: self.changed.emit(part["id"], ""))
        m.hovered.connect(lambda a: self.highlight.emit(a.data() if isinstance(a.data(), str) else None))
        m.aboutToHide.connect(lambda: self.highlight.emit(None))
        self.setMenu(m)


class CellButton(QPushButton):
    """For a charger or fuel gauge: the LiPo cell it connects to."""
    changed = Signal(str, object)       # part id, cell id
    highlight = Signal(object)

    def __init__(self, project, part: dict, parent=None):
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        cell = part.get("cell") or ""
        self.setText(cell or "not connected")
        self.setStyleSheet("QPushButton { text-align: left; padding: 3px 6px; }" + ("" if cell else "QPushButton { color: #b03030; }"))
        m = QMenu(self)
        for q in project.parts:
            if q.get("type") in ("lipo", "battery"):
                a = m.addAction(part_title(q))
                a.setData(q["id"])
                a.setCheckable(True); a.setChecked(q["id"] == cell)
                a.triggered.connect(lambda _=False, c=q["id"]: self.changed.emit(part["id"], c))
        if not m.actions():
            na = m.addAction("(no lipo cell in the project: add one from Power)"); na.setEnabled(False)
        m.hovered.connect(lambda a: self.highlight.emit(a.data() if isinstance(a.data(), str) else None))
        m.aboutToHide.connect(lambda: self.highlight.emit(None))
        self.setMenu(m)
