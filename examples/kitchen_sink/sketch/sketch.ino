// espSim kitchen-sink demo: ILI9341 + SSD1306 + LCD1602 + NeoPixel + LED + button + servo (LEDC) + pot
#include <SPI.h>
#include <Wire.h>
#include <Adafruit_GFX.h>
#include <Adafruit_ILI9341.h>
#include <Adafruit_SSD1306.h>
#include <LiquidCrystal_I2C.h>
#include <Adafruit_NeoPixel.h>

#define TFT_SCLK 12
#define TFT_MOSI 11
#define TFT_MISO 13
#define TFT_CS   10
#define TFT_DC    9
#define TFT_RST   14
#define LED_PIN   5
#define BTN_PIN   0
#define PIX_PIN  48
#define SERVO_PIN 4
#define POT_PIN   1

Adafruit_ILI9341 tft(TFT_CS, TFT_DC, TFT_RST);
Adafruit_SSD1306 oled(128, 64, &Wire, -1);
LiquidCrystal_I2C lcd(0x27, 16, 2);
Adafruit_NeoPixel strip(8, PIX_PIN, NEO_GRB + NEO_KHZ800);
int presses = 0;
bool lastBtn = true;

void setup() {
  Serial.begin(115200);
  pinMode(LED_PIN, OUTPUT);
  pinMode(BTN_PIN, INPUT_PULLUP);
  SPI.begin(TFT_SCLK, TFT_MISO, TFT_MOSI, TFT_CS);
  tft.begin();
  tft.setRotation(1);
  tft.fillScreen(ILI9341_NAVY);
  tft.setTextColor(ILI9341_YELLOW);
  tft.setTextSize(3);
  tft.setCursor(20, 20);
  tft.println("espSim");
  tft.fillCircle(240, 160, 50, ILI9341_RED);
  tft.fillRect(20, 180, 120, 40, ILI9341_GREEN);
  Wire.begin(8, 7);
  if (!oled.begin(SSD1306_SWITCHCAPVCC, 0x3C)) Serial.println("oled fail");
  oled.clearDisplay();
  oled.setTextColor(SSD1306_WHITE);
  oled.setTextSize(2);
  oled.setCursor(0, 0);
  oled.println("OLED ok");
  oled.drawRect(0, 30, 128, 34, SSD1306_WHITE);
  oled.display();
  lcd.init();
  lcd.backlight();
  lcd.setCursor(0, 0);
  lcd.print("Hello LCD1602");
  strip.begin();
  ledcAttach(SERVO_PIN, 50, 14);   // servo: 50 Hz, 14-bit duty
  Serial.println("setup done");
}

void loop() {
  static int n = 0;
  digitalWrite(LED_PIN, n & 1);
  for (int i = 0; i < 8; i++) strip.setPixelColor(i, (i == n % 8) ? strip.Color(255, 0, 0) : strip.Color(0, 0, 40));
  strip.show();
  int pot = analogRead(POT_PIN);
  int us = map(pot, 0, 4095, 500, 2500);       // pulse width for 0..180 degrees
  ledcWrite(SERVO_PIN, (uint32_t)us * 16384 / 20000);
  bool b = digitalRead(BTN_PIN);
  if (!b && lastBtn) { presses++; Serial.printf("button pressed %d\n", presses); }
  lastBtn = b;
  lcd.setCursor(0, 1);
  lcd.printf("n=%d p=%d   ", n, presses);
  Serial.printf("tick %d pot=%d\n", n++, pot);
  delay(200);
}
