#include <Adafruit_TMP117.h>
#include <DallasTemperature.h>
#include <OneWire.h>
#include <Wire.h>
#include <math.h>

namespace {

constexpr uint8_t kProbePin = 2;
constexpr uint8_t kHeaterPin = 9;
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
constexpr float kSetpointC = kBenchMode ? 26.0F : 36.75F;
constexpr float kShutdownC = (kBenchMode && kUseBenchShutdown) ? 30.0F : 37.5F;
constexpr uint16_t kHardLimitCentiC = 3750;
constexpr uint16_t kMinTargetCentiC = 2000;
constexpr unsigned long kLinkTimeoutMs = 4000;
constexpr float kMaxDifferenceC = 1.0F;
constexpr float kChamberMinC = 36.5F;
constexpr float kChamberMaxC = 37.0F;
constexpr unsigned long kChamberHoldMs = 300000UL;

// Starting values for the LED test. Tune against the assembled chamber.
constexpr float kKp = 35.0F;
constexpr float kKi = 0.5F;
constexpr float kKd = 8.0F;
constexpr float kMaxPwm = 255.0F;

OneWire oneWire(kProbePin);
DallasTemperature probes(&oneWire);
Adafruit_TMP117 tmp117;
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
unsigned long lastHeartbeatMs = 0;

void stopOutput() {
  runEnabled = false;
  analogWrite(kHeaterPin, 0);
  integral = 0.0F;
  havePreviousFeedback = false;
  chamberInRange = false;
}

uint16_t parseCentiC(const char *digits) {
  uint16_t value = 0;
  for (uint8_t i = 0; i < 4; ++i) {
    if (digits[i] < '0' || digits[i] > '9') {
      return 0;
    }
    value = value * 10 + (digits[i] - '0');
  }
  return value;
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
  if (strcmp(command, "STOP") == 0) {
    stopOutput();
    Serial.println(F("ACK,STOP"));
    return;
  }
  if (strcmp(command, "PING") == 0) {
    if (runEnabled) {
      lastHeartbeatMs = nowMs;
    }
    return;
  }
  // START carries both limits in hundredths of a degree, e.g. START 3675 3750.
  if (strlen(command) != 15 || strncmp(command, "START ", 6) != 0 ||
      command[10] != ' ') {
    Serial.println(F("ERR,INVALID_COMMAND"));
    return;
  }
  const uint16_t target = parseCentiC(command + 6);
  const uint16_t cutoff = parseCentiC(command + 11);
  if (target < kMinTargetCentiC || cutoff > kHardLimitCentiC ||
      target + 25 > cutoff) {
    Serial.println(F("ERR,INVALID_LIMITS"));
    return;
  }
  if (runEnabled || !sensorsReady || emergencyStopped || shutdownLatched) {
    Serial.println(F("ERR,START_BLOCKED"));
    return;
  }
  targetC = target / 100.0F;
  cutoffC = min(cutoff / 100.0F, kShutdownC);
  lastHeartbeatMs = nowMs;
  runEnabled = true;
  Serial.println(F("ACK,START"));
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

float readAirTemperature() {
  Wire.beginTransmission(kTmp117Address);
  if (Wire.endTransmission() != 0) {
    tmpReady = false;
    return NAN;
  }
  if (!tmpReady) {
    tmpReady = tmp117.begin(kTmp117Address, &Wire);
  }
  sensors_event_t event{};
  if (!tmpReady || !tmp117.getEvent(&event) || Wire.getWireTimeoutFlag()) {
    Wire.clearWireTimeoutFlag();
    tmpReady = false;
    return NAN;
  }
  return event.temperature;
}

uint8_t calculatePwm(float feedbackC, float elapsedSeconds) {
  const float error = targetC - feedbackC;
  const float derivative = havePreviousFeedback
      ? -(feedbackC - previousFeedbackC) / elapsedSeconds : 0.0F;
  previousFeedbackC = feedbackC;
  havePreviousFeedback = true;

  const float proportionalAndDerivative = kKp * error + kKd * derivative;
  const float candidateIntegral = constrain(
      integral + kKi * error * elapsedSeconds, 0.0F, kMaxPwm);
  const float candidateOutput = proportionalAndDerivative + candidateIntegral;
  if ((candidateOutput >= 0.0F && candidateOutput <= kMaxPwm) ||
      (candidateOutput > kMaxPwm && error < 0.0F) ||
      (candidateOutput < 0.0F && error > 0.0F)) {
    integral = candidateIntegral;
  }
  const float pwm = constrain(proportionalAndDerivative + integral, 0.0F, kMaxPwm);
  return static_cast<uint8_t>(pwm + 0.5F);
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

void sampleAndReport(unsigned long nowMs) {
  float probeC[kMaxProbes] = {};
  bool allProbesValid = probeCount > 0 && !probeLimitExceeded;
  const float airC = readAirTemperature();
  const bool airValid = isfinite(airC) && airC >= -55.0F && airC <= 150.0F;
  if (!shutdownLatched && airValid && airC >= cutoffC) {
    shutdownLatched = true;
    shutdownSensor = F("TMP117 AIR");
  }

  for (uint8_t i = 0; i < probeCount; ++i) {
    const float temperature = probes.getTempC(probeAddresses[i]);
    if (!isfinite(temperature) || temperature < -55.0F || temperature > 125.0F) {
      probeC[i] = NAN;
      allProbesValid = false;
    } else {
      probeC[i] = temperature;
      if (!shutdownLatched && temperature >= cutoffC) {
        shutdownLatched = true;
        if (i == 0) {
          shutdownSensor = F("Temp Probe #2");
        } else if (i == 1) {
          shutdownSensor = F("Temp Probe #1");
        } else {
          shutdownSensor = F("ADDITIONAL DS18B20");
        }
      }
    }
  }
  // A single probe is assumed to sit by the TMP117. Multiple probes can
  // monitor distinct locations, so they each get a high limit instead.
  const bool disagreement = airValid && allProbesValid && probeCount == 1 &&
      fabsf(airC - probeC[0]) > kMaxDifferenceC;
  const bool probeLayoutValid = (kBenchMode && !kPidUsesProbe2) ||
      probeCount == kTestProbeCount;
  const __FlashStringHelper *status = F("OK");
  sensorsReady = !shutdownLatched && airValid &&
      allProbesValid && probeLayoutValid && !disagreement;
  if (shutdownLatched) {
    status = F("SHUTDOWN_LATCHED");
  } else if (emergencyStopped) {
    status = F("E_STOP_LATCHED");
  } else if (!airValid) {
    status = F("TMP117_FAULT");
  } else if (!probeLayoutValid) {
    status = F("TEST_REQUIRES_TWO_DS18B20");
  } else if (!allProbesValid) {
    status = F("DS18B20_FAULT");
  } else if (disagreement) {
    status = F("SENSOR_DISAGREEMENT");
  }
  if (!sensorsReady || emergencyStopped) {
    stopOutput();
  }
  const bool heatingAllowed = runEnabled && sensorsReady;
  uint8_t pwm = 0;
  if (heatingAllowed) {
    const float elapsedSeconds = havePreviousFeedback
        ? (nowMs - previousPidMs) / 1000.0F : kSampleMs / 1000.0F;
    const float feedbackC = kPidUsesProbe2 ? probeC[kPidProbeIndex] : airC;
    pwm = calculatePwm(feedbackC, elapsedSeconds);
    previousPidMs = nowMs;
  } else {
    integral = 0.0F;
    havePreviousFeedback = false;
  }
  analogWrite(kHeaterPin, pwm);
  probes.requestTemperatures();
  conversionStartedMs = millis();

  Serial.print(F("HEAT/FAN COMMAND: "));
  Serial.print(pwm == 0 ? F("OFF") : F("ON"));
  Serial.print(F(" | PWM: "));
  Serial.print(pwm);
  Serial.print(F("/255 | STATUS: "));
  Serial.print(status);
  if (shutdownLatched) {
    Serial.print(F(" | TRIGGER: "));
    Serial.print(shutdownSensor);
  }
  Serial.println();

  Serial.print(kPidUsesProbe2 ? F("  AIR (TMP117): ") : F("  AIR (TMP117 PID): "));
  if (airValid) {
    Serial.print(airC, 2);
    Serial.print(F(" C"));
  } else {
    Serial.print(F("unavailable"));
  }
  for (uint8_t i = 0; i < probeCount; ++i) {
    Serial.print(F(" | Temp Probe #"));
    if (!kBenchMode) {
      Serial.print(i == 1 ? F("1 ") : F("2 "));
    } else {
      Serial.print(kPidUsesProbe2 && i == kPidProbeIndex ? F(" (PID): ") : F(": "));
    }
    if (isfinite(probeC[i])) {
      Serial.print(probeC[i], 2);
      Serial.print(F(" C"));
    } else {
      Serial.print(F("unavailable"));
    }
  }
  Serial.println();
  if (!kBenchMode) {
    const float farAirC = probeCount > 0 ? probeC[0] : NAN;
    reportChamberTest(nowMs, airValid ? airC : NAN, farAirC, heatingAllowed);
  }
  Serial.print(F("DATA,"));
  Serial.print(airValid ? airC : NAN, 2);
  Serial.print(',');
  Serial.print(probeCount > 0 ? probeC[0] : NAN, 2);
  Serial.print(',');
  Serial.print(probeCount > 1 ? probeC[1] : NAN, 2);
  Serial.print(',');
  Serial.print(pwm);
  Serial.print(',');
  Serial.print(runEnabled ? 1 : 0);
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
  Serial.println();
}

}  // namespace

void setup() {
  digitalWrite(kHeaterPin, LOW);
  pinMode(kHeaterPin, OUTPUT);
  Serial.begin(115200);
  Wire.begin();
  Wire.setWireTimeout(25000, true);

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
  if (runEnabled && nowMs - lastHeartbeatMs >= kLinkTimeoutMs) {
    stopOutput();
    Serial.println(F("ERR,LINK_TIMEOUT"));
  }
  readCommands(nowMs);
  if (nowMs - conversionStartedMs >= kSampleMs) {
    sampleAndReport(nowMs);
  }
}
