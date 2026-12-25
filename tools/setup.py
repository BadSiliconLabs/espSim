#!/usr/bin/env python3
"""espSim setup, for Windows and Linux: everything the suite needs, inside this folder. Safe to run again.

    py -3 tools\\setup.py          (Windows; start.bat runs it on the first start)
    python3 tools/setup.py        (Linux: tools/setup.sh does the same, plus system packages)

Only the Python standard library is used here: this runs before the virtual environment exists.
"""
from __future__ import annotations

import hashlib
import io
import os
import platform
import shutil
import subprocess
import sys
import tarfile
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TOOLS = ROOT / "tools"
WINDOWS = os.name == "nt"
EXE = ".exe" if WINDOWS else ""
CORE_VERSION = "3.3.8"                    # the Arduino-ESP32 core the engine is validated against
ARDUINO_CLI = "1.6.0"
ROM_RELEASE = "20260528"                  # espressif/esp-rom-elfs, pinned (as engine/esp32sim/tools/fetch-rom-elfs.sh)
ROM_TARBALL_SHA = "caa463d3cbef2430a5a35847c1d9f2f152403b17a802050927ff60c8da54fe46"
ROMS = {
    "esp32_rev300_rom.elf": "920b70635440517866aab2230964a570d2cf2b676658d93c52fbac108c1cca31",
    "esp32s3_rev0_rom.elf": "c0ce0f338d1de1bdc6efbef1591779a2a42c1ab7d759d3c6ae8ae63a7dd34cfd",
    "esp32c3_rev3_rom.elf": "19ac22e08707df926fb0cf4c54795d4067b983fae8635f396ded173a6d78fc3c",
    "esp32c6_rev0_rom.elf": "788e1d38724aeb8fd974fa10c4a7b089c02627d35342ce84b9e0b12b239f3551",
    "esp32p4_rev0_rom.elf": "948f2c7d108d04a9c3a982f9c1c498fb17f2c4a68abc51f87782592034d7ce44",
    "esp32p4_rev300_rom.elf": "90e723f71fe4701adee7e40bfab6971d8ecf5e356f4d5a81e77743248abc3a97",
    "esp32s31_rev0_rom.elf": "a52ad7513deb656a910a5740125f1cce2c7941f11ce57213b7b43aea93d5ab87",
}


def step(text: str) -> None:
    print(f"\n== {text}", flush=True)


def run(cmd: list, **kw) -> None:
    subprocess.run([str(c) for c in cmd], check=True, **kw)


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def download(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "espSim-setup"})
    for attempt in range(5):
        try:
            with urllib.request.urlopen(req, timeout=120) as r:
                return r.read()
        except OSError as e:
            if attempt == 4:
                raise RuntimeError(f"download failed: {url}: {e}") from None
    raise AssertionError


def venv_python() -> Path:
    return ROOT / ".venv" / ("Scripts" if WINDOWS else "bin") / f"python{EXE}"


def python_env() -> None:
    step("Python environment (.venv)")
    if sys.version_info < (3, 11):
        sys.exit(f"Python 3.11 or newer is needed (this is {platform.python_version()}): https://www.python.org/downloads/")
    if not venv_python().exists():
        run([sys.executable, "-m", "venv", ROOT / ".venv"])
    run([venv_python(), "-m", "pip", "install", "-q", "--upgrade", "pip"])
    run([venv_python(), "-m", "pip", "install", "-q", "-r", ROOT / "requirements.txt"])


def engine() -> None:
    step("The simulation engine")
    prebuilt = ROOT / "engine" / "prebuilt" / f"esp32sim{EXE}"
    if prebuilt.exists() and os.environ.get("ESPSIM_BUILD_ENGINE") != "1":
        print(f"using the release's prebuilt engine ({prebuilt.relative_to(ROOT)})")
        return
    cargo = shutil.which("cargo") or str(Path.home() / ".cargo" / "bin" / f"cargo{EXE}")
    if not Path(cargo).exists() and not shutil.which("cargo"):
        sys.exit("no prebuilt engine and no Rust: install Rust from https://rustup.rs, then run this again")
    run([cargo, "build", "--release", "-p", "esp32sim"], cwd=ROOT / "engine" / "esp32sim")


