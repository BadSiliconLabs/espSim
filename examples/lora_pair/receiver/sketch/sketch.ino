// LoRa receiver: listens with the sender's settings and prints each packet with its RSSI and SNR.
#include <RadioLib.h>
SX1262 radio = new Module(8, 14, 12, 13);      // NSS, DIO1, NRST, BUSY
volatile bool got = false;
void IRAM_ATTR onDio1() { got = true; }
void setup() {
  Serial.begin(115200);
  SPI.begin(9, 11, 10, 8);
  ConfigLoRa_t cfg;
  cfg.frequency = RADIOLIB_UNIT_MEGA(868);
  cfg.spreadingFactor = 9;
  cfg.power = 14;
  int st = radio.begin(cfg);
  radio.setDio1Action(onDio1);
  radio.startReceive();
  Serial.printf("receiver ready (%d)\n", st);
}
void loop() {
  if (!got) { delay(5); return; }
  got = false;
  String s;
  int st = radio.readData(s);
  if (st == RADIOLIB_ERR_NONE) Serial.printf("got '%s' rssi %.0f dBm snr %.1f dB\n", s.c_str(), radio.getRSSI(), radio.getSNR());
  radio.startReceive();
}
