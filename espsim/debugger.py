"""The in-app debugger's engine: the toolchain's GDB in its machine interface (GDB/MI), connected to espSim's GDB server
(gdbserver.py, the engine's debug mode). Breakpoints by file and line, continue / pause / step over / step into /
step out, the call stack, the variables of a frame and expressions, all from the build's debug information, so it
knows the sketch's types and lines exactly as GDB does.

    d = Debugger(gdb, elf, port, on_event=print)
    d.start()                                  # connects; the firmware is paused
    d.set_breakpoint("/path/sketch.ino", 12)
    d.cont()                                   # on_event("stopped", {"reason", "file", "line", "func", ...})

Events (from a reader thread): "stopped" (dict: reason, file, line, func, frame), "running", "exited", "output"
(text GDB printed), "error" (text)."""
from __future__ import annotations

import queue
import subprocess
import threading
from pathlib import Path

# ------------------------------------------------------------------ the GDB/MI output syntax


def _parse_cstring(s: str, i: int) -> tuple[str, int]:
    assert s[i] == '"'
    out, i = [], i + 1
    esc = {"n": "\n", "t": "\t", "r": "\r", '"': '"', "\\": "\\", "'": "'", "a": "\a", "b": "\b", "f": "\f", "v": "\v"}
    while i < len(s):
        c = s[i]
        if c == "\\" and i + 1 < len(s):
            n = s[i + 1]
            if n in esc:
                out.append(esc[n])
                i += 2
                continue
            if n.isdigit():                                    # octal, e.g. \302\260 (UTF-8 bytes)
                j = i + 1
                while j < len(s) and j < i + 4 and s[j] in "01234567":
                    j += 1
                out.append(chr(int(s[i + 1:j], 8)))
                i = j
                continue
            out.append(n)
            i += 2
            continue
        if c == '"':
            text = "".join(out)
            try:                                               # octal escapes were bytes: put UTF-8 back together
                text = text.encode("latin-1").decode("utf-8")
            except (UnicodeEncodeError, UnicodeDecodeError):
                pass
            return text, i + 1
        out.append(c)
        i += 1
    raise ValueError("unterminated string")


def _parse_value(s: str, i: int):
    c = s[i]
    if c == '"':
        return _parse_cstring(s, i)
    if c == "{":
        return _parse_tuple(s, i)
    if c == "[":
        return _parse_list(s, i)
    raise ValueError(f"unexpected {c!r} at {i}")


def _parse_results(s: str, i: int, end: str) -> tuple[dict, int]:
    out: dict = {}
    while i < len(s) and s[i] != end:
        j = s.index("=", i)
        key = s[i:j]
        val, i = _parse_value(s, j + 1)
        if key in out:                                          # repeated keys (frame=..,frame=..): keep them all
            out[key] = out[key] + [val] if isinstance(out[key], list) and key.endswith("s") else [out[key], val]
        else:
            out[key] = val
        if i < len(s) and s[i] == ",":
            i += 1
    return out, i


def _parse_tuple(s: str, i: int) -> tuple[dict, int]:
    out, i = _parse_results(s, i + 1, "}")
    return out, i + 1


def _parse_list(s: str, i: int) -> tuple[list, int]:
    i += 1
    out = []
    while i < len(s) and s[i] != "]":
        if s[i] in '"{[':
            v, i = _parse_value(s, i)
            out.append(v)
        else:                                                   # a list of results: [frame={...},frame={...}]
            j = s.index("=", i)
            v, i = _parse_value(s, j + 1)
            out.append(v)
        if i < len(s) and s[i] == ",":
            i += 1
    return out, i + 1


def parse_line(line: str) -> tuple[str, int | None, str, dict | str]:
    """One line of GDB/MI output: (kind, token, class, results). kind: "result" (^), "exec" (*), "notify" (=),
    "status" (+), "console" (~), "target" (@), "log" (&), "prompt", "other"."""
    line = line.rstrip("\r\n")
    if line.strip() == "(gdb)":
        return "prompt", None, "", {}
    j = 0
    while j < len(line) and line[j].isdigit():
        j += 1
    token = int(line[:j]) if j else None
    rest = line[j:]
    if not rest:
        return "other", token, "", line
    kinds = {"^": "result", "*": "exec", "=": "notify", "+": "status", "~": "console", "@": "target", "&": "log"}
    k = kinds.get(rest[0])
    if k is None:
        return "other", token, "", line
    if k in ("console", "target", "log"):
        try:
            return k, token, "", _parse_cstring(rest, 1)[0]
        except (ValueError, IndexError):
            return k, token, "", rest[1:]
    cls, _, tail = rest[1:].partition(",")
    try:
        res = _parse_results(tail, 0, "\0")[0] if tail else {}
    except (ValueError, IndexError):
        res = {"raw": tail}
    return k, token, cls, res


