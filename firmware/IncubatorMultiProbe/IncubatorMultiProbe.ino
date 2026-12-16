#include <DallasTemperature.h>
#include <OneWire.h>
#include <Wire.h>
#include <math.h>

namespace {

constexpr uint8_t kProbePin = 2;
// Q1-Q4 are heaters. Q5 switches the shared fan channel.
constexpr uint8_t kOutputPins[] = {9, 3, 5, 6, 10};
constexpr uint8_t kHeaterCount = 4;
constexpr uint8_t kFanChannel = kHeaterCount + 1;
constexpr uint8_t kFanPin = kOutputPins[kFanChannel - 1];
constexpr uint8_t kMinFanDuty = 50;
constexpr unsigned long kFanKickMs = 1200;
constexpr unsigned long kFanRampStepMs = 200;
constexpr uint8_t kFanRampStep = 10;
constexpr unsigned long kFanTestMs = 8000UL;
constexpr uint8_t kTmp117Address = 0x48;
constexpr uint8_t kMaxProbes = 4;
// A one-second interval covers the DS18B20's 12-bit conversion time.
constexpr unsigned long kSampleMs = 1000;
constexpr bool kBenchMode = false;
constexpr bool kUseProbe2ForBenchPid = true;
constexpr bool kPidUsesProbe2 = kBenchMode && kUseProbe2ForBenchPid;
constexpr uint8_t kPidProbeIndex = 1;
constexpr uint8_t kTestProbeCount = 2;
// Temporarily skip the 30 C bench latch while keeping the enclosure limit.
constexpr bool kUseBenchShutdown = false;
constexpr float kSetpointC = kBenchMode ? 26.0F : 37.0F;
constexpr float kShutdownC = (kBenchMode && kUseBenchShutdown) ? 30.0F : 37.5F;
constexpr uint16_t kHardLimitCentiC = 3750;
constexpr uint16_t kMinTargetCentiC = 2000;
constexpr unsigned long kLinkTimeoutMs = 4000;

constexpr float kChamberMinC = 36.5F;
constexpr float kChamberMaxC = 37.0F;
constexpr unsigned long kChamberHoldMs = 300000UL;

// Starting values for the LED test. Tune against the assembled chamber.
constexpr float kKp = 35.0F;
constexpr float kKi = 0.5F;
constexpr float kKd = 8.0F;
constexpr float kMaxPwm = 255.0F;
constexpr float kFullHeatBelowTargetC = 1.50F;
constexpr float kPidOnlyBelowTargetC = 0.50F;

OneWire oneWire(kProbePin);
DallasTemperature probes(&oneWire);
DeviceAddress probeAddresses[kMaxProbes] = {};
uint8_t probeCount = 0;
bool probeLimitExceeded = false;
bool tmpReady = false;
bool shutdownLatched = false;
const __FlashStringHelper *shutdownSensor = nullptr;
bool chamberInRange = false;
unsigned long chamberInRangeSinceMs = 0;
unsigned long conversionStartedMs = 0;
unsigned long previousPidMs = 0;
float integral = 0.0F;
float previousFeedbackC = 0.0F;
bool havePreviousFeedback = false;
float targetC = kSetpointC;
float cutoffC = kShutdownC;
bool runEnabled = false;
bool emergencyStopped = false;
bool sensorsReady = false;
const __FlashStringHelper *sensorStatus = nullptr;
unsigned long lastHeartbeatMs = 0;
uint8_t testChannel = 0;
uint8_t openLoopPwm = 0;
bool heatToTarget = false;
unsigned long fanTestStartedMs = 0;
unsigned long fanRampAtMs = 0;
uint8_t fanTarget = 0;
uint8_t fanDuty = 0;

void writeFanDuty(uint8_t duty) {
  fanDuty = duty;
  analogWrite(kFanPin, (static_cast<uint16_t>(duty) * 255 + 50) / 100);
}

void updateFanRamp(unsigned long nowMs) {
  if (fanTarget == 0 || fanDuty == fanTarget ||
      static_cast<long>(nowMs - fanRampAtMs) < 0) {
    return;
  }
  const int duty = fanDuty;
  const int target = fanTarget;
  writeFanDuty(duty < target ? min(duty + kFanRampStep, target)
                             : max(duty - kFanRampStep, target));
  fanRampAtMs = nowMs + kFanRampStepMs;
}

void stopFan() {
  fanTarget = 0;
  writeFanDuty(0);
}

// Each sample is sorted per sensor. PENDING keeps the last valid value and leaves
// the failure counter alone. FAILED increments it. OVERTEMP is a valid reading at
// or above the cutoff and latches the shutdown.
enum SensorClass : uint8_t { kValid, kPending, kFailed, kOvertemp };

// Index 0 is the TMP117 chamber sensor. DS18B20s follow in ROM search order.
constexpr uint8_t kSensorCount = 1 + kMaxProbes;
constexpr uint8_t kChamber = 0;
constexpr uint8_t kPlate = 2;  // DS18B20 #2 on the aluminum heater plate.
// Fixed-power (OPEN) runs, fan-only runs, and idle let the plate probe reach this
// before latching, so pad temperature can be measured directly. The air sensors
// keep cutoffC in every mode, and HEAT, PID and TEST runs keep cutoffC for the plate.
constexpr float kOpenPlateCutoffC = 60.0F;
constexpr uint8_t kReportedSensors = 3;
constexpr uint8_t kNoSensor = 0xFF;
// An active run holds its last PWM until a sensor misses this many samples in a row.
constexpr uint8_t kFailLimit = 5;
// TMP117 0x8000 (no conversion yet) is tolerated this many times before it counts.
constexpr uint8_t kPendingLimit = 3;
// The chamber cannot change this fast in one 1 s sample, so a larger step is a bad read.
constexpr float kMaxJumpC = 10.0F;
// The DS18B20 power-on reset value.
constexpr float kDsPowerOnC = 85.0F;

struct SensorState {
  float valueC;      // This sample's value, or NAN unless VALID/OVERTEMP.
  float lastValidC;  // Most recent VALID/OVERTEMP value, NAN until the first.
  uint8_t failures;  // Consecutive FAILED samples.
  uint8_t pendings;  // Consecutive PENDING samples.
  SensorClass state;
  const __FlashStringHelper *reason;  // OK, ABSENT, or the fault code.
};

struct RawReading {
  float valueC;
  const __FlashStringHelper *fault;  // nullptr when the bus returned a usable value.
  bool pending;
};

SensorState sensors[kSensorCount];
uint8_t lastPwm = 0;
float airHistory[5];
uint8_t airCount = 0;

float filteredAir(float value) {
  if (airCount == 5) {
    for (uint8_t i = 1; i < 5; ++i) airHistory[i - 1] = airHistory[i];
  } else {
    ++airCount;
  }
  airHistory[airCount - 1] = value;
  if (airCount < 3) return value;
  // Average overlapping three-sample medians in the last five readings.
  float sum = 0;
  for (uint8_t i = 2; i < airCount; ++i) {
    const float a = airHistory[i - 2], b = airHistory[i - 1], c = airHistory[i];
    sum += max(min(a, b), min(max(a, b), c));
  }
  return sum / (airCount - 2);
}

void resetSensorCounters() {
  for (SensorState &sensor : sensors) {
    sensor.failures = 0;
    sensor.pendings = 0;
  }
}

void stopHeat() {
  lastPwm = 0;
  airCount = 0;
  runEnabled = false;
  testChannel = 0;
  openLoopPwm = 0;
  heatToTarget = false;
  for (uint8_t i = 0; i < kHeaterCount; ++i) {
    digitalWrite(kOutputPins[i], LOW);
  }
  integral = 0.0F;
  havePreviousFeedback = false;
  chamberInRange = false;
}

void stopOutput() {
  stopHeat();
  stopFan();
}

uint16_t parseDigits(const char *digits, uint8_t count) {
  uint16_t value = 0;
  for (uint8_t i = 0; i < count; ++i) {
    if (digits[i] < '0' || digits[i] > '9') {
      return 0;
    }
    value = value * 10 + (digits[i] - '0');
  }
  return value;
}

bool plateAbove(float limitC) {
  return probeCount > 1 && isfinite(sensors[kPlate].lastValidC) &&
      sensors[kPlate].lastValidC >= limitC;
}

void handleCommand(const char *command, unsigned long nowMs) {
  if (strcmp(command, "ESTOP") == 0) {
    stopOutput();
    emergencyStopped = true;
    Serial.println(F("ACK,ESTOP"));
    return;
  }
  if (strcmp(command, "RESET_ESTOP") == 0 && emergencyStopped) {
    stopOutput();
    emergencyStopped = false;
    Serial.println(F("ACK,RESET_ESTOP"));
    return;
  }
  if (strcmp(command, "STOP") == 0 || strcmp(command, "OFF") == 0) {
    stopOutput();
    Serial.println(F("ACK,STOP"));
    return;
  }
  if (strcmp(command, "HEAT_OFF") == 0) {
    if (testChannel != kFanChannel) {
      stopHeat();
    }
    Serial.println(F("ACK,HEAT_OFF"));
    return;
  }
  if (strcmp(command, "PING") == 0) {
    if (runEnabled || fanTarget != 0) {
      lastHeartbeatMs = nowMs;
    }
    return;
  }
  if (strncmp(command, "FAN ", 4) == 0) {
    if (strlen(command) != 7 || command[4] < '0' || command[4] > '1' ||
        command[5] < '0' || command[5] > '9' || command[6] < '0' || command[6] > '9') {
      Serial.println(F("ERR,FAN_INVALID"));
      return;
    }
    const int duty = 100 * (command[4] - '0') + 10 * (command[5] - '0') + (command[6] - '0');
    if (duty > 100 || (duty != 0 && duty < kMinFanDuty)) {
      Serial.println(F("ERR,FAN_INVALID"));
      return;
    }
    if (duty == 0) {
      if (testChannel == kFanChannel) {
        stopHeat();
      }
      stopFan();
    } else {
      if (!sensorsReady || emergencyStopped || shutdownLatched || testChannel != 0) {
        Serial.println(F("ERR,FAN_BLOCKED"));
        return;
      }
      if (fanTarget == 0) {
        writeFanDuty(100);
        fanRampAtMs = nowMs + kFanKickMs;
      }
      fanTarget = duty;
      lastHeartbeatMs = nowMs;
    }
    Serial.print(F("ACK,FAN,"));
    Serial.println(duty);
    return;
  }
  if (strncmp(command, "TEST ", 5) == 0) {
    if (strlen(command) != 6 || command[5] < '1' || command[5] > '5') {
      Serial.println(F("ERR,INVALID_TEST_CHANNEL"));
      return;
    }
    if (runEnabled || fanTarget != 0 || !sensorsReady || emergencyStopped || shutdownLatched ||
        plateAbove(kShutdownC)) {
      Serial.println(F("ERR,TEST_BLOCKED"));
      return;
    }

    targetC = kSetpointC;
    cutoffC = kShutdownC;
    testChannel = command[5] - '0';
    if (testChannel == kFanChannel) {
      fanTestStartedMs = nowMs;
    }
    runEnabled = true;
    Serial.print(F("ACK,TEST,Q"));
    Serial.println(testChannel);
    return;
  }
  // START 3675 3750 uses PID. OPEN 050 3675 3750 uses fixed duty.
  // OPEN retains the target as a reference for telemetry and applies the cutoff.
  const bool openLoop = strncmp(command, "OPEN ", 5) == 0;
  const bool fullHeat = strncmp(command, "HEAT ", 5) == 0;
  const uint8_t targetOffset = openLoop ? 9 : fullHeat ? 5 : 6;
  if (strlen(command) != targetOffset + 9 || command[targetOffset + 4] != ' ' ||
      (openLoop && command[8] != ' ') ||
      (!openLoop && !fullHeat && strncmp(command, "START ", 6) != 0)) {
    Serial.println(F("ERR,INVALID_COMMAND"));
    return;
  }
  const uint16_t duty = fullHeat ? 100 : openLoop ? parseDigits(command + 5, 3) : 0;
  if (openLoop && (duty == 0 || duty > 100)) {
    Serial.println(F("ERR,INVALID_OPEN_DUTY"));
    return;
  }
  const uint16_t target = parseDigits(command + targetOffset, 4);
  const uint16_t cutoff = parseDigits(command + targetOffset + 5, 4);
  if (target < kMinTargetCentiC || cutoff > kHardLimitCentiC ||
      target + 25 > cutoff) {
    Serial.println(F("ERR,INVALID_LIMITS"));
    return;
  }
  // After an OPEN pad test the plate may still be above the normal cutoff. Block
  // HEAT and START until it cools instead of letting the first sample latch.
  const bool plateHot = !openLoop && plateAbove(min(cutoff / 100.0F, kShutdownC));
  if (runEnabled || !sensorsReady || emergencyStopped || shutdownLatched || plateHot) {
    const __FlashStringHelper *reason = sensorStatus;
    if (emergencyStopped) {
      reason = F("E_STOP_LATCHED");
    } else if (shutdownLatched) {
      reason = F("SHUTDOWN_LATCHED");
    } else if (runEnabled) {
      reason = F("ALREADY_RUNNING");
    } else if (plateHot) {
      reason = F("PLATE_ABOVE_CUTOFF");
    } else if (reason == nullptr) {
      reason = F("SENSORS_STARTING");
    }
    Serial.print(F("ERR,START_BLOCKED,"));
    Serial.print(reason);
    if (shutdownLatched && shutdownSensor != nullptr) {
      Serial.print(',');
      Serial.print(shutdownSensor);
    }
    Serial.println();
    return;
  }
  targetC = target / 100.0F;
  cutoffC = min(cutoff / 100.0F, kShutdownC);
  lastHeartbeatMs = nowMs;
  openLoopPwm = (duty * 255 + 50) / 100;
  airCount = 0;
  resetSensorCounters();
  heatToTarget = fullHeat;
  runEnabled = true;
  Serial.println(fullHeat ? F("ACK,HEAT") : openLoop ? F("ACK,OPEN") : F("ACK,START"));
}

void readCommands(unsigned long nowMs) {
  static char line[24] = {};
  static uint8_t length = 0;
  static bool discard = false;
  for (uint8_t i = 0; i < 64 && Serial.available() > 0; ++i) {
    const char input = Serial.read();
    if (input == '\n') {
      if (!discard && length > 0) {
        line[length] = '\0';
        handleCommand(line, nowMs);
      }
      length = 0;
      discard = false;
    } else if (input != '\r' && !discard) {
      if (length < sizeof(line) - 1 && input >= ' ' && input <= '~') {
        line[length++] = input;
      } else {
        discard = true;
      }
    }
  }
}

void printAddress(const uint8_t *address) {
  for (uint8_t byteIndex = 0; byteIndex < sizeof(DeviceAddress); ++byteIndex) {
    if (address[byteIndex] < 0x10) {
      Serial.print('0');
    }
    Serial.print(address[byteIndex], HEX);
  }
}

// Returns nullptr on success or the fault code. Any bus fault forces a device-ID
// re-check on the next read, in case the sensor reset or the bus glitched.
const __FlashStringHelper *readTmp117Register(uint8_t address, uint16_t &value) {
  Wire.clearWireTimeoutFlag();
  Wire.beginTransmission(kTmp117Address);
  Wire.write(address);
  const uint8_t transferStatus = Wire.endTransmission(false);
  const __FlashStringHelper *fault = nullptr;
  if (Wire.getWireTimeoutFlag() || transferStatus == 5) {
    fault = F("I2C_TIMEOUT");
  } else if (transferStatus != 0) {
    fault = transferStatus == 2 ? F("NO_RESPONSE") : F("WRITE_ERR");
  } else {
    constexpr uint8_t registerBytes = 2;
    const uint8_t receivedBytes = Wire.requestFrom(kTmp117Address, registerBytes);
    if (Wire.getWireTimeoutFlag()) {
      fault = F("I2C_TIMEOUT");
    } else if (receivedBytes != registerBytes) {
      fault = F("INCOMPLETE");
    } else {
      const uint16_t highByte = Wire.read();
      value = (highByte << 8) | Wire.read();
    }
  }
  if (fault != nullptr) {
    tmpReady = false;
  }
  return fault;
}

// Reads the result register every sample. The TMP117 keeps its last conversion
// there, so no data-ready gating is needed; 0x8000 means no conversion yet.
RawReading readChamber() {
  if (!tmpReady) {
    uint16_t deviceId;
    const __FlashStringHelper *fault = readTmp117Register(0x0F, deviceId);
    if (fault != nullptr) {
      return {NAN, fault, false};
    }
    // Bits 15:12 hold the revision.
    if ((deviceId & 0x0FFF) != 0x0117) {
      return {NAN, F("WRONG_ID"), false};
    }
    tmpReady = true;
  }
  uint16_t tmpRaw;
  const __FlashStringHelper *fault = readTmp117Register(0x00, tmpRaw);
  if (fault != nullptr) {
    return {NAN, fault, false};
  }
  if (tmpRaw == 0x8000) {
    return {NAN, nullptr, true};
  }
  const float temperature = static_cast<int16_t>(tmpRaw) / 128.0F;
  if (temperature < -55.0F || temperature > 150.0F) {
    return {NAN, F("RANGE"), false};
  }
  return {temperature, nullptr, false};
}

RawReading readProbe(uint8_t index) {
  const float temperature = probes.getTempC(probeAddresses[index]);
  // DallasTemperature reports both a missing probe and a CRC failure as -127 C.
  if (temperature == DEVICE_DISCONNECTED_C) {
    return {NAN, F("DISCONNECTED_OR_CRC"), false};
  }
  if (!isfinite(temperature) || temperature < -55.0F || temperature > 125.0F) {
    return {NAN, F("RANGE"), false};
  }
  if (temperature == kDsPowerOnC) {
    return {NAN, F("POR_85"), false};
  }
  return {temperature, nullptr, false};
}

// A step larger than kMaxJumpC from a recent valid reading is a bad read. After
// kFailLimit misses the old value is stale, so the next reading becomes the new
// baseline and a real overtemperature still latches.
bool isImplausibleJump(const SensorState &sensor, float valueC) {
  return isfinite(sensor.lastValidC) && sensor.failures < kFailLimit &&
      fabsf(valueC - sensor.lastValidC) > kMaxJumpC;
}

bool closedLoopRun() {
  return runEnabled && (heatToTarget || openLoopPwm == 0 || testChannel != 0);
}

float sensorCutoffC(uint8_t index) {
  return index == kPlate && !closedLoopRun() ? kOpenPlateCutoffC : cutoffC;
}

SensorClass updateSensor(SensorState &sensor, const RawReading &raw, float limitC) {
  sensor.valueC = NAN;
  const __FlashStringHelper *fault = raw.fault;
  if (raw.pending) {
    if (sensor.pendings < kPendingLimit) {
      ++sensor.pendings;
      sensor.reason = F("PENDING");
      return sensor.state = kPending;
    }
    fault = F("PENDING");
  } else if (fault == nullptr && isImplausibleJump(sensor, raw.valueC)) {
    fault = F("JUMP");
  }
  if (fault != nullptr) {
    if (sensor.failures < 0xFF) {
      ++sensor.failures;
    }
    sensor.reason = fault;
    return sensor.state = kFailed;
  }
  sensor.failures = 0;
  sensor.pendings = 0;
  sensor.valueC = raw.valueC;
  sensor.lastValidC = raw.valueC;
  sensor.reason = F("OK");
  return sensor.state = raw.valueC >= limitC ? kOvertemp : kValid;
}

bool sensorValid(uint8_t index) {
  return sensors[index].state == kValid || sensors[index].state == kOvertemp;
}

const __FlashStringHelper *shutdownName(uint8_t index) {
  switch (index) {
    case kChamber: return F("TMP117 AIR");
    case 1: return F("DS18B20 #1");
    case 2: return F("DS18B20 #2");
    default: return F("ADDITIONAL DS18B20");
  }
}

const __FlashStringHelper *sensorName(uint8_t index) {
  switch (index) {
    case kChamber: return F("CHAMBER");
    case 1: return F("FAR");
    case 2: return F("PLATE");
    default: return F("PROBE");
  }
}

const __FlashStringHelper *missingStatus(uint8_t index) {
  switch (index) {
    case kChamber: return F("CHAMBER_MISSING");
    case 1: return F("FAR_MISSING");
    case 2: return F("PLATE_MISSING");
    default: return F("PROBE_MISSING");
  }
}

const __FlashStringHelper *timeoutStatus(uint8_t index) {
  switch (index) {
    case kChamber: return F("CHAMBER_TIMEOUT");
    case 1: return F("FAR_TIMEOUT");
    case 2: return F("PLATE_TIMEOUT");
    default: return F("PROBE_TIMEOUT");
  }
}

struct PidOutput {
  uint8_t command;
  uint8_t base;
  const __FlashStringHelper *phase;
};

// Explicit declaration keeps the sketch preprocessor from moving the prototype above PidOutput.
PidOutput calculatePwm(float feedbackC, float elapsedSeconds, bool chamberWarmup);

PidOutput calculatePwm(float feedbackC, float elapsedSeconds, bool chamberWarmup) {
  const float error = targetC - feedbackC;
  const float derivative = havePreviousFeedback
      ? -(feedbackC - previousFeedbackC) / elapsedSeconds : 0.0F;
  previousFeedbackC = feedbackC;
  havePreviousFeedback = true;

  const float proportionalAndDerivative = kKp * error + kKd * derivative;
  const float warmupFraction = chamberWarmup ? constrain(
      (error - kPidOnlyBelowTargetC) / (kFullHeatBelowTargetC - kPidOnlyBelowTargetC),
      0.0F, 1.0F) : 0.0F;
  const float candidateIntegral = constrain(
      integral + kKi * error * elapsedSeconds, 0.0F, kMaxPwm);
  const float candidateOutput = proportionalAndDerivative + candidateIntegral;
  // Hold the integral while warm-up is adding power outside the PID calculation.
  const bool canIntegrate = (candidateOutput >= 0.0F && candidateOutput <= kMaxPwm) ||
      (candidateOutput > kMaxPwm && error < 0.0F) ||
      (candidateOutput < 0.0F && error > 0.0F);
  if (warmupFraction == 0.0F && canIntegrate) {
    integral = candidateIntegral;
  }
  const float pidPwm = constrain(proportionalAndDerivative + integral, 0.0F, kMaxPwm);
  const float pwm = pidPwm + warmupFraction * (kMaxPwm - pidPwm);
  const __FlashStringHelper *phase = F("PID");
  if (warmupFraction >= 1.0F) {
    phase = F("WARMUP_FULL");
  } else if (warmupFraction > 0.0F) {
    phase = F("WARMUP_TAPER");
  }
  return {static_cast<uint8_t>(pwm + 0.5F), static_cast<uint8_t>(pidPwm + 0.5F), phase};
}

void reportChamberTest(unsigned long nowMs, float airC, float farAirC,
                       bool heatingAllowed) {
  const bool inRange = heatingAllowed &&
      airC >= kChamberMinC && airC <= kChamberMaxC &&
      farAirC >= kChamberMinC && farAirC <= kChamberMaxC;
  if (inRange && !chamberInRange) {
    chamberInRangeSinceMs = nowMs;
  }
  chamberInRange = inRange;
  const unsigned long heldMs = inRange ? nowMs - chamberInRangeSinceMs : 0;

  Serial.print(F("  CHAMBER TEST: "));
  if (!heatingAllowed) {
    Serial.print(F("BLOCKED"));
  } else if (heldMs >= kChamberHoldMs) {
    Serial.print(F("PASS"));
  } else if (inRange) {
    Serial.print(F("HOLDING"));
  } else {
    Serial.print(F("OUT OF RANGE"));
  }
  Serial.print(F(" | BOTH AIR SENSORS IN RANGE: "));
  Serial.print(min(heldMs, kChamberHoldMs) / 1000UL);
  Serial.print('/');
  Serial.print(kChamberHoldMs / 1000UL);
  Serial.print(F(" s | AIR DELTA: "));
  if (isfinite(airC) && isfinite(farAirC)) {
    Serial.print(fabsf(airC - farAirC), 2);
    Serial.println(F(" C"));
  } else {
    Serial.println(F("unavailable"));
  }
}

// Reads every sensor once, sorts each reading, and latches a valid overtemperature.
void sampleSensors() {
  updateSensor(sensors[kChamber], readChamber(), sensorCutoffC(kChamber));
  for (uint8_t i = 0; i < probeCount; ++i) {
    updateSensor(sensors[1 + i], readProbe(i), sensorCutoffC(1 + i));
  }
  for (uint8_t i = 0; i < 1 + probeCount; ++i) {
    if (!shutdownLatched && sensors[i].state == kOvertemp) {
      shutdownLatched = true;
      shutdownSensor = shutdownName(i);
    }
  }
}

bool allProbesValid() {
  if (probeCount == 0 || probeLimitExceeded) {
    return false;
  }
  for (uint8_t i = 1; i <= probeCount; ++i) {
    if (!sensorValid(i)) {
      return false;
    }
  }
  return true;
}

// Returns the sensor with the most consecutive failures, or the first PENDING
// one, or kNoSensor when every reading this sample was valid.
uint8_t worstSensor() {
  uint8_t worst = kNoSensor;
  for (uint8_t i = 0; i < 1 + probeCount; ++i) {
    if (sensorValid(i)) {
      continue;
    }
    if (worst == kNoSensor || sensors[i].failures > sensors[worst].failures) {
      worst = i;
    }
  }
  return worst;
}

struct HeaterCommand {
  uint8_t pwm;
  int pidBasePwm;
  const __FlashStringHelper *phase;
};

// Holds the last PWM while the controlling sensor is missing. The taper and PID
// keep their last state, so the held value is the last valid chamber command.
HeaterCommand calculateHeater(unsigned long nowMs, bool heatingAllowed, bool fanTest) {
  HeaterCommand result = {0, -1,
      (!sensorsReady || emergencyStopped) ? F("SAFETY_STOP") : F("OFF")};
  const uint8_t feedback = kPidUsesProbe2 ? 1 + kPidProbeIndex : kChamber;
  if (heatingAllowed && heatToTarget) {
    if (!sensorValid(kChamber)) {
      result.pwm = lastPwm;
      result.phase = F("SENSOR_HOLD");
      return result;
    }
    // Never let filter lag increase power above the raw temperature curve.
    const float airC = sensors[kChamber].valueC;
    const float smooth = filteredAir(airC);
    const float gap = targetC - max(airC, smooth);
    result.pwm = static_cast<uint8_t>(255.0F * constrain(gap, 0.0F, 1.0F) + 0.5F);
    result.phase = result.pwm == 255 ? F("WARMUP_FULL") : F("WARMUP_TAPER");
  } else if (heatingAllowed && openLoopPwm != 0) {
    result.pwm = openLoopPwm;
    result.phase = F("FIXED_POWER");
  } else if (heatingAllowed && !fanTest && !sensorValid(feedback)) {
    result.pwm = lastPwm;
    result.phase = F("SENSOR_HOLD");
  } else if (heatingAllowed && !fanTest) {
    const float elapsedSeconds = havePreviousFeedback
        ? (nowMs - previousPidMs) / 1000.0F : kSampleMs / 1000.0F;
    const PidOutput output = calculatePwm(sensors[feedback].valueC, elapsedSeconds,
                                          testChannel == 0);
    result.pwm = output.command;
    result.pidBasePwm = output.base;
    result.phase = testChannel == 0 ? output.phase : F("HEATER_TEST");
    previousPidMs = nowMs;
  } else {
    integral = 0.0F;
    havePreviousFeedback = false;
  }
  return result;
}

void printTemperature(float valueC) {
  if (isfinite(valueC)) {
    Serial.print(valueC, 2);
    Serial.print(F(" C"));
  } else {
    Serial.print(F("unavailable"));
  }
}

void printHumanReport(unsigned long nowMs, const HeaterCommand &heater,
                      const __FlashStringHelper *status, bool fanTest, bool heatingAllowed) {
  if (testChannel != 0) {
    Serial.print(F("TEST Q"));
    Serial.print(testChannel);
    Serial.print(fanTest ? F(" FANS: ") : F(" HEATER: "));
  } else {
    Serial.print(openLoopPwm != 0 ? F("OPEN-LOOP HEATER: ") : F("HEATER COMMAND: "));
  }
  Serial.print((fanTest ? fanDuty : heater.pwm) == 0 ? F("OFF") : F("ON"));
  Serial.print(fanTest ? F(" | Duty: ") : F(" | PWM: "));
  Serial.print(fanTest ? fanDuty : heater.pwm);
  Serial.print(fanTest ? F("% | STATUS: ") : F("/255 | STATUS: "));
  Serial.print(status);
  Serial.print(F(" | PHASE: "));
  Serial.print(heater.phase);
  if (heater.pidBasePwm >= 0) {
    Serial.print(F(" | BASE PID: "));
    Serial.print(heater.pidBasePwm);
    Serial.print(F("/255"));
  }
  if (shutdownLatched) {
    Serial.print(F(" | TRIGGER: "));
    Serial.print(shutdownSensor);
  }
  Serial.println();

  Serial.print(kPidUsesProbe2 ? F("  AIR (TMP117): ") : F("  AIR (TMP117 PID): "));
  printTemperature(sensors[kChamber].valueC);
  for (uint8_t i = 0; i < probeCount; ++i) {
    Serial.print(F(" | DS18B20 #"));
    Serial.print(i + 1);
    Serial.print(kPidUsesProbe2 && i == kPidProbeIndex ? F(" (PID): ") : F(": "));
    printTemperature(sensors[1 + i].valueC);
  }
  Serial.println();
  if (!kBenchMode) {
    reportChamberTest(nowMs, sensors[kChamber].valueC, probeCount > 0 ? sensors[1].valueC : NAN,
                      heatingAllowed && testChannel == 0 && openLoopPwm == 0);
  }
}

// DATA field order (23 fields): DATA, air, far, plate, pwm, on, status, target,
// cutoff, trigger, estop, fan target, fan duty, mode, phase, PID base, ms,
// air/far/plate reason codes, air/far/plate consecutive failures.
void printDataLine(unsigned long nowMs, const HeaterCommand &heater,
                   const __FlashStringHelper *status, bool fanTest) {
  Serial.print(F("DATA,"));
  for (uint8_t i = 0; i < kReportedSensors; ++i) {
    Serial.print(sensors[i].valueC, 2);
    Serial.print(',');
  }
  Serial.print(heater.pwm);
  Serial.print(',');
  Serial.print(runEnabled && !fanTest ? 1 : 0);
  Serial.print(',');
  Serial.print(status);
  Serial.print(',');
  Serial.print(targetC, 2);
  Serial.print(',');
  Serial.print(cutoffC, 2);
  Serial.print(',');
  if (shutdownLatched) {
    Serial.print(shutdownSensor);
  }
  Serial.print(',');
  Serial.print(emergencyStopped ? 1 : 0);
  Serial.print(',');
  Serial.print(fanTest ? 100 : fanTarget);
  Serial.print(',');
  Serial.print(fanDuty);
  Serial.print(',');
  if (testChannel != 0) {
    Serial.print(F("TEST"));
  } else if (!runEnabled) {
    Serial.print(F("IDLE"));
  } else {
    Serial.print(heatToTarget ? F("HEAT_TO_TARGET") : openLoopPwm != 0 ? F("OPEN_LOOP") : F("PID"));
  }
  Serial.print(',');
  Serial.print(heater.phase);
  Serial.print(',');
  if (heater.pidBasePwm >= 0) {
    Serial.print(heater.pidBasePwm);
  }
  Serial.print(',');
  Serial.print(nowMs);
  for (uint8_t i = 0; i < kReportedSensors; ++i) {
    Serial.print(',');
    Serial.print(sensors[i].reason);
  }
  for (uint8_t i = 0; i < kReportedSensors; ++i) {
    Serial.print(',');
    Serial.print(sensors[i].failures);
  }
  Serial.println();
}

void sampleAndReport(unsigned long nowMs) {
  sampleSensors();
  const bool airValid = sensorValid(kChamber);
  const bool probesValid = allProbesValid();
  const bool probeLayoutValid = (kBenchMode && !kPidUsesProbe2) ||
      probeCount == kTestProbeCount;
  sensorsReady = !shutdownLatched && airValid && probesValid && probeLayoutValid;
  const __FlashStringHelper *status = F("OK");
  if (shutdownLatched) {
    status = F("SHUTDOWN_LATCHED");
  } else if (!airValid) {
    status = F("TMP117_FAULT");
  } else if (!probeLayoutValid) {
    status = F("TEST_REQUIRES_TWO_DS18B20");
  } else if (!probesValid) {
    status = F("DS18B20_FAULT");
  }
  static bool previousAirValid = true;
  const bool active = runEnabled || fanTarget != 0;
  const bool reportTmpFault = sensors[kChamber].state == kFailed &&
      (active || previousAirValid);
  previousAirValid = airValid;
  sensorStatus = status;
  if (emergencyStopped && !shutdownLatched) {
    status = F("E_STOP_LATCHED");
  }

  // An active run tolerates up to kFailLimit - 1 consecutive misses per sensor.
  // Starting a run (sensorsReady) still requires every sensor valid.
  const uint8_t worst = worstSensor();
  bool holding = false;
  if (shutdownLatched || emergencyStopped || !probeLayoutValid) {
    stopOutput();
  } else if (heatToTarget && airValid && sensors[kChamber].valueC >= targetC) {
    stopHeat();
    Serial.print(F("INFO,TARGET_REACHED,"));
    Serial.println(sensors[kChamber].valueC, 2);
  } else if (active && worst != kNoSensor && sensors[worst].failures >= kFailLimit) {
    stopOutput();
    status = timeoutStatus(worst);
    Serial.print(F("INFO,SENSOR_TIMEOUT,"));
    Serial.print(sensorName(worst));
    Serial.print(',');
    Serial.println(sensors[worst].reason);
  } else if (active && !sensorsReady) {
    if (worst == kNoSensor) {
      stopOutput();
    } else {
      holding = true;
      status = missingStatus(worst);
    }
  }
  if (reportTmpFault) {
    Serial.print(F("INFO,TMP117_READ_FAILED,"));
    Serial.println(sensors[kChamber].reason);
  }

  const bool heatingAllowed = runEnabled && (sensorsReady || holding);
  const bool fanTest = testChannel == kFanChannel;
  HeaterCommand heater = calculateHeater(nowMs, heatingAllowed, fanTest);
  // Chamber tests share one PID or fixed-power command across all four heaters.
  // A diagnostic test still drives only the selected output.
  if (fanTest) {
    heater.phase = F("FAN_TEST");
    writeFanDuty(100);
  } else if (testChannel != 0) {
    analogWrite(kOutputPins[testChannel - 1], heater.pwm);
  } else {
    for (uint8_t i = 0; i < kHeaterCount; ++i) {
      analogWrite(kOutputPins[i], heater.pwm);
    }
  }
  lastPwm = fanTest ? 0 : heater.pwm;
  probes.requestTemperatures();
  conversionStartedMs = millis();

  printHumanReport(nowMs, heater, status, fanTest, heatingAllowed);
  printDataLine(nowMs, heater, status, fanTest);
}

}  // namespace

