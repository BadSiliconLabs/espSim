"""Entry point of the desktop app: `python -m espsim [project-dir]`."""
from __future__ import annotations

import os
import sys
from pathlib import Path


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv if argv is None else argv)
    os.environ.setdefault("QTWEBENGINE_CHROMIUM_FLAGS", "--disable-gpu-compositing")
    from PySide6.QtGui import QColor, QPalette
    from PySide6.QtWidgets import QApplication

    app = QApplication(argv)
    app.setApplicationName("espSim")
    app.setOrganizationName("espsim")
    app.setStyle("Fusion")
    # a fixed light palette: the classic look, independent of the desktop theme
    pal = QPalette()
    for role, c in ((QPalette.Window, "#efefeb"), (QPalette.Base, "#ffffff"), (QPalette.AlternateBase, "#f5f5f2"),
                    (QPalette.Button, "#e8e8e4"), (QPalette.Text, "#1e1e1e"), (QPalette.WindowText, "#1e1e1e"),
                    (QPalette.ButtonText, "#1e1e1e"), (QPalette.Highlight, "#2f6db5"), (QPalette.HighlightedText, "#ffffff"),
                    (QPalette.ToolTipBase, "#ffffe0"), (QPalette.ToolTipText, "#1e1e1e"), (QPalette.PlaceholderText, "#8a8a8a")):
        pal.setColor(role, QColor(c))
    pal.setColor(QPalette.Disabled, QPalette.Text, QColor("#9a9a9a"))
    pal.setColor(QPalette.Disabled, QPalette.WindowText, QColor("#9a9a9a"))
    pal.setColor(QPalette.Disabled, QPalette.ButtonText, QColor("#9a9a9a"))
    app.setPalette(pal)

    from .common import icon
    from .mainwindow import MainWindow
    app.setWindowIcon(icon("cpu", "#2f6b3a"))
    w = MainWindow()
    w.show()
    target = next((a for a in argv[1:] if not a.startswith("-")), None)
    if target is None:
        last = w.settings.value("last_project")
        if last and (Path(last) / "espsim.json").exists():
            target = last
    if target:
        w.open_project(target)
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
