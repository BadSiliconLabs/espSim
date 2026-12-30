"""Fast tests of the core: no engine, no compiler."""
import json
import os
from pathlib import Path

import pytest

from espsim import catalog, paths
from espsim.analyzer import SignalStore, decode_i2c, decode_onewire, decode_spi, decode_uart
from espsim.project import FILE_NAME, Project


@pytest.fixture
def proj(tmp_path):
    return Project.create(tmp_path / "p", template="empty")


def test_create_writes_project_and_sketch(proj):
    assert (proj.root / FILE_NAME).exists()
    assert proj.sketch_main().exists()
    data = json.loads((proj.root / FILE_NAME).read_text())
    assert data["board"] == "esp32s3-devkitc-1" and data["parts"] == []


def test_auto_pins_are_free_and_valid(proj):
    for t in ("ssd1306", "lcd1602", "ili9341", "st7789", "led", "button", "potentiometer", "ws2812", "servo"):
        proj.add_part(t)
    errors = [i for i in proj.validate() if i.level == "error"]
    assert errors == [], errors
    tft = next(p for p in proj.parts if p["type"] == "ili9341")
    assert tft["pins"]["sclk"] == 12 and tft["pins"]["mosi"] == 11
    pot = next(p for p in proj.parts if p["type"] == "potentiometer")
    assert pot["pins"]["sig"] in proj.board.adc
    assert next(p for p in proj.parts if p["type"] == "ssd1306")["id"] == "oled1"


def test_voltage_divider_drives_the_adc_and_warns_before_clipping(proj):
    from types import SimpleNamespace
    from espsim.service import Workspace
    part = proj.add_part("voltage_divider", props={"vin": 9, "r1": 20000, "r2": 10000})
    pin = part["pins"]["sig"]
    assert pin in proj.board.adc and catalog.divider_voltage(part) == pytest.approx(3.0)
    assert not [i for i in proj.validate() if i.part == part["id"]]
    assert proj.engine_circuit()["parts"][0]["type"] == "analog"
    assert part["type"] == "voltage_divider"
    ws = Workspace(headless=True)
    try:
        sess = SimpleNamespace(running=False, analog_in={pin: 1.0})
        assert ws._host_sensor_levels(part, {}, sess)
        assert sess.analog_in[pin] == pytest.approx(3.0)
        part.update(vin=4.4, r1=100, r2=300)                # 3.3 V, even with float roundoff
        assert not [i for i in proj.validate() if i.part == part["id"]]
        part.update(vin=10, r1=10000, r2=10000)
        warnings = [i for i in proj.validate() if i.part == part["id"] and i.level == "warning"]
        assert len(warnings) == 1 and "5 V" in warnings[0].message and "3.3 V" in warnings[0].message
        ws._host_sensor_levels(part, {}, sess)
        assert sess.analog_in[pin] == 3.3
    finally:
        ws.watcher.stop()


@pytest.mark.parametrize("props", [{"r1": 0, "r2": 0}, {"r1": -1}, {"r2": "oops"}, {"vin": -1}, {"vin": "nan"}])
def test_voltage_divider_rejects_invalid_values(proj, props):
    proj.add_part("voltage_divider", {"sig": 4}, "div", props)
    assert any(i.part == "div" and i.level == "error" for i in proj.validate())


def test_validation_catches_conflicts(proj):
    proj.add_part("led", {"a": 5}, "a")
    proj.add_part("led", {"a": 5}, "b")
    proj.add_part("potentiometer", {"sig": 40}, "pot")
    proj.add_part("ssd1306", {"sda": 8, "scl": 9}, "o1")
    proj.add_part("ssd1306", {"sda": 8, "scl": 9}, "o2")
    msgs = " | ".join(str(i) for i in proj.validate())
    assert "GPIO5 is wired to a.a, b.a" in msgs
    assert "not an ADC input" in msgs
    assert "I2C address 0x3c already used" in msgs


def test_parts_never_overlap(proj):
    for _ in range(8):
        proj.add_part("led")
    rects = [(p["x"], p["y"], *Project.footprint(p)) for p in proj.parts]
    for i, a in enumerate(rects):
        for b in rects[i + 1:]:
            assert a[0] + a[2] <= b[0] or b[0] + b[2] <= a[0] or a[1] + a[3] <= b[1] or b[1] + b[3] <= a[1]


def test_engine_circuit_drops_layout_and_types_numbers(proj):
    proj.add_part("ili9341", props={"rotation": "90"}, x=10, y=20)
    c = proj.engine_circuit()["parts"][0]
    assert "x" not in c and c["rotation"] == 90


def test_catalog_is_consistent():
    d = catalog.describe_catalog()
    assert set(d["parts"]) == set(catalog.PARTS)
    for b in catalog.BOARDS.values():
        assert set(b.adc) <= set(b.gpios) or b.chip != "s3"


def _uart_edges(text: str, baud: int, pin: int, t0: float = 0.001):
    bit = 1 / baud
    edges, t, level = [], t0, 1
    for ch in text.encode():
        bits = [0] + [(ch >> i) & 1 for i in range(8)] + [1]
        for b in bits:
            if b != level:
                edges.append((t, pin, b)); level = b
            t += bit
    return edges


def test_uart_decoder():
    st = SignalStore()
    st.add_edges(_uart_edges("Hi!", 9600, 17))
    st.advance(0.01)
    assert "".join(f.text for f in decode_uart(st, 17, 9600)) == "Hi!"


def test_i2c_and_spi_decoders():
    st = SignalStore()
    sda, scl, t, e = 1, 2, 0.0, []
    def put(pin, v):
        nonlocal t
        t += 1e-6; e.append((t, pin, v))
    put(sda, 1); put(scl, 1); put(sda, 0)                     # START
    for byte in (0x3C << 1, 0xAF):
        for i in range(8):
            put(scl, 0); put(sda, (byte >> (7 - i)) & 1); put(scl, 1)
        put(scl, 0); put(sda, 0); put(scl, 1)                 # ACK
    put(scl, 0); put(sda, 0); put(scl, 1); put(sda, 1)        # STOP
    st.add_edges(e)
    texts = [f.text for f in decode_i2c(st, sda, scl)]
    assert texts[:3] == ["S", "addr 0x3c W", "ACK"] and "0xaf" in texts and texts[-1] == "P"
    st2 = SignalStore()
    e, t = [], 0.0
    for i in range(8):
        t += 1e-6; e.append((t, 11, (0xA5 >> (7 - i)) & 1)); t += 1e-6; e.append((t, 12, 1)); t += 1e-6; e.append((t, 12, 0))
    st2.add_edges([(0.0, 10, 0)] + e)
    assert [f.text for f in decode_spi(st2, 12, 11, 10)] == ["0xa5"]


def test_measure_and_vcd(tmp_path):
    st = SignalStore()
    st.add_edges([(i * 0.0005, 4, 1 - (i % 2)) for i in range(40)])   # 1 kHz, 50 %
    m = st.measure(4)
    assert abs(m["freq_hz"] - 1000) < 1 and abs(m["duty"] - 0.5) < 0.05
    out = st.to_vcd(tmp_path / "c.vcd", {4: "pwm"})
    assert "$var wire 1" in out.read_text() and "pwm" in out.read_text()


def test_sensor_and_touch_parts_wire_themselves(proj):
    proj.add_part("ili9341")
    for t in ("bme280", "mpu6050", "dht22", "ds18b20", "hcsr04", "xpt2046"):
        proj.add_part(t)
    assert [i for i in proj.validate() if i.level == "error"] == []
    touch = next(p for p in proj.parts if p["type"] == "xpt2046")
    assert touch["display"] == "tft1" and touch["id"] == "touch1"
    assert next(p for p in proj.parts if p["type"] == "bme280")["temperature"] == 22.0
    assert proj.engine_circuit()["cpu_hz"] == 240_000_000


