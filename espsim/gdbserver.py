"""A GDB server for the simulated chip (the GDB remote protocol over TCP): breakpoints, single steps, registers and
memory, so `xtensa-esp32s3-elf-gdb` (or VS Code through it) debugs the firmware running in espSim.

    target remote :3333

The register layout comes from the toolchain's own GDB (`maint print remote-registers`), so it matches exactly; the
registers the engine does not report are sent as unavailable. The simulation needs the engine's debug mode
(`--gdb`: the sim config's "gdb": true), which runs it much slower."""
from __future__ import annotations

import re
import socket
import subprocess
import threading
from pathlib import Path

from .crash import addr2line_for

_layouts: dict = {}


def gdb_for(chip: str) -> Path | None:
    tool = addr2line_for(chip)
    if tool is None:
        return None
    name = tool.name.replace("addr2line", "gdb")
    for base in (tool.parent.parent.parent, tool.parent.parent.parent.parent):
        hits = sorted(base.glob(f"*gdb*/*/bin/{name}")) + sorted(base.glob(f"*gdb*/*/*/bin/{name}"))
        if hits:
            return hits[-1]
    return None


def register_layout(chip: str) -> list[tuple[str, int]]:
    """(name, size in bytes) of each register in the order of GDB's 'g' packet, from the chip's GDB."""
    if chip in _layouts:
        return _layouts[chip]
    gdb = gdb_for(chip)
    if gdb is None:
        raise RuntimeError(f"no GDB for the {chip} in the installed toolchain")
    args = [str(gdb), "-batch", "-nx"]
    if chip not in ("s3", "esp32", "s2"):
        args += ["-ex", "set architecture riscv:rv32"]
    r = subprocess.run(args + ["-ex", "maint print remote-registers"], capture_output=True, text=True, timeout=60,
                       stdin=subprocess.DEVNULL)
    regs = []
    for line in r.stdout.splitlines()[1:]:
        f = line.split()
        # Name Nr Rel Offset Size Type Rmt-Nr g/G-Offset [Expedited]
        if len(f) >= 8 and f[4].isdigit() and f[7].isdigit():
            regs.append((int(f[7]), f[0], int(f[4])))
    regs.sort()
    _layouts[chip] = [(n, size) for _, n, size in regs]
    if not _layouts[chip]:
        raise RuntimeError(f"could not read {gdb.name}'s register layout")
    return _layouts[chip]


def _checksum(data: str) -> str:
    return f"{sum(data.encode()) & 0xff:02x}"


