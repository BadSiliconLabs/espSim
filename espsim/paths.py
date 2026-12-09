"""Where espSim finds its tools. Everything lives under the repository so the suite is
self-contained; each location can be overridden with an environment variable."""
from __future__ import annotations

import os
import shutil
from pathlib import Path

ROOT = Path(os.environ.get("ESPSIM_ROOT", Path(__file__).resolve().parent.parent))
TOOLS = ROOT / "tools"
WINDOWS = os.name == "nt"
EXE = ".exe" if WINDOWS else ""                              # program files on Windows end in .exe


def engine_binary() -> Path:
    env = os.environ.get("ESPSIM_ENGINE")
    if env:
        return Path(env)
    built = ROOT / "engine" / "esp32sim" / "target" / "release" / f"esp32sim{EXE}"
    prebuilt = ROOT / "engine" / "prebuilt" / f"esp32sim{EXE}"   # a release's engine: no Rust needed
    return built if built.exists() or not prebuilt.exists() else prebuilt


def engine_web_dir() -> Path:
    return ROOT / "engine" / "esp32sim" / "web"


def rom_dir() -> Path:
    return Path(os.environ.get("ESP32SIM_ROM_DIR", TOOLS / "roms"))


def arduino_cli() -> Path:
    env = os.environ.get("ESPSIM_ARDUINO_CLI")
    if env:
        return Path(env)
    local = TOOLS / "bin" / f"arduino-cli{EXE}"
    if local.exists():
        return local
    found = shutil.which("arduino-cli")
    return Path(found) if found else local


def arduino_config() -> Path:
    return TOOLS / "arduino-cli.yaml"


def idf_path() -> Path:
    return Path(os.environ.get("ESPSIM_IDF_PATH", TOOLS / "esp-idf"))


def idf_tools_path() -> Path:
    return Path(os.environ.get("ESPSIM_IDF_TOOLS_PATH", TOOLS / "espressif"))


def icons_dir() -> Path:
    return TOOLS / "icons"


def ffmpeg() -> str | None:
    return shutil.which("ffmpeg")


def user_state_dir() -> Path:
    """Per-user runtime state: the running app's RPC endpoint, recent projects."""
    d = Path(os.environ.get("ESPSIM_STATE_DIR", Path.home() / ".espsim"))
    d.mkdir(parents=True, exist_ok=True)
    return d


def atomic_write(path: Path, data: bytes | str) -> None:
    """Replace a file in one step: written next to it, flushed to disk, then renamed over it. A crash or a full
    disk part-way leaves the old file intact, never a truncated one. Text is written as UTF-8."""
    path = Path(path)
    raw = data.encode("utf-8") if isinstance(data, str) else data
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        with open(tmp, "wb") as f:
            f.write(raw)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise
