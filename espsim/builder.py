"""Firmware builds. Arduino (arduino-cli) today; the `Builder` interface is what ESP-IDF,
PlatformIO and MicroPython builders will implement later."""
from __future__ import annotations

import json
import re
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from . import paths

DIAG_RE = re.compile(r"^(?P<file>(?:[A-Za-z]:)?[^:\s][^:]*):(?P<line>\d+):(?:(?P<col>\d+):)?\s*(?P<level>fatal error|error|warning|note):\s*(?P<msg>.*)$")
ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")


def debug_build(project) -> bool:
    """Arduino builds for the debugger (the project's debug mode, sim "gdb": true) use -Og: variables are not
    optimized away and steps follow the lines as written."""
    return bool(project.data.get("sim", {}).get("gdb")) and project.framework != "esp-idf"


@dataclass
class Diagnostic:
    file: str
    line: int
    col: int
    level: str
    message: str

    def as_dict(self) -> dict:
        return self.__dict__.copy()


@dataclass
class Firmware:
    """The images the simulator and the flasher take."""
    bootloader: Path
    partitions: Path
    app: Path
    elf: Path | None
    merged: Path | None = None
    whole: bool = False                    # merged is the whole image (MicroPython's firmware), written at whole_at
    whole_at: int = 0                      # (where the chip's bootloader goes: 0x1000 on the classic ESP32)

    def exists(self) -> bool:
        return self.bootloader.exists() and self.partitions.exists() and self.app.exists()

    def as_dict(self) -> dict:
        return {k: (str(v) if v else None) for k, v in self.__dict__.items()}


@dataclass
class BuildResult:
    ok: bool
    seconds: float
    firmware: Firmware | None
    diagnostics: list[Diagnostic] = field(default_factory=list)
    log: str = ""
    size: dict = field(default_factory=dict)

    def as_dict(self, log_tail: int = 4000) -> dict:
        return {"ok": self.ok, "seconds": round(self.seconds, 2), "firmware": self.firmware.as_dict() if self.firmware else None,
                "diagnostics": [d.as_dict() for d in self.diagnostics], "size": self.size,
                "log_tail": self.log[-log_tail:]}


