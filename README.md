# Arduino Incubator Prototype

This repository contains the embedded software for a classroom incubator proof
of concept. The current milestone uses a DS18B20 as the primary temperature
sensor and an Adafruit TMP117 as an independent cross-check. The sensors control
an LED-only MOSFET bench circuit and report the result over USB serial.

## Current hardware

- Arduino Uno R3
- Adafruit TMP117 temperature sensor breakout
- Waterproof DS18B20 temperature probe
- 4.7 kohm DS18B20 data pull-up resistor
- IRLB8721 logic-level N-channel MOSFET
- 220 ohm MOSFET gate resistor
- 10 kohm gate pull-down resistor
- LED and 220 ohm to 1 kohm LED current-limiting resistor
- USB cable
- Breadboard and jumper wires

The LED represents the heater during this milestone. Leave the 12 V supply and
real heater disconnected.

## Wiring

Disconnect USB power before changing the wiring.

| TMP117 | Arduino Uno R3 |
| --- | --- |
| VIN | 5V |
| GND | GND |
| SDA | A4/SDA |
| SCL | A5/SCL |

| DS18B20 | Arduino Uno R3 |
| --- | --- |
| VDD/red | 5V |
| GND/black | GND |
| DATA/yellow or white | D2 |

Install a 4.7 kohm pull-up resistor between DATA/D2 and 5V. Probe wire colors
can vary, so confirm the seller's pinout before applying power.

The low-current MOSFET test circuit uses the following connections:

| Connection | Destination |
| --- | --- |
| Arduino D9 | 220 ohm resistor, then MOSFET gate |
| MOSFET gate | 10 kohm resistor to ground |
| MOSFET source | Arduino ground |
| MOSFET drain | LED cathode |
| LED anode | Current-limiting resistor, then Arduino 5V |

If you are using individual jumper wires, solder the included pin header to the
TMP117 breakout before placing it on a solderless breadboard. A STEMMA QT cable
with appropriate Uno-side connectors can be used instead.

## Arduino libraries

Install these libraries through the Arduino IDE Library Manager:

1. `Adafruit TMP117`
2. `Adafruit BusIO`
3. `Adafruit Unified Sensor`
4. `DallasTemperature`
5. `OneWire`

The sketch is located at
[`firmware/Incubator/Incubator.ino`](firmware/Incubator/Incubator.ino).

## Run the bench test

1. Connect both sensors using the wiring tables above.
2. Connect the Uno to the computer over USB.
3. Open `firmware/Incubator/Incubator.ino` in the Arduino IDE.
4. Select **Arduino Uno** and the Uno's serial port.
5. Compile and upload the sketch.
6. Open Serial Monitor at **115200 baud**.

The sketch prints one CSV row per second:

```text
elapsed_ms,ds18b20_c,tmp117_c,difference_c,primary_status,crosscheck_status,heater_state,temperature_state
0,23.750,23.742,0.008,OK,OK,ON,NORMAL
1000,23.750,23.750,0.000,OK,OK,ON,NORMAL
```

The first column is elapsed time since the Uno started. The next two columns
are the DS18B20 and TMP117 temperatures in degrees Celsius, followed by their
absolute difference. The remaining columns report each sensor's health, the
simulated heater output, and the temperature safety state.

Possible status values are:

| Status | Meaning |
| --- | --- |
| `OK` | The sensor responded and the reading was plausible. |
| `DS18B20_NOT_FOUND` | The primary probe is missing or disconnected. |
| `DS18B20_INVALID` | The primary reading is outside its plausible range. |
| `TMP117_NOT_FOUND` | No TMP117 was available during initialization. |
| `TMP117_INIT_FAILED` | A device responded but could not initialize as a TMP117. |
| `TMP117_DISCONNECTED` | A previously initialized TMP117 stopped responding. |
| `TMP117_INVALID` | The TMP117 reading is outside its plausible range. |

The current temporary bench profile turns the LED on at or below 25.8 C and off
at or above 26.2 C. It reports a warning at 27.0 C and latches shutdown at
28.0 C until both sensors fall below 27.0 C. Set
`kBenchTestProfileEnabled` to `false` to restore the empty-enclosure thresholds:
LED on at 34.8 C, off at 35.2 C, warning at 36.0 C, shutdown at 37.0 C, and
restart below 36.0 C. Any missing,
disconnected, or invalid sensor reading immediately turns the output off. A
difference greater than 1.0 C between the sensors also turns the output off and
reports `SENSOR_DISAGREEMENT`. The sketch retries both sensors on later samples.
It does not implement PID control or authorize connecting the real heater in
this milestone.

