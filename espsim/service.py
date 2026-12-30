"""The workspace: one open project, its builds, its simulation, its analyzer and the flasher.

Every user-facing operation lives here once and returns plain JSON-able values, so the GUI,
the local RPC server (what the MCP server talks to while the app is open) and the headless MCP
mode all do exactly the same thing. Listeners receive events; the GUI marshals them to Qt.

Live update: the workspace watches `espsim.json` and the sketch directory. An external change to
the circuit reloads the project and, when a simulation runs, restarts it with the new wiring;
an external change to the sources rebuilds and restarts when `auto_rebuild` is on.
"""
from __future__ import annotations

import base64
import io
import json
import threading
import time
import traceback
from pathlib import Path
from typing import Any, Callable

from . import catalog, flasher, paths
from .analyzer import DECODERS
from .builder import ArduinoBuilder, BuildResult, IdfBuilder
from .project import FILE_NAME, FileWatcher, Project, _hash
from .render import VideoRecorder, render_board
from .sim import SimOptions, SimSession
from .templates import TEMPLATES

Event = Callable[[str, Any], None]
SOURCE_EXT = {".ino", ".cpp", ".c", ".h", ".hpp", ".S"}
SOURCE_NAMES = {"CMakeLists.txt", "sdkconfig.defaults", "idf_component.yml", "Kconfig.projbuild", "partitions.csv"}


def is_source(f: Path) -> bool:
    return f.suffix in SOURCE_EXT or f.name in SOURCE_NAMES


class WorkspaceError(Exception):
    pass