def test_arrange_removes_overlaps(proj):
    for t in ("ili9341", "bme280", "mpu6050", "led", "ssd1306", "lcd1602"):
        proj.add_part(t, x=400, y=40)
    proj.arrange()
    rects = [(p["x"], p["y"], *Project.footprint(p)) for p in proj.parts]
    for i, a in enumerate(rects):
        for b in rects[i + 1:]:
            assert a[0] + a[2] <= b[0] or b[0] + b[2] <= a[0] or a[1] + a[3] <= b[1] or b[1] + b[3] <= a[1]


def test_motion_parts_validate(proj):
    for t in ("max7219", "tm1637", "rotary_encoder", "a4988", "uln2003"):
        proj.add_part(t)
    assert [i for i in proj.validate() if i.level == "error"] == []
    assert {p["id"] for p in proj.parts} >= {"matrix1", "segs1", "knob1", "stepper1", "stepper2"}


@pytest.mark.skipif(os.name == "nt", reason="SD card images are not on Windows yet (mtools, mkfs.fat)")
def test_sd_image_is_created_and_formatted(proj):
    proj.add_part("sd_card")
    img = proj.ensure_sd_image(proj.part("sd1"))
    data = img.read_bytes()
    assert len(data) == 64 << 20 and data[510:512] == b"\x55\xaa"     # a FAT boot sector
    assert proj.engine_circuit()["parts"][0]["image"] == str(img)


def test_keypad_validates(proj):
    proj.add_part("keypad")
    assert [i for i in proj.validate() if i.level == "error"] == []
    assert len(proj.part("keypad1")["pins"]) == 8


ESPOS = Path(__file__).parent.parent / "examples" / "espos" / "espsim.json"
needs_espos = pytest.mark.skipif(not ESPOS.exists(), reason="the espOS submodule is not checked out (git submodule update --init)")


@needs_espos
def test_keyboard_map_uses_the_layers():
    from espsim.service import Workspace
    ws = Workspace(headless=True)
    try:
        ws.open_project(str(Path(__file__).parent.parent / "examples" / "espos"))
        m = ws.keyboard_map()
        assert m["a"] == [("kbd_left", "a")]
        assert m["A"] == [("kbd_left", "SHIFT"), ("kbd_left", "a")]
        assert m["+"] == [("kbd_left", "FN"), ("kbd_left", "q")]
        assert m[" "] == [("kbd_right", "SPACE")] and m["ENTER"] == [("kbd_right", "ENTER")]
    finally:
        ws.watcher.stop()


@needs_espos
def test_wiring_helpers_nets_links_free_gpio_and_rename_refs():
    from espsim.project import Project
    from espsim.gui import wiring
    p = Project.load(str(Path(__file__).parent.parent / "examples" / "espos"))
    assert wiring.net(p, 12, ("sd", "sclk")) == ["tft.sclk"]
    assert ("scans", "kbd_mid") in wiring.links(p, p.part("kbdctl"))
    assert ("scanned by", "kbdctl") in wiring.links(p, p.part("kbd_left"))
    assert not any(pt.pid.startswith("kbd_") for pt in wiring.ports(p))   # keypads behind the controller have no ports
    g = p.free_gpio()
    used = {x for q in p.parts for x in q.get("pins", {}).values()}
    assert g is not None and g not in used
    # a non-reserved pin when there is one; espOS uses all of them, so it falls back to a reserved one (as designed)
    free_ok = [x for x in p.board.gpios if x not in used and x not in p.board.reserved]
    assert (g not in p.board.reserved) if free_ok else (g in p.board.reserved)
    p.update_part("kbdctl", new_id="keys")
    assert {q.get("ctrl") for q in p.parts if q.get("type") == "keypad"} == {"keys"}
    import pytest
    with pytest.raises(ValueError):
        p.update_part("keys", new_id="tft")                 # names stay unique


def test_power_parts_link_to_their_cell():
    from espsim.project import Project
    import tempfile
    d = tempfile.mkdtemp()
    p = Project.create(d, "power") if hasattr(Project, "create") else None
    if p is None:
        from espsim.service import Workspace
        ws = Workspace(headless=True); ws.new_project(d + "/p", template="empty"); p = ws.project
    p.add_part("lipo", {}, "cell")
    ch = p.add_part("tp4056", {"chrg": 17}, "chg")
    g = p.add_part("max17048", {"sda": 8, "scl": 9}, "fg")
    assert ch["cell"] == "cell" and g["cell"] == "cell"           # linked to the first cell
    assert not [i for i in p.validate() if i.part in ("chg", "fg")]
    p.update_part("cell", new_id="pack")
    assert p.part("chg")["cell"] == "pack" and p.part("fg")["cell"] == "pack"
    p.update_part("fg", props={"cell": "nothing"})
    assert any(i.part == "fg" and "not a lipo" in i.message for i in p.validate())
    c = p.engine_circuit()
    assert {q["id"]: q.get("cell") for q in c["parts"] if q["type"] in ("tp4056", "max17048")} == {"chg": "pack", "fg": "nothing"}


def test_undo_redo_and_paste():
    from espsim.service import Workspace
    import tempfile
    ws = Workspace(headless=True)
    try:
        ws.new_project(tempfile.mkdtemp() + "/u", template="empty")
        assert ws.undo_state()["can_undo"] is False
        ws.add_part("led", {"a": 5}, "led1")
        ws.update_part("led1", pins={"a": 6})
        assert ws.project.part("led1")["pins"]["a"] == 6
        ws.undo()
        assert ws.project.part("led1")["pins"]["a"] == 5
        ws.undo()
        assert not any(p["id"] == "led1" for p in ws.project.parts)
        ws.redo()
        assert ws.project.part("led1")["pins"]["a"] == 5
        ids = ws.paste_parts([dict(ws.project.part("led1"))])
        assert len(ids) == 1 and ids[0] != "led1"
        new = ws.project.part(ids[0])
        assert new["pins"].get("a") != 5                     # pasted parts get their own pins
        ws.undo()
        assert not any(p["id"] == ids[0] for p in ws.project.parts)
        assert ws.undo_state()["can_redo"] is True
        ws.add_part("button", {"io": 7}, "b1")               # a new change drops the redo steps
        assert ws.undo_state()["can_redo"] is False
    finally:
        ws.watcher.stop()


@pytest.mark.skipif(os.name == "nt", reason="SD card images are not on Windows yet (mtools, mkfs.fat)")
def test_sd_seed_sync_updates_the_card_and_keeps_edits(proj):
    from espsim import sdimage
    seed = proj.root / "seed"
    (seed / "apps").mkdir(parents=True)
    (seed / "apps" / "a.lua").write_text("v1")
    (seed / "apps" / "b.lua").write_text("b1")
    (seed / "gone.txt").write_text("x")
    part = proj.add_part("sd_card")
    part["seed"] = "seed"
    img = proj.ensure_sd_image(part)                            # created: the seed goes in
    assert sdimage.read(img, "/apps/a.lua") == b"v1"
    assert proj.sync_sd_seed(part) == [], "nothing changed: nothing read"
    sdimage.write(img, "/apps/b.lua", b"my edit")               # the user edits one, deletes another
    sdimage.delete(img, "/gone.txt")
    (seed / "apps" / "a.lua").write_text("v2")                  # espOS updates three
    (seed / "apps" / "b.lua").write_text("b2")
    (seed / "gone.txt").write_text("y")
    (seed / "new.txt").write_text("n")
    done = proj.sync_sd_seed(part)
    assert sdimage.read(img, "/apps/a.lua") == b"v2"
    assert sdimage.read(img, "/apps/b.lua") == b"b2" and sdimage.read(img, "/backup/apps/b.lua") == b"my edit"
    assert sdimage.read(img, "/new.txt") == b"n"
    assert not any(e["path"] == "/gone.txt" for e in sdimage.listing(img, "/")), "deleted stays deleted"
    assert any("backup" in d for d in done) and len(done) == 3
    (seed / "apps" / "a.lua").rename(seed / "apps" / "c.lua")     # espOS renames one and drops one the user edited
    (seed / "new.txt").unlink()
    sdimage.write(img, "/new.txt", b"mine")
    done = proj.sync_sd_seed(part)
    files = {e["path"] for e in sdimage.listing(img, "/") if not e["dir"]}
    assert "/apps/c.lua" in files and "/apps/a.lua" not in files, done
    assert sdimage.read(img, "/new.txt") == b"mine", "an edited file stays"
    assert proj.sync_sd_seed(part) == []


