"""The espSim desktop app (PySide6, classic widgets)."""
import os

# Chromium (the integrated browser) refuses to run its sandbox as root; that is how this
# environment runs, so disable it only then. Must be set before Qt WebEngine starts.
if hasattr(os, "geteuid") and os.geteuid() == 0:
    os.environ.setdefault("QTWEBENGINE_DISABLE_SANDBOX", "1")
    flags = os.environ.get("QTWEBENGINE_CHROMIUM_FLAGS", "")
    if "--no-sandbox" not in flags:
        os.environ["QTWEBENGINE_CHROMIUM_FLAGS"] = (flags + " --no-sandbox").strip()
