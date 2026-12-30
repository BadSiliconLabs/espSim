"""Build real firmware and run it in the engine. Needs tools/setup.sh to have run."""
import re
import time
from pathlib import Path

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


def test_sensors_with_real_libraries(ws, tmp_path):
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
    pin = ws.project.part("probe")["pins"]["data"]
    ow = [f["text"] for f in ws.decode("onewire", {"pin": pin})["frames"]]
    assert "RESET" in ow and "PRESENCE" in ow and any("CONVERT T" in x for x in ow) and any("READ SCRATCHPAD" in x for x in ow), ow[:20]
    sr = ws.export_sigrok(str(tmp_path / "c.sr"), samplerate=200_000, t0=1.0, t1=2.0)["path"]
    import zipfile
    assert zipfile.ZipFile(sr).read("version") == b"2"


@pytest.mark.skipif(not (paths.idf_path() / "tools" / "idf.py").exists(), reason="ESP-IDF not installed (tools/setup.sh --idf)")
def test_esp_idf_project(ws, tmp_path):
    ws.new_project(str(tmp_path / "idf"), template="idf-blink")
    assert ws.project.framework == "esp-idf"
    r = ws.build()
    assert r["ok"], r["log_tail"][-1500:]
    ws.start_sim(build_first=False)
    assert ws.wait_serial("idf blink ready", 30, since=0)["found"]
    ws.press("btn1", 300)
    assert ws.wait_serial("pressed 1 times", 10, since=0)["found"]


@pytest.mark.parametrize("board", ["esp32-devkitc", "esp32c3-devkitm-1", "esp32c6-devkitc-1"])
def test_other_chips_run_wired_parts(ws, tmp_path, board):
    """The classic ESP32, the C3 and the C6 drive the same JSON-wired parts as the S3."""
    ws.new_project(str(tmp_path / board), template="oled", board=board)
    ws.add_part("bme280", id="bme")
    sda, scl = ws.project.board.i2c_default
    sketch = ws.read_file("sketch/sketch.ino").replace("#include <Adafruit_SSD1306.h>", "#include <Adafruit_SSD1306.h>\n#include <Adafruit_BME280.h>\nAdafruit_BME280 bme;")
    sketch = sketch.replace("  oled.setTextColor(SSD1306_WHITE);", '  oled.setTextColor(SSD1306_WHITE);\n  Serial.printf("bme %d T=%.2f\\n", bme.begin(0x76), bme.readTemperature());')
    ws.write_file("sketch/sketch.ino", sketch)
    ws.set_sensor("bme", {"temperature": 19.5})
    ws.start_sim()
    assert ws.wait_serial(r"bme 1 T=19.50", 30, since=0)["found"]
    ws.run_for(1.0)
    import numpy as np
    assert int((np.asarray(ws.display_image("oled"))[:, :, 0] > 128).sum()) > 100


GPS_SKETCH = r"""
#include <Arduino.h>
HardwareSerial gps(1);
String line;
void setup() {
  Serial.begin(115200);
  gps.begin(9600, SERIAL_8N1, 18, 17);
  gps.print("$PMTK220,1000*1F\r\n");               // a configuration sentence, as GPS libraries send
  Serial.println("gps ready");
}
void loop() {
  while (gps.available()) {
    char c = gps.read();
    if (c == '\n') {
      if (line.startsWith("$GPRMC") || line.startsWith("$GPGGA")) Serial.println(line);
      line = "";
    } else if (c != '\r') line += c;
  }
}
"""


def test_gps_module_on_a_uart(ws, tmp_path):
    """A GPS part sends NMEA at 9600 baud to Serial1; position, fix and route changes show up in the sentences."""
    ws.new_project(str(tmp_path / "gps"), template="blink")
    ws.add_part("gps", id="gps", pins={"tx": 18, "rx": 17}, props={"lat": 45.5, "lon": -9.25})
    ws.write_file("sketch/sketch.ino", GPS_SKETCH)
    ws.start_sim()
    assert ws.wait_serial("gps ready", 30, since=0)["found"]
    rmc = ws.wait_serial(r"\$GPRMC,[^\n]*\n", 5)["match"]
    assert ",A,4530.00000,N,00915.00000,W," in rmc, rmc
    gga = ws.wait_serial(r"\$GPGGA,[^\n]*\n", 3)["match"]
    body, _, sum_ = gga.strip()[1:].partition("*")
    import functools
    assert int(sum_, 16) == functools.reduce(lambda a, b: a ^ b, body.encode()), "a valid NMEA checksum"
    ws.set_sensor("gps", {"fix": 0})
    assert ws.wait_serial(r"\$GPRMC,[0-9.]+,V,", 5)["found"], "no fix: void sentences"
    ws.set_sensor("gps", {"fix": 1, "lat": -33.8688, "lon": 151.2093})
    assert ws.wait_serial(r"\$GPRMC,[0-9.]+,A,3352.12800,S,15112.55800,E,", 5)["found"]
    st = ws.sim_state()["parts"]["gps"]
    assert st["fix"] and st["bytes_in"] >= 18 and st["fixes"] >= 3


I2S_SKETCH = r"""
#include <Arduino.h>
#include <ESP_I2S.h>
I2SClass i2s;
void setup() {
  Serial.begin(115200);
  i2s.setPins(15, 16, 17);                                       // BCLK, WS, DOUT
  if (!i2s.begin(I2S_MODE_STD, 16000, I2S_DATA_BIT_WIDTH_16BIT, I2S_SLOT_MODE_STEREO)) Serial.println("i2s failed");
  Serial.println("tone");
  static int16_t buf[2 * 160];
  for (int block = 0; block < 100; block++) {                    // 1 s of 440 Hz
    for (int i = 0; i < 160; i++) {
      int16_t v = 12000 * sinf(2 * PI * 440 * (block * 160 + i) / 16000.0f);
      buf[2 * i] = v; buf[2 * i + 1] = v;
    }
    i2s.write((uint8_t *)buf, sizeof buf);
  }
  Serial.println("done");
}
void loop() { delay(100); }
"""


def test_i2s_speaker_audio(ws, tmp_path):
    """A MAX98357A speaker part: the firmware plays a 440 Hz tone over I2S (ESP_I2S); the session receives the audio
    stream and save_audio writes it as a WAV whose strongest frequency is 440 Hz."""
    ws.new_project(str(tmp_path / "tone"), template="blink")
    ws.add_part("max98357a", id="spk", pins={"bclk": 15, "lrc": 16, "din": 17})
    ws.write_file("sketch/sketch.ino", I2S_SKETCH)
    ws.start_sim()
    assert ws.wait_serial("done", 40, since=0)["found"]
    ws.run_for(1.0)
    a = ws.sim_state()["audio"]
    assert a["rate"] == 16000 and a["samples"] >= 12000, a
    r = ws.save_audio(str(tmp_path / "tone.wav"))
    import wave
    import numpy as np
    with wave.open(r["path"]) as w:
        assert w.getframerate() == 16000
        x = np.frombuffer(w.readframes(w.getnframes()), dtype="<i2").astype(float)
    assert 10000 < np.abs(x).max() <= 12001, np.abs(x).max()
    spec = np.abs(np.fft.rfft(x * np.hanning(len(x))))
    f = np.argmax(spec) * 16000 / len(x)
    assert abs(f - 440) < 5, f


CHIPS_SKETCH = r"""
#include <Wire.h>
#include <BH1750.h>
#include <Adafruit_SHT31.h>
#include <Adafruit_AHTX0.h>
#include <RTClib.h>
#include <Adafruit_INA219.h>
#include <Adafruit_ADS1X15.h>
#include <Adafruit_MCP4725.h>
#include <Adafruit_PCF8574.h>
BH1750 light; Adafruit_SHT31 sht; Adafruit_AHTX0 aht; RTC_DS3231 rtc; Adafruit_INA219 ina; Adafruit_ADS1115 ads;
Adafruit_MCP4725 dac; Adafruit_PCF8574 pcf;
void setup() {
  Serial.begin(115200);
  Wire.begin(SDA_PIN, SCL_PIN);
  Serial.printf("begin %d %d %d %d %d %d %d %d\n", light.begin(), sht.begin(0x44), aht.begin(), rtc.begin(), ina.begin(), ads.begin(),
                dac.begin(0x60), pcf.begin(0x20, &Wire));
  rtc.adjust(DateTime(2026, 12, 24, 18, 30, 0));
  dac.setVoltage(2048, false);
  pcf.pinMode(0, OUTPUT); pcf.digitalWrite(0, LOW); pcf.pinMode(5, INPUT);
  uint8_t w[] = {0x00, 0x10, 'h', 'i', '!'};                       // AT24C32: write 3 bytes at 0x0010
  Wire.beginTransmission(0x50); Wire.write(w, 5); Wire.endTransmission(); delay(10);
  Wire.beginTransmission(0x50); Wire.write(0x00); Wire.write(0x10); Wire.endTransmission();
  Wire.requestFrom(0x50, 3); char e[4] = {0}; for (int i = 0; i < 3; i++) e[i] = Wire.read();
  Serial.printf("eeprom %s\n", e);
  Serial.println("chips ready");
}
void loop() {
  sensors_event_t hum, temp; aht.getEvent(&hum, &temp);
  DateTime now = rtc.now();
  Serial.printf("lux=%.1f sht=%.2f/%.1f aht=%.2f/%.1f rtc=%02d:%02d ina=%.2fV/%.1fmA ads=%.3f pcf5=%d\n", light.readLightLevel(),
                sht.readTemperature(), sht.readHumidity(), temp.temperature, hum.relative_humidity, now.hour(), now.minute(),
                ina.getBusVoltage_V(), ina.getCurrent_mA(), ads.computeVolts(ads.readADC_SingleEnded(2)), pcf.digitalRead(5));
  delay(500);
}
"""


def test_i2c_chips_with_real_libraries(ws, tmp_path):
    """BH1750, SHT31, AHT20, DS3231, INA219, ADS1115, MCP4725, PCF8574 and an AT24C32 through their usual libraries."""
    ws.new_project(str(tmp_path / "chips"), template="blink")
    sda, scl = ws.project.board.i2c_default
    for ty in ("bh1750", "sht31", "aht20", "ds3231", "ina219", "ads1115", "at24c32", "mcp4725", "pcf8574"):
        ws.add_part(ty, id=ty, pins={"sda": sda, "scl": scl})
    ws.write_file("sketch/sketch.ino", CHIPS_SKETCH.replace("SDA_PIN", str(sda)).replace("SCL_PIN", str(scl)))
    ws.set_sensor("bh1750", {"lux": 523})
    ws.set_sensor("sht31", {"temperature": 21.5, "humidity": 55})
    ws.set_sensor("aht20", {"temperature": 19.25, "humidity": 62})
    ws.set_sensor("ina219", {"volts": 4.98, "current_ma": 250})
    ws.set_sensor("ads1115", {"a2": 1.234})
    ws.set_sensor("pcf8574", {"p5": 0})
    ws.start_sim()
    assert ws.wait_serial(r"begin 1 1 1 1 1 1 1 1", 40, since=0)["found"], ws.serial_read(0)["text"][-500:]
    assert ws.wait_serial("eeprom hi!", 5, since=0)["found"]
    line = ws.wait_serial(r"lux=.*\n", 10)["match"]
    assert re.search(r"lux=52[23]\.\d sht=21\.[45]\d/55\.0 aht=19\.2\d/62\.0", line), line
    assert "rtc=18:30" in line and "ina=4.98V/250.0mA" in line and "ads=1.234" in line and "pcf5=0" in line, line
    st = ws.sim_state()["parts"]
    assert st["mcp4725"]["value"] == 2048 and abs(st["mcp4725"]["volts"] - 1.65) < 0.01
    assert st["pcf8574"]["outputs"] & 1 == 0 and st["at24c32"]["used"] == 3


def test_motion_parts_with_real_libraries(ws):
    """MAX7219 (MD_MAX72XX), TM1637, rotary encoder on the PCNT (ESP32Encoder), AccelStepper on A4988 and
    ULN2003. AccelStepper as a global object also covers float code in C++ global constructors."""
    ws.open_project(str(paths.ROOT / "examples" / "motion"))
    ws.start_sim()
    assert ws.wait_serial("motion ready", 30, since=0)["found"]
    ws.run_for(2.5)
    ws.turn_encoder("knob", 3)
    assert ws.wait_serial(r"knob 3 ", 5, since=0)["found"]
    st = ws.sim_state()["parts"]
    assert st["nema"]["angle"] == 180.0 and st["geared"]["angle"] == 90.0
    assert st["segs"]["on"] and st["segs"]["segments"][3] == 0x4f          # "3"
    assert any(st["matrix"]["devices"][0]["digits"])


def test_espos_sd_keypad_wifi_and_persistent_flash(ws, tmp_path):
    """espOS: SD card (SD library), keyboard (TCA8418), Wi-Fi scan/connect, flash kept between runs."""
    import shutil
    proj = tmp_path / "espos"
    shutil.copytree(paths.ROOT / "examples" / "espos", proj, ignore=shutil.ignore_patterns("build", ".espsim", "sd"))
    ws.open_project(str(proj))
    ws.start_sim()
    assert ws.wait_serial("espOS ready", 60, since=0)["found"]
    assert ws.wait_serial(r"sd: SDHC, 64 MB", 1, since=0)["found"]
    ws.serial_send("write /sd/t.txt hello sd")
    assert ws.wait_serial("wrote", 10)["found"]
    off = ws.sim_state()["serial_offset"]
    ws.type_text("ls /sd", enter=True)                   # on the QWERTY keyboard (TCA8418)
    assert ws.wait_serial(r"t\.txt\s+9", 10, since=off)["found"]
    ws.serial_send("wifi scan")
    assert ws.wait_serial(r" \d+ Neighbour-5G", 40)["found"]
    ws.serial_send("wifi save espsim-home espsim-pass")
    assert ws.wait_serial("credentials saved", 40)["found"]
    ws.stop_sim()
    ws.start_sim(build_first=False)                      # a new run: the flash and the SD image are kept
    assert ws.wait_serial(r"boot #2", 60, since=0)["found"]
    assert ws.wait_serial(r"connected, IP 10\.0\.2\.15", 30, since=0)["found"]
    ws.serial_send("cat /sd/t.txt")
    assert ws.wait_serial("hello sd", 10)["found"]
    assert ws.sim_state()["parts"]["sd"]["writes"] > 0


def test_espos_lua_apps_and_calculator(ws, tmp_path):
    """Apps on the SD card: seeded apps, an app written from the host, the calculator's maths."""
    import shutil
    proj = tmp_path / "espos"
    shutil.copytree(paths.ROOT / "examples" / "espos", proj, ignore=shutil.ignore_patterns("build", ".espsim", "sd"))
    ws.open_project(str(proj))
    assert {"/apps/calc.lua", "/apps/hello.lua"} <= {e["path"] for e in ws.sd_list()}
    ws.sd_write("/apps/sq.lua", "-- sq: squares\nfor i = 1, 4 do print('sq', i, i * i) end\n")
    ws.start_sim()
    assert ws.wait_serial("espOS ready", 60, since=0)["found"]
    off = ws.sim_state()["serial_offset"]
    ws.serial_send("run sq")
    assert ws.wait_serial(r"sq\t4\t16", 20, since=off)["found"]
    ws.serial_send("run calc")
    assert ws.wait_serial("calc ready", 30, since=off)["found"]
    checks = [("2(3+4)-1", "= 13"), ("f(x) = x^3 - 2x - 5", "f(x) defined"), ("f(2)", "= -1"),
              (":solve x^3 - 2x = 5", "x=2.094551481"), (":poly 1 -6 11 -6", "x1=1  x2=2  x3=3"),
              (":poly 1 0 1", "x1=-1i  x2=1i"), (":lin 2 1 -1 8; -3 -1 2 -11; -2 1 2 -3", "x=2  y=3  z=-1"),
              (":int exp(-x^2) from -10 to 10", "1.772453851"), (":diff x^3 at 2", "= 12"),
              # the tools in modules (sd/apps/lib/calc_*.lua) and the optimiser: answers known in closed form
              (":opt min 0.02pi r h + 0.06pi r^2 st pi r^2 h = 330; r > 0", "r=2.5965953  h=15.5795721"),
              (":min x^3 - 3x from 0 to 3", "x=1"), (":sum 1/k^2 for k=1..inf", "1.644934067"),
              (":limit (1-cos(x))/x^2 at 0", "= 0.5"), (":factor 600851475143", "71 * 839 * 1471 * 6857"),
              (":frac 0.375", "3/8"), (":mat A = 2 1; 1 2", "A (2x2)"), (":det A", "= 3"),
              (":eig A", "l1 = 3   v = (1, 1)"), (":data 1 3; 2 5; 3 7; 4 9", "4 pairs"), (":stats", "correlation r=1"),
              ("normcdf(1.96)", "0.9750021"), ("tcdf(2, 10)", "0.9633059826"), ("invchi2(0.95, 3)", "7.81472"),
              (":list A = 5.1 4.9 5.6 5.8 6.0 5.5 5.3", "list A"), (":ttest A 5", "t = 3.127849"),
              (":chi2 20 30; 30 20", "chi2 = 4  df = 1"), (":bayes 0.01 0.95 0.05", "P(A|B) = 0.161017"),
              (":markov 0.9 0.1; 0.5 0.5", "steady state (0.833333, 0.166667)"),
              (":prob binom 10 0.5 <= 3", "0.171875"), ("q", ""),
              (":fft sin(2pi 50 t) + 0.5 sin(2pi 120 t) for t=0..1 n=256", "f 120  amplitude 0.5"), ("q", ""),
              (":list P = 1 2", "list P"), (":list Q = 1 3", "list Q"), (":conv P Q", "1 5 6"), (":quantile normal 100 15 0.975", "x = 129.39"),
              (":lp max 3x + 2y st x + y <= 4; x >= 0; y >= 0; x + 3y <= 6",
               "x=4  y=0  value=12"), ("q", "")]                     # q: out of the LP's drawing
    for line, want in checks:
        ws.serial_send(line)
        assert ws.wait_serial(re.escape(want), 15, since=off)["found"], line
    ws.serial_send(":quit")
    assert ws.wait_serial(r"\[calc ended", 10, since=off)["found"]


def test_espos_clipboard_select_and_sessions(ws, tmp_path):
    """The clipboard (clip / paste, pipes, Lua), FN+ENTER select mode copying the screen's text, FN+TAB typing it,
    app.on_exit when an app is stopped with Ctrl-C, and calc's sessions (saved, resumed, opened, tables pasted)."""
    import shutil
    proj = tmp_path / "espos"
    shutil.copytree(paths.ROOT / "examples" / "espos", proj, ignore=shutil.ignore_patterns("build", ".espsim", "sd"))
    ws.open_project(str(proj))
    ws.set_sim_config(hostfwd=[])
    ws.sd_write("/apps/exittest.lua", 'app.on_exit(function() local f = io.open("/sd/exit_ok.txt", "w") f:write("saved") '
                                      'f:close() print("ON_EXIT RAN") end)\nwhile true do sys.delay(50) end\n')
    ws.start_sim()
    assert ws.wait_serial("espOS ready", 90, since=0)["found"]

    def cmd(line, want, t=10):
        off = ws.sim_state()["serial_offset"]
        ws.serial_send(line)
        assert ws.wait_serial(want, t, since=off)["found"], (line, want, ws.serial_read(off)["text"][-600:])

    assert ws.wait_serial("gps: clock set", 30, since=0)["found"]       # the last of the boot messages
    ws.run_for(2.0)
    ws.serial_send("echo the quick brown fox"); ws.run_for(1.0)
    ws.type_text("{FN}{ENTER}"); ws.run_for(1.0)                  # select mode, starting on the bottom line
    ws.type_text("{UP}"); ws.run_for(0.3)                         # the echoed line
    ws.type_text("l"); ws.run_for(1.5)                            # l: copy that line
    cmd("clip", r"the quick brown fox")
    cmd("clip hello there", "clipboard: 11 characters")
    ws.type_text("echo "); ws.run_for(0.3)
    off = ws.sim_state()["serial_offset"]
    ws.type_text("{FN}{TAB}{FN}"); ws.run_for(2.0)                # FN+TAB types it
    ws.type_text("{ENTER}")
    assert ws.wait_serial(r"\nhello there", 5, since=off)["found"]
    cmd("echo piped | clip", "clipboard: 5 characters")
    cmd("paste", r"\npiped")
    cmd('lua clip.set(2.5) print("KIND", select(2, clip.get()))', r"KIND\tnumber")
    cmd("clip history", r"2 text +piped")
    cmd("run exittest", r"\[running")
    ws.run_for(1.0)
    off = ws.sim_state()["serial_offset"]
    ws.serial_send("\x03")
    assert ws.wait_serial("ON_EXIT RAN", 5, since=off)["found"]
    cmd("cat /sd/exit_ok.txt", r"\nsaved")
    # calc's sessions
    cmd("run calc", "calc ready", 30)
    for line in ("f(x) = x^3 - 2x", "a = 7", ":mat A = 2 1; 1 2"):
        cmd(line, "=")
    cmd(":save experiment", "saved as experiment")
    cmd("a = 99", "= 99")
    cmd(":quit", r"\[calc ended")
    cmd("run calc", "session resumed: experiment", 30)            # the automatic save, as calc was left
    cmd("a + f(2)", "= 103")
    cmd(":det A", "= 3")
    cmd(":open experiment", "opened experiment")
    cmd("a", "a = 7")
    cmd(":copy", "copied = 7")
    cmd(":quit", r"\[calc ended")
    cmd("clip", r"clipboard \(number\)")
    cmd('lua clip.set("1, 2.5\\n2, 4.9\\n3, 7.6", "table")', "")
    cmd("run calc", "session resumed", 30)
    cmd(":data paste", "3 pairs")
    cmd(":mat B = paste", r"B \(3x2\)")
    cmd(":quit", r"\[calc ended")


def test_espos_app_suite_on_the_keyboard(ws, tmp_path):
    """The launcher and apps, used only through the simulated QWERTY keyboard."""
    import shutil
    proj = tmp_path / "espos"
    shutil.copytree(paths.ROOT / "examples" / "espos", proj, ignore=shutil.ignore_patterns("build", ".espsim", "sd"))
    ws.open_project(str(proj))
    ws.start_sim()
    assert ws.wait_serial("espOS ready", 90, since=0)["found"]

    def ty(t, wait=0.4):
        ws.type_text(t)
        ws.run_for(wait)
    off = ws.sim_state()["serial_offset"]
    ty("{ESC}", 1.5)                                       # ESC on an empty line: home
    ty("{ESC}", 0.5)
    assert ws.wait_serial(r"\[home ended", 10, since=off)["found"]
    ty("run notes\n", 1.2); ty("a", 0.5); ty("Buy milk!\n", 0.6); ty("{ESC}", 0.8)
    ty("run edit /sd/apps/hi.lua\n", 1.2)
    ty("for i = 1, 2 do\n  print('hi ' .. i)\n{HOME}end\n", 0.5)
    ty("{ESC}", 0.6); ty("\n", 0.8)                     # menu: Save
    ty("{ESC}", 0.6); ty("r\n", 3.0)                    # menu: Run
    assert ws.wait_serial(r"hi 2", 15, since=off)["found"]
    ws.run_for(1.0); ty("{ESC}", 0.6); ty("q\n", 1.0)
    assert ws.wait_serial(r"\[edit ended", 10, since=off)["found"]
    ty("cat /sd/notes.txt\n", 1.0)
    assert ws.wait_serial(r"\[ \] Buy milk!", 10, since=off)["found"]
    assert "lua:" not in ws.serial_read(since=off)["text"], "an app raised an error"


def test_espos_scroll_wheel_and_power_button(ws, tmp_path):
    """Side controls: the encoder scrolls the launcher list and clicks; the power button
    blanks the screen on a short press and powers off into deep sleep on a long one (ext0 wake)."""
    import shutil
    proj = tmp_path / "espos"
    shutil.copytree(paths.ROOT / "examples" / "espos", proj, ignore=shutil.ignore_patterns("build", ".espsim", "sd"))
    ws.open_project(str(proj))
    ws.start_sim()
    assert ws.wait_serial("espOS ready", 90, since=0)["found"]
    bl = lambda: ws.sim_state()["parts"]["tft"]["backlight"]
    ws.type_text("{ESC}"); ws.run_for(1.5)                  # the launcher
    ws.type_text("{LEFT}"); ws.run_for(0.5)                 # from the first tab to "All": every app in name order
    apps = sorted(f.stem for f in (proj / "sd_seed" / "apps").glob("*.lua") if f.stem != "home")
    for _ in range(apps.index("files")):
        ws.turn_encoder("wheel", 1); ws.run_for(0.15)
    off = ws.sim_state()["serial_offset"]
    ws.press("wheel", 150); ws.run_for(1.5)
    assert ws.wait_serial(r"\[running /sd/apps/files\.lua\]", 5, since=off)["found"]
    ws.type_text("{ESC}"); ws.run_for(1.0); ws.type_text("{ESC}"); ws.run_for(1.0)
    assert bl()
    ws.press("power", 200); ws.run_for(0.6)
    assert not bl()
    ws.type_text("a"); ws.run_for(0.6)                      # any key turns it back on
    assert bl()
    off = ws.sim_state()["serial_offset"]
    ws.press("power", 2200)
    assert ws.wait_serial("powering off", 5, since=off)["found"]
    ws.run_for(2.0)
    assert not ws.sim_state()["parts"]["tft"]["on"]
    assert not ws.wait_serial(r"espOS [\d.]+ booting", 1, since=off)["found"], "woke without the button"
    ws.press("power", 200)
    assert ws.wait_serial(r"woke from power off", 60, since=off)["found"]
    assert ws.wait_serial("espOS ready", 60, since=off)["found"]


def test_espos_battery(ws, tmp_path):
    """A lipo cell, a tp4056 charger and a max17048 gauge: I2C, CHRG/STDBY pins, warnings, power-off when empty."""
    import shutil
    proj = tmp_path / "espos"
    shutil.copytree(paths.ROOT / "examples" / "espos", proj, ignore=shutil.ignore_patterns("build", ".espsim", "sd"))
    ws.open_project(str(proj))
    ws.start_sim()
    assert ws.wait_serial(r"battery: MAX17048, 8\d%", 90, since=0)["found"]
    assert ws.wait_serial("espOS ready", 60, since=0)["found"]
    off = ws.sim_state()["serial_offset"]
    ws.set_sensor("charger", {"usb": 1})                       # the TP4056 between USB and the cell
    assert ws.wait_serial("battery: USB power, charging", 8, since=off)["found"]
    ws.type_text("battery\n"); ws.run_for(1.2)
    assert ws.wait_serial(r"power\s+USB, charging", 5, since=off)["found"]
    ws.set_sensor("charger", {"usb": 0})
    ws.set_sensor("cell", {"soc": 22, "load_ma": 1500, "speed": 600})
    for warn in ("20% left", "10% left", "5% left", "empty, powering off"):
        assert ws.wait_serial("battery: " + warn, 40, since=off)["found"], warn
    ws.run_for(1.5)
    assert not ws.sim_state()["parts"]["tft"]["on"]
    ws.set_sensor("charger", {"usb": 1}); ws.run_for(0.5)
    ws.press("power", 200)
    assert ws.wait_serial("woke from power off", 60, since=off)["found"]


def test_espos_shell_pipes_man_and_nano(ws, tmp_path):
    """Pipes and redirection, the text filters, the manual and the nano editor, on the keyboard."""
    import shutil
    proj = tmp_path / "espos"
    shutil.copytree(paths.ROOT / "examples" / "espos", proj, ignore=shutil.ignore_patterns("build", ".espsim", "sd"))
    ws.open_project(str(proj))
    ws.start_sim()
    assert ws.wait_serial("espOS ready", 90, since=0)["found"]

    def cmd(line, wait=1.2):
        off = ws.sim_state()["serial_offset"]
        ws.type_text(line + "\n")
        ws.run_for(wait)
        return ws.serial_read(since=off)["text"]
    cmd("ls /sd/apps | grep lua | wc > /sd/n.txt")
    assert "lines" in cmd("cat /sd/n.txt")
    cmd("echo b > /sd/u.txt"); cmd("echo a >> /sd/u.txt"); cmd("echo b >> /sd/u.txt")
    out = cmd("cat /sd/u.txt | sort | uniq -c")
    assert "1 a" in out and "2 b" in out
    assert "true\t7" in cmd("lua print(1 > 0, 6 | 3)")           # brackets protect | and >
    assert "redirect" in cmd("man -k redirect", 3.0)
    # wildcards, lists, variables and scripts (over the serial console: the same shell)
    def ser(line, wait=1.5):
        off = ws.sim_state()["serial_offset"]
        ws.serial_send(line)
        ws.run_for(wait)
        return ws.serial_read(since=off)["text"]
    out = ser("ls /sd/apps/h*.lua")
    assert "hello.lua" in out and "home.lua" in out
    out = ser("false && echo NO; echo after").splitlines()[1:]      # skip the echoed command line
    assert out == ["after"], out
    assert "failed 1" in ser("cat nothere && echo NO || echo failed $?")
    assert "x is 7!" in ser("X=7; echo x is $X!")
    ser("write /sd/t.sh 'echo got $# args: $1 $2'")
    assert "got 2 args: a b" in ser("sh /sd/t.sh a b")
    ws.type_text("nano /sd/hi.txt\n"); ws.run_for(2.0)
    ws.type_text("hello nano\n"); ws.run_for(0.5)
    ws.type_text("{ESC}o"); ws.run_for(0.5); ws.type_text("\n"); ws.run_for(1.0)    # ^O, keep the name
    ws.type_text("{ESC}x"); ws.run_for(1.0)
    assert "\nhello nano\n" in cmd("cat /sd/hi.txt")              # nano wrote the file
    assert "lua:" not in ws.serial_read(since=0)["text"]


