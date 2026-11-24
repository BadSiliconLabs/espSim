"""Syntax highlighting for the editor: one scanner that knows each language's strings and comments, so keywords and
numbers are coloured only in code (a "//" inside a string stays a string). C/C++ and Arduino sketches, Lua (espOS
apps), Python, JSON, CMake, Kconfig / sdkconfig, shell, YAML, INI, CSV and Markdown."""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from PySide6.QtGui import QColor, QFont, QSyntaxHighlighter, QTextCharFormat

# ------------------------------------------------------------------ languages


@dataclass
class Lang:
    name: str
    keywords: frozenset = frozenset()
    builtins: frozenset = frozenset()                 # types, constants, standard functions
    line_comment: tuple = ()                          # e.g. ("//",) or ("--",) or ("#",)
    block_comment: tuple | None = None                # (start, end), e.g. ("/*", "*/")
    strings: tuple = ('"', "'")                       # one-line string quotes (backslash escapes)
    long_strings: tuple = ()                          # ((start, end), ...) that may span lines: Lua [[ ]], Python """
    preprocessor: bool = False                        # a line starting with # (C)
    calls: bool = True                                # name( as a function call
    ident: str = r"[A-Za-z_][A-Za-z0-9_]*"
    case_insensitive: bool = False
    extra: list = field(default_factory=list)          # [(regex, style)] on code


def _words(s: str) -> frozenset:
    return frozenset(s.split())


C_KEYWORDS = _words("auto break case const continue default do else enum extern for goto if inline register return "
                    "sizeof static struct switch typedef union volatile while class public private protected virtual "
                    "template typename namespace using new delete this nullptr constexpr override operator friend "
                    "try catch throw explicit mutable noexcept static_assert decltype true false")
C_TYPES = _words("void bool char short int long float double signed unsigned uint8_t uint16_t uint32_t uint64_t int8_t "
                 "int16_t int32_t int64_t size_t ssize_t String byte boolean word HIGH LOW INPUT OUTPUT INPUT_PULLUP "
                 "INPUT_PULLDOWN LED_BUILTIN Serial Serial1 Serial2 Wire SPI WiFi millis micros delay "
                 "delayMicroseconds pinMode digitalWrite digitalRead analogRead analogWrite setup loop")
LUA_KEYWORDS = _words("and break do else elseif end false for function goto if in local nil not or repeat return then "
                      "true until while")
LUA_BUILTINS = _words("print pairs ipairs type tostring tonumber string table math os io error assert pcall select "
                      "setmetatable getmetatable rawget rawset require next unpack utf8 coroutine "
                      # espOS's own modules (lua_apps.cpp)
                      "gfx key sys fs net mesh gps ble audio app ui")
PY_KEYWORDS = _words("False None True and as assert async await break class continue def del elif else except finally "
                     "for from global if import in is lambda nonlocal not or pass raise return try while with yield match case")
PY_BUILTINS = _words("print len range str int float list dict set tuple bool open isinstance super self cls enumerate zip "
                     "map filter sorted min max sum abs any all repr type object Exception")
CMAKE_KEYWORDS = _words("if elseif else endif foreach endforeach while endwhile function endfunction macro endmacro "
                        "return set unset option project cmake_minimum_required add_executable add_library "
                        "target_link_libraries target_include_directories target_compile_options include "
                        "idf_component_register list message file find_package")
SH_KEYWORDS = _words("if then else elif fi for while until do done case esac in function return local export source "
                     "exit set unset shift break continue")
SH_BUILTINS = _words("echo cd test printf read eval exec trap command sudo")
KCONFIG_KEYWORDS = _words("config menuconfig menu endmenu choice endchoice if endif bool tristate int hex string default "
                          "depends on select imply help prompt range source comment visible")
INI_LIKE = Lang("ini", line_comment=(";", "#"), strings=('"',), calls=False)

