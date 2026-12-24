"""Simulation > Settings...: everything in a project's `sim` block that has no place in Properties: the access points
(one or several), the networks a scan sees around, Bluetooth LE and the devices a scan hears, the console, and the
flash and PSRAM sizes. Saved with set_sim_config, as an agent would."""
from __future__ import annotations

from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout, QGroupBox, QHBoxLayout,
                               QHeaderView, QLabel, QMessageBox, QPushButton, QTableWidget,
                               QTableWidgetItem, QVBoxLayout)

CONSOLES = [("auto", "Automatic: the port the firmware's Serial uses (USB or UART0)"), ("uart0", "UART0"),
            ("usb", "USB (CDC / Serial-JTAG)"), ("both", "USB and UART0"), ("all", "USB and every UART"),
            ("none", "None")]


class _Table(QGroupBox):
    """A small editable table with Add and Remove."""

    def __init__(self, title: str, columns: list[str], rows: list[list], note: str = ""):
        super().__init__(title)
        v = QVBoxLayout(self)
        if note:
            n = QLabel(note)
            n.setWordWrap(True)
            n.setStyleSheet("color: #666")
            v.addWidget(n)
        self.t = QTableWidget(0, len(columns))
        self.t.setHorizontalHeaderLabels(columns)
        self.t.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        self.t.verticalHeader().setVisible(False)
        self.t.setMinimumHeight(110)
        v.addWidget(self.t)
        for r in rows:
            self.add(r)
        row = QHBoxLayout()
        add, rm = QPushButton("Add"), QPushButton("Remove")
        add.clicked.connect(lambda: self.add(None))
        rm.clicked.connect(lambda: self.t.currentRow() >= 0 and self.t.removeRow(self.t.currentRow()))
        row.addWidget(add)
        row.addWidget(rm)
        row.addStretch(1)
        v.addLayout(row)
        self.defaults = []

    def add(self, values) -> None:
        r = self.t.rowCount()
        self.t.insertRow(r)
        values = values or self.defaults
        for c in range(self.t.columnCount()):
            self.t.setItem(r, c, QTableWidgetItem("" if c >= len(values) or values[c] is None else str(values[c])))

    def rows(self) -> list[list[str]]:
        out = []
        for r in range(self.t.rowCount()):
            vals = [(self.t.item(r, c).text().strip() if self.t.item(r, c) else "") for c in range(self.t.columnCount())]
            if any(vals):
                out.append(vals)
        return out


