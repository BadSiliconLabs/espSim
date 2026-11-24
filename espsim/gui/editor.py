"""Code editing: one tab per file, line numbers, syntax highlighting (syntax.py), build diagnostics on the
lines they belong to, find, and reload when a file changes on disk (an agent's edit). For the debugger: a click in
the gutter sets or clears a breakpoint (a red dot), and the line the firmware stopped at has an arrow."""
from __future__ import annotations

import re
from pathlib import Path

from PySide6.QtCore import QRect, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFontDatabase, QKeySequence, QPainter, QShortcut, QTextCharFormat, QTextCursor, QTextFormat
from PySide6.QtWidgets import (QHBoxLayout, QLabel, QLineEdit, QMessageBox, QPlainTextEdit, QPushButton, QTabWidget,
                               QTextEdit, QVBoxLayout, QWidget)

from .. import paths
from .common import MONO, icon

class _Gutter(QWidget):
    def __init__(self, ed: "CodeEdit"):
        super().__init__(ed)
        self.ed = ed

    def sizeHint(self) -> QSize:
        return QSize(self.ed.gutter_width(), 0)

    def paintEvent(self, e) -> None:
        self.ed.paint_gutter(e)

    def mousePressEvent(self, e) -> None:
        if e.button() == Qt.LeftButton:
            from PySide6.QtCore import QPoint
            c = self.ed.cursorForPosition(QPoint(0, int(e.position().y())))     # the gutter and the text share y
            self.ed.toggle_breakpoint(c.blockNumber() + 1)