class GdbServer:
    def __init__(self, session, chip: str, port: int = 3333):
        self.s = session
        self.chip = chip
        self.layout = register_layout(chip)
        self.core = 1 if chip in ("s3", "esp32") else 0      # Arduino's loop() runs on core 1 of dual-core chips
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", port))
        self.sock.listen(1)
        self.port = self.sock.getsockname()[1]
        self.conn = None
        self.running = False
        self._stop = threading.Event()
        self._regs_cache = None
        threading.Thread(target=self._serve, name="espsim-gdb", daemon=True).start()

    def close(self) -> None:
        self._stop.set()
        for x in (self.conn, self.sock):
            try:
                if x:
                    x.close()
            except OSError:
                pass

    # ------------------------------------------------------------------ the engine side
    def _regs(self) -> dict:
        if self._regs_cache is None:
            self.s.send({"t": "dbg_regs", "core": self.core})
            j = self.s.dbg_wait("dbg_regs", 5)
            self._regs_cache = (j or {}).get("regs", {})
        return self._regs_cache

    def _pause_now(self) -> None:
        """Stop where it is (attach, Ctrl-C): the engine's pause."""
        self.s.send({"t": "pause"})
        self.running = False
        self._regs_cache = None

    def _resume(self, step: bool) -> None:
        self._regs_cache = None
        while self.s.dbg_wait("dbg_stop", 0) is not None:   # nothing stale
            pass
        self.s.send({"t": "dbg_step" if step else "dbg_cont", "core": self.core})
        if self.s.paused:
            self.s.send({"t": "resume"})
        self.running = True

    # ------------------------------------------------------------------ the GDB side
    def _serve(self) -> None:
        while not self._stop.is_set():
            try:
                self.conn, _ = self.sock.accept()
            except OSError:
                return
            self._pause_now()
            try:
                self._session()
            except (OSError, ConnectionError):
                pass
            finally:
                try:
                    self.conn.close()
                except OSError:
                    pass
                self.conn = None

    def _send(self, data: str) -> None:
        self.conn.sendall(f"${data}#{_checksum(data)}".encode())

    def _session(self) -> None:
        buf = b""
        self.conn.settimeout(0.1)
        while not self._stop.is_set():
            if self.running:                                  # waiting for a breakpoint or step to stop
                j = self.s.dbg_wait("dbg_stop", 0.05)
                if j is not None:
                    self.running = False
                    self.core = int(j.get("core", self.core))
                    self._regs_cache = None
                    self._send(f"T05watch:{int(j['watch']):x};" if j.get("watch") is not None else "S05")
            try:
                chunk = self.conn.recv(65536)
            except socket.timeout:
                continue
            if not chunk:
                return
            buf += chunk
            while buf:
                if buf[:1] == b"\x03":                        # Ctrl-C
                    buf = buf[1:]
                    if self.running:
                        self._pause_now()
                        self._send("S02")
                    continue
                if buf[:1] in (b"+", b"-"):
                    buf = buf[1:]
                    continue
                m = re.match(rb"\$([^#]*)#([0-9a-fA-F]{2})", buf)
                if not m:
                    if b"$" not in buf:
                        buf = b""
                    break
                buf = buf[m.end():]
                self.conn.sendall(b"+")
                reply = self._handle(m.group(1).decode(errors="replace"))
                if reply is not None:
                    self._send(reply)

    def _reg_hex(self, name: str, size: int) -> str:
        regs = self._regs()
        if name in regs and size <= 8:
            return int(regs[name]).to_bytes(size, "little").hex()
        return "xx" * size

    def _handle(self, p: str) -> str | None:
        if p.startswith("qSupported"):
            return "PacketSize=4000;vContSupported+"
        if p == "?":
            return "S05"
        if p in ("qAttached",):
            return "1"
        if p == "g":
            return "".join(self._reg_hex(n, size) for n, size in self.layout)
        if p.startswith("p"):
            i = int(p[1:], 16)
            return self._reg_hex(*self.layout[i]) if i < len(self.layout) else "E01"
        if p.startswith("m"):
            addr, n = (int(x, 16) for x in p[1:].split(","))
            self.s.send({"t": "dbg_mem", "addr": addr, "len": min(n, 4096)})
            j = self.s.dbg_wait("dbg_mem", 5)
            return j["hex"] if j and j.get("ok") and j.get("hex") else "E01"
        if p[:2] in ("Z2", "z2"):                             # write watchpoint: addr,length
            addr, n = (int(x, 16) for x in p[3:].split(",")[:2])
            self.s.send({"t": "dbg_watch", "addr": addr, "len": min(max(n, 1), 8), "on": "true" if p[0] == "Z" else "false"})
            return "OK"
        if p.startswith("P") and "=" in p:                    # register write: P<index>=<value, target order>
            idx, _, val = p[1:].partition("=")
            i = int(idx, 16)
            if i >= len(self.layout):
                return "E01"
            name, size = self.layout[i]
            try:
                value = int.from_bytes(bytes.fromhex(val)[:4], "little")
            except ValueError:
                return "E01"
            self.s.send({"t": "dbg_setreg", "core": self.core, "name": name, "value": value})
            j = self.s.dbg_wait("dbg_setreg", 5)
            self._regs_cache = None
            return "OK" if j and j.get("ok") else "E01"
        if p.startswith("M"):                                 # memory write: addr,len:hex
            head, _, data = p[1:].partition(":")
            addr = int(head.split(",")[0], 16)
            self.s.send({"t": "dbg_write", "addr": addr, "hex": data})
            j = self.s.dbg_wait("dbg_mem", 5)
            self._regs_cache = None
            return "OK" if j and j.get("ok") else "E01"
        if p[:2] in ("Z0", "Z1", "z0", "z1"):
            addr = int(p[3:].split(",")[0], 16)
            self.s.send({"t": "dbg_break", "pc": addr, "on": "true" if p[0] == "Z" else "false"})
            return "OK"
        if p == "vCont?":
            return "vCont;c;C;s;S"
        if p in ("c", "s") or p.startswith(("c", "s")) and not p.startswith("s:"):
            self._resume(step=p[0] == "s")
            return None                                       # the stop reply comes when it stops
        if p.startswith("vCont;"):
            act = p[6:7]
            self._resume(step=act in ("s", "S"))
            return None
        if p in ("D", "k") or p.startswith("D;"):
            self.s.send({"t": "dbg_cont"})                    # let it run on
            if self.s.paused:
                self.s.send({"t": "resume"})
            self.running = False
            return "OK" if p.startswith("D") else None
        if p.startswith("H"):
            return "OK"
        return ""                                             # not supported