def test_validate_input_only_pins(tmp_path):
    p = Project.create(tmp_path / "c", board="esp32-devkitc")
    p.add_part("led", {"a": 34})
    p.add_part("button", {"io": 35})
    msgs = [i.message for i in p.validate()]
    assert any("GPIO34 (a) is input only" in m for m in msgs)
    assert not any("GPIO35" in m and "input only on" in m for m in msgs), "an input on an input-only pin is fine"


def test_onewire_decoder_and_sigrok_export(tmp_path):
    st = SignalStore()
    edges, t = [], 0.001
    def low(us, gap=70):
        nonlocal t
        edges.append((t, 4, 0)); t += us * 1e-6; edges.append((t, 4, 1)); t += gap * 1e-6
    edges.append((0.0, 4, 1))
    low(500, 30); low(120, 300)                                  # reset, presence
    for byte in (0xCC, 0x44):                                    # SKIP ROM, CONVERT T
        for i in range(8):
            low(6 if byte >> i & 1 else 65, 10)
    st.add_edges(edges)
    texts = [f.text for f in decode_onewire(st, 4)]
    assert texts == ["RESET", "PRESENCE", "0xcc SKIP ROM", "0x44 CONVERT T"], texts
    import zipfile
    out = st.to_sigrok(tmp_path / "c.sr", {4: "GPIO4_temp_data"}, samplerate=1_000_000)
    with zipfile.ZipFile(out) as z:
        assert z.read("version") == b"2"
        meta = z.read("metadata").decode()
        assert "probe1=GPIO4_temp_data" in meta and "samplerate=1000 kHz" in meta and "unitsize=1" in meta
        raw = z.read("logic-1-1")
    assert raw[0] == 1 and raw[1000 + 10] == 0 and raw[1000 + 510] == 1      # high, then the reset pulse from 1 ms


def test_export_and_import_a_project(tmp_path):
    from espsim.service import Workspace
    ws = Workspace(headless=True)
    try:
        ws.new_project(str(tmp_path / "share"), template="oled")
        (tmp_path / "share" / "sd_seed").mkdir(); (tmp_path / "share" / "sd_seed" / "hi.txt").write_text("hi")
        (tmp_path / "share" / ".espsim").mkdir(exist_ok=True); (tmp_path / "share" / ".espsim" / "flash.bin").write_bytes(b"x")
        r = ws.export_project(str(tmp_path / "share.zip"))
        import zipfile
        names = zipfile.ZipFile(r["path"]).namelist()
        assert "share/espsim.json" in names and "share/sketch/sketch.ino" in names and "share/sd_seed/hi.txt" in names
        assert not any(".espsim" in n for n in names)
        ws.import_project(r["path"], str(tmp_path / "copy"))
        assert ws.project.root == (tmp_path / "copy").resolve() and ws.project.part("oled")
        with pytest.raises(Exception):
            ws.import_project(r["path"], str(tmp_path / "copy"))           # not empty
    finally:
        ws.watcher.stop()


def test_import_a_wokwi_project(tmp_path):
    from espsim.service import Workspace
    src = tmp_path / "wk"; src.mkdir()
    (src / "diagram.json").write_text(json.dumps({
        "version": 1, "parts": [
            {"type": "board-esp32-devkit-c-v4", "id": "esp", "top": 0, "left": 0},
            {"type": "wokwi-led", "id": "led1", "top": 10, "left": 100, "attrs": {"color": "green"}},
            {"type": "wokwi-resistor", "id": "r1", "attrs": {"value": "220"}},
            {"type": "wokwi-pushbutton", "id": "btn1", "attrs": {}},
            {"type": "wokwi-ssd1306", "id": "oled1", "attrs": {}},
            {"type": "wokwi-hc-sr04", "id": "ultra", "attrs": {}},
            {"type": "wokwi-logic-analyzer", "id": "la", "attrs": {}}],
        "connections": [["esp:TX", "$serialMonitor:RX", "", []], ["esp:D2", "r1:1", "green", []], ["r1:2", "led1:A", "green", []],
                        ["led1:C", "esp:GND.1", "black", []], ["btn1:1.l", "esp:15", "blue", []], ["btn1:2.l", "esp:GND.2", "", []],
                        ["oled1:SDA", "esp:21", "", []], ["oled1:SCL", "esp:22", "", []], ["ultra:TRIG", "esp:5", "", []],
                        ["ultra:ECHO", "esp:18", "", []]]}))
    (src / "sketch.ino").write_text("void setup() {}\nvoid loop() {}\n")
    ws = Workspace(headless=True)
    try:
        r = ws.import_wokwi(str(src / "diagram.json"), str(tmp_path / "out"))
        p = ws.project
        assert p.board.id == "esp32-devkitc"
        assert p.part("led1")["pins"] == {"a": 2} and p.part("led1")["color"] == "green"     # through the resistor
        assert p.part("btn1")["pins"] == {"io": 15}
        assert p.part("oled1")["pins"] == {"sda": 21, "scl": 22}
        assert p.part("ultra")["pins"] == {"trig": 5, "echo": 18}
        assert any("la (" in n for n in r["notes"]) and not any("r1" in n for n in r["notes"])
        assert (p.sketch_main()).read_text().startswith("void setup")
    finally:
        ws.watcher.stop()


def test_serial_plotter_parses_samples():
    from espsim.gui.plotter import parse
    assert parse("12 7.5 -3") == {"1": 12.0, "2": 7.5, "3": -3.0}
    assert parse("1.5,2e3") == {"1": 1.5, "2": 2000.0}
    assert parse("temp:21.5 hum=40") == {"temp": 21.5, "hum": 40.0}
    assert parse("espOS ready") == {} and parse("") == {}


def test_power_estimate():
    from espsim.power import estimate
    p = Project.load(str(Path(__file__).parent.parent / "examples" / "kitchen_sink")) if (Path(__file__).parent.parent / "examples" / "kitchen_sink" / "espsim.json").exists() else None
    if p is None:
        pytest.skip("no example")
    on = estimate(p, {q["id"]: {"on": True, "brightness": 1.0, "backlight": True} for q in p.parts}, "active", wifi=True)
    off = estimate(p, {}, "deep_sleep")
    assert on["total_ma"] > off["total_ma"] > 0 and on["chip_ma"] == 110.0
    assert all(r["ma"] >= 0 for r in on["parts"])


