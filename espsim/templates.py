"""Starter projects: a sketch plus the parts it expects, wired to the board's defaults."""
from __future__ import annotations

TEMPLATES = {
    "empty": "Empty sketch, no parts",
    "blink": "LED on GPIO5 and a button on GPIO0",
    "oled": "SSD1306 OLED on I2C with a counter",
    "tft": "ILI9341 TFT on SPI with graphics",
    "neopixel": "8 NeoPixels and a potentiometer for speed",
    "webserver": "Wi-Fi web server that toggles an LED (open it in the Browser tab)",
    "heltec-v3": "Board preset: Heltec WiFi LoRa 32 V3 (ESP32-S3) - its 0.96\" OLED, PRG button, LED and SX1262 LoRa radio",
    "t-deck": "Board preset: LilyGO T-Deck (ESP32-S3) - 2.8\" ST7789 screen, I2C keyboard, trackball",
    "cardputer": "Board preset: M5Stack Cardputer (StampS3) - 1.14\" ST7789 screen and its 56-key keyboard",
    "cardputer-adv": "Board preset: M5Stack Cardputer-Adv (Stamp-S3A) - 1.14\" ST7789 screen, 56-key keyboard on a TCA8418",
    "t-display-s3": "Board preset: LilyGO T-Display S3 - 1.9\" ST7789 170x320 on an 8-bit parallel bus, two buttons",
    "s3-box-3": "Board preset: Espressif ESP32-S3-BOX-3 - 2.4\" 320x240 touch display (ILI9342C, as an ILI9341 in landscape; GT911 touch), BOOT button",
    "xiao-s3": "Board preset: Seeed XIAO ESP32-S3 - its user LED (GPIO21, active low) and BOOT button",
    "cyd": "Board preset: ESP32-2432S028 \"cheap yellow display\" (classic ESP32) - 2.8\" TFT, touch, RGB LED, light sensor",
    "micropython-blink": "MicroPython: main.py blinks an LED on GPIO5 and reads a button on GPIO0",
    "idf-hello": "ESP-IDF: chip information and a counter (CMake project, main/main.c)",
    "idf-blink": "ESP-IDF: LED on GPIO5 and a button on GPIO0 with the GPIO driver",
}
IDF_TEMPLATES = {"idf-hello", "idf-blink"}
MPY_TEMPLATES = {"micropython-blink"}
MPY_BLINK = """# MicroPython: an LED on GPIO5 blinks; while the button on GPIO0 is held it blinks fast.
from machine import Pin
import time

led = Pin(5, Pin.OUT)
button = Pin(0, Pin.IN, Pin.PULL_UP)
print("micropython ready")
n = 0
while True:
    fast = button.value() == 0
    led.value(1)
    time.sleep_ms(100 if fast else 500)
    led.value(0)
    time.sleep_ms(100 if fast else 500)
    n += 1
    print("blink", n, "(fast)" if fast else "")
"""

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


HELTEC_V3 = r"""// Heltec WiFi LoRa 32 V3: ESP32-S3, SSD1306 OLED on I2C 17/18 (reset 21), Vext on 36 powers the OLED (LOW = on),
// the PRG button on 0, the white LED on 35. The SX1262 LoRa radio (SPI 8-14) is not simulated yet.
#include <Wire.h>
#include <Adafruit_SSD1306.h>
Adafruit_SSD1306 oled(128, 64, &Wire, 21);
int presses = 0;
void setup() {
  Serial.begin(115200);
  pinMode(36, OUTPUT); digitalWrite(36, LOW);            // Vext on: power for the OLED
  pinMode(35, OUTPUT);
  pinMode(0, INPUT_PULLUP);
  Wire.begin(17, 18);
  oled.begin(SSD1306_SWITCHCAPVCC, 0x3C);
  Serial.println("heltec v3 ready");
}
void loop() {
  static bool last = true;
  bool b = digitalRead(0);
  if (!b && last) { presses++; Serial.printf("PRG %d\n", presses); }
  last = b;
  digitalWrite(35, (millis() / 500) % 2);
  oled.clearDisplay();
  oled.setTextColor(SSD1306_WHITE);
  oled.setTextSize(1); oled.setCursor(0, 0); oled.println("Heltec WiFi LoRa 32");
  oled.setTextSize(2); oled.setCursor(0, 20); oled.printf("PRG %d", presses);
  oled.setTextSize(1); oled.setCursor(0, 48); oled.printf("up %lus", millis() / 1000);
  oled.display();
  delay(50);
}
"""

