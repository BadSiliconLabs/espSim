"""Headless runs for CI and scripts:  ./espsim.sh run PROJECT [--expect REGEX]... [--fail REGEX]... [--timeout S]

Builds the project, runs it, prints the board's serial output as it comes, and stops as soon as every --expect has
matched (exit 0), a --fail pattern matches or the firmware crashes (exit 1, the crash decoded), or the timeout in
emulated seconds runs out with expectations still open (exit 1). A build that fails, or a simulation that can't
start, exits 2."""
from __future__ import annotations

import argparse
import re
import sys
import time
from pathlib import Path


def _junit(path: str, name: str, ok: bool, seconds: float, message: str, output: str) -> None:
    from xml.sax.saxutils import escape, quoteattr
    case = f'<testcase classname="espsim" name={quoteattr(name)} time="{seconds:.2f}">'
    if not ok:
        case += f'<failure message={quoteattr(message)}>{escape(message)}</failure>'
    case += f"<system-out>{escape(output[-200000:])}</system-out></testcase>"
    xml = (f'<?xml version="1.0" encoding="UTF-8"?>\n<testsuite name="espsim" tests="1" failures="{0 if ok else 1}" '
           f'time="{seconds:.2f}">{case}</testsuite>\n')
    Path(path).write_text(xml, encoding="utf-8")