def test_engine_stops_when_espsim_dies(tmp_path):
    """An engine whose espSim crashed stops by itself (--exit-with-parent) instead of running on unseen."""
    import subprocess, sys, time, os
    from espsim import sim
    if not paths.engine_binary().exists() or not sim._engine_supports("--exit-with-parent"):
        pytest.skip("engine not built with --exit-with-parent")
    # on Windows the promise is kept by a job object (espsim.winjob), as the app starts the engine
    code = ("import subprocess, sys, os; sys.path.insert(0, sys.argv[3]); from espsim import winjob; "
            "p = subprocess.Popen([sys.argv[1], '--exit-with-parent', '--chip', 's3', "
            "'--boot', 'rom', '--max-seconds', '600', '--rom', sys.argv[2]], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, "
            "stdin=subprocess.DEVNULL); winjob.adopt(p); print(p.pid, flush=True); os._exit(1)")
    roms = paths.rom_dir() / "esp32s3_rev0_rom.elf"
    out = subprocess.run([sys.executable, "-c", code, str(paths.engine_binary()), str(roms), str(paths.ROOT)],
                         capture_output=True, text=True)
    pid = int(out.stdout.split()[0])
    from espsim import winjob
    deadline = time.time() + 5
    while time.time() < deadline:
        if not winjob.alive(pid):
            return
        time.sleep(0.2)
    if os.name != "nt":
        os.kill(pid, 9)
    raise AssertionError("the engine kept running after its parent died")


def test_set_input_refuses_pins_the_board_does_not_have(tmp_path):
    from espsim.service import Workspace, WorkspaceError
    if not paths.arduino_cli().exists() or not paths.engine_binary().exists():
        pytest.skip("needs arduino-cli and the engine (the integration setup)")
    w = Workspace(headless=True)
    try:
        w.new_project(str(tmp_path / "p"), template="blink")
        w.set_sim_config(hostfwd=[])
        w.start_sim()
        for bad in ((999, 1), (-1, 1), (4, 2)):
            with pytest.raises(WorkspaceError):
                w.set_input(*bad)
        assert w.set_input(4, 1) == {"pin": 4, "level": 1}
    finally:
        w.stop_sim(); w.watcher.stop()


def test_five_volt_modules_are_flagged(tmp_path):
    """A 5 V module straight on 3.3 V pins is a warning with the fix; its `supply` property silences it."""
    p = Project.create(tmp_path / "p", board="esp32s3-devkitc-1")
    p.parts.append({"id": "sonar", "type": "hcsr04", "pins": {"trig": 4, "echo": 5}})
    w = [i for i in p.validate() if i.part == "sonar" and "5 V module" in i.message]
    assert w and w[0].level == "warning" and "echo on GPIO5" in w[0].message and "divider" in w[0].message
    p.parts[-1]["supply"] = "5V, level-shifted"
    assert not [i for i in p.validate() if "5 V module" in i.message]
    assert any(pr.name == "supply" for pr in catalog.PARTS["ws2812"].props)


def test_i2c_pullups_and_pin_current_are_checked(tmp_path):
    """A bus of bare I2C chips has no pull-ups (a module on it has them); an LED's current per pin from its series
    resistor: no resistor is an error, a small one a warning, 220 ohm fine."""
    p = Project.create(tmp_path / "p", board="esp32s3-devkitc-1")
    p.parts.append({"id": "io", "type": "mcp23017", "pins": {"sda": 8, "scl": 9}, "addr": 0x20})
    pull = lambda: [i for i in p.validate() if "pull-ups on the I2C bus" in i.message]
    assert pull() and pull()[0].level == "warning" and "SDA GPIO8 / SCL GPIO9" in pull()[0].message
    p.parts.append({"id": "env", "type": "bme280", "pins": {"sda": 8, "scl": 9}, "addr": 0x76})
    assert not pull()                                           # the BME280 module pulls the bus up
    p.parts[-1]["pullups"] = False
    assert pull()
    next(q for q in p.parts if q["id"] == "io")["pullups"] = True
    assert not pull()
    p.parts.append({"id": "led", "type": "led", "pins": {"a": 5}, "color": "#ff0000"})
    cur = lambda: [i for i in p.validate() if i.part == "led" and " mA" in i.message]
    assert not cur()                                            # 220 ohm, red: 6 mA
    p.parts[-1]["resistor"] = 47
    assert cur() and cur()[0].level == "warning" and "28 mA" in cur()[0].message
    p.parts[-1]["resistor"] = 20
    assert cur()[0].level == "error"
    p.parts[-1]["resistor"] = 0
    assert cur()[0].level == "error" and "no series resistor" in cur()[0].message
    assert any(pr.name == "pullups" for pr in catalog.PARTS["ssd1306"].props)


def test_usb_console_follows_the_board_definition():
    """Which console the firmware prints on comes from the core's boards.txt: the XIAO ESP32-S3 has USB CDC on by
    default and its CDCOnBoot option names are the other way round from the DevKit's."""
    from espsim.service import Workspace
    if Workspace._cdc_on_boot("esp32:esp32:esp32s3") is None:
        pytest.skip("no Arduino-ESP32 core here")
    assert Workspace._cdc_on_boot("esp32:esp32:esp32s3") is False
    assert Workspace._cdc_on_boot("esp32:esp32:esp32s3:CDCOnBoot=cdc") is True
    assert Workspace._cdc_on_boot("esp32:esp32:XIAO_ESP32S3:PSRAM=opi") is True
    assert Workspace._cdc_on_boot("esp32:esp32:XIAO_ESP32S3:CDCOnBoot=cdc") is False


def test_doctor_reports_every_check():
    from espsim import doctor
    res = doctor.checks()
    assert res and all(level in ("ok", "warn", "fail") for level, _ in res)
    text = "\n".join(t for _, t in res)
    sd = "SD card images" if os.name == "nt" else "mtools"           # Windows: noted as not there yet
    for what in ("Python", "engine", "arduino-cli", sd, "port 8088"):
        assert what in text, text


def test_syntax_scanner_knows_strings_and_comments():
    """Keywords and comments only in code: "//" or "--" inside a string stays a string; block comments and long
    strings carry over lines."""
    from espsim.gui.syntax import LANGS, lang_for, scan

    def styles(lang, lines):
        out, st = [], 0
        for line in lines:
            spans, st = scan(line, LANGS[lang], st)
            out.append({line[s:s + n]: k for s, n, k in spans})
        return out
    c = styles("cpp", ['const char *u = "http://x"; // c', "/* a", "b */ return 1;"])
    assert c[0]['"http://x"'] == "string" and c[0]["// c"] == "comment" and c[0]["const"] == "keyword"
    assert c[1]["/* a"] == "comment" and c[2]["b */"] == "comment" and c[2]["return"] == "keyword"
    lua = styles("lua", ['local s = "a -- b" -- c', "--[[ x", "y ]] print(s)"])
    assert lua[0]['"a -- b"'] == "string" and lua[0]["-- c"] == "comment"
    assert lua[2]["y ]]"] == "comment" and lua[2]["print"] == "builtin"
    py = styles("python", ['x = """a', 'b""" # c'])
    assert py[0]['"""a'] == "string" and py[1]['b"""'] == "string" and py[1]["# c"] == "comment"
    assert [lang_for(p).name for p in ("s.ino", "app.lua", "CMakeLists.txt", "sdkconfig.defaults", "espsim.json")] == \
        ["cpp", "lua", "cmake", "kconfig", "json"]