TDECK = r"""// LilyGO T-Deck: ESP32-S3, ST7789 320x240 on SPI (40/41/38, CS 12, DC 11, backlight 42), the keyboard
// controller on I2C 18/8 at 0x55 (one character a read), the trackball as four directions and a click
// (3 up, 15 down, 1 left, 2 right, 0 click). GPIO 10 switches the peripherals' power on.
#include <SPI.h>
#include <Wire.h>
#include <Adafruit_ST7789.h>
Adafruit_ST7789 tft(&SPI, 12, 11, -1);
String line;
int bx = 160, by = 160;
void setup() {
  Serial.begin(115200);
  pinMode(10, OUTPUT); digitalWrite(10, HIGH);
  pinMode(42, OUTPUT); digitalWrite(42, HIGH);
  for (int p : {3, 15, 1, 2, 0}) pinMode(p, INPUT_PULLUP);
  SPI.begin(40, 38, 41, 12);
  tft.init(240, 320);
  tft.setRotation(1);
  tft.fillScreen(ST77XX_BLACK);
  tft.setTextColor(ST77XX_GREEN); tft.setTextSize(2);
  tft.setCursor(8, 8); tft.print("T-Deck");
  Wire.begin(18, 8);
  Serial.println("t-deck ready");
}
void loop() {
  Wire.requestFrom(0x55, 1);
  if (Wire.available()) {
    char c = Wire.read();
    if (c == '\r') { Serial.printf("line: %s\n", line.c_str()); line = ""; tft.fillRect(0, 40, 320, 20, ST77XX_BLACK); }
    else if (c == 8 && line.length()) line.remove(line.length() - 1);
    else if (c >= 32) line += c;
    if (c) { tft.fillRect(0, 40, 320, 20, ST77XX_BLACK); tft.setCursor(8, 40); tft.setTextColor(ST77XX_WHITE); tft.print(line); }
  }
  int dx = !digitalRead(2) - !digitalRead(1), dy = !digitalRead(15) - !digitalRead(3);
  if (dx || dy) { bx = constrain(bx + dx * 6, 4, 316); by = constrain(by + dy * 6, 70, 236); tft.fillCircle(bx, by, 3, ST77XX_CYAN); }
  if (!digitalRead(0)) { Serial.println("click"); delay(200); }
  delay(20);
}
"""

ADV_KEYS = [["`", "1", "2", "3", "4", "5", "6", "7", "8", "9", "0", "-", "=", "BKSP"],
            ["TAB", "q", "w", "e", "r", "t", "y", "u", "i", "o", "p", "[", "]", "\\"],
            ["FN", "SHIFT", "a", "s", "d", "f", "g", "h", "j", "k", "l", ";", "'", "ENTER"],
            ["CTRL", "OPT", "ALT", "z", "x", "c", "v", "b", "n", "m", ",", ".", "/", "SPACE"]]
ADV_SHIFT = [["~", "!", "@", "#", "$", "%", "^", "&", "*", "(", ")", "_", "+", ""],
             ["", "Q", "W", "E", "R", "T", "Y", "U", "I", "O", "P", "{", "}", "|"],
             ["", "", "A", "S", "D", "F", "G", "H", "J", "K", "L", ":", '"', ""],
             ["", "", "", "Z", "X", "C", "V", "B", "N", "M", "<", ">", "?", ""]]
ADV_FN = {"`": "ESC", "\\": "DEL", "BKSP": "DEL", ";": "UP", ",": "LEFT", ".": "DOWN", "/": "RIGHT"}

