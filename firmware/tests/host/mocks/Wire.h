#pragma once
#include "Arduino.h"

// Scripted TMP117: status 0 = ACK, 2 = NACK, 5 = timeout.
struct MockTmp117 {
  uint8_t status = 0;
  uint16_t result = 25 * 128;
  uint16_t deviceId = 0x1117;
  int idReads = 0;
  int resultReads = 0;
};
inline MockTmp117 g_tmp;

class TwoWire {
 public:
  void begin() {}
  void setWireTimeout(unsigned long, bool) {}
  void clearWireTimeoutFlag() { timeout_ = false; }
  bool getWireTimeoutFlag() const { return timeout_; }
  void beginTransmission(uint8_t) {}
  void write(uint8_t reg) { reg_ = reg; }
  uint8_t endTransmission(bool) {
    if (g_tmp.status == 5) timeout_ = true;
    return g_tmp.status;
  }
  uint8_t requestFrom(uint8_t, uint8_t count) {
    uint16_t v = reg_ == 0x0F ? g_tmp.deviceId : g_tmp.result;
    (reg_ == 0x0F ? g_tmp.idReads : g_tmp.resultReads)++;
    bytes_[0] = v >> 8; bytes_[1] = v & 0xFF; pos_ = 0;
    return count;
  }
  int read() { return bytes_[pos_++]; }

 private:
  bool timeout_ = false;
  uint8_t reg_ = 0, pos_ = 0, bytes_[2] = {};
};
inline TwoWire Wire;
