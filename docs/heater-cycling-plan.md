# Heater 100% ↔ 0% cycling — analysis and plan (2026-12-15)

Status: PLAN ONLY. No code changed. Do not upload firmware, or start, stop or disconnect hardware, without explicit user direction. Keep the existing uncommitted changes.

## Root cause of the cycle (firmware/IncubatorMultiProbe/IncubatorMultiProbe.ino)

The recovery logic (lines ~543–566) produces a 3-sample loop:

| Sample | Event | PWM |
|---|---|---|
| n | Heater was at 100%; all 3 sensors invalid → `recoveryLeft = 2` | 0 |
| n+1 | valid → `recoveryLeft = 1`, VERIFYING | 0 |
| n+2 | valid → `recoveryLeft = 0` | 255 |
| n+3 | all 3 invalid again → back to n | 0 |

- The firmware is too strict: one bad sample stops heat, and two more good samples are needed to resume. Heat is on about 1/3 of the time, so the chamber stays near 25°C.
- The trigger correlates with heater load, not with sample timing. Sampling is identical at 0% and 100%; only the sample after 100% fails. TMP117 (I²C) and the DS18B20s (OneWire, D2) share only power and ground. This is a hypothesis to test, not a hardware diagnosis. The 85.69 / 111.87°C spike in incubator-20261215-213929.csv also happened with the heaters on (PWM 128).

## Other findings

- In recovery, TMP117 data-ready gating (lines ~371–381) returns NAN for CONVERSION_PENDING. A pending reading is treated as a failure and cancels the run (`stopOutput()`). The TMP117 cycle (~1 s default) and kSampleMs (1000) race.
- `if (!airValid) tmpReady = false;` (line ~519) forces a device-ID re-read after every fault.
- The TMP117 ID check `(id & 0x0FFF) == 0x0117` is correct (bits 15:12 = revision). Address 0x48 assumes ADD0 = GND (0x49 V+, 0x4A SDA, 0x4B SCL). Not verified against the TI datasheet (site blocked); from memory. Not the cause, since valid reads occur.
- Probes are discovered only in setup(), and exactly 2 are required. A probe missed at boot leaves heating blocked until reset. Roles come from ROM search order, not physical position.

## Proposed changes

1. Telemetry: add a reason code for each sensor to the DATA line (TMP: I2C_TIMEOUT / NO_RESPONSE / WRITE_ERR / INCOMPLETE / PENDING / RANGE; DS: DISCONNECTED_OR_CRC (-127) / POR_85 / RANGE).
2. Sort each sensor reading as VALID / PENDING / FAILED / OVERTEMP. PENDING keeps the last valid value and leaves the counters unchanged.
3. Remove `recoveryLeft`/VERIFYING. Keep a consecutive-failure counter for each sensor (chamber, far, plate). The heater holds its last PWM while every counter is < 5 (taper uses the last valid chamber value). At 5 → stopOutput with status `<SENSOR>_TIMEOUT`. Reset counters on a valid reading and on START/OPEN/HEAT. Starting a run still requires all sensors valid.
4. TMP117: read the result register every sample (0x8000 → PENDING). Remove data-ready gating. Re-check the device ID only after a NACK/timeout.
5. (NEEDS USER DECISION) Overheat plausibility: a jump of more than X°C from the last valid reading in one sample, or exactly 85.00°C from a DS18B20, counts as FAILED. A plausible reading ≥ cutoff still latches immediately. The 40°C hardware cutoffs remain the backstop.
6. (NEEDS USER DECISION) Assign probe roles by hardcoded ROM after physical verification. Optionally re-scan the bus while idle.
7. desktop/incubator.py: map the new statuses, failure counters and reason codes. Remove the WAIT_*/VERIFYING labels.
8. Optional user-run load test: TEST 1 vs OPEN 025 vs HEAT. If failures scale with load, check the sensor GND/5 V routing relative to the heater return.

Keep: open-loop tests, PID tests, fan controls, CSV logging, the 37°C target with the 36–37°C taper, the five-reading median filter.