def test_start_page_lists_examples_and_returns_the_choice():
    import os
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    from espsim.gui.launcher import StartPage, examples
    ex = {f.name: k for _t, _l, f, k in examples()}
    # (espOS is a submodule, absent in a plain checkout: the examples of espSim's own)
    assert ex.get("sensors") == "project" and ex.get("two_boards") == "system", ex
    dlg = StartPage([str(paths.ROOT / "examples" / "sensors")])
    assert dlg.recent.count() == 1 and dlg.examples.count() == len(ex)
    it = next(dlg.examples.item(i) for i in range(dlg.examples.count()) if "espnow" in dlg.examples.item(i).text())
    dlg.examples.itemActivated.emit(it)
    assert dlg.choice == ("example", str(paths.ROOT / "examples" / "espnow"), "system")     # opened as a copy
    dlg.close()
    del app


def _gui_env(tmp_path, monkeypatch):
    """Offscreen Qt with settings and state in tmp_path (not the user's own)."""
    import os
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("ESPSIM_STATE_DIR", str(tmp_path / "state"))
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def test_voltage_divider_properties_are_not_adc_limited(proj, tmp_path, monkeypatch):
    app = _gui_env(tmp_path, monkeypatch)
    from PySide6.QtWidgets import QDoubleSpinBox, QLabel
    from espsim.gui.properties import Inspector
    part = proj.add_part("voltage_divider", {"sig": 4}, props={"vin": 10})
    w = Inspector()
    try:
        w.show_project(proj, part["id"])
        assert [s.value() for s in w.findChildren(QDoubleSpinBox)] == [10, 10000, 10000]
        assert any("5 V" in l.text() and "3.3 V" in l.text() for l in w.findChildren(QLabel))
        part["r1"] = "oops"
        w.show_project(proj, part["id"])
        assert any("must be numbers" in l.text() for l in w.findChildren(QLabel))
    finally:
        w.close()
        del app


def test_clicking_the_board_shows_its_properties(tmp_path, monkeypatch):
    """The board on the canvas is selectable: clicking it (or the empty canvas) leaves the part and shows the board's
    details (chip, memory, GPIOs, reserved pins) in Properties."""
    app = _gui_env(tmp_path, monkeypatch)
    from PySide6.QtWidgets import QGroupBox
    from espsim.gui.mainwindow import MainWindow
    p = Project.create(tmp_path / "b", template="blink")
    w = MainWindow(serve_agents=False)
    try:
        w.open_project(str(p.root))
        pid = p.parts[0]["id"]
        w.select_part(pid)
        assert w.selected == pid and not w.circuit.board.isSelected()
        w.circuit.boardSelected.emit()
        assert w.selected is None and w.circuit.board.isSelected()
        titles = [g.title() for g in w.inspector.findChildren(QGroupBox) if g.isVisibleTo(w.inspector)]
        assert "Board details" in titles and "Board" in titles, titles
        text = " ".join(l.text() for g in w.inspector.findChildren(QGroupBox) if g.title() == "Board details"
                        for l in g.findChildren(__import__("PySide6.QtWidgets", fromlist=["QLabel"]).QLabel))
        assert "ESP32-S3" in text and "240 MHz" in text and "GPIO0" in text, text
    finally:
        w.ws.watcher.stop()
        w.close()


def test_system_editor_saves_a_valid_system(tmp_path, monkeypatch):
    """The system editor writes system.json that opens; a link that would not open is refused and the old file kept;
    renaming or removing a board carries through its links."""
    app = _gui_env(tmp_path, monkeypatch)
    import json
    from espsim.gui import system_editor as SE
    from espsim.system import System
    warnings = []
    monkeypatch.setattr(SE.QMessageBox, "warning", lambda *a, **k: warnings.append(a[2]))
    root = tmp_path / "sys"
    root.mkdir()
    for n in ("a", "b", "c"):
        Project.create(root / n, n, template="blink")
    ed = SE.SystemEditor(root, new=True)
    ed.boards = [["a", "a"], ["b", "b"], ["c", "c"]]
    ed.links = [{"uart": ["a:uart1", "b:uart1"]}, {"wifi": ["a", "b", "c"], "ssid": "home", "psk": ""}]
    ed.desc.setText("three boards")
    ed._save()
    assert ed.saved and not warnings
    s = System(root)
    assert [s.ip_for(n) for n in "abc"] == ["10.0.2.15", "10.0.2.16", "10.0.2.17"]
    assert s.links == [("a", "uart1", "b", "uart1")] and s.wifi[0]["ssid"] == "home"
    assert SE.links_of("c", ed.links) == ['Wi-Fi: a, b, c  on "home" (open)']
    # refused: a Wi-Fi network of one board; the saved file stays as it was
    before = (root / "system.json").read_text()
    ed2 = SE.SystemEditor(root)
    ed2.links = [{"wifi": ["a"]}]
    ed2._save()
    assert not ed2.saved and warnings and (root / "system.json").read_text() == before
    # rename and remove follow the links
    assert SE._renamed_in({"uart": ["a:uart1", "b:uart2"]}, "b", "z") == {"uart": ["a:uart1", "z:uart2"]}
    assert SE._without({"wifi": ["a", "b", "c"], "ssid": "x"}, "c") == {"wifi": ["a", "b"], "ssid": "x"}
    assert SE._without({"espnow": ["a", "b"]}, "a") is None
    assert SE._without({"uart": ["a:uart1", "b:uart1"]}, "c") == {"uart": ["a:uart1", "b:uart1"]}
    assert json.loads(before)["description"] == "three boards"


def test_start_sh_goes_on_without_espos():
    """start.sh: espOS is optional; fetching it never stops the script (no git, no access, offline)."""
    text = (paths.ROOT / "start.sh").read_text()
    block = text[text.index("# espOS is optional"):]
    block = block[:block.index("\nfi\n") + 4]
    assert "git submodule update --init examples/espos" in block
    assert "if ! GIT_TERMINAL_PROMPT=0 GCM_INTERACTIVE=never timeout 120 git submodule update" in block   # caught
    assert "touch .espsim-no-espos" in block and "[ ! -f .espsim-no-espos ]" in block    # tried once, not at every start


def test_espsim_runs_without_sound(monkeypatch):
    """No Qt Multimedia (libpulse missing, as on CI): espSim is silent instead of failing to start."""
    import importlib
    import sys
    monkeypatch.setitem(sys.modules, "PySide6.QtMultimedia", None)           # importing it raises ImportError
    from espsim.gui import audio
    try:
        importlib.reload(audio)
        assert audio.AVAILABLE is False and audio.WHY
        out = audio.AudioOut()
        out.feed(b"\x00\x01" * 100, 16000)                                      # ignored, no error
        out.set_volume(0.5)
        out.close()
    finally:
        monkeypatch.undo()
        importlib.reload(audio)


def test_examples_open_as_a_copy_and_systems_in_recent(tmp_path, monkeypatch):
    """An example opens as the user's copy in ~/espsim-projects (the shipped one is untouched); a system goes in Recent
    (its boards do not), and an entry can be removed."""
    app = _gui_env(tmp_path, monkeypatch)
    import shutil
    from espsim.gui.mainwindow import MainWindow
    from espsim.service import Workspace
    monkeypatch.setattr(MainWindow, "_projects_dir", staticmethod(lambda: tmp_path / "mine"))
    ex = tmp_path / "examples" / "blinky"
    Project.create(ex, "blinky", template="blink")
    w = MainWindow(serve_agents=False)
    try:
        w.open_example(str(ex), "project")
        assert w.ws.project.root == (tmp_path / "mine" / "blinky").resolve()
        sk = w.ws.project.sketch_main()
        sk.write_text(sk.read_text() + "\n// mine\n")
        assert "// mine" not in (ex / "sketch" / "sketch.ino").read_text()
        # a system: in Recent as one entry, its boards not
        sysdir = tmp_path / "sys"
        shutil.copytree(paths.ROOT / "examples" / "espnow", sysdir, ignore=shutil.ignore_patterns("build", ".espsim"))
        w.open_system(str(sysdir))
        rec = Workspace.recent_projects()
        assert rec[0] == str(sysdir.resolve()) and not any(r.startswith(str(sysdir.resolve()) + "/") for r in rec), rec
        Workspace.forget(rec[0])
        assert str(sysdir.resolve()) not in Workspace.recent_projects()
    finally:
        for x in list(w.system_windows):
            x.ws.watcher.stop()
            x.close()
        w.ws.watcher.stop()
        w.close()


