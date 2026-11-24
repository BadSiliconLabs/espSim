// The server: a web page on port 80 that switches its LED (/toggle), and a UDP broadcast every second
// so other boards on the network can find it.
#include <WiFi.h>
#include <WebServer.h>
#include <WiFiUdp.h>

const int LED = 5;
WebServer server(80);
WiFiUDP udp;
bool on = false;
unsigned long lastAnnounce = 0;

void setup() {
  Serial.begin(115200);
  pinMode(LED, OUTPUT);
  WiFi.begin("espsim");
  while (WiFi.status() != WL_CONNECTED) delay(100);
  Serial.printf("server at %s\n", WiFi.localIP().toString().c_str());
  server.on("/toggle", [] {
    on = !on;
    digitalWrite(LED, on);
    Serial.printf("toggled by %s: %s\n", server.client().remoteIP().toString().c_str(), on ? "on" : "off");
    server.send(200, "text/plain", on ? "on" : "off");
  });
  server.begin();
}

void loop() {
  server.handleClient();
  if (millis() - lastAnnounce > 1000) {
    lastAnnounce = millis();
    udp.beginPacket(IPAddress(255, 255, 255, 255), 4210);
    udp.print("lamp-server " + WiFi.localIP().toString());
    udp.endPacket();
  }
  delay(2);
}