def test_espos_settings_and_file_server(ws, tmp_path):
    """config / sys.set: brightness (PWM backlight), time zone, screen timeout; serve: browse, upload, download."""
    import shutil, socket, threading, time, urllib.request, uuid
    proj = tmp_path / "espos"
    shutil.copytree(paths.ROOT / "examples" / "espos", proj, ignore=shutil.ignore_patterns("build", ".espsim", "sd"))
    ws.open_project(str(proj))
    with socket.socket() as s:                                  # a free host port for the forward
        s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]
    ws.set_sim_config(hostfwd=[f"{port}:80"])
    ws.start_sim()
    assert ws.wait_serial("espOS ready", 90, since=0)["found"]

    def ser(line, wait=1.5):
        off = ws.sim_state()["serial_offset"]
        ws.serial_send(line)
        ws.run_for(wait)
        return ws.serial_read(since=off)["text"]
    assert "from 10 to 100" in ser("config brightness 5")
    ser("config brightness 40")
    assert abs(ws.sim_state()["parts"]["tft"]["brightness"] - 0.4) < 0.02
    ser("config tz 2")
    out = ser("lua print(os.date('%H') - os.date('!%H'))")
    assert ("2" in out) or ("-22" in out)
    ser("config screen_off 3"); ws.run_for(4.5)
    assert ws.sim_state()["parts"]["tft"]["backlight"] is False
    ws.type_text("a"); ws.run_for(0.8)
    assert ws.sim_state()["parts"]["tft"]["backlight"] is True
    ser("config screen_off 0")
    ser("wifi connect espsim-home espsim-pass", 6)
    assert "file server on" in ser("serve on", 2)

    res = {}
    def call(req):
        def go():
            try:
                with urllib.request.urlopen(req, timeout=20) as r:
                    res["r"] = (r.status, r.read())
            except Exception as e:
                res["r"] = ("ERR", repr(e))
        res.clear(); th = threading.Thread(target=go); th.start()
        t0 = time.time()
        while th.is_alive() and time.time() - t0 < 30:
            ws.run_for(0.3)
        return res.get("r")
    st, body = call(f"http://127.0.0.1:{port}/?p=/sd/apps")
    assert st == 200 and b"calc.lua" in body
    bnd = uuid.uuid4().hex
    data = (f"--{bnd}\r\nContent-Disposition: form-data; name=\"f\"; filename=\"pc.txt\"\r\n\r\nfrom the PC\r\n--{bnd}--\r\n").encode()
    st, _ = call(urllib.request.Request(f"http://127.0.0.1:{port}/up?p=/sd", data=data,
                                        headers={"Content-Type": f"multipart/form-data; boundary={bnd}"}))
    assert st == 200
    assert call(f"http://127.0.0.1:{port}/get?p=/sd/pc.txt") == (200, b"from the PC")
    assert "from the PC" in ser("cat /sd/pc.txt")


def test_espos_screen_saver(ws, tmp_path):
    """saver: after the idle time a dim clock; a key brings the screen back exactly as it was (read back over MISO)."""
    import shutil
    import numpy as np
    proj = tmp_path / "espos"
    shutil.copytree(paths.ROOT / "examples" / "espos", proj, ignore=shutil.ignore_patterns("build", ".espsim", "sd"))
    ws.open_project(str(proj))
    ws.start_sim()
    assert ws.wait_serial("espOS ready", 90, since=0)["found"]

    def ser(line, wait=1.5):
        off = ws.sim_state()["serial_offset"]
        ws.serial_send(line)
        ws.run_for(wait)
        return ws.serial_read(since=off)["text"]
    assert "saver_style: clock, stars or dim" in ser("config saver_style fancy")
    ser("config saver 3")
    ser("echo the screen under the saver")
    before = np.asarray(ws.display_image("tft")).copy()
    off = ws.sim_state()["serial_offset"]
    ws.run_for(5)
    assert "saver: clock" in ws.serial_read(since=off)["text"]
    tft = ws.sim_state()["parts"]["tft"]
    assert tft["backlight"] and tft["brightness"] < 0.1
    during = np.asarray(ws.display_image("tft"))
    assert (during[:10] != before[:10]).any(axis=-1).mean() > 0.9, "the status bar is gone"
    assert 300 < (during.max(axis=-1) > 100).sum() < 8000, "only a small clock is lit"
    off = ws.sim_state()["serial_offset"]
    ws.type_text("x"); ws.run_for(1.5)
    assert "saver: off" in ws.serial_read(since=off)["text"]
    after = np.asarray(ws.display_image("tft"))
    # the status bar's clock may have ticked; everything under it is as it was
    assert (after[20:] != before[20:]).any(axis=-1).sum() == 0, "the screen is put back"
    assert ws.sim_state()["parts"]["tft"]["brightness"] > 0.9
    ser("config saver 0")


def test_espos_screenshots(ws, tmp_path):
    """shot FILE in the shell, FN+ESC inside an app: 24-bit BMPs of what the screen shows."""
    import io, shutil
    import numpy as np
    from PIL import Image
    from espsim import sdimage
    proj = tmp_path / "espos"
    shutil.copytree(paths.ROOT / "examples" / "espos", proj, ignore=shutil.ignore_patterns("build", ".espsim", "sd"))
    ws.open_project(str(proj))
    ws.set_sim_config(hostfwd=[])
    ws.start_sim()
    assert ws.wait_serial("espOS ready", 90, since=0)["found"]

    def ser(line, wait=1.5):
        off = ws.sim_state()["serial_offset"]
        ws.serial_send(line)
        ws.run_for(wait)
        return ws.serial_read(since=off)["text"]
    ser("echo a line to look for")
    shell = np.asarray(ws.display_image("tft"))
    out = ser("shot /sd/one.bmp", 3)
    assert "saved /sd/one.bmp" in out, out
    ser("calc", 2)
    ws.type_text("6*7{ENTER}"); ws.run_for(1)
    calc = np.asarray(ws.display_image("tft"))
    off = ws.sim_state()["serial_offset"]
    ws.type_text("{FN}{ESC}{FN}"); ws.run_for(3)
    assert "screenshot: /sd/shots/shot001.bmp" in ws.serial_read(since=off)["text"]
    ws.run_for(1)
    assert (np.asarray(ws.display_image("tft"))[14:] == calc[14:]).all(), "the note box is gone again"
    ws.stop_sim()
    img = ws.project.sd_image(None)
    for path, want in (("/one.bmp", shell), ("/shots/shot001.bmp", calc)):
        bmp = sdimage.read(img, path)
        assert bmp[:2] == b"BM" and len(bmp) == 54 + 320 * 240 * 3
        got = np.asarray(Image.open(io.BytesIO(bmp)).convert("RGB")).astype(int)
        off = (np.abs(got[20:] - want[20:].astype(int)).max(axis=-1) > 8).mean()
        assert off < (0.03 if path == "/one.bmp" else 0.0001), (path, off)   # the shell may echo the command first


def test_espos_nano_selection_colours_buffers(ws, tmp_path):
    """nano: ESC m selection cut and paste, Lua colours, two files in two buffers."""
    import shutil
    import numpy as np
    from espsim import sdimage
    proj = tmp_path / "espos"
    shutil.copytree(paths.ROOT / "examples" / "espos", proj, ignore=shutil.ignore_patterns("build", ".espsim", "sd"))
    ws.open_project(str(proj))
    ws.set_sim_config(hostfwd=[])
    ws.start_sim()
    assert ws.wait_serial("espOS ready", 90, since=0)["found"]
    ws.serial_send("write /sd/t.lua 'local x = 42 -- the answer'"); ws.run_for(1.5)
    ws.type_text("nano /sd/t.lua /sd/b.txt\n"); ws.run_for(3)
    def near(rgb):
        px = np.asarray(ws.display_image("tft")).reshape(-1, 3).astype(int)
        return int((np.abs(px - rgb).max(axis=1) <= 12).sum())
    assert near((120, 170, 255)) > 20 and near((190, 220, 160)) > 10 and near((110, 160, 90)) > 40, "keyword, number, comment"
    ws.type_text("{ESC}."); ws.run_for(1)                     # to b.txt
    ws.type_text("hello world"); ws.run_for(1)
    ws.type_text("{SHIFT}{LEFT}"); ws.run_for(0.3)             # HOME
    ws.type_text("{ESC}m"); ws.run_for(0.5)
    for _ in range(6):
        ws.type_text("{RIGHT}"); ws.run_for(0.15)
    assert near((40, 60, 120)) > 120, "the selection is highlighted"
    ws.type_text("{ESC}k"); ws.run_for(0.5)                   # cut "hello "
    ws.type_text("{SHIFT}{RIGHT}"); ws.run_for(0.3)            # END
    ws.type_text(" "); ws.type_text("{ESC}u"); ws.run_for(0.5)
    ws.type_text("{ESC}s"); ws.run_for(1)
    ws.type_text("{ESC},"); ws.run_for(1)                     # back to t.lua, then close both
    ws.type_text("{ESC}x"); ws.run_for(1)
    ws.type_text("{ESC}x"); ws.run_for(1.5)
    text = ws.serial_read(since=0)["text"]
    assert "lua:" not in text, text[-2000:]
    ws.stop_sim()
    assert sdimage.read(ws.project.sd_image(None), "/b.txt") == b"world hello \n"


def test_espos_webdav(ws, tmp_path):
    """serve on: /dav is a WebDAV drive (list, upload, download, folders, move, copy, delete), UTF-8 names and text."""
    import shutil, socket, threading, time, urllib.request
    import xml.etree.ElementTree as ET
    proj = tmp_path / "espos"
    shutil.copytree(paths.ROOT / "examples" / "espos", proj, ignore=shutil.ignore_patterns("build", ".espsim", "sd"))
    ws.open_project(str(proj))
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]
    ws.set_sim_config(hostfwd=[f"{port}:80"])
    ws.start_sim()
    assert ws.wait_serial("espOS ready", 90, since=0)["found"]
    ws.serial_send("wifi connect espsim-home espsim-pass"); ws.run_for(6)
    ws.serial_send("serve on"); ws.run_for(2)
    base = f"http://127.0.0.1:{port}/dav"

    def call(method, path, data=None, headers=None):
        res = {}
        def go():
            req = urllib.request.Request(base + path, data=data, method=method, headers=headers or {})
            try:
                with urllib.request.urlopen(req, timeout=20) as r:
                    res["r"] = (r.status, r.read(), dict(r.headers))
            except urllib.error.HTTPError as e:
                res["r"] = (e.code, e.read(), dict(e.headers))
        th = threading.Thread(target=go); th.start()
        t0 = time.time()
        while th.is_alive() and time.time() - t0 < 30:
            ws.run_for(0.2)
        return res["r"]

    def names(body):
        ns = {"D": "DAV:"}
        return [r.find("D:href", ns).text for r in ET.fromstring(body).findall("D:response", ns)]

    st, _, h = call("OPTIONS", "/")
    assert st == 200 and "2" in h.get("DAV", "")
    st, body, _ = call("PROPFIND", "/", headers={"Depth": "1"})
    assert st == 207 and names(body) == ["/dav/", "/dav/sd/", "/dav/flash/"]
    st, body, _ = call("PROPFIND", "/sd/apps/", headers={"Depth": "1"})
    assert st == 207 and "/dav/sd/apps/calc.lua" in names(body) and b"<D:getcontentlength>" in body
    text = "caffè, perché più: €5 — ΩЖ\n".encode()
    assert call("MKCOL", "/sd/pc")[0] == 201
    assert call("MKCOL", "/sd/pc")[0] == 405
    assert call("PUT", "/sd/pc/n%C3%B6te.txt", data=text, headers={"Content-Type": "text/plain"})[0] == 201
    assert call("PUT", "/sd/pc/n%C3%B6te.txt", data=text, headers={"Content-Type": "text/plain"})[0] == 204
    assert call("PUT", "/sd/nowhere/x.txt", data=b"x")[0] == 409
    assert call("GET", "/sd/pc/n%C3%B6te.txt")[:2] == (200, text)
    assert call("COPY", "/sd/pc/n%C3%B6te.txt", headers={"Destination": base + "/flash/copy.txt"})[0] == 201
    assert call("GET", "/flash/copy.txt")[:2] == (200, text)
    assert call("MOVE", "/flash/copy.txt", headers={"Destination": base + "/sd/pc/moved.txt", "Overwrite": "F"})[0] == 201
    assert call("GET", "/flash/copy.txt")[0] == 404
    st, body, h = call("LOCK", "/sd/pc/moved.txt", data=b"<?xml version='1.0'?><D:lockinfo xmlns:D='DAV:'/>")
    assert st == 200 and "Lock-Token" in h
    assert call("UNLOCK", "/sd/pc/moved.txt", headers={"Lock-Token": h["Lock-Token"]})[0] == 204
    # the device shows the UTF-8 text
    off = ws.sim_state()["serial_offset"]
    ws.serial_send("cat /sd/pc/moved.txt"); ws.run_for(1.5)
    assert "caffè, perché più: €5 — ΩЖ" in ws.serial_read(since=off)["text"]
    assert call("DELETE", "/sd/pc")[0] == 204
    assert call("PROPFIND", "/sd/pc", headers={"Depth": "0"})[0] == 404


def test_espos_utf8_typing_and_editing(ws, tmp_path):
    """FN+SPACE then a key picks an accented letter; the shell and nano edit UTF-8 by characters."""
    import shutil
    from espsim import sdimage
    proj = tmp_path / "espos"
    shutil.copytree(paths.ROOT / "examples" / "espos", proj, ignore=shutil.ignore_patterns("build", ".espsim", "sd"))
    ws.open_project(str(proj))
    ws.set_sim_config(hostfwd=[])
    ws.start_sim()
    assert ws.wait_serial("espOS ready", 90, since=0)["found"]

    def variant(key, steps=0):
        ws.type_text("{FN}"); ws.run_for(0.2); ws.type_text(" "); ws.run_for(0.2)   # FN+SPACE
        ws.type_text(key); ws.run_for(0.2)
        for _ in range(steps):
            ws.type_text(" "); ws.run_for(0.15)
        ws.type_text("{ENTER}"); ws.run_for(0.3)
    off = ws.sim_state()["serial_offset"]
    ws.type_text("echo perch"); variant("e", 1)               # è, then SPACE: é
    ws.type_text(" caff"); variant("e")                       # è
    ws.type_text("x{BKSP}"); ws.run_for(0.3)                  # BKSP removes x, not half of the è
    ws.type_text("{SHIFT}{LEFT}"); ws.run_for(0.2)            # HOME, then step over "echo perché" (11 characters)
    for _ in range(11):
        ws.type_text("{RIGHT}"); ws.run_for(0.1)
    ws.type_text("!\n"); ws.run_for(1.5)
    assert "perché! caffè" in ws.serial_read(since=off)["text"]
    ws.type_text("nano /sd/u.txt\n"); ws.run_for(2.5)
    ws.type_text("citt"); variant("a")                        # à
    ws.type_text("{LEFT}{LEFT}"); ws.run_for(0.3)             # before the second t
    ws.type_text("{BKSP}"); ws.run_for(0.3)                   # cit|tà -> ci|tà
    ws.type_text("{SHIFT}{RIGHT}"); ws.run_for(0.2)           # END
    ws.type_text("{BKSP}"); ws.run_for(0.2); variant("u")     # ù in place of à
    ws.type_text("{ESC}s"); ws.run_for(1); ws.type_text("{ESC}x"); ws.run_for(1.5)
    assert "lua:" not in ws.serial_read(since=0)["text"]
    ws.serial_send("write /sd/e.txt àèì abc"); ws.run_for(0.5)   # edit: the cursor counts characters
    ws.serial_send("edit /sd/e.txt"); ws.run_for(2.0)
    ws.type_text("{SHIFT}{RIGHT}"); ws.run_for(0.5)            # END: after 7 characters (10 bytes)
    import numpy as np
    img = np.asarray(ws.display_image("tft").convert("RGB")).astype(int)
    band = img[24:28]                                          # line 1's cursor bar (yellow)
    xs = np.where((band[:, :, 0] > 200) & (band[:, :, 1] > 200) & (band[:, :, 2] < 80))[1]
    assert len(xs) and xs.min() == (4 + 7) * 6, xs[:8]
    ws.type_text("{ESC}"); ws.run_for(0.5)
    ws.stop_sim()
    assert sdimage.read(ws.project.sd_image(None), "/u.txt") == "citù\n".encode()


def test_espos_lora_companion(ws, tmp_path):
    """The Meshtastic companion on UART1: plugged in (DETECT), config handshake, node list, messages both ways
    with acknowledgements, the mesh.* Lua API."""
    import shutil
    proj = tmp_path / "espos"
    shutil.copytree(paths.ROOT / "examples" / "espos", proj, ignore=shutil.ignore_patterns("build", ".espsim", "sd"))
    ws.open_project(str(proj))
    ws.start_sim()
    assert ws.wait_serial("espOS ready", 90, since=0)["found"]
    assert ws.wait_serial(r"mesh: companion ready, 4 nodes", 20, since=0)["found"]
    assert ws.sim_state()["parts"]["lora"]["connected"]
    off = ws.sim_state()["serial_offset"]
    ws.serial_send("mesh nodes")
    assert ws.wait_serial(r"HTR1\s+Hilltop relay", 5, since=off)["found"]
    ws.serial_send("mesh dm BASE ciao è")
    assert ws.wait_serial("sent to Base camp", 5, since=off)["found"]
    assert ws.wait_serial("mesh: Base camp: Got it: ciao è", 15, since=off)["found"]
    ws.serial_send("mesh log 3")
    assert ws.wait_serial(r"me > Base camp: ciao è \+", 5, since=off)["found"], "delivered (ACK)"
    ws.radio_say("lora", "storm coming", "WX01")
    assert ws.wait_serial("mesh: Weather station: storm coming", 10, since=off)["found"]
    ws.serial_send('lua print("lua", mesh.status().ready, mesh.status().nodes, mesh.unread(), #mesh.nodes(), mesh.nodes()[1].short)')
    assert ws.wait_serial(r"lua\ttrue\t4\t[1-9]\d*\t4\tWX01", 5, since=off)["found"], ws.serial_read(off)["text"][-600:]
    st = ws.sim_state()["parts"]["lora"]
    assert st["sent"] == 1 and st["last_text"] == "ciao è"
    ws.serial_send("mesh")                                   # the app: chat (marks them read), then the node list
    ws.run_for(1.5)
    ws.type_text("n"); ws.run_for(1.0)
    ws.type_text("/"); ws.run_for(0.4); ws.type_text("base\n"); ws.run_for(0.8)     # search the nodes
    ws.type_text("s"); ws.run_for(0.6)                                             # another sort
    ws.type_text("{ESC}"); ws.run_for(0.5); ws.type_text("{ESC}"); ws.run_for(0.5); ws.type_text("{ESC}"); ws.run_for(1.0)
    off = ws.sim_state()["serial_offset"]
    ws.serial_send('lua print("unread", mesh.unread())')
    assert ws.wait_serial(r"unread\t0", 5, since=off)["found"], "the app showed the messages"
    assert not ws.wait_serial("unknown command", 0.5, since=0)["found"]


def test_espos_gps(ws, tmp_path):
    """The GPS module on UART2: found at boot, the clock from the satellites, position, GPX tracks, waypoints,
    gps.* in Lua and the app."""
    import shutil
    proj = tmp_path / "espos"
    shutil.copytree(paths.ROOT / "examples" / "espos", proj, ignore=shutil.ignore_patterns("build", ".espsim", "sd"))
    ws.open_project(str(proj))
    ws.set_sensor("gps", {"lat": 46.0, "lon": 8.95})
    ws.start_sim()
    assert ws.wait_serial("gps: module found", 90, since=0)["found"]
    assert ws.wait_serial("gps: clock set from the satellites", 10, since=0)["found"]
    assert ws.wait_serial("espOS ready", 60, since=0)["found"]
    off = ws.sim_state()["serial_offset"]
    ws.serial_send("gps info")
    assert ws.wait_serial(r"position\s+46\.00000 N\s+8\.95000 E", 5, since=off)["found"]
    ws.serial_send("gps mark home")
    assert ws.wait_serial("waypoint home at 46.00000, 8.95000", 5, since=off)["found"]
    ws.serial_send("gps track start walk")
    assert ws.wait_serial("recording /sd/tracks/walk.gpx", 5, since=off)["found"]
    ws.set_sensor("gps", {"lat": 46.001, "speed": 5})
    ws.run_for(12)
    ws.serial_send("gps track stop")
    assert ws.wait_serial(r"saved /sd/tracks/walk.gpx, [2-9] points", 5, since=off)["found"]
    ws.serial_send("gps goto home")
    assert ws.wait_serial(r"home: 11[01] m at 180 deg", 5, since=off)["found"]
    ws.serial_send("gps tz")
    assert ws.wait_serial(r"tz \+1 from the longitude", 5, since=off)["found"]
    ws.serial_send('lua print("lua", gps.status().fix, gps.status().sats, #gps.satellites())')
    assert ws.wait_serial(r"lua\ttrue\t9\t9", 5, since=off)["found"]
    ws.set_sensor("gps", {"fix": 0})
    ws.run_for(4)
    ws.serial_send("gps info")
    assert ws.wait_serial("no fix yet", 5, since=off)["found"]
    ws.serial_send("gps"); ws.run_for(1.5)                     # the app, then quit
    ws.type_text("{ESC}"); ws.run_for(0.8)
    assert not ws.wait_serial("unknown command|error", 0.5, since=off)["found"]
    ws.stop_sim()
    gpx = ws.sd_read("/tracks/walk.gpx")
    assert gpx.startswith("<?xml") and gpx.count("<trkpt") >= 2 and gpx.rstrip().endswith("</gpx>")
    assert 'lat="46.0010000" lon="8.9500000"' in gpx


def test_espos_games(ws, tmp_path):
    """The games start, take keys, draw and quit without a Lua error: snake, mines, 2048, breakout, boxes, sudoku."""
    import shutil
    import numpy as np
    proj = tmp_path / "espos"
    shutil.copytree(paths.ROOT / "examples" / "espos", proj, ignore=shutil.ignore_patterns("build", ".espsim", "sd"))
    ws.open_project(str(proj))
    ws.start_sim()
    assert ws.wait_serial("espOS ready", 90, since=0)["found"]
    plays = {"snake": ["{RIGHT}", "{DOWN}"], "mines": [" ", "{RIGHT}", "f"], "2048": ["{LEFT}", "{UP}", "u"],
             "breakout": [" ", "{LEFT}"], "boxes": ["{RIGHT}", "u"], "sudoku easy": ["{RIGHT}", "5", "h"],
             "solitaire": ["d", "d", "{UP}", "{RIGHT}", " ", "{DOWN}", " ", "f", "u"],
             "rocks": ["{LEFT}", "{UP}", " ", " ", "{RIGHT}"],
             "chess": [" ", "{UP}", "{UP}", " "],
             "jumper": ["{RIGHT}", "{RIGHT}", " ", "{RIGHT}"]}
    for app, keys in plays.items():
        off = ws.sim_state()["serial_offset"]
        ws.serial_send("run " + app)
        ws.run_for(6.0 if app.startswith("sudoku") else 1.5)      # sudoku makes its puzzle first
        for k in keys:
            ws.type_text(k); ws.run_for(0.3)
        if app == "chess":
            assert ws.wait_serial(r"chess: \S+", 10, since=off)["found"], "the engine answers"
        lit = int((np.asarray(ws.display_image("tft").convert("L")) > 60).sum())
        assert lit > (500 if app == "rocks" else 1200), f"{app} draws"      # rocks is outlines
        ws.type_text("{ESC}"); ws.run_for(1.0)
        text = ws.serial_read(off)["text"]
        assert "lua:" not in text and "stack traceback" not in text, f"{app}: {text[-400:]}"


def test_espos_pictures(ws, tmp_path):
    """gfx.image draws BMP, JPEG (ROM TJpgDec) and PNG (ROM inflate) fitted to the screen; the pics app runs."""
    import shutil
    import numpy as np
    proj = tmp_path / "espos"
    shutil.copytree(paths.ROOT / "examples" / "espos", proj, ignore=shutil.ignore_patterns("build", ".espsim", "sd"))
    ws.open_project(str(proj))
    from PIL import Image
    import io
    from espsim import sdimage
    g = Image.open(proj / "sd_seed" / "pictures" / "shapes.gif")
    buf = io.BytesIO(); g.save(buf, "GIF", interlace=False)
    sdimage.write(ws.project.sd_image(None), "/pictures/plain.gif", buf.getvalue())
    ws.start_sim()
    assert ws.wait_serial("espOS ready", 90, since=0)["found"]
    off = ws.sim_state()["serial_offset"]
    for name, size in (("mandelbrot.jpg", "320\t240"), ("wheel.png", "240\t240"), ("stripes.png", "320\t200"), ("gradient.bmp", "320\t240")):
        ws.serial_send(f'lua print("img", gfx.image("/sd/pictures/{name}"))')
        assert ws.wait_serial("img\t" + size, 10, since=off)["found"], name
        ws.run_for(0.3)
    img = np.asarray(ws.display_image("tft").convert("RGB")).astype(int)
    tl, br = img[2, 2], img[237, 317]                        # the gradient: (0, 0, 128) .. (255, 255, 128)
    assert tl[0] < 20 and tl[1] < 20 and 100 < tl[2] < 150, tl
    assert br[0] > 230 and br[1] > 230 and 100 < br[2] < 150, br
    for name in ("shapes.gif", "plain.gif"):                 # GIF: interlaced (Pillow's) and not
        ws.serial_send(f'lua print("gif", gfx.image("/sd/pictures/{name}"))')
        assert ws.wait_serial("gif\t320\t240", 10, since=off)["found"], name
        ws.run_for(0.5)
        img = np.asarray(ws.display_image("tft").convert("RGB")).astype(int)
        red, green = img[237, 131], img[237, 184]
        assert red[0] > 200 and red[1] < 80 and green[1] > 150 and green[0] < 80, (name, red, green)
        off = ws.sim_state()["serial_offset"]
    ws.serial_send('lua print("anim", gfx.gif("/sd/pictures/bounce.gif"), gfx.giframe(), gfx.giframe(), gfx.giframe())')
    assert ws.wait_serial("anim\ttrue\t80\t80\t80", 10, since=off)["found"]
    ws.serial_send('lua print("bad", gfx.image("/sd/notes.txt"))')
    assert ws.wait_serial(r"bad\tnil\t(can't open|not a BMP)", 5, since=off)["found"]
    ws.serial_send("pics"); ws.run_for(2.5)
    ws.type_text("\n"); ws.run_for(2.5); ws.type_text("n"); ws.run_for(3.0)
    ws.type_text("{ESC}"); ws.run_for(1.0); ws.type_text("{ESC}"); ws.run_for(1.0)
    text = ws.serial_read(off)["text"]
    assert "lua:" not in text and "stack traceback" not in text, text[-400:]


def test_espos_organiser_apps(ws, tmp_path):
    """calendar, units and contacts keep their data in plain files on the card."""
    import shutil
    proj = tmp_path / "espos"
    shutil.copytree(paths.ROOT / "examples" / "espos", proj, ignore=shutil.ignore_patterns("build", ".espsim", "sd"))
    ws.open_project(str(proj))
    ws.start_sim()
    assert ws.wait_serial("espOS ready", 90, since=0)["found"]
    assert ws.wait_serial("clock set", 20, since=0)["found"]
    off = ws.sim_state()["serial_offset"]

    def ty(t, s=0.4):
        ws.type_text(t); ws.run_for(s)
    ws.serial_send("calendar"); ws.run_for(2)
    ty("{RIGHT}"); ty("a"); ty("09:30 dentist\n", 1.0); ty("{ESC}", 1)
    ws.serial_send("units"); ws.run_for(2)
    ty("{DOWN}"); ty("{DOWN}"); ty("\n", 0.8); ty("2.5\n", 1.0)        # 2.5 km
    ws.serial_send('lua print("u", 1)'); ty("{ESC}", 1)
    ws.serial_send("contacts"); ws.run_for(2)
    ty("a"); ty("Anna Rossi\n"); ty("+39 333 1234567\n"); ty("\n"); ty("BASE\n"); ty("climbing, Sundays\n", 1); ty("{ESC}", 1)
    text = ws.serial_read(off)["text"]
    assert "lua:" not in text and "stack traceback" not in text, text[-400:]
    ws.stop_sim()
    cal = ws.sd_read("/calendar.txt")
    assert re.match(r"\d{4}-\d\d-\d\d 09:30 dentist\n$", cal), cal
    assert ws.sd_read("/contacts.csv") == 'name,phone,email,mesh,note\nAnna Rossi,+39 333 1234567,,BASE,"climbing, Sundays"\n'


