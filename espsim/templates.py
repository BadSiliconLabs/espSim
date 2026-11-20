"""Starter projects: a sketch plus the parts it expects, wired to the board's defaults."""
from __future__ import annotations

TEMPLATES = {
    "empty": "Empty sketch, no parts",
    "blink": "LED on GPIO5 and a button on GPIO0",
    "oled": "SSD1306 OLED on I2C with a counter",
    "tft": "ILI9341 TFT on SPI with graphics",
    "neopixel": "8 NeoPixels and a potentiometer for speed",
    "webserver": "Wi-Fi web server that toggles an LED (open it in the Browser tab)",
    "idf-hello": "ESP-IDF: chip information and a counter (CMake project, main/main.c)",
    "idf-blink": "ESP-IDF: LED on GPIO5 and a button on GPIO0 with the GPIO driver",
}
IDF_TEMPLATES = {"idf-hello", "idf-blink"}

IDF_ROOT_CMAKE = """cmake_minimum_required(VERSION 3.16)
include($ENV{IDF_PATH}/tools/cmake/project.cmake)
project(NAME)
"""
IDF_MAIN_CMAKE = """idf_component_register(SRCS "main.c" INCLUDE_DIRS ".")
"""
IDF_HELLO = r"""#include <stdio.h>
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "esp_chip_info.h"
#include "esp_flash.h"
#include "esp_log.h"

static const char *TAG = "hello";

void app_main(void)
{
    esp_chip_info_t chip;
    esp_chip_info(&chip);
    uint32_t flash = 0;
    esp_flash_get_size(NULL, &flash);
    ESP_LOGI(TAG, "%d cores, revision %d, %lu MB flash", chip.cores, chip.revision, (unsigned long)(flash >> 20));
    for (int n = 0;; n++) {
        printf("count %d\n", n);
        vTaskDelay(pdMS_TO_TICKS(1000));
    }
}
"""
IDF_BLINK = r"""#include <stdio.h>
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "driver/gpio.h"
#include "esp_log.h"

#define LED_PIN 5
#define BTN_PIN 0

static const char *TAG = "blink";

void app_main(void)
{
    gpio_config_t out = {.pin_bit_mask = 1ULL << LED_PIN, .mode = GPIO_MODE_OUTPUT};
    gpio_config(&out);
    gpio_config_t in = {.pin_bit_mask = 1ULL << BTN_PIN, .mode = GPIO_MODE_INPUT, .pull_up_en = GPIO_PULLUP_ENABLE};
    gpio_config(&in);
    ESP_LOGI(TAG, "idf blink ready");
    int level = 0, presses = 0, last = 1;
    TickType_t t = xTaskGetTickCount();
    while (1) {
        int b = gpio_get_level(BTN_PIN);
        if (!b && last) {
            presses++;
            printf("button pressed %d times\n", presses);
        }
        last = b;
        if (xTaskGetTickCount() - t >= pdMS_TO_TICKS(500)) {
            t = xTaskGetTickCount();
            level = !level;
            gpio_set_level(LED_PIN, level);
        }
        vTaskDelay(pdMS_TO_TICKS(10));
    }
}
"""

EMPTY = """void setup() {
  Serial.begin(115200);
  Serial.println("ready");
}

void loop() {
  delay(100);
}
"""

BLINK = """// Blink an LED, count button presses.
#define LED_PIN 5
#define BTN_PIN 0

int presses = 0;
bool last = true;

void setup() {
  Serial.begin(115200);
  pinMode(LED_PIN, OUTPUT);
  pinMode(BTN_PIN, INPUT_PULLUP);
  Serial.println("blink ready");
}

void loop() {
  static unsigned long t = 0;
  if (millis() - t >= 500) {
    t = millis();
    digitalWrite(LED_PIN, !digitalRead(LED_PIN));
  }
  bool b = digitalRead(BTN_PIN);
  if (!b && last) {
    presses++;
    Serial.printf("button pressed %d times\\n", presses);
  }
  last = b;
  delay(5);
}
"""

OLED = """#include <Wire.h>
#include <Adafruit_GFX.h>
#include <Adafruit_SSD1306.h>

Adafruit_SSD1306 oled(128, 64, &Wire, -1);

void setup() {
  Serial.begin(115200);
  Wire.begin(SDA_PIN, SCL_PIN);
  if (!oled.begin(SSD1306_SWITCHCAPVCC, 0x3C)) {
    Serial.println("SSD1306 not found");
    for (;;) delay(1000);
  }
  oled.setTextColor(SSD1306_WHITE);
}

void loop() {
  static int n = 0;
  oled.clearDisplay();
  oled.setTextSize(2);
  oled.setCursor(0, 0);
  oled.println("espSim");
  oled.setTextSize(3);
  oled.setCursor(0, 30);
  oled.println(n++);
  oled.display();
  delay(250);
}
"""

