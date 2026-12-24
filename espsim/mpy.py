"""MicroPython projects: main.py and its modules on MicroPython's own firmware.

The firmware is MicroPython's release for the board's chip (micropython.org, MIT licence): the generic ESP32-S3
(the SPIRAM_OCT build for boards with octal PSRAM), ESP32, ESP32-C3 or ESP32-C6, downloaded once into tools/micropython and
checked against its SHA-256. There is nothing to compile: the "build" checks the .py files' syntax (MicroPython's is
a subset of Python's) and picks the firmware. The image starts with the bootloader, so it goes where the chip's
bootloader goes (0x1000 on the classic ESP32, 0 on the others); MicroPython makes its file system (LittleFS) in the
rest of the flash on its first boot. When the simulation starts, the project's files are written there through the raw REPL, as mpremote does, and
a soft reset runs main.py.
"""
from __future__ import annotations

import base64
import hashlib
import re
import time
import urllib.request
from pathlib import Path

from . import paths
from .builder import BuildResult, Diagnostic, Firmware

VERSION = "v1.29.0"
FIRMWARE = {          # variant -> (file, SHA-256)
    "standard": ("ESP32_GENERIC_S3-20260824-v1.29.0.bin", "1dd9dcd27ba2d6a1cb7f7b49a063f46d3d807d68b0151161233920228285e300"),
    "spiram_oct": ("ESP32_GENERIC_S3-SPIRAM_OCT-20260824-v1.29.0.bin",
                   "ab24eadfe3ef0e6ee38834d730e648def7cd82f3fa51ee0bbc59c29a6e1bd176"),
    "esp32": ("ESP32_GENERIC-20260824-v1.29.0.bin", "e67ad6015a0a504c1fec9aa9bbf589d0432ed28e62546f4f8dd8a147f8bd95f6"),
    "c3": ("ESP32_GENERIC_C3-20260824-v1.29.0.bin", "bf72ed9eb88ad3a8f49d02c3d371f9ea34c90a8a303aeb9e324d8efd4a2a655a"),
    "c6": ("ESP32_GENERIC_C6-20260824-v1.29.0.bin", "3688ba4e2c3949e639f5772e99fdb0efa1258b162a496133f78c108434195c89"),
}
CHIPS = ("s3", "esp32", "c3", "c6")                        # the chips MicroPython projects run on


def variant_for(project) -> str:
    """The firmware build for the project's board."""
    chip = project.board.chip
    if chip == "s3":
        return "spiram_oct" if "PSRAM=opi" in project.fqbn else "standard"
    return chip
URL = "https://micropython.org/resources/firmware/"


class MicroPythonError(Exception):
    pass


def firmware_path(variant: str, on_line=None) -> Path:
    """The firmware file, downloaded and checked on first use."""
    name, sha = FIRMWARE[variant]
    d = paths.TOOLS / "micropython"
    f = d / name
    if not f.exists():
        d.mkdir(parents=True, exist_ok=True)
        if on_line:
            on_line(f"downloading MicroPython {VERSION} ({name}) from micropython.org")
        tmp = f.with_suffix(".part")
        with urllib.request.urlopen(URL + name, timeout=60) as r, open(tmp, "wb") as out:
            out.write(r.read())
        tmp.replace(f)
    if hashlib.sha256(f.read_bytes()).hexdigest() != sha:
        f.unlink()
        raise MicroPythonError(f"{name}: its SHA-256 is not the expected one (download it again)")
    return f


def project_files(sketch_dir: Path) -> list[Path]:
    """The files to put on the board: every file in the sketch folder (subfolders too), not hidden ones."""
    return sorted(p for p in sketch_dir.rglob("*") if p.is_file() and not any(x.startswith(".") for x in p.relative_to(sketch_dir).parts)
                  and "__pycache__" not in p.parts)