class CodeEdit(QPlainTextEdit):
    def __init__(self, path: Path):
        super().__init__()
        self.path = path
        f = QFontDatabase.systemFont(QFontDatabase.FixedFont)
        f.setFamily(MONO)
        f.setPointSize(10)
        self.setFont(f)
        self.setLineWrapMode(QPlainTextEdit.NoWrap)
        self.setTabStopDistance(self.fontMetrics().horizontalAdvance(" ") * 2)
        self.gutter = _Gutter(self)
        self.gutter.setToolTip("Click to set or clear a breakpoint")
        self.diags: dict[int, tuple[str, str]] = {}
        self.breakpoints: set[int] = set()
        self.exec_line: int | None = None
        self.on_breakpoint = lambda line, on: None          # set by EditorTabs
        self.blockCountChanged.connect(lambda _: self.setViewportMargins(self.gutter_width(), 0, 0, 0))
        self.updateRequest.connect(self._upd)
        self.cursorPositionChanged.connect(self._highlight)
        self.setViewportMargins(self.gutter_width(), 0, 0, 0)
        from .syntax import Highlighter, lang_for
        lang = lang_for(path)                      # C/C++, Lua, Python, JSON, CMake, Kconfig, shell, YAML...
        if lang:
            self.hl = Highlighter(self.document(), lang)
        self.load()

    def load(self) -> None:
        try:
            text = self.path.read_text(errors="replace")
        except OSError:
            text = ""
        sb = self.verticalScrollBar().value()
        self.setPlainText(text)
        self.document().setModified(False)
        self.verticalScrollBar().setValue(sb)

    def save(self) -> None:
        paths.atomic_write(self.path, self.toPlainText())
        self.document().setModified(False)

    def gutter_width(self) -> int:
        return 30 + self.fontMetrics().horizontalAdvance("9") * max(3, len(str(self.blockCount())))

    def toggle_breakpoint(self, line: int) -> None:
        on = line not in self.breakpoints
        (self.breakpoints.add if on else self.breakpoints.discard)(line)
        self.gutter.update()
        self.on_breakpoint(line, on)

    def set_breakpoints(self, lines) -> None:
        self.breakpoints = set(lines)
        self.gutter.update()

    def set_exec_line(self, line: int | None) -> None:
        """Where the firmware is stopped (an arrow and a highlight), or None."""
        self.exec_line = line
        self._highlight()
        self.gutter.update()

    def resizeEvent(self, e) -> None:
        super().resizeEvent(e)
        cr = self.contentsRect()
        self.gutter.setGeometry(QRect(cr.left(), cr.top(), self.gutter_width(), cr.height()))

    def _upd(self, rect, dy) -> None:
        if dy:
            self.gutter.scroll(0, dy)
        else:
            self.gutter.update(0, rect.y(), self.gutter.width(), rect.height())

    def paint_gutter(self, e) -> None:
        p = QPainter(self.gutter)
        from .common import tone
        p.fillRect(e.rect(), QColor(tone("#f0f0ec", "#26282b")))
        block = self.firstVisibleBlock()
        n = block.blockNumber()
        top = round(self.blockBoundingGeometry(block).translated(self.contentOffset()).top())
        h = round(self.blockBoundingRect(block).height())
        while block.isValid() and top <= e.rect().bottom():
            if block.isVisible():
                line = n + 1
                if line in self.diags:
                    p.fillRect(0, top, self.gutter.width(), h, QColor(tone("#f4c7c3", "#5a2a2a")) if self.diags[line][0] == "error" else QColor(tone("#f7e3b0", "#5a4a20")))
                cov = getattr(self, "cov_ran", {})
                if line in cov:                                           # line coverage: ran / has code, never ran
                    p.fillRect(0, top, 4, h, QColor(tone("#3a9a4a", "#4fb85f")))
                elif line in getattr(self, "cov_never", ()):
                    p.fillRect(0, top, 4, h, QColor(tone("#d08a8a", "#8a4a4a")))
                if line in self.breakpoints:                              # a breakpoint: a red dot
                    p.setRenderHint(QPainter.Antialiasing)
                    p.setPen(Qt.NoPen)
                    p.setBrush(QColor("#d63031"))
                    r = min(h, 14) - 4
                    p.drawEllipse(3, top + (h - r) // 2, r, r)
                if line == self.exec_line:                                # where it stopped: an arrow
                    p.setRenderHint(QPainter.Antialiasing)
                    p.setPen(Qt.NoPen)
                    p.setBrush(QColor("#f5b700"))
                    y = top + h / 2
                    from PySide6.QtCore import QPointF
                    from PySide6.QtGui import QPolygonF
                    x0 = 14 if line in self.breakpoints else 4            # beside the breakpoint's dot, not over it
                    p.drawPolygon(QPolygonF([QPointF(x0, y - 4), QPointF(x0 + 6, y - 4), QPointF(x0 + 11, y), QPointF(x0 + 6, y + 4), QPointF(x0, y + 4)]))
                p.setPen(QColor("#888"))
                p.drawText(0, top, self.gutter.width() - 6, h, Qt.AlignRight, str(line))
            block = block.next()
            top += h
            n += 1

    def set_coverage(self, ran: dict, never) -> None:
        """Line coverage marks in the gutter ({line: runs} that ran; lines with code that never ran)."""
        self.cov_ran, self.cov_never = dict(ran), set(never)
        self.gutter.update()

    def coverage_tip(self, line: int) -> str:
        if line in getattr(self, "cov_ran", {}):
            return f"ran {self.cov_ran[line]:,} time(s)"
        return "never ran" if line in getattr(self, "cov_never", ()) else ""

    def set_diagnostics(self, diags: list[dict]) -> None:
        self.diags = {}
        for d in diags:
            if self.diags.get(d["line"], ("",))[0] != "error":
                self.diags[d["line"]] = (d["level"], d["message"])
        self._highlight()
        self.gutter.update()

    def _highlight(self) -> None:
        sels = []
        cur = QTextEdit.ExtraSelection()
        from .common import tone
        cur.format.setBackground(QColor(tone("#f4f4ff", "#2c313a")))
        cur.format.setProperty(QTextFormat.FullWidthSelection, True)
        cur.cursor = self.textCursor()
        cur.cursor.clearSelection()
        sels.append(cur)
        if self.exec_line:
            ex = QTextEdit.ExtraSelection()
            ex.format.setBackground(QColor(tone("#fff3b0", "#4a4220")))
            ex.format.setProperty(QTextFormat.FullWidthSelection, True)
            blk = self.document().findBlockByNumber(self.exec_line - 1)
            if blk.isValid():
                ex.cursor = QTextCursor(blk)
                sels.append(ex)
        for line, (level, _msg) in self.diags.items():
            s = QTextEdit.ExtraSelection()
            s.format.setUnderlineStyle(QTextCharFormat.WaveUnderline)
            s.format.setUnderlineColor(QColor("#d03030") if level == "error" else QColor("#c09000"))
            s.format.setProperty(QTextFormat.FullWidthSelection, True)
            blk = self.document().findBlockByNumber(line - 1)
            if blk.isValid():
                c = QTextCursor(blk)
                c.select(QTextCursor.LineUnderCursor)
                s.cursor = c
                sels.append(s)
        self.setExtraSelections(sels)

    def event(self, e):
        if e.type() == e.Type.ToolTip:
            c = self.cursorForPosition(e.pos())
            line = c.blockNumber() + 1
            tip = []
            if line in self.diags:
                tip.append(f"{self.diags[line][0]}: {self.diags[line][1]}")
            if self.coverage_tip(line):
                tip.append(f"line {line} {self.coverage_tip(line)}")
            if tip:
                from PySide6.QtWidgets import QToolTip
                QToolTip.showText(e.globalPos(), "\n".join(tip))
                return True
        return super().event(e)

    def goto(self, line: int, col: int = 0) -> None:
        blk = self.document().findBlockByNumber(max(0, line - 1))
        c = QTextCursor(blk)
        c.movePosition(QTextCursor.Right, n=max(0, col - 1))
        self.setTextCursor(c)
        self.centerCursor()
        self.setFocus()

    def keyPressEvent(self, e) -> None:
        # keep the indentation of the previous line on Enter
        if e.key() in (Qt.Key_Return, Qt.Key_Enter):
            line = self.textCursor().block().text()
            indent = re.match(r"\s*", line).group(0)
            if line.rstrip().endswith("{"):
                indent += "  "
            super().keyPressEvent(e)
            self.insertPlainText(indent)
            return
        if e.key() == Qt.Key_Tab:
            self.insertPlainText("  ")
            return
        super().keyPressEvent(e)


class EditorTabs(QWidget):
    saved = Signal(str)
    breakpointToggled = Signal(str, int, bool)        # file, line, set

    def __init__(self, parent=None):
        super().__init__(parent)
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        self.banner = QLabel()
        self.banner.setStyleSheet("background: #fff4c4; padding: 4px; border-bottom: 1px solid #d8c070")
        self.banner.hide()
        v.addWidget(self.banner)
        self.tabs = QTabWidget()
        self.tabs.setTabsClosable(True)
        self.tabs.setDocumentMode(True)
        self.tabs.tabCloseRequested.connect(self.close_tab)
        v.addWidget(self.tabs)
        self.find = QWidget()
        fl = QHBoxLayout(self.find)
        fl.setContentsMargins(4, 2, 4, 2)
        self.find_edit = QLineEdit()
        self.find_edit.setPlaceholderText("Find (Enter = next)")
        self.find_edit.returnPressed.connect(self.find_next)
        close = QPushButton(icon("x"), "")
        close.setFlat(True)
        close.clicked.connect(self.find.hide)
        fl.addWidget(QLabel("Find:"))
        fl.addWidget(self.find_edit)
        fl.addWidget(close)
        self.find.hide()
        v.addWidget(self.find)
        QShortcut(QKeySequence.Find, self, self.show_find)
        QShortcut(QKeySequence.Save, self, self.save_current)
        self.diags: list[dict] = []
        self.breakpoints: dict[str, set[int]] = {}     # resolved file path -> lines
        self.exec_at: tuple[str, int] | None = None

    def editors(self) -> list[CodeEdit]:
        return [self.tabs.widget(i) for i in range(self.tabs.count())]

    def open(self, path: Path, line: int | None = None) -> CodeEdit:
        path = Path(path).resolve()
        for i, ed in enumerate(self.editors()):
            if ed.path == path:
                self.tabs.setCurrentIndex(i)
                if line:
                    ed.goto(line)
                return ed
        ed = CodeEdit(path)
        ed.set_breakpoints(self.breakpoints.get(str(path), set()))
        if self.exec_at and self.exec_at[0] == str(path):
            ed.set_exec_line(self.exec_at[1])
        ed.on_breakpoint = lambda line, on, ed=ed: self._bp_toggled(ed, line, on)
        ed.document().modificationChanged.connect(lambda m, ed=ed: self._title(ed))
        i = self.tabs.addTab(ed, path.name)
        self.tabs.setTabToolTip(i, str(path))
        self.tabs.setCurrentIndex(i)
        ed.set_diagnostics([d for d in self.diags if Path(d["file"]).resolve() == path])
        self._apply_coverage(ed)
        if line:
            ed.goto(line)
        return ed

    def _title(self, ed: CodeEdit) -> None:
        i = self.tabs.indexOf(ed)
        if i >= 0:
            self.tabs.setTabText(i, ed.path.name + (" *" if ed.document().isModified() else ""))

    def close_tab(self, i: int) -> None:
        ed = self.tabs.widget(i)
        if ed.document().isModified():
            r = QMessageBox.question(self, "Unsaved changes", f"Save {ed.path.name}?",
                                     QMessageBox.Save | QMessageBox.Discard | QMessageBox.Cancel)
            if r == QMessageBox.Cancel:
                return
            if r == QMessageBox.Save:
                ed.save()
        self.tabs.removeTab(i)

    def _bp_toggled(self, ed, line: int, on: bool) -> None:
        lines = self.breakpoints.setdefault(str(ed.path), set())
        (lines.add if on else lines.discard)(line)
        if not lines:
            self.breakpoints.pop(str(ed.path), None)
        self.breakpointToggled.emit(str(ed.path), line, on)

    def set_all_breakpoints(self, bps: dict[str, set[int]]) -> None:
        self.breakpoints = {str(Path(f).resolve()): set(v) for f, v in bps.items() if v}
        for ed in self.editors():
            ed.set_breakpoints(self.breakpoints.get(str(ed.path), set()))

    def set_exec(self, file: str | None, line: int | None) -> None:
        """Mark where the firmware stopped (opening the file), or clear the mark (None)."""
        self.exec_at = (str(Path(file).resolve()), line) if file and line else None
        for ed in self.editors():
            ed.set_exec_line(line if self.exec_at and str(ed.path) == self.exec_at[0] else None)
        if self.exec_at and Path(self.exec_at[0]).exists():
            self.open(Path(self.exec_at[0]), line)

    def close_path(self, path: Path, ask: bool = True) -> bool:
        """Close the tab showing `path` (asking about unsaved changes when `ask`); False when the user cancelled."""
        path = Path(path).resolve()
        for i, ed in enumerate(self.editors()):
            if ed.path == path:
                if ask:
                    n = self.tabs.count()
                    self.close_tab(i)
                    return self.tabs.count() < n
                self.tabs.removeTab(i)
        return True

    def close_all(self) -> None:
        while self.tabs.count():
            self.tabs.removeTab(0)

    def save_current(self) -> None:
        ed = self.tabs.currentWidget()
        if ed:
            ed.save()
            self.saved.emit(str(ed.path))

    def save_all(self) -> int:
        n = 0
        for ed in self.editors():
            if ed.document().isModified():
                ed.save()
                n += 1
        return n

    def unsaved(self) -> list[CodeEdit]:
        return [e for e in self.editors() if e.document().isModified()]

    def file_changed_on_disk(self, path: str) -> None:
        p = Path(path).resolve()
        for ed in self.editors():
            if ed.path == p:
                if ed.document().isModified():
                    self.banner.setText(f"{p.name} changed on disk while you have unsaved edits. Save to keep yours, or close and reopen the tab to take the disk version.")
                    self.banner.show()
                else:
                    ed.load()
                    ed.set_diagnostics([d for d in self.diags if Path(d["file"]).resolve() == p])

    def set_coverage(self, cov: dict | None) -> None:
        """Line coverage for every open editor (None clears it); newly opened files get it too."""
        self.coverage = cov
        for ed in self.editors():
            self._apply_coverage(ed)

    def _apply_coverage(self, ed) -> None:
        cov = getattr(self, "coverage", None) or {"ran": {}, "never": {}}
        key = str(ed.path.resolve())
        ran = next((v for f, v in cov["ran"].items() if str(Path(f).resolve()) == key), {})
        never = next((v for f, v in cov["never"].items() if str(Path(f).resolve()) == key), [])
        ed.set_coverage({int(k): v for k, v in ran.items()}, never)

    def set_diagnostics(self, diags: list[dict]) -> None:
        self.diags = diags
        for ed in self.editors():
            ed.set_diagnostics([d for d in diags if Path(d["file"]).resolve() == ed.path])

    def show_find(self) -> None:
        self.find.show()
        self.find_edit.setFocus()
        self.find_edit.selectAll()

    def find_next(self) -> None:
        ed = self.tabs.currentWidget()
        if ed and self.find_edit.text():
            if not ed.find(self.find_edit.text()):
                c = ed.textCursor()
                c.movePosition(QTextCursor.Start)
                ed.setTextCursor(c)
                ed.find(self.find_edit.text())