CARDPUTER_ADV = r"""// M5Stack Cardputer-Adv: Stamp-S3A, ST7789 135x240 on SPI (MOSI 35, SCK 36, CS 37, DC 34, RST 33, backlight 38),
// the 56-key keyboard on a TCA8418 (I2C 0x34 on SDA 8 / SCL 9, INT 11): its 7 rows x 8 columns fold onto the 4 x 14
// keys - controller (row r, column c) is key row c % 4, column 2r, or 2r + 1 when c >= 4.
#include <SPI.h>
#include <Wire.h>
#include <Adafruit_ST7789.h>
#include <Adafruit_TCA8418.h>
Adafruit_ST7789 tft(&SPI, 37, 34, 33);
Adafruit_TCA8418 keys;
const char *KEYS[4][14] = {
  {"`", "1", "2", "3", "4", "5", "6", "7", "8", "9", "0", "-", "=", "BKSP"},
  {"TAB", "q", "w", "e", "r", "t", "y", "u", "i", "o", "p", "[", "]", "\\"},
  {"FN", "SHIFT", "a", "s", "d", "f", "g", "h", "j", "k", "l", ";", "'", "ENTER"},
  {"CTRL", "OPT", "ALT", "z", "x", "c", "v", "b", "n", "m", ",", ".", "/", "SPACE"}};
const char *SHIFTED = "~!@#$%^&*()_+";                         // over the number row
String line;
bool shift = false;
void show() {
  tft.fillRect(0, 40, 240, 20, ST77XX_BLACK);
  tft.setTextColor(ST77XX_WHITE); tft.setCursor(6, 40); tft.print(line);
}
void setup() {
  Serial.begin(115200);
  pinMode(38, OUTPUT); digitalWrite(38, HIGH);
  SPI.begin(36, 39, 35, 37);
  tft.init(135, 240);
  tft.setRotation(1);
  tft.fillScreen(ST77XX_BLACK);
  tft.setTextColor(ST77XX_ORANGE); tft.setTextSize(2);
  tft.setCursor(6, 6); tft.print("Cardputer-Adv");
  Wire.begin(8, 9);
  if (!keys.begin(0x34, &Wire)) Serial.println("no TCA8418");
  keys.matrix(7, 8);
  keys.flush();
  Serial.println("cardputer-adv ready");
}
void loop() {
  while (keys.available() > 0) {
    int e = keys.getEvent();
    bool down = e & 0x80;
    int k = (e & 0x7f) - 1, r = k / 10, c = k % 10;
    if (r > 6 || c > 7) continue;
    int y = c % 4, x = 2 * r + (c >= 4 ? 1 : 0);
    String name = KEYS[y][x];
    if (name == "SHIFT") { shift = down; continue; }
    if (!down) continue;
    if (name == "ENTER") { Serial.printf("line: %s\n", line.c_str()); line = ""; }
    else if (name == "BKSP") { if (line.length()) line.remove(line.length() - 1); }
    else if (name == "SPACE") line += ' ';
    else if (name.length() == 1) {
      char ch = name[0];
      if (shift && y == 0 && x < 13) ch = SHIFTED[x];
      else if (shift && ch >= 'a' && ch <= 'z') ch -= 32;
      line += ch;
    }
    show();
  }
  delay(5);
}
"""