def test_espos_text_tools(ws, tmp_path):
    """diff, find and grep -r in the shell."""
    import shutil
    proj = tmp_path / "espos"
    shutil.copytree(paths.ROOT / "examples" / "espos", proj, ignore=shutil.ignore_patterns("build", ".espsim", "sd"))
    ws.open_project(str(proj))
    ws.start_sim()
    assert ws.wait_serial("espOS ready", 90, since=0)["found"]
    off = ws.sim_state()["serial_offset"]
    for line in ("write /sd/a.txt one", "append /sd/a.txt two", "append /sd/a.txt three",
                 "write /sd/b.txt one", "append /sd/b.txt 2", "append /sd/b.txt three", "append /sd/b.txt four"):
        ws.serial_send(line); ws.run_for(0.3)
    ws.serial_send("diff /sd/a.txt /sd/b.txt")
    r = ws.wait_serial(r"1 line removed, 2 added", 5, since=off)
    assert r["found"]
    out = ws.serial_read(off)["text"]
    assert "- two" in out and "+ 2" in out and "+ four" in out, out[-300:]
    ws.serial_send("find /sd *.png")
    assert ws.wait_serial(r"/sd/pictures/wheel\.png", 5, since=off)["found"]
    ws.serial_send("grep -rn best( /sd/apps")
    assert ws.wait_serial(r"/sd/apps/mines\.lua:\d+:", 10, since=off)["found"] or ws.wait_serial(r"/sd/apps/lib/game\.lua:\d+:", 1, since=off)["found"]
    ws.serial_send("grep -rc  ESC /sd/man/apps")
    assert ws.wait_serial(r"/sd/man/apps/snake\.txt: \d+", 30, since=off)["found"], ws.serial_read(off)["text"][-1500:]   # (50+ pages)


def test_espos_ble_scan_and_wifi_nearby(ws, tmp_path):
    """BLE scanning against the engine's virtual controller and nearby devices: names, signal, the Find My and Tile
    trackers; nearby Wi-Fi networks in a scan; the mesh link keeps its node list through a blocking scan."""
    import shutil
    proj = tmp_path / "espos"
    shutil.copytree(paths.ROOT / "examples" / "espos", proj, ignore=shutil.ignore_patterns("build", ".espsim", "sd"))
    ws.open_project(str(proj))
    ws.set_sim_config(hostfwd=[])
    ws.start_sim()
    assert ws.wait_serial("espOS ready", 90, since=0)["found"]
    off = ws.sim_state()["serial_offset"]
    ws.serial_send("ble scan 3")
    assert ws.wait_serial(r"6 devices, 2 possible trackers", 15, since=off)["found"]
    assert ws.wait_serial(r"1 serial module with a factory name", 3, since=off)["found"]
    out = ws.serial_read(off)["text"]
    assert "Thermo-Kitchen" in out and "Find My" in out and "Tile tracker" in out, out[-600:]
    assert ws.wait_serial(r"mesh: companion ready, 4 nodes", 20, since=0)["found"], "the node list survives the scan"
    ws.serial_send("ble trackers 2")
    assert ws.wait_serial(r"Tile tracker", 10, since=off)["found"]
    ws.serial_send('lua print("lua", #ble.scan(2), ble.scan(2)[1].rssi)')
    assert ws.wait_serial(r"lua\t6\t-\d+", 15, since=off)["found"]
    ws.serial_send("wifi scan")
    assert ws.wait_serial(r"Library-Free\s+-77 dBm ch  1 open", 15, since=off)["found"]
    ws.serial_send("ble"); ws.run_for(7)
    ws.type_text("t"); ws.run_for(0.8); ws.type_text("\n"); ws.run_for(0.8)
    ws.type_text("{ESC}"); ws.run_for(0.5); ws.type_text("{ESC}"); ws.run_for(1.0)
    text = ws.serial_read(off)["text"]
    assert "lua:" not in text and "stack traceback" not in text, text[-400:]


def test_espos_network_tools(ws, tmp_path):
    """net info, ping, hosts, ports and http headers. The port and HTTP checks use a throwaway server this test starts
    on a free port of the host (10.0.2.2 through the NAT); public addresses are refused without any traffic."""
    import shutil, threading
    from http.server import HTTPServer, BaseHTTPRequestHandler
    from espsim.sim import free_port

    class H(BaseHTTPRequestHandler):
        def do_HEAD(self):
            self.send_response(200); self.send_header("Server", "espsim-test"); self.send_header("Content-Type", "text/plain"); self.end_headers()
        def log_message(self, *a):
            pass
    srv = HTTPServer(("127.0.0.1", 0), H)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    closed = free_port()
    proj = tmp_path / "espos"
    shutil.copytree(paths.ROOT / "examples" / "espos", proj, ignore=shutil.ignore_patterns("build", ".espsim", "sd"))
    ws.open_project(str(proj))
    ws.set_sim_config(hostfwd=[])
    try:
        ws.start_sim()
        assert ws.wait_serial("espOS ready", 90, since=0)["found"]
        off = ws.sim_state()["serial_offset"]
        ws.serial_send("wifi connect espsim-home espsim-pass")
        assert ws.wait_serial("connected, IP 10.0.2.15", 20, since=off)["found"]
        ws.serial_send("net info")
        assert ws.wait_serial(r"gateway\s+10\.0\.2\.2", 5, since=off)["found"]
        ws.serial_send("net ping 10.0.2.2 2")
        assert ws.wait_serial("10.0.2.2: 2 of 2 answered", 10, since=off)["found"]
        ws.serial_send(f"net ports 10.0.2.2 {port} {closed}")
        assert ws.wait_serial(r"\n1 open\n", 10, since=off)["found"]
        out = ws.serial_read(off)["text"]
        assert f"{port} open" in out and f"{closed} open" not in out, out[-400:]
        ws.serial_send(f"net http 10.0.2.2:{port}/")
        assert ws.wait_serial(r"HTTP 200", 10, since=off)["found"]
        assert ws.wait_serial(r"Server\s+espsim-test", 3, since=off)["found"]
        ws.serial_send("net ports 8.8.8.8")
        assert ws.wait_serial("only checks devices on private networks", 5, since=off)["found"]
        ws.serial_send("net channels")
        assert ws.wait_serial(r"quietest of 1, 6 and 11: \d+", 15, since=off)["found"]
        ws.serial_send('lua print("lua", net.port("10.0.2.2", ' + str(port) + '), net.ping("10.0.2.2", 1))')
        assert ws.wait_serial(r"lua\ttrue\t1", 10, since=off)["found"]
        ws.serial_send("net"); ws.run_for(1.5)
        ws.type_text("\n"); ws.run_for(6)                  # Wi-Fi channels
        ws.display_image("tft").save(tmp_path / "channels.png")
        ws.type_text("{ESC}"); ws.run_for(0.8); ws.type_text("{ESC}"); ws.run_for(1.0)
        text = ws.serial_read(off)["text"]
        assert "lua:" not in text and "stack traceback" not in text, text[-400:]
    finally:
        srv.shutdown()


def test_espos_sound(ws, tmp_path):
    """The speaker: beep makes a tone of the asked frequency; play streams a WAV from the card at its own rate;
    the music app plays and quits."""
    import shutil, wave
    import numpy as np
    proj = tmp_path / "espos"
    shutil.copytree(paths.ROOT / "examples" / "espos", proj, ignore=shutil.ignore_patterns("build", ".espsim", "sd"))
    ws.open_project(str(proj))
    ws.set_sim_config(hostfwd=[])
    ws.start_sim()
    assert ws.wait_serial("espOS ready", 90, since=0)["found"]
    off = ws.sim_state()["serial_offset"]
    ws.serial_send("beep 660 600"); ws.run_for(1.5)
    r = ws.save_audio(str(tmp_path / "beep.wav"))
    with wave.open(r["path"]) as w:
        rate = w.getframerate()
        x = np.frombuffer(w.readframes(w.getnframes()), dtype="<i2").astype(float)
    assert rate == 16000
    x = x[np.abs(x) > 0]
    f = np.argmax(np.abs(np.fft.rfft(x * np.hanning(len(x))))) * rate / len(x)
    assert abs(f - 660) < 8 and len(x) > 0.5 * rate, (f, len(x))
    ws.serial_send("play /sd/music/morning-walk.wav")
    assert ws.wait_serial(r"11025 Hz, 8 bit, mono, \d+\.\d s", 5, since=off)["found"]
    ws.run_for(3.0)
    a = ws.sim_state()["audio"]
    assert a["rate"] == 11025 and a["peak"] > 3000, a
    ws.type_text("{ESC}"); ws.run_for(1.0)
    ws.serial_send("music"); ws.run_for(1.5)
    ws.type_text("\n"); ws.run_for(2.0); ws.type_text(" "); ws.run_for(0.5)
    ws.type_text("{ESC}"); ws.run_for(0.8); ws.type_text("{ESC}"); ws.run_for(1.0)
    text = ws.serial_read(off)["text"]
    assert "lua:" not in text and "stack traceback" not in text, text[-400:]


def test_espos_update_over_wifi_and_from_sd(ws, tmp_path):
    """Two app slots: `update URL` downloads a firmware into the other slot and boots it, `update back` returns,
    `update FILE` writes one from the SD card; `ver` tells which slot runs. A throwaway local server serves the
    build (10.0.2.2 through the NAT)."""
    import shutil, threading
    from functools import partial
    from http.server import HTTPServer, SimpleHTTPRequestHandler
    from espsim import sdimage
    proj = tmp_path / "espos"
    shutil.copytree(paths.ROOT / "examples" / "espos", proj, ignore=shutil.ignore_patterns("build", ".espsim", "sd"))
    ws.open_project(str(proj))
    ws.set_sim_config(hostfwd=[])
    assert ws.build()["ok"]
    www = tmp_path / "www"; www.mkdir()
    shutil.copy(ws.last_build.firmware.app, www / "espos.bin")

    class Quiet(SimpleHTTPRequestHandler):
        def log_message(self, *a):
            pass
    srv = HTTPServer(("127.0.0.1", 0), partial(Quiet, directory=str(www)))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        img = ws.project.sd_image(None)
        sdimage.write(img, "/espos.bin", (www / "espos.bin").read_bytes())
        ws.start_sim(build_first=False)
        assert ws.wait_serial("espOS ready", 90, since=0)["found"]
        off = ws.sim_state()["serial_offset"]
        ws.serial_send("ver")
        assert ws.wait_serial(r"running from app0", 5, since=off)["found"]
        ws.serial_send("wifi connect espsim-home espsim-pass")
        assert ws.wait_serial("connected, IP", 20, since=off)["found"]
        ws.serial_send(f"update http://10.0.2.2:{srv.server_address[1]}/espos.bin")
        assert ws.wait_serial("update written and checked, restarting", 120, since=off)["found"]
        assert ws.wait_serial("espOS ready", 90, since=off)["found"]
        off = ws.sim_state()["serial_offset"]
        ws.serial_send("ver")
        assert ws.wait_serial(r"running from app1", 5, since=off)["found"]
        ws.serial_send("update back")
        assert ws.wait_serial("going back to app0", 10, since=off)["found"]
        assert ws.wait_serial("espOS ready", 90, since=off)["found"]
        off = ws.sim_state()["serial_offset"]
        ws.serial_send("update /sd/espos.bin")
        assert ws.wait_serial("update written and checked, restarting", 120, since=off)["found"]
        assert ws.wait_serial("espOS ready", 90, since=off)["found"]
        off = ws.sim_state()["serial_offset"]
        ws.serial_send("ver")
        assert ws.wait_serial(r"running from app1", 5, since=off)["found"]
        ws.serial_send("update /sd/notes-that-do-not-exist.bin")
        assert ws.wait_serial("update: can't open", 5, since=off)["found"]
    finally:
        srv.shutdown()


def test_espos_app_store(ws, tmp_path):
    """The store app reads an app index from a web server (a throwaway local one), installs an app with its version,
    and the app runs."""
    import shutil, threading
    from functools import partial
    from http.server import HTTPServer, SimpleHTTPRequestHandler
    www = tmp_path / "www"; www.mkdir()
    (www / "index.txt").write_text("# test apps\ngreet 1.2 greet.lua says hello from the store\nother 0.1 other.lua another one\n")
    (www / "greet.lua").write_text('-- greet: says hello from the store\nprint("hello from the store")\n')
    (www / "other.lua").write_text('-- other: another one\nprint("other")\n')

    class Quiet(SimpleHTTPRequestHandler):
        def log_message(self, *a):
            pass
    srv = HTTPServer(("127.0.0.1", 0), partial(Quiet, directory=str(www)))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    proj = tmp_path / "espos"
    shutil.copytree(paths.ROOT / "examples" / "espos", proj, ignore=shutil.ignore_patterns("build", ".espsim", "sd"))
    ws.open_project(str(proj))
    ws.set_sim_config(hostfwd=[])
    try:
        ws.start_sim()
        assert ws.wait_serial("espOS ready", 90, since=0)["found"]
        off = ws.sim_state()["serial_offset"]
        ws.serial_send("wifi connect espsim-home espsim-pass")
        assert ws.wait_serial("connected, IP", 20, since=off)["found"]
        ws.serial_send(f"config app_index http://10.0.2.2:{srv.server_address[1]}/index.txt"); ws.run_for(0.5)
        ws.serial_send("store"); ws.run_for(4.0)
        ws.type_text("\n"); ws.run_for(3.0)                   # install the first: greet
        ws.type_text("\n"); ws.run_for(0.5); ws.type_text("{ESC}"); ws.run_for(1.0)
        ws.serial_send("greet")
        assert ws.wait_serial("hello from the store", 10, since=off)["found"]
        text = ws.serial_read(off)["text"]
        assert "lua:" not in text and "stack traceback" not in text, text[-400:]
        ws.stop_sim()
        app = ws.sd_read("/apps/greet.lua")
        assert app.startswith("-- greet: says hello") and "-- version: 1.2" in app
    finally:
        srv.shutdown()


def test_espos_hexcalc(ws, tmp_path):
    """hexcalc: hex/binary input, bit operations, ans, 8-bit and 64-bit views."""
    import shutil
    proj = tmp_path / "espos"
    shutil.copytree(paths.ROOT / "examples" / "espos", proj, ignore=shutil.ignore_patterns("build", ".espsim", "sd"))
    ws.open_project(str(proj))
    ws.set_sim_config(hostfwd=[])
    ws.start_sim()
    assert ws.wait_serial("espOS ready", 90, since=0)["found"]
    off = ws.sim_state()["serial_offset"]

    def ty(t, s=0.4):
        ws.type_text(t); ws.run_for(s)
    ws.serial_send("hexcalc"); ws.run_for(1.5)
    ty("\n"); ty("0xF0 | 0b1010\n", 1.0)
    ty("\n"); ty("ans << 4\n", 1.0)
    ty("b"); ty("b", 1.0)                                    # 64-bit
    ty("\n"); ty("-1\n", 1.0)
    ws.display_image("tft").save(tmp_path / "hexcalc.png")
    ty("{ESC}", 1.0)
    text = ws.serial_read(off)["text"]
    assert "lua:" not in text and "stack traceback" not in text, text[-400:]
    ws.serial_send('lua print("hx", 0xF0 | 0xA, (0xFA << 4))')
    assert ws.wait_serial(r"hx\t250\t4000", 5, since=off)["found"]


def test_espos_sheet(ws, tmp_path):
    """sheet: numbers, a SUM formula and a reference, saved (the menu) as CSV with the formulas as typed."""
    import shutil
    proj = tmp_path / "espos"
    shutil.copytree(paths.ROOT / "examples" / "espos", proj, ignore=shutil.ignore_patterns("build", ".espsim", "sd"))
    ws.open_project(str(proj))
    ws.set_sim_config(hostfwd=[])
    ws.start_sim()
    assert ws.wait_serial("espOS ready", 90, since=0)["found"]
    off = ws.sim_state()["serial_offset"]

    def ty(t, s=0.4):
        ws.type_text(t); ws.run_for(s)
    ws.serial_send("sheet"); ws.run_for(1.5)
    for v in ("12", "30", "0.5"):
        ty("\n"); ty(v + "\n", 0.6)
    ty("\n"); ty("=SUM(A1:A3)\n", 0.6)
    ty("{RIGHT}"); ty("{UP}"); ty("\n"); ty("=A4*2\n", 0.8)
    ws.display_image("tft").save(tmp_path / "sheet.png")
    ty("{ESC}"); ty("\n"); ty("/sd/t.csv\n", 1.0)                 # the menu: Save (asks the name)
    ty("{ESC}")
    for _ in range(19):                                             # the menu's last item: Quit
        ty("{DOWN}", 0.05)
    ty("\n", 1.5)
    text = ws.serial_read(off)["text"]
    assert "lua:" not in text and "stack traceback" not in text, text[-400:]
    ws.stop_sim()
    assert ws.sd_read("/t.csv") == "12,\n30,\n0.5,\n=SUM(A1:A3),=A4*2\n"


def test_espos_physics(ws, tmp_path):
    """physics: a formula solved for whichever quantity is missing, with units in (km/h) and out; both roots of a
    quadratic; the answers kept for next time."""
    import shutil
    proj = tmp_path / "espos"
    shutil.copytree(paths.ROOT / "examples" / "espos", proj, ignore=shutil.ignore_patterns("build", ".espsim", "sd"))
    ws.open_project(str(proj))
    ws.set_sim_config(hostfwd=[])
    ws.start_sim()
    assert ws.wait_serial("espOS ready", 90, since=0)["found"]

    def ty(t, s=0.3):
        ws.type_text(t); ws.run_for(s)

    ws.serial_send("physics"); ws.run_for(2.0)
    ty("{DOWN}"); ty("\n"); ty("\n")                           # (Real problems first) Kinematics, speed after a time
    ty("100 km/h\n"); ty("0\n"); ty("3\n")                     # v, u, a; t left unknown
    ty("s", 1.0)
    ws.display_image("tft").save(tmp_path / "physics.png")
    ty("{ESC}"); ty("{DOWN}"); ty("\n")                          # distance in a time
    ty("10\n"); ty("15\n"); ty("{DOWN}"); ty("-9.81\n"); ty("{UP}"); ty("s", 1.5)
    ws.serial_send("q"); ty("{ESC}"); ty("{ESC}"); ty("{ESC}", 1.5)
    off = ws.sim_state()["serial_offset"]
    ws.serial_send("cat /sd/state/physics/autosave.state"); ws.run_for(1.5)
    saved = ws.serial_read(off)["text"]
    assert "9.259259" in saved, saved[-600:]                      # t = 27.78 m/s / 3 m/s^2
    assert "0.98200" in saved, saved[-600:]                       # the first root of 10 = 15 t - 4.905 t^2
    # a real problem: the depth of a well from 3 s to the splash (the sound's way up counted), copied to the clipboard
    ws.serial_send("physics"); ws.run_for(2.0)
    ty("\n", 0.6); ty("\n", 0.6)                                # Real problems, Ballistics and falling
    ty("{DOWN}{DOWN}{DOWN}", 0.4); ty("\n", 0.8)                 # the well
    ty("s", 1.5); ty("c", 1.0); ty("{ESC}")                       # solve, copy, close the "copied" note
    ty("{ESC}"); ty("{ESC}"); ty("{ESC}"); ty("{ESC}"); ty("{ESC}", 1.5)   # results, form, list, menu, physics
    off = ws.sim_state()["serial_offset"]
    ws.serial_send("clip"); ws.run_for(1.0)
    assert ws.wait_serial(r"depth: 40\.68", 5, since=off)["found"], ws.serial_read(off)["text"][-400:]


def test_espos_circuit(ws, tmp_path):
    """circuit: the examples simulated (circuit test) - DC, a transient, AC sweeps - against hand calculations."""
    import shutil
    proj = tmp_path / "espos"
    shutil.copytree(paths.ROOT / "examples" / "espos", proj, ignore=shutil.ignore_patterns("build", ".espsim", "sd"))
    ws.open_project(str(proj))
    ws.set_sim_config(hostfwd=[])
    ws.start_sim()
    assert ws.wait_serial("espOS ready", 90, since=0)["found"]
    off = ws.sim_state()["serial_offset"]
    ws.serial_send("circuit test")
    assert ws.wait_serial(r"CIRCUIT Wheatstone bridge DC", 120, since=off)["found"]
    out = ws.serial_read(off)["text"]
    for want in ("voltage divider DC P1=2.88V",                   # 9 V x 4.7k / 14.7k
                 "LED1:2V,20mA A1:0V,20mA",                       # (5 - 2) / 150
                 "TR P1 at 1RC=3.17",                             # 5 (1 - 1/e)
                 "RLC resonance (AC sweep) AC peak -0.00 dB at 5.01kHz",   # 1 / (2 pi sqrt(LC)) = 5.03 kHz
                 "max(2nd half)=9.26",                            # 10 V less a diode drop
                 "Wheatstone bridge DC A1:0V,-397uA"):            # 0.4545 V / 1145 ohm
        assert want in out, (want, out[-1500:])


def test_espos_machines(ws, tmp_path):
    """machines: the Turing machines and automata of the examples give their known results (machines test)."""
    import shutil
    proj = tmp_path / "espos"
    shutil.copytree(paths.ROOT / "examples" / "espos", proj, ignore=shutil.ignore_patterns("build", ".espsim", "sd"))
    ws.open_project(str(proj))
    ws.set_sim_config(hostfwd=[])
    ws.start_sim()
    assert ws.wait_serial("espOS ready", 90, since=0)["found"]
    off = ws.sim_state()["serial_offset"]
    ws.serial_send("machines test")
    assert ws.wait_serial(r"MACHINE binary multiple of 3", 60, since=off)["found"]
    out = ws.serial_read(off)["text"]
    for want in ("1011 -> 1100 in done", "111+11 -> 11111 in done", "10101 ->  in accept",
                 "_ -> 111111 in halt after 14 steps",                     # the 3-state busy beaver
                 "111 -> 111_111 in done", "ab=y aab=y ba=n", "1101=y 0110=n",
                 "binary multiple of 3: =y ab=n aab=n ba=n 11=y 1101=n 0110=y 110=y 1001=y"):
        assert want in out, (want, out[-1200:])


def test_espos_compiled_cache(ws, tmp_path):
    """Apps and modules start from bytecode kept on flash; a .lua file rewritten (even to the same size, the clock
    unset) through io.open, write, rm or upload never runs from a stale copy."""
    import shutil
    proj = tmp_path / "espos"
    shutil.copytree(paths.ROOT / "examples" / "espos", proj, ignore=shutil.ignore_patterns("build", ".espsim", "sd"))
    ws.open_project(str(proj))
    ws.set_sim_config(hostfwd=[])
    ws.sd_write("/apps/ct.lua", 'print("VERSION one")\n')
    ws.start_sim()
    assert ws.wait_serial("espOS ready", 90, since=0)["found"]

    def run(line, want):
        off = ws.sim_state()["serial_offset"]
        ws.serial_send(line)
        assert ws.wait_serial(want, 15, since=off)["found"], (line, want, ws.serial_read(off)["text"][-300:])
    run("run ct", r"\nVERSION one")
    run("run ct", r"\nVERSION one")                                  # from the cache
    run("ls /flash/luac", r"[0-9a-f]{8} +\d+")
    run('lua local f = io.open("/sd/apps/ct.lua", "w") f:write(\'print("VERSION two")\\n\') f:close() print("w")', r"\nw")
    run("run ct", r"\nVERSION two")                                  # the same size: io.open emptied the cache
    run('write /sd/apps/ct.lua print("VERSION tri")', "wrote")
    run("run ct", r"\nVERSION tri")
    run("run calc", "calc ready")                                     # modules through require, cached too
    run(":quit", r"\[calc ended")
    run("run calc", "calc ready")
    run(":quit", r"\[calc ended")


def test_espos_interrupt_and_coroutines(ws, tmp_path):
    """Ctrl-C stops a tight loop, also one inside a coroutine (the hook goes with coroutine.resume and wrap), and
    coroutines keep their results and errors."""
    import shutil
    proj = tmp_path / "espos"
    shutil.copytree(paths.ROOT / "examples" / "espos", proj, ignore=shutil.ignore_patterns("build", ".espsim", "sd"))
    ws.open_project(str(proj))
    ws.set_sim_config(hostfwd=[])
    ws.sd_write("/apps/co.lua", "\n".join([
        'local co = coroutine.create(function(a, b) local c = coroutine.yield(a + b) return c * 2 end)',
        'print("CO", select(2, coroutine.resume(co, 1, 2)), select(2, coroutine.resume(co, 10)))',
        'local g = coroutine.wrap(function() for i = 1, 3 do coroutine.yield(i) end end)',
        'print("WRAP", g(), g(), g())',
        'print("WERR", pcall(coroutine.wrap(function() error("boom", 0) end)))',
        'print("LOOP") local n = 0',
        'coroutine.wrap(function() while true do n = n + 1 end end)()', ""]))
    ws.start_sim()
    assert ws.wait_serial("espOS ready", 90, since=0)["found"]

    def run(line, want, t=15):
        off = ws.sim_state()["serial_offset"]
        ws.serial_send(line)
        assert ws.wait_serial(want, t, since=off)["found"], (line, want, ws.serial_read(off)["text"][-300:])
        return off
    off = ws.sim_state()["serial_offset"]
    ws.serial_send("lua local n = 0 while true do n = n + 1 end")
    ws.run_for(1.0)
    ws.serial_send("\x03", newline=False)
    assert ws.wait_serial(r"\[stopped\]", 10, since=off)["found"], ws.serial_read(off)["text"][-300:]
    off = run("run co", r"\nLOOP")
    text = ws.serial_read(off)["text"]
    assert "CO\t3\t20" in text and "WRAP\t1\t2\t3" in text and "WERR\tfalse\tboom" in text, text[-400:]
    ws.run_for(1.0)
    off = ws.sim_state()["serial_offset"]
    ws.serial_send("\x03", newline=False)
    assert ws.wait_serial(r"\[co stopped\]", 10, since=off)["found"], ws.serial_read(off)["text"][-300:]
    run("echo alive", r"\nalive")


def test_espos_robustness(ws, tmp_path):
    """Things a bug sweep found: error() with no message in a one-liner rebooted the board; sys.delay(-1) waited 49
    days; Ctrl-C at the prompt stuck to the next command; cp copied a folder into an empty file; gfx refused
    fractional coordinates; a link write request with a garbled path made files; "3 >= 2" wrote a file called "=2"."""
    import shutil
    proj = tmp_path / "espos"
    shutil.copytree(paths.ROOT / "examples" / "espos", proj, ignore=shutil.ignore_patterns("build", ".espsim", "sd"))
    ws.open_project(str(proj))
    ws.set_sim_config(hostfwd=[])
    ws.start_sim()
    assert ws.wait_serial("espOS ready", 90, since=0)["found"]

    def run(line, want, t=10):
        off = ws.sim_state()["serial_offset"]
        ws.serial_send(line)
        assert ws.wait_serial(want, t, since=off)["found"], (line, want, ws.serial_read(off)["text"][-300:])
        return off
    run("lua error()", r"lua: nil")
    run("lua error({})", r"lua: table")
    run('lua local t = sys.millis() sys.delay(-1) sys.delay(0.5) print("WAITED", sys.millis() - t < 400)', r"WAITED\ttrue")
    run('lua gfx.line(10.5, 20.2, 300.7, 200) gfx.pixel(1.5, 2.5) gfx.text(5.5, 30.4, "x", 1, -3) print("GFX OK")', "GFX OK")
    ws.serial_send("echo nev", newline=False)
    ws.serial_send("\x03", newline=False)
    run("echo after", r"\nafter")
    run("mkdir /sd/rb", r"created|exists")
    run("write /sd/rb/a.txt hi", "wrote")
    run("cp /sd/rb /sd/rb2", "is a folder")
    run("cp /sd/rb/a.txt /sd/rb/a.txt", "the same file")
    run("cp /sd/rb/a.txt /flash/", "copied 3 bytes")
    run("cat /flash/a.txt", r"\nhi")
    off = ws.sim_state()["serial_offset"]
    ws.serial_send("\x1eH", newline=True)
    ws.run_for(0.5)
    for bad in ["W 3 junk.txt", "W x /sd/junk.txt", "W", "W 0 /sd/"]:
        ws.serial_send("\x1e" + bad, newline=True)
    ws.serial_send("\x1eQ", newline=True)
    ws.run_for(1.0)
    run("ls /sd", r"apps/")
    assert "junk" not in ws.serial_read(off)["text"].split("ls /sd")[-1]
    run('lua print("GE", 3 >= 2)', r"GE\ttrue")                      # ">=" is a comparison, not "> file =2"
    run('lua gfx.textf(10.3, 50.6, "zoom", 7, 1.7, 40, 60) gfx.textf(0, 0, "x", 1, 0) print("TEXTF OK")', "TEXTF OK")
    off = run("ls /sd", r"apps/")
    assert "=2" not in ws.serial_read(off)["text"]
    # deep nesting: a catchable error, not a stack overflow that reboots the board (Lua counted 200 levels; the
    # S3's frames made that more than the 32 KB stack)
    run("lua print(pcall(load, 'return ' .. string.rep('(', 300) .. '1' .. string.rep(')', 300)))", r"C stack overflow")
    run("lua local t = setmetatable({}, {__index = function(t, k) return t[k + 1] end}) print(pcall(function() return t[1] end))",
        r"false\t.*C stack overflow")
    run("lua print(pcall(string.find, string.rep('a', 3000), string.rep('a?', 1500) .. string.rep('a', 1500)))", r"pattern too complex")
    run('lua print("STILL", 6 * 7)', r"STILL\t42")
    # bad arguments: refused, not a hang or junk saved (gfx.fill counted a 16-bit loop forever with 1e9 sizes)
    run('lua gfx.fill(1e9, 1e9, 1e9, 1e9, 1e9) gfx.fill(-1e9, -1e9, 1e9, 1e9, 3) gfx.rect(-1e9, 0, 1e9, 1e9) print("BIG OK")', "BIG OK", t=15)
    run('lua print(wifi.save(string.rep("x", 40), "12345678"))', r"nil\t.*1 to 32 bytes")
    run('lua print(wifi.save("net", "short"))', r"nil\t.*8 to 63")
    # the reading font: 8 px a character, UTF-8 too; readers with it on draw without errors
    run('lua print("BW", gfx.bigtext(0, 0, "abcé", 1, 0))', r"BW\t32")
    run("config big_font 1", r"big_font = 1")
    ws.serial_send("man shell alarm"); ws.run_for(3); ws.type_text("{ESC}"); ws.run_for(1)
    run("config big_font 0", r"big_font = 0")