class SimSettings(QDialog):
    def __init__(self, ws, parent=None):
        super().__init__(parent)
        self.ws = ws
        p = ws.project
        s = p.data["sim"]
        self.setWindowTitle(f"Simulation settings: {p.name}")
        self.resize(640, 760)
        lay = QVBoxLayout(self)

        self.aps = _Table("Wi-Fi access points the firmware can join", ["SSID", "Password"],
                          [[w.get("ssid", ""), w.get("psk", "")] for w in s.get("wifi") or []],
                          "Each is a virtual access point with DHCP, DNS, NTP and the internet through this computer. "
                          "None: the firmware finds no network. A password has 8 characters or more (empty: open).")
        self.aps.defaults = ["espsim", ""]
        lay.addWidget(self.aps)
        self.near = _Table("Networks around (a scan lists them, nothing can join)", ["SSID", "Channel", "Signal dBm", "Secured (1/0)"],
                           [[n.get("ssid", ""), n.get("chan", 1), n.get("rssi", -70), n.get("secure", 1)]
                            for n in s.get("wifi_nearby") or []],
                           "For firmware that scans: Wi-Fi managers, location by networks. Needs an access point above.")
        self.near.defaults = ["Neighbour", 6, -70, 1]
        lay.addWidget(self.near)

        ble = QGroupBox("Bluetooth LE")
        bv = QVBoxLayout(ble)
        self.ble = QCheckBox("Bluetooth LE controller (S3, C3, C6): NimBLE / Bluedroid start, advertise and scan")
        self.ble.setChecked(bool(s.get("ble")))
        bv.addWidget(self.ble)
        self.ble_near = _Table("Devices around (a BLE scan hears them)", ["Name", "Signal dBm"],
                               [[n.get("name", n.get("adv", "")), n.get("rssi", -60)] for n in s.get("ble_nearby") or []])
        self.ble_near.defaults = ["Thermo", -60]
        bv.addWidget(self.ble_near)
        lay.addWidget(ble)

        other = QGroupBox("Console and memory")
        f = QFormLayout(other)
        self.console = QComboBox()
        for k, label in CONSOLES:
            self.console.addItem(label, k)
        self.console.setCurrentIndex(max(0, self.console.findData(s.get("console", "auto"))))
        f.addRow("Console shows", self.console)
        b = p.board
        # the sizes real flash and PSRAM chips come in (a 3 MB flash would not boot the partition table)
        self.flash = QComboBox()
        self.flash.addItem(f"the board's ({b.flash_mb} MB)", None)
        for mb in (2, 4, 8, 16, 32):
            self.flash.addItem(f"{mb} MB", mb)
        self.flash.setCurrentIndex(max(0, self.flash.findData(s.get("flash_mb"))))
        f.addRow("Flash", self.flash)
        self.psram = QComboBox()
        self.psram.addItem(f"the board's ({b.psram_mb} MB)" if b.psram_mb else "the board's (none)", None)
        self.psram.addItem("none", 0)
        for mb in (2, 4, 8, 16):
            self.psram.addItem(f"{mb} MB", mb)
        self.psram.setCurrentIndex(max(0, self.psram.findData(s.get("psram_mb"))))
        self.psram.setEnabled(b.chip in ("s3", "esp32"))
        f.addRow("PSRAM", self.psram)
        lay.addWidget(other)

        note = QLabel("Changes apply at the next run (Restart applies them now).")
        note.setStyleSheet("color: #666")
        lay.addWidget(note)
        bb = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        bb.accepted.connect(self._save)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    def values(self) -> dict:
        """The settings as set_sim_config takes them; ValueError says what is wrong."""
        wifi = []
        for ssid, psk in self.aps.rows():
            if not ssid:
                raise ValueError("every access point needs an SSID")
            if psk and len(psk) < 8:
                raise ValueError(f"the password of '{ssid}' is shorter than 8 characters (WPA2 needs 8 or more)")
            wifi.append({"ssid": ssid, "psk": psk})
        if len({w["ssid"] for w in wifi}) < len(wifi):
            raise ValueError("two access points have the same SSID")
        near = []
        for ssid, chan, rssi, sec in self.near.rows():
            try:
                near.append({"ssid": ssid, "chan": int(chan or 6), "rssi": int(rssi or -70), "secure": int(sec or 0)})
            except ValueError:
                raise ValueError(f"network '{ssid}': channel, signal and secured are numbers") from None
            if not ssid or not 1 <= near[-1]["chan"] <= 14 or not -100 <= near[-1]["rssi"] <= -20:
                raise ValueError(f"network '{ssid}': a name, channel 1-14 and a signal from -100 to -20 dBm")
        if near and not wifi:
            raise ValueError("networks around need an access point (a scan happens on the access point's radio)")
        bles = []
        for name, rssi in self.ble_near.rows():
            try:
                bles.append({"name": name, "rssi": int(rssi or -60)})
            except ValueError:
                raise ValueError(f"BLE device '{name}': the signal is a number (dBm)") from None
        if bles and not self.ble.isChecked():
            raise ValueError("devices around need the Bluetooth LE controller on")
        return {"wifi": wifi, "wifi_nearby": near, "ble": self.ble.isChecked(), "ble_nearby": bles,
                "console": self.console.currentData(),
                "flash_mb": self.flash.currentData(),
                "psram_mb": self.psram.currentData()}

    def _save(self) -> None:
        try:
            v = self.values()
        except ValueError as e:
            QMessageBox.warning(self, "Simulation settings", str(e))
            return
        p = self.ws.project
        s = p.data["sim"]
        # None means "unchanged" to set_sim_config: the board's own sizes are written directly
        for k in ("flash_mb", "psram_mb"):
            if v[k] is None:
                s[k] = None
        try:
            self.ws.set_sim_config(**{k: x for k, x in v.items() if x is not None})
        except Exception as e:                       # (refused settings: say why, keep the dialog open)
            QMessageBox.warning(self, "Simulation settings", str(e))
            return
        self.accept()