## Multi-probe heater firmware

[`firmware/IncubatorMultiProbe/IncubatorMultiProbe.ino`](firmware/IncubatorMultiProbe/IncubatorMultiProbe.ino)
drives the four heater outputs and the fan from the desktop dashboard
([`desktop/incubator.py`](desktop/incubator.py)). It reads three sensors once
per second:

| Sensor | Role | Status name |
| --- | --- | --- |
| TMP117 (I2C, 0x48) | Chamber air, control input | `CHAMBER` |
| DS18B20 #1 (D2) | Far-side air | `FAR` |
| DS18B20 #2 (D2) | Aluminum plate | `PLATE` |

DS18B20 roles follow the OneWire ROM search order, not physical position. The
ROM addresses print at boot.

### Sensor fault handling

Each sample sorts every sensor reading into one of four classes:

| Class | Meaning | Effect |
| --- | --- | --- |
| VALID | Plausible reading below the cutoff. | Resets that sensor's miss counter. |
| PENDING | TMP117 returned `0x8000` (no conversion yet). | Keeps the last valid value. The counter is unchanged. A fourth PENDING in a row counts as FAILED. |
| FAILED | Bus error, out of range, or implausible (see below). | Adds one to that sensor's miss counter. |
| OVERTEMP | Plausible reading at or above that sensor's latch limit. | Latches `SHUTDOWN_LATCHED` immediately. |

A reading counts as FAILED, not as a real temperature, when:

- it jumps more than 10 °C from that sensor's last valid reading in one sample;
- a DS18B20 reports exactly 85.00 °C (its power-on value).

After 5 misses in a row, the next reading becomes the new baseline. A real
overtemperature that persists therefore still latches the shutdown within about
6 s. The 40 °C hardware cutoffs remain the backstop.

During an active run (Heat, PID, fixed power, heater test, or fans only), the
heaters hold their last PWM while every sensor's miss counter is below 5:

- When the chamber sensor is the one missing, the phase is `SENSOR_HOLD` and the
  last command is reused. The taper and the PID are not updated from stale data.
- At 5 consecutive misses on any sensor, all output stops. The status is
  `CHAMBER_TIMEOUT`, `FAR_TIMEOUT` or `PLATE_TIMEOUT` for that sample, and the
  firmware prints `INFO,SENSOR_TIMEOUT,<SENSOR>,<reason>`.
- Starting any run still requires every sensor to read VALID on the latest
  sample. Counters reset on `START`, `OPEN` and `HEAT`.

The TMP117 result register is read every sample. The device ID is re-checked
only after an I2C bus error.

### Plate limit for fixed-power (OPEN) runs