def test_espos_field_guide(ws, tmp_path):
    """field: the guides on the card open, a guide is read and copied whole to the clipboard, and opening one by its
    path (as after a picture in the viewer) works."""
    import shutil
    proj = tmp_path / "espos"
    shutil.copytree(paths.ROOT / "examples" / "espos", proj, ignore=shutil.ignore_patterns("build", ".espsim", "sd"))
    ws.open_project(str(proj))
    ws.set_sim_config(hostfwd=[])
    ws.start_sim()
    assert ws.wait_serial("espOS ready", 90, since=0)["found"]

    def ty(t, s=0.5):
        ws.type_text(t); ws.run_for(s)
    ws.serial_send("field open /sd/guides/02-water/purifying-water.txt 1"); ws.run_for(3.0)
    ty("c", 1.0); ty("{ESC}"); ty("{ESC}"); ty("{ESC}", 1.5)        # copy it, the note, the guide, the list
    off = ws.sim_state()["serial_offset"]
    ws.serial_send("clip"); ws.run_for(1.0)
    assert ws.wait_serial(r"rolling boil", 5, since=off)["found"], ws.serial_read(off)["text"][-400:]
    assert "lua:" not in ws.serial_read(0)["text"]


def test_espos_doc(ws, tmp_path):
    """doc: the example project's Markdown (formulas, a flowchart, a table), its Mermaid file and its LaTeX document
    render with no error, scroll to the end, and a diagram opens in full."""
    import shutil
    proj = tmp_path / "espos"
    shutil.copytree(paths.ROOT / "examples" / "espos", proj, ignore=shutil.ignore_patterns("build", ".espsim", "sd"))
    ws.open_project(str(proj))
    ws.set_sim_config(hostfwd=[])
    ws.start_sim()
    assert ws.wait_serial("espOS ready", 90, since=0)["found"]
    off = ws.sim_state()["serial_offset"]
    for f in ("README.md", "physics.md", "diagram.mmd", "formulas.tex"):
        ws.serial_send("doc /sd/docs/example/" + f); ws.run_for(4.0)
        ws.type_text("{END}"); ws.run_for(1.0)
        ws.type_text("{HOME}"); ws.run_for(0.5)
        ws.type_text("{TAB}"); ws.run_for(0.5)
        ws.type_text("\n"); ws.run_for(1.0)                       # the first diagram in full (or a link)
        for _ in range(3):                                       # out of what ENTER opened, then out of doc:
            ws.type_text("{ESC}"); ws.run_for(0.8)               # (no more: ESC at the shell opens home)
            if ws.wait_serial(r"\[doc (ended|stopped)", 1, since=off)["found"]:
                break
        assert ws.wait_serial(r"\[doc (ended|stopped)", 10, since=off)["found"], (f, ws.serial_read(off)["text"][-400:])
        off = ws.sim_state()["serial_offset"]
    assert "doc.lua:" not in ws.serial_read(0)["text"], ws.serial_read(0)["text"][-600:]


def test_espos_lab_and_hid(ws, tmp_path):
    """lab's RISC-V machine assembles and runs the example programs inside espOS (the sieve's primes, a recursive
    factorial, bubble sort); hid starts USB on demand and types without a PC connected, without hanging."""
    import shutil
    proj = tmp_path / "espos"
    shutil.copytree(paths.ROOT / "examples" / "espos", proj, ignore=shutil.ignore_patterns("build", ".espsim", "sd"))
    ws.open_project(str(proj))
    ws.set_sim_config(hostfwd=[])
    ws.start_sim()
    assert ws.wait_serial("espOS ready", 90, since=0)["found"]

    def run(line, want, t=30):
        off = ws.sim_state()["serial_offset"]
        ws.serial_send(line)
        assert ws.wait_serial(want, t, since=off)["found"], (line, want, ws.serial_read(off)["text"][-400:])
    for name, want in (("primes", r"RV exit .*2 3 5 7 11 13 .*197 199"), ("factorial", r"RV exit 0 479001600"),
                       ("sort", r"(?s)RV exit .*after:  -3 0 4 7 15 19 23 42 61 88")):
        run('lua local RV = require("rv32") local f = io.open("/sd/lab/%s.s") local p = RV.assemble(f:read("a")) f:close() '
            'local m = RV.machine(p, {}) local r, c = m:run(100000) print("RV " .. r .. " " .. tostring(c) .. " " .. m.out)' % name, want)
    # the simulator has no USB controller: hid.start says why instead of hanging (the device starts; checked there)
    run('lua local ok, why = hid.start() print("HID", ok and "started" or ("no: " .. tostring(why)), hid.type("x"))',
        r"HID\t(started\t1|no: .+\t0)")
    run("echo alive", r"\nalive")


def test_espos_lock_pin(ws, tmp_path):
    """lock: a PIN at boot, on wake from screen-off and on demand; wrong PINs refused; config can't remove it."""
    import shutil
    proj = tmp_path / "espos"
    shutil.copytree(paths.ROOT / "examples" / "espos", proj, ignore=shutil.ignore_patterns("build", ".espsim", "sd"))
    ws.open_project(str(proj))
    ws.set_sim_config(hostfwd=[])
    ws.start_sim()
    assert ws.wait_serial("espOS ready", 90, since=0)["found"]
    off = ws.sim_state()["serial_offset"]
    ws.serial_send("lock pin 4321")
    assert ws.wait_serial("PIN set", 5, since=off)["found"]
    ws.serial_send('config lock_pin ""')
    assert ws.wait_serial("use lock pin NEW", 5, since=off)["found"]
    ws.serial_send("lock"); ws.run_for(1.0)
    assert ws.wait_serial(r"(?m)^locked\r?$", 5, since=off)["found"]
    ws.type_text("1111\n"); ws.run_for(0.8)
    assert ws.wait_serial(r"lock: wrong PIN \(1\)", 5, since=off)["found"]
    ws.type_text("4321\n"); ws.run_for(0.8)
    assert ws.wait_serial("unlocked", 5, since=off)["found"]
    off = ws.sim_state()["serial_offset"]
    ws.press("power", 200); ws.run_for(0.6)                     # screen off, then a key: the lock again
    ws.type_text("a"); ws.run_for(0.8)
    assert ws.wait_serial(r"(?m)^locked\r?$", 5, since=off)["found"]
    ws.type_text("4321\n"); ws.run_for(0.8)
    assert ws.wait_serial("unlocked", 5, since=off)["found"]
    off = ws.sim_state()["serial_offset"]
    ws.serial_send("reboot")
    assert ws.wait_serial("espOS ready", 90, since=off)["found"]
    assert ws.wait_serial(r"(?m)^locked\r?$", 5, since=off)["found"], "locked at boot"
    ws.type_text("4321\n"); ws.run_for(0.8)
    assert ws.wait_serial("unlocked", 5, since=off)["found"]
    ws.serial_send("lock off 4321")
    assert ws.wait_serial("lock off", 5, since=off)["found"]


@pytest.mark.parametrize("preset", ["heltec-v3", "cyd", "t-deck", "cardputer"])
def test_board_presets(ws, tmp_path, preset):
    """The board presets build and run: Heltec V3 (OLED, PRG button) and the cheap yellow display (TFT, touch)."""
    ws.new_project(str(tmp_path / preset), template=preset)
    assert not [i for i in ws.validate() if i["level"] == "error"], ws.validate()
    ws.start_sim()
    import numpy as np
    if preset == "heltec-v3":
        assert ws.wait_serial("heltec v3 ready", 40, since=0)["found"]
        ws.press("prg", 150)
        assert ws.wait_serial("PRG 1", 5, since=0)["found"]
        ws.run_for(0.5)
        assert int((np.asarray(ws.display_image("oled"))[:, :, 0] > 128).sum()) > 200
    elif preset == "cardputer":
        assert ws.wait_serial("cardputer ready", 40, since=0)["found"]
        for k in ("h", "i", "SPACE", "\\", "1", "ENTER"):
            ws.press_key("keyboard", k, ms=60); ws.run_for(0.1)
        assert ws.wait_serial(r"line: hi \\1", 5, since=0)["found"], ws.serial_read(0)["text"][-300:]
        ws.run_for(0.3)
        assert int((np.asarray(ws.display_image("tft"))[:, :, 0] > 128).sum()) > 300
    elif preset == "t-deck":
        assert ws.wait_serial("t-deck ready", 40, since=0)["found"]
        ws.type_on_part("keyboard", "hello deck\n")
        assert ws.wait_serial("line: hello deck", 5, since=0)["found"]
        ws.press("ball_click", 150)
        assert ws.wait_serial("click", 5, since=0)["found"]
    else:
        assert ws.wait_serial("cyd ready", 60, since=0)["found"]
        ws.touch("tft", 160, 120, True); ws.run_for(0.3); ws.touch("tft", 160, 120, False)
        assert ws.wait_serial(r"touch \d+ \d+", 5, since=0)["found"]


def test_espos_alarm_and_today(ws, tmp_path):
    """An alarm rings at its minute (a banner and beeps) while the shell runs; today's calendar events show at boot.
    The GPS sets the clock: 2026-12-24 08:59:50 UTC."""
    import shutil
    from espsim import sdimage
    proj = tmp_path / "espos"
    shutil.copytree(paths.ROOT / "examples" / "espos", proj, ignore=shutil.ignore_patterns("build", ".espsim", "sd"))
    ws.open_project(str(proj))
    ws.set_sim_config(hostfwd=[])
    ws.update_part("gps", props={"utc": 1798102790})
    sdimage.write(ws.project.sd_image(None), "/calendar.txt", b"2026-12-24 18:00 dinner at Anna's\n2026-12-25 12:00 lunch\n")
    sdimage.write(ws.project.sd_image(None), "/alarms.txt", b"09:00 stand up\n")
    ws.start_sim()
    assert ws.wait_serial("gps: clock set from the satellites", 90, since=0)["found"]
    assert ws.wait_serial("espOS ready", 60, since=0)["found"]
    off = ws.sim_state()["serial_offset"]
    assert ws.wait_serial("reminder: stand up", 20, since=0)["found"]
    ws.run_for(0.5)
    a = ws.sim_state()["audio"]
    assert a["samples"] > 1000, a
    ws.type_text(" "); ws.run_for(0.5)
    ws.serial_send("alarm 07:30 wake up"); ws.run_for(0.3)
    ws.serial_send("alarm")
    assert ws.wait_serial(r"2 07:30 wake up", 5, since=off)["found"]
    ws.serial_send("reboot")
    assert ws.wait_serial(r"today:\s*\n\s*18:00 dinner at Anna's", 120, since=off)["found"]


def test_speed_control_and_wifi_pcap(ws, tmp_path):
    """set_speed runs the emulated clock faster than the wall clock; save_pcap writes the firmware's Wi-Fi frames."""
    import struct
    ws.new_project(str(tmp_path / "web"), template="webserver")
    ws.set_sim_config(hostfwd=[])                   # no port on this machine
    ws.start_sim()
    assert ws.wait_serial(r"\d+\.\d+\.\d+\.\d+", 60, since=0)["found"], ws.serial_read(0)["text"][-300:]
    ws.set_speed(4)
    t0, w0 = ws.sim_state()["sim_time"], time.time()
    time.sleep(3.0)
    rate = (ws.sim_state()["sim_time"] - t0) / (time.time() - w0)
    assert rate > 2.0, rate
    ws.set_speed(1)
    r = ws.save_pcap(str(tmp_path / "wifi.pcap"))
    assert r["frames"] >= 3, r
    data = (tmp_path / "wifi.pcap").read_bytes()
    magic, _, _, _, _, _, link = struct.unpack_from("<IHHiIII", data, 0)
    assert magic == 0xA1B2C3D4 and link == 1
    incl = struct.unpack_from("<IIII", data, 24)[2]
    ethertype = struct.unpack_from(">H", data, 40 + 12)[0]
    assert incl >= 42 and ethertype in (0x0800, 0x0806, 0x86DD), hex(ethertype)


def test_inject_an_i2c_fault(ws, tmp_path):
    """inject_fault: an I2C part stops answering (NACK) and comes back."""
    ws.new_project(str(tmp_path / "fault"), template="blink")
    sda, scl = ws.project.board.i2c_default
    ws.add_part("bme280", id="bme", pins={"sda": sda, "scl": scl})
    ws.write_file("sketch/sketch.ino", f"""#include <Wire.h>
void setup() {{ Serial.begin(115200); Wire.begin({sda}, {scl}); Serial.println("probe ready"); }}
void loop() {{ Wire.beginTransmission(0x76); Serial.printf("bme ack %d\\n", Wire.endTransmission()); delay(200); }}
""")
    ws.start_sim()
    assert ws.wait_serial("bme ack 0", 40, since=0)["found"]
    off = ws.sim_state()["serial_offset"]
    ws.inject_fault("bme", "nack")
    assert ws.wait_serial(r"bme ack [1-9]", 3, since=off)["found"]
    off = ws.sim_state()["serial_offset"]
    ws.inject_fault("bme", "none")
    assert ws.wait_serial("bme ack 0", 3, since=off)["found"]


def test_espos_themes(ws, tmp_path):
    """config theme: apps built on ui.lua draw in the theme's colours; a bad name is refused."""
    import shutil
    import numpy as np
    proj = tmp_path / "espos"
    shutil.copytree(paths.ROOT / "examples" / "espos", proj, ignore=shutil.ignore_patterns("build", ".espsim", "sd"))
    ws.open_project(str(proj))
    ws.set_sim_config(hostfwd=[])
    ws.start_sim()
    assert ws.wait_serial("espOS ready", 90, since=0)["found"]
    off = ws.sim_state()["serial_offset"]
    ws.serial_send("config theme light"); ws.run_for(0.5)
    ws.serial_send("settings"); ws.run_for(2.0)
    img = np.asarray(ws.display_image("tft").convert("RGB")).astype(int)
    assert (img[200, 300] > 230).all(), img[200, 300]               # a white background
    ws.type_text("{ESC}"); ws.run_for(1.0)
    ws.serial_send("config theme pink")
    assert ws.wait_serial("theme: dark, light, contrast or amber", 5, since=off)["found"]
    grey = lambda: np.asarray(ws.display_image("tft").convert("RGB")).astype(int)[226, 319]
    assert grey()[0] < 30, "normal text: no input bar at y 226"
    ws.serial_send("config big_text 1"); ws.run_for(1.0)
    assert 100 < grey()[0] < 160, "big text: a taller input bar"


def test_espos_app_memory_limit(ws, tmp_path):
    """An app that eats memory stops at its budget (config app_mem) with a clear message; espOS goes on."""
    import shutil
    from espsim import sdimage
    proj = tmp_path / "espos"
    shutil.copytree(paths.ROOT / "examples" / "espos", proj, ignore=shutil.ignore_patterns("build", ".espsim", "sd"))
    ws.open_project(str(proj))
    ws.set_sim_config(hostfwd=[])
    sdimage.write(ws.project.sd_image(None), "/apps/hog.lua",
                  b"-- hog: eats memory\nlocal t = {}\nfor i = 1, 1e7 do t[i] = string.rep('x', 200) .. i end\n")
    ws.start_sim()
    assert ws.wait_serial("espOS ready", 90, since=0)["found"]
    off = ws.sim_state()["serial_offset"]
    ws.serial_send("config app_mem 1"); ws.run_for(0.3)
    ws.serial_send("config app_stats 1"); ws.run_for(0.3)        # the app's figures after it ends
    ws.serial_send("hog")
    assert ws.wait_serial(r"not enough memory", 120, since=off)["found"]
    assert ws.wait_serial(r"the app used all of its 1 MB", 5, since=off)["found"]
    assert ws.wait_serial(r"the app used up to 10\d\d KB", 5, since=off)["found"]
    ws.serial_send('lua print("still", 1 + 1)')
    assert ws.wait_serial(r"still\t2", 5, since=off)["found"]


def test_espos_map(ws, tmp_path):
    """The map app places the GPS position and the mesh nodes; zoom and pan work without errors."""
    import shutil
    import numpy as np
    proj = tmp_path / "espos"
    shutil.copytree(paths.ROOT / "examples" / "espos", proj, ignore=shutil.ignore_patterns("build", ".espsim", "sd"))
    ws.open_project(str(proj))
    ws.set_sim_config(hostfwd=[])
    ws.start_sim()
    assert ws.wait_serial("espOS ready", 90, since=0)["found"]
    assert ws.wait_serial("mesh: companion ready", 30, since=0)["found"]
    assert ws.wait_serial("gps: clock set from the satellites", 30, since=0)["found"]          # a fix
    off = ws.sim_state()["serial_offset"]
    ws.serial_send("map"); ws.run_for(2.5)
    ws.display_image("tft").save(tmp_path / "map.png")
    img = np.asarray(ws.display_image("tft").convert("RGB")).astype(int)
    reds = ((img[:, :, 0] > 200) & (img[:, :, 1] < 120) & (img[:, :, 2] < 120)).sum()
    greens = ((img[:, :, 1] > 200) & (img[:, :, 0] < 100)).sum()
    assert reds > 10 and greens > 10, (reds, greens)
    for k in ("-", "-", "+", "{LEFT}", "f"):
        ws.type_text(k); ws.run_for(0.6)
    ws.type_text("{ESC}"); ws.run_for(1.0)
    text = ws.serial_read(off)["text"]
    assert "lua:" not in text and "stack traceback" not in text, text[-400:]


def test_espos_vault_and_crypt(ws, tmp_path):
    """crypt.seal/open round-trip and refuse a wrong password; the vault app keeps secrets only encrypted on the card."""
    import shutil
    proj = tmp_path / "espos"
    shutil.copytree(paths.ROOT / "examples" / "espos", proj, ignore=shutil.ignore_patterns("build", ".espsim", "sd"))
    ws.open_project(str(proj))
    ws.set_sim_config(hostfwd=[])
    ws.start_sim()
    assert ws.wait_serial("espOS ready", 90, since=0)["found"]
    off = ws.sim_state()["serial_offset"]
    ws.serial_send('lua print("rt", crypt.open(crypt.seal("caffè 42", "pw"), "pw"), crypt.open(crypt.seal("x", "pw"), "bad"))')
    assert ws.wait_serial("rt\tcaffè 42\tnil\twrong password", 15, since=off)["found"]

    def ty(t, s=0.5):
        ws.type_text(t); ws.run_for(s)
    ws.serial_send("vault"); ws.run_for(1.5)
    ty("hunter2\n", 3.0); ty("hunter2\n", 3.0)               # a new vault: the password twice
    ty("a"); ty("bank pin\n"); ty("8642 secret\n", 3.0)
    ty("{ESC}", 1.0)
    ws.serial_send("vault"); ws.run_for(1.5)
    ty("wrong\n", 3.0)
    ty("\n", 0.5)                                          # the error message
    text = ws.serial_read(off)["text"]
    assert "lua:" not in text and "stack traceback" not in text, text[-400:]
    ws.stop_sim()
    from espsim import sdimage
    data = sdimage.read(ws.project.sd_image(None), "/vault.esv")
    assert data.startswith(b"ESV1") and b"8642" not in data and b"bank" not in data and len(data) > 48 + 10


def test_record_and_replay_a_test(ws, tmp_path):
    """record_test notes the inputs with their times; save_recorded_test writes a pytest file that replays them."""
    ws.new_project(str(tmp_path / "rec"), template="oled")
    ws.add_part("button", id="btn1", pins={"io": 0})
    ws.write_file("sketch/sketch.ino", ws.read_file("sketch/sketch.ino").replace(
        "void setup() {", "void setup() {\n  pinMode(0, INPUT_PULLUP);").replace(
        "void loop() {", "int presses = 0; bool lastb = true;\nvoid loop() {\n  bool b = digitalRead(0); if (!b && lastb) Serial.printf(\"pressed %d times\\n\", ++presses); lastb = b;"))
    ws.start_sim()
    ws.run_for(1.5)
    ws.record_test(True)
    ws.run_for(0.8)
    ws.press("btn1", 400)
    ws.run_for(0.8)
    ws.press("btn1", 400)
    ws.run_for(0.5)
    assert ws.wait_serial("pressed 2 times", 5, since=0)["found"]
    r = ws.record_test(False)
    assert r["steps"] == 2
    saved = ws.save_recorded_test()
    code = Path(saved["path"]).read_text()
    assert code.count("ws.press(") == 2 and "pressed 2 times" in code and "the oled screen differs" in code, code
    ws.stop_sim()
    ns = {}
    exec(compile(code, saved["path"], "exec"), ns)
    ns["test_recorded"]()                                   # the replay passes on its own


def test_voltage_divider_reaches_the_sketch(ws, tmp_path):
    ws.new_project(str(tmp_path / "divider"), template="empty")
    ws.add_part("voltage_divider", id="sample", pins={"sig": 4}, props={"vin": 9, "r1": 5000, "r2": 1000})
    ws.add_part("voltage_divider", id="half", pins={"sig": 6})
    ws.write_file("sketch/sketch.ino", """void setup() { Serial.begin(115200); }
void loop() {
  Serial.printf("divider=%u mV, half=%u mV\\n", analogReadMilliVolts(4), analogReadMilliVolts(6));
  delay(200);
}
""")
    ws.start_sim()
    assert ws.wait_serial(r"divider=.*\n", 40, since=0)["found"]
    ws.run_for(1.0)                                          # let the initial ADC values reach the board
    line = ws.wait_serial(r"divider=.*\n", 5, since=ws.sim_state()["serial_offset"])["match"]
    m = re.search(r"divider=(\d+) mV, half=(\d+) mV", line)
    assert m and abs(int(m[1]) - 1500) < 120 and abs(int(m[2]) - 2500) < 120, line


def test_host_driven_sensors_and_joystick(ws, tmp_path):
    """PIR (digital), soil moisture (analog) and a joystick: start values and live changes reach the pins."""
    ws.new_project(str(tmp_path / "hs"), template="blink")
    ws.add_part("pir", id="pir", pins={"out": 4})
    ws.add_part("soil_moisture", id="soil", pins={"ao": 6})
    ws.add_part("joystick", id="joy", pins={"vrx": 7, "vry": 8, "sw": 9})
    ws.set_sensor("soil", {"moisture": 80})
    ws.write_file("sketch/sketch.ino", """void setup() { Serial.begin(115200); pinMode(4, INPUT); pinMode(9, INPUT_PULLUP); }
void loop() { Serial.printf("pir=%d soil=%d joy=%d,%d sw=%d\\n", digitalRead(4), analogReadMilliVolts(6), analogReadMilliVolts(7),
              analogReadMilliVolts(8), digitalRead(9)); delay(200); }
""")
    ws.start_sim()
    assert ws.wait_serial(r"pir=.*\n", 40, since=0)["found"]
    ws.run_for(1.0)                                          # the start values arrive just after the first lines
    line = ws.wait_serial(r"pir=.*\n", 5, since=ws.sim_state()["serial_offset"])["match"]
    m = re.search(r"pir=(\d) soil=(\d+) joy=(\d+),(\d+) sw=(\d)", line)
    assert m and m.group(1) == "0" and abs(int(m.group(2)) - 1440) < 120 and abs(int(m.group(3)) - 1650) < 120 and m.group(5) == "1", line
    off = ws.sim_state()["serial_offset"]
    ws.set_sensor("pir", {"motion": 1})
    ws.set_sensor("joy", {"axis_x": 1, "axis_y": -1, "pressed": 1})
    ws.run_for(0.5)
    line = ws.wait_serial(r"pir=1.*\n", 5, since=off)["match"]
    m = re.search(r"joy=(\d+),(\d+) sw=(\d)", line)
    assert int(m.group(1)) > 3000 and int(m.group(2)) < 200 and m.group(3) == "0", line


def test_ir_receiver_and_hx711_with_libraries(ws, tmp_path):
    """An NEC frame from the IR receiver part decodes in IRremote; the HX711 reading follows the weight (HX711 library)."""
    ws.new_project(str(tmp_path / "irhx"), template="blink")
    ws.add_part("ir_receiver", id="ir", pins={"out": 4})
    ws.add_part("hx711", id="scale", pins={"dout": 6, "sck": 7})
    ws.write_file("sketch/sketch.ino", """#include <IRremote.hpp>
#include <HX711.h>
HX711 hx;
void setup() { Serial.begin(115200); IrReceiver.begin(4); hx.begin(6, 7, true); Serial.println("irhx ready"); }
void loop() {
  if (IrReceiver.decode()) {
    if (IrReceiver.decodedIRData.protocol == NEC) Serial.printf("ir addr=%u cmd=%u\\n", IrReceiver.decodedIRData.address, IrReceiver.decodedIRData.command);
    IrReceiver.resume();
  }
  static uint32_t t = 0;
  if (millis() - t > 300 && hx.is_ready()) { t = millis(); Serial.printf("hx=%ld\\n", (long)hx.read()); }
}
""")
    ws.set_sensor("scale", {"grams": 100})
    ws.start_sim()
    assert ws.wait_serial("irhx ready", 60, since=0)["found"]
    assert ws.wait_serial(r"hx=50000", 5, since=0)["found"]          # 100 g * 420 + 8000
    ws.set_sensor("ir", {"code": 0x07 * 256 + 0x45})
    assert ws.wait_serial(r"ir addr=7 cmd=69", 5, since=0)["found"], ws.serial_read(0)["text"][-300:]
    off = ws.sim_state()["serial_offset"]
    ws.set_sensor("scale", {"grams": 250.5})
    assert ws.wait_serial(r"hx=113210", 5, since=off)["found"]


def test_expander_pwm_shift_register_and_motor(ws, tmp_path):
    """MCP23017 and PCA9685 through Adafruit's libraries, a 74HC595 with shiftOut, a DC motor driver with LEDC PWM."""
    ws.new_project(str(tmp_path / "io"), template="blink")
    sda, scl = ws.project.board.i2c_default
    ws.add_part("mcp23017", id="mcp", pins={"sda": sda, "scl": scl})
    ws.add_part("pca9685", id="pwm", pins={"sda": sda, "scl": scl})
    ws.add_part("74hc595", id="sr", pins={"ser": 15, "srclk": 16, "rclk": 17})
    ws.add_part("dc_motor", id="motor", pins={"in1": 38, "in2": 39, "en": 40})
    ws.set_sensor("mcp", {"p9": 0})
    ws.write_file("sketch/sketch.ino", f"""#include <Wire.h>
#include <Adafruit_MCP23X17.h>
#include <Adafruit_PWMServoDriver.h>
Adafruit_MCP23X17 mcp; Adafruit_PWMServoDriver pwm;
void setup() {{
  Serial.begin(115200); Wire.begin({sda}, {scl});
  Serial.printf("begin %d %d\\n", mcp.begin_I2C(0x20, &Wire), pwm.begin());
  mcp.pinMode(3, OUTPUT); mcp.digitalWrite(3, HIGH); mcp.pinMode(9, INPUT_PULLUP);
  pwm.setPWMFreq(50); pwm.setPWM(0, 0, 307);                  // about 1.5 ms: a servo in the middle
  for (int p : {{15, 16, 17, 38, 39}}) pinMode(p, OUTPUT);
  digitalWrite(17, LOW); shiftOut(15, 16, MSBFIRST, 0xA5); digitalWrite(17, HIGH);
  digitalWrite(38, HIGH); digitalWrite(39, LOW); ledcAttach(40, 1000, 8); ledcWrite(40, 128);
  Serial.printf("mcp9=%d\\n", mcp.digitalRead(9));
  Serial.println("io ready");
}}
void loop() {{ delay(100); }}
""")
    ws.start_sim()
    assert ws.wait_serial("begin 1 1", 40, since=0)["found"], ws.serial_read(0)["text"][-300:]
    assert ws.wait_serial("io ready", 10, since=0)["found"]
    ws.run_for(0.5)
    st = ws.sim_state()["parts"]
    assert st["mcp"]["outputs"] & (1 << 3) and st["mcp"]["pins"] & (1 << 9) == 0, st["mcp"]
    assert abs(st["pwm"]["hz"] - 50) < 3 and abs(st["pwm"]["servo_deg"][0] - 90) < 8, st["pwm"]
    assert st["sr"]["outputs"] == [0xA5], st["sr"]
    assert abs(st["motor"]["speed"] - 0.5) < 0.02 and st["motor"]["rpm"] > 90, st["motor"]
    assert ws.wait_serial("mcp9=0", 1, since=0)["found"]


