"""Entry point of the desktop app: `python -m espsim [project-dir]`."""
from __future__ import annotations

import os
import sys
from pathlib import Path


def apply_palette(app) -> None:
    from PySide6.QtGui import QColor, QPalette
    app.setStyle("Fusion")
    # a fixed palette, independent of the desktop theme: the classic light one, or dark (View > Dark theme)
    from .common import is_dark
    pal = QPalette()
    light = ((QPalette.Window, "#efefeb"), (QPalette.Base, "#ffffff"), (QPalette.AlternateBase, "#f5f5f2"),
             (QPalette.Button, "#e8e8e4"), (QPalette.Text, "#1e1e1e"), (QPalette.WindowText, "#1e1e1e"),
             (QPalette.ButtonText, "#1e1e1e"), (QPalette.Highlight, "#2f6db5"), (QPalette.HighlightedText, "#ffffff"),
             (QPalette.ToolTipBase, "#ffffe0"), (QPalette.ToolTipText, "#1e1e1e"), (QPalette.PlaceholderText, "#8a8a8a"))
    dark = ((QPalette.Window, "#2b2d30"), (QPalette.Base, "#1e1f22"), (QPalette.AlternateBase, "#26282b"),
            (QPalette.Button, "#3a3d41"), (QPalette.Text, "#dcdcdc"), (QPalette.WindowText, "#dcdcdc"),
            (QPalette.ButtonText, "#dcdcdc"), (QPalette.Highlight, "#3d6fb0"), (QPalette.HighlightedText, "#ffffff"),
            (QPalette.ToolTipBase, "#3a3d41"), (QPalette.ToolTipText, "#dcdcdc"), (QPalette.PlaceholderText, "#7f7f7f"),
            (QPalette.Link, "#6ea8fe"))
    for role, c in (dark if is_dark() else light):
        pal.setColor(role, QColor(c))
    pal.setColor(QPalette.Disabled, QPalette.Text, QColor("#6a6a6a" if is_dark() else "#9a9a9a"))
    pal.setColor(QPalette.Disabled, QPalette.WindowText, QColor("#9a9a9a"))
    pal.setColor(QPalette.Disabled, QPalette.ButtonText, QColor("#9a9a9a"))
    app.setPalette(pal)


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv if argv is None else argv)
    os.environ.setdefault("QTWEBENGINE_CHROMIUM_FLAGS", "--disable-gpu-compositing")
    from PySide6.QtWidgets import QApplication

    app = QApplication(argv)
    app.setApplicationName("espSim")
    app.setOrganizationName("espsim")
    apply_palette(app)

    from .common import icon
    from .mainwindow import MainWindow
    app.setWindowIcon(icon("cpu", "#2f6b3a"))
    w = MainWindow()
    w.show()
    target = next((a for a in argv[1:] if not a.startswith("-")), None)
    if target and (Path(target) / "system.json").exists():
        w.open_system(target)
    elif target:
        w.open_project(target)
    elif w.settings.value("start_page", True, type=bool):
        from PySide6.QtCore import QTimer
        QTimer.singleShot(0, w.show_start_page)            # over the main window, once it is up
    else:
        last = w.settings.value("last_project")
        if last and (Path(last) / "espsim.json").exists():
            w.open_project(last)
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