def test_every_board_picture_paints():
    """Each board's look (PCB, module, connectors, buttons, LEDs, its name in a band under the pins) paints offscreen."""
    import os
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtCore import QRectF
    from PySide6.QtGui import QColor, QImage, QPainter
    from PySide6.QtWidgets import QApplication, QGraphicsScene
    app = QApplication.instance() or QApplication([])
    from espsim.gui.circuit import PIN_PITCH, BoardItem
    for spec in catalog.BOARDS.values():
        sc = QGraphicsScene()
        it = BoardItem(spec)
        sc.addItem(it)
        assert it.h == it.rows * PIN_PITCH + 70 + (40 if spec.look else 0) and spec.look, spec.id
        img = QImage(260, it.h + 40, QImage.Format_ARGB32)
        img.fill(QColor("#ffffff"))
        p = QPainter(img)
        sc.render(p, QRectF(0, 0, 260, it.h + 40), it.boundingRect())
        p.end()
        assert img.pixelColor(130, it.h // 2) != QColor("#ffffff"), spec.id      # the board drew
    assert app


def test_closing_a_board_window_takes_it_out_of_the_system(tmp_path, monkeypatch):
    """A system's board window closed: Run all and Stop all no longer reach it (no hidden board left running)."""
    app = _gui_env(tmp_path, monkeypatch)
    import shutil
    from espsim.gui.mainwindow import MainWindow
    sysdir = tmp_path / "sys"
    shutil.copytree(paths.ROOT / "examples" / "espnow", sysdir, ignore=shutil.ignore_patterns("build", ".espsim"))
    w = MainWindow(serve_agents=False)
    try:
        w.open_system(str(sysdir))
        lamp = w.system_windows[0]
        assert lamp.system_of is w.system and lamp.a_stop_all.isEnabled()
        lamp.close()
        assert lamp not in w.system_windows and lamp.system_of is None
        ran = []
        monkeypatch.setattr(MainWindow, "run", lambda self, restart=False: ran.append(self))
        w.run_all_boards()
        assert ran == [w]
    finally:
        w.ws.watcher.stop()
        w.close()


def test_selection_files_settings_rename_wiring(tmp_path, monkeypatch):
    """Delete and copy act on every selected part; the project tree makes, renames and deletes files (not the main
    sketch); the settings dialog saves what only agents could set; the project is renamed; the wiring list and the
    console's text are saved."""
    app = _gui_env(tmp_path, monkeypatch)
    import json
    from PySide6.QtWidgets import QApplication, QInputDialog, QMessageBox
    from espsim.gui.mainwindow import MainWindow
    from espsim.gui.sim_settings import SimSettings
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.Yes)
    p = Project.create(tmp_path / "proj", template="blink")
    w = MainWindow(serve_agents=False)
    try:
        w.open_project(str(p.root))
        ids = [q["id"] for q in w.ws.project.parts]
        assert len(ids) >= 2
        for pid in ids:
            w.circuit.items_by_id[pid].setSelected(True)
        w.copy_part()
        assert len(json.loads(QApplication.clipboard().text())["espsim_parts"]) == len(ids)
        w.delete_selected()
        assert w.ws.project.parts == []
        # files
        answers = iter([("helpers.h", True), ("utils.h", True)])
        monkeypatch.setattr(QInputDialog, "getText", lambda *a, **k: next(answers))
        w._new_file("sketch")
        h = p.root / "sketch" / "helpers.h"
        assert h.exists() and h.read_text().startswith("#pragma once")
        w._rename_file("sketch/helpers.h")
        assert not h.exists() and (p.root / "sketch" / "utils.h").exists()
        w._delete_file("sketch/utils.h")
        assert not (p.root / "sketch" / "utils.h").exists()
        # settings
        dlg = SimSettings(w.ws, w)
        dlg.aps.add(["home", "secret123"])
        dlg.near.add(["Neighbour", 6, -70, 1])
        dlg.ble.setChecked(True)
        dlg.ble_near.add(["Thermo", -60])
        dlg.console.setCurrentIndex(dlg.console.findData("uart0"))
        dlg.psram.setCurrentIndex(dlg.psram.findData(2))
        dlg._save()
        s = json.loads((p.root / "espsim.json").read_text())["sim"]
        assert s["wifi"] == [{"ssid": "home", "psk": "secret123"}] and s["ble"] is True and s["console"] == "uart0"
        assert s["wifi_nearby"][0]["ssid"] == "Neighbour" and s["ble_nearby"] == [{"name": "Thermo", "rssi": -60}]
        assert s["psram_mb"] == 2
        bad = SimSettings(w.ws, w)
        bad.aps.add(["x", "short"])
        with pytest.raises(ValueError):
            bad.values()
        # rename, wiring list, console
        w._rename_project("Weather station")
        assert json.loads((p.root / "espsim.json").read_text())["name"] == "Weather station"
        assert "Weather station" in w.windowTitle()
        w.ws.add_part("led", pins={"a": 5})
        md = w.ws.wiring_list()
        assert "| led1 | a | GPIO5 |" in md and "## Parts" in md, md
        w.console.out.setPlainText("hello\nworld")
        out = w.console.save_as(str(tmp_path / "c.txt"))
        assert (tmp_path / "c.txt").read_text() == "hello\nworld" and out
    finally:
        w.ws.watcher.stop()
        w.close()


def test_gdb_mi_parser():
    """The debugger reads GDB/MI: results, async stops with nested frames and lists, console text with escapes."""
    from espsim.debugger import mi_quote, parse_line
    k, tok, cls, res = parse_line('12^done,bkpt={number="1",type="breakpoint",file="sketch.ino",'
                                  'fullname="/p/sketch/sketch.ino",line="11",thread-groups=["i1"]}\n')
    assert (k, tok, cls) == ("result", 12, "done") and res["bkpt"]["line"] == "11" and res["bkpt"]["thread-groups"] == ["i1"]
    k, tok, cls, res = parse_line('*stopped,reason="breakpoint-hit",bkptno="1",frame={addr="0x42001a17",func="bumpCounter",'
                                  'args=[{name="by",value="3"}],file="sketch.ino",fullname="/p/s.ino",line="11"},thread-id="1"')
    assert k == "exec" and cls == "stopped" and res["frame"]["func"] == "bumpCounter" and res["frame"]["args"][0]["value"] == "3"
    k, _, _, res = parse_line('5^done,stack=[frame={level="0",func="a"},frame={level="1",func="b"}]')
    assert [f["func"] for f in res["stack"]] == ["a", "b"]
    k, _, _, text = parse_line('~"Hardware watchpoint 2: counter\\n"')
    assert k == "console" and text == "Hardware watchpoint 2: counter\n"
    _, _, _, res = parse_line('7^done,value="{raw = 1, s = \\"h\\\\303\\\\251\\"}"')
    assert res["value"] == '{raw = 1, s = "h\\303\\251"}'
    assert parse_line("(gdb)")[0] == "prompt"
    assert parse_line('3^error,msg="No symbol \\"x\\" in current context."')[3]["msg"] == 'No symbol "x" in current context.'
    assert mi_quote('a "b" \\c') == '"a \\"b\\" \\\\c"'


