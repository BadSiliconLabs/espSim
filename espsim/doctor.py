"""./espsim.sh doctor: is this installation complete and current? Each check says ok, warn or FAIL, with the fix.
Exit code 1 when something FAILs."""
from __future__ import annotations

import importlib
import os
import shutil
import socket
import subprocess
import sys
from pathlib import Path

from . import paths


def _line(level: str, what: str, detail: str = "") -> tuple[str, str]:
    return level, f"{level.upper():5} {what}" + (f": {detail}" if detail else "")


def _engine_sources_newer(binary: Path) -> list[str]:
    """Engine source files changed after the binary was built (an update unpacked, not built yet)."""
    try:
        built = binary.stat().st_mtime
    except OSError:
        return []
    root = paths.ROOT / "engine" / "esp32sim"
    newer = []
    for d in ("cli", "esp-soc", "esp-periph", "emu-core", "xtensa-lx7", "riscv-rv32", "esp32s3", "esp32c3", "esp32c6", "esp32"):
        for f in (root / d).rglob("*.rs"):
            try:
                if f.stat().st_mtime > built + 1:
                    newer.append(str(f.relative_to(root)))
            except OSError:
                pass
    return newer


def _orphan_engines() -> list[tuple[int, str]]:
    """esp32sim processes whose parent is gone (reparented to init or a user's systemd)."""
    out = []
    try:
        r = subprocess.run(["ps", "-eo", "pid,ppid,comm"], capture_output=True, text=True, timeout=10, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired):
        return out
    procs = {}
    for line in r.stdout.splitlines()[1:]:
        f = line.split(None, 2)
        if len(f) == 3 and f[0].isdigit() and f[1].isdigit():
            procs[int(f[0])] = (int(f[1]), f[2].strip())
    for pid, (ppid, comm) in procs.items():
        if comm.startswith("esp32sim"):
            parent = procs.get(ppid, (0, ""))[1]
            if ppid == 1 or parent in ("systemd", "init"):
                out.append((pid, comm))
    return out