LANGS = {
    "cpp": Lang("cpp", C_KEYWORDS, C_TYPES, ("//",), ("/*", "*/"), preprocessor=True),
    "lua": Lang("lua", LUA_KEYWORDS, LUA_BUILTINS, ("--",), ("--[[", "]]"), long_strings=(("[[", "]]"),)),
    "python": Lang("python", PY_KEYWORDS, PY_BUILTINS, ("#",), None, long_strings=(('"""', '"""'), ("'''", "'''"))),
    "json": Lang("json", _words("true false null"), calls=False),
    "cmake": Lang("cmake", CMAKE_KEYWORDS, frozenset(), ("#",), None, strings=('"',), case_insensitive=True,
                  extra=[(r"\$\{[A-Za-z0-9_]+\}", "builtin")]),
    "shell": Lang("shell", SH_KEYWORDS, SH_BUILTINS, ("#",), None, calls=False,
                  extra=[(r"\$\{?[A-Za-z0-9_@#?]+\}?", "builtin")]),
    "kconfig": Lang("kconfig", KCONFIG_KEYWORDS, frozenset(), ("#",), None, strings=('"',), calls=False,
                    extra=[(r"\bCONFIG_[A-Z0-9_]+", "builtin")]),
    "yaml": Lang("yaml", _words("true false null yes no"), frozenset(), ("#",), None, calls=False,
                 extra=[(r"^\s*-?\s*[A-Za-z0-9_.-]+(?=\s*:)", "key")]),
    "ini": Lang("ini", frozenset(), frozenset(), (";", "#"), None, strings=('"',), calls=False,
                extra=[(r"^\s*\[[^\]]*\]", "keyword"), (r"^\s*[A-Za-z0-9_.-]+(?=\s*=)", "key")]),
    "csv": Lang("csv", calls=False, strings=('"',), extra=[(r",", "punct")]),
    "markdown": Lang("markdown", calls=False, strings=(),
                     extra=[(r"^#{1,6} .*$", "keyword"), (r"`[^`]*`", "string"), (r"\*\*[^*]+\*\*", "builtin"),
                            (r"^\s*([-*]|\d+\.) ", "number"), (r"\[[^\]]*\]\([^)]*\)", "call")]),
}


def lang_for(path) -> Lang | None:
    """The language of a file, by name or extension (None: plain text)."""
    from pathlib import Path
    p = Path(path)
    name, suf = p.name, p.suffix.lower()
    if name == "CMakeLists.txt" or suf == ".cmake":
        return LANGS["cmake"]
    if name.startswith(("Kconfig", "sdkconfig")):
        return LANGS["kconfig"]
    return LANGS.get({".ino": "cpp", ".cpp": "cpp", ".c": "cpp", ".h": "cpp", ".hpp": "cpp", ".cc": "cpp",
                      ".lua": "lua", ".py": "python", ".json": "json", ".sh": "shell", ".bash": "shell",
                      ".yml": "yaml", ".yaml": "yaml", ".ini": "ini", ".cfg": "ini", ".conf": "ini",
                      ".properties": "ini", ".csv": "csv", ".md": "markdown"}.get(suf, ""))


# ------------------------------------------------------------------ the scanner (no Qt: testable on its own)

NUMBER = re.compile(r"\b(0[xX][0-9A-Fa-f]+|0[bB][01]+|\d+\.?\d*([eE][-+]?\d+)?)[fFuUlL]*\b")


