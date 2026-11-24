"""Code editing: one tab per file, line numbers, C/C++ highlighting, build diagnostics on the
lines they belong to, find, and reload when a file changes on disk (an agent's edit)."""
from __future__ import annotations

import re
from pathlib import Path

from PySide6.QtCore import QRect, QRegularExpression, QSize, Qt, Signal
from PySide6.QtGui import (QColor, QFont, QFontDatabase, QKeySequence, QPainter, QShortcut, QSyntaxHighlighter,
                           QTextCharFormat, QTextCursor, QTextFormat)
from PySide6.QtWidgets import (QHBoxLayout, QLabel, QLineEdit, QMessageBox, QPlainTextEdit, QPushButton, QTabWidget,
                               QTextEdit, QVBoxLayout, QWidget)

from .. import paths
from .common import MONO, icon

KEYWORDS = ("auto break case char const continue default do double else enum extern float for goto if inline int long "
            "register return short signed sizeof static struct switch typedef union unsigned void volatile while bool true "
            "false class public private protected virtual template typename namespace using new delete this nullptr "
            "constexpr override uint8_t uint16_t uint32_t uint64_t int8_t int16_t int32_t int64_t size_t String byte "
            "boolean HIGH LOW INPUT OUTPUT INPUT_PULLUP INPUT_PULLDOWN").split()


def _fmt(color: str, bold=False, italic=False) -> QTextCharFormat:
    f = QTextCharFormat()
    f.setForeground(QColor(color))
    if bold:
        f.setFontWeight(QFont.Bold)
    f.setFontItalic(italic)
    return f


class CppHighlighter(QSyntaxHighlighter):
    def __init__(self, doc):
        super().__init__(doc)
        from .common import tone
        self.rules = [(QRegularExpression(r"\b(" + "|".join(KEYWORDS) + r")\b"), _fmt(tone("#0b3d91", "#7aa2f7"), bold=True)),
                      (QRegularExpression(r"^\s*#\s*\w+.*$"), _fmt(tone("#7a4a00", "#e0af68"))),
                      (QRegularExpression(r"\b0x[0-9A-Fa-f]+\b|\b\d+(\.\d+)?[fFuUlL]*\b"), _fmt(tone("#8a1f8a", "#c792ea"))),
                      (QRegularExpression(r"\"(\\.|[^\"\\])*\"|'(\\.|[^'\\])'"), _fmt(tone("#1d7a1d", "#9ece6a"))),
                      (QRegularExpression(r"\b[A-Za-z_]\w*(?=\s*\()"), _fmt(tone("#004c66", "#7dcfff"))),
                      (QRegularExpression(r"//[^\n]*"), _fmt(tone("#7a7a7a", "#7f8490"), italic=True))]
        self.comment = _fmt(tone("#7a7a7a", "#7f8490"), italic=True)

    def highlightBlock(self, text: str) -> None:
        for rx, f in self.rules:
            it = rx.globalMatch(text)
            while it.hasNext():
                m = it.next()
                self.setFormat(m.capturedStart(), m.capturedLength(), f)
        # block comments
        self.setCurrentBlockState(0)
        start = 0 if self.previousBlockState() == 1 else text.find("/*")
        while start >= 0:
            end = text.find("*/", start + 2 if self.previousBlockState() != 1 or start else start)
            if end < 0:
                self.setCurrentBlockState(1)
                self.setFormat(start, len(text) - start, self.comment)
                break
            self.setFormat(start, end - start + 2, self.comment)
            start = text.find("/*", end + 2)


class _Gutter(QWidget):
    def __init__(self, ed: "CodeEdit"):
        super().__init__(ed)
        self.ed = ed

    def sizeHint(self) -> QSize:
        return QSize(self.ed.gutter_width(), 0)

    def paintEvent(self, e) -> None:
        self.ed.paint_gutter(e)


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
        self.diags: dict[int, tuple[str, str]] = {}
        self.blockCountChanged.connect(lambda _: self.setViewportMargins(self.gutter_width(), 0, 0, 0))
        self.updateRequest.connect(self._upd)
        self.cursorPositionChanged.connect(self._highlight)
        self.setViewportMargins(self.gutter_width(), 0, 0, 0)
        if path.suffix in (".ino", ".cpp", ".c", ".h", ".hpp"):
            self.hl = CppHighlighter(self.document())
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
        return 14 + self.fontMetrics().horizontalAdvance("9") * max(3, len(str(self.blockCount())))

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