TFT = """#include <SPI.h>
#include <Adafruit_GFX.h>
#include <Adafruit_ILI9341.h>

#define TFT_SCLK SCLK_PIN
#define TFT_MOSI MOSI_PIN
#define TFT_MISO MISO_PIN
#define TFT_CS   CS_PIN
#define TFT_DC   DC_PIN
#define TFT_RST  RST_PIN

Adafruit_ILI9341 tft(TFT_CS, TFT_DC, TFT_RST);

void setup() {
  Serial.begin(115200);
  SPI.begin(TFT_SCLK, TFT_MISO, TFT_MOSI, TFT_CS);
  tft.begin();
  tft.setRotation(1);
  tft.fillScreen(ILI9341_BLACK);
  tft.setTextColor(ILI9341_WHITE);
  tft.setTextSize(3);
  tft.setCursor(10, 10);
  tft.println("Hello TFT");
}

void loop() {
  static int x = 0;
  tft.fillCircle(20 + x, 150, 15, ILI9341_BLACK);
  x = (x + 10) % 280;
  tft.fillCircle(20 + x, 150, 15, ILI9341_ORANGE);
  delay(50);
}
"""

NEOPIXEL = """#include <Adafruit_NeoPixel.h>
#define PIX_PIN DIN_PIN
#define POT_PIN SIG_PIN

Adafruit_NeoPixel strip(8, PIX_PIN, NEO_GRB + NEO_KHZ800);

void setup() {
  Serial.begin(115200);
  strip.begin();
}

void loop() {
  static uint16_t hue = 0;
  int speed = analogRead(POT_PIN) / 64 + 1;
  for (int i = 0; i < 8; i++) strip.setPixelColor(i, strip.ColorHSV(hue + i * 8192));
  strip.show();
  hue += speed * 256;
  delay(30);
}
"""

WEBSERVER = """#include <WiFi.h>
#include <WebServer.h>
#define LED_PIN 5

const char* ssid = "espsim";
const char* pass = "espsim-pass";
WebServer server(80);
bool led = false;

void page() {
  String html = "<html><body><h1>espSim web server</h1><p>LED is ";
  html += led ? "ON" : "OFF";
  html += "</p><a href='/toggle'>toggle</a></body></html>";
  server.send(200, "text/html", html);
}

void setup() {
  Serial.begin(115200);
  pinMode(LED_PIN, OUTPUT);
  WiFi.begin(ssid, pass);
  while (WiFi.status() != WL_CONNECTED) { delay(200); Serial.print("."); }
  Serial.printf("\\nconnected, IP %s\\n", WiFi.localIP().toString().c_str());
  server.on("/", page);
  server.on("/toggle", []() { led = !led; digitalWrite(LED_PIN, led); page(); });
  server.begin();
}

void loop() {
  server.handleClient();
  delay(2);
}
"""


def apply_template(proj, name: str) -> None:
    if name not in TEMPLATES:
        raise ValueError(f"unknown template '{name}'. Known: {', '.join(TEMPLATES)}")
    b = proj.board
    sda, scl = b.i2c_default
    spi = b.spi_default
    code = EMPTY
    if name == "blink":
        proj.add_part("led", {"a": 5}, "led1", x=420, y=40)
        proj.add_part("button", {"io": 0}, "btn1", x=420, y=140)
        code = BLINK
    elif name == "oled":
        proj.add_part("ssd1306", {"sda": sda, "scl": scl}, "oled", x=420, y=40)
        code = OLED.replace("SDA_PIN", str(sda)).replace("SCL_PIN", str(scl))
    elif name == "tft":
        pins = {"sclk": spi["sclk"], "mosi": spi["mosi"], "miso": spi["miso"], "cs": spi["cs"], "dc": 14 if b.chip == "s3" else 2, "rst": 21 if b.chip == "s3" else 4}
        proj.add_part("ili9341", pins, "tft", x=420, y=40)
        code = TFT
        for k, v in pins.items():
            code = code.replace(f"{k.upper()}_PIN", str(v))
    elif name == "neopixel":
        din = 48 if b.chip == "s3" else 16
        adc = b.adc[0]
        proj.add_part("ws2812", {"din": din}, "pixels", x=420, y=40)
        proj.add_part("potentiometer", {"sig": adc}, "pot1", x=420, y=120)
        code = NEOPIXEL.replace("DIN_PIN", str(din)).replace("SIG_PIN", str(adc))
    elif name == "webserver":
        proj.add_part("led", {"a": 5}, "led1", x=420, y=40)
        proj.data["sim"]["wifi"] = [{"ssid": "espsim", "psk": "espsim-pass"}]
        proj.data["sim"]["hostfwd"] = ["8080:80"]
        code = WEBSERVER
    if name in IDF_TEMPLATES:
        d = proj.sketch_dir
        (d / "main").mkdir(parents=True, exist_ok=True)
        safe = "".join(c if c.isalnum() or c == "_" else "_" for c in proj.name) or "app"
        (d / "CMakeLists.txt").write_text(IDF_ROOT_CMAKE.replace("NAME", safe))
        (d / "main" / "CMakeLists.txt").write_text(IDF_MAIN_CMAKE)
        (d / "sdkconfig.defaults").write_text(f"CONFIG_ESPTOOLPY_FLASHSIZE_{b.flash_mb}MB=y\n")
        if name == "idf-blink":
            proj.add_part("led", {"a": 5}, "led1", x=420, y=40)
            proj.add_part("button", {"io": 0}, "btn1", x=420, y=140)
        (d / "main" / "main.c").write_text(IDF_BLINK if name == "idf-blink" else IDF_HELLO)
        return
    d = proj.sketch_dir
    d.mkdir(parents=True, exist_ok=True)
    main = proj.sketch_main()
    if not main.exists():
        main.write_text(code)
