#!/usr/bin/env bash
# The espSim desktop app:  ./espsim.sh [project-dir]
# A headless run (CI, scripts):  ./espsim.sh run PROJECT [--expect REGEX]... [--timeout S]   (./espsim.sh run --help)
# Check the installation:  ./espsim.sh doctor
# Paths are taken from where you run it (no change of directory).
here="$(cd "$(dirname "$(readlink -f "$0")")" && pwd)"
export PYTHONPATH="$here${PYTHONPATH:+:$PYTHONPATH}"
exec "$here/.venv/bin/python" -m espsim "$@"
