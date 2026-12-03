"""espOS on the real board, over its UART console: what the simulator can't fully prove (the memory left on the real
chip, every app on the real display and card, the radios, the cable link). Skipped unless a board is named:

    ESPOS_DEVICE=/dev/ttyACM0 .venv/bin/python -m pytest -q tests/test_device.py

The board must run espOS (flash it first: espSim, or tests skip on a board that doesn't answer) with its SD card, and
nothing else may hold the port (close espos-link). The tests leave the card and the settings as they found them.
"""
import os
import re
import sys
import time
from pathlib import Path

import pytest

PORT = os.environ.get("ESPOS_DEVICE")
pytestmark = pytest.mark.skipif(not PORT, reason="set ESPOS_DEVICE=/dev/ttyACM0 (a board running espOS) to run these")
ESPOS = Path(__file__).resolve().parents[1] / "examples" / "espos"
ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


class Board:
    def __init__(self, port):
        import serial
        self.s = serial.Serial(port, 115200, timeout=0.1)
        self.s.dtr = True                    # (high: the CH343's lines don't reset the board)
        self.s.rts = True
        time.sleep(0.5)
        self.s.write(b"\x03")
        time.sleep(1)
        self.s.read(1 << 20)

    def read(self) -> str:
        return ANSI.sub("", self.s.read(1 << 20).decode("utf-8", "replace"))

    def cmd(self, line: str, wait: float = 1.2) -> str:
        self.s.read(1 << 20)
        self.s.write((line + "\n").encode())
        time.sleep(wait)
        return self.read()

    def until(self, pattern: str, timeout: float) -> str:
        out, end = "", time.time() + timeout
        while time.time() < end:
            out += self.read()
            if re.search(pattern, out):
                return out
            time.sleep(0.1)
        raise AssertionError(f"no {pattern!r} in {timeout} s: {out[-400:]!r}")

    def heap(self):
        m = re.findall(r"MEM\t(\d+)\t\d+\t(\d+)\t(\d+)", self.cmd("lua print('MEM', sys.heap())"))
        return tuple(map(int, m[-1]))           # free, largest block, lowest since boot

    def uptime(self) -> int:
        return int(re.findall(r"UP\t(\d+)", self.cmd("lua print('UP', sys.uptime())"))[-1])

    def close(self):
        self.s.close()


@pytest.fixture(scope="module")
def board():
    b = Board(PORT)
    if "espOS" not in b.cmd("ver", 1.5) and "espOS" not in b.cmd("sys", 3):
        b.close()
        pytest.skip(f"no espOS answering on {PORT}")
    yield b
    b.close()


def test_boot_and_memory(board):
    board.s.write(b"reboot\n")
    board.until(r"espOS ready", 20)
    time.sleep(2)
    board.read()
    free, largest, lowest = board.heap()
    # the ESP-IDF build: about 160 KB free at boot (the Arduino one: about 137 KB)
    assert free > 120_000 and largest > 80_000, (free, largest, lowest)
    out = board.cmd("sys -v", 3)
    assert re.search(r"sd: SDHC?, \d+ MB at \d+ MHz", out), out[-600:]
    assert "flash: LittleFS" in out


def test_every_app_starts_and_stops(board):
    names = sorted(p.stem for p in (ESPOS / "sd_seed" / "apps").glob("*.lua"))
    up0 = board.uptime()
    bad = []
    for a in names:
        board.s.read(1 << 20)
        board.s.write(f"run {a}\n".encode())
        time.sleep(6 if a == "ble" else 3)
        board.s.write(b"\x03")
        time.sleep(4 if a == "ble" else 1.5)
        out = board.read()
        if not re.search(r"\[%s (stopped|ended)" % re.escape(a), out):
            board.s.write(b"\x03")
            time.sleep(1.5)
            out += board.read()
        if not re.search(r"\[%s (stopped|ended)" % re.escape(a), out) or "lua:" in out or "espOS ready" in out:
            bad.append((a, out[-200:]))
    assert not bad, bad
    assert board.uptime() >= up0 + len(names) * 4, "it restarted on the way"
    free, largest, lowest = board.heap()
    assert lowest > 30_000, (free, largest, lowest)