class IdfBuilder:
    """ESP-IDF projects (CMakeLists.txt + main/) built with idf.py from tools/esp-idf."""

    def __init__(self):
        self.idf_path = paths.idf_path()
        self.tools_path = paths.idf_tools_path()
        self._env: dict | None = None
        self._proc: subprocess.Popen | None = None
        self._lock = threading.Lock()

    def available(self) -> tuple[bool, str]:
        if not (self.idf_path / "tools" / "idf.py").exists():
            return False, f"ESP-IDF not found at {self.idf_path} (run tools/setup.sh --idf)"
        return True, "ok"

    def env(self) -> dict:
        """The environment export.sh sets up, captured once."""
        if self._env is None:
            import os
            if os.name == "nt":
                raise RuntimeError("ESP-IDF projects are not available on Windows yet: use Arduino or MicroPython "
                                   "projects, or Linux (WSL2 works) for ESP-IDF")
            # a temporary folder of our own: export.sh's activation writes to $TMPDIR/esp_idf_activate_$USER,
            # which another user (root, a CI runner) may already own in a shared /tmp
            tmp = self.tools_path / "tmp"
            tmp.mkdir(parents=True, exist_ok=True)
            base = {**os.environ, "IDF_PATH": str(self.idf_path), "IDF_TOOLS_PATH": str(self.tools_path), "TMPDIR": str(tmp)}
            r = subprocess.run(["bash", "-c", f'. "{self.idf_path}/export.sh" >/dev/null 2>&1 && env -0'],
                               capture_output=True, env=base, timeout=300, stdin=subprocess.DEVNULL)
            if r.returncode != 0:
                raise RuntimeError("ESP-IDF environment failed: " + r.stderr.decode(errors="replace")[-1500:])
            env = dict(item.split("=", 1) for item in r.stdout.decode(errors="replace").split("\0") if "=" in item)
            env["ESPSIM_TOOLS"] = str(paths.TOOLS)      # (for projects that use espSim's Arduino core or libraries)
            self._env = env
        return self._env

    def _run(self, args: list[str], cwd: Path, on_line, lines: list[str]) -> int:
        with self._lock:
            self._proc = subprocess.Popen(args, cwd=cwd, env=self.env(), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                          text=True, bufsize=1)
        proc = self._proc
        assert proc.stdout
        for raw in proc.stdout:
            line = ANSI_RE.sub("", raw.rstrip("\n"))
            lines.append(line)
            if on_line:
                on_line(line)
        rc = proc.wait()
        with self._lock:
            self._proc = None
        return rc

    # files in an IDF project folder that are made by the build, not written by people: not part of the cache key
    _GENERATED = ("build/", "managed_components/")
    _GENERATED_FILES = {"sdkconfig", "sdkconfig.old"}

    def cache_key(self, project) -> str:
        """What goes into the build: the project folder, the folders it declares in "build_inputs" (sources it shares
        with another build, e.g. ["sketch"]), the target, ESP-IDF itself and the Arduino libraries folder."""
        import hashlib
        h = hashlib.sha256()
        h.update(f"idf-v1|{project.board.idf_target}|{self.idf_path}|".encode())
        try:
            h.update(str((self.idf_path / "tools" / "idf.py").stat().st_mtime_ns).encode())
            h.update((self.idf_path / "version.txt").read_bytes() if (self.idf_path / "version.txt").exists() else b"")
        except OSError:
            pass
        dirs = [project.sketch_dir] + [project.root / d for d in project.data.get("build_inputs", [])]
        for i, d in enumerate(dirs):
            if not d.is_dir():
                continue
            h.update(f"|dir{i}|".encode())
            for f in sorted(d.rglob("*")):
                rel = f.relative_to(d).as_posix()
                if not f.is_file() or "/." in "/" + rel:
                    continue
                if i == 0 and (rel.startswith(self._GENERATED) or rel in self._GENERATED_FILES):
                    continue
                h.update(rel.encode() + b"\0")
                h.update(hashlib.sha256(f.read_bytes()).digest())
        h.update(BuildCache._tree_state(paths.TOOLS / "arduino-user" / "libraries", 1).encode())
        return "idf-" + h.hexdigest()[:32]

    def _prebuild(self, project, on_line, lines) -> int:
        """The project's "prebuild" command (a list: program and arguments, run in the project folder), if any:
        e.g. fetching components the build needs."""
        cmd = project.data.get("prebuild")
        if not cmd:
            return 0
        import sys
        args = [sys.executable if a == "python3" else a for a in cmd]
        return self._run(args, project.root, on_line, lines)

    def compile(self, project, on_line: Callable[[str], None] | None = None, clean: bool = False) -> BuildResult:
        ok, why = self.available()
        if not ok:
            return BuildResult(False, 0.0, None, log=why)
        t0 = time.time()
        src = project.sketch_dir
        lines0: list[str] = []
        if self._prebuild(project, on_line, lines0) != 0:
            return BuildResult(False, time.time() - t0, None, log="the project's prebuild step failed:\n" + "\n".join(lines0[-40:]))
        # the build cache: identical sources built before come back without compiling (a fresh test copy, a reopen)
        bc = BuildCache()
        key = None
        if not clean and bc.enabled:
            try:
                key = self.cache_key(project)
            except OSError:
                key = None
            hit = bc.get_dir(key, project.build_dir) if key else None
            if hit is not None:
                name = hit.get("name", "app")
                out = project.build_dir
                fw = Firmware(out / "bootloader.bin", out / "partition-table.bin", out / f"{name}.bin", out / f"{name}.elf",
                              out / "merged.bin" if (out / "merged.bin").exists() else None)
                if fw.app.exists():
                    note = f"identical sources were built before: the firmware comes from the build cache ({bc.root / key})"
                    if on_line:
                        on_line(note)
                    return BuildResult(True, time.time() - t0, fw, [], note + "\n" + hit.get("log", ""), hit.get("size", {}))
        bdir = project.root / ".espsim" / "idf-build"
        target = project.board.idf_target
        lines: list[str] = []
        mark = bdir / ".espsim-target"
        if clean or (mark.exists() and mark.read_text().strip() != target):
            import shutil
            shutil.rmtree(bdir, ignore_errors=True)
            sdk = src / "sdkconfig"
            if sdk.exists() and mark.exists():
                sdk.unlink()                   # the old target's configuration
        bdir.mkdir(parents=True, exist_ok=True)
        py = self.env().get("IDF_PYTHON_ENV_PATH", "")
        python = str(Path(py) / "bin" / "python") if py else "python3"
        idf = [python, str(self.idf_path / "tools" / "idf.py"), "-C", str(src), "-B", str(bdir)]
        rc = self._run(idf + [f"-DIDF_TARGET={target}", "build"], src, on_line, lines)
        diags: list[Diagnostic] = []
        for line in lines:
            m = DIAG_RE.match(line)
            if m:
                diags.append(Diagnostic(m["file"], int(m["line"]), int(m["col"] or 0), m["level"].replace("fatal error", "error"), m["msg"]))
        if rc != 0 and not any(d.level == "error" for d in diags):
            # errors without a file:line (the linker's: "undefined reference to ..."), so the failure says why
            for line in lines:
                m = re.search(r"(undefined reference to .*|multiple definition of .*|region .* overflowed.*|CMake Error at .*"
                              r"|.* is invalid for .*)", line)
                if m:
                    diags.append(Diagnostic("", 0, 0, "error", m[1][:300]))
                    if len([d for d in diags if d.level == "error"]) >= 20:
                        break
        fw = None
        size: dict = {}
        if rc == 0:
            mark.write_text(target)
            desc = json.loads((bdir / "project_description.json").read_text())
            name = desc.get("project_name", "app")
            out = project.build_dir
            out.mkdir(parents=True, exist_ok=True)
            import shutil
            for srcf, dst in ((bdir / "bootloader" / "bootloader.bin", "bootloader.bin"),
                              (bdir / "partition_table" / "partition-table.bin", "partition-table.bin"),
                              (bdir / f"{name}.bin", f"{name}.bin"), (bdir / f"{name}.elf", f"{name}.elf")):
                shutil.copy2(srcf, out / dst)
            merged = out / "merged.bin"
            self._run(idf + ["merge-bin", "-o", str(merged)], src, None, [])
            fw = Firmware(out / "bootloader.bin", out / "partition-table.bin", out / f"{name}.bin", out / f"{name}.elf",
                          merged if merged.exists() else None)
            log = "\n".join(lines)
            m = re.search(r"binary size (0x[0-9a-f]+) bytes\. Smallest app partition is (0x[0-9a-f]+) bytes", log)
            if m:
                used, part = int(m[1], 16), int(m[2], 16)
                size = {"flash_bytes": used, "flash_pct": round(100 * used / part)}
            if key and not any(d.level == "error" for d in diags):
                bc.put_dir(key, out, [f for f in (fw.bootloader, fw.partitions, fw.app, fw.elf, fw.merged) if f],
                           {"name": name, "size": size, "log": log[-4000:]})
        return BuildResult(fw is not None, time.time() - t0, fw, diags, "\n".join(lines), size)

    def cancel(self) -> None:
        with self._lock:
            if self._proc and self._proc.poll() is None:
                self._proc.terminate()

    def menuconfig_command(self, project) -> list[str]:
        py = self.env().get("IDF_PYTHON_ENV_PATH", "")
        python = str(Path(py) / "bin" / "python") if py else "python3"
        return [python, str(self.idf_path / "tools" / "idf.py"), "-C", str(project.sketch_dir), "-B",
                str(project.root / ".espsim" / "idf-build"), f"-DIDF_TARGET={project.board.idf_target}", "menuconfig"]

    # libraries are Arduino's concept; IDF components come with idf_component.yml
    def lib_search(self, query: str, limit: int = 25) -> list[dict]:
        raise RuntimeError("ESP-IDF projects take components through main/idf_component.yml (idf.py add-dependency)")

    lib_list = lambda self: []                           # noqa: E731

    def lib_install(self, name: str, on_line=None) -> tuple[bool, str]:
        return False, "ESP-IDF projects take components through main/idf_component.yml"