T_DISPLAY_S3 = r"""// LilyGO T-Display S3: ST7789 170x320 on an 8-bit parallel bus - D0..D7 on GPIO 39 40 41 42 45 46 47 48, WR 8,
// RD 9, DC 7, CS 6, RST 5, backlight 38, panel power 15; buttons on GPIO 0 and 14. The bus is driven through the GPIO
// set/clear registers, as TFT_eSPI's parallel driver does; the panel latches a byte on WR's rising edge.
#include "soc/gpio_struct.h"
const uint8_t D[8] = {39, 40, 41, 42, 45, 46, 47, 48};
const int WR = 8, RD = 9, DC = 7, CS = 6, RST = 5, BL = 38, PWR = 15;
const int W = 170, H = 320, XOFF = 35;
uint32_t dataMask = 0;                                    // GPIO 32..48 are in the high bank (out1)
void wr(uint8_t b) {
  uint32_t set = 0;
  for (int i = 0; i < 8; i++) if (b >> i & 1) set |= 1u << (D[i] - 32);
  GPIO.out_w1tc = 1u << WR;                               // WR low
  GPIO.out1_w1tc.val = dataMask;                          // the byte on D0..D7
  GPIO.out1_w1ts.val = set;
  GPIO.out_w1ts = 1u << WR;                               // WR high: latched
}
void cmd(uint8_t c) { digitalWrite(DC, LOW); wr(c); digitalWrite(DC, HIGH); }
void window(int x0, int y0, int x1, int y1) {
  cmd(0x2A); wr((x0 + XOFF) >> 8); wr(x0 + XOFF); wr((x1 + XOFF) >> 8); wr(x1 + XOFF);
  cmd(0x2B); wr(y0 >> 8); wr(y0); wr(y1 >> 8); wr(y1);
  cmd(0x2C);
}
void fill(int x, int y, int w, int h, uint16_t c) {
  window(x, y, x + w - 1, y + h - 1);
  for (long n = (long)w * h; n > 0; n--) { wr(c >> 8); wr(c); }
}
void setup() {
  Serial.begin(115200);
  pinMode(PWR, OUTPUT); digitalWrite(PWR, HIGH);
  for (int p : D) { pinMode(p, OUTPUT); dataMask |= 1u << (p - 32); }
  for (int p : {WR, RD, DC, CS, RST, BL}) { pinMode(p, OUTPUT); digitalWrite(p, HIGH); }
  pinMode(0, INPUT_PULLUP); pinMode(14, INPUT_PULLUP);
  digitalWrite(RST, LOW); delay(10); digitalWrite(RST, HIGH); delay(120);
  digitalWrite(CS, LOW);
  cmd(0x11); delay(120);                                  // out of sleep
  cmd(0x3A); wr(0x55);                                    // 16-bit colour
  cmd(0x36); wr(0x00);
  cmd(0x21);                                              // IPS: inverted
  cmd(0x29);                                              // on
  fill(0, 0, W, H, 0x0000);
  fill(10, 10, W - 20, 60, 0xF800);                        // red
  fill(10, 90, W - 20, 60, 0x07E0);                        // green
  fill(10, 170, W - 20, 60, 0x001F);                       // blue
  Serial.println("t-display ready");
}
void loop() {
  static bool was = false;
  bool now = digitalRead(14) == LOW;
  if (now && !was) { fill(10, 250, W - 20, 60, 0xFFE0); Serial.println("right button"); }
  if (!now && was) fill(10, 250, W - 20, 60, 0x0000);
  was = now;
  delay(20);
}
"""

XIAO_S3 = r"""// Seeed XIAO ESP32-S3: the user LED on GPIO21 (LED_BUILTIN, on when LOW) blinks; the BOOT button (GPIO0) makes it
// fast. Pins D0..D10 are GPIO 1-6, 43, 44, 7, 8, 9; I2C on D4/D5 (5/6), SPI on D8-D10 (7/8/9).
const int LED = LED_BUILTIN, BOOT = 0;
void setup() {
  Serial.begin(115200);
  pinMode(LED, OUTPUT);
  pinMode(BOOT, INPUT_PULLUP);
  Serial.println("xiao ready");
}
void loop() {
  static int n = 0;
  bool fast = digitalRead(BOOT) == LOW;
  digitalWrite(LED, LOW);  delay(fast ? 100 : 500);
  digitalWrite(LED, HIGH); delay(fast ? 100 : 500);
  Serial.printf("blink %d%s\n", ++n, fast ? " (fast)" : "");
}
"""

CARDPUTER = r"""// M5Stack Cardputer: StampS3, ST7789 135x240 on SPI (MOSI 35, SCK 36, CS 37, DC 34, RST 33, backlight 38),
// the keyboard: GPIO 8, 9, 11 select one of 8 lines through a 74HC138, GPIO 13, 15, 3, 4, 5, 6, 7 read it
// (low = pressed). The scan and the key layout are the ones M5Cardputer's Keyboard library uses.
#include <SPI.h>
#include <Adafruit_ST7789.h>
Adafruit_ST7789 tft(&SPI, 37, 34, 33);
const int OUT[3] = {8, 9, 11}, IN[7] = {13, 15, 3, 4, 5, 6, 7};
const char *KEYS[4][14] = {
  {"`", "1", "2", "3", "4", "5", "6", "7", "8", "9", "0", "-", "=", "BKSP"},
  {"TAB", "q", "w", "e", "r", "t", "y", "u", "i", "o", "p", "[", "]", "\\"},
  {"FN", "SHIFT", "a", "s", "d", "f", "g", "h", "j", "k", "l", ";", "'", "ENTER"},
  {"CTRL", "OPT", "ALT", "z", "x", "c", "v", "b", "n", "m", ",", ".", "/", "SPACE"}};
String line;
bool was[4][14];
void setup() {
  Serial.begin(115200);
  for (int p : OUT) pinMode(p, OUTPUT);
  for (int p : IN) pinMode(p, INPUT_PULLUP);
  pinMode(38, OUTPUT); digitalWrite(38, HIGH);
  SPI.begin(36, 39, 35, 37);
  tft.init(135, 240);
  tft.setRotation(1);
  tft.fillScreen(ST77XX_BLACK);
  tft.setTextColor(ST77XX_ORANGE); tft.setTextSize(2);
  tft.setCursor(6, 6); tft.print("Cardputer");
  Serial.println("cardputer ready");
}
void loop() {
  bool now[4][14] = {};
  for (int i = 0; i < 8; i++) {
    for (int b = 0; b < 3; b++) digitalWrite(OUT[b], (i >> b) & 1);
    delayMicroseconds(5);
    for (int j = 0; j < 7; j++) if (!digitalRead(IN[j])) {
      int x = i > 3 ? 2 * j : 2 * j + 1, y = 3 - (i > 3 ? i - 4 : i);
      now[y][x] = true;
    }
  }
  for (int y = 0; y < 4; y++) for (int x = 0; x < 14; x++) {
    if (now[y][x] && !was[y][x]) {
      String k = KEYS[y][x];
      if (k == "ENTER") { Serial.printf("line: %s\n", line.c_str()); line = ""; }
      else if (k == "BKSP") { if (line.length()) line.remove(line.length() - 1); }
      else if (k == "SPACE") line += ' ';
      else if (k.length() == 1) line += k;
      tft.fillRect(0, 40, 240, 20, ST77XX_BLACK); tft.setTextColor(ST77XX_WHITE); tft.setCursor(6, 40); tft.print(line);
    }
    was[y][x] = now[y][x];
  }
  delay(10);
}
"""