class MicroPythonBuilder:
    def compile(self, project, on_line=None, clean: bool = False) -> BuildResult:
        t0 = time.time()
        say = on_line or (lambda s: None)
        diags: list[Diagnostic] = []
        if project.board.chip not in CHIPS:
            diags.append(Diagnostic(str(project.sketch_dir), 0, 0, "error",
                                    f"MicroPython projects run on ESP32-S3, ESP32, ESP32-C3 and ESP32-C6 boards (not the {project.board.label} yet)"))
            return BuildResult(False, time.time() - t0, None, diags, "")
        files = project_files(project.sketch_dir)
        if not any(f.name == "main.py" and f.parent == project.sketch_dir for f in files):
            diags.append(Diagnostic(str(project.sketch_dir / "main.py"), 0, 0, "warning", "no main.py: MicroPython starts at the REPL"))
        for f in files:
            if f.suffix != ".py":
                continue
            try:
                compile(f.read_text(errors="replace"), str(f), "exec", dont_inherit=True)
            except SyntaxError as e:
                diags.append(Diagnostic(str(f), e.lineno or 0, e.offset or 0, "error", f"SyntaxError: {e.msg}"))
        if any(d.level == "error" for d in diags):
            say("syntax errors: the board would not run it")
            return BuildResult(False, time.time() - t0, None, diags, "\n".join(f"{d.file}:{d.line}: {d.message}" for d in diags))
        variant = variant_for(project)
        try:
            fw = firmware_path(variant, say)
        except Exception as e:                                       # no network, a bad download
            diags.append(Diagnostic("", 0, 0, "error", f"MicroPython firmware: {e}"))
            return BuildResult(False, time.time() - t0, None, diags, str(e))
        n = sum(1 for f in files if f.suffix == ".py")
        say(f"MicroPython {VERSION} ({variant}), {len(files)} file(s), {n} Python file(s): syntax OK")
        from .flasher import BOOTLOADER_OFFSET
        whole_at = BOOTLOADER_OFFSET.get(project.board.chip, 0)
        return BuildResult(True, time.time() - t0, Firmware(fw, fw, fw, None, merged=fw, whole=True, whole_at=whole_at), diags,
                           f"MicroPython {VERSION}: {len(files)} file(s)", {"app": fw.stat().st_size})

    def cancel(self) -> None:
        pass

    def lib_search(self, query: str) -> list:
        raise MicroPythonError("a MicroPython project has no Arduino libraries: put .py modules next to main.py (or in lib/)")

    lib_install = lib_list = menuconfig_command = lib_search

    def env(self) -> dict:
        return {}


def compose_flash(fw: Path, flash_path: Path, size: int, stamp: Path, at: int = 0) -> Path:
    """The board's flash: the firmware at `at` (where the chip's bootloader goes); the rest (MicroPython's file
    system) kept from earlier runs. Written again only when the firmware changes (its partition table then grows
    again on the next boot)."""
    data = flash_path.read_bytes() if flash_path.exists() else b""
    if len(data) != size:
        data = b"\xff" * size
    blob = fw.read_bytes()
    digest = hashlib.sha256(blob).hexdigest()
    if not stamp.exists() or stamp.read_text().strip() != digest:
        data = data[:at] + blob + data[at + len(blob):]
        stamp.parent.mkdir(parents=True, exist_ok=True)
        stamp.write_text(digest)
    flash_path.parent.mkdir(parents=True, exist_ok=True)
    paths.atomic_write(flash_path, data)
    return flash_path


class SerialLink:
    """A real board's serial port, with the few calls deploy() makes of a simulation session."""

    def __init__(self, port: str, baud: int = 115200):
        import serial
        self.ser = serial.Serial(port, baud, timeout=0.05)
        self.buf = ""

    def _read(self) -> None:
        data = self.ser.read(65536)
        if data:
            self.buf += data.decode("utf-8", "replace")

    @property
    def serial_total(self) -> int:
        self._read()
        return len(self.buf)

    def serial_text(self, since: int, limit: int):
        self._read()
        return self.buf[since:since + limit], len(self.buf)

    def uart_input(self, uart: str, data: bytes) -> None:
        self.ser.write(data)
        self.ser.flush()

    def close(self) -> None:
        self.ser.close()