def run(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="espsim.sh run", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("project", help="the project folder (with espsim.json)")
    ap.add_argument("--expect", action="append", default=[], metavar="REGEX",
                    help="must appear in the serial output (repeat for several; each once, in any order)")
    ap.add_argument("--fail", action="append", default=[], metavar="REGEX", help="fails the run if it appears")
    ap.add_argument("--timeout", type=float, default=30.0, metavar="S", help="emulated seconds to wait (default 30)")
    ap.add_argument("--no-build", action="store_true", help="use the last build instead of building")
    ap.add_argument("--allow-crash", action="store_true", help="a firmware crash does not fail the run")
    ap.add_argument("--junit", metavar="FILE", help="write a JUnit XML report (for CI)")
    ap.add_argument("--screenshot", metavar="FILE", help="save the board picture (PNG) at the end")
    ap.add_argument("--quiet", "-q", action="store_true", help="don't print the serial output")
    a = ap.parse_args(argv)

    from .system import is_system
    if is_system(a.project):
        return run_system(a)
    from .service import Workspace, WorkspaceError
    expects = [(e, re.compile(e)) for e in a.expect]
    fails = [(f, re.compile(f)) for f in a.fail]
    ws = Workspace(headless=True)
    t0 = time.time()
    out_text = ""
    name = Path(a.project).resolve().name

    def finish(code: int, message: str) -> int:
        took = time.time() - t0
        if a.screenshot and ws.session:
            try:
                ws.screenshot("board", a.screenshot)
            except Exception as e:                              # the run's verdict stands
                print(f"espsim: no screenshot: {e}", file=sys.stderr)
        if ws.session:
            ws.stop_sim()
        ws.watcher.stop()
        print(("PASS" if code == 0 else "FAIL" if code == 1 else "ERROR") + f": {message}", file=sys.stderr)
        if a.junit:
            _junit(a.junit, name, code == 0, took, message, out_text)
        return code

    try:
        ws.open_project(str(Path(a.project).resolve()))
    except (WorkspaceError, OSError, ValueError) as e:
        return finish(2, f"cannot open {a.project}: {e}")
    if not a.no_build:
        print(f"espsim: building {name} ...", file=sys.stderr)
        r = ws.build()
        if not r["ok"]:
            for d in r["diagnostics"]:
                if d["level"] == "error":
                    print(f"{d['file']}:{d['line']}: error: {d['message']}", file=sys.stderr)
            if not any(d["level"] == "error" for d in r["diagnostics"]):
                print(r.get("log_tail", "")[-3000:], file=sys.stderr)
            return finish(2, "the build failed")
        print(f"espsim: built in {r['seconds']:.1f} s", file=sys.stderr)
    try:
        ws.start_sim(build_first=False)
    except Exception as e:
        return finish(2, f"the simulation did not start: {e}")

    pending = list(expects)
    off = 0
    wall_limit = t0 + max(60.0, a.timeout * 20)              # a guard if the simulation runs far below real time
    while True:
        r = ws.serial_read(off, 1 << 20)
        chunk, off = r["text"], r["offset"]
        if chunk:
            out_text += chunk
            if not a.quiet:
                sys.stdout.write(chunk)
                sys.stdout.flush()
        for e in list(pending):
            if e[1].search(out_text):
                pending.remove(e)
        for f, rx in fails:
            m = rx.search(out_text)
            if m:
                return finish(1, f"--fail matched: {m.group(0)!r}")
        st = ws.sim_state()
        if st.get("crash") and not a.allow_crash:
            print("\n" + st["crash"]["text"], file=sys.stderr)
            return finish(1, st["crash"]["text"].splitlines()[0])
        if expects and not pending:
            return finish(0, f"all {len(expects)} expectation(s) met at {st.get('sim_time', 0):.2f} s")
        if not st.get("running", True) and ws.session and not ws.session.running:
            return finish(1 if pending else 0, "the simulation ended" + (f"; never seen: {', '.join(e[0] for e in pending)}" if pending else ""))
        if st.get("sim_time", 0) >= a.timeout or time.time() > wall_limit:
            if not expects:
                return finish(0, f"ran {st.get('sim_time', 0):.1f} s without a failure")
            return finish(1, f"timeout after {st.get('sim_time', 0):.1f} s; never seen: {', '.join(e[0] for e in pending)}")
        time.sleep(0.05)


def run_system(a) -> int:
    """A folder with system.json: every board runs; output lines carry the board's name; --expect/--fail take
    "board:REGEX" for one board or a plain REGEX for any."""
    from .system import System, SystemError_
    t0 = time.time()
    try:
        sysm = System(a.project)
    except SystemError_ as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 2

    def split(pat: str) -> tuple[str | None, re.Pattern]:
        board, sep, rest = pat.partition(":")
        return (board, re.compile(rest)) if sep and board in sysm.boards else (None, re.compile(pat))
    expects = [(e,) + split(e) for e in a.expect]
    fails = [(f,) + split(f) for f in a.fail]
    texts = {n: "" for n in sysm.boards}
    offs = {n: 0 for n in sysm.boards}
    partial = {n: "" for n in sysm.boards}
    out_all = ""

    def finish(code: int, message: str) -> int:
        took = time.time() - t0
        sysm.stop()
        print(("PASS" if code == 0 else "FAIL" if code == 1 else "ERROR") + f": {message}", file=sys.stderr)
        if a.junit:
            _junit(a.junit, sysm.root.name, code == 0, took, message, out_all)
        return code

    try:
        sysm.start(build=not a.no_build, on_progress=lambda m: print("espsim: " + m, file=sys.stderr))
    except SystemError_ as e:
        return finish(2, str(e))
    except Exception as e:
        return finish(2, f"the simulation did not start: {e}")
    pending = list(expects)
    wall_limit = t0 + max(60.0, a.timeout * 20)
    while True:
        sim_time = 0.0
        for n, ws in sysm.ws.items():
            r = ws.serial_read(offs[n], 1 << 20)
            offs[n] = r["offset"]
            if r["text"]:
                texts[n] += r["text"]
                lines = (partial[n] + r["text"]).split("\n")
                partial[n] = lines.pop()
                for line in lines:
                    shown = f"[{n}] {line.rstrip(chr(13))}\n"
                    out_all += shown
                    if not a.quiet:
                        sys.stdout.write(shown)
                sys.stdout.flush()
            st = ws.sim_state()
            sim_time = max(sim_time, st.get("sim_time", 0))
            if st.get("crash") and not a.allow_crash:
                print(f"\n[{n}] " + st["crash"]["text"], file=sys.stderr)
                return finish(1, f"board {n}: " + st["crash"]["text"].splitlines()[0])
        seen = lambda board, rx: any(rx.search(texts[b]) for b in ([board] if board else texts))
        for e in list(pending):
            if seen(e[1], e[2]):
                pending.remove(e)
        for f in fails:
            if seen(f[1], f[2]):
                return finish(1, f"--fail matched: {f[0]!r}")
        if expects and not pending:
            return finish(0, f"all {len(expects)} expectation(s) met at {sim_time:.2f} s ({sysm.bytes_carried} bytes over UART links, {sysm.frames_carried} ESP-NOW frames, {sysm.packets_carried} Wi-Fi packets between boards)")
        if sim_time >= a.timeout or time.time() > wall_limit:
            if not expects:
                return finish(0, f"ran {sim_time:.1f} s without a failure")
            return finish(1, f"timeout after {sim_time:.1f} s; never seen: {', '.join(e[0] for e in pending)}")
        time.sleep(0.05)


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] == "run":
        return run(argv[1:])
    print("usage: espsim.sh run PROJECT [options]   (espsim.sh run --help)", file=sys.stderr)
    return 2
