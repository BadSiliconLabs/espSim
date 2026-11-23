// The remote: a button; each press is sent over ESP-NOW to every board around (no Wi-Fi network needed).
#include <WiFi.h>
#include <esp_now.h>

const int BUTTON = 4;                                       // to GND, with the internal pull-up
uint8_t everyone[6] = {0xff, 0xff, 0xff, 0xff, 0xff, 0xff};

void setup() {
  Serial.begin(115200);
  pinMode(BUTTON, INPUT_PULLUP);
  WiFi.mode(WIFI_STA);
  if (esp_now_init() != ESP_OK) { Serial.println("ESP-NOW failed"); return; }
  esp_now_peer_info_t peer = {};
  memcpy(peer.peer_addr, everyone, 6);
  esp_now_add_peer(&peer);
  Serial.println("remote ready: press the button");
}

void loop() {
  static bool was = HIGH;
  bool now = digitalRead(BUTTON);
  if (was == HIGH && now == LOW) {                          // pressed
    const char msg[] = "toggle";
    esp_now_send(everyone, (const uint8_t *)msg, sizeof msg - 1);
    Serial.println("sent toggle");
  }
  was = now;
  delay(10);
}
