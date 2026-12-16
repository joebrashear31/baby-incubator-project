#include <Arduino.h>

namespace {

constexpr uint8_t kGatePins[] = {9, 3, 5, 6, 10};
constexpr uint8_t kChannelCount = sizeof(kGatePins) / sizeof(kGatePins[0]);
constexpr unsigned long kOnTimeMs = 8000;

bool outputActive = false;
unsigned long startedAt = 0;

void allOff() {
  for (uint8_t pin : kGatePins) {
    digitalWrite(pin, LOW);
  }
  outputActive = false;
}

void printHelp() {
  Serial.println(F("USB-only MOSFET test. Disconnect 12 V, heaters, and fans."));
  Serial.println(F("Use one LED with a 1 kOhm resistor from Arduino 5 V to the Drain being tested."));
  Serial.println(F("Send 1-5 to turn on Q1-Q5 for 8 seconds. Send 0 to turn all off."));
  Serial.println(F("Channels: Q1=D9, Q2=D3, Q3=D5, Q4=D6, Q5=D10."));
}

void startChannel(uint8_t index) {
  allOff();
  digitalWrite(kGatePins[index], HIGH);
  startedAt = millis();
  outputActive = true;

  Serial.print(F("Q"));
  Serial.print(index + 1);
  Serial.print(F(" ON at D"));
  Serial.print(kGatePins[index]);
  Serial.println(F(" for 8 s. All other channels OFF."));
}

}  // namespace

void setup() {
  for (uint8_t pin : kGatePins) {
    digitalWrite(pin, LOW);
    pinMode(pin, OUTPUT);
  }
  Serial.begin(115200);
  printHelp();
}

void loop() {
  if (outputActive && millis() - startedAt >= kOnTimeMs) {
    allOff();
    Serial.println(F("Timer expired. All channels OFF."));
  }

  if (Serial.available() == 0) {
    return;
  }

  const int command = Serial.read();
  if (command >= '1' && command < '1' + kChannelCount) {
    startChannel(static_cast<uint8_t>(command - '1'));
  } else if (command == '0') {
    allOff();
    Serial.println(F("All channels OFF."));
  } else if (command == '?') {
    printHelp();
  }
}
