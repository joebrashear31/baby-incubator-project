#pragma once
#include "Arduino.h"
#include "OneWire.h"

typedef uint8_t DeviceAddress[8];
#define DS18B20MODEL 0x28
#define DEVICE_DISCONNECTED_C -127

// Scripted probes: index 0 = far (DS18B20 #1), index 1 = plate (DS18B20 #2).
inline int g_probeCount = 2;
inline float g_probeC[4] = {25.0F, 25.0F, 25.0F, 25.0F};

class DallasTemperature {
 public:
  explicit DallasTemperature(OneWire *) {}
  void begin() {}
  void setWaitForConversion(bool) {}
  uint8_t getDeviceCount() { return g_probeCount; }
  bool getAddress(uint8_t *address, uint8_t index) {
    memset(address, 0, 8); address[0] = DS18B20MODEL; address[7] = index; return true;
  }
  float getTempC(const uint8_t *address) { return g_probeC[address[7]]; }
  void requestTemperatures() {}
};
