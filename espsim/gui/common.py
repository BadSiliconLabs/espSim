"""Shared GUI plumbing: icons, the event bridge from worker threads to Qt, background tasks."""
from __future__ import annotations

import traceback
from pathlib import Path
from typing import Any, Callable

from PySide6.QtCore import QObject, QRunnable, Qt, QThreadPool, Signal
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer

ICON_DIR = Path(__file__).parent / "icons"
_cache: dict[tuple, QIcon] = {}


# every pixel size the icons are shown at (16..48 px) on displays scaled 1x to 3x: Qt picks an exact match instead of
# scaling a bitmap, which blurs the thin outlines at 1.25x or 1.5x
ICON_PIXEL_SIZES = sorted({round(base * f) for base in (16, 20, 24, 32, 48) for f in (1, 1.25, 1.5, 1.75, 2, 2.5, 3)})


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
        text = f.read_text()
        normal = QSvgRenderer(text.replace("currentColor", color).encode())
        disabled = QSvgRenderer(text.replace("currentColor", "#a8a8a8").encode())   # for disabled actions
        for size in ICON_PIXEL_SIZES:
            for r, mode in ((normal, QIcon.Normal), (disabled, QIcon.Disabled)):
                pm = QPixmap(size, size)
                pm.fill(Qt.transparent)
                p = QPainter(pm)
                p.setRenderHint(QPainter.Antialiasing)
                r.render(p)
                p.end()
                ic.addPixmap(pm, mode)
    _cache[key] = ic
    return ic


class Bridge(QObject):
    """Workspace events arrive on any thread; this re-emits them on the GUI thread."""
    event = Signal(str, object)

    def __call__(self, kind: str, payload: Any) -> None:
        # high-rate simulation traffic is polled by timers instead of signalled one by one
        if kind == "sim" and isinstance(payload, tuple) and payload[0] in ("stat", "display", "parts", "edges", "serial", "uart", "uart_raw", "air"):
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


# ---------------------------------------------------------------- the mouse wheel over value widgets
# The wheel changes a combo box, spin box or slider only when it has keyboard focus (was clicked); otherwise the event
# goes to the scroll area around it, so scrolling the Properties panel doesn't rewire a part or change a value on the
# way. The filter sits on those widgets only: an application-wide Python event filter sees every event of every
# object (Qt WebEngine's internals, objects being built or destroyed), and PySide6 can crash wrapping one of them.
_wheel_guard = None


def guard_wheel(root) -> None:
    """Put the wheel guard on every combo box, spin box and slider inside `root` (call after building it)."""
    global _wheel_guard
    from PySide6.QtCore import QEvent, QObject, Qt
    from PySide6.QtWidgets import QAbstractScrollArea, QAbstractSpinBox, QComboBox, QSlider

    if _wheel_guard is None:
        class WheelGuard(QObject):
            def eventFilter(self, obj, ev):
                if ev.type() == QEvent.Wheel and isinstance(obj, (QComboBox, QAbstractSpinBox, QSlider)):
                    if not obj.hasFocus():
                        w = obj.parentWidget()                    # let the scroll area around it scroll
                        while w is not None and not isinstance(w, QAbstractScrollArea):
                            w = w.parentWidget()
                        if w is not None:
                            bar = w.verticalScrollBar()
                            bar.setValue(bar.value() - ev.angleDelta().y() // 120 * bar.singleStep() * 3)
                        return True
                return False
        from PySide6.QtWidgets import QApplication
        _wheel_guard = WheelGuard(QApplication.instance())
    for cls in (QComboBox, QAbstractSpinBox, QSlider):
        for w in root.findChildren(cls):
            if w.focusPolicy() == Qt.WheelFocus:
                w.setFocusPolicy(Qt.StrongFocus)
            w.installEventFilter(_wheel_guard)

