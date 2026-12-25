#!/usr/bin/env bash
# espSim in one go: the first run installs everything (system packages, Python, Rust,
# the simulation engine, arduino-cli and the ESP32 core, about 10 GB in all, inside this folder
# except the system packages; Rust gets its own copy in tools/rust, whatever the system has), then
# starts the espSim app on its start page (recent projects, the examples, a new project). espOS (examples/espos,
# a private git submodule) is fetched when the repository can reach it; espSim starts the same without it.
#
#   ./start.sh                 set up if needed, then the start page
#   ./start.sh PROJECT_DIR     start with that project (examples/kitchen_sink, ...)
#   ./start.sh --setup         run the setup again (updates), then start
#   ./start.sh --setup-only    only the setup
set -euo pipefail
ROOT="$(cd "$(dirname "$(readlink -f "$0")")" && pwd)"
cd "$ROOT"
MARK=".espsim-setup-done"
say() { printf '\n== %s\n' "$*"; }

SETUP=0; START=1; PROJECT=""
for a in "$@"; do
  case "$a" in
    --setup) SETUP=1 ;;
    --setup-only) SETUP=1; START=0 ;;
    -h|--help) sed -n '2,10p' "$ROOT/start.sh"; exit 0 ;;
    *) PROJECT="$a" ;;
  esac
done
[ -x .venv/bin/python ] && [ -x engine/esp32sim/target/release/esp32sim ] && [ -x tools/bin/arduino-cli ] \
  && [ -f tools/roms/esp32s3_rev0_rom.elf ] && [ -f "$MARK" ] || SETUP=1

if [ "$(id -u)" = 0 ]; then
  echo "Run this as your normal user, not root (it asks for sudo only to install system packages)."
  exit 1
fi

# ---------------------------------------------------------------- system packages
# the package names below are Debian's; other distributions call some of them differently
pkg_name() {   # pkg_name MANAGER DEBIAN-NAME -> that distribution's package(s)
  case "$1:$2" in
    dnf:python3-venv|zypper:python3-venv) echo python3 ;;
    pacman:python3|pacman:python3-venv) echo python ;;
    dnf:build-essential|zypper:build-essential) echo gcc gcc-c++ make ;;
    pacman:build-essential) echo base-devel ;;
    dnf:ffmpeg) echo ffmpeg-free ;;
    dnf:libxcb-cursor0|pacman:libxcb-cursor0) echo xcb-util-cursor ;;
    dnf:libgl1) echo mesa-libGL ;;      dnf:libegl1) echo mesa-libEGL ;;
    pacman:libgl1|pacman:libegl1) echo libglvnd ;;
    zypper:libgl1) echo Mesa-libGL1 ;;  zypper:libegl1) echo Mesa-libEGL1 ;;
    dnf:libxkbcommon-x11-0|pacman:libxkbcommon-x11-0) echo libxkbcommon-x11 ;;
    dnf:libfontconfig1|pacman:libfontconfig1|zypper:libfontconfig1) echo fontconfig ;;
    dnf:libdbus-1-3) echo dbus-libs ;;  pacman:libdbus-1-3) echo dbus ;;
    *) echo "$2" ;;
  esac
}

