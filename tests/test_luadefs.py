"""espOS's Lua API definitions (examples/espos/tools/mkluadefs.py): every function the firmware gives Lua is in the
developer manual and so in the definitions editors read; the committed file is up to date. Pure Python."""
import importlib.util
import re
from pathlib import Path

ESPOS = Path(__file__).resolve().parents[1] / "examples" / "espos"


def _gen():
    spec = importlib.util.spec_from_file_location("mkluadefs", ESPOS / "tools" / "mkluadefs.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def firmware_api() -> set:
    src = (ESPOS / "sketch" / "lua_apps.cpp").read_text()
    api = set()
    for tbl, body in re.findall(r'static const luaL_Reg (\w+)\[\] = \{(.*?)\{nullptr, nullptr\}\};', src, re.S):
        reg = re.search(r'reg\(L, "(\w+)", %s\)' % tbl, src)
        for n in re.findall(r'\{"(\w+)", l_\w+\}', body):
            api.add(f"{reg.group(1) if reg else tbl}.{n}")
    return api


def test_every_api_function_is_documented(tmp_path):
    found = _gen().main(tmp_path / "espos.lua")
    documented = {f"{t}.{f}" for t, fns in found.items() for f in fns}
    missing = sorted(firmware_api() - documented)
    assert not missing, f"in the firmware but not in sd_seed/man/dev (so not in the editor definitions): {missing}"


def test_committed_definitions_are_current(tmp_path):
    _gen().main(tmp_path / "espos.lua")
    assert (tmp_path / "espos.lua").read_text() == (ESPOS / "tools" / "lua-defs" / "espos.lua").read_text(), \
        "run python3 examples/espos/tools/mkluadefs.py after changing the manual"
    defs = (ESPOS / "tools" / "lua-defs" / "espos.lua").read_text()
    assert defs.startswith("---@meta") and "function gfx.text(x, y, s, c, size, bg) end" in defs
    assert "---@param body string" in defs and "---@param s number" in defs     # http.post's body, sys.timer's s
