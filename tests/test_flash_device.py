"""Flashing from espSim on a real ESP32-S3 board (on demand, never in CI):

    ESPSIM_FLASH_DEVICE=/dev/ttyACM0 .venv/bin/python -m pytest -q tests/test_flash_device.py

The port is found (as an ESP board), espOS is built and flashed through espSim's own code and boots with its files
kept (the boot count goes on), an Arduino sketch is flashed and read through espSim's serial monitor, and espOS goes
back on with its files still there. Leaves the board running espOS. Takes about two minutes after the builds."""
import os
import re
import shutil
import time
from pathlib import Path

import pytest

PORT = os.environ.get("ESPSIM_FLASH_DEVICE")
pytestmark = pytest.mark.skipif(not PORT, reason="set ESPSIM_FLASH_DEVICE=/dev/ttyACM0 (an ESP32-S3 board) to run these")
ROOT = Path(__file__).resolve().parents[1]


def test_flash_espos_then_arduino_then_espos(tmp_path):
    from espsim import flasher
    from espsim.service import Workspace
    ws = Workspace(headless=True)
    real = os.path.realpath(PORT)
    assert any(os.path.realpath(p["device"]) == real and p["likely_esp"] for p in ws.list_ports()), ws.list_ports()

    def monitor(secs, send=None):
        got = []
        m = flasher.SerialMonitor(PORT, 115200, got.append)
        time.sleep(0.5)
        if send:
            m.write(send)
        time.sleep(secs)
        m.close()
        time.sleep(0.3)
        return "".join(got)

    def flash(src, name):
        proj = tmp_path / name
        shutil.copytree(src, proj, ignore=shutil.ignore_patterns("build", ".espsim", "sd"))
        ws.open_project(str(proj))
        r = ws.flash(port=PORT)
        assert r["ok"], r["output"][-1500:]

    def boot_number(text):
        m = re.findall(r"boot #(\d+)", text)
        return int(m[-1]) if m else None
    flash(ROOT / "examples" / "espos", "espos")
    out = monitor(8)
    first = boot_number(out)
    assert first and "espOS ready" in out, out[-800:]
    flash(ROOT / "examples" / "low_power", "low_power")
    out = monitor(6)
    assert "sensor node ready" in out and re.search(r"#\d+ ", out), out[-800:]
    flash(ROOT / "examples" / "espos", "espos2")
    out = monitor(8)
    assert boot_number(out) == first + 1 and "first start" not in out, out[-800:]     # /flash kept through both


def test_flash_micropython_then_espos(tmp_path):
    """A MicroPython project on the real board: the firmware is flashed, its files written over the serial port and
    main.py runs (formatting a file system other firmware left behind); a second flash keeps the file system. Then
    espOS goes back on (its own files start afresh: MicroPython's file system used the same flash)."""
    from espsim import flasher
    from espsim.service import Workspace
    ws = Workspace(headless=True)

    def monitor(secs):
        got = []
        m = flasher.SerialMonitor(PORT, 115200, got.append)
        time.sleep(secs)
        m.close()
        time.sleep(0.3)
        return "".join(got)

    ws.new_project(str(tmp_path / "mp"), template="micropython-blink")
    ws.set_board("esp32s3-devkitc-1-n16r8")
    main = ws.project.sketch_dir / "main.py"
    main.write_text('import time\nprint("mp on the board")\nwhile True:\n    print("tick", time.ticks_ms())\n    time.sleep(0.5)\n')
    r = ws.flash(port=PORT)
    assert r["ok"] and "main.py runs" in r["output"], r["output"][-1500:]
    main.write_text(main.read_text().replace("mp on the board", "mp again"))
    r = ws.flash(port=PORT)
    assert r["ok"] and "making one" not in r["output"], r["output"][-1500:]
    out = monitor(3)
    assert "tick" in out, out[-800:]
    shutil.copytree(ROOT / "examples" / "espos", tmp_path / "espos", ignore=shutil.ignore_patterns("build", ".espsim", "sd"))
    ws.open_project(str(tmp_path / "espos"))
    assert ws.flash(port=PORT)["ok"]
    assert "espOS ready" in monitor(10)
