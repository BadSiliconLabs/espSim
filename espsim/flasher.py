"""Real hardware: serial port discovery, flashing with esptool, and a serial monitor."""
from __future__ import annotations

import re
import subprocess
import sys
import threading
from pathlib import Path
from typing import Callable

from .builder import Firmware

CHIP_ESPTOOL = {"s3": "esp32s3", "esp32": "esp32", "c3": "esp32c3", "c6": "esp32c6", "p4": "esp32p4"}
BOOTLOADER_OFFSET = {"esp32": 0x1000, "s3": 0x0, "c3": 0x0, "c6": 0x0, "p4": 0x2000}


def list_ports() -> list[dict]:
    try:
        from serial.tools import list_ports as lp
    except ImportError:
        return []
    out = []
    for p in lp.comports():
        if p.vid is None and (p.device.startswith("/dev/ttyS") or p.description in ("n/a", "")):
            continue                      # legacy on-board UARTs, never an ESP32 board
        likely = (p.vid in (0x303A, 0x10C4, 0x1A86, 0x0403)) if p.vid else False
        out.append({"device": p.device, "description": p.description, "vid": f"{p.vid:04x}" if p.vid else None,
                    "pid": f"{p.pid:04x}" if p.pid else None, "serial": p.serial_number, "likely_esp": likely})
    out.sort(key=lambda d: (not d["likely_esp"], d["device"]))
    return out


def _esptool() -> list[str]:
    return [sys.executable, "-m", "esptool"]


def partition_layout(partitions_bin: Path) -> dict:
    """From a partition table image: {"otadata": (offset, size) or None, "app": offset of the first app}."""
    import struct
    data = Path(partitions_bin).read_bytes()
    out = {"otadata": None, "app": None}
    for i in range(0, len(data) - 31, 32):
        magic, ptype, sub, off, size = struct.unpack_from("<HBBII", data, i)
        if magic != 0x50AA:
            break
        if ptype == 1 and sub == 0 and out["otadata"] is None:
            out["otadata"] = (off, size)
        if ptype == 0 and out["app"] is None:
            out["app"] = off
    return out


def flash(fw: Firmware, port: str, chip: str = "s3", baud: int = 921600, on_line: Callable[[str], None] | None = None,
          erase: bool = False, cancel: threading.Event | None = None) -> tuple[bool, str]:
    """Write the build to a real board: the bootloader, the partition table, a fresh OTA selection and the app,
    each where the partition table puts it - as the Arduino IDE does. Not the merged image: Arduino's covers the
    whole flash, so it wiped the board's own files (a LittleFS or SPIFFS partition) at every flash. The merged
    image is used only when the parts are missing."""
    ec = CHIP_ESPTOOL.get(chip, "auto")
    args = _esptool() + ["--chip", ec, "--port", port, "--baud", str(baud), "--before", "default-reset", "--after", "hard-reset", "write-flash"]
    if erase:
        args.append("--erase-all")
    args += ["-z"]
    parts = all(f and Path(f).exists() for f in (fw.bootloader, fw.partitions, fw.app))
    if getattr(fw, "whole", False):
        parts = False
    if not parts and fw.merged and Path(fw.merged).exists():
        args += [hex(getattr(fw, "whole_at", 0) if getattr(fw, "whole", False) else 0), str(fw.merged)]
        return _run(args, on_line, cancel)
    layout = {"otadata": (0xe000, 0x2000), "app": 0x10000}
    try:
        found = partition_layout(Path(fw.partitions))
        layout["otadata"] = found["otadata"]
        layout["app"] = found["app"] if found["app"] is not None else 0x10000
    except (OSError, ValueError):
        pass
    args += [hex(BOOTLOADER_OFFSET.get(chip, 0)), str(fw.bootloader), "0x8000", str(fw.partitions)]
    if layout["otadata"]:
        # an erased OTA selection (all 0xFF): the bootloader starts the first app - this one, not one an OTA
        # update put in the other slot
        off, size = layout["otadata"]
        blank = Path(fw.app).parent / "otadata-blank.bin"
        if not blank.exists() or blank.stat().st_size != size:
            blank.write_bytes(b"\xff" * size)
        args += [hex(off), str(blank)]
    args += [hex(layout["app"]), str(fw.app)]
    return _run(args, on_line, cancel)


def erase_flash(port: str, chip: str = "s3", on_line=None) -> tuple[bool, str]:
    return _run(_esptool() + ["--chip", CHIP_ESPTOOL.get(chip, "auto"), "--port", port, "erase-flash"], on_line, None)


def chip_info(port: str, on_line=None) -> tuple[bool, str]:
    return _run(_esptool() + ["--port", port, "chip-id"], on_line, None)


def _run(args: list[str], on_line, cancel) -> tuple[bool, str]:
    proc = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1)
    lines = []
    assert proc.stdout
    for raw in proc.stdout:
        line = raw.rstrip()
        # esptool redraws its progress bar with carriage returns; keep the last state
        line = line.split("\r")[-1]
        lines.append(line)
        if on_line:
            on_line(line)
        if cancel is not None and cancel.is_set():
            proc.terminate()
            break
    rc = proc.wait()
    text = "\n".join(lines)
    return rc == 0, text[-4000:]


class SerialMonitor:
    """Reads a real serial port on a thread; `on_data(str)` gets decoded chunks."""

    def __init__(self, port: str, baud: int, on_data: Callable[[str], None], on_close: Callable[[str], None] | None = None):
        import serial
        self.ser = serial.Serial(port, baud, timeout=0.1)
        self.on_data = on_data
        self.on_close = on_close
        self._stop = threading.Event()
        threading.Thread(target=self._run, daemon=True, name="espsim-monitor").start()

    def _run(self) -> None:
        reason = "closed"
        try:
            while not self._stop.is_set():
                b = self.ser.read(4096)
                if b:
                    self.on_data(b.decode("utf-8", "replace"))
        except Exception as e:
            reason = str(e)
        finally:
            try:
                self.ser.close()
            except Exception:
                pass
            if self.on_close:
                self.on_close(reason)

    def write(self, text: str) -> None:
        self.ser.write(text.encode())

    def reset(self) -> None:
        """Pulse EN through RTS like the auto-reset circuit does."""
        self.ser.dtr = False
        self.ser.rts = True
        threading.Event().wait(0.1)
        self.ser.rts = False

    def close(self) -> None:
        self._stop.set()


def esptool_version() -> str:
    try:
        r = subprocess.run(_esptool() + ["version"], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=20)
        m = re.search(r"v?(\d+\.\d+(\.\d+)?)", r.stdout)
        return m.group(1) if m else r.stdout.strip()
    except Exception:
        return ""
