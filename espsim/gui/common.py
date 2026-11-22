"""Shared GUI plumbing: icons, the event bridge from worker threads to Qt, background tasks."""
from __future__ import annotations

import traceback
from pathlib import Path
from typing import Any, Callable

from PySide6.QtCore import QObject, QRunnable, QSize, Qt, QThreadPool, Signal
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer

ICON_DIR = Path(__file__).parent / "icons"
_cache: dict[tuple, QIcon] = {}


def icon(name: str, color: str | None = None) -> QIcon:
    """A Tabler outline icon tinted with `color` (the SVGs draw with currentColor); by default the theme's text colour."""
    if color is None:
        color = "#d0d0d0" if is_dark() else "#2b2b2b"
    key = (name, color)
    if key in _cache:
        return _cache[key]
    f = ICON_DIR / f"{name}.svg"
    ic = QIcon()
    if f.exists():
        svg = f.read_text().replace("currentColor", color).encode()
        r = QSvgRenderer(svg)
        for s in (16, 20, 24, 32, 48):
            pm = QPixmap(s, s)
            pm.fill(Qt.transparent)
            p = QPainter(pm)
            r.render(p)
            p.end()
            ic.addPixmap(pm)
        # a lighter copy for disabled actions
        for s in (16, 20, 24, 32):
            pm = QPixmap(s, s)
            pm.fill(Qt.transparent)
            p = QPainter(pm)
            QSvgRenderer(f.read_text().replace("currentColor", "#a8a8a8").encode()).render(p)
            p.end()
            ic.addPixmap(pm, QIcon.Disabled)
    _cache[key] = ic
    return ic


class Bridge(QObject):
    """Workspace events arrive on any thread; this re-emits them on the GUI thread."""
    event = Signal(str, object)

    def __call__(self, kind: str, payload: Any) -> None:
        # high-rate simulation traffic is polled by timers instead of signalled one by one
        if kind == "sim" and isinstance(payload, tuple) and payload[0] in ("stat", "display", "parts", "edges", "serial"):
            return
        self.event.emit(kind, payload)


class _TaskSignals(QObject):
    done = Signal(object)
    failed = Signal(str)


class _Task(QRunnable):
    def __init__(self, fn: Callable[[], Any]):
        super().__init__()
        self.fn = fn
        self.signals = _TaskSignals()
        self.setAutoDelete(True)

    def run(self) -> None:
        try:
            res = self.fn()
        except Exception as e:
            msg = str(e) or type(e).__name__
            if type(e).__name__ not in ("WorkspaceError", "ValueError", "KeyError", "FileNotFoundError", "FileExistsError", "RuntimeError"):
                msg += "\n\n" + traceback.format_exc()
            self.signals.failed.emit(msg)
            return
        self.signals.done.emit(res)


_alive: set = set()


def run_async(fn: Callable[[], Any], on_done: Callable[[Any], None] | None = None,
              on_error: Callable[[str], None] | None = None) -> None:
    """Run `fn` on the thread pool; callbacks run on the GUI thread."""
    t = _Task(fn)
    sig = t.signals
    _alive.add(sig)
    if on_done:
        sig.done.connect(on_done)
    if on_error:
        sig.failed.connect(on_error)
    sig.done.connect(lambda *_: _alive.discard(sig))
    sig.failed.connect(lambda *_: _alive.discard(sig))
    QThreadPool.globalInstance().start(t)


ROLE_COLORS = {"out": QColor("#2f6db5"), "in": QColor("#2e8b57"), "analog": QColor("#b5762f"), "bus": QColor("#8a3fb5")}
MONO = "DejaVu Sans Mono"


def is_dark() -> bool:
    """The app runs with the dark theme (View > Dark theme; chosen at start-up)."""
    from PySide6.QtCore import QSettings
    return QSettings("espsim", "espsim").value("theme", "light") == "dark"


def tone(light: str, dark: str) -> str:
    """A colour for the current theme."""
    return dark if is_dark() else light