S3_BOX_3 = r"""// Espressif ESP32-S3-BOX-3: a 2.4" 320x240 ILI9342C on SPI (SCLK 7, MOSI 6, CS 5, DC 4, RST 48, backlight 47),
// the GT911 touch on I2C (SDA 8, SCL 18, INT 3; its reset shared with the display's), the BOOT button on GPIO0.
// (The ILI9342C takes the ILI9341's commands.) Touch the screen: a dot where you touch.
#include <SPI.h>
#include <Adafruit_ILI9341.h>
#include <TAMC_GT911.h>
Adafruit_ILI9341 tft(&SPI, 4, 5, 48);
TAMC_GT911 touch(8, 18, 3, 48, 240, 320);       // the glass: 240 x 320, portrait
int presses = 0;
void setup() {
  Serial.begin(115200);
  pinMode(47, OUTPUT); digitalWrite(47, HIGH);
  pinMode(0, INPUT_PULLUP);
  touch.begin();                                // (before the display: the reset line is shared)
  touch.setRotation(ROTATION_INVERTED);         // the glass's own coordinates, turned to the screen below
  SPI.begin(7, -1, 6, 5);
  tft.begin(40000000);
  tft.setRotation(1);
  tft.fillScreen(ILI9341_NAVY);
  tft.setTextColor(ILI9341_WHITE); tft.setTextSize(3);
  tft.setCursor(16, 16); tft.print("ESP32-S3-BOX-3");
  tft.setTextSize(2); tft.setTextColor(ILI9341_YELLOW);
  tft.setCursor(16, 60); tft.print("press BOOT, or touch");
  Serial.println("box ready");
}
void loop() {
  static bool was = false;
  bool down = digitalRead(0) == LOW;
  if (down && !was) {
    presses++;
    tft.fillRect(16, 100, 288, 40, ILI9341_NAVY);
    tft.setCursor(16, 100); tft.setTextColor(ILI9341_GREEN); tft.setTextSize(3);
    tft.printf("pressed %d", presses);
    Serial.printf("pressed %d\n", presses);
  }
  was = down;
  touch.read();
  if (touch.isTouched) {                        // the glass is portrait, the screen landscape
    int x = touch.points[0].y, y = 239 - touch.points[0].x;
    tft.fillCircle(x, y, 6, ILI9341_ORANGE);
    Serial.printf("touch %d %d\n", x, y);
  }
  delay(10);
}
"""