def test_editor_breakpoints_and_stop_marker(tmp_path, monkeypatch):
    """A click in the editor's margin sets a breakpoint (and clears it); the tabs keep them per file and say so; the
    stop marker opens the file at the line; the Debug panel shows a stack, variables and watches."""
    app = _gui_env(tmp_path, monkeypatch)
    from PySide6.QtCore import QPointF, Qt
    from PySide6.QtGui import QMouseEvent
    from PySide6.QtCore import QEvent
    from espsim.gui.debug_view import DebugView
    from espsim.gui.editor import EditorTabs
    f = tmp_path / "s.ino"
    f.write_text("void setup() {\n  int a = 1;\n  a++;\n}\nvoid loop() {}\n")
    tabs = EditorTabs()
    tabs.resize(600, 400)
    tabs.show()
    got = []
    tabs.breakpointToggled.connect(lambda p, l, on: got.append((p, l, on)))
    ed = tabs.open(f)
    app.processEvents()
    top = ed.blockBoundingGeometry(ed.document().findBlockByNumber(1)).translated(ed.contentOffset()).top()
    y = top + ed.blockBoundingRect(ed.document().findBlockByNumber(1)).height() / 2
    ev = QMouseEvent(QEvent.MouseButtonPress, QPointF(8, y), QPointF(8, y), Qt.LeftButton, Qt.LeftButton, Qt.NoModifier)
    ed.gutter.mousePressEvent(ev)                                    # a click in the margin, beside line 2
    assert ed.breakpoints == {2} and got == [(str(f.resolve()), 2, True)]
    assert tabs.breakpoints == {str(f.resolve()): {2}}
    ed.toggle_breakpoint(2)
    assert tabs.breakpoints == {} and got[-1][2] is False
    tabs.set_all_breakpoints({str(f): {3}})
    assert ed.breakpoints == {3}
    tabs.set_exec(str(f), 3)
    assert ed.exec_line == 3
    tabs.set_exec(None, None)
    assert ed.exec_line is None
    dv = DebugView({})
    dv.show_stack([{"func": "loop", "file": str(f), "line": 3, "addr": "0x1"}, {"func": "loopTask", "file": None, "line": None, "addr": "0x2"}])
    dv.show_variables([{"name": "a", "type": "int", "value": "2", "arg": False}])
    dv.watches = ["a * 2"]
    dv.show_watches({"a * 2": "4"})
    assert dv.stack.count() == 2 and dv.vars.item(0, 1).text() == "2" and dv.watch.item(0, 1).text() == "4"
    edited = []
    dv.variableEdited.connect(lambda n, v: edited.append((n, v)))
    dv.vars.item(0, 1).setText("5")
    assert edited == [("a", "5")]
    tabs.close()


def test_debug_builds_are_their_own():
    """Debug mode builds Arduino sketches with -Og under their own cache key; ESP-IDF projects are left alone."""
    from espsim.builder import debug_build
    class P:
        def __init__(self, gdb, fw):
            self.data, self.framework = {"sim": {"gdb": gdb}}, fw
    assert debug_build(P(True, "arduino")) and not debug_build(P(False, "arduino")) and not debug_build(P(True, "esp-idf"))


def test_compiler_errors_with_windows_paths_are_parsed():
    from espsim.builder import DIAG_RE
    m = DIAG_RE.match(r"C:\Users\me\proj\sketch\sketch.ino:12:3: error: 'foo' was not declared in this scope")
    assert m and m["file"] == r"C:\Users\me\proj\sketch\sketch.ino" and m["line"] == "12" and m["level"] == "error"
    m = DIAG_RE.match("/home/me/proj/sketch/sketch.ino:4:1: warning: unused variable 'x'")
    assert m and m["file"] == "/home/me/proj/sketch/sketch.ino" and m["level"] == "warning"


def test_writing_espsim_json_checks_it_and_is_an_undo_step(tmp_path):
    from espsim.service import Workspace, WorkspaceError
    ws = Workspace(headless=True)
    try:
        ws.new_project(str(tmp_path / "w"), template="empty")
        good = ws.read_file("espsim.json")
        with pytest.raises(WorkspaceError):
            ws.write_file("espsim.json", "{ not json", origin="agent")
        assert ws.read_file("espsim.json") == good                  # the broken text was not written
        data = json.loads(good)
        data["parts"].append({"id": "led9", "type": "led", "pins": {"a": 5}})
        ws.write_file("espsim.json", json.dumps(data), origin="agent")
        assert any(p["id"] == "led9" for p in ws.project.parts)
        ws.undo()                                                     # the agent's edit can be taken back
        assert not any(p["id"] == "led9" for p in ws.project.parts)
    finally:
        ws.watcher.stop()


def test_new_source_files_are_noticed(tmp_path):
    import time
    from espsim.project import FileWatcher
    from espsim.service import is_source
    seen = []
    (tmp_path / "build").mkdir()
    w = FileWatcher(seen.append, interval=0.05)
    try:
        w.watch_tree(tmp_path, is_source)
        (tmp_path / "extra.h").write_text("#define X 1\n")          # created after the watch began
        (tmp_path / "notes.txt").write_text("not a source")
        (tmp_path / "build" / "gen.h").write_text("// build output")
        deadline = time.time() + 5
        while not seen and time.time() < deadline:
            time.sleep(0.05)
        time.sleep(0.4)
        assert seen == [tmp_path / "extra.h"]
        w.unwatch_all()
        (tmp_path / "late.h").write_text("")
        time.sleep(0.5)
        assert seen == [tmp_path / "extra.h"]                         # nothing after unwatch_all
    finally:
        w.stop()


def test_state_names_cannot_leave_the_states_folder(tmp_path):
    from espsim.service import Workspace, WorkspaceError
    ws = Workspace(headless=True)
    try:
        ws.new_project(str(tmp_path / "s"), template="empty")
        for bad in ("../../espsim", "../x", "a/b", "..", ""):
            with pytest.raises(WorkspaceError):
                ws.delete_state(bad)
            with pytest.raises(WorkspaceError):
                ws.restore_state(bad)
        assert (tmp_path / "s" / "espsim.json").exists()
        with pytest.raises(WorkspaceError):
            ws.delete_state("never-saved")
    finally:
        ws.watcher.stop()


def test_decode_says_which_pins_a_protocol_takes(tmp_path):
    from types import SimpleNamespace
    from espsim.analyzer import SignalStore
    from espsim.service import Workspace, WorkspaceError
    ws = Workspace(headless=True)
    try:
        ws.new_project(str(tmp_path / "d"), template="empty")
        ws.session = SimpleNamespace(signals=SignalStore())                # a finished run's capture
        with pytest.raises(WorkspaceError, match="sda, scl"):
            ws.decode("i2c", {"data": 8, "clock": 9})
        with pytest.raises(WorkspaceError, match="GPIO numbers"):
            ws.decode("uart", {"pin": "rx"}, options={"baud": 9600})
        assert ws.decode("uart", {"pin": 44}, options={"baud": 9600}) == {"frames": [], "count": 0}
    finally:
        ws.session = None
        ws.watcher.stop()


