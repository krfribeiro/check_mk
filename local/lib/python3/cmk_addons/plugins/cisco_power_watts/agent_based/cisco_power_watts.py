#!/usr/bin/env python3
# Copyright (C) 2026 Ricardo Ribeiro - License: GNU General Public License v2
#
# Checkmk 2.4 plugin: power consumption (watts) of Cisco devices.
#
# The built-in checks only cover part of this:
#   * cisco_power ("Power ...") shows the state of the power supplies only.
#   * cisco_temperature reads CISCO-ENTITY-SENSOR-MIB but only uses the sensors
#     of type celsius and dBm, the watts sensors are dropped.
#   * cisco_fru_powerusage ("FRU power usage ...") computes amps x nominal
#     voltage from CISCO-ENTITY-FRU-CONTROL-MIB (power budget), not a measured
#     consumption, and only on devices that fill cefcFRUTotalSystemCurrent.
#
# This plugin creates one service "Power consumption <sensor>" for every sensor of
# CISCO-ENTITY-SENSOR-MIB with entSensorType = watts(6), e.g. input/output power
# of the power supplies on Nexus, Catalyst 9k, ASR/ISR, ... The value is shown in
# watts with the metric "power" (graph). Levels come from the device thresholds
# (entSensorThresholdTable) unless set with the rule
# "Cisco power consumption (watts)".
#
# Example (Nexus):
#   entPhysicalName.470         = STRING: "PowerSupply-1 Input Power"
#   entSensorType.470           = INTEGER: watts(6)
#   entSensorScale.470          = INTEGER: units(9)
#   entSensorPrecision.470      = INTEGER: 0
#   entSensorValue.470          = INTEGER: 212
#   entSensorStatus.470         = INTEGER: ok(1)

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from cmk.agent_based.v2 import (
    all_of,
    check_levels,
    CheckPlugin,
    CheckResult,
    contains,
    DiscoveryResult,
    exists,
    OIDCached,
    OIDEnd,
    Result,
    Service,
    SNMPSection,
    SNMPTree,
    State,
    StringTable,
)

SENSOR_TYPE_WATTS = "6"

# CISCO-ENTITY-SENSOR-MIB::entSensorScale -> exponent
SCALE_EXPONENT = {
    "1": -24,  # yocto
    "2": -21,  # zepto
    "3": -18,  # atto
    "4": -15,  # femto
    "5": -12,  # pico
    "6": -9,  # nano
    "7": -6,  # micro
    "8": -3,  # milli
    "9": 0,  # units
    "10": 3,  # kilo
    "11": 6,  # mega
    "12": 9,  # giga
    "13": 12,  # tera
    "14": 18,  # exa
    "15": 15,  # peta
    "16": 21,  # zetta
    "17": 24,  # yotta
}

# CISCO-ENTITY-SENSOR-MIB::entSensorStatus
SENSOR_STATUS = {
    "1": (State.OK, "ok"),
    "2": (State.UNKNOWN, "unavailable"),
    "3": (State.CRIT, "non-operational"),
}

# entSensorThresholdSeverity: other(1), minor(10), major(20), critical(30)
SEVERITY_WARN = {"10"}
SEVERITY_CRIT = {"20", "30"}
SEVERITY_OTHER = {"1"}
# entSensorThresholdRelation: lessThan(1), lessOrEqual(2), greaterThan(3),
# greaterOrEqual(4), equalTo(5), notEqualTo(6)
RELATION_LOWER = {"1", "2"}
RELATION_UPPER = {"3", "4"}

Levels = tuple[float, float] | None


@dataclass(frozen=True)
class PowerSensor:
    sensor_id: str
    status: str
    watts: float | None
    dev_levels_upper: Levels
    dev_levels_lower: Levels


Section = Mapping[str, PowerSensor]


def _to_float(value: str) -> float | None:
    try:
        return float(value)
    except ValueError:
        return None