def test_lua_limits_hold(board):
    up0 = board.uptime()
    assert "C stack overflow" in board.cmd("lua print(pcall(load, 'return ' .. string.rep('(', 300) .. '1' .. string.rep(')', 300)))", 3)
    assert "C stack overflow" in board.cmd(
        "lua local t = setmetatable({}, {__index = function(t, k) return t[k + 1] end}) print(pcall(function() return t[1] end))", 3)
    assert "BIG OK" in board.cmd('lua gfx.fill(1e9, 1e9, 1e9, 1e9, 1e9) gfx.rect(-1e9, 0, 1e9, 1e9) print("BIG OK")', 3)
    assert "1 to 32 bytes" in board.cmd('lua print(wifi.save(string.rep("x", 40), "12345678"))')
    assert board.uptime() >= up0, "a limit rebooted the board"


def test_files_on_the_card_and_the_flash(board):
    for where in ("/sd", "/flash"):
        board.cmd(f"write {where}/zz_device_test.txt hello from the test")
        out = board.cmd(f"cat {where}/zz_device_test.txt")
        assert "hello from the test" in out, (where, out[-200:])
        board.cmd(f"rm {where}/zz_device_test.txt")
        assert "zz_device_test" not in board.cmd(f"ls {where}", 1.5)


def test_bluetooth_cycles_keep_memory(board):
    if "no Bluetooth" in board.cmd("ble scan 1", 5):
        pytest.skip("no Bluetooth")
    board.cmd("echo next", 1)                      # (another command: Bluetooth stops, its memory back)
    free0 = board.heap()[0]
    for _ in range(4):
        board.cmd("ble scan 1", 5)
        board.cmd("echo next", 1)
    free1, largest, lowest = board.heap()
    assert free0 - free1 < 8_000, (free0, free1)        # NimBLE keeps a little per start (about 860 bytes)
    assert lowest > 30_000, lowest


def test_timer_rings_and_closes_from_the_console(board):
    assert re.search(r"timer \d+: 0:02", board.cmd("timer 2s device test"))
    board.until(r"reminder: timer: device test", 8)
    board.s.write(b"x")
    time.sleep(1)
    assert "back" in board.cmd("echo back", 1.5)


def test_permissions_refuse_and_the_prompt_has_all(board):
    board.cmd("write /sd/apps/zzperm.lua -- zzperm: no permissions", 1)
    board.cmd("append /sd/apps/zzperm.lua print('NET', pcall(http.get, 'http://127.0.0.1/'))", 1)
    out = board.cmd("run zzperm", 3)
    board.cmd("rm /sd/apps/zzperm.lua")
    assert "hasn't the 'network' permission" in out, out[-300:]
    assert "PROMPT\ttrue" in board.cmd("lua print('PROMPT', pcall(io.open, '/flash/settings.cfg', 'r'))")


def test_link_round_trip(board, tmp_path):
    """The cable link: a file sent (sync) and read back (backup's R command), byte for byte."""
    board.close()
    sys.path.insert(0, str(ESPOS / "tools"))
    import importlib.util
    spec = importlib.util.spec_from_file_location("espos_link", ESPOS / "tools" / "espos-link.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    data = bytes(range(256)) * 40 + "è unicode ✓".encode()
    src = tmp_path / "up"
    (src / "zzlink").mkdir(parents=True)
    (src / "zzlink" / "blob.bin").write_bytes(data)
    link = mod._connect(PORT)
    assert link, "espos-link could not connect"
    try:
        sent, same, errors = link.sync(str(src), "/sd")
        assert not errors and sent + same == 1, errors
        assert link.read_file("/sd/zzlink/blob.bin") == data
    finally:
        link.close()
    b = Board(PORT)                                    # (the module's board, again for the next tests)
    b.cmd("rm /sd/zzlink/blob.bin")
    b.cmd("rmdir /sd/zzlink")
    board.s = b.s
