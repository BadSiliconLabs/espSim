"""Integrated browser (Chromium through Qt WebEngine): the firmware's own web server through the
simulation's port forwards, the engine's page, or any URL. DevTools are one click away."""
from __future__ import annotations

from PySide6.QtCore import QUrl
from PySide6.QtWidgets import QComboBox, QHBoxLayout, QLabel, QLineEdit, QSplitter, QToolBar, QVBoxLayout, QWidget

from .common import icon

try:
    from PySide6.QtWebEngineWidgets import QWebEngineView
    HAVE_WEB = True
except Exception:  # pragma: no cover
    HAVE_WEB = False


class BrowserView(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        tb = QToolBar()
        self.url = QLineEdit()
        self.url.setPlaceholderText("http://localhost:8080/")
        self.url.returnPressed.connect(lambda: self.go(self.url.text()))
        self.quick = QComboBox()
        self.quick.setMinimumWidth(220)
        self.quick.setToolTip("Pages of the running simulation")
        self.quick.activated.connect(lambda i: self.quick.itemData(i) and self.go(self.quick.itemData(i)))
        if not HAVE_WEB:
            v.addWidget(QLabel("Qt WebEngine is not available in this PySide6 install."))
            self.view = None
            return
        self.view = QWebEngineView()
        tb.addAction(icon("arrow-left"), "Back").triggered.connect(self.view.back)
        tb.addAction(icon("arrow-right"), "Forward").triggered.connect(self.view.forward)
        tb.addAction(icon("refresh"), "Reload").triggered.connect(self.view.reload)
        tb.addWidget(self.url)
        tb.addWidget(self.quick)
        tb.addAction(icon("bug"), "DevTools").triggered.connect(self.toggle_devtools)
        v.addWidget(tb)
        self.split = QSplitter()
        self.split.addWidget(self.view)
        self.devtools = None
        v.addWidget(self.split)
        self.view.urlChanged.connect(lambda u: self.url.setText(u.toString()))
        self.view.setHtml("<html><body style='font-family: sans-serif; color: #444; padding: 24px'>"
                          "<h3>Browser</h3><p>Start a simulation whose firmware runs a web server and add a port forward "
                          "(Board settings: <code>8080:80</code>); its pages appear in the list above.</p>"
                          "<p>The engine's own board page is listed there too.</p></body></html>")

    def go(self, url: str) -> None:
        if not self.view:
            return
        if "://" not in url:
            url = "http://" + url
        self.view.setUrl(QUrl(url))

    def set_targets(self, hostfwd: list[str], engine_port: int | None) -> None:
        self.quick.clear()
        self.quick.addItem("Simulation pages...", None)
        for f in hostfwd:
            host, _, guest = str(f).partition(":")
            self.quick.addItem(f"Firmware port {guest or host}  (localhost:{host})", f"http://127.0.0.1:{host}/")
        if engine_port:
            self.quick.addItem(f"Engine board page (:{engine_port})", f"http://127.0.0.1:{engine_port}/")

    def toggle_devtools(self) -> None:
        if not self.view:
            return
        if self.devtools is None:
            self.devtools = QWebEngineView()
            self.view.page().setDevToolsPage(self.devtools.page())
            self.split.addWidget(self.devtools)
            self.split.setSizes([700, 500])
        else:
            self.devtools.setVisible(not self.devtools.isVisible())
