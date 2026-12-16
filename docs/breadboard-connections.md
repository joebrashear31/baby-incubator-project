# Breadboard Connections — LED-Only Bench Test

This connection list covers the Arduino Uno, DS18B20, TMP117, IRLB8721
MOSFET, and LED-only simulated heater. The 12 V supply and real heater must
remain disconnected.

## Power rails

| From | To | Purpose |
| --- | --- | --- |
| Arduino 5V | Breadboard red `+` rail | Low-current 5 V supply |
| Arduino GND | Breadboard blue `-` rail | Shared low-current ground |

## DS18B20 primary sensor

| From | To | Breadboard note |
| --- | --- | --- |
| DS18B20 red/VDD | Red `+` rail | Confirm probe wire colors with its seller |
| DS18B20 black/GND | Blue `-` rail | Confirm probe wire colors with its seller |
| DS18B20 yellow or white/DATA | J10 | DATA node |
| Arduino D2 | H10 | Shares the DATA node through connected row F10–J10 |
| 4.7 kohm resistor, leg 1 | G10 | Shares the DATA node |
| 4.7 kohm resistor, leg 2 | Red `+` rail | DATA pull-up; resistor direction does not matter |

## TMP117 cross-check sensor

| From | To | Purpose |
| --- | --- | --- |
| TMP117 VIN | Red `+` rail | Sensor power |
| TMP117 GND | Blue `-` rail | Shared ground |
| TMP117 SDA | Arduino A4/SDA | I2C data |
| TMP117 SCL | Arduino A5/SCL | I2C clock |

## IRLB8721 MOSFET control

With the MOSFET's printed face toward you and its legs pointing down, its pins
are Gate, Drain, Source from left to right. The verified placement uses J1, J2,
and J3.

| From | To | Purpose |
| --- | --- | --- |
| MOSFET Gate, J1 | One leg of 220 ohm resistor | Gate-current limiting |
| Other leg of 220 ohm resistor | Arduino D9 | Heater-control signal |
| MOSFET Gate, same connected row as J1 | One leg of 10 kohm resistor | Gate pull-down |
| Other leg of 10 kohm resistor | Blue `-` rail | Holds MOSFET off during reset |
| MOSFET Drain, J2 | LED cathode/short leg | Switched LED return |
| MOSFET Source, J3 | Blue `-` rail | Shared ground |

The MOSFET metal tab is electrically connected to Drain. Do not allow it to
touch another conductor or metal plate.

## LED simulated-heater load

| From | To | Purpose |
| --- | --- | --- |
| Red `+` rail | 1 kohm current-limiting resistor | Limits LED current |
| Other side of 1 kohm resistor | LED anode/long leg | LED positive |
| LED cathode/short leg | MOSFET Drain, same connected row as J2 | MOSFET switches LED on and off |

## Important limits

- This is a low-current, USB-powered LED test circuit.
- Never route heater or fan current through the solderless breadboard.
- Disconnect USB before moving wires.
- Re-upload `firmware/Incubator/Incubator.ino` after running a diagnostic
  simulation and before any later hardware test.