def test_a_build_for_another_board_or_older_sources_is_not_reused(tmp_path):
    import time
    from espsim.builder import BuildResult, Firmware
    from espsim.service import Workspace
    ws = Workspace(headless=True)
    try:
        ws.new_project(str(tmp_path / "b"), template="blink")
        out = tmp_path / "out"; out.mkdir()
        time.sleep(0.05)
        for n in ("boot.bin", "pt.bin", "app.bin"):
            (out / n).write_bytes(b"\0")
        ws.last_build = BuildResult(True, 1.0, Firmware(out / "boot.bin", out / "pt.bin", out / "app.bin", None))
        ws.last_build_for = ws._build_target(ws.project)
        assert ws.current_firmware() is not None
        ws.set_board("esp32c3-devkitm-1")                          # an S3 build must not run on a C3
        assert ws.current_firmware() is None
        ws.undo()
        assert ws.current_firmware() is not None
        time.sleep(0.05)
        main = ws.project.sketch_main()
        main.write_text(main.read_text() + "\n// edited\n")         # sources newer than the build
        assert ws.current_firmware() is None
    finally:
        ws.watcher.stop()


def test_edits_from_before_a_run_do_not_restart_it(tmp_path):
    import time
    from espsim.project import FileWatcher
    from espsim.service import is_source
    seen = []
    w = FileWatcher(seen.append, interval=0.05)
    try:
        (tmp_path / "a.h").write_text("1")
        cfg = tmp_path.parent / f"{tmp_path.name}-espsim.json"
        cfg.write_text("{}")
        w.watch(cfg)
        w.watch_tree(tmp_path, is_source)
        w._stop.set(); w._thread.join()                  # (no polling while the files change: a run starting)
        time.sleep(0.05)                                 # (a later modification time than the first write)
        (tmp_path / "a.h").write_text("2")
        (tmp_path / "b.h").write_text("new")
        cfg.write_text('{"x": 1}')
        w.adopt_new()                                    # the run takes them in
        w._stop.clear(); w._thread = __import__("threading").Thread(target=w._run, daemon=True); w._thread.start()
        time.sleep(0.6)
        assert seen == [cfg]                             # only espsim.json, which the app must reload
    finally:
        w.stop()
        cfg.unlink(missing_ok=True)


def test_bad_input_is_refused_with_a_clear_message(tmp_path):
    """What an agent (or a person) can get wrong is refused before it changes anything, and says what is expected."""
    from types import SimpleNamespace
    from espsim.analyzer import SignalStore
    from espsim.service import Workspace, WorkspaceError
    ws = Workspace(headless=True)
    try:
        ws.new_project(str(tmp_path / "v"), template="empty")
        ws.add_part("led", {"a": 5}, "led1")
        ws.add_part("button", {"io": 6}, "b1")
        ws.add_part("ili9341", None, "tft")
        before = ws.read_file("espsim.json")
        for pins, says in (({"zz": 5}, "has no pin 'zz'"), ({"a": 999}, "GPIO999 is not a pin"), ({"a": "x"}, "a GPIO number")):
            with pytest.raises(ValueError, match=says):
                ws.add_part("led", pins)
            with pytest.raises(ValueError, match=says):
                ws.update_part("led1", pins=pins)
        with pytest.raises(KeyError) as e:
            ws.update_part("nope", pins={"a": 5})
        assert str(e.value).startswith("no part 'nope' (parts: led1, b1, tft)")      # not a quoted KeyError
        for bad, says in ((dict(flash_mb=3), "flash_mb"), (dict(psram_mb=-1), "psram_mb"), (dict(hostfwd=["abc"]), "hostfwd"),
                          (dict(hostfwd=["80:x"]), "hostfwd"), (dict(wifi=[{"psk": "x"}]), "ssid"), (dict(ble_nearby=[{}]), "ble_nearby")):
            with pytest.raises(WorkspaceError, match=says):
                ws.set_sim_config(**bad)
        assert ws.read_file("espsim.json") == before                       # nothing was changed
        ws.set_sim_config(hostfwd=["8080:80", "9000"], flash_mb=16)        # good ones still go through
        with pytest.raises(WorkspaceError, match="is a folder"):
            ws.read_file("sketch")
        with pytest.raises(WorkspaceError, match="is a folder"):
            ws.write_file("sketch", "x")
        with pytest.raises(WorkspaceError, match="chip_state"):
            ws.power("weird")
        ws.session = SimpleNamespace(signals=SignalStore())
        with pytest.raises(WorkspaceError, match="before it starts"):
            ws.measure(5, 2.0, 1.0)
        # a running simulation (stand-in): presses go to buttons only, touches stay on the display
        sent = []
        ws.session = SimpleNamespace(running=True, sim_time=0.0, displays={0: (320, 240, b"", 1)}, display_ids=["tft"],
                                     display_index=lambda pid: 0 if pid == "tft" else None,
                                     set_gpio=lambda pin, lvl: sent.append((pin, lvl)), touch=lambda *a: sent.append(a))
        with pytest.raises(WorkspaceError, match="ili9341"):
            ws.press("tft", ms=None)                                    # (its first pin is the SPI clock)
        with pytest.raises(WorkspaceError, match="0 or more"):
            ws.press("b1", ms=-5)
        ws.press("b1", ms=None)
        assert sent == [(6, 0)]
        with pytest.raises(WorkspaceError, match="320 x 240"):
            ws.touch("tft", 320, 10)
        with pytest.raises(WorkspaceError, match="touch a display"):
            ws.touch("led1", 1, 1)
        ws.touch("tft", 319, 239)
        with pytest.raises(WorkspaceError, match="fps"):
            ws.start_recording(fps=0)
        with pytest.raises(WorkspaceError, match="target"):
            ws.start_recording(target="led1")
        with pytest.raises(WorkspaceError, match="GPIO999"):
            ws.set_voltage(999, 1.0)
    finally:
        ws.session = None
        ws.watcher.stop()


def test_wait_serial_says_when_the_pattern_is_not_a_regex():
    from espsim.sim import SimSession
    s = SimSession.__new__(SimSession)
    with pytest.raises(ValueError, match="not a valid regular expression"):
        SimSession.wait_serial(s, "(", 0.1)


def test_command_line_help_and_version_do_not_open_the_app():
    import subprocess, sys
    from espsim import __version__
    root = Path(__file__).resolve().parent.parent
    run = lambda *a: subprocess.run([sys.executable, "-m", "espsim", *a], cwd=root, capture_output=True, text=True, timeout=60,
                                    env={**os.environ, "QT_QPA_PLATFORM": "offscreen"})
    r = run("--help")
    assert r.returncode == 0 and "espsim.sh run PROJECT" in r.stdout
    r = run("--version")
    assert r.returncode == 0 and r.stdout.strip() == f"espSim {__version__}"
    r = run(str(root / "no-such-project"))
    assert r.returncode == 2 and "does not exist" in r.stderr


def test_micropython_firmware_goes_where_the_chips_bootloader_goes(tmp_path, monkeypatch):
    """MicroPython's image starts with the bootloader: at 0x1000 on the classic ESP32, at 0 on the S3 and C3, in the
    simulated flash and when a real board is flashed."""
    from espsim import flasher, mpy
    from espsim.builder import Firmware
    img = tmp_path / "mp.bin"
    img.write_bytes(b"\xe9" + b"M" * 99)
    flash = tmp_path / "flash.bin"
    mpy.compose_flash(img, flash, 1 << 20, tmp_path / "stamp", at=0x1000)
    data = flash.read_bytes()
    assert data[:0x1000] == b"\xff" * 0x1000 and data[0x1000:0x1000 + 100] == img.read_bytes() and len(data) == 1 << 20
    calls = []
    monkeypatch.setattr(flasher, "_run", lambda args, on_line, cancel: (calls.append(args), (True, ""))[1])
    for at in (0x1000, 0):
        flasher.flash(Firmware(img, img, img, None, merged=img, whole=True, whole_at=at), "/dev/null", "esp32")
        assert calls[-1][-2:] == [hex(at), str(img)]
    assert set(mpy.CHIPS) == {"s3", "esp32", "c3", "c6"}
