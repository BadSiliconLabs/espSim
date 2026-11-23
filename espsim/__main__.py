import sys

if len(sys.argv) > 1 and sys.argv[1] == "run":        # headless: ./espsim.sh run PROJECT ... (no Qt needed)
    from .cli import main as cli_main
    sys.exit(cli_main())

from .gui.app import main

sys.exit(main())