system_packages() {
  local missing=() optional=()
  command -v python3 >/dev/null || missing+=(python3)
  python3 -c 'import venv, ensurepip' 2>/dev/null || missing+=(python3-venv)
  command -v curl >/dev/null || missing+=(curl)
  command -v cc >/dev/null || missing+=(build-essential)
  command -v mcopy >/dev/null || missing+=(mtools)          # the SD card image
  command -v mkfs.fat >/dev/null || [ -x /sbin/mkfs.fat ] || [ -x /usr/sbin/mkfs.fat ] || missing+=(dosfstools)   # formats it
  command -v ffmpeg >/dev/null || optional+=(ffmpeg)        # video recording (optional)
  local lib pkg libs
  libs="$( (command -v ldconfig >/dev/null && ldconfig -p || /sbin/ldconfig -p) 2>/dev/null)"
  for lib in libxcb-cursor.so.0:libxcb-cursor0 libGL.so.1:libgl1 libEGL.so.1:libegl1 \
             libxkbcommon-x11.so.0:libxkbcommon-x11-0 libfontconfig.so.1:libfontconfig1 libdbus-1.so.3:libdbus-1-3; do
    pkg="${lib#*:}"; lib="${lib%%:*}"
    grep -q "$lib" <<<"$libs" || missing+=("$pkg")
  done
  [ ${#missing[@]} -eq 0 ] && [ ${#optional[@]} -eq 0 ] && { echo "all there"; return; }
  local mgr="" run="" install=""
  if command -v apt-get >/dev/null; then mgr=apt;    install="sudo apt-get install -y"
  elif command -v dnf >/dev/null;   then mgr=dnf;    install="sudo dnf install -y"
  elif command -v pacman >/dev/null; then mgr=pacman; install="sudo pacman -S --needed --noconfirm"
  elif command -v zypper >/dev/null; then mgr=zypper; install="sudo zypper --non-interactive install"
  fi
  [ "${ESPSIM_PKG_DRYRUN:-}" = 1 ] && run="echo would run:"     # tests: print the commands instead
  local names=() n
  for n in "${missing[@]}"; do names+=($(pkg_name "$mgr" "$n")); done
  names=($(printf '%s\n' "${names[@]}" | awk '!seen[$0]++'))
  if [ -z "$mgr" ]; then
    echo "Install these (or your distribution's equivalents) and run ./start.sh again: ${missing[*]} ${optional[*]}"
    exit 1
  fi
  if [ ${#names[@]} -gt 0 ]; then
    echo "missing: ${names[*]}; installing them with $mgr (sudo asks for your password)"
    [ "$mgr" = apt ] && $run sudo apt-get update -qq
    $run $install "${names[@]}" || { echo "could not install: ${names[*]}"; exit 1; }
  fi
  for n in "${optional[@]}"; do                              # optional: a failure only costs that feature
    $run $install $(pkg_name "$mgr" "$n") || echo "($n not installed: video recording stays off; on openSUSE it comes from Packman)"
  done
}

# ---------------------------------------------------------------- Rust
# The engine needs a recent stable Rust (distribution packages are often too old), so it gets its
# own, kept in tools/rust and used only here: the system's Rust, if any, is left alone.
rust_toolchain() {
  if [ ! -x "$CARGO_HOME/bin/cargo" ]; then
    curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh -s -- -y --profile minimal --default-toolchain stable --no-modify-path
  else
    rustup update stable --no-self-update
  fi
  rustc --version
}
export RUSTUP_HOME="$ROOT/tools/rust/rustup" CARGO_HOME="$ROOT/tools/rust/cargo"
export PATH="$CARGO_HOME/bin:$PATH"

if [ "$SETUP" = 1 ]; then
  say "System packages"
  system_packages
  if [ -x engine/prebuilt/esp32sim ] && [ "${ESPSIM_BUILD_ENGINE:-0}" != 1 ]; then
    say "The engine: prebuilt in this release (no Rust needed; ESPSIM_BUILD_ENGINE=1 builds it from source)"
  else
    say "Rust (stable, in tools/rust)"
    rust_toolchain
  fi
  say "espSim setup (a long first run: the ESP32 toolchain is several GB)"
  bash tools/setup.sh
  touch "$MARK"
elif [ tools/arduino-libraries.txt -nt "$MARK" ]; then
  # an update added Arduino libraries (a new part's): install them, not the whole setup again
  echo "Arduino libraries added in this version: installing them"
  grep -v "^#" tools/arduino-libraries.txt | tr "\n" "\0" \
    | xargs -0 tools/bin/arduino-cli --config-file tools/arduino-cli.yaml lib install --no-deps >/dev/null && touch "$MARK"
fi

[ "$START" = 1 ] || { echo; echo "Setup done. Start with ./start.sh"; exit 0; }

# After an update (a new package unpacked over this folder): rebuild what changed in the engine and bring the
# Python packages in line. Both are quick when nothing changed (cargo only rebuilds changed parts).
if [ "$SETUP" != 1 ]; then
  say "Updating the engine and Python packages (quick when nothing changed)"
  log="$(mktemp)"
  if [ -x engine/prebuilt/esp32sim ] && [ "${ESPSIM_BUILD_ENGINE:-0}" != 1 ]; then
    echo "(the release's prebuilt engine)"
  elif ! command -v cargo >/dev/null; then
    echo "(no cargo found: the engine is not rebuilt; ./start.sh --setup installs it)"
  elif ! (cd engine/esp32sim && cargo build --release -p esp32sim) >"$log" 2>&1; then
    tail -30 "$log"; rm -f "$log"
    echo "The engine build failed (above). ./start.sh --setup repairs the toolchain."
    exit 1
  fi
  grep -E '^\s*(Compiling esp32sim|Finished)' "$log" | tail -2; rm -f "$log"
  .venv/bin/python -m pip install -q --disable-pip-version-check -r requirements.txt \
    || echo "(could not update the Python packages; going on with the installed ones)"
fi

if [ -z "${DISPLAY:-}" ] && [ -z "${WAYLAND_DISPLAY:-}" ]; then
  echo "No graphical display found (DISPLAY / WAYLAND_DISPLAY): run this from a desktop session."
  exit 1
fi
# espOS is optional: fetch it when it is missing and reachable, never stop over it (no git, no access to the
# private repository, offline, or a release archive without the submodule)
if [ -f .gitmodules ] && [ ! -e examples/espos/sketch ] && [ ! -f .espsim-no-espos ] && command -v git >/dev/null 2>&1 \
   && git rev-parse --git-dir >/dev/null 2>&1; then
  say "Fetching espOS (examples/espos, optional)"
  if ! GIT_TERMINAL_PROMPT=0 GCM_INTERACTIVE=never timeout 120 git submodule update --init examples/espos >/dev/null 2>&1; then
    echo "(espOS is a separate project that is not public: not fetched. espSim works the same without it.)"
    touch .espsim-no-espos                    # not tried again; delete this file to try once more
  fi
fi
if [ -n "$PROJECT" ]; then
  say "Starting espSim with $PROJECT"
  echo "Press Run (F5): it builds the firmware first (a minute or two the first time)."
  exec ./espsim.sh "$PROJECT"
fi
say "Starting espSim (the start page: recent projects, the examples, a new project)"
exec ./espsim.sh
