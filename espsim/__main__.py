import sys

USAGE = """espSim: ESP32 projects, simulated.

  espsim.sh [PROJECT]          the desktop app (PROJECT: a project or system folder, or its espsim.json)
  espsim.sh run PROJECT ...    a headless run for CI and scripts (espsim.sh run --help)
  espsim.sh doctor             check the installation
  espsim-mcp.sh                the MCP server for AI agents
  espsim.sh --version          the version

(On Windows: espsim.bat and espsim-mcp.bat.)"""

args = sys.argv[1:]
if args and args[0] in ("-h", "--help", "help"):
    print(USAGE)
    sys.exit(0)
if args and args[0] in ("-V", "--version", "version"):
    from . import __version__
    print(f"espSim {__version__}")
    sys.exit(0)

if args and args[0] == "doctor":                     # ./espsim.sh doctor: is the installation complete and current?
    from .doctor import main as doctor_main
    sys.exit(doctor_main())

if args and args[0] == "run":                        # headless: ./espsim.sh run PROJECT ... (no Qt needed)
    from .cli import main as cli_main
    sys.exit(cli_main())

if args and not args[0].startswith("-"):             # a project to open that is not there: say so, no empty window
    from pathlib import Path
    if not Path(args[0]).expanduser().exists():
        print(f"espSim: {args[0]} does not exist (open a project or system folder, or its espsim.json).\n\n{USAGE}",
              file=sys.stderr)
        sys.exit(2)

from .gui.app import main

sys.exit(main())
