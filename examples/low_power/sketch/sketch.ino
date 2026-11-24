// A battery sensor node: wake, measure, report, light-sleep. Simulation > Power estimate (or the energy tool)
// shows the average current with the sleeps counted, and how long the 1000 mAh cell lasts at it. Change
// SLEEP_MS or comment out the sleep to compare.
#include <Wire.h>
#include <Adafruit_BME280.h>
#include "esp_sleep.h"

const uint32_t SLEEP_MS = 2000;
Adafruit_BME280 bme;

void setup() {
  Serial.begin(115200);
  Wire.begin(8, 9);
  if (!bme.begin(0x76)) Serial.println("no BME280");
  // forced mode: one measurement on request, then the sensor sleeps too
  bme.setSampling(Adafruit_BME280::MODE_FORCED, Adafruit_BME280::SAMPLING_X1, Adafruit_BME280::SAMPLING_X1,
                  Adafruit_BME280::SAMPLING_X1, Adafruit_BME280::FILTER_OFF);
  Serial.println("sensor node ready");
}

void loop() {
  static uint32_t n = 0;
  bme.takeForcedMeasurement();
  Serial.printf("#%lu  %.2f C  %.1f %%  %.1f hPa\n", (unsigned long)++n, bme.readTemperature(), bme.readHumidity(),
                bme.readPressure() / 100.0);
  Serial.flush();                                          // let the text out before the clocks stop
  esp_sleep_enable_timer_wakeup(SLEEP_MS * 1000ULL);
  esp_light_sleep_start();
}
