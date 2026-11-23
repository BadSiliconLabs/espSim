// The display board: shows what the sensor board sends over UART1 on an OLED.
#include <Wire.h>
#include <Adafruit_GFX.h>
#include <Adafruit_SSD1306.h>

Adafruit_SSD1306 oled(128, 64, &Wire, -1);

void show(int v) {
  oled.clearDisplay();
  oled.setTextSize(1); oled.setCursor(0, 0); oled.print("from the sensor board");
  oled.setTextSize(2); oled.setCursor(0, 20); oled.print(v);
  oled.drawRect(0, 48, 128, 12, SSD1306_WHITE);
  oled.fillRect(2, 50, map(v, 0, 4095, 0, 124), 8, SSD1306_WHITE);
  oled.display();
}

void setup() {
  Serial.begin(115200);
  Serial1.begin(115200, SERIAL_8N1, 18, 17);       // RX 18, TX 17
  Wire.begin(8, 9);
  oled.begin(SSD1306_SWITCHCAPVCC, 0x3C);
  oled.setTextColor(SSD1306_WHITE);
  show(0);
  Serial.println("display ready");
}

void loop() {
  if (Serial1.available()) {
    String l = Serial1.readStringUntil('\n');
    if (l.startsWith("knob ")) { int v = l.substring(5).toInt(); show(v); Serial.printf("shows %d\n", v); }
  }
}