def _device_levels(
    thresholds: Sequence[tuple[str, str, float]], relations: set[str], upper: bool
) -> Levels:
    """Build (warn, crit) from the device thresholds of one direction

    >>> _device_levels([("10", "4", 400.0), ("30", "4", 450.0)], RELATION_UPPER, True)
    (400.0, 450.0)
    >>> _device_levels([("1", "4", 450.0)], RELATION_UPPER, True)
    (450.0, 450.0)
    >>> _device_levels([("20", "1", 10.0)], RELATION_LOWER, False)
    (10.0, 10.0)
    >>> _device_levels([("20", "1", 10.0)], RELATION_UPPER, True) is None
    True
    """
    pick = min if upper else max
    rel = [(sev, val) for sev, relation, val in thresholds if relation in relations]
    warn_vals = [val for sev, val in rel if sev in SEVERITY_WARN]
    crit_vals = [val for sev, val in rel if sev in SEVERITY_CRIT]
    if not warn_vals and not crit_vals:
        # Only thresholds with severity "other": use them as critical level
        crit_vals = [val for sev, val in rel if sev in SEVERITY_OTHER]
    warn = pick(warn_vals) if warn_vals else None
    crit = pick(crit_vals) if crit_vals else None
    if warn is None and crit is None:
        return None
    if warn is None:
        warn = crit
    if crit is None:
        crit = warn
    assert warn is not None and crit is not None
    return warn, crit


def parse_cisco_power_watts(string_table: Sequence[StringTable]) -> Section:
    """
    >>> section = parse_cisco_power_watts([
    ...     [["470", "PowerSupply-1 Input Power"], ["471", "PowerSupply-1 Temp"],
    ...      ["480", "PS2"], ["481", "PS2"]],
    ...     [["470", "6", "9", "0", "212", "1"], ["471", "8", "9", "0", "30", "1"],
    ...      ["480", "6", "8", "1", "1234567", "1"], ["481", "6", "9", "0", "5", "2"]],
    ...     [["470.1", "10", "4", "400"], ["470.2", "30", "4", "450"]],
    ... ])
    >>> sorted(section)
    ['PS2', 'PS2 481', 'PowerSupply-1 Input Power']
    >>> section["PowerSupply-1 Input Power"]
    PowerSensor(sensor_id='470', status='1', watts=212.0, dev_levels_upper=(400.0, 450.0), dev_levels_lower=None)
    >>> round(section["PS2"].watts, 4)
    123.4567
    >>> section["PS2 481"].watts is None
    True
    """
    names_info, sensor_info, threshold_info = string_table
    names = {oid_end: name.strip() for oid_end, name in names_info}

    sensors = {
        row[0]: row
        for row in sensor_info
        if len(row) == 6 and row[1] == SENSOR_TYPE_WATTS
    }

    raw_thresholds: dict[str, list[tuple[str, str, str]]] = {}
    for endoid, severity, relation, value in threshold_info:
        sensor_id = endoid.split(".")[0]
        if sensor_id in sensors and value:
            raw_thresholds.setdefault(sensor_id, []).append((severity, relation, value))

    section: dict[str, PowerSensor] = {}
    for sensor_id, (_, _, scale, precision, value, status) in sorted(
        sensors.items(), key=lambda kv: int(kv[0]) if kv[0].isdigit() else 0
    ):
        try:
            factor = 10.0 ** (SCALE_EXPONENT.get(scale, 0) - int(precision or 0))
        except ValueError:
            factor = 1.0

        thresholds = [
            (sev, rel, val * factor)
            for sev, rel, raw in raw_thresholds.get(sensor_id, [])
            if (val := _to_float(raw)) is not None
        ]
        raw_value = _to_float(value) if status == "1" else None

        item = names.get(sensor_id) or sensor_id
        if item in section:
            item = f"{item} {sensor_id}"

        section[item] = PowerSensor(
            sensor_id=sensor_id,
            status=status,
            watts=None if raw_value is None else raw_value * factor,
            dev_levels_upper=_device_levels(thresholds, RELATION_UPPER, True),
            dev_levels_lower=_device_levels(thresholds, RELATION_LOWER, False),
        )
    return section


