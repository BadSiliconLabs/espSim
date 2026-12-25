#!/usr/bin/env bash
# espSim setup: everything the suite needs, inside this repository. Safe to run again.
#
#   tools/setup.sh            install / update everything
#   tools/setup.sh --desktop  also add an application-menu entry
#   tools/setup.sh --idf      also install ESP-IDF (about 5 GB) for ESP-IDF projects
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
CORE_VERSION="3.3.8"     # the Arduino-ESP32 core the engine is validated against
step() { printf '\n== %s\n' "$*"; }

step "Python environment (.venv)"
if [ ! -x .venv/bin/python ]; then python3 -m venv .venv; fi
.venv/bin/pip install -q --upgrade pip
.venv/bin/pip install -q -r requirements.txt

step "Rust toolchain and the simulation engine"
if [ -x engine/prebuilt/esp32sim ] && [ "${ESPSIM_BUILD_ENGINE:-0}" != 1 ]; then
  echo "using the release's prebuilt engine (engine/prebuilt; ESPSIM_BUILD_ENGINE=1 builds it from source)"
else
  if ! command -v cargo >/dev/null && [ ! -x "$HOME/.cargo/bin/cargo" ]; then
    curl -sSf https://sh.rustup.rs | sh -s -- -y --profile minimal
  fi
  CARGO="$(command -v cargo || echo "$HOME/.cargo/bin/cargo")"
  (cd engine/esp32sim && "$CARGO" build --release -p esp32sim)
fi

step "Espressif mask ROMs"
if [ ! -f tools/roms/esp32s3_rev0_rom.elf ]; then bash engine/esp32sim/tools/fetch-rom-elfs.sh tools/roms; fi

step "arduino-cli and the ESP32 core $CORE_VERSION"
mkdir -p tools/bin
if [ ! -x tools/bin/arduino-cli ]; then
  curl -fsSL https://raw.githubusercontent.com/arduino/arduino-cli/master/install.sh | BINDIR=tools/bin sh
fi
A="tools/bin/arduino-cli --config-file tools/arduino-cli.yaml"
if [ ! -f tools/arduino-cli.yaml ]; then
  tools/bin/arduino-cli config init --dest-dir tools \
    --additional-urls https://espressif.github.io/arduino-esp32/package_esp32_index.json >/dev/null
  $A config set directories.data "$ROOT/tools/arduino15"
  $A config set directories.user "$ROOT/tools/arduino-user"
fi
$A core update-index >/dev/null
$A core install "esp32:esp32@$CORE_VERSION"
grep -v "^#" tools/arduino-libraries.txt | tr "\n" "\0" | xargs -0 $A lib install --no-deps >/dev/null

step "Optional tools"
command -v mcopy >/dev/null && echo "mtools: ok (SD card files)" || echo "mtools: missing - install it to edit SD card images (apt install mtools)"
command -v ffmpeg >/dev/null && echo "ffmpeg: ok (video recording)" || echo "ffmpeg: missing - install it for video recording (apt install ffmpeg)"

IDF_VERSION="v5.5.4"      # the IDF inside Arduino-ESP32 3.3.8, validated by the engine
if [[ " $* " == *" --idf "* ]]; then
  step "ESP-IDF $IDF_VERSION (tools/esp-idf, toolchains in tools/espressif)"
  if [ ! -d tools/esp-idf ]; then
    git clone --depth 1 --branch "$IDF_VERSION" --recursive --shallow-submodules https://github.com/espressif/esp-idf.git tools/esp-idf
  fi
  (cd tools/esp-idf && IDF_TOOLS_PATH="$ROOT/tools/espressif" ./install.sh esp32s3,esp32,esp32c3)
fi

if [[ " $* " == *" --desktop "* ]]; then
  step "Application menu entry"
  mkdir -p "$HOME/.local/share/applications"
  sed "s|@ROOT@|$ROOT|g" tools/espsim.desktop > "$HOME/.local/share/applications/espsim.desktop"
  echo "added ~/.local/share/applications/espsim.desktop"
fi

step "Done"
echo "Start the app:        ./espsim.sh [project-dir]"
echo "MCP server (agents):  claude mcp add espsim -- $ROOT/espsim-mcp.sh"