def _diag_to_cache(d: Diagnostic, sketch: Path) -> dict:
    """A warning with its file relative to the sketch folder (a cache hit may be another copy of the project)."""
    out = dict(d.__dict__)
    try:
        out["file"] = Path(d.file).resolve().relative_to(sketch.resolve()).as_posix()
        out["rel"] = True
    except ValueError:
        pass
    return out


def _diag_from_cache(d: dict, sketch: Path) -> Diagnostic:
    d = dict(d)
    if d.pop("rel", False):
        d["file"] = str(sketch / d["file"])
    return Diagnostic(**d)


class BuildCache:
    """Finished Arduino builds, by what went into them: the sketch folder's files, the board settings, arduino-cli and
    the installed cores and libraries. The same sources build once; reopening a project, switching back to one, or a
    test working on a fresh copy of an example gets the firmware without compiling. ESPSIM_BUILD_CACHE=0 turns it off."""
    KEEP = 30
    OUTPUTS = (".bin", ".elf", ".map")

    def __init__(self, root: Path | None = None):
        import os
        base = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
        self.root = Path(root) if root else base / "espsim" / "builds"
        self.enabled = os.environ.get("ESPSIM_BUILD_CACHE", "1") != "0"

    @staticmethod
    def _tree_state(d: Path, depth: int = 3) -> str:
        """Names, sizes and times of a toolchain folder's top levels (a core or library update changes them)."""
        out = []
        if not d.is_dir():
            return ""
        for p in sorted(d.glob("*" + "/*" * (depth - 1))):
            try:
                st = p.stat()
                out.append(f"{p.relative_to(d)}:{st.st_mtime_ns}")
            except OSError:
                pass
        return "\n".join(out)

    def key(self, project, cli: Path) -> str:
        import hashlib
        h = hashlib.sha256()
        h.update(f"v1|{project.fqbn}|{cli}|".encode())
        if debug_build(project):                    # built for the debugger: -Og, its own entry
            h.update(b"debug|")
        try:
            h.update(str(cli.stat().st_mtime_ns).encode())
        except OSError:
            pass
        sk = project.sketch_dir
        for f in sorted(sk.rglob("*")):
            rel = f.relative_to(sk).as_posix()
            # not hidden files, and not sketch/build/: the core exports the binaries there (outputs, not inputs)
            if f.is_file() and "/." not in "/" + rel and not rel.startswith("build/"):
                h.update(rel.encode() + b"\0")
                h.update(hashlib.sha256(f.read_bytes()).digest())
        tools = paths.TOOLS
        h.update(self._tree_state(tools / "arduino15" / "packages", 4).encode())     # cores and their tools
        h.update(self._tree_state(tools / "arduino-user" / "libraries", 1).encode())  # libraries (each folder's time)
        for lib in sorted((tools / "arduino-user" / "libraries").glob("*/library.properties")):
            h.update(lib.read_bytes())
        return h.hexdigest()[:32]

    def get(self, key: str, out: Path, sketch_name: str) -> dict | None:
        import shutil
        d = self.root / key
        meta = d / "meta.json"
        if not self.enabled or not meta.exists():
            return None
        try:
            m = json.loads(meta.read_text())
            out.mkdir(parents=True, exist_ok=True)
            for f in d.iterdir():
                if f.suffix in self.OUTPUTS:
                    shutil.copy2(f, out / f.name.replace("__SKETCH__", sketch_name))
            d.touch()                                         # recently used: kept longest
            m["_dir"] = str(d)
            return m
        except (OSError, ValueError):
            return None

    def get_dir(self, key: str, out: Path) -> dict | None:
        """An entry saved with put_dir: its files copied into out, its meta returned (None: not there)."""
        import shutil
        d = self.root / key
        meta = d / "meta.json"
        if not self.enabled or not meta.exists():
            return None
        try:
            m = json.loads(meta.read_text())
            out.mkdir(parents=True, exist_ok=True)
            for f in d.iterdir():
                if f.name != "meta.json":
                    shutil.copy2(f, out / f.name)
            d.touch()
            return m
        except (OSError, ValueError):
            return None

    def put_dir(self, key: str, out: Path, files: list, meta: dict) -> None:
        """Save these output files (by name) and meta under key."""
        import shutil
        if not self.enabled:
            return
        d = self.root / key
        tmp = self.root / (key + ".tmp")
        try:
            shutil.rmtree(tmp, ignore_errors=True)
            tmp.mkdir(parents=True)
            for f in files:
                shutil.copy2(f, tmp / Path(f).name)
            (tmp / "meta.json").write_text(json.dumps(meta))
            shutil.rmtree(d, ignore_errors=True)
            tmp.rename(d)
            entries = sorted((e for e in self.root.iterdir() if e.is_dir() and not e.name.endswith(".tmp")),
                             key=lambda e: e.stat().st_mtime, reverse=True)
            for e in entries[self.KEEP:]:
                shutil.rmtree(e, ignore_errors=True)
        except OSError:
            shutil.rmtree(tmp, ignore_errors=True)

    def put(self, key: str, out: Path, sketch_name: str, meta: dict, extra: dict | None = None) -> None:
        import shutil
        if not self.enabled:
            return
        d = self.root / key
        tmp = self.root / (key + ".tmp")
        try:
            shutil.rmtree(tmp, ignore_errors=True)
            tmp.mkdir(parents=True)
            for f in out.iterdir():
                if f.is_file() and f.suffix in self.OUTPUTS and f.name.startswith(sketch_name + "."):
                    shutil.copy2(f, tmp / ("__SKETCH__" + f.name[len(sketch_name):]))
            for name, src in (extra or {}).items():            # e.g. compile_commands.json, for editors
                if Path(src).exists():
                    shutil.copy2(src, tmp / name)
            (tmp / "meta.json").write_text(json.dumps(meta))
            shutil.rmtree(d, ignore_errors=True)
            tmp.rename(d)
            entries = sorted((e for e in self.root.iterdir() if e.is_dir() and not e.name.endswith(".tmp")),
                             key=lambda e: e.stat().st_mtime, reverse=True)
            for e in entries[self.KEEP:]:
                shutil.rmtree(e, ignore_errors=True)
        except OSError:
            shutil.rmtree(tmp, ignore_errors=True)