snmp_section_cisco_power_watts = SNMPSection(
    name="cisco_power_watts",
    parse_function=parse_cisco_power_watts,
    detect=all_of(
        contains(".1.3.6.1.2.1.1.1.0", "cisco"),
        exists(".1.3.6.1.4.1.9.9.91.1.1.1.1.*"),
    ),
    fetch=[
        SNMPTree(
            base=".1.3.6.1.2.1.47.1.1.1.1",
            oids=[
                OIDEnd(),
                OIDCached("7"),  # ENTITY-MIB::entPhysicalName
            ],
        ),
        SNMPTree(
            base=".1.3.6.1.4.1.9.9.91.1.1.1.1",
            oids=[
                OIDEnd(),
                "1",  # entSensorType
                "2",  # entSensorScale
                "3",  # entSensorPrecision
                "4",  # entSensorValue
                "5",  # entSensorStatus
            ],
        ),
        SNMPTree(
            base=".1.3.6.1.4.1.9.9.91.1.2.1.1",
            oids=[
                OIDEnd(),
                "2",  # entSensorThresholdSeverity
                "3",  # entSensorThresholdRelation
                "4",  # entSensorThresholdValue
            ],
        ),
    ],
)


def discover_cisco_power_watts(section: Section) -> DiscoveryResult:
    for item, sensor in section.items():
        if sensor.status == "1":
            yield Service(item=item)


def _levels(params: Mapping[str, Any], key: str, device: Levels) -> Any:
    """Own levels from the rule win, else device levels (unless disabled)

    >>> _levels({}, "levels_upper", (1.0, 2.0))
    ('fixed', (1.0, 2.0))
    >>> _levels({"levels_upper": ("fixed", (5.0, 6.0))}, "levels_upper", (1.0, 2.0))
    ('fixed', (5.0, 6.0))
    >>> _levels({"levels_upper": ("no_levels", None)}, "levels_upper", (1.0, 2.0))
    ('no_levels', None)
    >>> _levels({"device_levels": False}, "levels_upper", (1.0, 2.0))
    ('no_levels', None)
    """
    if (own := params.get(key)) is not None:
        return own
    if device is not None and params.get("device_levels", True):
        return ("fixed", device)
    return ("no_levels", None)


def check_cisco_power_watts(item: str, params: Mapping[str, Any], section: Section) -> CheckResult:
    if (sensor := section.get(item)) is None:
        return

    if sensor.watts is None:
        state, text = SENSOR_STATUS.get(sensor.status, (State.UNKNOWN, f"unknown[{sensor.status}]"))
        yield Result(state=state, summary=f"Sensor status: {text}")
        return

    yield from check_levels(
        sensor.watts,
        levels_upper=_levels(params, "levels_upper", sensor.dev_levels_upper),
        levels_lower=_levels(params, "levels_lower", sensor.dev_levels_lower),
        metric_name="power",
        render_func=lambda v: f"{v:.1f} W",
        label="Power",
        boundaries=(0, None),
    )
    if sensor.dev_levels_upper or sensor.dev_levels_lower:
        parts = []
        if sensor.dev_levels_upper:
            parts.append("upper %.1f/%.1f W" % sensor.dev_levels_upper)
        if sensor.dev_levels_lower:
            parts.append("lower %.1f/%.1f W" % sensor.dev_levels_lower)
        yield Result(state=State.OK, notice="Device levels (warn/crit): " + ", ".join(parts))


check_plugin_cisco_power_watts = CheckPlugin(
    name="cisco_power_watts",
    service_name="Power consumption %s",
    discovery_function=discover_cisco_power_watts,
    check_function=check_cisco_power_watts,
    check_ruleset_name="cisco_power_watts",
    check_default_parameters={"device_levels": True},
)