def scan(text: str, lang: Lang, state: int = 0) -> tuple[list[tuple[int, int, str]], int]:
    """(spans [(start, length, style)], the state at the end of the line). State 0: code; 1: inside the block
    comment; 2 + i: inside long string i (they continue on the next line)."""
    spans: list[tuple[int, int, str]] = []
    i, n = 0, len(text)
    code_start = 0

    def code(a: int, b: int) -> None:
        if b > a:
            _code(text, a, b, lang, spans)

    if state == 1 and lang.block_comment:
        end = text.find(lang.block_comment[1])
        if end < 0:
            return [(0, n, "comment")], 1
        spans.append((0, end + len(lang.block_comment[1]), "comment"))
        i = code_start = end + len(lang.block_comment[1])
    elif state >= 2 and lang.long_strings:
        close = lang.long_strings[state - 2][1]
        end = text.find(close)
        if end < 0:
            return [(0, n, "string")], state
        spans.append((0, end + len(close), "string"))
        i = code_start = end + len(close)
    if lang.preprocessor and text.lstrip().startswith("#") and code_start == 0:
        # a directive: the line is preprocessor, its strings and comments stay theirs
        j = text.find("//")
        spans.append((0, n if j < 0 else j, "preproc"))
        if j >= 0:
            spans.append((j, n - j, "comment"))
        return spans, 0
    while i < n:
        c = text[i]
        if lang.block_comment and text.startswith(lang.block_comment[0], i):
            code(code_start, i)
            end = text.find(lang.block_comment[1], i + len(lang.block_comment[0]))
            if end < 0:
                spans.append((i, n - i, "comment"))
                return spans, 1
            spans.append((i, end + len(lang.block_comment[1]) - i, "comment"))
            i = code_start = end + len(lang.block_comment[1])
            continue
        long_hit = next(((k, s, e) for k, (s, e) in enumerate(lang.long_strings) if text.startswith(s, i)), None)
        if long_hit:
            k, s, e = long_hit
            code(code_start, i)
            end = text.find(e, i + len(s))
            if end < 0:
                spans.append((i, n - i, "string"))
                return spans, 2 + k
            spans.append((i, end + len(e) - i, "string"))
            i = code_start = end + len(e)
            continue
        if any(text.startswith(lc, i) for lc in lang.line_comment):
            code(code_start, i)
            spans.append((i, n - i, "comment"))
            return spans, 0
        if c in lang.strings:
            code(code_start, i)
            j = i + 1
            while j < n and text[j] != c:
                j += 2 if text[j] == "\\" else 1
            j = min(j + 1, n)
            spans.append((i, j - i, "string"))
            i = code_start = j
            continue
        i += 1
    code(code_start, n)
    return spans, 0


def _code(text: str, a: int, b: int, lang: Lang, spans: list) -> None:
    seg = text[a:b]
    for m in NUMBER.finditer(seg):
        spans.append((a + m.start(), m.end() - m.start(), "number"))
    for m in re.finditer(lang.ident, seg):
        w = m.group(0)
        key = w.lower() if lang.case_insensitive else w
        if key in lang.keywords:
            spans.append((a + m.start(), len(w), "keyword"))
        elif key in lang.builtins:
            spans.append((a + m.start(), len(w), "builtin"))
        elif lang.calls and re.match(r"\s*\(", seg[m.end():]):
            spans.append((a + m.start(), len(w), "call"))
    for rx, style in lang.extra:
        for m in re.finditer(rx, seg):
            spans.append((a + m.start(), m.end() - m.start(), style))


# ------------------------------------------------------------------ Qt


def _fmt(color: str, bold=False, italic=False) -> QTextCharFormat:
    f = QTextCharFormat()
    f.setForeground(QColor(color))
    if bold:
        f.setFontWeight(QFont.Bold)
    f.setFontItalic(italic)
    return f


def styles() -> dict:
    from .common import tone
    return {"keyword": _fmt(tone("#0b3d91", "#7aa2f7"), bold=True), "builtin": _fmt(tone("#6a3d9a", "#bb9af7")),
            "preproc": _fmt(tone("#7a4a00", "#e0af68")), "number": _fmt(tone("#8a1f8a", "#c792ea")),
            "string": _fmt(tone("#1d7a1d", "#9ece6a")), "call": _fmt(tone("#004c66", "#7dcfff")),
            "comment": _fmt(tone("#7a7a7a", "#7f8490"), italic=True), "key": _fmt(tone("#8a3a00", "#ff9e64")),
            "punct": _fmt(tone("#999999", "#6a6a6a"))}


class Highlighter(QSyntaxHighlighter):
    def __init__(self, doc, lang: Lang):
        super().__init__(doc)
        self.lang = lang
        self.st = styles()

    def highlightBlock(self, text: str) -> None:
        spans, state = scan(text, self.lang, max(0, self.previousBlockState()))
        if self.lang.name == "json":                  # a string followed by ':' is a key
            for s, ln, style in list(spans):
                if style == "string" and text[s + ln:].lstrip().startswith(":"):
                    spans.append((s, ln, "key"))
        for s, ln, style in spans:
            self.setFormat(s, ln, self.st[style])
        self.setCurrentBlockState(state)
