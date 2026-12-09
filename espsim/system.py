"""Several boards in one project: a folder with `system.json` naming the boards (each an ordinary espSim project) and
how they are wired to each other. Each board runs in its own engine; espSim carries what crosses the links.

    {
      "espsim_system": 1,
      "boards": {"a": "sender", "b": "receiver"},
      "links": [{"uart": ["a:uart1", "b:uart1"]}, {"espnow": ["a", "b"]},
                {"wifi": ["a", "b"], "ssid": "espsim", "psk": ""}]
    }

A UART link crosses TX and RX: what one board sends on its UART comes in on the other's (both ways, every byte, the
same as two boards wired TX to RX with a common ground). Both ends should use the same baud rate, as on real wires
(espSim carries bytes, not bit timing).

An ESP-NOW link puts boards on one radio channel: a frame one sends (to a peer's MAC address or to everyone) is heard
by all the others, whose ESP-NOW stack keeps what is addressed to it. No access point is needed.

A Wi-Fi link puts boards on one network: each joins the access point (its project's own, or the link's `ssid` and
`psk` when the project names none), gets its own address (10.0.2.15, .16, ... in the order the link lists them) and
reaches the others by address: TCP, UDP, HTTP, MQTT between boards, UDP broadcasts to all of them. The internet
stays reachable through each board's own NAT, as before."""
from __future__ import annotations

import json
import threading
from pathlib import Path

FILE_NAME = "system.json"
UARTS = ("uart0", "uart1", "uart2")


class SystemError_(Exception):
    pass


def is_system(path) -> bool:
    return (Path(path) / FILE_NAME).exists()