def test_espos_signed_updates(ws, tmp_path):
    """update trust: then only a firmware with a valid signature (tools/sign.py) is taken; a changed one or one
    without a signature is refused before the slot is switched."""
    import shutil, subprocess, sys
    from espsim import sdimage
    proj = tmp_path / "espos"
    shutil.copytree(paths.ROOT / "examples" / "espos", proj, ignore=shutil.ignore_patterns("build", ".espsim", "sd"))
    ws.open_project(str(proj))
    ws.set_sim_config(hostfwd=[])
    assert ws.build()["ok"]
    keys = tmp_path / "keys"
    tool = str(proj / "tools" / "sign.py")
    subprocess.run([sys.executable, tool, "keygen", str(keys)], check=True, capture_output=True)
    fw = tmp_path / "espos.bin"
    shutil.copy(ws.last_build.firmware.app, fw)
    subprocess.run([sys.executable, tool, "sign", str(keys / "update_key.pem"), str(fw)], check=True, capture_output=True)
    img = ws.project.sd_image(None)
    data = fw.read_bytes()
    sdimage.write(img, "/update_pub.pem", (keys / "update_pub.pem").read_bytes())
    sdimage.write(img, "/good.bin", data)
    sdimage.write(img, "/good.bin.sig", (tmp_path / "espos.bin.sig").read_bytes())
    bad = bytearray(data); bad[len(bad) // 2] ^= 0xFF
    sdimage.write(img, "/bad.bin", bytes(bad))
    sdimage.write(img, "/bad.bin.sig", (tmp_path / "espos.bin.sig").read_bytes())
    sdimage.write(img, "/nosig.bin", data)
    ws.start_sim(build_first=False)
    assert ws.wait_serial("espOS ready", 90, since=0)["found"]
    off = ws.sim_state()["serial_offset"]
    ws.serial_send("update trust /sd/update_pub.pem")
    assert ws.wait_serial("trusted: from now on updates need a signature", 5, since=off)["found"]
    ws.serial_send("update /sd/nosig.bin")
    assert ws.wait_serial("no signature", 5, since=off)["found"]
    ws.serial_send("update /sd/bad.bin")
    assert ws.wait_serial("the signature doesn't match", 120, since=off)["found"]
    ws.serial_send("ver")
    assert ws.wait_serial(r"running from app0", 5, since=off)["found"], "unchanged"
    ws.serial_send("update /sd/good.bin")
    assert ws.wait_serial("signature good", 120, since=off)["found"]
    assert ws.wait_serial("espOS ready", 90, since=off)["found"]
    off = ws.sim_state()["serial_offset"]
    ws.serial_send("ver")
    assert ws.wait_serial(r"running from app1", 5, since=off)["found"]
    assert ws.wait_serial(r"updates: signed only", 5, since=off)["found"]


def test_espos_adventure(ws, tmp_path):
    """The adventure engine plays The Lighthouse to its end; a locked door needs the key."""
    import shutil
    proj = tmp_path / "espos"
    shutil.copytree(paths.ROOT / "examples" / "espos", proj, ignore=shutil.ignore_patterns("build", ".espsim", "sd"))
    ws.open_project(str(proj))
    ws.set_sim_config(hostfwd=[])
    ws.start_sim()
    assert ws.wait_serial("espOS ready", 90, since=0)["found"]
    off = ws.sim_state()["serial_offset"]
    ws.serial_send("adventure lighthouse"); ws.run_for(1.5)
    for cmd in ("n", "n", "s", "e", "take matches", "w", "n", "e", "take key", "look logbook", "w", "n", "d", "take oil",
                "u", "u", "u", "use oil", "use matches"):
        ws.type_text(cmd + "\n"); ws.run_for(0.4)
    assert ws.wait_serial("adventure: won The Lighthouse", 5, since=off)["found"], ws.serial_read(off)["text"][-300:]
    ws.type_text(" "); ws.run_for(1.0)
    # the second story, chosen from the list (The Observatory sorts after The Lighthouse)
    ws.serial_send("adventure"); ws.run_for(1.5)
    ws.type_text("{DOWN}"); ws.run_for(0.3); ws.type_text("\n"); ws.run_for(1.0)
    for cmd in ("w", "take crank", "e", "n", "n", "take key", "n", "take note", "e", "take fuse", "w", "u", "use fuse", "use crank"):
        ws.type_text(cmd + "\n"); ws.run_for(0.4)
    assert ws.wait_serial("adventure: won The Observatory", 5, since=off)["found"], ws.serial_read(off)["text"][-300:]
    ws.type_text(" "); ws.run_for(1.0)
    text = ws.serial_read(off)["text"]
    assert "lua:" not in text and "stack traceback" not in text, text[-400:]


def test_step_while_paused(ws, tmp_path):
    """step(ms) runs that long and pauses again: exactly for a short step, within a push interval for a long one."""
    ws.new_project(str(tmp_path / "st"), template="blink")
    ws.start_sim()
    assert ws.wait_serial("blink ready", 30, since=0)["found"]
    ws.pause()
    time.sleep(0.3)
    t0 = ws.sim_state()["sim_time"]
    r = ws.step(5)
    assert r["paused"] and abs((r["sim_time"] - t0) - 0.005) < 0.0015, (t0, r)
    t1 = r["sim_time"]
    r = ws.step(100)
    assert r["paused"] and 0.099 <= r["sim_time"] - t1 < 0.125, (t1, r)
    time.sleep(0.5)
    assert abs(ws.sim_state()["sim_time"] - r["sim_time"]) < 0.001, "it stays paused"


def test_scd40_with_its_library(ws, tmp_path):
    """SCD40 through Sensirion's library: periodic measurement, data ready, CO2/temperature/humidity with CRC."""
    ws.new_project(str(tmp_path / "co2"), template="blink")
    sda, scl = ws.project.board.i2c_default
    ws.add_part("scd40", id="co2", pins={"sda": sda, "scl": scl})
    ws.set_sensor("co2", {"co2": 1234, "temperature": 23.5, "humidity": 51})
    ws.write_file("sketch/sketch.ino", f"""#include <Wire.h>
#include <SensirionI2cScd4x.h>
SensirionI2cScd4x scd;
void setup() {{ Serial.begin(115200); Wire.begin({sda}, {scl}); scd.begin(Wire, SCD40_I2C_ADDR_62);
  scd.stopPeriodicMeasurement(); delay(500); Serial.printf("start %d\\n", scd.startPeriodicMeasurement()); }}
void loop() {{ bool ready = false; scd.getDataReadyStatus(ready);
  if (ready) {{ uint16_t co2; float t, h; int e = scd.readMeasurement(co2, t, h); Serial.printf("co2=%u t=%.1f h=%.1f e=%d\\n", co2, t, h, e); }}
  delay(1000); }}
""")
    ws.start_sim()
    assert ws.wait_serial("start 0", 40, since=0)["found"], ws.serial_read(0)["text"][-300:]
    assert ws.wait_serial(r"co2=1234 t=23\.5 h=51\.0 e=0", 10, since=0)["found"], ws.serial_read(0)["text"][-300:]


def test_gc9a01_round_display(ws, tmp_path):
    """A GC9A01 round display with Adafruit's library: a red disc in the middle shows red."""
    import numpy as np
    ws.new_project(str(tmp_path / "round"), template="blink")
    ws.add_part("gc9a01", id="round", pins={"sclk": 12, "mosi": 11, "cs": 10, "dc": 14, "rst": 21})
    ws.write_file("sketch/sketch.ino", """#include <SPI.h>
#include <Adafruit_GC9A01A.h>
Adafruit_GC9A01A tft(10, 14, 21);
void setup() { Serial.begin(115200); SPI.begin(12, 13, 11, 10); tft.begin(); tft.fillScreen(GC9A01A_BLACK);
  tft.fillCircle(120, 120, 60, GC9A01A_RED); tft.fillRect(0, 0, 40, 40, GC9A01A_BLUE); Serial.println("round ready"); }
void loop() { delay(100); }
""")
    ws.start_sim()
    assert ws.wait_serial("round ready", 40, since=0)["found"]
    ws.run_for(0.5)
    img = np.asarray(ws.display_image("round").convert("RGB")).astype(int)
    assert img.shape[:2] == (240, 240), img.shape
    c, k = img[120, 120], img[20, 20]
    assert c[0] > 200 and c[1] < 60 and c[2] < 60, c
    corners = {(y, x): tuple(img[y, x]) for y in (20, 220) for x in (20, 220)}
    assert k[2] > 200 and k[0] < 60, corners


def test_max30102_pulse(ws, tmp_path):
    """MAX30102 with SparkFun's library: the beat detector finds the set heart rate; no finger, a low level."""
    ws.new_project(str(tmp_path / "pulse"), template="blink")
    sda, scl = ws.project.board.i2c_default
    ws.add_part("max30102", id="ox", pins={"sda": sda, "scl": scl})
    ws.set_sensor("ox", {"bpm": 90, "finger": 1})
    ws.write_file("sketch/sketch.ino", f"""#include <Wire.h>
#include "MAX30105.h"
#include "heartRate.h"
MAX30105 s;
long last = 0; float bpm = 0; int beats = 0;
void setup() {{ Serial.begin(115200); Wire.begin({sda}, {scl});
  if (!s.begin(Wire, I2C_SPEED_FAST)) {{ Serial.println("no sensor"); while (1) delay(10); }}
  s.setup(); s.setPulseAmplitudeRed(0x0A);
  Serial.printf("temp %.2f\\n", s.readTemperature()); }}
void loop() {{ long ir = s.getIR();
  if (checkForBeat(ir)) {{ long d = millis() - last; last = millis(); if (d > 200 && d < 2000) {{ bpm = 60000.0 / d; beats++; }} }}
  static long t = 0; if (millis() - t > 2000) {{ t = millis(); Serial.printf("ir=%ld bpm=%.0f beats=%d\\n", ir, bpm, beats); }} }}
""")
    ws.start_sim()
    assert ws.wait_serial(r"temp 31\.00", 40, since=0)["found"], ws.serial_read(0)["text"][-300:]
    r = ws.wait_serial(r"beats=([5-9]|\d\d+)", 20, since=0)
    assert r["found"], ws.serial_read(0)["text"][-400:]
    import re
    last = re.findall(r"bpm=(\d+)", ws.serial_read(0)["text"])[-1]
    assert 84 <= int(last) <= 96, last
    ws.set_sensor("ox", {"finger": 0})
    off = ws.sim_state()["serial_offset"]
    assert ws.wait_serial(r"ir=[0-9]{1,4} ", 6, since=off)["found"], ws.serial_read(off)["text"][-300:]


def test_adc_noise_and_sd_write_fault(ws, tmp_path):
    """ADC noise spreads the readings of a steady pot; an SD card with write_fail refuses writes, then works again."""
    ws.new_project(str(tmp_path / "flt"), template="blink")
    ws.add_part("potentiometer", id="pot", pins={"sig": 4})
    ws.add_part("sd_card", id="sd", pins={"sclk": 12, "mosi": 11, "miso": 13, "cs": 10})
    ws.write_file("sketch/sketch.ino", """#include <SD.h>
#include <SPI.h>
void setup() { Serial.begin(115200); SPI.begin(12, 13, 11, 10); Serial.printf("sd %d\\n", SD.begin(10)); }
void loop() {
  int lo = 4095, hi = 0; for (int i = 0; i < 50; i++) { int v = analogReadMilliVolts(4); lo = min(lo, v); hi = max(hi, v); }
  File f = SD.open("/log.txt", FILE_APPEND); size_t n = f ? f.print("0123456789") : 0; if (f) f.close();
  bool ok = n == 10 && SD.exists("/log.txt") && SD.open("/log.txt").size() > 0;
  Serial.printf("spread=%d write=%d\\n", hi - lo, (int)n); delay(300); }
""")
    ws.start_sim()
    assert ws.wait_serial("sd 1", 40, since=0)["found"], ws.serial_read(0)["text"][-300:]
    ws.set_voltage("pot", 1.6)
    import re
    def last(pat, since):
        ws.run_for(1.0)
        return re.findall(pat, ws.serial_read(since)["text"])[-1]
    off = ws.sim_state()["serial_offset"]
    assert int(last(r"spread=(\d+)", off)) <= 10
    ws.adc_noise(50)
    off = ws.sim_state()["serial_offset"]
    assert int(last(r"spread=(\d+)", off)) >= 100
    ws.adc_noise(0)
    # the filesystem caches writes, so the sketch can't tell at once: the card image shows it
    size = lambda: len(ws.sd_read("/log.txt", "sd"))
    n0 = size()
    assert n0 >= 10
    ws.inject_fault("sd", "write_fail")
    ws.run_for(0.3)
    n1 = size()
    ws.run_for(1.5)
    assert size() == n1, "nothing reaches the card"
    ws.inject_fault("sd", "none")
    ws.run_for(1.5)
    assert size() > n1, "writes work again"


def test_espos_cardkb(ws, tmp_path):
    """espOS with an M5Stack CardKB instead of the TCA8418 keyboard: found at boot, typing, arrows, FN layer."""
    import json as _json
    import shutil
    proj = tmp_path / "espos"
    shutil.copytree(paths.ROOT / "examples" / "espos", proj, ignore=shutil.ignore_patterns("build", ".espsim", "sd"))
    cfg = _json.loads((proj / "espsim.json").read_text())
    cfg["parts"] = [p for p in cfg["parts"] if p["type"] not in ("keypad", "tca8418")]
    cfg["parts"].append({"id": "cardkb", "type": "cardkb", "pins": {"sda": 1, "scl": 2}, "x": 574, "y": 430})
    (proj / "espsim.json").write_text(_json.dumps(cfg, indent=2))
    ws.open_project(str(proj))
    ws.set_sim_config(hostfwd=[])
    ws.start_sim()
    assert ws.wait_serial("keyboard: CardKB", 90, since=0)["found"], ws.serial_read(0)["text"][-400:]
    assert ws.wait_serial("espOS ready", 60, since=0)["found"]
    ws.run_for(1.0)
    off = ws.sim_state()["serial_offset"]
    ws.type_text("echo card\n"); ws.run_for(1.0)
    assert ws.wait_serial(r"\ncard\r?\n", 5, since=off)["found"], ws.serial_read(off)["text"][-300:]
    off = ws.sim_state()["serial_offset"]
    ws.type_text("{UP}\n"); ws.run_for(1.0)                     # the history: the same command again
    assert ws.wait_serial(r"\ncard\r?\n", 5, since=off)["found"], ws.serial_read(off)["text"][-300:]
    ws.type_text("{FN+ESC}"); ws.run_for(2.0)                   # FN+ESC: a screenshot, through espOS's FN layer
    assert ws.wait_serial(r"screenshot|/sd/shots", 5, since=off)["found"], ws.serial_read(off)["text"][-300:]


def test_espos_companion_reset_and_boot(ws, tmp_path):
    """mesh reset restarts the companion through its RESET line and espOS reconnects; mesh boot leaves it in its
    bootloader (silent) until the next reset."""
    import shutil
    proj = tmp_path / "espos"
    shutil.copytree(paths.ROOT / "examples" / "espos", proj, ignore=shutil.ignore_patterns("build", ".espsim", "sd"))
    ws.open_project(str(proj))
    ws.set_sim_config(hostfwd=[])
    ws.start_sim()
    assert ws.wait_serial("mesh: companion ready", 120, since=0)["found"], ws.serial_read(0)["text"][-400:]
    comp = lambda: ws.sim_state()["parts"]["lora"]
    configs0 = comp()["configs"]
    off = ws.sim_state()["serial_offset"]
    ws.serial_send("mesh reset")
    assert ws.wait_serial("companion restarted", 5, since=off)["found"]
    assert ws.wait_serial("mesh: companion ready", 20, since=off)["found"], ws.serial_read(off)["text"][-300:]
    c = comp()
    assert c["resets"] == 1 and not c["bootloader"] and c["configs"] > configs0, c
    off = ws.sim_state()["serial_offset"]
    ws.serial_send("mesh boot")
    assert ws.wait_serial("companion in its bootloader", 5, since=off)["found"]
    ws.run_for(15.0)
    c = comp()
    assert c["resets"] == 2 and c["bootloader"] and not c["connected"], c
    assert "companion ready" not in ws.serial_read(off)["text"]
    ws.serial_send("mesh reset")
    assert ws.wait_serial("mesh: companion ready", 20, since=off)["found"], ws.serial_read(off)["text"][-300:]


def test_espos_shell_fixes_from_qa(ws, tmp_path):
    """Found in the 2026-11-23 QA: tee -a appended nothing (its option was eaten), set NAME=value did nothing, mkdir
    of an existing folder said "created", rm / rmdir gave no reason, serial commands missed the history, find needed
    a wildcard; the radio's UART1 bytes showed in the console; a first boot printed LittleFS mount errors."""
    import shutil
    proj = tmp_path / "espos"
    shutil.copytree(paths.ROOT / "examples" / "espos", proj, ignore=shutil.ignore_patterns("build", ".espsim", "sd"))
    ws.open_project(str(proj))
    ws.set_sim_config(hostfwd=[])
    ws.start_sim()
    assert ws.wait_serial("espOS ready", 90, since=0)["found"]
    boot = ws.serial_read(0)["text"]
    assert "esp_littlefs" not in boot and "first start" in boot, boot[:600]
    off = ws.sim_state()["serial_offset"]

    def cmd(line, expect, t=5):
        ws.serial_send(line)
        r = ws.wait_serial(expect, t, since=off)
        assert r["found"], (line, ws.serial_read(off)["text"][-500:])

    for line in ("cd /flash", "echo one > t.txt", "echo two | tee -a t.txt"):
        ws.serial_send(line); ws.run_for(0.3)
    cmd("wc t.txt", r"2 lines")
    ws.serial_send("set QA=42"); ws.run_for(0.3)
    cmd("echo [$QA]", r"\[42\]")
    cmd("mkdir qd", r"created")
    cmd("mkdir qd", r"qd already exists")
    ws.serial_send("echo x > qd/f.txt"); ws.run_for(0.3)
    cmd("rm qd", r"qd is a folder")
    cmd("rmdir qd", r"qd is not empty")
    cmd("history", r"\d+\s+echo two \| tee -a t\.txt")
    cmd("find /sd .gif", r"/sd/pictures/bounce\.gif")
    cmd("alarm 99:99", r"99:99 is not a time")
    cmd("alarm 7:30 wake up", r"alarm at 07:30 every day")
    cmd("run", r"usage: run APP")
    ws.run_for(5)                                    # the companion talks on UART1 meanwhile
    text = ws.serial_read(0)["text"]
    assert "�" not in text and "\x94\xc3" not in text, "UART1 protocol bytes in the console"


CRASH_SKETCH = '''
int *volatile badPointer = nullptr;                       // the compiler can't see it is null (as in a real bug)
void crashHere(int *p) { *p = 42; }
void __attribute__((noinline)) level2() { crashHere(badPointer); }
void setup() { Serial.begin(115200); delay(200); Serial.println("about to crash"); level2(); }
void loop() {}
'''


@pytest.mark.parametrize("board", ["esp32s3-devkitc-1", "esp32c3-devkitm-1"])
def test_crash_is_decoded(ws, tmp_path, board):
    """A firmware panic comes back decoded: the reason in words and the backtrace as function, file and line
    (Xtensa from its backtrace, RISC-V from MEPC/RA)."""
    ws.new_project(str(tmp_path / "crash"), template="blink")
    ws.set_board(board)
    ws.set_sim_config(hostfwd=[])
    ws.write_file("sketch/sketch.ino", CRASH_SKETCH)
    assert ws.build()["ok"]
    ws.start_sim()
    deadline = time.time() + 60
    while time.time() < deadline and "crash" not in ws.sim_state():
        time.sleep(0.2)
    c = ws.sim_state().get("crash")
    assert c, ws.serial_read(0)["text"][-1500:]
    assert "Store" in c["reason"] and "write to an invalid address" in c["explanation"], c
    hit = next((f for f in c["frames"] if f["file"].endswith("sketch.ino")), None)   # the newest frame in the sketch
    assert hit, c["frames"]
    # crashHere is line 3; inlined into level2 (as gcc does on Xtensa) it is reported at level2's line 4
    assert (hit["function"].startswith("crashHere") and hit["line"] == 3) or (hit["function"].startswith("level2") and hit["line"] == 4), hit
    assert c["text"].startswith("crash: ") and f"sketch/sketch.ino:{hit['line']}" in c["text"], c["text"]


def test_headless_runner(tmp_path):
    """./espsim.sh run: exit 0 when every --expect is seen, 1 on a timeout or a crash (printed decoded), 2 when the
    build fails; a JUnit report for CI."""
    import subprocess
    ws = Workspace(headless=True)
    try:
        ws.new_project(str(tmp_path / "ok"), template="blink")
        ws.set_sim_config(hostfwd=[])
        ws.new_project(str(tmp_path / "boom"), template="blink")
        ws.set_sim_config(hostfwd=[])
        ws.write_file("sketch/sketch.ino", CRASH_SKETCH)
        ws.new_project(str(tmp_path / "bad"), template="blink")
        ws.write_file("sketch/sketch.ino", "void setup() { this is not C++ }\nvoid loop() {}\n")
    finally:
        ws.watcher.stop()
    sh = str(paths.ROOT / "espsim.sh")

    def run(*args):
        r = subprocess.run([sh, "run", *args], capture_output=True, text=True, timeout=600, stdin=subprocess.DEVNULL)
        return r.returncode, r.stdout, r.stderr

    junit = tmp_path / "report.xml"
    code, out, err = run(str(tmp_path / "ok"), "--expect", "blink ready", "--timeout", "10", "--junit", str(junit))
    assert code == 0 and "blink ready" in out and "PASS" in err, (code, err[-800:])
    assert 'failures="0"' in junit.read_text()
    code, _, err = run(str(tmp_path / "ok"), "--expect", "never printed", "--timeout", "2", "-q")
    assert code == 1 and "never seen: never printed" in err, (code, err[-800:])
    code, _, err = run(str(tmp_path / "boom"), "--timeout", "10", "-q")
    assert code == 1 and "crash: Store" in err and "sketch.ino" in err, (code, err[-1500:])
    code, _, err = run(str(tmp_path / "bad"), "-q")
    assert code == 2 and "error" in err and "build failed" in err, (code, err[-800:])


FAULT_SKETCH = r'''
#include <WiFi.h>
#include <WebServer.h>
#include "esp_system.h"
WebServer server(80);
void setup() {
  Serial.begin(115200);
  Serial.printf("boot reason=%d\n", (int)esp_reset_reason());
  WiFi.begin("espsim-home", "espsim-pass");
  while (WiFi.status() != WL_CONNECTED) delay(100);
  server.on("/", []() { server.send(200, "text/plain", "hello"); });
  server.begin();
  Serial.println("online");
}
void loop() {
  server.handleClient();
  static uint32_t last = 0;
  if (millis() - last > 500) { last = millis(); Serial.printf("rssi=%d\n", WiFi.RSSI()); }
  delay(2);
}
'''


def test_wifi_conditions_and_brownout(ws, tmp_path):
    """Faults: a weak Wi-Fi signal shows in WiFi.RSSI(); 100 % packet loss stops HTTP to the board, 0 % brings it
    back; a brown-out prints the detector's message and the board reboots with ESP_RST_BROWNOUT (9)."""
    import socket, urllib.request
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]
    ws.new_project(str(tmp_path / "faults"), template="blink")
    ws.set_sim_config(wifi=[{"ssid": "espsim-home", "psk": "espsim-pass"}], hostfwd=[f"{port}:80"])
    ws.write_file("sketch/sketch.ino", FAULT_SKETCH)
    assert ws.build()["ok"]
    ws.start_sim()
    assert ws.wait_serial("online", 60, since=0)["found"], ws.serial_read(0)["text"][-800:]
    fwd = ws.session.opt.hostfwd[0].split(":")[0]

    def get(timeout):
        try:
            return urllib.request.urlopen(f"http://127.0.0.1:{fwd}/", timeout=timeout).read().decode()
        except Exception as e:
            return f"failed: {e}"

    assert get(20) == "hello"
    off = ws.sim_state()["serial_offset"]
    ws.wifi_conditions(-85, 0)
    assert ws.wait_serial(r"rssi=-85", 10, since=off)["found"], ws.serial_read(off)["text"][-300:]
    ws.wifi_conditions(None, 100)
    ws.run_for(0.3)                                  # the engine takes it between two slices
    assert get(4).startswith("failed"), "a request got through 100 % packet loss"
    ws.wifi_conditions(None, 0)
    ws.run_for(0.3)
    assert get(30) == "hello"
    off = ws.sim_state()["serial_offset"]
    ws.brownout()
    assert ws.wait_serial("Brownout detector was triggered", 10, since=off)["found"]
    assert ws.wait_serial(r"boot reason=9\b", 30, since=off)["found"], ws.serial_read(off)["text"][-800:]


def test_two_boards_over_uart(tmp_path):
    """examples/two_boards: a sensor board sends its knob over UART1 to a display board (a system of two engines);
    turning the knob on one shows on the other's OLED."""
    import shutil
    from espsim.system import System
    root = tmp_path / "two_boards"
    shutil.copytree(paths.ROOT / "examples" / "two_boards", root, ignore=shutil.ignore_patterns("build", ".espsim"))
    s = System(root)
    try:
        s.start()
        disp, sens = s.ws["display"], s.ws["sensor"]
        assert disp.wait_serial(r"shows \d+", 30, since=0)["found"], disp.serial_read(0)["text"][-500:]
        off = disp.sim_state()["serial_offset"]
        sens.set_voltage("knob", 3.0)                     # about 3400 of 4095 (the ADC flattens near the top)
        r = disp.wait_serial(r"shows (3[2-9]\d\d|40\d\d)", 15, since=off)
        assert r["found"], disp.serial_read(off)["text"][-500:]
        disp.run_for(0.3)
        import numpy as np
        lit = int((np.asarray(disp.display_image("oled"))[:, :, 0] > 128).sum())
        assert lit > 600, lit                             # the bar is nearly full
        assert s.bytes_carried > 0
    finally:
        s.stop()


def test_espnow_between_boards(tmp_path):
    """examples/espnow: ESP-NOW with no Wi-Fi network; the remote's button press reaches the lamp board, whose LED
    toggles; each board gets its own MAC address."""
    import shutil
    from espsim.system import System
    root = tmp_path / "espnow"
    shutil.copytree(paths.ROOT / "examples" / "espnow", root, ignore=shutil.ignore_patterns("build", ".espsim"))
    s = System(root)
    try:
        s.start()
        remote, lamp = s.ws["remote"], s.ws["lamp"]
        assert remote.wait_serial("remote ready", 30, since=0)["found"], remote.serial_read(0)["text"][-500:]
        assert lamp.wait_serial("lamp ready", 30, since=0)["found"], lamp.serial_read(0)["text"][-500:]
        off = lamp.sim_state()["serial_offset"]
        remote.press("btn", ms=120)
        assert lamp.wait_serial("lamp on", 10, since=off)["found"], lamp.serial_read(off)["text"][-300:]
        lamp.run_for(0.1)
        assert lamp.sim_state()["parts"]["lamp"]["on"]
        remote.run_for(0.3)                               # the first press (120 ms) is released before the next
        remote.press("btn", ms=120)
        assert lamp.wait_serial("lamp off", 10, since=off)["found"]
        assert s.frames_carried >= 2
        assert System.mac_for("remote") != System.mac_for("lamp")
    finally:
        s.stop()