void setup() {
  for (uint8_t pin : kOutputPins) {
    digitalWrite(pin, LOW);
    pinMode(pin, OUTPUT);
  }
  Serial.begin(115200);
  Serial.println(F("INFO,FIRMWARE_BOOT,TMP117_DIAGNOSTICS"));
  Serial.println(F("Serial Monitor: TEST 1-4 (until OFF), TEST 5 (8 s), OFF, ESTOP."));
  Serial.println(F("Dashboard: OPEN 050 3675 3750 for a fixed 50% heater step."));
  Serial.println(F("Dashboard fans: FAN 050-100 or FAN 000, with PING while running."));
  Wire.begin();
  Wire.setWireTimeout(25000, true);

  for (SensorState &sensor : sensors) {
    sensor = {NAN, NAN, 0, 0, kFailed, F("ABSENT")};
  }
  probes.begin();
  probes.setWaitForConversion(false);
  for (uint8_t i = 0; i < probes.getDeviceCount(); ++i) {
    DeviceAddress address = {};
    if (!probes.getAddress(address, i) || address[0] != DS18B20MODEL) {
      continue;
    }
    if (probeCount == kMaxProbes) {
      probeLimitExceeded = true;
      break;
    }
    memcpy(probeAddresses[probeCount], address, sizeof(address));
    ++probeCount;
  }
  Serial.print(F("setpoint_c="));
  Serial.print(kSetpointC, 2);
  Serial.print(F(",shutdown_c="));
  Serial.println(kShutdownC, 2);
  Serial.println(kPidUsesProbe2 ? F("PID INPUT: DS18B20 #2 (BENCH)")
                                : F("PID INPUT: TMP117 AIR"));
  if (kBenchMode && !kUseBenchShutdown) {
    Serial.println(F("bench_30c_latch=disabled"));
  }

  for (uint8_t i = 0; i < probeCount; ++i) {
    Serial.print(F("ds18b20_probe_"));
    Serial.print(i + 1);
    Serial.print(F("_rom="));
    printAddress(probeAddresses[i]);
    Serial.println();
  }

  probes.requestTemperatures();
  conversionStartedMs = millis();
}

void loop() {
  const unsigned long nowMs = millis();
  if (testChannel == kFanChannel && nowMs - fanTestStartedMs >= kFanTestMs) {
    stopOutput();
    Serial.println(F("ACK,TEST_COMPLETE"));
  } else if (((runEnabled && testChannel == 0) || fanTarget != 0) &&
             nowMs - lastHeartbeatMs >= kLinkTimeoutMs) {
    stopOutput();
    Serial.println(F("ERR,LINK_TIMEOUT"));
  }
  readCommands(nowMs);
  updateFanRamp(nowMs);
  if (nowMs - conversionStartedMs >= kSampleMs) {
    sampleAndReport(nowMs);
  }
}