def mi_quote(s: str) -> str:
    return '"' + str(s).replace("\\", "\\\\").replace('"', '\\"') + '"'


class DebuggerError(Exception):
    pass


class Debugger:
    def __init__(self, gdb: str, elf: str, port: int, on_event=None, source_map: dict | None = None,
                 rom_elf: str | None = None):
        self.gdb, self.elf, self.port = str(gdb), str(elf), int(port)
        self.rom_elf = str(rom_elf) if rom_elf else None
        self.on_event = on_event or (lambda kind, data: None)
        self.source_map = dict(source_map or {})
        self.proc: subprocess.Popen | None = None
        self._token = 0
        self._waiting: dict[int, queue.Queue] = {}
        self._lock = threading.Lock()
        self.state = "idle"                    # idle, stopped, running, exited
        self.frame: dict = {}
        self.breakpoints: dict[tuple[str, int], str] = {}     # (file, line) -> GDB's number
        self._attaching = False

    # ------------------------------------------------------------------ process and commands
    def start(self, timeout: float = 30.0) -> None:
        self.proc = subprocess.Popen([self.gdb, "-q", "-nx", "--interpreter=mi3", self.elf], stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1,
                                     encoding="utf-8", errors="replace")
        threading.Thread(target=self._read, daemon=True, name="gdb-mi").start()
        self.cmd("-gdb-set mi-async on")
        self.cmd("-gdb-set pagination off")
        self.cmd("-gdb-set print pretty off")
        self.cmd("-gdb-set confirm off")
        for a, b in self.source_map.items():
            self.cmd(f"-gdb-set substitute-path {mi_quote(a)} {mi_quote(b)}")
        if self.rom_elf:                        # the ROM's functions (soft float, memcpy...): step over them, unwind
            try:                                # out of them, as Espressif's own GDB setup does
                self.cmd(f'-interpreter-exec console {mi_quote("add-symbol-file " + self.rom_elf)}', timeout=30)
            except DebuggerError as e:
                self.on_event("output", f"ROM symbols not loaded: {e}\n")
        self._attaching = True                  # the connect's own stop is reported once, as "attached"
        self.cmd(f"-target-select remote localhost:{self.port}", timeout=timeout)
        import time
        end = time.time() + 2.0
        while self._attaching and time.time() < end:
            time.sleep(0.02)
        if self._attaching:                     # no *stopped record came: report the stop here
            self._attaching = False
            self.state = "stopped"
            self.frame = self._top_frame()
            self.on_event("stopped", {"reason": "attached", **self._where(self.frame)})

    def cmd(self, command: str, timeout: float = 10.0) -> dict:
        """Send one MI command and wait for its ^ result; DebuggerError on ^error or a timeout."""
        if not self.proc or self.proc.poll() is not None:
            raise DebuggerError("GDB is not running")
        with self._lock:
            self._token += 1
            tok = self._token
            q: queue.Queue = queue.Queue()
            self._waiting[tok] = q
            self.proc.stdin.write(f"{tok}{command}\n")
            self.proc.stdin.flush()
        try:
            cls, res = q.get(timeout=timeout)
        except queue.Empty:
            raise DebuggerError(f"GDB did not answer {command.split()[0]} in {timeout:.0f} s") from None
        finally:
            self._waiting.pop(tok, None)
        if cls == "error":
            raise DebuggerError(res.get("msg", str(res)) if isinstance(res, dict) else str(res))
        return res if isinstance(res, dict) else {}

    def _read(self) -> None:
        for line in self.proc.stdout:
            kind, tok, cls, res = parse_line(line)
            if kind == "result" and tok in self._waiting:
                self._waiting[tok].put((cls, res))
            elif kind == "exec":
                if cls == "running":
                    self.state = "running"
                    self.on_event("running", {})
                elif cls == "stopped":
                    reason = res.get("reason", "") if isinstance(res, dict) else ""
                    if reason.startswith("exited"):
                        self.state = "exited"
                        self.on_event("exited", res)
                        continue
                    self.state = "stopped"
                    self.frame = res.get("frame", {}) if isinstance(res, dict) else {}
                    if self._attaching:
                        self._attaching = False
                        reason = "attached"
                    info = {"reason": reason or "paused", **self._where(self.frame)}
                    if isinstance(res, dict) and res.get("bkptno"):
                        info["breakpoint"] = res["bkptno"]
                    self.on_event("stopped", info)
            elif kind in ("console", "target"):
                self.on_event("output", res)
            elif kind == "log" and isinstance(res, str) and res.strip():
                self.on_event("output", res)
        self.state = "exited"
        self.on_event("exited", {"reason": "gdb-exited"})

    def close(self) -> None:
        if self.proc and self.proc.poll() is None:
            try:
                if self.state == "running":
                    self.interrupt()
                self.cmd("-target-detach", timeout=3)
            except DebuggerError:
                pass
            try:
                self.proc.stdin.write("-gdb-exit\n")
                self.proc.stdin.flush()
                self.proc.wait(timeout=3)
            except Exception:
                self.proc.kill()
        self.proc = None
        self.state = "idle"

    # ------------------------------------------------------------------ where
    @staticmethod
    def _where(frame: dict) -> dict:
        f = frame or {}
        return {"file": f.get("fullname") or f.get("file"), "line": int(f["line"]) if f.get("line") else None,
                "func": f.get("func"), "addr": f.get("addr")}

    def _top_frame(self) -> dict:
        try:
            return self.cmd("-stack-info-frame").get("frame", {})
        except DebuggerError:
            return {}

    # ------------------------------------------------------------------ control
    def _exec(self, what: str) -> None:
        if self.state == "running":
            raise DebuggerError("the firmware is running: pause it first")
        self.cmd(what)

    def cont(self) -> None:
        self._exec("-exec-continue")

    def step_over(self) -> None:
        self._exec("-exec-next")

    def step_into(self) -> None:
        self._exec("-exec-step")

    def step_out(self) -> None:
        self._exec("-exec-finish")

    def interrupt(self) -> None:
        if self.state == "running":
            self.cmd("-exec-interrupt")

    # ------------------------------------------------------------------ breakpoints
    def set_breakpoint(self, file: str, line: int, condition: str | None = None) -> dict:
        loc = f"{file}:{int(line)}"
        cond = f"-c {mi_quote(condition)} " if condition else ""
        r = self.cmd(f"-break-insert {cond}{mi_quote(loc)}")
        b = r.get("bkpt", {})
        if isinstance(b, list):                                   # one per location (an inline function in two places)
            b = b[0]
        self.breakpoints[(str(file), int(line))] = b.get("number", "")
        return {"number": b.get("number"), "file": b.get("fullname") or b.get("file") or file,
                "line": int(b["line"]) if b.get("line") else int(line), "pending": "pending" in b}

    def clear_breakpoint(self, file: str, line: int) -> None:
        n = self.breakpoints.pop((str(file), int(line)), None)
        if n:
            self.cmd(f"-break-delete {n}")

    def watch(self, expr: str) -> dict:
        """A write watchpoint: stops when `expr` (a variable) changes."""
        return self.cmd(f"-break-watch {mi_quote(expr)}")

    # ------------------------------------------------------------------ inspection (stopped)
    def stack(self, limit: int = 32) -> list[dict]:
        r = self.cmd(f"-stack-list-frames 0 {limit - 1}")
        frames = r.get("stack", [])
        return [{"level": int(f.get("level", 0)), "func": f.get("func", "??"), "file": f.get("fullname") or f.get("file"),
                 "line": int(f["line"]) if f.get("line") else None, "addr": f.get("addr")} for f in frames]

    def variables(self, level: int = 0) -> list[dict]:
        """Arguments and locals of a frame: name, type, value (structs and arrays as GDB prints them)."""
        r = self.cmd(f"-stack-list-variables --thread 1 --frame {int(level)} --simple-values")
        out = []
        for v in r.get("variables", []):
            val = v.get("value")
            if val is None:                                        # a struct, array or class: ask for its text
                try:
                    val = self.cmd(f"-data-evaluate-expression --thread 1 --frame {int(level)} {mi_quote(v['name'])}").get("value")
                except DebuggerError as e:
                    val = f"<{e}>"
            out.append({"name": v.get("name"), "type": v.get("type", ""), "value": val, "arg": v.get("arg") == "1"})
        return out

    def evaluate(self, expr: str, level: int = 0) -> str:
        try:
            return self.cmd(f"-data-evaluate-expression --thread 1 --frame {int(level)} {mi_quote(expr)}").get("value", "")
        except DebuggerError as e:
            return f"<{e}>"

    def set_variable(self, expr: str, value: str) -> str:
        """Change a variable while stopped (expr = value); returns the new value."""
        self.cmd(f"-data-evaluate-expression {mi_quote(f'{expr} = {value}')}")
        return self.evaluate(expr)