To measure how hot the heater pads get, the plate probe (DS18B20 #2) uses a
60 °C latch during fixed-power `OPEN` runs, fan-only runs, and idle. In every
mode, the chamber air (TMP117) and far-side air (DS18B20 #1) still latch at the
run's cutoff (37.5 °C at most). Heat, PID and heater `TEST` runs keep the normal
cutoff for the plate too.

After a pad test, `HEAT` and `START` are rejected with
`ERR,START_BLOCKED,PLATE_ABOVE_CUTOFF`, and `TEST` with `ERR,TEST_BLOCKED`,
until the plate's last valid reading falls below the cutoff. This avoids a latch
on the first sample of the next run. Another `OPEN` run is still allowed.

Stay at the bench during a pad test. The 40 °C hardware cutoffs may trip before
the plate reaches 60 °C.

### Status values while running

| Status | Meaning |
| --- | --- |
| `OK` | All sensors valid. |
| `CHAMBER_MISSING`, `FAR_MISSING`, `PLATE_MISSING` | That sensor missed this sample. Output is held. |
| `CHAMBER_TIMEOUT`, `FAR_TIMEOUT`, `PLATE_TIMEOUT` | 5 misses in a row. Output stopped. Restart once readings return. |
| `TMP117_FAULT`, `DS18B20_FAULT` | A sensor is not valid while idle. Starting is blocked. |
| `TEST_REQUIRES_TWO_DS18B20` | Exactly two DS18B20 probes were not found at boot. |
| `SHUTDOWN_LATCHED` | A valid reading reached its latch limit (the cutoff, or 60 °C for the plate in `OPEN` runs and idle). Reset the Arduino to clear it. |
| `E_STOP_LATCHED` | E-Stop is latched. |

### DATA line

The firmware prints one `DATA` line per sample with 23 comma-separated fields:

```text
DATA,air_c,far_c,plate_c,pwm,on,status,target_c,cutoff_c,trigger,estop,fan_target,fan_duty,mode,phase,pid_base,arduino_ms,air_reason,far_reason,plate_reason,air_misses,far_misses,plate_misses
```

Temperatures are `nan` unless that sensor's reading was valid. The reason codes
are:

| Reason | Sensor | Meaning |
| --- | --- | --- |
| `OK` | All | Reading valid. |
| `ABSENT` | DS18B20 | No probe in this slot. |
| `PENDING` | TMP117 | No conversion yet (`0x8000`). |
| `I2C_TIMEOUT`, `NO_RESPONSE`, `WRITE_ERR`, `INCOMPLETE` | TMP117 | I2C bus error. |
| `WRONG_ID` | TMP117 | Device ID was not 0x0117. |
| `DISCONNECTED_OR_CRC` | DS18B20 | Probe returned -127 °C (missing or CRC error). |
| `POR_85` | DS18B20 | Probe returned its 85.00 °C power-on value. |
| `RANGE` | All | Reading outside the sensor's range. |
| `JUMP` | All | More than 10 °C from the last valid reading in one sample. |

The dashboard also accepts the older 11-, 13-, 14- and 17-field lines. Its probe
cards show the reason and count, for example `Missed · DISCONNECTED_OR_CRC · 3/5`.
Recorded CSV files end with six columns: `tmp117_reason`, `ds18b20_1_reason`,
`ds18b20_2_reason`, `tmp117_failures`, `ds18b20_1_failures` and
`ds18b20_2_failures`.

### Automated tests

The firmware tests build the real sketch on the computer against simulated
TMP117 and DS18B20 readings. They cover the hold, the 5-miss timeout, the
plausibility checks, and the shutdown latch. They need a C++17 compiler and do
not touch the hardware.

```bash
firmware/tests/host/run.sh
```

The dashboard tests check `DATA` line parsing. Run them from the repository root:

```bash
uv run --with pytest --with "pyserial>=3.5,<4" pytest desktop/tests
```

## Manual verification

Record the result of each check before adding another sensor or heater control.

| Check | Expected result | Status |
| --- | --- | --- |
| Start with the TMP117 connected | A plausible room temperature appears once per second with `OK`. | Passed — user verified on hardware |
| Bring a warm hand near the sensor | The reported temperature rises gradually. | Passed — rose from about 26 °C to 29 °C and returned to 26 °C |
| Run at normal room temperature | The test LED is on and CSV reports `ON,NORMAL`. | Not performed |
| Start with the TMP117 disconnected | The LED remains off and CSV reports `TMP117_NOT_FOUND,OFF,SENSOR_FAULT`. | Not performed |
| Reconnect the TMP117 | The sketch retries, returns to `OK`, and safely resumes control. | Not performed |
| Run the separate simulated-temperature sequence | Warning, shutdown latch, cooldown, and restart states follow the expected sequence. | Passed — user verified on hardware |
| Read the DS18B20 diagnostic sketch | Temperature rises when held and cools after release. | Passed — 23.75 C to about 28.06 C |
| Disconnect the DS18B20 data wire | CSV reports `PROBE_NOT_FOUND`. | Passed — user verified on hardware |
| Run the dual-sensor safety simulation | LED turns off at 26.2 C, reports a warning at 27 C, latches off at 28 C, and restarts only after the staged cooldown. | Passed — user verified the complete seven-stage sequence |

## Planned milestones

1. Verify the real TMP117 safely controls the LED-only MOSFET circuit, including
   sensor disconnection and reconnection.
2. Validate the DS18B20 primary sensor and TMP117 cross-check together using
   the LED-only MOSFET circuit.
3. Implement stale-data detection and a latched sensor
   fault state.
4. Add bounded PID control and CSV fields for requested and applied heater duty.
5. Validate one fused MOSFET/heater branch on the bench.
6. Scale to the final protected heater assembly and tune the empty enclosure.

This project is a classroom demonstration and is intended for testing an empty
enclosure.
