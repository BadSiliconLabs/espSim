import sys

if len(sys.argv) > 1 and sys.argv[1] == "doctor":     # ./espsim.sh doctor: is the installation complete and current?
    from .doctor import main as doctor_main
    sys.exit(doctor_main())

if len(sys.argv) > 1 and sys.argv[1] == "run":        # headless: ./espsim.sh run PROJECT ... (no Qt needed)
    from .cli import main as cli_main
    sys.exit(cli_main())

from .gui.app import main

sys.exit(main())
