"""Local RPC between a running espSim app and the MCP server.

The app serves `POST /rpc` on 127.0.0.1 with a random port and a random token, both written to
`~/.espsim/app.json`. The MCP server reads that file; every call is a Workspace method with
`origin="agent"`, so the app shows what the agent did. The token keeps other local programs
and web pages from driving the app.
"""
from __future__ import annotations

import json
import os
import secrets
import threading
import traceback
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import paths

# Workspace methods the agent may call. Each takes keyword arguments; the ones marked with
# `origin` get origin="agent".
METHODS = {
    "project_info": False, "undo": True, "redo": True, "undo_state": False, "paste_parts": True, "open_project": True, "new_project": True, "catalog": False, "add_part": True, "update_part": True,
    "remove_part": True, "arrange": True, "set_board": True, "set_sim_config": True, "validate": False, "list_files": False, "read_file": False,
    "write_file": True, "build": True, "lib_search": False, "lib_install": True, "lib_list": False, "start_sim": True,
    "stop_sim": True, "erase_sim_flash": True, "restart_sim": True, "rebuild_and_restart": True, "sim_state": False, "pause": True, "resume": True,
    "reset": True, "press": True, "release": True, "set_switch": True, "set_input": True, "set_voltage": True,
    "serial_send": True, "touch": True, "set_sensor": True, "radio_say": True, "type_on_part": True, "turn_encoder": True, "press_key": True, "type_keys": True, "type_text": True, "serial_read": False, "wait_serial": False, "run_for": False, "screenshot": False,
    "start_recording": True, "stop_recording": True, "signals": False, "measure": False, "decode": False, "bus_log": False, "export_vcd": False, "export_sigrok": False, "save_audio": False, "set_speed": True, "step": True, "inject_fault": True, "adc_noise": True, "wifi_conditions": True, "brownout": True, "profile": False, "coverage": False, "start_gdb": True, "setup_vscode": True, "power": False, "energy": False, "record_test": True, "lora_log": False, "lora_send": True, "save_state": True, "restore_state": True, "rewind": True, "list_states": False, "delete_state": False, "save_recorded_test": False, "save_pcap": False, "export_project": False, "import_project": True, "import_wokwi": True,
    "list_ports": False, "sd_list": False, "sd_read": False, "sd_write": True, "sd_delete": True, "sd_import": True, "flash": True, "recent_projects": False, "activity_log": False,
}


def endpoint_file() -> Path:
    return paths.user_state_dir() / "app.json"


class RpcServer:
    def __init__(self, workspace, on_call=None):
        self.ws = workspace
        self.on_call = on_call
        self.token = secrets.token_hex(16)
        server = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                if self.path != "/rpc" or self.headers.get("X-EspSim-Token") != server.token:
                    self.send_error(403)
                    return
                n = int(self.headers.get("Content-Length", "0"))
                try:
                    req = json.loads(self.rfile.read(n) or b"{}")
                    result = server.dispatch(req.get("method", ""), req.get("params") or {})
                    body = {"ok": True, "result": result}
                except Exception as e:
                    body = {"ok": False, "error": f"{type(e).__name__}: {e}"}
                    if not isinstance(e, (ValueError, KeyError, FileNotFoundError, FileExistsError)) and type(e).__name__ != "WorkspaceError":
                        body["trace"] = traceback.format_exc()[-2000:]
                data = json.dumps(body, default=str).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, name="espsim-rpc", daemon=True).start()
        f = endpoint_file()
        # created readable only by this user (not written first and restricted after: no moment others could read it)
        f.unlink(missing_ok=True)
        fd = os.open(f, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as out:
            out.write(json.dumps({"port": self.port, "token": self.token, "pid": os.getpid()}))

    def dispatch(self, method: str, params: dict):
        if method == "ping":
            return {"app": True, "project": str(self.ws.project.root) if self.ws.project else None}
        if method not in METHODS:
            raise ValueError(f"unknown method '{method}'")
        if self.on_call:
            self.on_call(method, params)
        if method == "activity_log":
            return self.ws.activity[-int(params.get("limit", 50)):]
        fn = getattr(self.ws, method)
        if METHODS[method]:
            params = {**params, "origin": "agent"}
        return fn(**params)

    def close(self) -> None:
        try:
            f = endpoint_file()
            if f.exists() and json.loads(f.read_text()).get("port") == self.port:
                f.unlink()
        except Exception:
            pass
        self.httpd.shutdown()


class RpcClient:
    def __init__(self, port: int, token: str):
        self.url = f"http://127.0.0.1:{port}/rpc"
        self.token = token

    @classmethod
    def discover(cls) -> "RpcClient | None":
        f = endpoint_file()
        if not f.exists():
            return None
        try:
            d = json.loads(f.read_text())
            c = cls(d["port"], d["token"])
            c.call("ping", timeout=1.5)
            return c
        except Exception:
            return None

    def call(self, method: str, timeout: float = 600, **params):
        data = json.dumps({"method": method, "params": params}).encode()
        req = urllib.request.Request(self.url, data=data, headers={"Content-Type": "application/json", "X-EspSim-Token": self.token})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = json.loads(r.read())
        if not body.get("ok"):
            raise RuntimeError(body.get("error", "error"))
        return body["result"]