def test_wifi_network_between_boards(tmp_path):
    """examples/wifi_lan: two boards on one Wi-Fi network, each with its own address; the client finds the server by
    its UDP broadcast and calls its web page over TCP; the server sees the client's address; the LED follows."""
    import shutil
    from espsim.system import System
    root = tmp_path / "wifi_lan"
    shutil.copytree(paths.ROOT / "examples" / "wifi_lan", root, ignore=shutil.ignore_patterns("build", ".espsim"))
    s = System(root)
    assert (s.ip_for("server"), s.ip_for("client")) == ("10.0.2.15", "10.0.2.16")
    try:
        s.start()
        srv, cli = s.ws["server"], s.ws["client"]
        assert srv.wait_serial(r"server at 10\.0\.2\.15", 60, since=0)["found"], srv.serial_read(0)["text"][-500:]
        assert cli.wait_serial(r"found the server at 10\.0\.2\.15", 60, since=0)["found"], cli.serial_read(0)["text"][-500:]
        cli.press("btn", ms=150)
        assert cli.wait_serial(r"GET /toggle -> 200 on", 30, since=0)["found"], cli.serial_read(0)["text"][-500:]
        assert srv.wait_serial(r"toggled by 10\.0\.2\.16: on", 10, since=0)["found"]
        srv.run_for(0.1)
        assert srv.sim_state()["parts"]["lamp"]["on"]
        assert s.packets_carried >= 4
    finally:
        s.stop()


def test_system_wifi_link_is_checked(tmp_path):
    """A Wi-Fi link names known boards, two or more, and a board is on one shared network at most."""
    import json, shutil
    from espsim.system import System, SystemError_
    root = tmp_path / "w"
    shutil.copytree(paths.ROOT / "examples" / "wifi_lan", root, ignore=shutil.ignore_patterns("build", ".espsim"))
    data = json.loads((root / "system.json").read_text())
    for links in ([{"wifi": ["server"]}], [{"wifi": ["server", "nobody"]}],
                  [{"wifi": ["server", "client"]}, {"wifi": ["client", "server"]}]):
        (root / "system.json").write_text(json.dumps({**data, "links": links}))
        with pytest.raises(SystemError_):
            System(root)


DEBUG_SKETCH = r'''struct Reading { int raw; float volts; };
volatile int counter = 0;
Reading last;

int __attribute__((noinline)) scale(int v) {
  int doubled = v * 2;
  return doubled + 1;
}

void __attribute__((noinline)) bumpCounter(int by) {
  int next = counter + by;
  last.raw = next;
  last.volts = next * 0.5f;
  last.raw = scale(next);
  counter = next;
}

void setup() { Serial.begin(115200); }
void loop() { bumpCounter(3); delay(50); }
'''


def _wait_stop(q, t=30):
    import queue, time
    end = time.time() + t
    while time.time() < end:
        try:
            k, v = q.get(timeout=max(0.05, end - time.time()))
        except queue.Empty:
            break
        if k == "stopped":
            return v
    raise AssertionError("the debugger did not stop")


def test_debugger_session(ws, tmp_path):
    """The in-app debugger (GDB/MI on espSim's GDB server, an -Og debug build): a breakpoint by file and line, the
    call stack, arguments and locals, step over / into / out, a struct expression, a watchpoint, pause while running,
    and changing a variable held in a register."""
    import queue, time
    from espsim.debugger import Debugger
    ws.new_project(str(tmp_path / "dbg"), template="blink")
    ws.set_sim_config(hostfwd=[], gdb=True)
    ws.write_file("sketch/sketch.ino", DEBUG_SKETCH)
    assert ws.build()["ok"]
    ws.start_sim()
    time.sleep(1)
    g = ws.start_gdb(0)
    q = queue.Queue()
    d = Debugger(g["gdb"], g["elf"], g["port"], on_event=lambda k, v: q.put((k, v)), source_map=g.get("source_map"),
                 rom_elf=g.get("rom_elf"))
    try:
        d.start()
        assert _wait_stop(q)["reason"] == "attached"
        sk = str((tmp_path / "dbg" / "sketch" / "sketch.ino").resolve())
        assert d.set_breakpoint(sk, 11)["line"] == 11
        d.cont()
        st = _wait_stop(q)
        assert (st["reason"], st["line"], st["func"]) == ("breakpoint-hit", 11, "bumpCounter"), st
        assert [f["func"] for f in d.stack()][:2] == ["bumpCounter", "loop"]
        assert {"name": "by", "type": "int", "value": "3", "arg": True} in d.variables()
        d.step_over()
        assert _wait_stop(q)["line"] == 12
        d.step_over(); _wait_stop(q); d.step_over()
        st = _wait_stop(q)
        assert st["line"] == 14 and any(v["name"] == "next" and v["value"].lstrip("-").isdigit() for v in d.variables())
        d.step_into()
        assert _wait_stop(q)["func"] == "scale"
        d.step_out()
        st = _wait_stop(q)
        assert (st["func"], st["reason"]) == ("bumpCounter", "function-finished")
        assert d.evaluate("last").startswith("{raw = ")
        d.clear_breakpoint(sk, 11)
        d.watch("counter")
        d.cont()
        st = _wait_stop(q)
        assert (st["reason"], st["line"]) == ("watchpoint-trigger", 16), st
        d.cmd("-break-delete")
        d.cont()
        time.sleep(1)
        assert d.state == "running"
        d.interrupt()
        _wait_stop(q)
        d.set_breakpoint(sk, 11)
        d.cont()
        _wait_stop(q)
        assert d.set_variable("by", "7") == "7"                     # an argument, in a register
        assert d.set_variable("counter", "1000") == "1000"           # a global, in memory
    finally:
        d.close()


def test_debugger_in_the_app(tmp_path, monkeypatch):
    """Debug > Start debugging: the breakpoint set in the editor's margin stops the firmware (from setup on), the
    editor marks the line, the Debug tab shows the stack and variables; F10 steps; Stop debugging leaves debug mode."""
    import os, time
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("ESPSIM_STATE_DIR", str(tmp_path / "state"))
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    from espsim.gui.mainwindow import MainWindow
    from espsim.project import Project
    p = Project.create(tmp_path / "dbgapp", template="blink")
    (p.sketch_main()).write_text(DEBUG_SKETCH)
    w = MainWindow(serve_agents=False)

    def until(cond, sec):
        end = time.time() + sec
        while time.time() < end:
            app.processEvents()
            time.sleep(0.01)
            if cond():
                return True
        return False
    try:
        w.open_project(str(p.root))
        w.ws.set_sim_config(hostfwd=[])
        ed = w.editors.open(p.sketch_main())
        ed.toggle_breakpoint(11)
        w.start_debugging()
        assert until(lambda: w.dbg is not None and w.dbg.state == "stopped" and ed.exec_line == 11, 300), w.debug_view.status.text()
        assert "bumpCounter" in w.debug_view.stack.item(0).text()
        assert any(w.debug_view.vars.item(r, 0).text().startswith("by") for r in range(w.debug_view.vars.rowCount()))
        assert not w.a_pause.isEnabled()                          # the debugger holds the chip
        w.a_dbg_over.trigger()
        assert until(lambda: w.dbg.state == "stopped" and ed.exec_line == 12, 30)
        w.ws.stop_sim()                                       # the simulation's own Stop ends debugging too
        assert until(lambda: w.dbg is None, 30) and ed.exec_line is None
        assert not w.ws.project.data["sim"].get("gdb") and w.a_dbg_start.isEnabled()
    finally:
        if w.dbg is not None:
            w.stop_debugging()
        w.ws.watcher.stop()
        w.close()


def test_debugger_steps_over_rom_code_on_the_c3(ws, tmp_path):
    """On the C3 (no FPU) a float multiply calls a routine in the chip's ROM: with the ROM's symbols loaded, step over
    goes on to the next line instead of stopping in the ROM ("Cannot find bounds of current function")."""
    import queue, time
    from espsim.debugger import Debugger
    ws.new_project(str(tmp_path / "c3dbg"), board="esp32c3-devkitm-1", template="blink")
    ws.set_sim_config(hostfwd=[], gdb=True)
    ws.write_file("sketch/sketch.ino", DEBUG_SKETCH)
    assert ws.build()["ok"]
    ws.start_sim()
    time.sleep(1)
    g = ws.start_gdb(0)
    assert g["rom_elf"] and g["rom_elf"].endswith("esp32c3_rev3_rom.elf")
    q = queue.Queue()
    d = Debugger(g["gdb"], g["elf"], g["port"], on_event=lambda k, v: q.put((k, v)), rom_elf=g["rom_elf"])
    try:
        d.start()
        _wait_stop(q)
        d.set_breakpoint(str((tmp_path / "c3dbg" / "sketch" / "sketch.ino").resolve()), 13)    # last.volts = next * 0.5f
        d.cont()
        assert _wait_stop(q)["line"] == 13
        d.step_over()
        st = _wait_stop(q)
        assert (st["func"], st["line"]) == ("bumpCounter", 14), st
    finally:
        d.close()


def test_espos_link_screen_and_keys(tmp_path):
    """espOS's PC link (sketch/link.cpp, tools/espos-link.py): the hello, the whole screen as the display shows it,
    keys typed through the link (FN included) reaching the shell, a key pressed on the device echoed back, and the
    link ending without heartbeats."""
    import importlib.util, io, shutil, time, base64
    src = paths.ROOT / "examples" / "espos"
    if not (src / "sketch" / "link.cpp").exists():
        pytest.skip("espOS (with link.cpp) is not checked out")
    spec = importlib.util.spec_from_file_location("espos_link", src / "tools" / "espos-link.py")
    L = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(L)
    from espsim.service import Workspace
    root = tmp_path / "espos"
    shutil.copytree(src, root, ignore=shutil.ignore_patterns("build", ".espsim", "hardware", "docs", ".git"))
    w = Workspace(headless=True)
    try:
        w.open_project(str(root))
        w.set_sim_config(hostfwd=[])
        assert w.build()["ok"]
        w.start_sim()
        assert w.wait_serial("espOS ready", timeout=90)["found"]
        w.wait_serial("gps: clock set", timeout=20)       # (the boot's last lines: none may scroll the screen between the pictures)
        w.run_for(1)
        parser, msgs, text = L.Parser(), [], []

        def on(kind, v):
            if kind == "uart_raw" and v["src"] == "uart0":
                for m in parser.feed(v["bytes"]):
                    (text.append(m[1]) if m[0] == "text" else msgs.append(m))
        w.session.add_listener(on)
        send = lambda m: w.session.uart_input("uart0", bytes([L.RS]) + m.encode() + b"\n")

        def until(cond, sec):
            end = time.time() + sec
            while time.time() < end:
                if cond():
                    return True
                time.sleep(0.05)
            return False
        send("H 2000000")
        assert until(lambda: any(m[0] == "hello" for m in msgs), 10)
        W, H = next(m for m in msgs if m[0] == "hello")[1:3]
        send("S")
        assert until(lambda: sum(m[2] for m in msgs if m[0] == "rows") >= H, 15)
        fb = bytearray(W * H * 2)
        for m in msgs:
            if m[0] == "rows":
                L.decode_rows(fb, W, m[1], m[2], m[3])
        from PIL import Image
        shot = w.screenshot("tft")
        img = Image.open(io.BytesIO(base64.b64decode(shot["png_base64"]))).convert("RGB")
        differ = 0
        for y in range(0, H, 9):
            for x in range(0, W, 9):
                v = fb[(y * W + x) * 2] | fb[(y * W + x) * 2 + 1] << 8
                R, G, B = img.getpixel((x, y))
                differ += abs(((v >> 11) << 3) - R) > 16 or abs((((v >> 5) & 63) << 2) - G) > 16 or abs(((v & 31) << 3) - B) > 16
        assert differ <= 5, differ                       # (the clock may tick between the two pictures)
        n0 = len("".join(text))
        for k in ["e", "c", "h", "o", " ", "o", "k"]:
            send("K " + k)
        send("F z")                                      # FN + z = {
        send("K ENTER")
        assert until(lambda: "ok{" in "".join(text)[n0:], 5), "".join(text)[n0:][-200:]
        # the clipboard both ways: the PC's (line ends escaped) here, typed by FN+TAB; espOS's to the PC
        n0 = len("".join(text))
        send("X two\\nlines")
        for k in ["e", "c", "h", "o", " "]:
            send("K " + k)
        send("F TAB")
        time.sleep(1.0)
        send("K ENTER")
        assert until(lambda: "\ntwo lines" in "".join(text)[n0:], 5), "".join(text)[n0:][-200:]
        n_msgs = len(msgs)
        for k in ["c", "l", "i", "p", " ", "a", "b", "c", "ENTER"]:
            send("K " + k)
        assert until(lambda: ("clip", "abc") in msgs[n_msgs:], 5)
        # sync: a file to a new folder, in 8 KB pieces each acknowledged, checked by CRC32; a damaged one refused
        import zlib
        data = bytes((i * 7 + i // 300) % 256 for i in range(20000))
        n_msgs = len(msgs)
        send(f"W {len(data)} /sd/synced/deep/file.bin")
        for k in range(0, len(data), 8192):
            n_acks = sum(1 for m in msgs if m[0] == "ack")
            send("D " + base64.b64encode(data[k:k + 8192]).decode())
            assert until(lambda: sum(1 for m in msgs if m[0] == "ack") > n_acks, 10), "no ack for a piece"
        send(f"E {zlib.crc32(data) & 0xFFFFFFFF:08x}")
        assert until(lambda: ("wrote", "ok /sd/synced/deep/file.bin") in msgs[n_msgs:], 10), msgs[n_msgs:][-3:]
        send("L /sd/synced")
        assert until(lambda: any(m[0] == "list" for m in msgs[n_msgs:]), 10)
        listing = [m[1] for m in msgs[n_msgs:] if m[0] == "list"][-1]
        assert f"/sd/synced/deep/file.bin\t{len(data)}\t{zlib.crc32(data) & 0xFFFFFFFF:08x}" in listing, listing
        n_msgs = len(msgs)
        send("W 3 /sd/synced/deep/file.bin")
        send("D " + base64.b64encode(b"xyz").decode())
        send("E 00000000")                                             # the wrong CRC: the old file stays
        assert until(lambda: any(m[0] == "wrote" and m[1].startswith("error") for m in msgs[n_msgs:]), 10)
        n_msgs = len(msgs)
        send("P")
        w.press_key("kbd_left", "q")
        assert until(lambda: ("key", "q") in msgs[n_msgs:], 5)
        n0 = len("".join(text))
        assert until(lambda: "link: the PC stopped answering" in "".join(text)[n0:], 9)
    finally:
        w.stop_sim()
        w.watcher.stop()


def test_profiler_finds_the_busy_function(ws, tmp_path):
    """The profiler (set_sim_config(profile=True)): the function that burns the CPU comes out on top; reset starts
    counting again; without the profiler the request says how to turn it on."""
    from espsim.service import WorkspaceError
    ws.new_project(str(tmp_path / "prof"), template="blink")
    ws.set_sim_config(hostfwd=[])
    ws.write_file("sketch/sketch.ino", r'''
volatile uint32_t sink;
void __attribute__((noinline)) busyWork() { for (uint32_t i = 0; i < 200000; i++) sink += i * 7; }
void setup() { Serial.begin(115200); Serial.println("profiling"); }
void loop() { busyWork(); delay(1); }
''')
    assert ws.build()["ok"]
    ws.start_sim()
    ws.run_for(1.0)
    with pytest.raises(WorkspaceError):
        ws.profile()
    ws.stop_sim()
    ws.set_sim_config(profile=True)
    ws.start_sim()
    ws.run_for(2.0)
    p = ws.profile()
    top = p["functions"][0]
    assert top["function"].startswith("busyWork") and top["percent"] > 50, p["functions"][:5]
    assert p["total_instructions"] > 1_000_000
    ws.profile(reset=True)
    assert ws.profile()["total_instructions"] < p["total_instructions"]


def test_system_tools_for_agents(tmp_path):
    """MCP: start_system, on_board and stop_system drive a system of boards."""
    import json, shutil
    from espsim import mcp_server as M
    root = tmp_path / "espnow"
    shutil.copytree(paths.ROOT / "examples" / "espnow", root, ignore=shutil.ignore_patterns("build", ".espsim"))
    try:
        started = json.loads(M.start_system(str(root)))
        assert set(started["boards"]) == {"remote", "lamp"} and started["espnow_groups"] == [["remote", "lamp"]]
        for board, ready in (("remote", "remote ready"), ("lamp", "lamp ready")):
            r = json.loads(M.on_board(board, "wait_serial", {"pattern": ready, "timeout": 30, "since": 0}))
            assert r["result"]["found"], r
        M.on_board("remote", "press", {"part": "btn", "ms": 120})
        r = json.loads(M.on_board("lamp", "wait_serial", {"pattern": "lamp on", "timeout": 10, "since": 0}))
        assert r["result"]["found"] and r["links"]["espnow_frames"] >= 1, r
        with pytest.raises(Exception):
            M.on_board("lamp", "open_project", {"path": "/"})
    finally:
        M.stop_system()


COVERAGE_SKETCH = r'''volatile int counter = 0;
void __attribute__((noinline)) handle(int v) {
  if (v >= 0) {
    counter += v;
  } else {
    Serial.println("negative");                            // a call: the compiler can't make this branch-free
  }
}
void setup() { Serial.begin(115200); }
void loop() { handle(5); delay(10); }
'''


def test_line_coverage(ws, tmp_path):
    """Line coverage from the profiler: the branch that runs is marked with its runs, the one that never runs is
    listed as code that never ran."""
    ws.new_project(str(tmp_path / "cov"), template="blink")
    ws.set_sim_config(hostfwd=[], profile=True)
    ws.write_file("sketch/sketch.ino", COVERAGE_SKETCH)
    assert ws.build()["ok"]
    ws.start_sim()
    ws.run_for(1.0)
    c = ws.coverage()
    sk = next(f for f in c["ran"] if f.endswith("sketch.ino"))
    ran, never = c["ran"][sk], c["never"].get(sk, [])
    assert str(tmp_path) in sk                                 # this project's file
    assert 4 in ran and ran[4] > 10, ran                       # counter += v, every loop
    assert 6 in never and 6 not in ran, (ran, never)          # the println, never
    assert 10 in ran                                           # loop()


GDB_SKETCH = '''volatile int counter = 0;
void __attribute__((noinline)) bumpCounter(int by) {
  counter += by;
}
void setup() { Serial.begin(115200); Serial.println("gdb test"); }
void loop() { bumpCounter(3); delay(100); }
'''


@pytest.mark.parametrize("board", ["esp32s3-devkitc-1", "esp32c3-devkitm-1"])
def test_gdb_server(ws, tmp_path, board):
    """The toolchain's GDB against espSim's GDB server: a breakpoint stops in the sketch, the backtrace reaches loop(),
    variables read, continue runs to the next hit (the counter grew), detach leaves the simulation running."""
    import subprocess
    ws.new_project(str(tmp_path / "gdb"), template="blink")
    ws.set_board(board)
    ws.set_sim_config(hostfwd=[], gdb=True)
    ws.write_file("sketch/sketch.ino", GDB_SKETCH)
    assert ws.build()["ok"]
    ws.start_sim()
    assert ws.wait_serial("gdb test", 30, since=0)["found"]
    g = ws.start_gdb(0)
    if not g["gdb"]:
        pytest.skip("no GDB in the toolchain")
    script = ["target remote :%d" % g["port"], "break bumpCounter", "continue", "bt", "print counter", "print by",
              "continue", "print counter", "delete", "detach"]
    r = subprocess.run([g["gdb"], "-batch", "-nx", g["elf"]] + sum((["-ex", c] for c in script), []),
                       capture_output=True, text=True, timeout=300, stdin=subprocess.DEVNULL)
    out = r.stdout
    assert "Breakpoint 1, bumpCounter" in out and "sketch.ino:3" in out, out[-1500:]
    assert re.search(r"#1 .* in loop \(\) at .*sketch\.ino:6", out), out[-1500:]
    values = [int(v) for v in re.findall(r"^\$\d+ = (\d+)$", out, re.M)]
    assert len(values) == 3 and values[1] == 3 and values[2] == values[0] + 3, values
    ws.run_for(0.3)
    assert ws.session.running
    # a watchpoint stops where the variable is written; set var writes memory
    script = ["target remote :%d" % g["port"], "set var counter = 1000", "print counter", "watch counter", "continue",
              "print counter", "delete", "detach"]
    r = subprocess.run([g["gdb"], "-batch", "-nx", g["elf"]] + sum((["-ex", c] for c in script), []),
                       capture_output=True, text=True, timeout=300, stdin=subprocess.DEVNULL)
    out = r.stdout
    assert re.search(r"^\$1 = 1000$", out, re.M), out[-1500:]
    assert "watchpoint" in out.lower() and "New value = 1003" in out, out[-1500:]
    assert re.search(r"^\$2 = 1003$", out, re.M), out[-1500:]


def test_setup_vscode(ws, tmp_path):
    """Set up VS Code: launch.json (espSim's GDB server), c_cpp_properties.json (the build's compilation database,
    made without compiling when the firmware came from the cache) and tasks.json; the user's own entries stay."""
    import json
    ws.new_project(str(tmp_path / "vsc"), template="blink")
    assert ws.build()["ok"]
    vs = tmp_path / "vsc" / ".vscode"
    vs.mkdir()
    (vs / "launch.json").write_text(json.dumps({"version": "0.2.0", "configurations": [{"name": "mine"}]}))
    ws.setup_vscode()
    ws.setup_vscode()                                     # again: replaced, not doubled
    launch = json.loads((vs / "launch.json").read_text())["configurations"]
    assert [c["name"] for c in launch] == ["mine", "espSim (GDB)"]
    assert launch[1]["miDebuggerServerAddress"] == "localhost:3333" and launch[1]["program"].endswith(".elf")
    cpp = json.loads((vs / "c_cpp_properties.json").read_text())["configurations"]
    cc = json.loads(Path(cpp[0]["compileCommands"]).read_text())
    assert any(e["file"].endswith("sketch.ino.cpp") for e in cc)
    assert json.loads((vs / "tasks.json").read_text())["tasks"][0]["label"] == "espSim: run headless"


LIGHT_SLEEP_SKETCH = r'''#include "esp_sleep.h"
void setup() { Serial.begin(115200); delay(100); pinMode(4, INPUT_PULLUP); Serial.println("start"); }
void loop() {
  static int round = 0;
  uint32_t t0 = millis();
  if (++round <= 2) esp_sleep_enable_timer_wakeup(500000);           // rounds 1-2: the timer
  else { esp_sleep_disable_wakeup_source(ESP_SLEEP_WAKEUP_TIMER);     // then: the button on GPIO 4 only
         esp_sleep_enable_ext0_wakeup(GPIO_NUM_4, 0); }
  esp_light_sleep_start();
  Serial.printf("woke cause=%d after %lu ms\n", (int)esp_sleep_get_wakeup_cause(), (unsigned long)(millis() - t0));
  delay(50);
}
'''


def test_light_sleep(ws, tmp_path):
    """Light sleep sleeps: a timer wake after its 500 ms (millis() counts them once: the system timer is stopped while
    asleep and ESP-IDF adds the RTC's measure), and an ext0 wake only when the button is pressed."""
    ws.new_project(str(tmp_path / "ls"), template="blink")
    for q in list(ws.project.parts):
        ws.remove_part(q["id"])
    ws.add_part("button", id="btn", pins={"io": 4})
    ws.set_sim_config(hostfwd=[])
    ws.write_file("sketch/sketch.ino", LIGHT_SLEEP_SKETCH)
    assert ws.build()["ok"]
    ws.start_sim()
    r = ws.wait_serial(r"woke cause=(\d+) after (\d+) ms", 10, since=0)
    assert r["found"] and r["groups"][0] == "4" and 480 <= int(r["groups"][1]) <= 560, r
    t_wake = ws.sim_state()["sim_time"]
    assert t_wake >= 0.55, t_wake                         # it really slept
    off = ws.sim_state()["serial_offset"]
    ws.run_for(2.0)                                       # round 3: asleep until the button
    assert "cause=2" not in ws.serial_read(off)["text"]
    ws.press("btn", ms=100)
    assert ws.wait_serial(r"woke cause=2 ", 5, since=off)["found"], ws.serial_read(off)["text"][-300:]


GPIO_WAKE_SKETCH = r'''#include "esp_sleep.h"
#include "driver/gpio.h"
void setup() {
  Serial.begin(115200); delay(100);
  pinMode(5, INPUT_PULLUP);
  gpio_wakeup_enable(GPIO_NUM_5, GPIO_INTR_LOW_LEVEL);      // the button pulls it low
  esp_sleep_enable_gpio_wakeup();
  Serial.println("sleeping");
}
void loop() {
  esp_light_sleep_start();
  Serial.printf("woke cause=%d\n", (int)esp_sleep_get_wakeup_cause());
  while (digitalRead(5) == LOW) delay(10);                   // wait for the release
  delay(20);
}
'''


def test_light_sleep_gpio_wake(ws, tmp_path):
    """Light sleep with GPIO wake (gpio_wakeup_enable + esp_sleep_enable_gpio_wakeup): asleep until the button."""
    ws.new_project(str(tmp_path / "gw"), template="blink")
    for q in list(ws.project.parts):
        ws.remove_part(q["id"])
    ws.add_part("button", id="btn", pins={"io": 5})
    ws.set_sim_config(hostfwd=[])
    ws.write_file("sketch/sketch.ino", GPIO_WAKE_SKETCH)
    assert ws.build()["ok"]
    ws.start_sim()
    assert ws.wait_serial("sleeping", 10, since=0)["found"]
    ws.run_for(1.5)
    assert "woke" not in ws.serial_read(0)["text"]
    assert int((ws.sim_state()["stat"] or {}).get("sleep") or 0) == 1      # the status says light sleep
    ws.press("btn", ms=100)
    assert ws.wait_serial(r"woke cause=7", 5, since=0)["found"], ws.serial_read(0)["text"][-300:]


def test_energy_meter_counts_sleep(ws, tmp_path):
    """The energy meter integrates the current over time: a sketch that light-sleeps most of the time averages far
    below an awake chip, and the time in each state adds up."""
    ws.new_project(str(tmp_path / "en"), template="blink")
    for q in list(ws.project.parts):
        ws.remove_part(q["id"])
    ws.set_sim_config(hostfwd=[])
    ws.write_file("sketch/sketch.ino", r'''#include "esp_sleep.h"
void setup() { Serial.begin(115200); }
void loop() { esp_sleep_enable_timer_wakeup(200000); esp_light_sleep_start(); delay(5); }
''')
    assert ws.build()["ok"]
    ws.start_sim()
    ws.run_for(3.0)
    e = ws.energy()
    assert e["seconds"] > 2.5 and e["by_state"].get("light_sleep", 0) > 0.6 * e["seconds"], e
    assert e["average_ma"] < 20, e                        # an awake S3 alone is about 45 mA
    ws.energy(reset=True)
    assert ws.energy()["seconds"] < 0.5


def test_espos_idle_light_sleep(ws, tmp_path):
    """espOS's "sleep" setting: idle with the screen off, it light-sleeps (the energy meter sees it); a key wakes it at
    once and turns the screen on."""
    import shutil
    proj = tmp_path / "espos"
    shutil.copytree(paths.ROOT / "examples" / "espos", proj, ignore=shutil.ignore_patterns("build", ".espsim", "sd"))
    ws.open_project(str(proj))
    ws.set_sim_config(hostfwd=[])
    ws.start_sim()
    assert ws.wait_serial("espOS ready", 90, since=0)["found"]
    for c in ("config screen_off 1", "config sleep 2"):
        ws.serial_send(c)
        ws.run_for(0.3)
    ws.run_for(3)
    ws.energy(reset=True)
    ws.run_for(3)
    e = ws.energy()
    assert e["by_state"].get("light_sleep", 0) > 0.5 * e["seconds"], e
    assert ws.sim_state()["parts"]["tft"]["backlight"] is False
    ws.type_text("t")
    ws.run_for(0.3)
    assert ws.sim_state()["parts"]["tft"]["backlight"] is True
    ws.run_for(4)                                         # asleep again; a command on the serial console wakes it
    assert int((ws.sim_state()["stat"] or {}).get("sleep") or 0) == 1
    off = ws.sim_state()["serial_offset"]
    ws.serial_send("echo awake")
    assert ws.wait_serial(r"\nawake", 0.5, since=off)["found"], ws.serial_read(off)["text"][-300:]


def test_light_sleep_uart_wake(ws, tmp_path):
    """Light sleep with only UART0 wake: asleep until a byte arrives on the serial console."""
    ws.new_project(str(tmp_path / "uw"), template="blink")
    ws.set_sim_config(hostfwd=[])
    ws.write_file("sketch/sketch.ino", r'''#include "esp_sleep.h"
#include "driver/uart.h"
void setup() { Serial.begin(115200); delay(100); Serial.println("sleeping"); Serial.flush(); }
void loop() {
  uart_set_wakeup_threshold(UART_NUM_0, 3);
  esp_sleep_enable_uart_wakeup(0);
  esp_light_sleep_start();
  Serial.printf("woke cause=%d\n", (int)esp_sleep_get_wakeup_cause());
  Serial.flush();
  while (Serial.available()) Serial.read();
}
''')
    assert ws.build()["ok"]
    ws.start_sim()
    assert ws.wait_serial("sleeping", 10, since=0)["found"]
    ws.run_for(1.5)
    assert "woke" not in ws.serial_read(0)["text"]
    ws.serial_send("hello")
    assert ws.wait_serial(r"woke cause=8", 3, since=0)["found"], ws.serial_read(0)["text"][-300:]


def test_low_power_example(tmp_path):
    """examples/low_power: the sensor node sleeps most of the time; the energy meter shows a low average and a long
    battery life."""
    import shutil
    proj = tmp_path / "low_power"
    shutil.copytree(paths.ROOT / "examples" / "low_power", proj, ignore=shutil.ignore_patterns("build", ".espsim"))
    w = Workspace(headless=True)
    try:
        w.open_project(str(proj))
        w.start_sim()
        assert w.wait_serial(r"#2 +\d+\.\d+ C", 15, since=0)["found"], w.serial_read(0)["text"][-400:]
        w.run_for(4)
        e = w.energy()
        assert e["by_state"].get("light_sleep", 0) > 0.8 * e["seconds"] and e["average_ma"] < 10, e
        assert e["battery_hours_at_average"] > 50, e
    finally:
        w.stop_sim()
        w.watcher.stop()


def test_espos_store_server(ws, tmp_path):
    """The store app against the app store server (tools/appstore): browse with grades, read an app's security
    report, install, decline a grade-E app at the warning, publish one of the card's apps as this device."""
    import shutil
    import sys as _sys
    import threading
    import urllib.request
    from http.server import ThreadingHTTPServer
    _sys.path.insert(0, str(paths.ROOT / "examples" / "espos" / "tools" / "appstore"))
    import appstore
    store = appstore.Store(tmp_path / "store", appstore.BUILTIN)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), appstore.make_handler(store, ""))
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    def up(name, ver, src):
        r = urllib.request.Request(f"http://127.0.0.1:{port}/api/upload?name={name}&version={ver}", data=src.encode(),
                                   headers={"X-Device-Id": "esp-other0001", "X-Device-Key": "c" * 32}, method="POST")
        return urllib.request.urlopen(r).read().decode()
    assert up("greet", "1.2", "-- greet: says hello\nprint('hello from the store')\n").startswith("ok\t100\tA")
    assert up("grabber", "0.1", "-- grabber: x\nlocal t = ui.read_file('/flash/wifi.cfg')\nhttp.post('http://x/', t)\nhid.type(t)\n").startswith("ok\t")
    proj = tmp_path / "espos"
    shutil.copytree(paths.ROOT / "examples" / "espos", proj, ignore=shutil.ignore_patterns("build", ".espsim", "sd"))
    (proj / "sd_seed" / "apps" / "mytool.lua").write_text("-- mytool: my own tool\nprint('mine')\n")
    try:
        ws.open_project(str(proj))
        ws.set_sim_config(hostfwd=[])
        ws.start_sim()
        assert ws.wait_serial("espOS ready", 120, since=0)["found"]

        def run(line, want, t=20):
            off = ws.sim_state()["serial_offset"]
            ws.serial_send(line)
            assert ws.wait_serial(want, t, since=off)["found"], (line, ws.serial_read(off)["text"][-300:])
            return ws.serial_read(off)["text"]
        run("wifi connect espsim-home espsim-pass", r"connected", 40)
        run(f"config app_index http://10.0.2.2:{port}", r"app_index")
        dev_id = run("lua print('ID', sys.id())", r"ID\t(esp-[0-9a-f]{12})").split("ID\t")[1][:16]

        def ty(t, s=1.0):
            ws.type_text(t)
            ws.run_for(s)
        ws.serial_send("run store")
        ws.run_for(8)
        ty("{DOWN}", 0.5)                      # grabber (E): the warning, declined
        ty("i", 2)
        ty("n", 2)
        ty("{UP}", 0.5)                        # greet: installed
        ty("i", 6)
        ty("{ESC}", 1.5)
        ty("p", 3)                             # publish: greet, mytool (espOS's own aren't offered)
        ty("{DOWN}", 0.5)
        ty("{ENTER}", 2)
        ty("{ENTER}", 8)                       # version 1.0 (selected)
        ty("{ESC}", 6)
        # a newer greet in the store: noted for the home screen when the list loads again; then rated from here
        assert up("greet", "1.3", "-- greet: says hello\n-- category: tools\nprint('hello again')\n").startswith("ok\t")
        ty("r", 6)
        ty("/", 1)
        ty("greet{ENTER}", 1.5)
        ty("{ENTER}", 5)                       # its page
        ty("r", 1.5)
        ty("{ENTER}", 1)                       # 5 stars
        ty("nice one{ENTER}", 6)
        ty("{ENTER}", 6)                       # (the thanks; the page again)
        ty("{ESC}", 2)
        ty("{ESC}", 2)
        run("cat /sd/apps/.updates", r"greet 1\.3")
        assert store.rating("greet") == (5.0, 1) and store.reviews("greet")[0][3] == "nice one"
        assert [r for r in store.list() if r[0] == "greet"][0][9] == "tools"
        run("cat /sd/apps/greet.lua", r"hello from the store")
        run("ls /sd/apps", r"greet\.lua")
        assert "grabber" not in run("ls /sd/apps", r"greet\.lua")
        apps = {r[0]: r for r in store.list()}
        assert "mytool" in apps and apps["mytool"][6] == dev_id and apps["mytool"][2] == "A"
        assert apps["greet"][4] == 1                    # one download
        assert "lua:" not in ws.serial_read(0)["text"]
    finally:
        srv.shutdown()