class Workspace:
    def __init__(self, headless: bool = False):
        self.headless = headless
        self.project: Project | None = None
        from .mpy import MicroPythonBuilder
        self.builders = {"arduino": ArduinoBuilder(), "esp-idf": IdfBuilder(), "micropython": MicroPythonBuilder()}
        self.session: SimSession | None = None
        self.last_build: BuildResult | None = None
        self.listeners: list[Event] = []
        self.lock = threading.RLock()
        self.building = threading.Lock()
        self.watcher = FileWatcher(self._on_file_changed)
        self.auto_rebuild = True
        self.auto_restart = True
        self.recorder: VideoRecorder | None = None
        self.activity: list[dict] = []
        self.monitor: flasher.SerialMonitor | None = None
        self._restart_timer: threading.Timer | None = None

    # ------------------------------------------------------------------ events and activity
    def add_listener(self, fn: Event) -> None:
        self.listeners.append(fn)

    def emit(self, kind: str, payload: Any = None) -> None:
        for fn in list(self.listeners):
            try:
                fn(kind, payload)
            except Exception:
                traceback.print_exc()

    def log(self, origin: str, action: str, detail: str = "") -> None:
        entry = {"time": time.strftime("%H:%M:%S"), "origin": origin, "action": action, "detail": detail}
        self.activity.append(entry)
        del self.activity[:-500]
        self.emit("activity", entry)

    @property
    def builder(self):
        fw = self.project.framework if self.project else "arduino"
        if fw not in self.builders:
            raise WorkspaceError(f"framework '{fw}' is not supported yet (arduino, esp-idf, micropython)")
        return self.builders[fw]

    def _need_project(self) -> Project:
        if not self.project:
            raise WorkspaceError("no project is open (use open_project or new_project)")
        return self.project

    # ------------------------------------------------------------------ project
    def open_project(self, path: str, origin: str = "user") -> dict:
        with self.lock:
            proj = Project.load(path)
            self.stop_sim()
            self.project = proj
            self.last_build = None
            self._history = [self._snapshot()]       # undo / redo of the project (circuit, board, settings)
            self._hpos = 0
            self._watch()
            self._remember(proj.root)
        self.log(origin, "open project", str(proj.root))
        self.emit("project", {"reason": "open"})
        return self.project_info()

    def new_project(self, path: str, name: str | None = None, board: str = "esp32s3-devkitc-1", template: str = "blink",
                    framework: str | None = None, origin: str = "user") -> dict:
        proj = Project.create(path, name, board, template, framework)
        self.log(origin, "new project", f"{proj.root} ({template})")
        return self.open_project(str(proj.root), origin)

    def export_project(self, path: str | None = None, with_card: bool = False) -> dict:
        """The project as one zip to share: espsim.json, the sketch, SD seed folders and other source files (not the
        build, the simulated flash or captures; the SD card image only with with_card)."""
        import zipfile
        p = self._need_project()
        out = Path(path) if path else p.root.parent / f"{p.name}.zip"
        skip_dirs = {".espsim", "build", "captures", "recordings", ".git", "__pycache__"}
        n = 0
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
            for f in sorted(p.root.rglob("*")):
                rel = f.relative_to(p.root)
                if not f.is_file() or any(part in skip_dirs for part in rel.parts) or f == out:
                    continue
                if rel.parts[0] == "sd" and not with_card:
                    continue
                z.write(f, f"{p.name}/{rel.as_posix()}")
                n += 1
        return {"path": str(out), "files": n, "bytes": out.stat().st_size}

    def import_project(self, zip_path: str, dest: str, origin: str = "user") -> dict:
        """Unpack a shared project zip into dest (a new folder) and open it."""
        import zipfile
        dest_p = Path(dest).expanduser().resolve()
        with zipfile.ZipFile(zip_path) as z:
            names = z.namelist()
            root = names[0].split("/")[0] if names else ""
            if not any(n == f"{root}/espsim.json" for n in names):
                raise WorkspaceError("not an espSim project zip (no espsim.json in it)")
            if dest_p.exists() and any(dest_p.iterdir()):
                raise WorkspaceError(f"{dest_p} is not empty")
            for n in names:
                rel = Path(n).relative_to(root) if n.startswith(root + "/") else None
                if rel is None or rel.is_absolute() or ".." in rel.parts or n.endswith("/"):
                    continue
                target = dest_p / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(z.read(n))
        return self.open_project(str(dest_p), origin)

    def import_wokwi(self, diagram: str, dest: str, board: str | None = None, origin: str = "user") -> dict:
        """Make an espSim project in dest from a Wokwi diagram.json (and the sketch next to it), then open it."""
        from .wokwi import import_diagram
        dest_p = Path(dest).expanduser().resolve()
        if dest_p.exists() and any(dest_p.iterdir()):
            raise WorkspaceError(f"{dest_p} is not empty")
        try:
            proj, notes = import_diagram(Path(diagram), dest_p, board)
        except (ValueError, KeyError, json.JSONDecodeError) as e:
            raise WorkspaceError(f"can't import {diagram}: {e}")
        r = self.open_project(str(proj.root), origin)
        self.log(origin, "import wokwi", f"{diagram}: {len(proj.parts)} parts" + (f"; {'; '.join(notes)}" if notes else ""))
        return {**r, "parts": len(proj.parts), "notes": notes}

    def close_project(self) -> None:
        with self.lock:
            self.stop_sim()
            self.project = None
            self.watcher.unwatch_all()
        self.emit("project", {"reason": "close"})

    def _watch(self) -> None:
        self.watcher.unwatch_all()
        p = self.project
        if not p:
            return
        self.watcher.watch(p.file)
        if p.sketch_dir.exists():
            mpy = p.framework == "micropython"           # its sources are the .py files (and data) on the board
            self.watcher.watch_tree(p.sketch_dir, (lambda f: f.suffix == ".py" or is_source(f)) if mpy else is_source)

    def _remember(self, root: Path) -> None:
        Workspace.remember(root)

    @staticmethod
    def remember(root, forget=()) -> None:
        """Put a project or system folder first in the recent list (and take `forget`, e.g. a system's boards, out)."""
        f = paths.user_state_dir() / "recent.json"
        try:
            recent = json.loads(f.read_text())
        except Exception:
            recent = []
        drop = {str(root)} | {str(x) for x in forget}
        recent = [str(root)] + [r for r in recent if r not in drop]
        paths.atomic_write(f, json.dumps(recent[:12]))

    @staticmethod
    def forget(root) -> None:
        f = paths.user_state_dir() / "recent.json"
        try:
            f.write_text(json.dumps([r for r in json.loads(f.read_text()) if r != str(root)]))
        except Exception:
            pass

    @staticmethod
    def recent_projects() -> list[str]:
        """Recent project and system folders that still exist, newest first."""
        try:
            return [r for r in json.loads((paths.user_state_dir() / "recent.json").read_text())
                    if (Path(r) / FILE_NAME).exists() or (Path(r) / "system.json").exists()]
        except Exception:
            return []

    def save_project(self, origin: str = "user", reason: str = "edit") -> None:
        p = self._need_project()
        h = p.save()
        self.watcher.expect(p.file, h)
        self._record()
        self.emit("project", {"reason": reason, "origin": origin})

    # ------------------------------------------------------------------ undo / redo
    HISTORY = 100

    def _snapshot(self) -> str:
        return json.dumps(self.project.data, sort_keys=True) if self.project else ""

    def _record(self) -> None:
        """A new state of the project: the redo steps after the current one are dropped."""
        if not self.project:
            return
        s = self._snapshot()
        hist = getattr(self, "_history", None)
        if hist is None:
            self._history, self._hpos = [s], 0
            return
        if hist[self._hpos] == s:
            return
        del hist[self._hpos + 1:]
        hist.append(s)
        if len(hist) > self.HISTORY:
            del hist[0]
        self._hpos = len(hist) - 1

    def _restore(self, step: int, origin: str) -> dict:
        p = self._need_project()
        hist = getattr(self, "_history", [])
        pos = self._hpos + step
        if not hist or pos < 0 or pos >= len(hist):
            raise WorkspaceError("nothing to " + ("undo" if step < 0 else "redo"))
        with self.lock:
            self._hpos = pos
            p.data = json.loads(hist[pos])
            h = p.save()
            self.watcher.expect(p.file, h)
        what = "undo" if step < 0 else "redo"
        self.log(origin, what, f"step {pos + 1} of {len(hist)}")
        self.emit("project", {"reason": what, "origin": origin})
        return self.undo_state()

    def undo(self, origin: str = "user") -> dict:
        """Go back one change of the project (parts, wiring, positions, board, simulation settings)."""
        return self._restore(-1, origin)

    def redo(self, origin: str = "user") -> dict:
        return self._restore(1, origin)

    def undo_state(self) -> dict:
        hist = getattr(self, "_history", [])
        return {"can_undo": self._hpos > 0 if hist else False, "can_redo": bool(hist) and self._hpos < len(hist) - 1,
                "steps": len(hist), "position": self._hpos + 1 if hist else 0}

    def paste_parts(self, parts: list, origin: str = "user") -> list:
        """Add copies of parts (as copied from a project): new ids, free places, free pins."""
        p = self._need_project()
        out = []
        with self.lock:
            for src in parts:
                ty = src.get("type")
                props = {k: v for k, v in src.items() if k not in ("id", "type", "pins", "x", "y")}
                part = p.add_part(ty, None, None, props)
                x, y = p.free_spot(part)
                part["x"], part["y"] = x, y
                out.append(part["id"])
            self.save_project(origin, "edit")
        self.log(origin, "paste", ", ".join(out))
        return out

    def project_info(self) -> dict:
        p = self._need_project()
        info = p.summary()
        info["files"] = self.list_files()
        info["last_build"] = self.last_build.as_dict(400) if self.last_build else None
        info["sim"] = {"config": p.data["sim"], "running": bool(self.session and self.session.running)}
        return info

    def _on_file_changed(self, path: Path) -> None:
        p = self.project
        if not p:
            return
        if path == p.file:
            self._project_file_changed("file")
        else:
            self.log("file", "source changed", str(path.relative_to(p.root)) if path.is_relative_to(p.root) else str(path))
            self.emit("source_changed", str(path))
            if self.auto_rebuild and self.session and self.session.running:
                self._schedule(lambda: self.rebuild_and_restart(origin="file"))

    def _project_file_changed(self, origin: str) -> None:
        """espsim.json was written outside the app's own saves (another editor, or write_file): reload it, make it an
        undo step and restart a running simulation when the circuit or its settings changed."""
        p = self.project
        try:
            old_parts = json.dumps(p.parts, sort_keys=True)
            old_sim = json.dumps(p.data["sim"], sort_keys=True)
            p.reload()
        except Exception as e:
            self.log(origin, "espsim.json not reloaded", str(e))
            self.emit("error", f"espsim.json has an error and was not reloaded: {e}")
            return
        self.log(origin, "project reloaded", "espsim.json changed" + (" on disk" if origin == "file" else ""))
        self._record()                                # an outside edit is an undo step too
        self.emit("project", {"reason": "external", "origin": origin})
        circuit_changed = (old_parts != json.dumps(p.parts, sort_keys=True) or old_sim != json.dumps(p.data["sim"], sort_keys=True))
        if circuit_changed and self.auto_restart and self.session and self.session.running:
            self._schedule(lambda: self.restart_sim(origin=origin))

    def _schedule(self, fn: Callable[[], Any], delay: float = 0.4) -> None:
        """Coalesce bursts of file events (an editor's save writes several times)."""
        if self._restart_timer:
            self._restart_timer.cancel()

        def run():
            try:
                fn()
            except Exception as e:
                self.emit("error", str(e))
        self._restart_timer = threading.Timer(delay, run)
        self._restart_timer.daemon = True
        self._restart_timer.start()

    # ------------------------------------------------------------------ circuit
    def catalog(self) -> dict:
        d = catalog.describe_catalog()
        d["templates"] = TEMPLATES
        return d

    def add_part(self, type: str, pins: dict | None = None, id: str | None = None, props: dict | None = None,
                 x: int | None = None, y: int | None = None, origin: str = "user") -> dict:
        with self.lock:
            p = self._need_project()
            if pins is not None:
                pins = {k: v for k, v in p.check_pins(type, pins).items() if v is not None}
            part = p.add_part(type, pins, id, props, x, y)
            self.save_project(origin, "circuit")
        self.log(origin, "add part", f"{part['id']} ({type}) pins {part['pins']}")
        self._circuit_changed(origin)
        return {"part": part, "issues": [i.as_dict() for i in p.validate()]}

    def update_part(self, id: str, pins: dict | None = None, props: dict | None = None, x: int | None = None,
                    y: int | None = None, new_id: str | None = None, origin: str = "user", layout_only: bool = False) -> dict:
        with self.lock:
            p = self._need_project()
            if pins:
                pins = p.check_pins(p.part(id)["type"], pins)
            part = p.update_part(id, pins, props, x, y, new_id)
            self.save_project(origin, "layout" if layout_only else "circuit")
        if not layout_only:
            self.log(origin, "update part", f"{part['id']}: " + ", ".join(f"{k}={v}" for k, v in {**(pins or {}), **(props or {})}.items()))
            self._circuit_changed(origin)
        return {"part": part, "issues": [i.as_dict() for i in p.validate()]}

    def remove_part(self, id: str, origin: str = "user") -> dict:
        with self.lock:
            p = self._need_project()
            p.part(id)
            p.remove_part(id)
            self.save_project(origin, "circuit")
        self.log(origin, "remove part", id)
        self._circuit_changed(origin)
        return {"removed": id}

    def arrange(self, origin: str = "user") -> dict:
        with self.lock:
            p = self._need_project()
            p.arrange()
            self.save_project(origin, "circuit")
        self.log(origin, "auto arrange", f"{len(p.parts)} parts")
        return {"parts": [{"id": q["id"], "x": q["x"], "y": q["y"]} for q in p.parts]}

    def set_board(self, board: str, origin: str = "user") -> dict:
        catalog.board_spec(board)
        with self.lock:
            p = self._need_project()
            p.data["board"] = board
            self.save_project(origin, "circuit")
        self.log(origin, "set board", board)
        return self.project_info()

    def set_sim_config(self, wifi: list | None = None, hostfwd: list | None = None, console: str | None = None,
                       flash_mb: int | None = None, psram_mb: int | None = None, extra_args: list | None = None,
                       ble: bool | None = None, ble_nearby: list | None = None, wifi_nearby: list | None = None,
                       profile: bool | None = None, gdb: bool | None = None, origin: str = "user") -> dict:
        self._check_sim_config(wifi, hostfwd, flash_mb, psram_mb, wifi_nearby, ble_nearby)
        with self.lock:
            p = self._need_project()
            s = p.data["sim"]
            for k, v in (("wifi", wifi), ("hostfwd", hostfwd), ("console", console), ("flash_mb", flash_mb),
                         ("psram_mb", psram_mb), ("extra_args", extra_args), ("ble", ble), ("ble_nearby", ble_nearby),
                         ("wifi_nearby", wifi_nearby), ("profile", profile), ("gdb", gdb)):
                if v is not None:
                    s[k] = v
            self.save_project(origin, "circuit")
        self.log(origin, "simulation settings", json.dumps(p.data["sim"]))
        return p.data["sim"]

    @staticmethod
    def _check_sim_config(wifi, hostfwd, flash_mb, psram_mb, wifi_nearby, ble_nearby) -> None:
        """Simulation settings that would stop the next start are refused here, with what is expected."""
        if flash_mb is not None and flash_mb not in (2, 4, 8, 16, 32):
            raise WorkspaceError("flash_mb: 2, 4, 8, 16 or 32")
        if psram_mb is not None and psram_mb not in (0, 2, 4, 8, 16, 32):
            raise WorkspaceError("psram_mb: 0 (none), 2, 4, 8, 16 or 32")
        for name, nets in (("wifi", wifi), ("wifi_nearby", wifi_nearby)):
            for n in nets or []:
                if not isinstance(n, dict) or not str(n.get("ssid") or "").strip():
                    raise WorkspaceError(f'{name}: each network is {{"ssid": "name", "psk": "password"}} (psk optional)')
        for d in ble_nearby or []:
            if not isinstance(d, dict) or not (d.get("name") or d.get("adv")):
                raise WorkspaceError('ble_nearby: each device is {"name": "Thermo", "rssi": -60} or {"adv": "hex"}')
        for rule in hostfwd or []:
            host, sep, guest = str(rule).partition(":")
            if not (host.isdigit() and 0 < int(host) < 65536 and (not sep or guest.isdigit() and 0 < int(guest) < 65536)):
                raise WorkspaceError(f'hostfwd: "HOSTPORT:BOARDPORT" such as "8080:80", not {rule!r}')

    def wiring_list(self) -> str:
        """The circuit for building it for real, as Markdown: the parts (a BOM), every pin with the GPIO or part pin it
        goes to, and what the circuit check says."""
        from collections import Counter
        p = self._need_project()
        b = p.board
        lines = [f"# {p.name}: wiring list", "", f"Board: **{b.label}** (ESP32-{b.chip.upper()}, {b.flash_mb} MB flash"
                 + (f", {b.psram_mb} MB PSRAM" if b.psram_mb else "") + ")", "", "## Parts", "",
                 "| Qty | Part | Ids |", "|---:|---|---|"]
        by_type: dict[str, list[str]] = {}
        for q in p.parts:
            by_type.setdefault(q["type"], []).append(q["id"])
        for t, ids in sorted(by_type.items()):
            try:
                label = catalog.part_spec(t).label
            except (KeyError, ValueError):
                label = t
            lines.append(f"| {len(ids)} | {label} | {', '.join(ids)} |")
        lines += ["", "## Wiring", "", "| Part | Pin | Goes to |", "|---|---|---|"]
        for q in p.parts:
            for pin, to in (q.get("pins") or {}).items():
                if to is None or to == "":
                    continue
                where = f"GPIO{to}" if isinstance(to, int) else str(to)
                lines.append(f"| {q['id']} | {pin} | {where} |")
        used = Counter(to for q in p.parts for to in (q.get("pins") or {}).values() if isinstance(to, int))
        shared = [f"GPIO{g} ({n} pins)" for g, n in sorted(used.items()) if n > 1]
        lines += ["", "Power: every part's VCC and GND to the board's 3V3 (or 5V for 5 V modules) and GND."]
        if shared:
            lines += ["", "Shared lines (buses, or check them): " + ", ".join(shared) + "."]
        issues = p.validate()
        lines += ["", "## Circuit check", ""] + ([f"- {i}" for i in issues] or ["No problems."])
        return "\n".join(lines) + "\n"

    def validate(self) -> list[dict]:
        return [i.as_dict() for i in self._need_project().validate()]

    def _circuit_changed(self, origin: str) -> None:
        if self.auto_restart and self.session and self.session.running:
            self._schedule(lambda: self.restart_sim(origin=origin))

    # ------------------------------------------------------------------ files
    def list_files(self) -> list[str]:
        p = self._need_project()
        out = []
        for f in sorted(p.root.rglob("*")):
            rel = f.relative_to(p.root)
            if f.is_file() and not any(part in (".espsim", "build", ".git") for part in rel.parts):
                out.append(str(rel))
        return out

    def _resolve(self, rel: str) -> Path:
        p = self._need_project()
        f = (p.root / rel).resolve()
        if not f.is_relative_to(p.root):
            raise WorkspaceError("path outside the project")
        return f

    def read_file(self, path: str) -> str:
        f = self._resolve(path)
        if not f.exists():
            raise WorkspaceError(f"{path} does not exist")
        if f.is_dir():
            raise WorkspaceError(f"{path} is a folder (list_files lists the files)")
        return f.read_text(errors="replace")

    def write_file(self, path: str, content: str, origin: str = "user") -> dict:
        f = self._resolve(path)
        if f.is_dir():
            raise WorkspaceError(f"{path} is a folder: name a file in it")
        if f == self._need_project().file:          # a broken espsim.json is refused, not written over the good one
            try:
                if not isinstance(json.loads(content), dict):
                    raise ValueError("it must be a JSON object")
            except ValueError as e:
                raise WorkspaceError(f"espsim.json not written: {e}")
        f.parent.mkdir(parents=True, exist_ok=True)
        paths.atomic_write(f, content)
        self.watcher.expect(f, _hash(content.encode()))
        self.watcher.watch(f)
        self.log(origin, "write file", path)
        self.emit("file_written", {"path": str(f), "origin": origin})
        if f == self._need_project().file:
            self._project_file_changed(origin)
        return {"path": str(f), "bytes": len(content.encode())}

    # ------------------------------------------------------------------ build
    def build(self, clean: bool = False, origin: str = "user") -> dict:
        p = self._need_project()
        if not self.building.acquire(blocking=False):
            raise WorkspaceError("a build is already running")
        try:
            self.log(origin, "build", p.fqbn)
            self.emit("build_start", {"fqbn": p.fqbn})
            built_for = self._build_target(p)
            res = self.builder.compile(p, on_line=lambda l: self.emit("build_line", l), clean=clean)
            self.last_build = res
            self.last_build_for = built_for
            self.emit("build_done", res.as_dict(0))
            self.log(origin, "build " + ("succeeded" if res.ok else "FAILED"),
                     f"{res.seconds:.1f}s" + (f", {len([d for d in res.diagnostics if d.level == 'error'])} errors" if not res.ok else ""))
            return res.as_dict()
        finally:
            self.building.release()

    @staticmethod
    def _build_target(p) -> tuple:
        """What a build is for: another board, framework or debug mode needs another build."""
        from .builder import debug_build
        return (p.fqbn, p.framework, p.board.chip, debug_build(p))

    def current_firmware(self):
        """The last build's firmware when it still fits the project: built without errors, for this board, framework
        and debug mode, and no source newer than it. None otherwise (build first)."""
        p = self._need_project()
        lb = self.last_build
        if not (lb and lb.ok and lb.firmware) or getattr(self, "last_build_for", None) != self._build_target(p):
            return None
        return None if self._sources_newer(lb.firmware) else lb.firmware

    def menuconfig_command(self) -> list[str]:
        p = self._need_project()
        if p.framework != "esp-idf":
            raise WorkspaceError("menuconfig is for ESP-IDF projects")
        return self.builder.menuconfig_command(p)

    def cancel_build(self) -> None:
        self.builder.cancel()

    def lib_search(self, query: str) -> list[dict]:
        return self.builder.lib_search(query)

    def lib_install(self, name: str, origin: str = "user") -> dict:
        ok, text = self.builder.lib_install(name, on_line=lambda l: self.emit("build_line", l))
        self.log(origin, "library install" + ("" if ok else " FAILED"), name)
        return {"ok": ok, "output": text}

    def lib_list(self) -> list[dict]:
        return self.builder.lib_list()

    # ------------------------------------------------------------------ simulation
    def _progress(self, frac: float, msg: str) -> None:
        """A step of starting the simulation: to the GUI (progress bar, Output panel) and to .espsim/run.log."""
        import datetime
        line = f"{datetime.datetime.now().strftime('%H:%M:%S.%f')[:-3]}  [{frac * 100:3.0f}%] {msg}"
        self.emit("start_progress", {"frac": max(0.0, min(1.0, frac)), "msg": msg, "line": line})
        try:
            log = self._need_project().root / ".espsim" / "run.log"
            log.parent.mkdir(parents=True, exist_ok=True)
            with open(log, "a") as f:
                f.write(line + "\n")
        except Exception:
            pass

    @staticmethod
    def _console(p, value: str) -> str:
        """The console to show. "auto" is the port the firmware's Serial / console uses, as you would watch on a real
        board: USB when the build says so (Arduino CDCOnBoot=cdc, ESP-IDF's USB console), else UART0. ("both" shows
        both; the ROM and a panic print on both, so those lines come twice.)"""
        if value != "auto":
            return value
        if p.board.chip == "esp32" or p.framework == "micropython":     # (MicroPython's REPL: UART0)
            return "uart0"
        if p.framework == "arduino":
            on = Workspace._cdc_on_boot(p.fqbn)
            return "usb" if (on if on is not None else "CDCOnBoot=cdc" in p.fqbn) else "uart0"
        for f in (p.build_dir / "sdkconfig", p.sketch_dir / "sdkconfig", p.sketch_dir / "sdkconfig.defaults"):
            try:
                t = f.read_text()
            except OSError:
                continue
            if "CONFIG_ESP_CONSOLE_USB_SERIAL_JTAG=y" in t or "CONFIG_ESP_CONSOLE_USB_CDC=y" in t:
                return "usb"
        return "uart0"                                   # ESP-IDF's default console

    @staticmethod
    def _cdc_on_boot(fqbn: str) -> bool | None:
        """Whether this Arduino board and its options print Serial on the USB port (cdc_on_boot), as the core's
        boards.txt says: the board's default, or what its CDCOnBoot option sets (the option names differ per board:
        the XIAO ESP32-S3's "default" means enabled). None when the core isn't there."""
        parts = fqbn.split(":")
        if len(parts) < 3:
            return None
        board, opts = parts[2], dict(o.split("=", 1) for o in (parts[3].split(",") if len(parts) > 3 else []) if "=" in o)
        cores = sorted((paths.TOOLS / "arduino15" / "packages" / "esp32" / "hardware" / "esp32").glob("*/boards.txt"))
        if not cores:
            return None
        key = f"{board}.menu.CDCOnBoot.{opts['CDCOnBoot']}.build.cdc_on_boot=" if "CDCOnBoot" in opts else f"{board}.build.cdc_on_boot="
        try:
            for line in cores[-1].read_text(errors="replace").splitlines():
                if line.startswith(key):
                    return line[len(key):].strip() == "1"
        except OSError:
            return None
        return False

    def _free_hostfwd(self, rules: list) -> list:
        """The project's port forwards ("8088:80"), with each busy host port moved to the next free one (another
        program, or another espSim, may hold it: the engine would stop at start)."""
        import socket
        out = []
        for rule in rules:
            host, _, guest = str(rule).partition(":")
            try:
                want = int(host)
            except ValueError:
                out.append(rule)
                continue
            port = want
            for cand in range(want, want + 50):
                with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as t:
                    try:
                        t.bind(("127.0.0.1", cand))
                        port = cand
                        break
                    except OSError:
                        continue
            if port != want:
                self._progress(0.76, f"port {want} is in use (another program, or another espSim): "
                                     f"the board's port {guest or want} is on http://127.0.0.1:{port}/ instead")
            out.append(f"{port}:{guest or want}")
        return out

    @staticmethod
    def _sd_check(p, part) -> str:
        """How many of the seed folder's files are on the card (a sync that stopped partway shows here)."""
        try:
            from . import sdimage
            card = {e["path"] for e in sdimage.listing(p.sd_image(part["id"]), "/") if not e["dir"]}
            seed_dir = p.root / part["seed"]
            seed = ["/" + f.relative_to(seed_dir).as_posix() for f in seed_dir.rglob("*") if f.is_file()]
            missing = [r for r in seed if r not in card]
            return (f"{len(seed) - len(missing)} of {len(seed)} seed files on the card"
                    + (f" (missing: {', '.join(missing[:5])}{' ...' if len(missing) > 5 else ''})" if missing else ""))
        except Exception as e:
            return f"could not list the card: {e}"

    def start_sim(self, build_first: bool = True, origin: str = "user") -> dict:
        try:
            return self._start_sim(build_first, origin)
        except Exception as e:
            self._progress(1.0, f"FAILED: {str(e).splitlines()[0] if str(e) else type(e).__name__}")
            raise

    def _start_sim(self, build_first: bool, origin: str) -> dict:
        p = self._need_project()
        import time as _t
        t0 = _t.time()
        self._progress(0.01, f"starting {p.root.name} on {p.board.label}")
        self.watcher.adopt_new()                       # files there now are in this run: not "new" once it runs
        self._progress(0.02, "checking the circuit")
        errors = [i for i in p.validate() if i.level == "error" and "sketch file" not in i.message]
        if errors:
            raise WorkspaceError("fix the circuit first: " + "; ".join(str(i) for i in errors))
        fw = self.last_build.firmware if self.last_build and self.last_build.ok else None
        if fw is not None and getattr(self, "last_build_for", None) != self._build_target(p):
            fw = None                                              # built for another board, framework or debug mode
        if fw is None or build_first and self._sources_newer(fw):
            self._progress(0.05, "building the firmware (the first build takes a few minutes; its output is in the Output panel)")
            res = self.build(origin=origin)
            if not res["ok"]:
                errs = "\n".join(f"{d['file']}:{d['line']}: {d['message']}" for d in res["diagnostics"] if d["level"] == "error")
                raise WorkspaceError("build failed:\n" + (errs[:3000] or (res.get("log_tail") or "")[-2000:]))
            fw = self.last_build.firmware
            self._progress(0.6, f"built in {_t.time() - t0:.0f} s")
        else:
            self._progress(0.6, "the firmware is up to date (no build needed)")
        self.stop_sim(origin=origin)
        for part in p.parts:                                       # new apps / pages from the seed folder
            if part.get("type") == "sd_card" and part.get("seed"):
                self._progress(0.62, f"updating the SD card image of '{part['id']}' from {part['seed']}")
                t1 = _t.time()
                try:
                    done = p.sync_sd_seed(part)
                except Exception as e:                             # mtools missing, a broken image: run anyway
                    done = [f"could not update the card from {part['seed']}: {e}"]
                self._progress(0.68, f"SD card '{part['id']}': {len(done)} change(s) in {_t.time() - t1:.1f} s; " + self._sd_check(p, part))
                if done:
                    self.log(origin, "sd card", f"{part['id']}: {len(done)} file(s) from {part['seed']}: " + "; ".join(done[:8]) + (" ..." if len(done) > 8 else ""))
        self._progress(0.7, "writing the circuit for the engine")
        circuit = p.write_engine_circuit()
        s = p.data["sim"]
        flash_mb = s.get("flash_mb") or p.board.flash_mb
        self._progress(0.74, f"preparing the {flash_mb} MB flash image (saved data + this build)")
        flash_image = self._compose_flash(fw, flash_mb)
        replay = getattr(self, "_replay", None)
        if replay and flash_image and replay.get("flash") is not None:
            paths.atomic_write(flash_image, replay["flash"])          # the flash as it was when that run started
        try:                                                         # kept for save_state: this run's starting flash
            import zlib
            self._run_flash = zlib.compress(Path(flash_image).read_bytes(), 1) if flash_image else None
        except OSError:
            self._run_flash = None
        hostfwd = self._free_hostfwd(s.get("hostfwd", []))
        nearby = s.get("wifi_nearby", [])
        if nearby and not s.get("wifi"):                 # the engine puts nearby networks beside an access point
            self._progress(0.76, "the networks around are left out: they need a Wi-Fi access point (Properties)")
            nearby = []
        opt = SimOptions(chip=p.board.chip, flash_mb=flash_mb, flash_image=flash_image, psram_mb=s.get("psram_mb") if s.get("psram_mb") is not None else p.board.psram_mb,
                         console=self._console(p, s.get("console", "auto")), wifi=s.get("wifi", []), hostfwd=hostfwd,
                         extra_args=list(s.get("extra_args", [])) + list(getattr(self, "sim_extra_args", [])),
                         profile=bool(s.get("profile")),
                         gdb=bool(s.get("gdb")),
                         ble=bool(s.get("ble")), ble_nearby=s.get("ble_nearby", []), wifi_nearby=nearby)
        names = {g: ", ".join(v) for g, v in p.pin_map().items()}
        sess = SimSession(fw, circuit, opt, names)
        old = self.session
        if old:
            sess.inputs.update(old.inputs)
            sess.analog_in.update(old.analog_in)
            sess.part_values.update({k: dict(v) for k, v in old.part_values.items() if any(q.get("id") == k for q in p.parts)})
        for part in p.parts:          # host-driven sensors start at their control values
            self._host_sensor_levels(part, {}, sess)
        for part in p.parts:          # analog parts start at their configured voltage
            if catalog.PARTS.get(part.get("type")) and catalog.PARTS[part["type"]].interactive == "analog":
                pin = part.get("pins", {}).get("sig")
                if pin is not None and pin not in sess.analog_in:
                    sess.analog_in[pin] = float(part.get("value", 1.65))
            if part.get("type") == "switch":
                pin = part.get("pins", {}).get("io")
                if pin is not None and pin not in sess.inputs:
                    sess.inputs[pin] = 1 if part.get("active", "low") == "low" else 0
        if replay:                    # the input levels that run started with, not the last session's
            sess.inputs.clear(); sess.inputs.update({int(k): v for k, v in replay["levels"]["inputs"].items()})
            sess.analog_in.clear(); sess.analog_in.update({int(k): v for k, v in replay["levels"]["analog_in"].items()})
            sess.part_values.clear(); sess.part_values.update({k: dict(v) for k, v in replay["levels"]["part_values"].items()})
        self._run_levels = {"inputs": dict(sess.inputs), "analog_in": dict(sess.analog_in),
                            "part_values": {k: dict(v) for k, v in sess.part_values.items()}}
        self._inputs = []                                            # every input of this run (saved states replay them)
        sess.add_listener(lambda k, v: self.emit("sim", (k, v)))
        self._energy = {"t": None, "mas": 0.0, "secs": 0.0, "by_state": {}}          # the energy meter (energy())
        sess.add_listener(lambda k, v: k == "stat" and self._energy_tick())
        self._progress(0.8, "starting the engine")
        sess.start(progress=lambda f, m: self._progress(0.8 + 0.18 * f, m))
        self._progress(1.0, f"running (engine web UI on port {sess.port}, started in {_t.time() - t0:.1f} s)")
        self.session = sess
        self.log(origin, "simulation started", f"{p.board.label}, web UI port {sess.port}")
        if p.framework == "micropython":                  # the project's files onto the board, then main.py runs
            from . import mpy
            self._progress(0.99, "MicroPython: writing the project's files to the board")
            try:
                n = mpy.deploy(sess, p.sketch_dir, on_line=lambda l: self.emit("build_line", l))
                self.log(origin, "micropython", f"{n} file(s) written; main.py runs")
            except mpy.MicroPythonError as e:
                self.log(origin, "micropython FAILED", str(e))
                raise WorkspaceError(f"MicroPython: {e}")
        self.emit("sim_started", {"port": sess.port})
        return self.sim_state()

    def flash_path(self) -> Path:
        return self._need_project().root / ".espsim" / "flash.bin"

    def _compose_flash(self, fw, flash_mb: int) -> Path | None:
        """The board's flash for this run: the image saved by the previous run (data partitions such as
        LittleFS, NVS: saved Wi-Fi, counters), with this build's bootloader, partition table and app."""
        import struct
        path = self.flash_path()
        size = int(flash_mb) << 20
        if self._need_project().framework == "micropython":
            from . import mpy
            return mpy.compose_flash(Path(fw.merged), path, size, self._need_project().root / ".espsim" / "mpy-firmware.sha",
                                     getattr(fw, "whole_at", 0))
        try:
            data = bytearray(path.read_bytes()) if path.exists() else bytearray()
            if len(data) != size:
                data = bytearray(b"\xff" * size)
            boot_off = flasher.BOOTLOADER_OFFSET.get(self._need_project().board.chip, 0x0)   # P4 0x2000, classic 0x1000
            boot, ptable, app = Path(fw.bootloader).read_bytes(), Path(fw.partitions).read_bytes(), Path(fw.app).read_bytes()
            app_off = None
            for i in range(0, len(ptable) - 32, 32):                  # the first app partition, and otadata
                magic, ptype, subtype, off, sz = struct.unpack_from("<HBBII", ptable, i)
                if magic != 0x50AA:
                    break
                if ptype == 0 and app_off is None:
                    app_off = off
                if ptype == 1 and subtype == 0 and sz <= 0x4000:       # otadata: blank, so this build boots
                    data[off:off + sz] = b"\xff" * sz                 # (as the Arduino uploader's boot_app0.bin)
            app_off = 0x10000 if app_off is None else app_off
            for off, blob in ((boot_off, boot), (0x8000, ptable), (app_off, app)):
                data[off:off + len(blob)] = blob
            path.parent.mkdir(parents=True, exist_ok=True)
            paths.atomic_write(path, bytes(data))
            return path
        except Exception as e:
            self.log("app", "flash image not used", str(e))
            return None

    def erase_sim_flash(self, origin: str = "user") -> dict:
        """Forget the simulated board's flash (like esptool erase-flash): the next run starts blank."""
        running = bool(self.session and self.session.running)
        if running:
            self.stop_sim(origin=origin, save=False)
        self.flash_path().unlink(missing_ok=True)
        self.log(origin, "erase simulated flash", "")
        if running:
            self.start_sim(build_first=False, origin=origin)
        return {"erased": True, "restarted": running}

    def _sources_newer(self, fw) -> bool:
        p = self._need_project()
        try:
            t = Path(fw.app).stat().st_mtime
        except OSError:
            return True
        return any(f.stat().st_mtime > t for f in p.sketch_dir.rglob("*")
                   if f.is_file() and is_source(f) and "build" not in f.relative_to(p.sketch_dir).parts[:1])

    def stop_sim(self, origin: str = "user", save: bool = True) -> dict:
        s = self.session
        if s and save and s.running and self.project:
            if not s.save_flash(self.flash_path()):
                self.log("app", "flash not saved", str(s.flash_save_result.get("error", "timeout")))
        if s:
            if self.recorder:
                try:
                    self.stop_recording()
                except Exception as e:                       # the run stops whatever the recording does
                    self.recorder = None
                    self.log("app", "recording not saved", str(e))
            s.stop()
            self.log(origin, "simulation stopped", "")
            self.emit("sim_stopped", None)
        return {"stopped": bool(s)}

    def restart_sim(self, origin: str = "user") -> dict:
        self.log(origin, "simulation restart", "")
        return self.start_sim(build_first=False, origin=origin)

    def rebuild_and_restart(self, origin: str = "user") -> dict:
        res = self.build(origin=origin)
        if not res["ok"]:
            return res
        return self.start_sim(build_first=False, origin=origin)

    def _sess(self) -> SimSession:
        if not self.session or not self.session.running:
            raise WorkspaceError("the simulation is not running (use start_simulation)")
        return self.session

    def sim_state(self) -> dict:
        if not self.session:
            return {"running": False}
        st = self.session.snapshot()
        st["serial_offset"] = self.session.serial_total
        st["speed"] = self.session.speed
        st["frames"] = len(self.session.frames)
        st["audio"] = {"rate": self.session.audio_rate, "samples": self.session.audio_total, "peak": self.session.audio_peak}
        if self.session.crashes:                    # the firmware crashed: the last one, decoded
            c = self.session.crashes[-1]
            st["crash"] = c.as_dict() | {"text": c.text(self._need_project().root), "count": len(self.session.crashes)}
        return st

    def pause(self, origin="user"):
        self._sess().pause(); self.log(origin, "pause"); return {"ok": True}

    def resume(self, origin="user"):
        self._sess().resume(); self.log(origin, "resume"); return {"ok": True}

    def reset(self, origin="user"):
        self._sess().reset(); self.log(origin, "reset board"); return {"ok": True}

    PRESSABLE = ("button", "switch", "rotary_encoder")

    def _part_pin(self, part_or_pin, pin_name: str | None = None, kinds: tuple | None = None) -> tuple[int, dict | None]:
        """A part's pin (its usual one, or `pin_name`), or a GPIO given as a number; `kinds`: the part types allowed."""
        if isinstance(part_or_pin, int) or (isinstance(part_or_pin, str) and part_or_pin.isdigit()):
            board = self._need_project().board
            if int(part_or_pin) not in board.gpios:
                raise WorkspaceError(f"GPIO{part_or_pin} is not a pin of the {board.label}")
            return int(part_or_pin), None
        part = self._need_project().part(str(part_or_pin))
        if kinds and part["type"] not in kinds:
            raise WorkspaceError(f"{part['id']} is a {part['type']}: this works on {', '.join(kinds)} parts "
                                 "(or a GPIO number)")
        pins = part.get("pins", {})
        name = pin_name or {"button": "io", "switch": "io", "potentiometer": "sig", "ldr": "sig", "rotary_encoder": "sw"}.get(part["type"]) or next(iter(pins), None)
        if name not in pins:
            raise WorkspaceError(f"{part['id']} has no connected pin '{name}'")
        return int(pins[name]), part

    def press(self, part: str, ms: int | None = 150, origin: str = "user") -> dict:
        s = self._sess()
        if ms is not None and ms < 0:
            raise WorkspaceError("ms: how long to hold it, 0 or more (none: hold until release)")
        pin, spec = self._part_pin(part, kinds=self.PRESSABLE)
        active_low = (spec or {}).get("active", "low") == "low"
        s.set_gpio(pin, 0 if active_low else 1)
        self.log(origin, "press", f"{part}" + (f" for {ms} ms" if ms else ""))
        if ms:
            t_end = s.sim_time + ms / 1000.0
            def release():
                with s._cond:
                    while s.running and s.sim_time < t_end:
                        s._cond.wait(0.02)
                s.set_gpio(pin, 1 if active_low else 0)
            threading.Thread(target=release, daemon=True).start()
        return {"pin": pin, "level": 0 if active_low else 1, "sim_time": s.sim_time}

    def release(self, part: str, origin: str = "user") -> dict:
        s = self._sess()
        pin, spec = self._part_pin(part, kinds=self.PRESSABLE)
        active_low = (spec or {}).get("active", "low") == "low"
        s.set_gpio(pin, 1 if active_low else 0)
        self.log(origin, "release", part)
        return {"pin": pin}

    def set_switch(self, part: str, on: bool, origin: str = "user") -> dict:
        s = self._sess()
        pin, spec = self._part_pin(part, kinds=self.PRESSABLE)
        active_low = (spec or {}).get("active", "low") == "low"
        lvl = (0 if active_low else 1) if on else (1 if active_low else 0)
        s.set_gpio(pin, lvl)
        self.log(origin, "switch", f"{part} {'on' if on else 'off'}")
        return {"pin": pin, "level": lvl}

    def set_input(self, pin: int, level: int, origin: str = "user") -> dict:
        board = self._need_project().board
        try:
            pin, level = int(pin), int(level)
        except (TypeError, ValueError):
            raise WorkspaceError("pin: a GPIO number; level: 0 or 1") from None
        if int(pin) not in board.gpios:              # anything else would be accepted and do nothing
            raise WorkspaceError(f"GPIO{pin} is not a pin of the {board.label} (its GPIOs: "
                                 f"{', '.join(str(g) for g in board.gpios)})")
        if int(level) not in (0, 1):
            raise WorkspaceError("level is 0 (low) or 1 (high)")
        self._sess().set_gpio(int(pin), int(level))
        self.log(origin, "drive input", f"GPIO{pin}={int(level)}")
        return {"pin": pin, "level": level}

    def set_voltage(self, part_or_pin, volts: float, origin: str = "user") -> dict:
        s = self._sess()
        pin, _ = self._part_pin(part_or_pin)
        try:
            volts = max(0.0, min(3.3, float(volts)))
        except (TypeError, ValueError):
            raise WorkspaceError(f"volts: a number from 0 to 3.3, not {volts!r}") from None                   # the ADC's range (the session clamps the same)
        s.set_voltage(pin, volts)
        self.log(origin, "set voltage", f"{part_or_pin} = {volts:.2f} V")
        return {"pin": pin, "volts": volts}

    def serial_send(self, text: str, newline: bool = True, src: str = "uart0", origin: str = "user") -> dict:
        self._sess().send_serial(text, src, newline)
        self.log(origin, "serial send", text[:80])
        return {"sent": text}

    def touch(self, part: str | None, x: int, y: int, down: bool = True, origin: str = "user") -> dict:
        """Touch a display (by its part id, or the touch controller's id) at display pixel (x, y)."""
        if part is None:
            part = next((q.get("display") or q["id"] for q in self._need_project().parts
                         if catalog.PARTS.get(q.get("type")) and catalog.PARTS[q["type"]].touch), None)
            if part is None:
                raise WorkspaceError("the circuit has no touch display (name the part to touch)")
        else:
            q = self._need_project().part(part)
            spec = catalog.PARTS.get(q.get("type"))
            if not (spec and (spec.touch or spec.display)):
                raise WorkspaceError(f"{part} is a {q.get('type')}: touch a display or a touch controller")
        sess = self._sess()
        shown = sess.display_index(part)
        if shown is None:                            # a touch controller: the display it covers
            shown = sess.display_index(self._need_project().part(part).get("display") or "")
        size = sess.displays.get(shown) if shown is not None else None
        if size and not (0 <= int(x) < size[0] and 0 <= int(y) < size[1]):
            raise WorkspaceError(f"({x}, {y}) is off the display: it is {size[0]} x {size[1]} pixels, "
                                 f"x 0 to {size[0] - 1}, y 0 to {size[1] - 1}")
        sess.touch(x, y, down, part)
        if origin == "agent":
            self.log(origin, "touch", f"{part} ({x}, {y}) {'down' if down else 'up'}")
        return {"part": part, "x": x, "y": y, "down": down}

    def press_key(self, part: str, key: str, down: bool | None = None, ms: int = 120, origin: str = "user") -> dict:
        """Press a keypad key: down=True/False holds or releases it; otherwise a press of `ms` emulated ms."""
        p = self._need_project()
        q = p.part(part)
        if q["type"] not in ("keypad", "cardputer_keyboard"):
            raise WorkspaceError(f"{part} is not a keypad")
        if q["type"] == "cardputer_keyboard":
            labels = catalog.CARDPUTER_KEYS.split()
        else:
            k = q.get("keys", "123A456B789C*0#D")
            labels = [str(x) for x in k] if isinstance(k, list) else (str(k).split() if " " in str(k) else list(str(k)))
        if key not in labels:
            raise WorkspaceError(f"{part} has no key '{key}' (keys: {' '.join(labels)})")
        s = self._sess()
        if down is not None:
            s.send({"t": "part", "id": part, "key": key, "down": bool(down)})
            return {"part": part, "key": key, "down": down}
        s.send({"t": "part", "id": part, "key": key, "down": True})
        s.run_for(ms / 1000.0)
        s.send({"t": "part", "id": part, "key": key, "down": False})
        s.run_for(0.05)
        if origin == "agent":
            self.log(origin, "press key", f"{part} {key}")
        return {"part": part, "key": key}

    def type_keys(self, part: str, keys: str, ms: int = 120, gap_ms: int = 120, origin: str = "user") -> dict:
        """Press keys one after the other (each `ms` down, `gap_ms` up), like a person typing."""
        for k in keys:
            self.press_key(part, k, ms=ms, origin="silent")
            self._sess().run_for(gap_ms / 1000.0)
        self.log(origin, "type keys", f"{part} '{keys}'")
        return {"part": part, "keys": keys}

    # ---------------------------------------------------------------- SD card images
    def _sd_write_op(self, fn, origin: str, what: str):
        """Run a write on the SD image with the simulation stopped (the firmware caches the FAT)."""
        running = bool(self.session and self.session.running)
        if running:
            self.stop_sim(origin=origin)
        try:
            res = fn()
        finally:
            if running:
                self.start_sim(build_first=False, origin=origin)
        self.log(origin, "sd card", what + (" (simulation restarted)" if running else ""))
        return res

    def sd_list(self, part: str | None = None, path: str = "/") -> list[dict]:
        from . import sdimage
        return sdimage.listing(self._need_project().sd_image(part), path)

    def sd_read(self, path: str, part: str | None = None) -> str:
        from . import sdimage
        return sdimage.read(self._need_project().sd_image(part), path).decode("utf-8", "replace")

    def sd_write(self, path: str, content: str, part: str | None = None, origin: str = "user") -> dict:
        from . import sdimage
        img = self._need_project().sd_image(part)
        self._sd_write_op(lambda: sdimage.write(img, path, content.encode()), origin, f"write {path}")
        return {"path": path, "bytes": len(content.encode())}

    def sd_delete(self, path: str, part: str | None = None, origin: str = "user") -> dict:
        from . import sdimage
        img = self._need_project().sd_image(part)
        self._sd_write_op(lambda: sdimage.delete(img, path), origin, f"delete {path}")
        return {"deleted": path}

    def sd_import(self, local: str, dest: str = "/", part: str | None = None, origin: str = "user") -> dict:
        """Copy a host file or folder into the SD card image."""
        from . import sdimage
        img = self._need_project().sd_image(part)
        src = Path(local)
        if not src.exists():
            raise WorkspaceError(f"{local} does not exist")
        def op():
            if src.is_dir():
                return sdimage.import_dir(img, src, dest)
            target = dest if not dest.endswith("/") else dest + src.name
            sdimage.write(img, target, src.read_bytes())
            return 1
        n = self._sd_write_op(op, origin, f"import {local} -> {dest}")
        return {"files": n, "dest": dest}

    def keyboard_map(self) -> dict[str, list[tuple[str, str]]]:
        """Character or key name -> the keypad presses that produce it (modifier first), from the keypads'
        labels and their optional `shift` / `fn` layers."""
        m: dict[str, list[tuple[str, str]]] = {}
        pads = [q for q in self._need_project().parts if q.get("type") == "keypad"]
        mods = {}
        for q in pads:
            labels = str(q.get("keys", "")).split() if " " in str(q.get("keys", "")) else list(str(q.get("keys", "")))
            for lab in labels:
                if lab in ("SHIFT", "FN"):
                    mods[lab] = (q["id"], lab)
        for layer in ("base", "shift", "fn"):
            for q in pads:
                labels = str(q.get("keys", "")).split() if " " in str(q.get("keys", "")) else list(str(q.get("keys", "")))
                out = labels if layer == "base" else (q.get(layer) or [])
                for i, lab in enumerate(labels):
                    ch = out[i] if i < len(out) else None
                    if not ch or lab in ("SHIFT", "FN"):
                        continue
                    if layer == "base" and lab == "SPACE":
                        ch = " "
                    seq = [(q["id"], lab)] if layer == "base" else ([mods[layer.upper()]] if layer.upper() in mods else []) + [(q["id"], lab)]
                    if layer != "base" and layer.upper() not in mods:
                        continue
                    m.setdefault(ch, seq)
        for name, press in mods.items():        # {SHIFT} / {FN} tap the modifier itself (FN toggles on espOS)
            m.setdefault(name, [press])
        return m

    def type_text(self, text: str, enter: bool = False, ms: int = 60, origin: str = "user") -> dict:
        """Type text on the simulated keyboard (keypads with labels and shift/fn layers). Key names in braces,
        e.g. "{UP}" or "{ESC}", press that key; '\n' presses ENTER."""
        import re as _re
        m = self.keyboard_map()
        tokens = _re.findall(r"\{[A-Z_+]+\}|.", text, _re.S) + (["\n"] if enter else [])
        # no key matrix, but a keyboard that sends characters over I2C (CardKB, T-Deck): type through that
        p = self._need_project()
        kb = next((x["id"] for x in p.parts if x["type"] in ("cardkb", "tdeck_keyboard")), None)
        if not m and kb:
            for t in tokens:
                key = t[1:-1] if t.startswith("{") and len(t) > 2 else ("ENTER" if t == "\n" else None)
                self._sess().send({"t": "part", "id": kb, **({"key": key} if key else {"text": t})})
                self._sess().run_for(max(0.02, ms / 1000))
            if origin != "silent":
                self.log(origin, "type", repr(text[:60]) + (" + ENTER" if enter else ""))
            return {"typed": len(tokens), "missing": []}
        missing = []
        for t in tokens:
            key = t[1:-1] if t.startswith("{") and len(t) > 2 else ("ENTER" if t == "\n" else t)
            seq = m.get(key) or m.get(t)
            if not seq:
                missing.append(t)
                continue
            # modifiers (SHIFT, FN) are held down while the key is pressed, like a person does: a
            # separate tap would toggle FN on the espOS keyboard
            *mods, (part, label) = seq
            for mp, ml in mods:
                self.press_key(mp, ml, down=True, origin="silent")
                self._sess().run_for(0.03)
            self.press_key(part, label, ms=ms, origin="silent")
            for mp, ml in reversed(mods):
                self.press_key(mp, ml, down=False, origin="silent")
                self._sess().run_for(0.03)
        if origin != "silent":
            self.log(origin, "type", repr(text[:60]) + (" + ENTER" if enter else ""))
        return {"typed": len(tokens) - len(missing), "missing": missing}

    def turn_encoder(self, part: str, detents: int, origin: str = "user") -> dict:
        """Turn a rotary encoder: positive = clockwise. Each detent is a full quadrature cycle (2 ms per phase)."""
        p = self._need_project()
        if p.part(part)["type"] != "rotary_encoder":
            raise WorkspaceError(f"{part} is not a rotary encoder")
        self._sess().send({"t": "part", "id": part, "turn": int(detents)})
        if origin == "agent" or abs(detents) > 1:
            self.log(origin, "turn encoder", f"{part} {detents:+d}")
        return {"part": part, "detents": int(detents)}

    def _host_sensor_levels(self, part: dict, values: dict, sess) -> bool:
        """For sensors the host drives: put their values on the pins. True if it was one."""
        ty, pins = part.get("type"), part.get("pins", {})
        def val(k, d):
            return float(values.get(k, part.get(k, d)))
        if ty == "voltage_divider":
            g = pins.get("sig")
            if g is not None:
                volts = min(3.3, catalog.divider_voltage(part))
                if sess.running: sess.set_voltage(g, volts)
                else: sess.analog_in[g] = volts
            return True
        if ty in catalog.HOST_SENSORS:
            _l, pin, ctl, _cl, lo, hi, dflt, _u, mode, k = catalog.HOST_SENSORS[ty]
            g = pins.get(pin)
            if g is None:
                return True
            v = val(ctl, dflt)
            if mode == "v":
                volts = max(0.0, min(3.3, v * k[0] + k[1]))
                if sess.running: sess.set_voltage(g, volts)
                else: sess.analog_in[g] = volts
            else:
                lvl = (1 if v >= 0.5 else 0) if mode == "high" else (0 if v >= 0.5 else 1)
                if sess.running: sess.set_gpio(g, lvl)
                else: sess.inputs[g] = lvl
            return True
        if ty == "joystick":
            for axis, pk in (("axis_x", "vrx"), ("axis_y", "vry")):
                g = pins.get(pk)
                if g is not None:
                    volts = max(0.0, min(3.3, 1.65 + 1.65 * val(axis, 0.0)))
                    if sess.running: sess.set_voltage(g, volts)
                    else: sess.analog_in[g] = volts
            g = pins.get("sw")
            if g is not None:
                lvl = 0 if val("pressed", 0) >= 0.5 else 1
                if sess.running: sess.set_gpio(g, lvl)
                else: sess.inputs[g] = lvl
            return True
        return False

    def set_sensor(self, part: str, values: dict, persist: bool = False, origin: str = "user") -> dict:
        """Live sensor values (temperature, humidity, pressure, distance, ax.., gx..). `persist` also
        stores them as the part's start values in espsim.json."""
        p = self._need_project()
        spec = catalog.part_spec(p.part(part)["type"])
        names = {c.name: c for c in spec.controls}
        if not names:
            raise WorkspaceError(f"{part} ({spec.type}) has no sensor values")
        bad = [k for k in values if k not in names]
        if bad:
            raise WorkspaceError(f"{part} has no value {', '.join(bad)} (it has: {', '.join(names)})")
        vals = {k: max(names[k].min, min(names[k].max, float(v))) for k, v in values.items()}
        if self.session and self.session.running:
            if not self._host_sensor_levels(p.part(part), vals, self.session):
                self.session.set_part_values(part, vals)
            else:
                self.session.part_values.setdefault(part, {}).update(vals)
        if persist or not (self.session and self.session.running):
            with self.lock:
                p.update_part(part, props=vals)
                self.save_project(origin, "layout")
        self.log(origin, "set sensor", f"{part}: " + ", ".join(f"{k}={v:g}" for k, v in vals.items()))
        return {"part": part, "values": vals}

    def type_on_part(self, part: str, text: str, origin: str = "user") -> dict:
        """Characters for a part that takes text (the T-Deck keyboard, the CardKB)."""
        p = self._need_project()
        if p.part(part)["type"] not in ("tdeck_keyboard", "cardkb"):
            raise WorkspaceError(f"{part} does not take text")
        if not (self.session and self.session.running):
            raise WorkspaceError("the simulation is not running")
        self.session.send({"t": "part", "id": part, "text": text})
        self.log(origin, "type", f"{part}: {text!r}")
        return {"part": part, "typed": text}

    # ------------------------------------------------------------------ LoRa (sx1262 parts)
    def lora_log(self, limit: int = 50) -> dict:
        """The LoRa packets the SX1262 parts sent: time, part, bytes (hex and as text), frequency, SF, bandwidth."""
        s = self._sess()
        hz = float(s.hz)
        out = []
        for j in list(s.lora_sent)[-int(limit):]:
            data = bytes.fromhex(j.get("hex", ""))
            out.append({"t": round(int(j.get("cycle", 0)) / hz, 4), "part": j.get("id"), "hex": data.hex(),
                        "text": data.decode("utf-8", "replace") if all(32 <= b < 127 or b in (9, 10, 13) for b in data) else "",
                        "bytes": len(data), "freq_mhz": int(j.get("freq", 0)) / 1e6, "sf": j.get("sf"), "bw_khz": int(j.get("bw", 0)) / 1e3,
                        "sync": j.get("sync"), "power_dbm": j.get("power")})
        return {"packets": out}

    def lora_send(self, part: str, text: str | None = None, hex: str | None = None, rssi: float = -70.0, snr: float = 8.0,
                  freq_mhz: float | None = None, sf: int | None = None, bw_khz: float | None = None, origin: str = "user") -> dict:
        """A LoRa packet arriving at an SX1262 part (heard if it listens with the same settings: by default its own)."""
        p = self._need_project()
        if p.part(part)["type"] != "sx1262":
            raise WorkspaceError(f"{part} is not an sx1262 radio")
        data = bytes.fromhex(hex) if hex else (text or "").encode()
        msg = {"t": "part", "id": part, "lora_rx": data.hex(), "rssi": rssi, "snr": snr}
        if freq_mhz is not None:
            msg["freq"] = int(freq_mhz * 1e6)
        if sf is not None:
            msg["sf"] = int(sf)
        if bw_khz is not None:
            msg["bw"] = int(bw_khz * 1e3)
        self._sess().send(msg)
        self.log(origin, "lora", f"{part} <- {len(data)} bytes")
        return {"part": part, "bytes": len(data)}

    def radio_say(self, part: str, text: str, sender: str = "", origin: str = "user") -> dict:
        """A made-up node of a LoRa companion part (meshtastic) sends `text` to the channel now."""
        p = self._need_project()
        if p.part(part)["type"] != "meshtastic":
            raise WorkspaceError(f"{part} is not a LoRa companion (meshtastic)")
        if not (self.session and self.session.running):
            raise WorkspaceError("the simulation is not running")
        self.session.send({"t": "part", "id": part, "say": text, "from": sender})
        self.log(origin, "radio", f"{part}: {sender or 'a node'} says {text!r}")
        return {"part": part, "sent": text}

    def serial_read(self, since: int = 0, limit: int = 20000) -> dict:
        if not self.session:
            raise WorkspaceError("no simulation has run")
        text, off = self.session.serial_text(since, limit)
        return {"text": text, "offset": off, "sim_time": self.session.sim_time, "running": self.session.running}

    def wait_serial(self, pattern: str, timeout: float = 10.0, since: int | None = None) -> dict:
        return self._sess().wait_serial(pattern, timeout, since)

    def run_for(self, seconds: float) -> dict:
        if not 0 <= float(seconds) <= 3600:
            raise WorkspaceError("seconds: 0 to 3600 of emulated time")
        t = self._sess().run_for(seconds)
        return {"sim_time": t}

    # ------------------------------------------------------------------ pictures and video
    def board_image(self):
        return render_board(self._need_project(), self.session)

    def display_image(self, part: str):
        from PIL import Image
        s = self._sess()
        idx = s.display_index(part)
        if idx is None:
            raise WorkspaceError(f"'{part}' is not a display with a frame (displays: {', '.join(s.display_ids) or 'none'})")
        arr = s.display_image(idx)
        if arr is None:
            raise WorkspaceError(f"{part} has not drawn anything yet")
        return Image.fromarray(arr, "RGB")

    def screenshot(self, target: str = "board", path: str | None = None, scale: int = 0) -> dict:
        img = self.board_image() if target == "board" else self.display_image(target)
        if scale > 1:
            from PIL import Image
            img = img.resize((img.width * scale, img.height * scale), Image.NEAREST)
        out = Path(path) if path else (self._need_project().root / ".espsim" / "shots" / f"{target}-{time.strftime('%H%M%S')}.png")
        out.parent.mkdir(parents=True, exist_ok=True)
        img.save(out)
        if not path:                                 # the automatic ones: the newest 50 are kept
            for old in sorted(out.parent.glob("*.png"), key=lambda f: f.stat().st_mtime)[:-50]:
                old.unlink(missing_ok=True)
        buf = io.BytesIO()
        img.save(buf, "PNG")
        return {"path": str(out), "width": img.width, "height": img.height, "png_base64": base64.b64encode(buf.getvalue()).decode()}

    def start_recording(self, path: str | None = None, fps: int = 20, target: str = "board", origin: str = "user") -> dict:
        s = self._sess()
        if self.recorder:
            raise WorkspaceError("already recording")
        if not 1 <= int(fps) <= 60:
            raise WorkspaceError("fps: 1 to 60 frames a second")
        if target != "board" and s.display_index(target) is None:
            raise WorkspaceError(f"target: board, or a display ({', '.join(s.display_ids) or 'none in this circuit'})")
        out = Path(path) if path else (self._need_project().root / "recordings" / f"sim-{time.strftime('%Y%m%d-%H%M%S')}.mp4")
        out.parent.mkdir(parents=True, exist_ok=True)
        frame = (lambda: self.board_image()) if target == "board" else (lambda: self.display_image(target))
        self.recorder = VideoRecorder(out, frame, fps)
        self.recorder.start()
        self.log(origin, "recording started", str(out))
        self.emit("recording", True)
        return {"path": str(out)}

    def stop_recording(self, origin: str = "user") -> dict:
        if not self.recorder:
            raise WorkspaceError("not recording")
        res = self.recorder.stop()
        self.recorder = None
        self.log(origin, "recording saved", f"{res['path']} ({res['frames']} frames)")
        self.emit("recording", False)
        return res

    # ------------------------------------------------------------------ analyzer
    def signals(self) -> dict:
        s = self.session
        if not s:
            return {"digital": [], "analog": []}
        names = s.pin_names
        st = s.signals
        return {"digital": [{"pin": p, "name": names.get(p, ""), "edges": len(st.t.get(p, []))} for p in st.pins()],
                "analog": sorted(st.analog), "end_time": st.end_time, "dropped": st.dropped}

    def measure(self, pin: int, t0: float = 0.0, t1: float | None = None) -> dict:
        if not self.session:
            raise WorkspaceError("no simulation has run")
        if t1 is not None and t1 <= t0:
            raise WorkspaceError(f"the window ends (t1 = {t1} s) before it starts (t0 = {t0} s)")
        return self.session.signals.measure(int(pin), t0, t1)

    def decode(self, protocol: str, pins: dict, t0: float = 0.0, t1: float | None = None, options: dict | None = None,
               limit: int = 500) -> dict:
        if not self.session:
            raise WorkspaceError("no simulation has run")
        fn = DECODERS.get(protocol)
        if not fn:
            raise WorkspaceError(f"unknown protocol '{protocol}' ({', '.join(DECODERS)})")
        import inspect
        params = [n for n in list(inspect.signature(fn).parameters)[1:] if n not in ("t0", "t1")]
        unknown = [k for k in list(pins) + list(options or {}) if k not in params]
        if unknown:                                   # (a TypeError from deep inside would not say what to pass)
            raise WorkspaceError(f"{protocol} takes {', '.join(params)}; not {', '.join(unknown)}")
        required = [n for n, prm in list(inspect.signature(fn).parameters.items())[1:] if prm.default is inspect.Parameter.empty]
        missing = [n for n in required if n not in pins and n not in (options or {})]
        if missing:
            raise WorkspaceError(f"{protocol} needs {', '.join(missing)}")
        try:
            args = {k: int(v) for k, v in pins.items()}
        except (TypeError, ValueError):
            raise WorkspaceError("pins are GPIO numbers, e.g. {\"rx\": 44}")
        frames = fn(self.session.signals, **args, t0=t0, t1=t1, **(options or {}))
        return {"frames": [f.as_dict() for f in frames[:limit]], "count": len(frames)}

    def bus_log(self, t0: float = 0.0, t1: float | None = None, device: str | None = None, bus: str | None = None,
                limit: int = 200) -> dict:
        """Hardware I2C/SPI transactions with the parts, decoded to one line each."""
        if not self.session:
            raise WorkspaceError("no simulation has run")
        from .analyzer import describe_bus, merge_register_reads
        types = {q["id"]: q["type"] for q in self._need_project().parts}
        st = self.session.signals
        evs = merge_register_reads(st.bus_query(t0, t1, device, bus, limit * 2))[:limit]
        return {"devices": [{"bus": b, "device": d, "transactions": n} for b, d, n in st.bus_devices()],
                "transactions": [{"t": round(e["t"], 6), "bus": e["bus"], "device": e["dev"] or f"cs{e['addr']}",
                                  "addr": e["addr"], "dir": e["dir"], "bytes": e["len"], "what": describe_bus(e, types.get(e["dev"]))}
                                 for e in evs], "dropped": st.bus_dropped}

    def export_vcd(self, path: str | None = None) -> dict:
        if not self.session:
            raise WorkspaceError("no simulation has run")
        out = Path(path) if path else (self._need_project().root / "captures" / f"capture-{time.strftime('%Y%m%d-%H%M%S')}.vcd")
        out.parent.mkdir(parents=True, exist_ok=True)
        names = {g: f"GPIO{g}_" + v.replace(", ", "_").replace(".", "_") for g, v in self.session.pin_names.items()}
        self.session.signals.to_vcd(out, names)
        return {"path": str(out)}

    def _energy_tick(self) -> None:
        """Integrate the current estimate over emulated time (called on every engine status, several times a second)."""
        e = getattr(self, "_energy", None)
        s = self.session
        if e is None or not s:
            return
        now = s.sim_time
        if e["t"] is not None and now > e["t"]:
            try:
                p = self.power()
            except Exception:
                return
            dt = now - e["t"]
            e["mas"] += p["total_ma"] * dt
            e["secs"] += dt
            e["by_state"][p["chip_state"]] = e["by_state"].get(p["chip_state"], 0.0) + dt
        e["t"] = now

    def energy(self, reset: bool = False) -> dict:
        """What the board used since the start (or the last reset), from the current estimate integrated over emulated
        time: the average current, mAh, the time in each chip state (active, Wi-Fi, light / deep sleep) and the battery
        life at that average. Sleep counts: a sketch that sleeps most of the time shows it here."""
        e = getattr(self, "_energy", None)
        if e is None or not self.session:
            raise WorkspaceError("no simulation is running")
        secs = e["secs"]
        avg = e["mas"] / secs if secs > 0 else 0.0
        p = self.power()
        out = {"seconds": round(secs, 2), "average_ma": round(avg, 3), "mah": round(e["mas"] / 3600, 4),
               "by_state": {k: round(v, 2) for k, v in e["by_state"].items()}, "now_ma": p["total_ma"]}
        if p.get("battery") and avg > 0:
            b = p["battery"]
            out["battery_hours_at_average"] = round(b["capacity_mah"] * b["soc"] / 100 * 0.9 / avg, 1)
        if reset:
            self._energy = {"t": self.session.sim_time, "mas": 0.0, "secs": 0.0, "by_state": {}}
        return out

    def power(self, chip_state: str | None = None) -> dict:
        """A rough power budget: typical currents of the chip and each part from their live state, and battery life."""
        from .power import estimate
        if chip_state not in (None, "active", "wifi", "ble", "light_sleep", "deep_sleep"):
            raise WorkspaceError("chip_state: active, wifi, ble, light_sleep or deep_sleep")
        p = self._need_project()
        live = (self.session.parts if self.session and self.session.running else {}) or {}
        st = self.session.snapshot() if self.session and self.session.running else {}
        wifi = bool(p.data["sim"].get("wifi")) and bool(self.session and self.session.running)
        ble = bool(p.data["sim"].get("ble")) and bool(self.session and self.session.running)
        sleep = int((st.get("stat") or {}).get("sleep") or 0)           # the engine says: 1 light, 2 deep
        state = chip_state or {1: "light_sleep", 2: "deep_sleep"}.get(sleep, "active")
        return estimate(p, live, state, wifi, ble)

    def inject_fault(self, part: str, fault: str = "nack", origin: str = "user") -> dict:
        """Make a part misbehave while the simulation runs: "nack" = it stops answering on I2C (a loose wire, a dead
        sensor), "write_fail" = an SD card's writes fail (a worn-out card), "none" = it works again."""
        if fault not in ("nack", "write_fail", "none"):
            raise WorkspaceError("fault: nack, write_fail or none")
        if fault == "write_fail" and self._need_project().part(part).get("type") != "sd_card":
            raise WorkspaceError("write_fail is for an sd_card")
        self._need_project().part(part)
        self._sess().send({"t": "part", "id": part, "fault": fault})
        self.log(origin, "fault", f"{part}: {fault}")
        return {"part": part, "fault": fault}

    def adc_noise(self, mv: float = 20.0, origin: str = "user") -> dict:
        """Noise on every ADC reading (standard deviation in mV, 0 = off): see how the firmware filters it."""
        mv = max(0.0, min(500.0, float(mv)))
        self._sess().send({"t": "adc_noise", "mv": mv})
        self.log(origin, "fault", f"ADC noise {mv:g} mV")
        return {"adc_noise_mv": mv}

    def wifi_conditions(self, signal_dbm: float | None = None, loss_pct: float = 0, origin: str = "user") -> dict:
        """A weak Wi-Fi signal (the access points' RSSI in dBm, -30 strong to -95 barely there; None = the
        default -40) and lost packets (the percentage of data frames dropped each way): test reconnects, retries
        and timeouts. Association and the key exchange always get through."""
        sig = None if signal_dbm in (None, "") else int(max(-100, min(-20, float(signal_dbm))))
        loss = int(max(0, min(100, float(loss_pct or 0))))
        self._sess().send({"t": "wifi_conditions", "signal": "" if sig is None else sig, "loss": loss})
        self.log(origin, "fault", f"Wi-Fi signal {'-40 (default)' if sig is None else sig} dBm, {loss} % packets lost")
        return {"signal_dbm": sig if sig is not None else -40, "loss_pct": loss}

    def profile(self, reset: bool = False, origin: str = "user") -> dict:
        """Where the firmware spends its CPU time: functions by their share of the instructions executed since the
        start (or the last reset). Needs the profiler on (set_sim_config(profile=True), then a restart)."""
        r = self._sess().profile(reset=reset)
        if not r["available"]:
            raise WorkspaceError("the profiler is off: turn it on (Simulation > Profile, or set_sim_config profile=true) "
                                 "and restart the simulation")
        if reset:
            self.log(origin, "profile", "counts reset")
        return r

    def coverage(self) -> dict:
        """Which lines of the sketch ran since the start (or the last profile reset), and how often; the lines with
        code that never ran. Needs the profiler on, like profile()."""
        s = self._sess()
        if not s.opt.profile:
            raise WorkspaceError("coverage needs the profiler: turn it on (Simulation > Profile, or set_sim_config "
                                 "profile=true) and restart the simulation")
        if not s.fw.elf:
            raise WorkspaceError("no ELF file for this build (coverage needs its debug information)")
        from . import coverage
        elf = Path(s.fw.elf)
        sketch = elf.parent.parent / elf.name.split(".")[0]
        return coverage.line_coverage(elf, elf.with_name(elf.name[:-4] + ".map"), s.opt.chip, s.blocks(), sketch)

    def setup_vscode(self, port: int = 3333, origin: str = "user") -> dict:
        """VS Code for this project: .vscode/launch.json (debug through espSim's GDB server: Debug > GDB
        server first), c_cpp_properties.json (IntelliSense from the build's compile_commands.json) and tasks.json (a
        headless run). Entries of espSim's own are added or replaced; the others stay."""
        from .crash import addr2line_for
        from .gdbserver import gdb_for
        p = self._need_project()
        chip = p.board.chip
        tool = addr2line_for(chip)
        gpp = tool.with_name(tool.name.replace("addr2line", "g++")) if tool else None
        gdb = gdb_for(chip)
        elf = p.build_dir / f"{p.sketch_dir.name}.ino.elf" if p.framework == "arduino" else next(p.build_dir.glob("*.elf"), p.build_dir / "app.elf")
        cc = p.root / ".espsim" / "compile_commands.json"
        if p.framework != "arduino" and (p.build_dir / "compile_commands.json").exists():
            cc = p.build_dir / "compile_commands.json"
        if p.framework == "arduino" and not cc.exists():            # e.g. the firmware came from the build cache
            self.builders["arduino"].compilation_database(p)
        vs = p.root / ".vscode"
        vs.mkdir(exist_ok=True)
        launch = {"name": "espSim (GDB)", "type": "cppdbg", "request": "launch", "program": str(elf),
                  "cwd": "${workspaceFolder}", "MIMode": "gdb", "miDebuggerPath": str(gdb or "gdb"),
                  "miDebuggerServerAddress": f"localhost:{port}", "stopAtEntry": False,
                  "setupCommands": [{"text": "set remote hardware-watchpoint-limit 2"}]}
        try:
            moved = (p.root / ".espsim" / "build-origin").read_text().strip()
            if moved:
                launch["sourceFileMap"] = {moved: str(p.sketch_dir.resolve())}
        except OSError:
            pass
        cpp = {"name": "espSim", "compileCommands": str(cc), "compilerPath": str(gpp) if gpp and gpp.exists() else "",
               "cStandard": "c17", "cppStandard": "gnu++17", "intelliSenseMode": "linux-gcc-x86"}
        task = {"label": "espSim: run headless", "type": "shell",
                "command": f"{paths.ROOT / 'espsim.sh'} run ${{workspaceFolder}} --timeout 30", "problemMatcher": []}
        written, kept = [], []
        for name, key, entry, top, ident in (("launch.json", "configurations", launch, {"version": "0.2.0"}, "name"),
                                             ("c_cpp_properties.json", "configurations", cpp, {"version": 4}, "name"),
                                             ("tasks.json", "tasks", task, {"version": "2.0.0"}, "label")):
            f = vs / name
            try:
                data = json.loads(f.read_text()) if f.exists() else dict(top)
            except ValueError:                                  # comments or a typo: leave the user's file alone
                kept.append(f"{name} (not plain JSON: add the espSim entry by hand)")
                continue
            items = [e for e in data.get(key, []) if e.get(ident) != entry[ident]]
            data[key] = items + [entry]
            f.write_text(json.dumps(data, indent=2) + "\n")
            written.append(name)
        self.log(origin, "vscode", f"set up {', '.join(written)}")
        return {"folder": str(vs), "written": written, "left_alone": kept,
                "note": "" if cc.exists() else "build once: IntelliSense uses the build's compile_commands.json"}

    @staticmethod
    def _sketch_dir_in_elf(elf: Path, chip: str) -> str | None:
        """The sketch folder the debug info names: where setup() was compiled from."""
        import subprocess
        from .crash import addr2line_for
        tool = addr2line_for(chip)
        nm = tool.with_name(tool.name.replace("addr2line", "nm")) if tool else None
        if not nm or not nm.exists():
            return None
        try:
            out = subprocess.run([str(nm), "--defined-only", str(elf)], capture_output=True, text=True, timeout=60,
                                 stdin=subprocess.DEVNULL).stdout
            addr = next((l.split()[0] for l in out.splitlines() if l.endswith((" setup", " _Z5setupv"))), None)
            if not addr:
                return None
            loc = subprocess.run([str(tool), "-e", str(elf), "0x" + addr], capture_output=True, text=True, timeout=60,
                                 stdin=subprocess.DEVNULL).stdout.strip()
        except (OSError, subprocess.TimeoutExpired):
            return None
        f = loc.rsplit(":", 1)[0]
        return str(Path(f).parent) if f.startswith("/") else None

    def start_gdb(self, port: int = 3333, origin: str = "user") -> dict:
        """A GDB server for the running simulation (needs the debug mode: set_sim_config(gdb=True), then a restart).
        Connect with the toolchain's GDB: target remote :PORT, with the build's ELF file."""
        s = self._sess()
        if not s.opt.gdb:
            raise WorkspaceError("the simulation is not in debug mode: set_sim_config(gdb=True) (Debug > GDB server "
                                 "in the app) and restart it")
        from .gdbserver import GdbServer, gdb_for
        if getattr(self, "gdb_server", None):
            self.gdb_server.close()
        self.gdb_server = GdbServer(s, s.opt.chip, port)
        gdb = gdb_for(s.opt.chip)
        self.log(origin, "gdb", f"GDB server on port {self.gdb_server.port}")
        p = self._need_project()
        # a firmware from the build cache was compiled in another copy: its debug info names that copy's sources
        moved = None
        try:
            moved = (p.root / ".espsim" / "build-origin").read_text().strip() or None
        except OSError:
            moved = self._sketch_dir_in_elf(Path(s.fw.elf), s.opt.chip) if s.fw.elf else None
        if moved and Path(moved).resolve() == p.sketch_dir.resolve():
            moved = None
        subst = f" -ex 'set substitute-path {moved} {p.sketch_dir.resolve()}'" if moved else ""
        from .sim import rom_elf
        rom = rom_elf(s.opt.chip)
        return {"port": self.gdb_server.port, "elf": str(s.fw.elf), "gdb": str(gdb) if gdb else None,
                "rom_elf": str(rom) if rom else None,
                "source_map": {moved: str(p.sketch_dir.resolve())} if moved else {},
                "command": f"{gdb or 'gdb'} {s.fw.elf}{subst} -ex 'target remote :{self.gdb_server.port}'"}

    def brownout(self, origin: str = "user") -> dict:
        """The supply sags below the brown-out level: the detector's message, then a reset with the brown-out cause
        (esp_reset_reason() returns ESP_RST_BROWNOUT), as when a battery runs low or a motor pulls the rail down."""
        self._sess().send({"t": "brownout"})
        self.log(origin, "fault", "brown-out")
        return {"ok": True}

    def step(self, ms: float = 1.0, origin: str = "user") -> dict:
        """Run `ms` emulated milliseconds, then pause (to look at a moment closely)."""
        s = self._sess()
        if not 0 < float(ms) <= 60000:
            raise WorkspaceError("ms: more than 0, up to 60000")
        t = s.step(ms)
        self.log(origin, "step", f"{ms:g} ms -> t = {t:.4f} s")
        return {"sim_time": t, "paused": s.paused}

    def set_speed(self, speed: float, origin: str = "user") -> dict:
        """How fast the simulation runs: emulated seconds per wall second (0.01..100; 1 = real time)."""
        s = self._sess()
        s.set_speed(speed)
        self.log(origin, "speed", f"x{s.speed:g}")
        return {"speed": s.speed}

    def save_pcap(self, path: str | None = None) -> dict:
        """The firmware's Wi-Fi traffic (Ethernet frames through the virtual network) as a pcap for Wireshark."""
        if not self.session:
            raise WorkspaceError("no simulation has run")
        out = Path(path) if path else (self._need_project().root / "captures" / f"wifi-{time.strftime('%Y%m%d-%H%M%S')}.pcap")
        out.parent.mkdir(parents=True, exist_ok=True)
        return self.session.save_pcap(out)

    def save_audio(self, path: str | None = None, seconds: float | None = None) -> dict:
        """The sound the firmware played over I2S, as a WAV file."""
        if not self.session:
            raise WorkspaceError("no simulation has run")
        if not self.session.audio_total:
            raise WorkspaceError("no audio yet: the firmware has not played anything over I2S")
        out = Path(path) if path else (self._need_project().root / "captures" / f"audio-{time.strftime('%Y%m%d-%H%M%S')}.wav")
        out.parent.mkdir(parents=True, exist_ok=True)
        return self.session.save_wav(out, seconds)

    def export_sigrok(self, path: str | None = None, samplerate: int = 1_000_000, t0: float = 0.0, t1: float | None = None) -> dict:
        """The capture as a sigrok session (.sr) for PulseView: its protocol decoders work on it."""
        if not self.session:
            raise WorkspaceError("no simulation has run")
        out = Path(path) if path else (self._need_project().root / "captures" / f"capture-{time.strftime('%Y%m%d-%H%M%S')}.sr")
        out.parent.mkdir(parents=True, exist_ok=True)
        names = {g: f"GPIO{g}_" + v.replace(", ", "_").replace(".", "_") for g, v in self.session.pin_names.items()}
        try:
            self.session.signals.to_sigrok(out, names, int(samplerate), t0, t1)
        except ValueError as e:
            raise WorkspaceError(str(e))
        return {"path": str(out)}

    # ------------------------------------------------------------------ hardware
    def list_ports(self) -> list[dict]:
        return flasher.list_ports()

    def flash(self, port: str | None = None, baud: int | None = None, erase: bool = False, origin: str = "user") -> dict:
        p = self._need_project()
        port = port or p.data["flash"].get("port")
        if not port:
            ports = [x for x in flasher.list_ports() if x["likely_esp"]] or flasher.list_ports()
            if not ports:
                raise WorkspaceError("no serial port found: connect the board over USB")
            port = ports[0]["device"]
        fw = self.current_firmware()                  # (never an old build, nor one for another board)
        if fw is None:
            res = self.build(origin=origin)
            if not res["ok"]:
                errs = "\n".join(f"{d['file']}:{d['line']}: {d['message']}" for d in res["diagnostics"] if d["level"] == "error")
                raise WorkspaceError("build failed, nothing was flashed:\n" + (errs[:3000] or (res.get("log_tail") or "")[-2000:]))
            fw = self.last_build.firmware
        if self.monitor:
            self.monitor.close(); self.monitor = None
        self.log(origin, "flash", f"{port} @ {baud or p.data['flash']['baud']}")
        ok, text = flasher.flash(fw, port, p.board.chip, baud or p.data["flash"]["baud"], on_line=lambda l: self.emit("flash_line", l), erase=erase)
        if ok and p.framework == "micropython":            # MicroPython's firmware is on; now the project's files
            from . import mpy
            try:
                lines: list[str] = []
                n = mpy.deploy_to_port(port, p.sketch_dir, on_line=lambda l: (lines.append(l), self.emit("flash_line", l)))
                text += "\n" + "\n".join(lines) + f"\n{n} file(s) written to the board; main.py runs"
            except Exception as e:
                ok = False
                text += f"\nMicroPython: the files could not be written ({e})"
        self.log(origin, "flash " + ("done" if ok else "FAILED"), port)
        self.emit("flash_done", ok)
        return {"ok": ok, "port": port, "output": text}

    # ------------------------------------------------------------------ saved states and rewind
    # A state is this run's starting point (the flash and input levels it started with) plus every input since, up to
    # a time: restoring starts the same firmware again and replays the inputs at their emulated times, as fast as the
    # engine goes (up to 100x). The emulation is deterministic for what happens inside it; traffic from outside (a PC
    # talking to a forwarded port, the internet) and the SD card are not rewound.
    def _states_dir(self) -> Path:
        return self._need_project().root / ".espsim" / "states"

    def _fw_hash(self) -> str:
        import hashlib
        fw = self.last_build.firmware if self.last_build and self.last_build.ok else None
        return hashlib.sha256(Path(fw.app).read_bytes()).hexdigest()[:16] if fw else ""

    def save_state(self, name: str | None = None, origin: str = "user") -> dict:
        """Save the running simulation's state under a name (default: the time)."""
        import json, time as _t
        s = self._sess()
        if getattr(self, "_inputs", None) is None:
            raise WorkspaceError("no run to save: start the simulation")
        t = s.sim_time
        name = self._state_name(name or f"t{t:.1f}s")
        d = self._states_dir(); d.mkdir(parents=True, exist_ok=True)
        meta = {"name": name, "sim_time": t, "saved": _t.time(), "firmware": self._fw_hash(),
                "levels": {"inputs": {str(k): v for k, v in self._run_levels["inputs"].items()},
                           "analog_in": {str(k): v for k, v in self._run_levels["analog_in"].items()},
                           "part_values": self._run_levels["part_values"]},
                "inputs": [[ti, n, kw] for ti, n, kw in self._inputs if ti <= t]}
        paths.atomic_write(d / f"{name}.json", json.dumps(meta, default=str).encode())
        if getattr(self, "_run_flash", None) is not None:
            paths.atomic_write(d / f"{name}.flash.z", self._run_flash)
        self.log(origin, "state saved", f"{name} at {t:.2f} s ({len(meta['inputs'])} inputs)")
        return {"name": name, "sim_time": t, "inputs": len(meta["inputs"])}

    def list_states(self) -> list[dict]:
        import json
        out = []
        d = self._states_dir()
        for f in sorted(d.glob("*.json")) if d.exists() else []:
            try:
                m = json.loads(f.read_text())
                out.append({"name": m["name"], "sim_time": m["sim_time"], "inputs": len(m["inputs"]), "saved": m.get("saved")})
            except (OSError, ValueError, KeyError):
                pass
        return out

    @staticmethod
    def _state_name(name: str) -> str:
        """A saved state's name, checked: it becomes a file name in .espsim/states (no "..", no slashes)."""
        import re
        if not re.fullmatch(r"[\w\-][\w.\-]{0,39}", str(name)) or ".." in str(name):
            raise WorkspaceError("a state name: letters, digits, . _ - (40 at most)")
        return str(name)

    def delete_state(self, name: str) -> dict:
        d = self._states_dir()
        name = self._state_name(name)
        if not (d / f"{name}.json").exists():
            raise WorkspaceError(f"no saved state '{name}' (list_states lists them)")
        for f in (d / f"{name}.json", d / f"{name}.flash.z"):
            f.unlink(missing_ok=True)
        return {"deleted": name}

    def _replay_to(self, meta: dict, origin: str, resume: bool = True) -> dict:
        import time as _t
        fw_now = self._fw_hash()
        if meta.get("firmware") and fw_now and meta["firmware"] != fw_now:
            raise WorkspaceError("the firmware changed since that state was saved: it can't be replayed")
        speed0 = self.session.speed if self.session else 1.0
        t0 = _t.time()
        self._replay = meta
        try:
            self.start_sim(build_first=False, origin=origin)
        finally:
            self._replay = None
        s = self._sess()
        s.set_speed(100)                       # (as fast as the engine goes)

        def to(t):                             # paused exactly at emulated time t
            gap = t - s.sim_time
            if gap > 1e-6:
                s.step(gap * 1000.0, timeout=gap * 30 + 10)
        try:
            s.step(0.001)                      # paused from here on: each input at its exact time
            s.replaying = True                 # (inputs that wait, like typing, step exactly too)
            for ti, name, kw in meta["inputs"]:
                to(ti)
                getattr(self, name)(**kw)
            to(meta["sim_time"])
        finally:
            s.replaying = False
            s.set_speed(speed0)
        if resume:
            s.resume()
        return {"sim_time": s.sim_time, "inputs": len(meta["inputs"]), "replayed_in": round(_t.time() - t0, 1)}

    def restore_state(self, name: str, resume: bool = True, origin: str = "user") -> dict:
        """Back to a saved state: the firmware restarted and its inputs replayed up to the saved time."""
        import json, zlib
        d = self._states_dir()
        name = self._state_name(name)
        f = d / f"{name}.json"
        if not f.exists():
            raise WorkspaceError(f"no saved state '{name}' (list_states lists them)")
        meta = json.loads(f.read_text())
        fl = d / f"{name}.flash.z"
        meta["flash"] = zlib.decompress(fl.read_bytes()) if fl.exists() else None
        res = self._replay_to(meta, origin, resume)
        self.log(origin, "state restored", f"{name}: {res['inputs']} inputs replayed to {res['sim_time']:.2f} s in {res['replayed_in']} s")
        return dict(res, name=name)

    def rewind(self, seconds: float = 5.0, resume: bool = True, origin: str = "user") -> dict:
        """Back by some seconds of emulated time in this run (replayed from its start)."""
        import zlib
        s = self._sess()
        if getattr(self, "_inputs", None) is None:
            raise WorkspaceError("no run to rewind: start the simulation")
        target = max(0.0, s.sim_time - float(seconds))
        meta = {"sim_time": target, "firmware": "", "inputs": [list(x) for x in self._inputs if x[0] <= target],
                "levels": {"inputs": dict(self._run_levels["inputs"]), "analog_in": dict(self._run_levels["analog_in"]),
                           "part_values": self._run_levels["part_values"]},
                "flash": zlib.decompress(self._run_flash) if getattr(self, "_run_flash", None) else None}
        res = self._replay_to(meta, origin, resume)
        self.log(origin, "rewind", f"{seconds:g} s back: now at {res['sim_time']:.2f} s")
        return res

    # ------------------------------------------------------------------ recorded tests
    def record_test(self, on: bool = True, origin: str = "user") -> dict:
        """Start (on) or stop recording the inputs given to the running simulation, to save them as a test."""
        if on:
            if not (self.session and self.session.running):
                raise WorkspaceError("start the simulation first")
            self._recording = {"t0": self.session.sim_time, "steps": [], "serial0": self.session.serial_total}
            return {"recording": True}
        rec = getattr(self, "_recording", None)
        self._recording = None
        if rec is not None:
            self._last_recording = rec
            rec["end"] = self.session.sim_time if self.session else rec["t0"]
            rec["screens"] = {}
            if self.session:
                for pid in (q["id"] for q in self._need_project().parts if catalog.PARTS.get(q.get("type")) and catalog.PARTS[q["type"]].display):
                    try:
                        rec["screens"][pid] = self.display_image(pid)
                    except Exception:
                        pass
            rec["serial"] = self.session.serial_text(rec["serial0"], 200000)[0] if self.session else ""
        return {"recording": False, "steps": len(rec["steps"]) if rec else 0}

    def save_recorded_test(self, path: str | None = None) -> dict:
        """The last recording as a pytest file: the same inputs at the same emulated times, then checks that the
        last lines the firmware printed show up again."""
        rec = getattr(self, "_last_recording", None)
        if not rec:
            raise WorkspaceError("nothing recorded (record_test on, use the simulation, record_test off)")
        p = self._need_project()
        out = Path(path) if path else p.root / "tests" / "test_recorded.py"
        out.parent.mkdir(parents=True, exist_ok=True)
        lines = [l.strip() for l in rec["serial"].splitlines() if len(l.strip()) >= 4][-3:]
        body = ['"""Recorded with espSim (Simulation > Record a test). Run: pytest ' + out.name + '"""',
                "from espsim.service import Workspace", "", "PROJECT = " + repr(str(p.root)), "", "",
                "def test_recorded():", "    ws = Workspace(headless=True)", "    try:", "        ws.open_project(PROJECT)",
                "        ws.start_sim()", f"        ws.run_for({rec['t0']:.3f})"]
        t = rec["t0"]
        for when, name, kwargs in rec["steps"]:
            if when > t + 0.0005:
                body.append(f"        ws.run_for({when - t:.3f})")
                t = when
            args = ", ".join(f"{k}={v!r}" for k, v in kwargs.items())
            body.append(f"        ws.{name}({args})")
        body.append(f"        ws.run_for({max(0.2, rec['end'] - t):.3f})")
        body.append("        out = ws.serial_read(0, 1000000)[\"text\"]")
        for pid, img in (rec.get("screens") or {}).items():
            ref = out.with_name(f"{out.stem}_{pid}.png")
            img.save(ref)
            body.insert(1, "import numpy as np\nfrom PIL import Image") if "import numpy" not in body[1] else None
            body.append(f"        ref = np.asarray(Image.open({str(ref)!r}).convert('RGB')).astype(int)")
            body.append(f"        now = np.asarray(ws.display_image({pid!r}).convert('RGB')).astype(int)")
            body.append(f"        assert now.shape == ref.shape and np.abs(now - ref).mean() < 6, 'the {pid} screen differs'")
        for l in lines:
            body.append(f"        assert {l!r} in out")
        body += ["    finally:", "        ws.stop_sim()", "        ws.watcher.stop()", ""]
        out.write_text("\n".join(body))
        return {"path": str(out), "steps": len(rec["steps"]), "checks": len(lines) + len(rec.get("screens") or {})}


def _recorded(name):
    """Wrap an input method so a recording notes it (top-level calls only, not the ones it makes itself)."""
    fn = getattr(Workspace, name)

    def wrapper(self, *args, **kwargs):
        rec = getattr(self, "_recording", None)
        log = getattr(self, "_inputs", None)
        if (rec is not None or log is not None) and kwargs.get("origin", "user") != "silent" and self.session:
            import inspect
            bound = inspect.signature(fn).bind(self, *args, **kwargs)
            bound.apply_defaults()
            kw = {k: v for k, v in bound.arguments.items() if k not in ("self", "origin")}
            if rec is not None:
                rec["steps"].append((self.session.sim_time, name, kw))
            if log is not None:
                log.append((self.session.sim_time, name, kw))
        return fn(self, *args, **kwargs)
    wrapper.__name__ = fn.__name__
    wrapper.__doc__ = fn.__doc__
    return wrapper


for _n in ("press", "release", "set_switch", "set_voltage", "serial_send", "touch", "press_key", "type_keys", "type_text",
           "turn_encoder", "set_sensor", "radio_say", "type_on_part", "inject_fault", "adc_noise", "wifi_conditions", "brownout",
           "reset", "lora_send"):
    setattr(Workspace, _n, _recorded(_n))
