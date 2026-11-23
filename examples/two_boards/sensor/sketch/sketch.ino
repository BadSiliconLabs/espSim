// The sensor board: reads the knob and sends it to the display board over UART1 (TX 17 -> the other's RX 18).
const int KNOB = 4;

void setup() {
  Serial.begin(115200);
  Serial1.begin(115200, SERIAL_8N1, 18, 17);       // RX 18, TX 17
  Serial.println("sensor ready");
}

void loop() {
  static int last = -1;
  static uint32_t sentAt = 0;
  int v = analogRead(KNOB);                        // 0..4095
  // when it moves, and every half second anyway (the other board may have started later and missed it)
  if (abs(v - last) > 8 || millis() - sentAt > 500) {
    last = v;
    sentAt = millis();
    Serial1.printf("knob %d\n", v);
    Serial.printf("sent knob %d\n", v);
  }
  delay(50);
}
