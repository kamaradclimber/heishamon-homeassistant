"""Regression tests for numeric zero in HeishaMon MQTT statistics."""

import json

import pytest

from custom_components.aquarea.definitions.values import ms_to_secs, read_stats_json

MQTT_PREFIX = "panasonic_heat_pump/"
# Numeric values from a real ESP32 / HeishaMon v4.4.1 stats message.
STATS = {
    "uptime": 874584092,
    "voltage": 3.3,
    "free memory": 60,
    "free heap": 196664,
    "wifi": 100,
    "mqtt reconnects": 4,
    "total reads": 174913,
    "good reads": 174910,
    "bad crc reads": 0,
    "bad header reads": 2,
    "too short reads": 0,
    "too long reads": 1,
    "timeout reads": 0,
    "version": "v4.4.1",
    "board": "ESP32",
    "rules active": 0,
}
STATS_FIELDS = [
    ("STAT1_rssi", "wifi"),
    ("STAT1_uptime", "uptime"),
    ("STAT1_total_reads", "total reads"),
    ("STAT1_good_reads", "good reads"),
    ("STAT1_badcrc_reads", "bad crc reads"),
    ("STAT1_badheader_reads", "bad header reads"),
    ("STAT1_tooshort_reads", "too short reads"),
    ("STAT1_toolong_reads", "too long reads"),
    ("STAT1_timeout_reads", "timeout reads"),
    ("STAT1_voltage", "voltage"),
    ("STAT1_freememory", "free memory"),
    ("STAT1_freeheap", "free heap"),
    ("STAT1-mqttreconnects", "mqtt reconnects"),
    ("STAT1-active-rules", "rules active"),
]


@pytest.mark.parametrize("field", [field for _, field in STATS_FIELDS])
def test_stats_json_real_payload(field):
    assert read_stats_json(field, json.dumps(STATS)) == float(STATS[field])


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (0, 0.0),
        (0.0, 0.0),
        (-0.0, -0.0),
        ("0", 0.0),
        (2, 2.0),
        (3.3, 3.3),
        (-2, -2.0),
        ("1.25", 1.25),
        (None, None),
        ("", None),
        ([], None),
        ({}, None),
        # Preserve existing handling of booleans, distinct from JSON numbers.
        (False, None),
        (True, 1.0),
    ],
)
def test_stats_json_value_conversion(value, expected):
    actual = read_stats_json("counter", json.dumps({"counter": value}))
    if expected is None:
        assert actual is None
    else:
        assert type(actual) is float
        assert actual == expected


def test_stats_json_missing_field():
    assert read_stats_json("counter", "{}") is None


@pytest.mark.parametrize(
    ("value", "error"),
    [("invalid", ValueError), ([1], TypeError), ({"value": 1}, TypeError)],
)
def test_stats_json_preserves_conversion_errors(value, error):
    with pytest.raises(error):
        read_stats_json("counter", json.dumps({"counter": value}))


@pytest.mark.parametrize(
    ("value", "expected"), [(0.0, 0.0), (1234.0, 1.234), (None, None)]
)
def test_ms_to_secs(value, expected):
    assert ms_to_secs(value) == expected


def test_ms_to_secs_preserves_false():
    assert ms_to_secs(False) is None


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        ('{"uptime": 0}', 0.0),
        ('{"uptime": "0"}', 0.0),
        ('{"uptime": 1234}', 1.234),
        ('{"uptime": null}', None),
        ("{}", None),
    ],
)
def test_uptime_conversion(payload, expected):
    assert ms_to_secs(read_stats_json("uptime", payload)) == expected


@pytest.mark.parametrize(("topic_id", "field"), STATS_FIELDS)
def test_stats_sensor_description(topic_id, field):
    from custom_components.aquarea.definitions.sensors import build_sensors

    description = next(
        sensor
        for sensor in build_sensors(MQTT_PREFIX)
        if sensor.heishamon_topic_id == topic_id
    )
    assert description.key == f"{MQTT_PREFIX}stats"
    assert description.state is not None
    expected = float(STATS[field])
    if field == "uptime":
        expected /= 1000
    assert description.state(json.dumps(STATS)) == expected
    assert description.state(json.dumps({field: 0})) == 0.0
    assert description.state(json.dumps({field: None})) is None
    assert description.state("{}") is None
