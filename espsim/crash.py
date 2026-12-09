"""Firmware crashes, decoded: ESP-IDF's panic output (Guru Meditation, abort(), the register dump and the backtrace)
turned into function, file and line with the toolchain's addr2line on the build's ELF."""
from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from . import paths

GURU_RE = re.compile(r"Guru Meditation Error: Core\s+(\d+) panic'ed \(([^)]*)\)")
ABORT_RE = re.compile(r"abort\(\) was called at PC (0x[0-9a-fA-F]+) on core (\d+)")
ASSERT_RE = re.compile(r"assert failed: (.*)")
WDT_RE = re.compile(r"(Task watchdog got triggered|Interrupt wdt timeout on CPU\d)")
PC_RE = re.compile(r"\bPC\s*:\s*(0x[0-9a-fA-F]{8})")
MEPC_RE = re.compile(r"\bMEPC\s*:\s*(0x[0-9a-fA-F]{8})")
RA_RE = re.compile(r"\bRA\s*:\s*(0x[0-9a-fA-F]{8})")
EXCVADDR_RE = re.compile(r"\bEXCVADDR\s*:\s*(0x[0-9a-fA-F]{8})")
BT_RE = re.compile(r"Backtrace:((?:\s+0x[0-9a-fA-F]{8}:0x[0-9a-fA-F]{8})+)(\s*\|<-CORRUPTED)?")

# what the exception names mean, in words
REASONS = {
    "LoadProhibited": "read from an invalid address (often a null or dangling pointer)",
    "StoreProhibited": "write to an invalid address (often a null or dangling pointer)",
    "InstrFetchProhibited": "jumped to an invalid address (a bad function pointer, or a corrupted stack)",
    "IllegalInstruction": "ran something that is not code (a bad function pointer, or a corrupted stack)",
    "IntegerDivideByZero": "integer division by zero",
    "LoadStoreAlignment": "unaligned memory access",
    "Unhandled debug exception": "a breakpoint or watchpoint (stack overflow checks use one)",
    "Load access fault": "read from an invalid address (often a null or dangling pointer)",
    "Store access fault": "write to an invalid address (often a null or dangling pointer)",
    "Illegal instruction": "ran something that is not code (a bad function pointer, or a corrupted stack)",
}


@dataclass
class Frame:
    addr: str
    function: str = "??"
    file: str = ""
    line: int = 0
    inlined: bool = False

    def as_dict(self) -> dict:
        return dict(self.__dict__)

    def text(self, root: Path | None = None) -> str:
        f = self.file
        if f and root:
            try:
                f = Path(f).relative_to(root).as_posix()
            except ValueError:
                parts = Path(f).parts
                f = ".../" + "/".join(parts[-3:]) if len(parts) > 3 else f
        where = f"{f}:{self.line}" if f and self.line else "(no source line)"
        return f"{'  (inlined) ' if self.inlined else ''}{self.addr}  {self.function}  {where}"


@dataclass
class Crash:
    kind: str                     # "panic", "abort", "assert", "watchdog"
    reason: str                   # LoadProhibited, the assert text...
    explanation: str = ""
    core: int | None = None
    fault_address: str | None = None
    frames: list[Frame] = field(default_factory=list)
    corrupted: bool = False
    sim_time: float = 0.0

    def as_dict(self) -> dict:
        d = {k: v for k, v in self.__dict__.items() if k != "frames"}
        d["frames"] = [f.as_dict() for f in self.frames]
        return d

    def summary(self) -> str:
        top = next((f for f in self.frames if f.function not in ("??", "") and not f.function.startswith("panic")), None)
        name = top.function if top and "(" in top.function else (top.function + "()" if top else "")
        at = f" in {name}" + (f" at {Path(top.file).name}:{top.line}" if top and top.file and top.line else "") if top else ""
        return f"crash: {self.reason}{at}" + (f" ({self.explanation})" if self.explanation else "")

    def text(self, root: Path | None = None) -> str:
        """Readable, with source paths relative to `root` (the project) where they are inside it."""
        lines = [self.summary()]
        if self.fault_address and self.kind == "panic" and "Prohibited" in self.reason:
            lines.append(f"  address accessed: {self.fault_address}")
        if self.frames:
            lines.append("  backtrace (newest first):")
            lines += ["    " + f.text(root) for f in self.frames]
        if self.corrupted:
            lines.append("    ... the rest of the stack is corrupted")
        return "\n".join(lines)


def addr2line_for(chip: str) -> Path | None:
    """The toolchain's addr2line for this chip, from the installed Arduino core (or ESP-IDF tools)."""
    name = {"esp32": "xtensa-esp32-elf-addr2line", "s3": "xtensa-esp32s3-elf-addr2line", "s2": "xtensa-esp32s2-elf-addr2line"}.get(
        chip, "riscv32-esp-elf-addr2line")
    for base in (paths.TOOLS / "arduino15" / "packages" / "esp32" / "tools", paths.TOOLS / "espressif" / "tools"):
        hits = sorted(base.glob(f"*/*/bin/{name}{paths.EXE}")) + sorted(base.glob(f"*/*/*/bin/{name}{paths.EXE}"))
        if hits:
            return hits[-1]
    generic = "xtensa-esp-elf-addr2line" if chip in ("esp32", "s3", "s2") else None
    if generic:
        for base in (paths.TOOLS / "arduino15" / "packages" / "esp32" / "tools",):
            hits = sorted(base.glob(f"*/*/bin/{generic}{paths.EXE}"))
            if hits:
                return hits[-1]
    return None


