// The lamp: toggles its LED when a remote's ESP-NOW message says so.
#include <WiFi.h>
#include <esp_now.h>

const int LED = 5;
volatile bool toggle = false;

void onReceive(const esp_now_recv_info_t *info, const uint8_t *data, int len) {
  if (len == 6 && memcmp(data, "toggle", 6) == 0) toggle = true;   // handled in loop(), not in the Wi-Fi task
}

void setup() {
  Serial.begin(115200);
  pinMode(LED, OUTPUT);
  WiFi.mode(WIFI_STA);
  if (esp_now_init() != ESP_OK) { Serial.println("ESP-NOW failed"); return; }
  esp_now_register_recv_cb(onReceive);
  Serial.println("lamp ready");
}

void loop() {
  if (toggle) {
    toggle = false;
    digitalWrite(LED, !digitalRead(LED));
    Serial.printf("lamp %s\n", digitalRead(LED) ? "on" : "off");
  }
  delay(5);
}
