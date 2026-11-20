#!/usr/bin/env bash
# The espSim MCP server (stdio). Register it with:  claude mcp add espsim -- /path/to/espsim-mcp.sh
here="$(cd "$(dirname "$(readlink -f "$0")")" && pwd)"
cd "$here" && exec "$here/.venv/bin/python" -m espsim.mcp_server "$@"
