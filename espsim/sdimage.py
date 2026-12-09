"""Files inside an SD card image (FAT, no partition table, as espSim creates them), through mtools.

The firmware caches the FAT while it runs, so writes from the host go in while the simulation is
stopped (the workspace stops and restarts it around a write)."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

ENV = {**os.environ, "MTOOLS_SKIP_CHECK": "1", "MTOOLS_NO_VFAT": "0"}


def available() -> bool:
    return shutil.which("mcopy") is not None and shutil.which("mdir") is not None


def _run(args: list[str], check: bool = True) -> subprocess.CompletedProcess:
    if not available():
        if os.name == "nt":
            raise RuntimeError("SD card images are not available on Windows yet (they need mtools)")
        raise RuntimeError("mtools is not installed (apt install mtools)")
    # never a terminal: on a name clash mtools asks (overwrite? skip?) on /dev/tty, not stdin, and would wait forever.
    # Its own session has no controlling terminal, so it can't ask (and the clash options below say what to do anyway).
    r = subprocess.run(args, capture_output=True, text=True, env=ENV, stdin=subprocess.DEVNULL, timeout=120,
                       start_new_session=os.name != "nt")
    if check and r.returncode != 0:
        raise RuntimeError((r.stderr or r.stdout).strip() or f"{args[0]} failed")
    return r


def _p(path: str) -> str:
    path = "/" + path.strip().lstrip("/")
    return "::" + path


ENTRY = re.compile(r"^(?P<short>.{8}) (?P<ext>.{3})\s+(?P<size><DIR>|\d+)\s+\d{4}-\d{2}-\d{2}\s+\d+:\d{2}\s*(?P<long>.*)$")


def listing(image: Path, path: str = "/") -> list[dict]:
    """Every file and directory below `path`: {"path", "size", "dir"}."""
    r = _run(["mdir", "-i", str(image), "-/", "-a", _p(path)], check=False)
    out, cur = [], None
    for line in r.stdout.splitlines():
        if line.startswith("Directory for ::"):
            cur = line[len("Directory for ::"):].rstrip("/")
            continue
        m = ENTRY.match(line)
        if not m or cur is None:
            continue
        name = m["long"].strip() or (m["short"].strip() + ("." + m["ext"].strip() if m["ext"].strip() else ""))
        if name in (".", ".."):
            continue
        is_dir = m["size"] == "<DIR>"
        out.append({"path": f"{cur}/{name}", "size": 0 if is_dir else int(m["size"]), "dir": is_dir})
    return out


def read(image: Path, path: str) -> bytes:
    with tempfile.TemporaryDirectory() as d:
        dst = Path(d) / "f"
        _run(["mcopy", "-i", str(image), "-n", _p(path), str(dst)])
        return dst.read_bytes()


def mkdirs(image: Path, path: str) -> None:
    parts = [p for p in path.strip("/").split("/") if p]
    cur = ""
    for p in parts:
        cur += "/" + p
        _run(["mmd", "-D", "s", "-i", str(image), _p(cur)], check=False)      # -D s: it exists, skip


def write(image: Path, path: str, data: bytes) -> None:
    parent = path.rsplit("/", 1)[0] if "/" in path.strip("/") else ""
    if parent:
        mkdirs(image, parent)
    with tempfile.TemporaryDirectory() as d:
        src = Path(d) / Path(path).name
        src.write_bytes(data)
        _run(["mcopy", "-D", "o", "-i", str(image), "-o", "-n", str(src), _p(path)])


def delete(image: Path, path: str) -> None:
    r = _run(["mdel", "-i", str(image), _p(path)], check=False)
    if r.returncode != 0:
        _run(["mdeltree", "-i", str(image), _p(path)])


def import_dir(image: Path, folder: Path, dest: str = "/") -> int:
    """Copy a host folder's contents into the image (recursively). Returns the number of files."""
    n = 0
    for f in sorted(Path(folder).rglob("*")):
        if f.is_file():
            rel = f.relative_to(folder).as_posix()
            write(image, dest.rstrip("/") + "/" + rel, f.read_bytes())
            n += 1
    return n
