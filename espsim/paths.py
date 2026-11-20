"""Where espSim finds its tools. Everything lives under the repository so the suite is
self-contained; each location can be overridden with an environment variable."""
from __future__ import annotations

import os
import shutil
from pathlib import Path

ROOT = Path(os.environ.get("ESPSIM_ROOT", Path(__file__).resolve().parent.parent))
TOOLS = ROOT / "tools"


def engine_binary() -> Path:
    env = os.environ.get("ESPSIM_ENGINE")
    if env:
        return Path(env)
    return ROOT / "engine" / "esp32sim" / "target" / "release" / "esp32sim"


def engine_web_dir() -> Path:
    return ROOT / "engine" / "esp32sim" / "web"


def rom_dir() -> Path:
    return Path(os.environ.get("ESP32SIM_ROM_DIR", TOOLS / "roms"))


def arduino_cli() -> Path:
    env = os.environ.get("ESPSIM_ARDUINO_CLI")
    if env:
        return Path(env)
    local = TOOLS / "bin" / "arduino-cli"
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
