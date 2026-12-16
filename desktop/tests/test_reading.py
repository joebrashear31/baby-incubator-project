"""Tests for DATA-line parsing in the desktop dashboard.

Run from the repo root:
    uv run --with pytest --with "pyserial>=3.5,<4" pytest desktop/tests
"""

import math
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from incubator import BLOCK_LABELS, FAULT_MESSAGES, Reading  # noqa: E402

BASE_17 = ["DATA", "36.10", "35.90", "36.40", "255", "1", "OK", "37.00", "37.50", "", "0",
           "0", "0", "HEAT_TO_TARGET", "WARMUP_FULL", "", "123456"]


def line(*extra, **overrides):
    fields = list(BASE_17)
    for index, value in overrides.items():
        fields[int(index[1:])] = value
    return ",".join([*fields, *extra])


def test_legacy_17_field_line_has_no_fault_telemetry():
    reading = Reading.parse(line())
    assert reading is not None
    assert reading.reasons is None and reading.failures is None
    assert reading.sensor_fault("air") is None


def test_23_field_line_parses_reasons_and_failures():
    reading = Reading.parse(line("OK", "DISCONNECTED_OR_CRC", "OK", "0", "3", "0",
                                 f6="FAR_MISSING", f14="SENSOR_HOLD"))
    assert reading is not None
    assert reading.reasons == ("OK", "DISCONNECTED_OR_CRC", "OK")
    assert reading.failures == (0, 3, 0)
    assert reading.heater_phase == "SENSOR_HOLD"
    assert reading.sensor_fault("far") == ("DISCONNECTED_OR_CRC", 3)
    assert reading.sensor_fault("air") is None


def test_nan_temperature_from_failed_sensor():
    reading = Reading.parse(line("I2C_TIMEOUT", "OK", "OK", "1", "0", "0", f1="nan"))
    assert reading is not None and math.isnan(reading.air)
    assert reading.sensor_fault("air") == ("I2C_TIMEOUT", 1)


def test_absent_slot_is_not_a_fault():
    reading = Reading.parse(line("OK", "OK", "ABSENT", "0", "0", "0", f3="nan"))
    assert reading.sensor_fault("plate") is None


def test_pending_reports_zero_failures():
    reading = Reading.parse(line("PENDING", "OK", "OK", "0", "0", "0"))
    assert reading.sensor_fault("air") == ("PENDING", 0)


@pytest.mark.parametrize("extra", [
    ("BOGUS", "OK", "OK", "0", "0", "0"),        # unknown reason code
    ("OK", "OK", "OK", "0", "256", "0"),         # counter out of range
    ("OK", "OK", "OK", "0", "x", "0"),           # counter not an integer
    ("OK", "OK", "OK", "0", "0"),                # 22 fields
])
def test_malformed_fault_fields_are_rejected(extra):
    assert Reading.parse(line(*extra)) is None


def test_unknown_phase_is_rejected():
    assert Reading.parse(line(f14="WAIT_AIR")) is None


def test_every_new_status_has_a_label():
    for sensor in ("CHAMBER", "FAR", "PLATE"):
        assert f"{sensor}_MISSING" in BLOCK_LABELS
        assert f"{sensor}_TIMEOUT" in BLOCK_LABELS
        assert f"{sensor}_TIMEOUT" in FAULT_MESSAGES
    for removed in ("WAIT_AIR", "WAIT_DS", "VERIFYING"):
        assert removed not in BLOCK_LABELS


@pytest.mark.parametrize("mode, expected", [
    ("OPEN_LOOP", 60.0), ("IDLE", 60.0), ("HEAT_TO_TARGET", 37.5), ("PID", 37.5), ("TEST", 37.5),
])
def test_plate_cutoff_depends_on_mode(mode, expected):
    reading = Reading.parse(line(f13=mode))
    assert reading.cutoff_for("plate") == expected
    assert reading.cutoff_for("air") == 37.5
    assert reading.cutoff_for("far") == 37.5


def test_plate_above_cutoff_has_a_message():
    assert "PLATE_ABOVE_CUTOFF" in FAULT_MESSAGES