def checks() -> list[tuple[str, str]]:
    res = []
    v = sys.version_info
    res.append(_line("ok" if v >= (3, 11) else "fail", "Python", f"{v.major}.{v.minor}.{v.micro}" +
                     ("" if v >= (3, 11) else " (3.11 or newer is needed)")))
    for mod, why in (("PySide6", "the app"), ("websockets", "talking to the engine"), ("numpy", "displays and signals"),
                     ("PIL", "screenshots"), ("mcp", "the MCP server for agents")):
        try:
            m = importlib.import_module(mod)
            res.append(_line("ok", f"{mod} ({why})", getattr(m, "__version__", "")))
        except Exception as e:
            res.append(_line("fail", f"{mod} ({why})", f"{e}; ./start.sh --setup installs it"))
    try:                                              # sound is optional: the firmware's I2S audio on the PC
        importlib.import_module("PySide6.QtMultimedia")
        res.append(_line("ok", "sound (I2S audio on the PC)"))
    except Exception as e:
        res.append(_line("warn", "sound (I2S audio on the PC)", f"off: {e}; install the PulseAudio client library "
                         "(libpulse0 on Debian/Ubuntu, pulseaudio-libs on Fedora, libpulse on Arch/openSUSE)"))
    eng = paths.engine_binary()
    if not eng.exists():
        res.append(_line("fail", "engine", f"not built ({eng}); ./start.sh builds it"))
    elif eng.parent.name == "prebuilt":                       # a release's engine: built with it, nothing to compare
        src = (eng.parent / "SOURCE").read_text().strip()[:12] if (eng.parent / "SOURCE").exists() else "?"
        res.append(_line("ok", "engine", f"prebuilt in this release (engine sources {src}; ESPSIM_BUILD_ENGINE=1 ./start.sh --setup "
                         "builds it)"))
    else:
        newer = _engine_sources_newer(eng)
        data = eng.read_bytes()
        missing = [f for f in ("--exit-with-parent", "--gdb", "--profile-blocks") if f.encode() not in data]
        if newer:
            res.append(_line("warn", "engine", f"older than {len(newer)} of its source files (e.g. {newer[0]}): ./start.sh "
                             "rebuilds it (a few minutes)"))
        elif missing:
            res.append(_line("warn", "engine", f"built before {', '.join(missing)}: ./start.sh rebuilds it"))
        else:
            res.append(_line("ok", "engine", str(eng)))
    roms = paths.rom_dir()
    have = sorted(p.name for p in roms.glob("*.elf")) if roms.exists() else []
    res.append(_line("ok" if any("esp32s3" in n for n in have) else "fail", "chip ROMs",
                     ", ".join(have) if have else f"none in {roms}; ./start.sh --setup fetches them"))
    cli = paths.arduino_cli()
    if cli.exists():
        cores = sorted((paths.TOOLS / "arduino15" / "packages" / "esp32" / "hardware" / "esp32").glob("*"))
        res.append(_line("ok" if cores else "fail", "arduino-cli and the ESP32 core",
                         cores[-1].name if cores else "no ESP32 core: ./start.sh --setup installs it"))
    else:
        res.append(_line("fail", "arduino-cli", f"missing ({cli}); ./start.sh --setup installs it"))
    from .gdbserver import gdb_for
    g = gdb_for("s3")
    res.append(_line("ok" if g else "warn", "GDB (the debugger, Debug menu)", str(g) if g else "not in the toolchain"))
    if paths.WINDOWS:                                       # not on Windows yet: say so, without failing the check
        res.append(_line("warn", "SD card images and ESP-IDF projects", "not on Windows yet (Linux or WSL2 has them)"))
    else:
        mk = shutil.which("mkfs.fat") or next((p for p in ("/sbin/mkfs.fat", "/usr/sbin/mkfs.fat") if os.path.exists(p)), None)
        res.append(_line("ok" if shutil.which("mcopy") else "fail", "mtools (SD card images)",
                         shutil.which("mcopy") or "missing: install mtools"))
        res.append(_line("ok" if mk else "fail", "mkfs.fat (new SD card images)", mk or "missing: install dosfstools"))
    res.append(_line("ok" if paths.ffmpeg() else "warn", "ffmpeg (video recording)", paths.ffmpeg() or "missing: no MP4 recording"))
    disp = "the Windows desktop" if paths.WINDOWS else (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))
    res.append(_line("ok" if disp else "warn", "display for the app", disp or "none here: the app needs a desktop session "
                     "(headless runs and the MCP server work without)"))
    for port, what in ((8088, "espOS's web port"), (3333, "the GDB server")):
        with socket.socket() as s:
            try:
                s.bind(("127.0.0.1", port))
                res.append(_line("ok", f"port {port} ({what})", "free"))
            except OSError:
                res.append(_line("warn", f"port {port} ({what})", "in use by another program: espSim takes the next "
                                 "free one"))
    orphans = _orphan_engines()
    if orphans:
        res.append(_line("warn", "engines left running", ", ".join(f"pid {p}" for p, _ in orphans) +
                         " (their espSim is gone; they use CPU until stopped: kill " +
                         " ".join(str(p) for p, _ in orphans) + ")"))
    else:
        res.append(_line("ok", "engines left running", "none"))
    try:
        st = paths.user_state_dir()
        probe = st / ".doctor"
        probe.write_text("x")
        probe.unlink()
        res.append(_line("ok", "state folder", str(st)))
    except OSError as e:
        res.append(_line("fail", "state folder", f"not writable: {e}"))
    return res


def main() -> int:
    print(f"espSim doctor ({paths.ROOT})")
    worst = "ok"
    for level, text in checks():
        print("  " + text)
        if level == "fail":
            worst = "fail"
        elif level == "warn" and worst == "ok":
            worst = "warn"
    print({"ok": "All good.", "warn": "Works; the warnings above say what is missing or could be better.",
           "fail": "Something needed is missing: see FAIL above."}[worst])
    return 1 if worst == "fail" else 0
