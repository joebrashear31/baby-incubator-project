// Host-side tests for IncubatorMultiProbe.ino sensor fault handling.
// Runs the real sketch against scripted TMP117/DS18B20 readings. See run.sh.
#include "Arduino.h"
#ifndef SKETCH_PATH
#define SKETCH_PATH "../../IncubatorMultiProbe/IncubatorMultiProbe.ino"
#endif
#include SKETCH_PATH

#include <sys/wait.h>
#include <unistd.h>

#include <functional>
#include <sstream>
#include <vector>

namespace test {

enum Field { kAir = 1, kFar, kPlate, kPwm, kOn, kStatus, kTrigger = 9, kFanTarget = 11,
             kPhase = 14, kAirReason = 17, kFarReason, kPlateReason, kAirFails, kFarFails,
             kPlateFails };

int failures = 0;
#define CHECK(cond)                                                              \
  do {                                                                           \
    if (!(cond)) {                                                               \
      fprintf(stderr, "    FAIL %s:%d: %s\n", __FILE__, __LINE__, #cond);        \
      ++failures;                                                                \
    }                                                                            \
  } while (0)

std::vector<std::string> lastData;

std::vector<std::string> parseData(const std::string &out) {
  const size_t at = out.rfind("DATA,");
  if (at == std::string::npos) return {};
  std::string line = out.substr(at, out.find("\r\n", at) - at);
  std::vector<std::string> fields;
  std::stringstream stream(line);
  for (std::string field; std::getline(stream, field, ',');) fields.push_back(field);
  if (!line.empty() && line.back() == ',') fields.push_back("");
  return fields;
}

const std::string &field(Field f) {
  static const std::string missing = "<missing>";
  return static_cast<size_t>(f) < lastData.size() ? lastData[f] : missing;
}
int intField(Field f) { return atoi(field(f).c_str()); }

void setChamber(float c) { g_tmp.status = 0; g_tmp.result = static_cast<uint16_t>(lroundf(c * 128)); }
void setAll(float c) { setChamber(c); g_probeC[0] = g_probeC[1] = c; }
void failAll() { g_tmp.status = 2; g_probeC[0] = g_probeC[1] = DEVICE_DISCONNECTED_C; }

// Advances one sample period and returns that sample's serial output.
std::string step() {
  Serial.out.clear();
  g_millis += 1000;
  Serial.send("PING");
  loop();
  lastData = parseData(Serial.out);
  return Serial.out;
}

std::string command(const std::string &line) {
  Serial.out.clear();
  Serial.send(line);
  loop();
  return Serial.out;
}

void boot() {
  setAll(25.0F);
  setup();
  step();
}

// ---- Tests ---------------------------------------------------------------

void cyclePatternKeepsFullPower() {
  // Reproduces the 2026-12-15 log: every third sample all three sensors fail.
  boot();
  CHECK(command("HEAT 3700 3750").find("ACK,HEAT") != std::string::npos);
  for (int i = 1; i <= 12; ++i) {
    if (i % 3 == 0) failAll(); else setAll(25.0F);
    step();
    CHECK(intField(kPwm) == 255);
    CHECK(field(kOn) == "1");
  }
}

void fiveConsecutiveMissesStop() {
  boot();
  command("HEAT 3700 3750");
  g_probeC[0] = DEVICE_DISCONNECTED_C;
  for (int i = 1; i <= 4; ++i) {
    step();
    CHECK(field(kStatus) == "FAR_MISSING");
    CHECK(field(kFarReason) == "DISCONNECTED_OR_CRC");
    CHECK(intField(kFarFails) == i);
    CHECK(intField(kPwm) == 255);
  }
  const std::string out = step();
  CHECK(field(kStatus) == "FAR_TIMEOUT");
  CHECK(out.find("INFO,SENSOR_TIMEOUT,FAR,DISCONNECTED_OR_CRC") != std::string::npos);
  CHECK(intField(kPwm) == 0);
  CHECK(field(kOn) == "0");
  CHECK(g_pinValue[9] == 0 && g_pinValue[3] == 0 && g_pinValue[5] == 0 && g_pinValue[6] == 0);
}

void validReadingResetsCounter() {
  boot();
  command("HEAT 3700 3750");
  for (int round = 0; round < 2; ++round) {
    g_probeC[1] = DEVICE_DISCONNECTED_C;
    for (int i = 0; i < 4; ++i) step();
    CHECK(intField(kPlateFails) == 4);
    g_probeC[1] = 25.0F;
    step();
    CHECK(field(kStatus) == "OK");
    CHECK(intField(kPlateFails) == 0);
    CHECK(intField(kPwm) == 255);
  }
}

void spikeIsJumpNotShutdown() {
  // 85.69 / 111.87 C spikes seen in incubator-20261215-213929.csv.
  boot();
  command("OPEN 050 3675 3750");
  g_probeC[0] = 85.69F;
  g_probeC[1] = 111.87F;
  step();
  CHECK(field(kFarReason) == "JUMP");
  CHECK(field(kPlateReason) == "JUMP");
  CHECK(field(kStatus) == "FAR_MISSING");
  CHECK(field(kOn) == "1");
  setAll(25.0F);
  step();
  CHECK(field(kStatus) == "OK");
  CHECK(field(kOn) == "1");
}

void realOvertempLatches() {
  setAll(37.3F);
  setup();
  step();
  command("OPEN 050 3675 3750");
  step();
  g_probeC[0] = 37.6F;
  step();
  CHECK(field(kStatus) == "SHUTDOWN_LATCHED");
  CHECK(field(kTrigger) == "DS18B20 #1");
  CHECK(intField(kPwm) == 0);
}

void powerOnValueFails() {
  boot();
  command("OPEN 050 3675 3750");
  g_probeC[0] = 85.0F;
  step();
  CHECK(field(kFarReason) == "POR_85");
  CHECK(intField(kFarFails) == 1);
  CHECK(field(kStatus) == "FAR_MISSING");
}

void pendingHoldsWithoutCounting() {
  boot();
  command("HEAT 3700 3750");
  step();
  g_tmp.result = 0x8000;
  for (int i = 0; i < 3; ++i) {
    step();
    CHECK(field(kAirReason) == "PENDING");
    CHECK(intField(kAirFails) == 0);
    CHECK(field(kStatus) == "CHAMBER_MISSING");
    CHECK(field(kPhase) == "SENSOR_HOLD");
    CHECK(intField(kPwm) == 255);
  }
  step();
  CHECK(intField(kAirFails) == 1);
}

void startRequiresAllValid() {
  boot();
  g_probeC[0] = DEVICE_DISCONNECTED_C;
  step();
  CHECK(command("HEAT 3700 3750").find("ERR,START_BLOCKED,DS18B20_FAULT") != std::string::npos);
}

void deviceIdRecheckedOnlyAfterBusFault() {
  boot();
  CHECK(g_tmp.idReads == 1);
  g_tmp.result = 0x7FFF;  // 255.99 C: RANGE, not a bus fault.
  step();
  CHECK(field(kAirReason) == "RANGE");
  setChamber(25.0F);
  step();
  CHECK(g_tmp.idReads == 1);
  g_tmp.status = 2;
  step();
  CHECK(field(kAirReason) == "NO_RESPONSE");
  setChamber(25.0F);
  step();
  CHECK(g_tmp.idReads == 2);
  CHECK(field(kAirReason) == "OK");
}

void pidHoldsLastPwm() {
  setAll(36.0F);
  setup();
  step();
  command("START 3700 3750");
  step();
  const int pwm = intField(kPwm);
  CHECK(pwm > 0);
  g_tmp.status = 5;
  step();
  CHECK(field(kAirReason) == "I2C_TIMEOUT");
  CHECK(field(kPhase) == "SENSOR_HOLD");
  CHECK(intField(kPwm) == pwm);
}

void stuckSpikeTimesOutThenLatches() {
  boot();
  command("HEAT 3700 3750");
  setChamber(111.87F);
  for (int i = 0; i < 4; ++i) step();
  CHECK(field(kAirReason) == "JUMP");
  step();
  CHECK(field(kStatus) == "CHAMBER_TIMEOUT");
  CHECK(intField(kPwm) == 0);
  step();
  CHECK(field(kStatus) == "SHUTDOWN_LATCHED");
  CHECK(field(kTrigger) == "TMP117 AIR");
}

void idleFaultDoesNotTimeOut() {
  boot();
  g_probeC[0] = DEVICE_DISCONNECTED_C;
  std::string out;
  for (int i = 0; i < 6; ++i) out += step();
  CHECK(field(kStatus) == "DS18B20_FAULT");
  CHECK(out.find("SENSOR_TIMEOUT") == std::string::npos);
}

void fanOnlyToleratesThenStops() {
  boot();
  CHECK(command("FAN 050").find("ACK,FAN,50") != std::string::npos);
  g_probeC[0] = DEVICE_DISCONNECTED_C;
  for (int i = 0; i < 4; ++i) step();
  CHECK(intField(kFanTarget) == 50);
  step();
  CHECK(intField(kFanTarget) == 0);
}

// Ramps the plate probe in steps under the 10 C jump limit.
void rampPlate(float from, float to) {
  for (float c = from; c < to; c += 5.0F) { g_probeC[1] = c; step(); }
  g_probeC[1] = to;
  step();
}

void openRunLetsPlateReach60() {
  boot();
  command("OPEN 100 3675 3750");
  rampPlate(25.0F, 59.5F);
  CHECK(field(kStatus) == "OK");
  CHECK(field(kOn) == "1");
  CHECK(intField(kPwm) == 255);
  g_probeC[1] = 60.0F;
  step();
  CHECK(field(kStatus) == "SHUTDOWN_LATCHED");
  CHECK(field(kTrigger) == "DS18B20 #2");
  CHECK(intField(kPwm) == 0);
}

void openRunKeepsAirCutoff() {
  boot();
  command("OPEN 100 3675 3750");
  rampPlate(25.0F, 50.0F);
  for (float c = 30.0F; c < 37.5F; c += 5.0F) { setChamber(c); step(); }
  setChamber(37.5F);
  step();
  CHECK(field(kStatus) == "SHUTDOWN_LATCHED");
  CHECK(field(kTrigger) == "TMP117 AIR");
}

void heatRunKeepsPlateCutoff() {
  boot();
  command("HEAT 3700 3750");
  rampPlate(25.0F, 37.5F);
  CHECK(field(kStatus) == "SHUTDOWN_LATCHED");
  CHECK(field(kTrigger) == "DS18B20 #2");
}

void hotPlateAfterOpenBlocksHeatWithoutLatch() {
  boot();
  command("OPEN 100 3675 3750");
  rampPlate(25.0F, 50.0F);
  command("STOP");
  step();
  CHECK(field(kStatus) == "OK");
  CHECK(command("HEAT 3700 3750").find("ERR,START_BLOCKED,PLATE_ABOVE_CUTOFF") != std::string::npos);
  CHECK(command("START 3700 3750").find("ERR,START_BLOCKED,PLATE_ABOVE_CUTOFF") != std::string::npos);
  CHECK(command("TEST 1").find("ERR,TEST_BLOCKED") != std::string::npos);
  CHECK(command("OPEN 050 3675 3750").find("ACK,OPEN") != std::string::npos);
  step();
  CHECK(field(kStatus) == "OK");
}

}  // namespace test

int main() {
  using namespace test;
  const std::pair<const char *, std::function<void()>> tests[] = {
      {"cycle pattern keeps full power", cyclePatternKeepsFullPower},
      {"five consecutive misses stop", fiveConsecutiveMissesStop},
      {"valid reading resets counter", validReadingResetsCounter},
      {"spike is JUMP, not shutdown", spikeIsJumpNotShutdown},
      {"real overtemp latches", realOvertempLatches},
      {"DS18B20 85.00 C fails", powerOnValueFails},
      {"TMP117 pending holds without counting", pendingHoldsWithoutCounting},
      {"start requires all sensors valid", startRequiresAllValid},
      {"device ID re-checked only after bus fault", deviceIdRecheckedOnlyAfterBusFault},
      {"PID holds last PWM", pidHoldsLastPwm},
      {"stuck spike times out then latches", stuckSpikeTimesOutThenLatches},
      {"idle fault does not time out", idleFaultDoesNotTimeOut},
      {"fan-only tolerates then stops", fanOnlyToleratesThenStops},
      {"OPEN run lets plate reach 60 C", openRunLetsPlateReach60},
      {"OPEN run keeps 37.5 C air cutoff", openRunKeepsAirCutoff},
      {"HEAT run keeps 37.5 C plate cutoff", heatRunKeepsPlateCutoff},
      {"hot plate after OPEN blocks HEAT, no latch", hotPlateAfterOpenBlocksHeatWithoutLatch},
  };
  int failed = 0;
  for (const auto &[name, fn] : tests) {
    fflush(stdout);
    // Each test gets a fresh copy of the sketch's globals.
    const pid_t pid = fork();
    if (pid == 0) {
      fn();
      _exit(failures == 0 ? 0 : 1);
    }
    int status = 0;
    waitpid(pid, &status, 0);
    const bool ok = WIFEXITED(status) && WEXITSTATUS(status) == 0;
    printf("%s %s\n", ok ? "PASS" : "FAIL", name);
    failed += !ok;
  }
  printf("%d/%zu passed\n", static_cast<int>(std::size(tests)) - failed, std::size(tests));
  return failed == 0 ? 0 : 1;
}
