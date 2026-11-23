// espSim sensor demo: BME280 + MPU6050 + DHT22 + DS18B20 + HC-SR04 + ILI9341 with XPT2046 touch
#include <Wire.h>
#include <SPI.h>
#include <Adafruit_BME280.h>
#include <Adafruit_MPU6050.h>
#include <DHT.h>
#include <OneWire.h>
#include <DallasTemperature.h>
#include <Adafruit_GFX.h>
#include <Adafruit_ILI9341.h>
#include <XPT2046_Touchscreen.h>

#define DHT_PIN 4
#define OW_PIN 5
#define TRIG_PIN 6
#define ECHO_PIN 7
#define TFT_CS 10
#define TFT_DC 2
#define TFT_RST 3
#define TOUCH_CS 15
#define TOUCH_IRQ 16

Adafruit_BME280 bme;
Adafruit_MPU6050 mpu;
DHT dht(DHT_PIN, DHT22);
OneWire ow(OW_PIN);
DallasTemperature ds(&ow);
Adafruit_ILI9341 tft(TFT_CS, TFT_DC, TFT_RST);
XPT2046_Touchscreen ts(TOUCH_CS, TOUCH_IRQ);

void setup() {
  Serial.begin(115200);
  Wire.begin(8, 9);
  SPI.begin(12, 13, 11);
  Serial.printf("bme %d\n", bme.begin(0x76));
  Serial.printf("mpu %d\n", mpu.begin());
  dht.begin();
  ds.begin();
  Serial.printf("ds18b20 devices %d\n", ds.getDeviceCount());
  pinMode(TRIG_PIN, OUTPUT);
  pinMode(ECHO_PIN, INPUT);
  tft.begin();
  tft.setRotation(1);
  tft.fillScreen(ILI9341_BLACK);
  tft.setTextColor(ILI9341_DARKGREY); tft.setTextSize(2);
  tft.setCursor(70, 110); tft.print("touch to draw");     // the XPT2046 draws a dot where the screen is touched
  Serial.printf("xpt %d\n", ts.begin());
  Serial.println("sensors ready");
}

void loop() {
  sensors_event_t a, g, t;
  mpu.getEvent(&a, &g, &t);
  ds.requestTemperatures();
  digitalWrite(TRIG_PIN, LOW); delayMicroseconds(2);
  digitalWrite(TRIG_PIN, HIGH); delayMicroseconds(10);
  digitalWrite(TRIG_PIN, LOW);
  long us = pulseIn(ECHO_PIN, HIGH, 30000);
  Serial.printf("BME T=%.2f H=%.1f P=%.1f | MPU az=%.2f gx=%.1f | DHT T=%.1f H=%.1f | DS T=%.2f | SR04 %.1f cm\n",
                bme.readTemperature(), bme.readHumidity(), bme.readPressure() / 100.0, a.acceleration.z / 9.80665,
                g.gyro.x * 57.2958, dht.readTemperature(), dht.readHumidity(), ds.getTempCByIndex(0), us / 58.31);
  if (ts.touched()) { TS_Point p = ts.getPoint(); Serial.printf("XPT touch %d %d\n", p.x, p.y); tft.fillCircle(map(p.x, 200, 3900, 0, 319), map(p.y, 200, 3900, 0, 239), 4, ILI9341_YELLOW); }
  delay(500);
}