def roms() -> None:
    step("Espressif mask ROMs")
    d = TOOLS / "roms"
    d.mkdir(parents=True, exist_ok=True)
    if all((d / n).exists() and sha256((d / n).read_bytes()) == h for n, h in ROMS.items()):
        print(f"mask ROMs already in {d} (esp-rom-elfs {ROM_RELEASE})")
        return
    url = f"https://github.com/espressif/esp-rom-elfs/releases/download/{ROM_RELEASE}/esp-rom-elfs-{ROM_RELEASE}.tar.gz"
    data = download(url)
    if sha256(data) != ROM_TARBALL_SHA:
        sys.exit(f"{url}: SHA-256 mismatch")
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
        members = {Path(m.name).name: m for m in tar.getmembers() if m.isfile()}
        for name, h in ROMS.items():
            if name not in members:
                sys.exit(f"{name} is not in esp-rom-elfs {ROM_RELEASE}")
            blob = tar.extractfile(members[name]).read()
            if sha256(blob) != h:
                sys.exit(f"{name}: SHA-256 mismatch")
            (d / name).write_bytes(blob)
    print(f"mask ROMs from esp-rom-elfs {ROM_RELEASE} into {d}")


def arduino_cli() -> Path:
    exe = TOOLS / "bin" / f"arduino-cli{EXE}"
    if exe.exists():
        return exe
    machine = platform.machine().lower()
    if WINDOWS:
        asset = f"arduino-cli_{ARDUINO_CLI}_Windows_64bit.zip"
    elif machine in ("aarch64", "arm64"):
        asset = f"arduino-cli_{ARDUINO_CLI}_Linux_ARM64.tar.gz"
    else:
        asset = f"arduino-cli_{ARDUINO_CLI}_Linux_64bit.tar.gz"
    base = f"https://github.com/arduino/arduino-cli/releases/download/v{ARDUINO_CLI}"
    data = download(f"{base}/{asset}")
    sums = download(f"{base}/{ARDUINO_CLI}-checksums.txt").decode()
    want = next((line.split()[0] for line in sums.splitlines() if line.strip().endswith(asset)), None)
    if not want or sha256(data) != want:
        sys.exit(f"{asset}: SHA-256 mismatch (or not in the release's checksums)")
    exe.parent.mkdir(parents=True, exist_ok=True)
    if asset.endswith(".zip"):
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            exe.write_bytes(z.read(f"arduino-cli{EXE}"))
    else:
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as t:
            exe.write_bytes(t.extractfile("arduino-cli").read())
        exe.chmod(0o755)
    return exe


def arduino() -> None:
    step(f"arduino-cli and the ESP32 core {CORE_VERSION}")
    exe = arduino_cli()
    cfg = TOOLS / "arduino-cli.yaml"
    a = [exe, "--config-file", cfg]
    if not cfg.exists():
        run([exe, "config", "init", "--dest-dir", TOOLS, "--additional-urls",
             "https://espressif.github.io/arduino-esp32/package_esp32_index.json"], stdout=subprocess.DEVNULL)
        run(a + ["config", "set", "directories.data", TOOLS / "arduino15"])
        run(a + ["config", "set", "directories.user", TOOLS / "arduino-user"])
    run(a + ["core", "update-index"], stdout=subprocess.DEVNULL)
    run(a + ["core", "install", f"esp32:esp32@{CORE_VERSION}"])
    libs = [line.strip() for line in (TOOLS / "arduino-libraries.txt").read_text().splitlines()
            if line.strip() and not line.startswith("#")]
    run(a + ["lib", "install", "--no-deps", *libs], stdout=subprocess.DEVNULL)


def optional() -> None:
    step("Optional tools")
    print("ffmpeg: " + ("ok (video recording)" if shutil.which("ffmpeg") else "missing - install it for video recording"))
    if WINDOWS:
        print("SD card images and ESP-IDF projects: not on Windows yet (Linux, or WSL2, has them)")
    else:
        print("mtools: " + ("ok (SD card files)" if shutil.which("mcopy") else "missing - install it to edit SD card images"))


def libraries() -> None:
    """Only the Arduino libraries (start.bat, when an update added some to tools/arduino-libraries.txt)."""
    step("Arduino libraries")
    a = [arduino_cli(), "--config-file", TOOLS / "arduino-cli.yaml"]
    libs = [line.strip() for line in (TOOLS / "arduino-libraries.txt").read_text().splitlines()
            if line.strip() and not line.startswith("#")]
    run(a + ["lib", "install", "--no-deps", *libs], stdout=subprocess.DEVNULL)


def main() -> None:
    os.chdir(ROOT)
    if sys.argv[1:] == ["--libraries"]:
        libraries()
        return
    python_env()
    engine()
    roms()
    arduino()
    optional()
    (ROOT / ".espsim-setup-done").write_text("ok\n")
    step("Done")
    if WINDOWS:
        print("Start the app:        start.bat  (or espsim.bat [project-dir])")
        print(f"MCP server (agents):  {ROOT / 'espsim-mcp.bat'}")
    else:
        print("Start the app:        ./espsim.sh [project-dir]")
        print(f"MCP server (agents):  {ROOT / 'espsim-mcp.sh'}")


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as e:
        sys.exit(f"setup failed: {' '.join(str(c) for c in e.cmd)} (exit {e.returncode})")