class System:
    def __init__(self, root):
        self.root = Path(root).resolve()
        try:
            self.data = json.loads((self.root / FILE_NAME).read_text())
        except (OSError, ValueError) as e:
            raise SystemError_(f"{self.root / FILE_NAME}: {e}") from None
        boards = self.data.get("boards") or {}
        if not isinstance(boards, dict) or not boards:
            raise SystemError_('system.json needs "boards": {"name": "project folder", ...}')
        self.boards: dict[str, Path] = {name: (self.root / folder).resolve() for name, folder in boards.items()}
        for name, folder in self.boards.items():
            if not (folder / "espsim.json").exists():
                raise SystemError_(f"board '{name}': {folder} is not an espSim project (no espsim.json)")
        self.espnow: list[list[str]] = []
        self.wifi: list[dict] = []                 # {"boards": [...], "ssid": str, "psk": str}
        self.links = self._parse_links(self.data.get("links") or [])
        self.frames_carried = 0
        self.packets_carried = 0
        self.ws: dict = {}
        self.bytes_carried = 0
        self._lock = threading.Lock()

    def _parse_links(self, links: list) -> list[tuple[str, str, str, str]]:
        out = []
        for link in links:
            if isinstance(link, dict) and "wifi" in link:
                group = link["wifi"]
                if not (isinstance(group, list) and len(group) >= 2 and all(g in self.boards for g in group)):
                    raise SystemError_(f'a Wi-Fi link names two or more boards: {{"wifi": ["a", "b"]}}, not {link!r}')
                if any(g in w["boards"] for w in self.wifi for g in group):
                    raise SystemError_(f"a board is on one shared Wi-Fi network at most: {link!r}")
                if len(group) > 200:
                    raise SystemError_("a shared Wi-Fi network takes 200 boards at most")
                self.wifi.append({"boards": list(group), "ssid": str(link.get("ssid") or "espsim"),
                                  "psk": str(link.get("psk") or "")})
                continue
            if isinstance(link, dict) and "espnow" in link:
                group = link["espnow"]
                if not (isinstance(group, list) and len(group) >= 2 and all(g in self.boards for g in group)):
                    raise SystemError_(f'an ESP-NOW link names two or more boards: {{"espnow": ["a", "b"]}}, not {link!r}')
                self.espnow.append(list(group))
                continue
            ends = link.get("uart") if isinstance(link, dict) else None
            if not (isinstance(ends, list) and len(ends) == 2):
                raise SystemError_(f'a link is {{"uart": ["board:uartN", "board:uartN"]}}, not {link!r}')
            pair = []
            for end in ends:
                board, _, port = str(end).partition(":")
                if board not in self.boards:
                    raise SystemError_(f"link end '{end}': no board '{board}' (boards: {', '.join(self.boards)})")
                if port not in UARTS:
                    raise SystemError_(f"link end '{end}': the port is one of {', '.join(UARTS)}")
                pair += [board, port]
            out.append(tuple(pair))
        return out

    # ------------------------------------------------------------------ running
    def start(self, build: bool = True, on_progress=None) -> None:
        """Open, build and start every board, then connect the links. On a failure the boards already
        started are stopped again."""
        from .service import Workspace
        say = on_progress or (lambda msg: None)
        try:
            for name, folder in self.boards.items():
                ws = Workspace(headless=True)
                self.ws[name] = ws
                ws.open_project(str(folder))
                if build:
                    say(f"[{name}] building ...")
                    r = ws.build()
                    if not r["ok"]:
                        errs = [f"{d['file']}:{d['line']}: {d['message']}" for d in r["diagnostics"] if d["level"] == "error"]
                        raise SystemError_(f"board '{name}': the build failed" + ("\n" + "\n".join(errs[:10]) if errs else ""))
            for name, ws in self.ws.items():
                self._give_mac(name)
                say(f"[{name}] starting")
                ws.start_sim(build_first=False)
                self._wire(name)
        except BaseException:
            self.stop()
            raise

    def attach(self, workspaces: dict) -> None:
        """Link boards that already have their own workspaces (the app: one window each). Each board's links are
        wired whenever its simulation starts, so a board can be run, stopped and restarted on its own."""
        missing = set(self.boards) - set(workspaces)
        if missing:
            raise SystemError_(f"no workspace for board(s): {', '.join(sorted(missing))}")
        self.ws = dict(workspaces)
        for name, ws in self.ws.items():
            self._give_mac(name)
            ws.add_listener(lambda kind, payload, name=name: kind == "sim_started" and self._wire(name))
            if ws.session and ws.session.running:
                self._wire(name)

    def _give_mac(self, name: str) -> None:
        """The engine options a board gets from the system: its own MAC address, and its place on a shared network."""
        ws = self.ws[name]
        own = ws.project.data["sim"].get("extra_args", []) if ws.project else []
        args = [] if "--mac" in own else ["--mac", self.mac_for(name)]      # each board its own, as real ones have
        net = self.network_of(name)
        if net:
            args += ["--net", f"nat,ip={self.ip_for(name)},lan"]
            if not (ws.project and ws.project.data["sim"].get("wifi")):      # no access point of its own: the link's
                spec = f"ssid={net['ssid']}" + (f",psk={net['psk']}" if net["psk"] else "")
                args += ["--wifi", spec]
        ws.sim_extra_args = args

    def network_of(self, name: str) -> dict | None:
        return next((w for w in self.wifi if name in w["boards"]), None)

    def ip_for(self, name: str) -> str | None:
        """A board's address on its shared Wi-Fi network: 10.0.2.15, .16, ... in the link's order."""
        net = self.network_of(name)
        if not net:
            return None
        n = 15 + net["boards"].index(name)
        return f"10.0.2.{n}"

    def _wire(self, name: str) -> None:
        """Connect what leaves this board's current simulation to the boards at the other ends."""
        for a, pa, b, pb in self.links:
            if a == name:
                self._connect(a, pa, b, pb)
            if b == name:
                self._connect(b, pb, a, pa)
        for group in self.espnow:
            if name in group:
                self._connect_air(name, [g for g in group if g != name])
        self._connect_lora(name, [o for o in self.ws if o != name])
        net = self.network_of(name)
        if net:
            self._connect_lan(name, net)

    @staticmethod
    def mac_for(name: str) -> str:
        """A board's MAC address: locally administered (02:...), the same every run, different per board name."""
        import hashlib
        h = hashlib.sha256(name.encode()).digest()
        return ":".join(f"{b:02x}" for b in (0x02, h[0], h[1], h[2], h[3], h[4]))

    def _connect(self, src: str, port: str, dst: str, dport: str) -> None:
        sess, target = self.ws[src].session, self.ws[dst]
        if sess is None:
            return
        # UART1/2 come as exact bytes; UART0 is the console, its bytes come as serial text
        kind_wanted = "serial" if port == "uart0" else "uart_raw"

        def relay(kind, v):
            if kind != kind_wanted or v["src"] != port or not target.session:
                return
            data = v["bytes"] if kind == "uart_raw" else v["data"].encode("utf-8")
            target.session.uart_input(dport, data)
            with self._lock:
                self.bytes_carried += len(data)
        sess.add_listener(relay)

    def _connect_lora(self, src: str, others: list[str]) -> None:
        """A LoRa packet from this board's SX1262 to every other board's SX1262 radios (each decides whether it hears
        it: the same frequency, spreading factor, bandwidth and sync word)."""
        sess = self.ws[src].session
        if sess is None:
            return

        def relay(kind, j):
            if kind != "lora":
                return
            for o in others:
                w = self.ws[o]
                if not (w.session and w.project):
                    continue
                for part in w.project.parts:
                    if part.get("type") == "sx1262":
                        w.session.send({"t": "part", "id": part["id"], "lora_rx": j.get("hex", ""), "freq": j.get("freq"),
                                        "sf": j.get("sf"), "bw": j.get("bw"), "sync": j.get("sync"), "rssi": -60, "snr": 9})
            with self._lock:
                self.frames_carried += 1
        sess.add_listener(relay)

    def _connect_air(self, src: str, others: list[str]) -> None:
        sess = self.ws[src].session
        if sess is None:
            return

        def relay(kind, frame):
            if kind != "air":
                return
            for o in others:
                if self.ws[o].session:
                    self.ws[o].session.air_input(frame)
            with self._lock:
                self.frames_carried += 1
        sess.add_listener(relay)

    def _connect_lan(self, src: str, net: dict) -> None:
        """Carry this board's packets for the shared network: to the board with the destination address, or to all
        the others for a broadcast."""
        sess = self.ws[src].session
        if sess is None:
            return
        by_ip = {self.ip_for(b): b for b in net["boards"]}
        others = [b for b in net["boards"] if b != src]

        def relay(kind, packet):
            if kind != "lan" or len(packet) < 20:
                return
            dst = ".".join(str(x) for x in packet[16:20])
            targets = others if (dst == "255.255.255.255" or dst.endswith(".255")) else \
                [by_ip[dst]] if dst in by_ip and by_ip[dst] != src else []
            for t in targets:
                s = self.ws[t].session
                if s:
                    s.lan_input(packet)
            if targets:
                with self._lock:
                    self.packets_carried += 1
        sess.add_listener(relay)

    def stop(self) -> None:
        for ws in self.ws.values():
            try:
                if ws.session:
                    ws.stop_sim()
            finally:
                ws.watcher.stop()

    def serial_read(self, name: str, since: int = 0, limit: int = 1 << 20) -> dict:
        return self.ws[name].serial_read(since, limit)

    def state(self) -> dict:
        return {name: ws.sim_state() for name, ws in self.ws.items()}