def deploy_to_port(port: str, sketch_dir: Path, on_line=None, timeout: float = 30.0) -> int:
    """After flashing: the project's files onto a real board, then main.py runs."""
    link = SerialLink(port)
    try:
        return deploy(link, sketch_dir, on_line, timeout)
    finally:
        link.close()


def deploy(session, sketch_dir: Path, on_line=None, timeout: float = 60.0) -> int:
    """Write the project's files to the board through the raw REPL (as mpremote does), then soft-reset to run
    main.py. Returns how many files went."""
    say = on_line or (lambda s: None)

    def wait(pattern: str, since: int, secs: float) -> bool:
        end = time.time() + secs
        rx = re.compile(pattern)
        while time.time() < end:
            text, _ = session.serial_text(since, 200000)
            if rx.search(text):
                return True
            time.sleep(0.05)
        return False

    def send(b: bytes) -> None:
        session.uart_input("uart0", b)

    # interrupt whatever runs (a main.py from an earlier run loops forever) until the friendly prompt answers
    end = time.time() + timeout
    while True:
        off = session.serial_total
        send(b"\r\x03\x03")
        if wait(r">>> ", off, 1.0):
            break
        if time.time() > end:
            raise MicroPythonError("MicroPython did not reach its prompt (see the serial output)")
    time.sleep(0.2)
    off = session.serial_total
    send(b"\x01")                                                    # raw REPL
    if not wait(r"raw REPL; CTRL-B to exit\r?\n>", off, 10):
        raise MicroPythonError("MicroPython did not enter the raw REPL")

    def run(code: str) -> str:
        o = session.serial_total
        send(code.encode() + b"\x04")
        if not wait(r"OK[\s\S]*\x04[\s\S]*\x04>", o, 30):
            raise MicroPythonError("no answer from the raw REPL")
        text, _ = session.serial_text(o, 200000)
        body = text.split("OK", 1)[1]
        out, err = (body.split("\x04") + ["", ""])[:2]
        if err.strip():
            raise MicroPythonError(err.strip().splitlines()[-1])
        return out

    # no usable file system (a first boot interrupted by the Ctrl-C above, or flash left over from other firmware,
    # which MicroPython calls corrupted and will not touch): make a fresh LittleFS on its vfs partition and mount it
    if "FS-OK" not in run("try:\n open('/.espsim', 'w').close()\n import os\n os.remove('/.espsim')\n print('FS-OK')\n"
                          "except OSError:\n pass\n"):
        say("  no usable file system on the board: making one (LittleFS)")
        run("import vfs, flashbdev\ntry:\n vfs.umount('/')\nexcept OSError:\n pass\nvfs.VfsLfs2.mkfs(flashbdev.bdev)\n"
            "vfs.mount(flashbdev.bdev, '/')\n")
    files = project_files(sketch_dir)
    dirs = sorted({str(f.relative_to(sketch_dir).parent) for f in files} - {"."})
    for d in dirs:
        run("import os\ntry:\n os.mkdir('/%s')\nexcept OSError:\n pass\n" % d)
    for f in files:
        rel = f.relative_to(sketch_dir).as_posix()
        data = f.read_bytes()
        run("import ubinascii\n_f=open('/%s','wb')\n" % rel)
        for i in range(0, len(data), 768):
            run("_f.write(ubinascii.a2b_base64(%r))\n" % base64.b64encode(data[i:i + 768]).decode())
        run("_f.close()\n")
        say(f"  {rel} ({len(data)} bytes)")
    send(b"\x02")                                                    # back to the normal REPL
    time.sleep(0.2)
    send(b"\x04")                                                    # soft reset: boot.py, then main.py
    return len(files)
