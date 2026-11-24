"""Line coverage of the sketch: which lines ran and how often, from the profiler's blocks (start, instructions per
run, runs), the linker map (where the sketch's own code is) and a disassembly with line numbers (objdump -dl)."""
from __future__ import annotations

import re
import subprocess
from bisect import bisect_left
from pathlib import Path

from .crash import addr2line_for, remap, Frame

SECTION_RE = re.compile(r"^ (\.text\S*|\.iram1\S*)\s*$")
RANGE_RE = re.compile(r"^\s+(?:\S+\s+)?0x([0-9a-f]+)\s+0x([0-9a-f]+)\s+(\S+\.o)\s*$")
INSN_RE = re.compile(r"^\s*([0-9a-f]{8}):\s")
LINE_RE = re.compile(r"^(/.+?):(\d+)(?: \(discriminator \d+\))?$")


def sketch_ranges(map_file: Path) -> list[tuple[int, int]]:
    """Address ranges of the code compiled from the sketch folder (objects under the build's sketch/ directory)."""
    out: list[tuple[int, int]] = []
    lines = Path(map_file).read_text(errors="replace").splitlines()
    for i, line in enumerate(lines):
        m = RANGE_RE.match(line)
        if not m or "/sketch/" not in m.group(3):
            continue
        sec = line.split()[0] if line.startswith(" .") else (lines[i - 1].strip() if i else "")
        if not (sec.startswith(".text") or sec.startswith(".iram1")):
            continue
        start, size = int(m.group(1), 16), int(m.group(2), 16)
        if start and size:
            out.append((start, start + size))
    out.sort()
    merged: list[tuple[int, int]] = []
    for a, b in out:
        if merged and a <= merged[-1][1] + 16:
            merged[-1] = (merged[-1][0], max(merged[-1][1], b))
        else:
            merged.append((a, b))
    return merged


_cache: dict = {}


def instructions(elf: Path, chip: str, ranges: list[tuple[int, int]]) -> list[tuple[int, str, int]]:
    """Every instruction in the ranges, in address order, with its source file and line (kept per ELF file)."""
    try:
        key = (str(elf), Path(elf).stat().st_mtime_ns, tuple(ranges))
    except OSError:
        return []
    if key not in _cache:
        _cache.clear()
        _cache[key] = _instructions(elf, chip, ranges)
    return _cache[key]


def _instructions(elf: Path, chip: str, ranges: list[tuple[int, int]]) -> list[tuple[int, str, int]]:
    tool = addr2line_for(chip)
    objdump = tool.with_name(tool.name.replace("addr2line", "objdump")) if tool else None
    if not objdump or not objdump.exists() or not ranges:
        return []
    out: list[tuple[int, str, int]] = []
    for a, b in ranges:
        try:
            r = subprocess.run([str(objdump), "-d", "-l", f"--start-address=0x{a:x}", f"--stop-address=0x{b:x}", str(elf)],
                               capture_output=True, text=True, timeout=120, stdin=subprocess.DEVNULL)
        except (OSError, subprocess.TimeoutExpired):
            continue
        file, line = "", 0
        for raw in r.stdout.splitlines():
            m = LINE_RE.match(raw.strip())
            if m:
                file, line = m.group(1), int(m.group(2))
                continue
            m = INSN_RE.match(raw)
            if m and file:
                out.append((int(m.group(1), 16), file, line))
    out.sort()
    return out


def line_coverage(elf: Path, map_file: Path, chip: str, blocks: list[tuple[int, int, int]],
                  sketch_dir: Path | None = None) -> dict:
    """{file: {line: runs}} for the lines of the sketch that ran, plus the lines that have code but never ran
    ({file: [line, ...]}): a block starting at `pc` covers its next `insns` instructions."""
    ins = instructions(elf, chip, sketch_ranges(map_file))
    addrs = [a for a, _, _ in ins]
    ran: dict[tuple[str, int], int] = {}
    for pc, n, runs in blocks:
        i = bisect_left(addrs, pc)
        if i >= len(addrs) or addrs[i] != pc:
            continue                                   # not the sketch's code
        for a, f, ln in ins[i:i + max(1, n)]:
            ran[(f, ln)] = max(ran.get((f, ln), 0), runs)
    files: dict[str, dict] = {}
    never: dict[str, set] = {}
    paths = {f for _, f, _ in ins}
    mapped = {}
    for f in paths:                                    # into this project (a cached build names another copy)
        fr = [Frame("0", file=f)]
        remap(fr, sketch_dir)
        mapped[f] = fr[0].file
    for _, f, ln in ins:
        if (f, ln) in ran:
            files.setdefault(mapped[f], {})[ln] = ran[(f, ln)]
        else:
            never.setdefault(mapped[f], set()).add(ln)
    return {"ran": files, "never": {f: sorted(v - set(files.get(f, {}))) for f, v in never.items()}}