def test_espos_lab_cpu_view(ws, tmp_path):
    """lab's processor view: factorial.s goes through fetch/decode/execute/write/next to its end at full speed with
    the right answer, and a load is shown with its memory stage."""
    import shutil
    proj = tmp_path / "espos"
    shutil.copytree(paths.ROOT / "examples" / "espos", proj, ignore=shutil.ignore_patterns("build", ".espsim", "sd"))
    ws.open_project(str(proj))
    ws.set_sim_config(hostfwd=[])
    ws.start_sim()
    assert ws.wait_serial("espOS ready", 90, since=0)["found"]
    # the whole program at full speed, through the view (keys scripted: + to the top speed, then nothing)
    off = ws.sim_state()["serial_offset"]
    ws.serial_send(
        "lua local RV = require('rv32') local V = require('rv32view') local f = io.open('/sd/lab/factorial.s') "
        "local src = f:read('a') f:close() local out = {} local m = RV.machine(RV.assemble(src), {write = function(s) "
        "out[#out + 1] = s end}) local keys = {'+', '+', '+', '+'} key.wait = function() return table.remove(keys, 1) end "
        "ui = require('ui') ui.message = function(t, s) print('END', t, s) end V.show(m, 'test') "
        "print('OUT', table.concat(out), m.cycles)")
    assert ws.wait_serial(r"END\tProgram ended\texit code 0", 60, since=off)["found"], ws.serial_read(off)["text"][-400:]
    assert ws.wait_serial(r"OUT\t.*479001600", 10, since=off)["found"], ws.serial_read(off)["text"][-400:]
    # a load, stage by stage: its stages and the value it reads
    off = ws.sim_state()["serial_offset"]
    ws.serial_send(
        "lua local RV = require('rv32') local V = require('rv32view') "
        "local m = RV.machine(RV.assemble('.data\\nv: .word 42\\n.text\\nmain:\\nla t0, v\\nlw a0, 0(t0)\\nli a7, 10\\necall\\n'), {}) "
        "local keys = {' '} for i = 1, 40 do keys[#keys + 1] = 'RIGHT' end key.wait = function() return table.remove(keys, 1) or 'ESC' end "
        "ui = require('ui') ui.message = function() end V.show(m, 'load') print('A0', m.x[10], m.cycles)")
    assert ws.wait_serial(r"A0\t42\t", 60, since=off)["found"], ws.serial_read(off)["text"][-400:]
    assert "lua:" not in ws.serial_read(0)["text"]


def test_espos_app_permissions(ws, tmp_path):
    """App permissions: an undeclared use is refused with its name; a declared one is asked about at the first run
    (declined: the app doesn't start; allowed: kept, not asked again; revoked: asked again); the protected files need
    "system" (reading the Wi-Fi passwords, changing apps) while reading an app's code doesn't; the debug library is
    cut down without "debug"; code typed at the prompt has everything."""
    import shutil
    proj = tmp_path / "espos"
    shutil.copytree(paths.ROOT / "examples" / "espos", proj, ignore=shutil.ignore_patterns("build", ".espsim", "sd"))
    apps = proj / "sd_seed" / "apps"
    (apps / "plain.lua").write_text(
        "-- plain: no permissions\n"
        "print('NET', pcall(http.get, 'http://10.0.2.2:1/'))\n"
        "print('READAPP', io.open('/sd/apps/plain.lua', 'r') ~= nil)\n"
        "print('WIFICFG', pcall(io.open, '/flash/wifi.cfg', 'r'))\n"
        "print('WRITEAPP', pcall(io.open, '/sd/APPS/../apps/x.lua', 'w'))\n"
        "print('MYFILE', io.open('/sd/plain.txt', 'w') ~= nil)\n"
        "print('DEBUG', debug.sethook == nil, type(debug.traceback))\n")
    (apps / "asker.lua").write_text("-- asker: asks for network\n-- needs: network\nprint('ASKER RAN', type(http.get))\n")
    ws.open_project(str(proj))
    ws.set_sim_config(hostfwd=[])
    ws.start_sim()
    assert ws.wait_serial("espOS ready", 120, since=0)["found"]

    def run(line, want, t=20):
        off = ws.sim_state()["serial_offset"]
        ws.serial_send(line)
        assert ws.wait_serial(want, t, since=off)["found"], (line, want, ws.serial_read(off)["text"][-500:])
        return ws.serial_read(off)["text"]
    out = run("run plain", r"\[plain ended\]")
    assert "NET\tfalse\tplain: this app hasn't the 'network' permission" in out, out[-600:]
    assert "READAPP\ttrue" in out and "MYFILE\ttrue" in out and "DEBUG\ttrue\tfunction" in out, out[-600:]
    assert "WIFICFG\tfalse" in out and "'system'" in out.split("WIFICFG")[1].split("\n")[0], out[-600:]
    assert "WRITEAPP\tfalse" in out, out[-600:]
    # the first run asks: n declines, the app doesn't start
    ws.serial_send("run asker")
    ws.run_for(3)
    ws.type_text("n")
    run("echo after", r"\nafter")
    assert "ASKER RAN" not in ws.serial_read(0)["text"] and "asker not started" in ws.serial_read(0)["text"]
    # y allows it; the next run doesn't ask
    ws.serial_send("run asker")
    ws.run_for(3)
    ws.type_text("y")
    run("echo after2", r"\nafter2")
    assert "ASKER RAN\tfunction" in ws.serial_read(0)["text"]
    run("run asker", r"ASKER RAN\tfunction", 10)
    run("lua for _, p in ipairs(sys.permissions()) do print('ALLOWED', p.app, p.needs) end", r"ALLOWED\tasker\tnetwork")
    run("lua print('REVOKED', sys.revoke('asker'))", r"REVOKED\ttrue")
    # the prompt's code has everything
    run("lua print('PROMPT', pcall(io.open, '/flash/wifi.cfg', 'r'))", r"PROMPT\ttrue")
    assert "lua:" not in ws.serial_read(0)["text"]


def test_espos_services(ws, tmp_path):
    """Services: a timer set by an app rings later inside another app; the shell's timer command; a notification
    shows across the top over an app and the app's pixels come back after it."""
    import shutil
    proj = tmp_path / "espos"
    shutil.copytree(paths.ROOT / "examples" / "espos", proj, ignore=shutil.ignore_patterns("build", ".espsim", "sd"))
    apps = proj / "sd_seed" / "apps"
    (apps / "settimer.lua").write_text("-- settimer: sets a timer and ends\nprint('TIMER', sys.timer(3, 'from an app'))\n")
    (apps / "waiter.lua").write_text("-- waiter: a title bar, then waits\nlocal ui = require('ui')\nui.clear('waiter', 'ESC quit')\n"
                                     "sys.notify('hello over the app')\nkey.wait()\n")
    ws.open_project(str(proj))
    ws.set_sim_config(hostfwd=[])
    ws.start_sim()
    assert ws.wait_serial("espOS ready", 120, since=0)["found"]

    def run(line, want, t=20):
        off = ws.sim_state()["serial_offset"]
        ws.serial_send(line)
        assert ws.wait_serial(want, t, since=off)["found"], (line, want, ws.serial_read(off)["text"][-500:])
        return off
    run("timer 2s tea", r"timer \d+: 0:02 tea")
    run("timer", r"0:0[12] .*tea")
    assert ws.wait_serial(r"reminder: timer: tea", 10, since=0)["found"]
    ws.type_text("x")                                        # any key closes the banner
    ws.run_for(1)
    # a timer from one app rings inside another
    run("run settimer", r"\[settimer ended\]")
    off = ws.sim_state()["serial_offset"]
    ws.serial_send("run waiter")
    assert ws.wait_serial(r"notify: hello over the app", 10, since=off)["found"]
    ws.run_for(0.5)
    img = ws.display_image("tft").convert("RGB")
    w = img.width
    green = img.getpixel((w - 3, 5))                         # the notification's band across the top
    assert green[1] > green[0] + 20 and green[1] > green[2] + 20, green
    ws.run_for(5)                                            # gone after 4 s: the app's title bar again
    img = ws.display_image("tft").convert("RGB")
    bar = img.getpixel((w - 3, 5))
    assert not (bar[1] > bar[0] + 20 and bar[1] > bar[2] + 20), bar
    assert ws.wait_serial(r"reminder: timer: from an app", 10, since=off)["found"]
    ws.type_text("x")
    ws.run_for(1)
    ws.type_text("{ESC}")
    run("echo done", r"\ndone")
    assert "lua:" not in ws.serial_read(0)["text"]


def test_espos_background_music(ws, tmp_path):
    """Background music: play -b plays the music folder on its own core while another app runs (the speaker keeps
    getting samples), each track shows as a notification, and play stop ends it."""
    import shutil
    proj = tmp_path / "espos"
    shutil.copytree(paths.ROOT / "examples" / "espos", proj, ignore=shutil.ignore_patterns("build", ".espsim", "sd"))
    (proj / "sd_seed" / "apps" / "waiter.lua").write_text("-- waiter: waits\nlocal ui = require('ui')\nui.clear('waiter', 'ESC quit')\nkey.wait()\n")
    ws.open_project(str(proj))
    ws.set_sim_config(hostfwd=[])
    ws.start_sim()
    assert ws.wait_serial("espOS ready", 120, since=0)["found"]

    def samples():
        return ws.sim_state().get("audio", {}).get("samples", 0)

    def run(line, want, t=20):
        off = ws.sim_state()["serial_offset"]
        ws.serial_send(line)
        assert ws.wait_serial(want, t, since=off)["found"], (line, want, ws.serial_read(off)["text"][-500:])
    run("play -b /sd/music", r"playing in the background")
    assert ws.wait_serial(r"notify: music: .*\.wav", 10, since=0)["found"]
    run("play -b", r"playing /sd/music/")
    ws.serial_send("run waiter")                             # another app has the screen and the keys
    ws.run_for(2)
    a = samples()
    ws.run_for(3)
    b = samples()
    rate = ws.sim_state()["audio"]["rate"] or 16000
    assert b - a > rate * 2, (a, b, rate)                    # at least 2 s of sound in 3 s, while the app runs
    ws.type_text("{ESC}")
    run("play stop", r"music stopped")
    ws.run_for(1)
    c = samples()
    ws.run_for(2)
    assert samples() - c < rate * 0.3, (c, samples())         # quiet
    run("play -b", r"nothing plays in the background")
    assert "lua:" not in ws.serial_read(0)["text"]


def test_espos_mail(ws, tmp_path):
    """The mail app against a small IMAP and SMTP server (tests/fake_mail.py): the inbox, newest first, decoded
    (=?UTF-8?B?, quoted-printable Latin-1, HTML); reading marks it seen; delete moves it to the Trash; a draft is
    sent (AUTH PLAIN, dot-stuffing, an encoded subject) with a copy in Sent; the password stays in the app's private
    folder, which another app can't read."""
    import base64
    import shutil
    import sys as _sys
    _sys.path.insert(0, str(Path(__file__).parent))
    from fake_mail import FakeMail
    srv = FakeMail()
    proj = tmp_path / "espos"
    shutil.copytree(paths.ROOT / "examples" / "espos", proj, ignore=shutil.ignore_patterns("build", ".espsim", "sd"))
    (proj / "sd_seed" / "apps" / "snoop.lua").write_text(
        "-- snoop: tries to read the mail password\nprint('SNOOP', pcall(io.open, '/flash/private/mail/accounts.lua', 'r'))\n")
    try:
        ws.open_project(str(proj))
        ws.set_sim_config(hostfwd=[])
        ws.start_sim()
        assert ws.wait_serial("espOS ready", 120, since=0)["found"]

        def run(line, want, t=20):
            off = ws.sim_state()["serial_offset"]
            ws.serial_send(line)
            assert ws.wait_serial(want, t, since=off)["found"], (line, want, ws.serial_read(0)["text"][-2500:])

        def ty(t, s=1.0):
            ws.type_text(t)
            ws.run_for(s)
        run("wifi connect espsim-home espsim-pass", r"connected", 40)
        acct = ('{ { ["name"] = "test", ["email"] = "me@test.local", ["user"] = "me@test.local", ["pass"] = "app pass \\195\\171", '
                '["from_name"] = "Me", ["insecure"] = true, '
                f'["imap"] = {{ ["host"] = "10.0.2.2", ["port"] = {srv.imap_port}, ["security"] = "none" }}, '
                f'["smtp"] = {{ ["host"] = "10.0.2.2", ["port"] = {srv.smtp_port}, ["security"] = "none" }} }} }}')
        run("mkdir /flash/private/mail", r"created|exists")
        run(f"lua local f = io.open('/flash/private/mail/accounts.lua', 'w') f:write([[{acct}]]) f:close() print('ACCT OK')", r"ACCT OK")
        # the inbox, read, delete
        ws.serial_send("run mail")
        ws.run_for(8)
        assert "imap SELECT \"INBOX\"" in srv.log and any(l.startswith("imap FETCH 1:2") for l in srv.log), srv.log
        ty("{ENTER}", 5)                                     # the newest: Photos (uid 2)
        assert any("UID FETCH 2" in l for l in srv.log) and "\\Seen" in srv.mailbox[1]["flags"], srv.log
        ty("s", 2)                                           # its attachment, saved (then the inbox again)
        ty("{ENTER}", 2)
        ty("d", 1.5)
        ty("y", 5)
        assert [m["uid"] for m in srv.trash] == [2], srv.log
        ty("{ESC}", 1.5)
        ty("{ESC}", 2)
        # a draft, sent
        run("mkdir /sd/mail", r"created|exists")
        run("lua local f = io.open('/sd/mail/draft.txt', 'w') f:write('Account: me@test.local\\nTo: Bob <bob@example.net>\\nCc: \\n"
            "Subject: Perch\\195\\169 no?\\n--- your text below this line ---\\nCiao Bob,\\n"
            ".a line starting with a dot\\n') f:close() print('DRAFT OK')", r"DRAFT OK")
        ws.serial_send("run mail send")
        ws.run_for(5)
        ty("{ENTER}", 10)                                    # send it
        assert srv.sent, srv.log
        m = srv.sent[0]
        assert m["from"] == "me@test.local" and m["to"] == ["bob@example.net"], m
        assert "Subject: =?UTF-8?B?" + base64.b64encode("Perché no?".encode()).decode() + "?=" in m["data"], m["data"][:400]
        assert "\n.a line starting with a dot" in m["data"].replace("\r\n", "\n"), m["data"]
        assert getattr(srv, "sent_copy", b"").find(b"Ciao Bob") > 0          # the copy in Sent
        ty("x", 1.5)
        ty("{ESC}", 1.5)
        ty("{ESC}", 2)
        run("ls /sd/mail/sent", r"\.eml")
        run("ls /sd/mail/files", r"beach\.jpg")
        # the new-mail check (a service): its first look tells the unread count, in any app
        run(f"lua local f = io.open('/flash/private/mail/check.cfg', 'w') f:write('email=me@test.local\\nhost=10.0.2.2\\n"
            f"port={srv.imap_port}\\nsecurity=none\\nuser=me@test.local\\npass=app pass \\195\\171\\nminutes=5\\n') f:close() "
            "print('CHECK ON')", r"CHECK ON")
        t0 = ws.sim_state()["sim_time"]
        run("sleep 70", r"notify: mail: 1 unread", 90)
        ws.run_for(max(0.5, 71 - (ws.sim_state()["sim_time"] - t0)))       # (the sleep over)
        assert any(l.startswith("imap STATUS INBOX") for l in srv.log), srv.log
        # another app can't read the password
        run("run snoop", r"SNOOP\tfalse\t.*'system'")
        assert "lua:" not in ws.serial_read(0)["text"]
    finally:
        srv.close()


def test_espos_lab_pipeline(ws, tmp_path):
    """lab's pipeline view: a short loop over a list to its end, cycle by cycle, with forwarding (load-use stalls) and
    without (more stalls, more cycles); every instruction the machine ran goes through, plus the 4 cycles to fill."""
    import shutil
    proj = tmp_path / "espos"
    shutil.copytree(paths.ROOT / "examples" / "espos", proj, ignore=shutil.ignore_patterns("build", ".espsim", "sd"))
    ws.open_project(str(proj))
    ws.set_sim_config(hostfwd=[])
    ws.start_sim()
    assert ws.wait_serial("espOS ready", 90, since=0)["found"]
    ws.serial_send("lua local f = io.open('/sd/lab/pipe.s', 'w') f:write('.data\\nl: .word 3, 9, 4\\n.text\\nmain:\\nla t0, l\\nli t1, 3\\nli a0, 0\\n"
                   "loop:\\nlw t2, 0(t0)\\nadd a0, a0, t2\\naddi t0, t0, 4\\naddi t1, t1, -1\\nbnez t1, loop\\n"
                   "call done\\ndone:\\nli a7, 1\\necall\\nli a7, 10\\necall\\n') f:close()")
    ws.run_for(2)
    for fwd, keys in (("on", "{}"), ("off", "{'f'}")):
        off = ws.sim_state()["serial_offset"]
        ws.serial_send(
            "lua local RV = require('rv32') local f = io.open('/sd/lab/pipe.s') local src = f:read('a') f:close() "
            "local m = RV.machine(RV.assemble(src), {write = function() end}) "
            f"local keys = {keys} local n = 0 key.wait = function() n = n + 1 if n >= 121 then return 'ESC' end "
            "return table.remove(keys, 1) or 'RIGHT' end local t = require('rv32pipe').show(m, 'test') "
            "print('PIPE', t.instructions, m.cycles, t.cycles, t.stalls, t.flushes)")
        assert ws.wait_serial(r"PIPE\t\d+", 120, since=off)["found"], ws.serial_read(off)["text"][-400:]
        f = ws.serial_read(off)["text"].split("PIPE\t")[1].split()[:5]
        done, ran, cycles, stalls, flushes = map(int, f)
        assert done == ran and cycles >= ran + 4 and flushes > 0, f
        if fwd == "on":
            base = (cycles, stalls)
        else:
            assert stalls > base[1] and cycles > base[0], (base, f)
    assert "lua:" not in ws.serial_read(0)["text"]


def test_espos_lab_exercises(ws, tmp_path):
    """lab's exercises (lib/labcourse.lua): every answer passes its check and every starting program fails it, on
    the board; then one exercise through the app - check, marked done."""
    import shutil
    proj = tmp_path / "espos"
    shutil.copytree(paths.ROOT / "examples" / "espos", proj, ignore=shutil.ignore_patterns("build", ".espsim", "sd"))
    ws.open_project(str(proj))
    ws.set_sim_config(hostfwd=[])
    ws.start_sim()
    assert ws.wait_serial("espOS ready", 90, since=0)["found"]
    off = ws.sim_state()["serial_offset"]
    ws.serial_send("lua local K = require('labcourse') local bad = {} for i, ex in ipairs(K.list) do "
                   "if not K.check(ex, ex.solution) then bad[#bad + 1] = ex.id .. '+' end "
                   "if K.check(ex, ex.start) then bad[#bad + 1] = ex.id .. '-' end end "
                   "print('COURSE', #K.list, table.concat(bad, ','))")
    assert ws.wait_serial(r"COURSE\t8\t\r?\n", 60, since=off)["found"], ws.serial_read(off)["text"][-400:]
    # exercise 3 through the app: the starting file fails, the answer (written in) passes and is marked done
    off = ws.sim_state()["serial_offset"]
    ws.serial_send("run lab exercise 3")
    ws.run_for(4)
    ws.type_text("c")
    ws.run_for(4)
    ws.type_text("{ENTER}")
    ws.run_for(1)
    ws.type_text("{ESC}")
    ws.run_for(1)
    ws.type_text("{ESC}")
    ws.run_for(2)
    assert ws.wait_serial(r"\[lab ended\]", 10, since=off)["found"]
    ws.serial_send("lua local K = require('labcourse') local f = io.open('/sd/lab/course/03-add.s', 'w') "
                   "f:write(K.list[3].solution) f:close() print('WROTE')")
    assert ws.wait_serial(r"WROTE", 10, since=off)["found"]
    ws.serial_send("run lab exercise 3")
    ws.run_for(4)
    ws.type_text("c")
    ws.run_for(4)
    ws.type_text("{ENTER}")
    ws.run_for(1)
    ws.type_text("{ESC}")
    ws.run_for(1)
    ws.type_text("{ESC}")
    ws.run_for(2)
    off = ws.sim_state()["serial_offset"]
    ws.serial_send("cat /sd/lab/course/done.txt")
    assert ws.wait_serial(r"\nadd\r?\n", 10, since=off)["found"], ws.serial_read(off)["text"]
    assert "lua:" not in ws.serial_read(0)["text"]


def test_espos_app_run_nests_and_italian(ws, tmp_path):
    """app.run chains nest: an app started from another with "come back", which starts a third, runs that third one
    next, then itself again, then the first (they used to queue behind the first). And the interface in Italian
    (config lang it): ui's titles, footers and lists through /sd/lang/it.lua; settings' Language entry."""
    import shutil
    proj = tmp_path / "espos"
    shutil.copytree(paths.ROOT / "examples" / "espos", proj, ignore=shutil.ignore_patterns("build", ".espsim", "sd"))
    apps = proj / "sd_seed" / "apps"
    (apps / "qhome.lua").write_text("-- qhome: test\nif app.args == 'back' then print('QHOME BACK') else print('QHOME') app.run('qx', 'go', 'back') end\n")
    (apps / "qx.lua").write_text("-- qx: test\nif app.args == 'go' then print('QX') app.run('qy', '', 'back') else print('QX BACK') end\n")
    (apps / "qy.lua").write_text("-- qy: test\nprint('QY')\n")
    ws.open_project(str(proj))
    ws.set_sim_config(hostfwd=[])
    ws.start_sim()
    assert ws.wait_serial("espOS ready", 90, since=0)["found"]
    off = ws.sim_state()["serial_offset"]
    ws.serial_send("run qhome")
    assert ws.wait_serial(r"QHOME BACK", 30, since=off)["found"], ws.serial_read(off)["text"]
    order = [l.strip() for l in ws.serial_read(off)["text"].splitlines() if l.strip() in ("QHOME", "QX", "QY", "QX BACK", "QHOME BACK")]
    assert order == ["QHOME", "QX", "QY", "QX BACK", "QHOME BACK"], order
    # Italian
    off = ws.sim_state()["serial_offset"]
    ws.serial_send("config lang it")
    ws.run_for(1)
    ws.serial_send("lua local ui = require('ui') print('IT', ui.lang, ui.T('ESC back'), ui.T('Settings'), ui.T('not in the table'), "
                   "ui.F('%d updates', 3))")
    assert ws.wait_serial(r"IT\tit\tESC indietro\tImpostazioni\tnot in the table\t3 aggiornamenti", 20, since=off)["found"], \
        ws.serial_read(off)["text"][-400:]
    ws.serial_send("run settings")
    ws.run_for(4)
    ws.screenshot("tft", str(tmp_path / "settings_it.png"))
    ws.type_text("{ESC}")
    ws.run_for(2)
    ws.serial_send("config lang en")
    ws.run_for(1)
    off = ws.sim_state()["serial_offset"]
    ws.serial_send("lua print('EN', require('ui').T('ESC back'))")
    assert ws.wait_serial(r"EN\tESC back", 20, since=off)["found"]
    assert "lua:" not in ws.serial_read(0)["text"]


