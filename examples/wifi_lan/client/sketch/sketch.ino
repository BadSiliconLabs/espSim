// The client: finds the server by its UDP broadcast, then calls its web page each time the button is pressed.
#include <WiFi.h>
#include <HTTPClient.h>
#include <WiFiUdp.h>

const int BUTTON = 4;
WiFiUDP udp;
String serverIp;
bool last = HIGH;

void setup() {
  Serial.begin(115200);
  pinMode(BUTTON, INPUT_PULLUP);
  WiFi.begin("espsim");
  while (WiFi.status() != WL_CONNECTED) delay(100);
  Serial.printf("client at %s\n", WiFi.localIP().toString().c_str());
  udp.begin(4210);
}

void loop() {
  if (udp.parsePacket()) {
    char buf[64] = {0};
    udp.read(buf, sizeof buf - 1);
    String msg(buf);
    if (msg.startsWith("lamp-server ") && serverIp.isEmpty()) {
      serverIp = msg.substring(12);
      Serial.printf("found the server at %s\n", serverIp.c_str());
    }
  }
  bool now = digitalRead(BUTTON);
  if (last == HIGH && now == LOW && !serverIp.isEmpty()) {
    HTTPClient http;
    http.begin("http://" + serverIp + "/toggle");
    int code = http.GET();
    Serial.printf("GET /toggle -> %d %s\n", code, code > 0 ? http.getString().c_str() : "");
    http.end();
  }
  last = now;
  delay(10);
}