CYD = r"""// ESP32-2432S028 "cheap yellow display": ILI9341 on HSPI (14/13/12, CS 15, DC 2, backlight 21),
// XPT2046 touch on its own SPI (25/32/39, CS 33, IRQ 36), RGB LED on 4/16/17 (LOW = on), light sensor on 34.
#include <SPI.h>
#include <Adafruit_ILI9341.h>
#include <XPT2046_Touchscreen.h>
SPIClass hspi(HSPI), vspi(VSPI);
Adafruit_ILI9341 tft(&hspi, 2, 15, -1);
XPT2046_Touchscreen ts(33, 36);
void setup() {
  Serial.begin(115200);
  pinMode(21, OUTPUT); digitalWrite(21, HIGH);
  for (int p : {4, 16, 17}) { pinMode(p, OUTPUT); digitalWrite(p, HIGH); }
  hspi.begin(14, 12, 13, 15);
  tft.begin();
  tft.setRotation(1);
  tft.fillScreen(ILI9341_BLACK);
  tft.setTextColor(ILI9341_YELLOW); tft.setTextSize(2);
  tft.setCursor(10, 10); tft.print("Cheap Yellow Display");
  tft.setTextSize(1); tft.setTextColor(ILI9341_WHITE);
  tft.setCursor(10, 34); tft.print("touch the screen to draw");
  vspi.begin(25, 39, 32, 33);
  ts.begin(vspi);
  ts.setRotation(1);
  Serial.println("cyd ready");
}
void loop() {
  if (ts.touched()) {
    TS_Point p = ts.getPoint();
    int x = map(p.x, 200, 3900, 0, 320), y = map(p.y, 200, 3900, 0, 240);
    tft.fillCircle(x, y, 3, ILI9341_CYAN);
    digitalWrite(4, LOW);
    Serial.printf("touch %d %d\n", x, y);
  } else digitalWrite(4, HIGH);
  static uint32_t t = 0;
  if (millis() - t > 1000) { t = millis(); tft.fillRect(10, 220, 120, 10, ILI9341_BLACK); tft.setCursor(10, 220); tft.printf("light %d", analogRead(34)); }
  delay(20);
}
"""


