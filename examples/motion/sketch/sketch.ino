// espSim demo: MAX7219 matrix chain (MD_MAX72XX), TM1637 display, rotary encoder (PCNT), A4988 and 28BYJ-48 steppers
#include <MD_MAX72xx.h>
#include <TM1637Display.h>
#include <ESP32Encoder.h>
#include <AccelStepper.h>

MD_MAX72XX matrix(MD_MAX72XX::GENERIC_HW, 11, 12, 10, 2);   // DIN, CLK, CS, 2 modules (bit-banged)
TM1637Display segs(13, 14);                // CLK, DIO
ESP32Encoder knob;
AccelStepper nema(AccelStepper::DRIVER, 4, 5);              // STEP, DIR
AccelStepper geared(AccelStepper::HALF4WIRE, 15, 17, 16, 18);  // IN1, IN3, IN2, IN4 (28BYJ-48 order)

void setup() {
  Serial.begin(115200);
  matrix.begin();
  matrix.control(MD_MAX72XX::INTENSITY, 8);
  matrix.clear();
  segs.setBrightness(7);
  knob.attachHalfQuad(7, 6);                 // DT, CLK (ESP32Encoder order for a KY-040)
  pinMode(8, INPUT_PULLUP);                  // encoder switch
  nema.setMaxSpeed(800); nema.setAcceleration(4000); nema.moveTo(100);       // half a turn
  geared.setMaxSpeed(1000); geared.setAcceleration(2000); geared.moveTo(1024); // a quarter turn
  Serial.println("motion ready");
}

void loop() {
  static uint32_t t = 0;
  nema.run(); geared.run();
  if (millis() - t < 100) return;
  t = millis();
  long pos = knob.getCount() / 2;
  segs.showNumberDec(pos, false);
  for (int r = 0; r < 8; r++) { matrix.setRow(0, r, (1 << ((pos + r) & 7))); matrix.setRow(1, r, r == (pos & 7) ? 0xff : 0); }
  static long last = -999; static bool lastSw = true;
  bool sw = digitalRead(8);
  if (pos != last || sw != lastSw) { Serial.printf("knob %ld sw %d nema %ld geared %ld\n", pos, !sw, nema.currentPosition(), geared.currentPosition()); last = pos; lastSw = sw; }
}