class ArduinoBuilder:
    def __init__(self):
        self.cli = paths.arduino_cli()
        self.config = paths.arduino_config()
        self._proc: subprocess.Popen | None = None
        self._lock = threading.Lock()

    def _base(self) -> list[str]:
        cmd = [str(self.cli)]
        if self.config.exists():
            cmd += ["--config-file", str(self.config)]
        return cmd

    def available(self) -> tuple[bool, str]:
        if not self.cli.exists():
            return False, f"arduino-cli not found at {self.cli} (run tools/setup.sh)"
        return True, "ok"

    @staticmethod
    def firmware_in(build_dir: Path, sketch_name: str) -> Firmware:
        b = Path(build_dir)
        stem = f"{sketch_name}.ino"
        merged = b / f"{stem}.merged.bin"
        elf = b / f"{stem}.elf"
        return Firmware(b / f"{stem}.bootloader.bin", b / f"{stem}.partitions.bin", b / f"{stem}.bin",
                        elf if elf.exists() else None, merged if merged.exists() else None)

    def compile(self, project, on_line: Callable[[str], None] | None = None, clean: bool = False) -> BuildResult:
        ok, why = self.available()
        if not ok:
            return BuildResult(False, 0.0, None, log=why)
        sketch = project.sketch_dir
        out = project.build_dir
        t_start = time.time()
        bc = BuildCache()
        key = None
        if not clean and bc.enabled:
            try:
                key = bc.key(project, self.cli)
            except OSError:
                key = None
            hit = bc.get(key, out, sketch.name) if key else None
            if hit is not None:
                fw = self.firmware_in(out, sketch.name)
                cc = Path(hit.get("_dir", "")) / "compile_commands.json"   # for editors, with this copy's paths
                if cc.exists():
                    text = cc.read_text()
                    if hit.get("sketch_dir"):
                        text = text.replace(hit["sketch_dir"], str(sketch.resolve()))
                    (project.root / ".espsim").mkdir(parents=True, exist_ok=True)
                    (project.root / ".espsim" / "compile_commands.json").write_text(text)
                origin = project.root / ".espsim" / "build-origin"      # where the debug info says the sources are
                if hit.get("sketch_dir") and hit["sketch_dir"] != str(sketch.resolve()):
                    origin.parent.mkdir(parents=True, exist_ok=True)
                    origin.write_text(hit["sketch_dir"])
                else:
                    origin.unlink(missing_ok=True)
                if fw.exists():
                    note = f"identical sources were built before: the firmware comes from the build cache ({bc.root / key})"
                    if on_line:
                        on_line(note)
                    diags = [_diag_from_cache(d, sketch) for d in hit.get("diagnostics", [])]
                    return BuildResult(True, time.time() - t_start, fw, diags, note + "\n" + hit.get("log", ""), hit.get("size", {}))
        dbg = debug_build(project)
        cache = project.root / ".espsim" / ("build-cache-debug" if dbg else "build-cache")
        cache.mkdir(parents=True, exist_ok=True)
        cmd = self._base() + ["compile", "-b", project.fqbn, "--output-dir", str(out), "--build-path", str(cache),
                              "--warnings", "default", "--no-color"]
        if dbg:                                       # the core's debug flags (-Og -g3): every variable visible
            cmd.append("--optimize-for-debug")
            if on_line:
                on_line("building for the debugger (-Og): variables and lines as written; a normal Run builds -Os again")
        if clean:
            cmd.append("--clean")
        cmd.append(str(sketch))
        t0 = time.time()
        lines: list[str] = []
        diags: list[Diagnostic] = []
        with self._lock:
            self._proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1)
        proc = self._proc
        assert proc.stdout
        for raw in proc.stdout:
            line = ANSI_RE.sub("", raw.rstrip("\n"))
            lines.append(line)
            m = DIAG_RE.match(line)
            if m:
                f = m["file"]
                # the preprocessed copy of the sketch maps back to the .ino
                if f.endswith(".ino.cpp"):
                    f = str(project.sketch_main())
                diags.append(Diagnostic(f, int(m["line"]), int(m["col"] or 0), m["level"].replace("fatal error", "error"), m["msg"]))
            if on_line:
                on_line(line)
        rc = proc.wait()
        with self._lock:
            self._proc = None
        log = "\n".join(lines)
        size = {}
        m = re.search(r"Sketch uses (\d+) bytes \((\d+)%\) of program storage space", log)
        if m:
            size["flash_bytes"], size["flash_pct"] = int(m[1]), int(m[2])
        m = re.search(r"Global variables use (\d+) bytes \((\d+)%\) of dynamic memory", log)
        if m:
            size["ram_bytes"], size["ram_pct"] = int(m[1]), int(m[2])
        fw = self.firmware_in(out, sketch.name)
        ok = rc == 0 and fw.exists()
        if ok and (cache / "compile_commands.json").exists():         # for editors (VS Code's IntelliSense)
            import shutil
            shutil.copy2(cache / "compile_commands.json", project.root / ".espsim" / "compile_commands.json")
        if ok and key:
            bc.put(key, out, sketch.name, {"size": size, "log": log[-4000:], "diagnostics": [_diag_to_cache(d, sketch) for d in diags],
                                           "sketch_dir": str(sketch.resolve())},
                   extra={"compile_commands.json": cache / "compile_commands.json"})
            (project.root / ".espsim" / "build-origin").unlink(missing_ok=True)
        return BuildResult(ok, time.time() - t0, fw if ok else None, diags, log, size)

    def compilation_database(self, project) -> Path | None:
        """compile_commands.json for editors, without compiling (arduino-cli --only-compilation-database)."""
        cache = project.root / ".espsim" / "build-cache"
        cache.mkdir(parents=True, exist_ok=True)
        cmd = self._base() + ["compile", "-b", project.fqbn, "--build-path", str(cache), "--only-compilation-database",
                              "--no-color", str(project.sketch_dir)]
        try:
            subprocess.run(cmd, capture_output=True, text=True, timeout=300, stdin=subprocess.DEVNULL)
        except (OSError, subprocess.TimeoutExpired):
            return None
        src = cache / "compile_commands.json"
        if not src.exists():
            return None
        dst = project.root / ".espsim" / "compile_commands.json"
        import shutil
        shutil.copy2(src, dst)
        return dst

    def cancel(self) -> None:
        with self._lock:
            if self._proc and self._proc.poll() is None:
                self._proc.terminate()

    # ------------------------------------------------------------------ libraries
    def _json(self, *args: str, timeout: float = 120) -> dict | list:
        r = subprocess.run(self._base() + list(args) + ["--json"], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout)
        if r.returncode != 0:
            raise RuntimeError((r.stderr or r.stdout).strip()[:2000])
        return json.loads(r.stdout or "{}")

    def lib_search(self, query: str, limit: int = 25) -> list[dict]:
        data = self._json("lib", "search", query)
        libs = data.get("libraries", []) if isinstance(data, dict) else []
        out = []
        for lib in libs[:limit]:
            latest = lib.get("latest") or (lib.get("releases") or {}).get(max(lib.get("releases", {"": 0})), {})
            out.append({"name": lib.get("name"), "version": latest.get("version", ""), "author": latest.get("author", ""),
                        "sentence": latest.get("sentence", "")})
        return out

    def lib_list(self) -> list[dict]:
        data = self._json("lib", "list")
        items = data.get("installed_libraries", []) if isinstance(data, dict) else data
        return [{"name": i["library"]["name"], "version": i["library"].get("version", "")} for i in items]

    def lib_install(self, name: str, on_line: Callable[[str], None] | None = None) -> tuple[bool, str]:
        r = subprocess.run(self._base() + ["lib", "install", name], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=600)
        text = ANSI_RE.sub("", (r.stdout + r.stderr))
        if on_line:
            for line in text.splitlines():
                if "%" not in line:
                    on_line(line)
        return r.returncode == 0, text.strip()[-2000:]

    def core_version(self) -> str:
        try:
            data = self._json("core", "list")
            for p in data.get("platforms", []) if isinstance(data, dict) else []:
                if p.get("id") == "esp32:esp32":
                    return p.get("installed_version", "")
        except Exception:
            pass
        return ""