def apply_template(proj, name: str) -> None:
    if name not in TEMPLATES:
        raise ValueError(f"unknown template '{name}'. Known: {', '.join(TEMPLATES)}")
    if name == "heltec-v3":
        proj.data["board"] = "esp32s3-devkitc-1"
    elif name == "cyd":
        proj.data["board"] = "esp32-devkitc"
    elif name == "t-deck":
        proj.data["board"] = "esp32s3-devkitc-1-n16r8"
    elif name in ("cardputer", "cardputer-adv"):
        proj.data["board"] = "m5stamp-s3"
    elif name == "xiao-s3":
        proj.data["board"] = "xiao-esp32s3"
    elif name in ("t-display-s3", "s3-box-3"):
        proj.data["board"] = "esp32s3-devkitc-1-n16r8"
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
    elif name == "heltec-v3":
        proj.add_part("ssd1306", {"sda": 17, "scl": 18}, "oled", x=420, y=40)
        proj.add_part("button", {"io": 0}, "prg", x=420, y=250)
        proj.add_part("led", {"a": 35}, "led", x=560, y=250)
        proj.part("led")["color"] = "#ffffff"
        proj.add_part("sx1262", {"sclk": 9, "mosi": 10, "miso": 11, "cs": 8, "rst": 12, "busy": 13, "dio1": 14}, "lora", x=780, y=40)
        code = HELTEC_V3
    elif name == "t-deck":
        proj.add_part("st7789", {"sclk": 40, "mosi": 41, "miso": 38, "cs": 12, "dc": 11, "bl": 42}, "tft", x=420, y=40)
        proj.add_part("tdeck_keyboard", {"sda": 18, "scl": 8}, "keyboard", x=740, y=40)
        for i, (n, g) in enumerate((("ball_up", 3), ("ball_down", 15), ("ball_left", 1), ("ball_right", 2), ("ball_click", 0))):
            proj.add_part("button", {"io": g}, n, x=740 + (i % 3) * 90, y=140 + (i // 3) * 80)
        code = TDECK
    elif name == "cardputer":
        proj.add_part("st7789", {"sclk": 36, "mosi": 35, "cs": 37, "dc": 34, "rst": 33, "bl": 38}, "tft", x=420, y=40)
        for k, v in {"width": 135, "height": 240, "x_offset": 52, "y_offset": 40}.items():
            proj.part("tft")[k] = v
        pins = {"a0": 8, "a1": 9, "a2": 11}
        pins.update({f"c{i}": g for i, g in enumerate((13, 15, 3, 4, 5, 6, 7))})
        proj.add_part("cardputer_keyboard", pins, "keyboard", x=420, y=320)
        code = CARDPUTER
    elif name == "cardputer-adv":
        proj.add_part("st7789", {"sclk": 36, "mosi": 35, "cs": 37, "dc": 34, "rst": 33, "bl": 38}, "tft", x=420, y=40)
        for k, v in {"width": 135, "height": 240, "x_offset": 52, "y_offset": 40}.items():
            proj.part("tft")[k] = v
        proj.add_part("tca8418", {"sda": 8, "scl": 9, "int": 11}, "kbd", x=740, y=40)
        proj.part("kbd")["pullups"] = True                  # (the board has them)
        # the 4 x 14 keyboard on the TCA8418's 7 rows x 8 columns: controller (row r, column c) is the key in row
        # c % 4, column 2r (c < 4) or 2r + 1 (c >= 4) - two keypads, at columns 0 and 4
        for half, col0 in (("keys_left", 0), ("keys_right", 4)):
            base, shift, fn = [], [], []
            for r in range(7):
                for c in range(4):
                    pr, pc = c, 2 * r + (1 if col0 else 0)
                    base.append(ADV_KEYS[pr][pc]); shift.append(ADV_SHIFT[pr][pc]); fn.append(ADV_FN.get(ADV_KEYS[pr][pc], ""))
            proj.add_part("keypad", {}, half, x=420 + (col0 // 4) * 220, y=320)
            q = proj.part(half)
            q.update({"keys": " ".join(base), "shift": shift, "fn": fn, "ctrl": "kbd", "row0": 0, "col0": col0})
        code = CARDPUTER_ADV
    elif name == "t-display-s3":
        pins = {f"d{i}": g for i, g in enumerate((39, 40, 41, 42, 45, 46, 47, 48))}
        pins.update({"wr": 8, "rd": 9, "dc": 7, "cs": 6, "rst": 5, "bl": 38})
        proj.add_part("st7789_par8", pins, "tft", x=420, y=40)
        proj.add_part("button", {"io": 0}, "btn_left", x=620, y=40)
        proj.add_part("button", {"io": 14}, "btn_right", x=620, y=140)
        code = T_DISPLAY_S3
    elif name == "s3-box-3":
        proj.add_part("ili9341", {"sclk": 7, "mosi": 6, "cs": 5, "dc": 4, "rst": 48, "bl": 47}, "lcd", x=420, y=40)
        proj.add_part("button", {"io": 0}, "boot", x=800, y=40)
        proj.add_part("gt911", {"sda": 8, "scl": 18, "irq": 3}, "touch", {"display": "lcd"}, x=800, y=140)
        code = S3_BOX_3
    elif name == "xiao-s3":
        proj.add_part("led", {"a": 21}, "user_led", x=420, y=40)
        proj.part("user_led").update({"active": "low", "color": "#ffcc00"})
        proj.add_part("button", {"io": 0}, "boot", x=420, y=140)
        code = XIAO_S3
    elif name == "cyd":
        proj.add_part("ili9341", {"sclk": 14, "mosi": 13, "miso": 12, "cs": 15, "dc": 2, "bl": 21}, "tft", x=420, y=40)
        proj.add_part("xpt2046", {"sclk": 25, "mosi": 32, "miso": 39, "cs": 33, "irq": 36}, "touch", x=800, y=40)
        proj.part("touch")["display"] = "tft"
        proj.add_part("rgb_led", {"r": 4, "g": 16, "b": 17}, "rgb", x=800, y=160)
        proj.part("rgb")["common"] = "anode"
        proj.add_part("ldr", {"sig": 34}, "light", x=800, y=260)
        code = CYD
    elif name == "webserver":
        proj.add_part("led", {"a": 5}, "led1", x=420, y=40)
        proj.data["sim"]["wifi"] = [{"ssid": "espsim", "psk": "espsim-pass"}]
        proj.data["sim"]["hostfwd"] = ["8080:80"]
        code = WEBSERVER
    if name in MPY_TEMPLATES:
        proj.add_part("led", {"a": 5}, "led1", x=420, y=40)
        proj.add_part("button", {"io": 0}, "btn1", x=420, y=140)
        proj.sketch_dir.mkdir(parents=True, exist_ok=True)
        (proj.sketch_dir / "main.py").write_text(MPY_BLINK)
        return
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
