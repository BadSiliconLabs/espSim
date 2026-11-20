"""Build real firmware and run it in the engine. Needs tools/setup.sh to have run."""
import time

import pytest

from espsim import paths
from espsim.service import Workspace

pytestmark = pytest.mark.skipif(not paths.engine_binary().exists() or not paths.arduino_cli().exists(),
                                reason="engine or arduino-cli not installed (tools/setup.sh)")


@pytest.fixture
def ws():
    w = Workspace(headless=True)
    yield w
    w.stop_sim()
    w.watcher.stop()


def test_blink_button_led_and_live_rewire(ws, tmp_path):
    ws.new_project(str(tmp_path / "blink"), template="blink")
    assert ws.build()["ok"]
    ws.start_sim(build_first=False)
    assert ws.wait_serial("blink ready", 20)["found"]
    ws.press("btn1", 100)
    assert ws.wait_serial(r"pressed 1 times", 10)["found"]
    ws.run_for(2.6)
    m = ws.measure(5)
    assert m["edges"] >= 2 and abs(m["freq_hz"] - 1.0) < 0.05
    ws.update_part("led1", pins={"a": 6})          # a circuit edit restarts the run with the new wiring
    time.sleep(2.0)
    assert ws.session.running and ws.project.part("led1")["pins"]["a"] == 6


def test_oled_frame(ws, tmp_path):
    ws.new_project(str(tmp_path / "oled"), template="oled")
    ws.start_sim()
    ws.run_for(1.5)
    img = ws.display_image("oled")
    assert img.size == (128, 64)
    import numpy as np
    lit = int((np.asarray(img)[:, :, 0] > 128).sum())
    assert lit > 200, "the OLED shows text"


def test_sensors_with_real_libraries(ws):
    """BME280, MPU6050, DS18B20, HC-SR04 and XPT2046 through unmodified Arduino libraries."""
    ws.open_project(str(paths.ROOT / "examples" / "sensors"))
    ws.start_sim()
    assert ws.wait_serial("sensors ready", 30, since=0)["found"]
    assert ws.wait_serial(r"ds18b20 devices 1", 1, since=0)["found"]
    ws.set_sensor("bme", {"temperature": 31.5, "humidity": 70, "pressure": 990})
    ws.set_sensor("imu", {"az": -1.0})
    ws.set_sensor("probe", {"temperature": 41.25})
    ws.set_sensor("sonar", {"distance": 37})
    ws.wait_serial(r"BME.*cm\n", 10)
    line = ws.wait_serial(r"BME.*cm\n", 10)["match"]
    assert "T=31.50 H=70.0 P=990.0" in line and "az=-1.00" in line and "DS T=41.25" in line and "SR04 37.0 cm" in line
    ws.touch("tft", 160, 120, True)
    assert ws.wait_serial(r"XPT touch \d+ \d+", 5)["found"]
    log = ws.bus_log(device="bme", limit=50)
    assert any(t["what"] == "read reg 0xD0 -> 60" for t in log["transactions"]), "BME280 chip-id read on the bus"
    tft = ws.bus_log(device="tft", limit=400)["transactions"]
    assert any("SLPOUT" in t["what"] for t in tft) and any("CASET" in t["what"] for t in tft)
