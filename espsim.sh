#!/usr/bin/env bash
# Launch the espSim desktop app:  ./espsim.sh [project-dir]
here="$(cd "$(dirname "$(readlink -f "$0")")" && pwd)"
cd "$here" && exec "$here/.venv/bin/python" -m espsim "$@"