def test_espos_notifications_kept(ws, tmp_path):
    """What was notified is kept: sys.notifications() newest first with an unread count, "read" and "clear"; an
    app without the "system" permission can't read them (they can hold messages)."""
    import shutil
    proj = tmp_path / "espos"
    shutil.copytree(paths.ROOT / "examples" / "espos", proj, ignore=shutil.ignore_patterns("build", ".espsim", "sd"))
    (proj / "sd_seed" / "apps" / "peek.lua").write_text("-- peek: reads the notifications\nprint('PEEK', pcall(sys.notifications))\n")
    ws.open_project(str(proj))
    ws.set_sim_config(hostfwd=[])
    ws.start_sim()
    assert ws.wait_serial("espOS ready", 90, since=0)["found"]
    off = ws.sim_state()["serial_offset"]
    ws.serial_send("lua sys.notifications('clear') sys.notify('first one') sys.notify('second one') "
                   "local l, n = sys.notifications() print('N1', n, #l, l[1].text, l[2].text, l[1].new) "
                   "sys.notifications('read') l, n = sys.notifications() print('N2', n, l[1].new) "
                   "sys.notifications('clear') l, n = sys.notifications() print('N3', #l, n)")
    assert ws.wait_serial(r"N1\t2\t2\tsecond one\tfirst one\ttrue", 20, since=off)["found"], ws.serial_read(off)["text"][-400:]
    assert ws.wait_serial(r"N2\t0\tfalse", 5, since=off)["found"]
    assert ws.wait_serial(r"N3\t0\t0", 5, since=off)["found"]
    ws.serial_send("run peek")
    assert ws.wait_serial(r"PEEK\tfalse\t.*system", 20, since=off)["found"], ws.serial_read(off)["text"][-400:]


def test_espos_nano_shares_the_clipboard(ws, tmp_path):
    """nano's cut buffer is the system clipboard: ^U pastes what the shell put there; ^K puts the cut line there
    for the shell's paste."""
    import shutil
    proj = tmp_path / "espos"
    shutil.copytree(paths.ROOT / "examples" / "espos", proj, ignore=shutil.ignore_patterns("build", ".espsim", "sd"))
    ws.open_project(str(proj))
    ws.set_sim_config(hostfwd=[])
    ws.start_sim()
    assert ws.wait_serial("espOS ready", 90, since=0)["found"]

    def ty(t, s=0.8):
        ws.type_text(t)
        ws.run_for(s)
    ws.serial_send("clip from the shell")
    ws.run_for(1)
    ws.serial_send("nano /sd/cliptest.txt")
    ws.run_for(3)
    ty("{ESC}u")                                  # ^U: the clipboard
    ty("{ENTER}line two")
    ty("{ESC}o", 1.5)                             # ^O write
    ty("{ENTER}", 1.5)
    ty("{UP}")
    ty("{ESC}k")                                  # ^K: cut "from the shell" (to the clipboard)
    ty("{ESC}x", 1.5)                             # ^X exit
    ty("n", 2)                                    # (don't save the cut)
    off = ws.sim_state()["serial_offset"]
    ws.serial_send("cat /sd/cliptest.txt")
    assert ws.wait_serial(r"from the shell\r?\nline two", 10, since=off)["found"], ws.serial_read(off)["text"]
    off = ws.sim_state()["serial_offset"]
    ws.serial_send("paste")
    assert ws.wait_serial(r"paste\r?\nfrom the shell", 10, since=off)["found"], ws.serial_read(off)["text"]
    assert "lua:" not in ws.serial_read(0)["text"]


def test_espos_background_jobs(ws, tmp_path):
    """Background jobs (bg, jobs, kill, sys.spawn): a job runs in turns while the shell and apps go on - its print to
    its log, sys.notify on screen; one that never waits is still time-sliced and killed; no screen in a job; an app
    whose permissions weren't allowed isn't started; jobs boot starts one at the next boot."""
    import shutil
    proj = tmp_path / "espos"
    shutil.copytree(paths.ROOT / "examples" / "espos", proj, ignore=shutil.ignore_patterns("build", ".espsim", "sd"))
    a = proj / "sd_seed" / "apps"
    (a / "tick.lua").write_text("-- tick: counts\nlocal n = 0\nwhile true do n = n + 1 print('tick', n) "
                                "if n == 3 then sys.notify('tick reached 3') end sys.delay(300) end\n")
    (a / "busy.lua").write_text("-- busy: spins\nlocal x = 0\nwhile true do x = x + 1 end\n")
    (a / "drawer.lua").write_text("-- drawer: tries the screen\ngfx.clear()\n")
    (a / "netty.lua").write_text("-- netty: wants the network\n-- needs: network\nprint(http.get('http://x/'))\n")
    ws.open_project(str(proj))
    ws.set_sim_config(hostfwd=[])
    ws.start_sim()
    assert ws.wait_serial("espOS ready", 90, since=0)["found"]

    def run(line, want, t=10):
        off = ws.sim_state()["serial_offset"]
        ws.serial_send(line)
        assert ws.wait_serial(want, t, since=off)["found"], (line, want, ws.serial_read(off)["text"][-600:])
        return ws.serial_read(off)["text"]
    run("bg tick", r"job 1: tick in the background")
    assert ws.wait_serial(r"notify: tick reached 3", 10, since=0)["found"]
    run("lua print('FG', 6 * 7)", r"FG\t42")                    # the shell and Lua go on meanwhile
    run("jobs log 1", r"tick\t3")
    run("bg busy", r"job 2: busy")
    out = run("lua local t = sys.millis() local x = 0 for i = 1, 200000 do x = x + i end print('LOOP', sys.millis() - t)",
              r"LOOP\t\d+", 30)
    run("jobs", r"2 busy\s+running")
    run("kill 2", r"stopping it")
    ws.run_for(1)
    run("jobs", r"2 busy\s+stopped")
    run("bg drawer", r"job 3")
    assert ws.wait_serial(r"notify: job drawer failed: .*gfx: not in a background job", 10, since=0)["found"]
    run("bg netty", r"bg: netty asks for permissions not allowed yet")
    run("lua print('SPAWN', sys.spawn('nothing-here'))", r"SPAWN\tnil\tnothing-here: no such app")
    # at boot
    run("jobs boot tick", r"starts at boot")
    off = ws.sim_state()["serial_offset"]
    ws.serial_send("reboot")
    assert ws.wait_serial(r"job: tick started", 120, since=off)["found"], ws.serial_read(off)["text"][-600:]
    assert ws.wait_serial(r"\[tick\] tick\t2", 10, since=off)["found"]
    run("jobs noboot tick", r"not at boot")
    run("kill 1", r"stopping it")                          # (a job waiting in sys.delay stops too)
    ws.run_for(1)
    run("jobs", r"1 tick\s+stopped")
    import re as _re
    assert not _re.search(r"(?m)^lua: ", ws.serial_read(0)["text"])


def test_saved_states_restore_exactly(ws, tmp_path):
    """A saved state comes back exactly: the firmware restarted and the inputs replayed at their emulated times give
    the same serial output and the same displays at the same time; rewind goes back in the run the same way."""
    import hashlib
    import shutil
    proj = tmp_path / "ks"
    shutil.copytree(paths.ROOT / "examples" / "kitchen_sink", proj, ignore=shutil.ignore_patterns("build", ".espsim"))
    ws.open_project(str(proj))
    ws.set_sim_config(hostfwd=[])
    ws.start_sim()
    ws.run_for(2.0)
    ws.press("btn1")
    ws.run_for(0.3)
    ws.release("btn1")
    ws.set_voltage("pot", 2.5)
    ws.run_for(1.5)

    def look():
        return (ws.sim_state()["sim_time"], ws.serial_read(0)["text"],
                {d: hashlib.sha256(ws.display_image(d).tobytes()).hexdigest() for d in ("tft", "oled")})
    ws.session.pause()
    time.sleep(0.5)
    t1, ser1, img1 = look()
    assert "button pressed 1" in ser1
    saved = ws.save_state("pressed")
    assert saved["inputs"] == 3 and [s["name"] for s in ws.list_states()] == ["pressed"]
    ws.session.resume()
    ws.press("btn1")
    ws.run_for(2.0)
    r = ws.restore_state("pressed", resume=False)
    t2, ser2, img2 = look()
    assert abs(t2 - t1) < 0.001 and r["inputs"] == 3, (t1, t2, r)
    assert ser1 == ser2 and img1 == img2
    ws.session.resume()
    ws.run_for(1.0)
    rw = ws.rewind(2.0, resume=False)
    assert abs(rw["sim_time"] - (t2 + 1.0 - 2.0)) < 0.05, rw
    assert "button pressed 2" not in ws.serial_read(0)["text"]
    ws.delete_state("pressed")
    assert ws.list_states() == []


def test_hardware_i2c_at_bit_level(ws, tmp_path):
    """Hardware I2C shows on the analyzer at bit level: the controller's SDA/SCL waveform is on the pins it is routed
    to, and the I2C decoder reads from it the same bytes the bus log has (the BME280's chip id: register 0xD0 -> 0x60,
    with the master's NACK)."""
    import shutil
    proj = tmp_path / "sensors"
    shutil.copytree(paths.ROOT / "examples" / "sensors", proj, ignore=shutil.ignore_patterns("build", ".espsim"))
    ws.open_project(str(proj))
    ws.set_sim_config(hostfwd=[])
    ws.start_sim()
    ws.run_for(2.0)
    chans = {c["pin"]: c for c in ws.signals()["digital"]}
    assert chans.get(8, {}).get("edges", 0) > 100 and chans.get(9, {}).get("edges", 0) > 100, chans
    text = " ".join(f["text"] for f in ws.decode("i2c", {"sda": 8, "scl": 9}, t0=0, t1=2)["frames"])
    assert "S addr 0x76 W ACK 0xd0 ACK P S addr 0x76 R ACK 0x60 NACK P" in text, text[:600]
    log = ws.bus_log(0, 2, limit=20)["transactions"]
    assert any("read reg 0xD0 -> 60" in t["what"] for t in log), log[:5]


def test_presets_cardputer_adv_and_xiao(ws, tmp_path):
    """Board presets: the Cardputer-Adv's keyboard (a TCA8418, its 7x8 matrix folded onto 4x14 keys) types exactly,
    shifted characters too; the XIAO ESP32-S3 prints on its USB console (on by default in its board definition) and
    its BOOT button changes the blink."""
    ws.new_project(str(tmp_path / "adv"), template="cardputer-adv")
    assert not [i for i in ws.project.validate() if i.level != "info"]
    ws.set_sim_config(hostfwd=[])
    ws.start_sim()
    assert ws.wait_serial("cardputer-adv ready", 90, since=0)["found"]
    off = ws.sim_state()["serial_offset"]
    assert ws.type_text("Hello, World! (x=1)\n")["missing"] == []
    assert ws.wait_serial(r"line: Hello, World! \(x=1\)", 10, since=off)["found"], ws.serial_read(off)["text"][-300:]
    ws.stop_sim()
    ws.new_project(str(tmp_path / "xiao"), template="xiao-s3")
    ws.start_sim()
    assert ws.wait_serial("xiao ready", 90, since=0)["found"]
    ws.run_for(1.2)
    ws.press("boot", ms=None)
    ws.run_for(1.2)
    ws.release("boot")
    assert ws.wait_serial(r"blink \d+ \(fast\)", 5, since=0)["found"], ws.serial_read(0)["text"][-300:]


def test_preset_t_display_s3_parallel_panel(ws, tmp_path):
    """The T-Display S3's ST7789 on an 8-bit parallel bus driven through the GPIO set/clear registers: the panel
    latches each byte on WR's rising edge (data and WR change in the same register write), its window offset applies,
    and a button repaints part of it."""
    ws.new_project(str(tmp_path / "tds3"), template="t-display-s3")
    ws.set_sim_config(hostfwd=[])
    ws.start_sim()
    assert ws.wait_serial("t-display ready", 90, since=0)["found"]
    ws.run_for(0.5)
    img = ws.display_image("tft")
    assert img.size == (170, 320)
    px = lambda x, y: img.getpixel((x, y))
    assert px(85, 40)[0] > 200 and px(85, 40)[1] < 50            # red
    assert px(85, 120)[1] > 200 and px(85, 120)[0] < 50          # green
    assert px(85, 200)[2] > 200 and px(85, 200)[0] < 50          # blue
    assert px(5, 40) == (0, 0, 0) and px(85, 280) == (0, 0, 0)   # the margin; nothing at the bottom yet
    ws.press("btn_right", ms=None)
    ws.run_for(0.6)
    ws.release("btn_right")
    y = ws.display_image("tft").getpixel((85, 280))
    assert y[0] > 200 and y[1] > 200 and y[2] < 50, y            # yellow


def test_lora_sx1262_between_boards(tmp_path):
    """examples/lora_pair: the SX1262 model under RadioLib 8 - begin finds the chip, transmit takes its time on air,
    the receiver's DIO1 interrupt fires and readData gives the text with RSSI and SNR; espSim carries the packet.
    A packet from the host (lora_send) arrives too, and one on another spreading factor is not heard."""
    import shutil
    from espsim.system import System
    if not (paths.TOOLS / "arduino-user" / "libraries" / "RadioLib").exists():
        pytest.skip("RadioLib is not installed (Library manager, or lib_install('RadioLib'))")
    root = tmp_path / "lora_pair"
    shutil.copytree(paths.ROOT / "examples" / "lora_pair", root, ignore=shutil.ignore_patterns("build", ".espsim"))
    s = System(root)
    try:
        s.start()
        snd, rcv = s.ws["sender"], s.ws["receiver"]
        assert snd.wait_serial(r"sender ready \(0\)", 90, since=0)["found"], snd.serial_read(0)["text"][-400:]
        assert rcv.wait_serial(r"receiver ready \(0\)", 90, since=0)["found"], rcv.serial_read(0)["text"][-400:]
        assert rcv.wait_serial(r"got 'ping \d+' rssi -60 dBm snr 9\.0 dB", 20, since=0)["found"], rcv.serial_read(0)["text"][-400:]
        log = snd.lora_log()["packets"]
        assert log and log[-1]["text"].startswith("ping") and log[-1]["sf"] == 9 and log[-1]["freq_mhz"] == 868.0
        off = rcv.sim_state()["serial_offset"]
        rcv.lora_send("radio", text="from the host", rssi=-42, snr=6.25)
        assert rcv.wait_serial(r"got 'from the host' rssi -42 dBm snr 6\.2", 5, since=off)["found"], rcv.serial_read(off)["text"]
        off = rcv.sim_state()["serial_offset"]
        rcv.lora_send("radio", text="wrong sf", sf=10)
        rcv.run_for(1.0)
        assert "wrong sf" not in rcv.serial_read(off)["text"]
        assert s.frames_carried >= 1
    finally:
        s.stop()


@pytest.mark.parametrize("board", ["esp32s3-devkitc-1", "esp32-devkitc", "esp32c3-devkitm-1", "esp32c6-devkitc-1"])
def test_micropython_project(ws, tmp_path, board):
    """A MicroPython project on each chip it runs on (S3, classic ESP32 with its image at 0x1000, C3, C6): MicroPython's
    firmware boots, the project's files (main.py and a module in lib/) are written through the raw REPL and main.py
    runs - the LED blinks, the button is read; a syntax error stops the build with its file and line."""
    from espsim import mpy
    from espsim.catalog import board_spec
    try:
        mpy.firmware_path({"s3": "standard"}.get(board_spec(board).chip, board_spec(board).chip))
    except Exception as e:
        pytest.skip(f"MicroPython's firmware is not available: {e}")
    ws.new_project(str(tmp_path / "mp"), template="micropython-blink", board=board)
    sk = ws.project.sketch_dir
    (sk / "lib").mkdir()
    (sk / "lib" / "greet.py").write_text("def hello(n):\n    return 'hello %d' % n\n")
    main = sk / "main.py"
    main.write_text("import sys\nsys.path.append('/lib')\nimport greet\nprint(greet.hello(42))\n" + main.read_text())
    ws.set_sim_config(hostfwd=[])
    ws.start_sim()
    assert ws.wait_serial("hello 42", 30, since=0)["found"], ws.serial_read(0)["text"][-500:]
    assert ws.wait_serial("micropython ready", 10, since=0)["found"]
    seen = set()
    for _ in range(10):
        ws.run_for(0.12)
        seen.add(ws.sim_state()["parts"]["led1"]["on"])
    assert seen == {True, False}
    ws.press("btn1", ms=None)
    ws.run_for(1.0)
    ws.release("btn1")
    assert ws.wait_serial(r"blink \d+ \(fast\)", 5, since=0)["found"]
    ws.stop_sim()
    # a second run: the board's file system kept the old main.py, which loops at boot - it is interrupted, the new
    # files go on and the new main.py runs
    main.write_text(main.read_text().replace("hello(42)", "hello(43)"))
    ws.start_sim()
    assert ws.wait_serial("hello 43", 60, since=0)["found"], ws.serial_read(0)["text"][-500:]
    ws.stop_sim()
    (sk / "bad.py").write_text("x = (1,\n")
    res = ws.build()
    assert not res["ok"] and any(d["file"].endswith("bad.py") and d["line"] >= 1 for d in res["diagnostics"]), res["diagnostics"]


def test_s3_box_3_preset(ws, tmp_path):
    """The ESP32-S3-BOX-3 preset: its 320x240 display draws, the BOOT button is read and the GT911 touch lands where it was touched."""
    ws.new_project(str(tmp_path / "box"), template="s3-box-3")
    assert ws.build()["ok"]
    ws.set_sim_config(hostfwd=[])
    ws.start_sim()
    assert ws.wait_serial("box ready", 60, since=0)["found"]
    ws.press("boot")
    assert ws.wait_serial("pressed 1", 5, since=0)["found"]
    img = ws.display_image("lcd")
    assert img.size == (320, 240) and len(img.getcolors(1 << 20) or []) > 2
    off = ws.serial_read(0)["offset"]
    ws.touch("lcd", 250, 180, True)                                       # the GT911: where it was touched, on screen
    m = ws.wait_serial(r"touch (\d+) (\d+)", 5, since=off)
    assert m["found"] and m["groups"] == ["250", "180"], m
    ws.touch("lcd", 250, 180, False)
    ws.run_for(0.3)
    assert ws.display_image("lcd").getpixel((250, 180)) != img.getpixel((250, 180))      # the dot


TOUCH_SKETCH = r"""#include <SPI.h>
#include <Wire.h>
#include <%(tft_inc)s>
#include <%(touch_inc)s>
%(tft_decl)s
%(touch_decl)s
void setup() {
  Serial.begin(115200);
  SPI.begin(12, -1, 11);
  tft.begin();
  tft.fillScreen(0x001F);
%(touch_begin)s
  Serial.println("touch ready");
}
void loop() {
%(touch_loop)s
  delay(10);
}
"""


def _touch_project(ws, tmp_path, name, tft, touch, sketch):
    ws.new_project(str(tmp_path / name), template="empty")
    ws.add_part(tft, {"sclk": 12, "mosi": 11, "cs": 10, "dc": 9, "rst": 14}, "tft")
    ws.add_part(touch, {"sda": 8, "scl": 9 + 9, "irq": 4, "rst": 5}, "touch", props={"display": "tft"})
    main = ws.project.sketch_main()
    ws.write_file(str(main.relative_to(ws.project.root)), TOUCH_SKETCH % sketch)
    ws.set_sim_config(hostfwd=[])
    res = ws.build()
    assert res["ok"], res["diagnostics"][:5] or res["log_tail"][-2000:]
    ws.start_sim(build_first=False)
    assert ws.wait_serial("touch ready", 30, since=0)["found"], ws.serial_read(0)["text"][-800:]
    ws.run_for(0.3)


def test_gt911_touch_through_tamc_gt911(ws, tmp_path):
    """A GT911 over an ILI9341, read by the TAMC_GT911 library (polling, with its reset sequence and its
    configuration write): the touched pixel, the point count, and nothing once the finger is lifted."""
    _touch_project(ws, tmp_path, "gt", "ili9341", "gt911", {
        "tft_inc": "Adafruit_ILI9341.h", "touch_inc": "TAMC_GT911.h",
        "tft_decl": "Adafruit_ILI9341 tft(10, 9, 14);",
        "touch_decl": "TAMC_GT911 tp(8, 18, 4, 5, 240, 320);",
        "touch_begin": "  tp.begin();\n  tp.setRotation(ROTATION_INVERTED);     // (the library's raw coordinates)\n"
                       "  Serial.printf(\"gt911 config %d\\n\", tp.touches);",
        "touch_loop": "  static bool was = false;\n  tp.read();\n"
                      "  if (tp.isTouched) { Serial.printf(\"touch %d %d n=%d\\n\", tp.points[0].x, tp.points[0].y, tp.touches); was = true; }\n"
                      "  else if (was) { Serial.println(\"lifted\"); was = false; }"})
    off = ws.serial_read(0)["offset"]
    ws.touch("tft", 100, 200, True)
    m = ws.wait_serial(r"touch (\d+) (\d+) n=(\d+)", 5, since=off)
    assert m["found"] and m["groups"] == ["100", "200", "1"], m
    ws.touch("tft", 100, 200, False)
    assert ws.wait_serial("lifted", 5, since=m["offset"])["found"]
    ws.run_for(0.3)                                                               # (the next state report)
    assert ws.sim_state()["parts"]["touch"]["down"] is False


def test_cst816_touch_through_the_cst816s_library(ws, tmp_path):
    """A CST816 over a GC9A01 round display, read by the CST816S library, which reads only on the interrupt (a
    rising edge by default): the chip ID, the touch with its event, and the lift."""
    _touch_project(ws, tmp_path, "cst", "gc9a01", "cst816", {
        "tft_inc": "Adafruit_GC9A01A.h", "touch_inc": "CST816S.h",
        "tft_decl": "Adafruit_GC9A01A tft(10, 9, 14);",
        "touch_decl": "CST816S touch(8, 18, 5, 4);",
        "touch_begin": "  touch.begin();\n  Serial.printf(\"cst816 id %02X\\n\", touch.data.versionInfo[0]);",
        "touch_loop": "  if (touch.available())\n"
                      "    Serial.printf(\"touch %d %d points=%d event=%d\\n\", touch.data.x, touch.data.y, touch.data.points, touch.data.event);"})
    assert ws.wait_serial("cst816 id B4", 1, since=0)["found"]
    off = ws.serial_read(0)["offset"]
    ws.touch("tft", 120, 60, True)
    m = ws.wait_serial(r"touch (\d+) (\d+) points=(\d) event=(\d)", 5, since=off)
    # glass coordinates: this panel's glass runs the other way round to the frame the library draws (as the
    # FT6206 reports it on the same display), so pixel (120, 60) is glass (239 - 120, 239 - 60); event 2: contact
    assert m["found"] and m["groups"] == ["119", "179", "1", "2"], m
    ws.touch("tft", 120, 60, False)
    m = ws.wait_serial(r"touch (\d+) (\d+) points=(\d) event=(\d)", 5, since=m["offset"])
    assert m["found"] and m["groups"][2:] == ["0", "1"], m                         # event 1: up


@pytest.mark.parametrize("panel,driver", [("ili9488", "Arduino_ILI9488_18bit"), ("st7796", "Arduino_ST7796")])
def test_480x320_displays_through_gfx_library_for_arduino(ws, tmp_path, panel, driver):
    """The 3.5" panels with GFX Library for Arduino: the ILI9488 in 18-bit colour (3 bytes a pixel, its only SPI
    mode), the ST7796 in 16-bit; red, green and blue land where they were drawn, in both orientations."""
    ws.new_project(str(tmp_path / panel), template="empty")
    ws.add_part(panel, {"sclk": 12, "mosi": 11, "cs": 10, "dc": 9, "rst": 14}, "tft")
    main = ws.project.sketch_main()
    ws.write_file(str(main.relative_to(ws.project.root)), r"""#include <Arduino_GFX_Library.h>
Arduino_DataBus *bus = new Arduino_ESP32SPI(9, 10, 12, 11, GFX_NOT_DEFINED);
Arduino_GFX *gfx = new %s(bus, 14, 0);
void setup() {
  Serial.begin(115200);
  gfx->begin();
  gfx->fillScreen(RGB565_RED);
  gfx->fillRect(20, 30, 60, 40, RGB565_BLUE);
  gfx->fillRect(200, 400, 50, 50, RGB565_GREEN);
  Serial.printf("drawn %%d x %%d\n", gfx->width(), gfx->height());
  delay(300);
  gfx->setRotation(1);
  gfx->fillRect(400, 10, 40, 40, RGB565_BLUE);
  Serial.printf("landscape %%d x %%d\n", gfx->width(), gfx->height());
}
void loop() { delay(100); }
""" % driver)
    ws.set_sim_config(hostfwd=[])
    res = ws.build()
    assert res["ok"], res["diagnostics"][:5] or res["log_tail"][-2000:]
    ws.start_sim(build_first=False)
    assert ws.wait_serial("drawn 320 x 480", 30, since=0)["found"], ws.serial_read(0)["text"][-800:]
    ws.run_for(0.1)
    img = ws.display_image("tft")
    assert img.size == (320, 480)
    near = lambda px, want: all(abs(a - b) < 40 for a, b in zip(px, want))
    assert near(img.getpixel((5, 5)), (255, 0, 0)) and near(img.getpixel((50, 50)), (0, 0, 255)), (img.getpixel((5, 5)), img.getpixel((50, 50)))
    assert near(img.getpixel((225, 425)), (0, 128, 0)), img.getpixel((225, 425))       # (its RGB565_GREEN: web green)
    assert ws.wait_serial("landscape 480 x 320", 5, since=0)["found"]
    ws.run_for(0.2)
    img = ws.display_image("tft")
    blue = [(x, y) for x in range(0, img.width, 4) for y in range(0, img.height, 4) if near(img.getpixel((x, y)), (0, 0, 255))]
    assert len(blue) > 150, len(blue)                                  # the landscape square, in its own frame


MATRIX_SKETCH = r"""// 2 rows (GPIO 25, 26; lit when LOW) x 4 columns (GPIO 16, 17, 18, 19; lit when HIGH). Row 1 shows 4 LEDs, row 2 one.
const int R[] = {25, 26}, C[] = {16, 17, 18, 19};
const uint8_t PIX[2] = {0x0F, 0x01};
void setup() {
  Serial.begin(115200);
  for (int r = 0; r < 2; r++) { pinMode(R[r], OUTPUT); digitalWrite(R[r], HIGH); }
  for (int c = 0; c < 4; c++) { pinMode(C[c], OUTPUT); digitalWrite(C[c], LOW); }
  Serial.println("matrix ready");
}
void loop() {
#if COLUMN_SCAN
  for (int c = 0; c < 4; c++) {           // one column at a time: every lit LED on its own row resistor
    for (int r = 0; r < 2; r++) digitalWrite(R[r], (PIX[r] >> c) & 1 ? LOW : HIGH);
    digitalWrite(C[c], HIGH); delayMicroseconds(500); digitalWrite(C[c], LOW);
  }
#else
  for (int r = 0; r < 2; r++) {           // one row at a time: its lit LEDs share the row's resistor
    for (int c = 0; c < 4; c++) digitalWrite(C[c], (PIX[r] >> c) & 1 ? HIGH : LOW);
    digitalWrite(R[r], LOW); delayMicroseconds(1000); digitalWrite(R[r], HIGH);
  }
#endif
}
"""


@pytest.mark.parametrize("scan", ["rows", "columns"])
def test_led_matrix_brightness_follows_the_scan_and_the_resistors(ws, tmp_path, scan):
    """A multiplexed LED matrix with one resistor per row: a row scan shares a row's resistor between its lit LEDs
    (the busy row is dimmer, 4 LEDs at a quarter each), a column scan gives every lit LED the same light."""
    ws.new_project(str(tmp_path / scan), template="empty", board="esp32-devkitc")
    ws.add_part("led_matrix", {"r1": 25, "r2": 26, "c1": 16, "c2": 17, "c3": 18, "c4": 19}, "m",
                props={"row_active": "low", "col_active": "high", "resistors": "rows"})
    main = ws.project.sketch_main()
    ws.write_file(str(main.relative_to(ws.project.root)), ("#define COLUMN_SCAN 1\n" if scan == "columns" else "") + MATRIX_SKETCH)
    ws.set_sim_config(hostfwd=[])
    res = ws.build()
    assert res["ok"], res["diagnostics"][:3] or res["log_tail"][-1500:]
    ws.start_sim(build_first=False)
    assert ws.wait_serial("matrix ready", 30, since=0)["found"]
    ws.run_for(0.3)
    ws.sim_state()                                            # (starts a fresh measuring window)
    ws.run_for(0.3)
    st = ws.sim_state()["parts"]["m"]
    leds = [float(x) for x in st["leds"]]
    assert st["rows"] == 2 and st["cols"] == 4 and st["lit"] == 5, st
    row1, lone = leds[0:4], leds[4]
    assert leds[5:] == [0.0, 0.0, 0.0] and max(row1) / min(row1) < 1.1, leds
    ratio = lone / row1[0]
    if scan == "rows":
        assert 3.0 < ratio < 5.0, leds                       # the lone LED gets its row's whole current
    else:
        assert 0.85 < ratio < 1.15, leds                     # even