def demangle(names: list[str], chip: str) -> list[str]:
    """C++ symbol names readable (_Z8busyWorkv -> busyWork()), with the toolchain's c++filt; unchanged if missing."""
    tool = addr2line_for(chip)
    filt = tool.with_name(tool.name.replace("addr2line", "c++filt")) if tool else None
    if not names or filt is None or not filt.exists():
        return list(names)
    try:
        r = subprocess.run([str(filt)], input="\n".join(names) + "\n", capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return list(names)
    out = r.stdout.splitlines()
    return out if len(out) == len(names) else list(names)


def decode(addrs: list[str], elf: Path | None, chip: str) -> list[Frame]:
    """Each address as function, file and line (inlined callers too). Unknown addresses stay as they are."""
    tool = addr2line_for(chip)
    if not addrs or not elf or not Path(elf).exists() or tool is None:
        return [Frame(a) for a in addrs]
    try:
        r = subprocess.run([str(tool), "-pfiaC", "-e", str(elf), *addrs], capture_output=True, text=True,
                           stdin=subprocess.DEVNULL, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return [Frame(a) for a in addrs]
    frames: list[Frame] = []
    for raw in r.stdout.splitlines():
        line = raw.strip()
        inlined = line.startswith("(inlined by)")
        if inlined:
            line = line[len("(inlined by)"):].strip()
            addr = frames[-1].addr if frames else "?"
        else:
            addr, _, line = line.partition(": ")
        func, _, loc = line.rpartition(" at ")
        if not _:
            func, loc = line, ""
        file, _, ln = loc.rpartition(":")
        ln = ln.split(" ")[0]
        frames.append(Frame(addr, func.strip() or "??", "" if file in ("??", "") else file, int(ln) if ln.isdigit() else 0, inlined))
    return frames or [Frame(a) for a in addrs]


def remap(frames: list[Frame], sketch_dir: Path | None) -> None:
    """Source paths into this project. A firmware from the build cache was compiled in another copy of the project,
    and its debug info names that copy's files: ".../other/sketch/x.cpp" becomes "<this sketch>/x.cpp"."""
    if not sketch_dir:
        return
    sketch_dir = Path(sketch_dir)
    for f in frames:
        if not f.file or Path(f.file).is_relative_to(sketch_dir):
            continue
        parts = Path(f.file).parts
        for i in range(len(parts) - 1, -1, -1):
            if parts[i] == sketch_dir.name and i + 1 < len(parts):
                cand = sketch_dir.joinpath(*parts[i + 1:])
                if cand.exists():
                    f.file = str(cand)
                break


def find_crash(text: str, elf: Path | None, chip: str, sketch_dir: Path | None = None) -> Crash | None:
    """The last crash in some console text, decoded; None if there is no complete one."""
    starts = [(m.start(), m) for rx in (GURU_RE, ABORT_RE, ASSERT_RE, WDT_RE) for m in rx.finditer(text)]
    if not starts:
        return None
    pos, m = max(starts, key=lambda t: t[0])
    tail = text[pos:]
    bt = BT_RE.search(tail)
    riscv = MEPC_RE.search(tail)
    if not bt and not riscv:
        return None                                   # not finished printing yet
    if m.re is GURU_RE:
        c = Crash("panic", m.group(2), REASONS.get(m.group(2), ""), int(m.group(1)))
    elif m.re is ABORT_RE:
        c = Crash("abort", "abort() called", "the firmware or a library gave up (an exception, a failed check)", int(m.group(2)))
    elif m.re is ASSERT_RE:
        c = Crash("assert", "assert failed: " + m.group(1).strip(), "a check in the code was false")
    else:
        c = Crash("watchdog", m.group(1), "a task or interrupt ran too long without yielding")
    ev = EXCVADDR_RE.search(tail)
    c.fault_address = ev.group(1) if ev else None
    addrs: list[str] = []
    if bt:
        addrs = [p.split(":")[0] for p in bt.group(1).split()]
        c.corrupted = bool(bt.group(2))
        pc = PC_RE.search(tail)
        if pc and (not addrs or abs(int(addrs[0], 16) - int(pc.group(1), 16)) > 4):
            addrs.insert(0, pc.group(1))               # the exact faulting instruction first
    else:
        addrs = [riscv.group(1)] + ([ra.group(1)] if (ra := RA_RE.search(tail)) else [])
    seen = set()
    addrs = [a for a in addrs if not (a in seen or seen.add(a))]
    c.frames = decode(addrs, elf, chip)
    remap(c.frames, sketch_dir)
    return c
