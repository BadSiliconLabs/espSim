// LoRa sender: an SX1262 (Heltec WiFi LoRa 32 V3 pins) sends "ping N" every second, 868 MHz, SF9, 125 kHz.
// RadioLib 8. The other board in this system (receiver) hears it: espSim carries packets between SX1262 radios.
#include <RadioLib.h>
SX1262 radio = new Module(8, 14, 12, 13);      // NSS, DIO1, NRST, BUSY
int n = 0;
void setup() {
  Serial.begin(115200);
  SPI.begin(9, 11, 10, 8);                     // SCK, MISO, MOSI, NSS
  ConfigLoRa_t cfg;
  cfg.frequency = RADIOLIB_UNIT_MEGA(868);
  cfg.spreadingFactor = 9;
  cfg.power = 14;
  Serial.printf("sender ready (%d)\n", radio.begin(cfg));
}
void loop() {
  String msg = "ping " + String(++n);
  int st = radio.transmit(msg);
  Serial.printf("sent '%s' (%d)\n", msg.c_str(), st);
  delay(1000);
}
