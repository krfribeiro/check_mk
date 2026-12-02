#!/usr/bin/env python3
"""Power Check (LANCOM switches): PSU state/serial and switch serial number via SNMP.

Based on Power_Check 1.0.0 (Checkmk Exchange, author Nahal Zarrabi).
1.0.1: works on Checkmk 2.4.0p15 (only plain agent_based v2 API, no p21 features),
       tolerates a missing SNMP section instead of crashing.
"""

from cmk.agent_based.v2 import (
    CheckPlugin,
    CheckResult,
    DiscoveryResult,
    Result,
    Service,
    SimpleSNMPSection,
    SNMPTree,
    State,
    StringTable,
    all_of,
    contains,
)

DETECT_LANCOM = all_of(
    contains(".1.3.6.1.2.1.1.1.0", "LANCOM"),
    contains(".1.3.6.1.2.1.1.2.0", ".1.3.6.1.4.1.2356"),
)


def parse_power(string_table: StringTable) -> dict[str, dict[str, str]]:
    parsed = {}
    for idx, row in enumerate(string_table, start=1):
        if len(row) < 5:
            continue
        parsed[str(idx)] = {
            "psu1_state": row[1],
            "psu2_state": row[2],
            "psu1_serial": row[3],
            "psu2_serial": row[4],
        }
    return parsed


def parse_switch_serial(string_table: StringTable) -> dict[str, str]:
    parsed = {}
    for idx, row in enumerate(string_table, start=1):
        if len(row) < 2:
            continue
        parsed[str(idx)] = row[1]
    return parsed


snmp_section_power = SimpleSNMPSection(
    name="power_section",
    parse_function=parse_power,
    detect=DETECT_LANCOM,
    fetch=SNMPTree(
        base=".1.3.6.1.4.1.2356.16.1.1.1.40.1",
        oids=[
            "1",  # index
            "2",  # PSU1 state
            "3",  # PSU2 state
            "9",  # PSU1 serial
            "10",  # PSU2 serial
        ],
    ),
)

snmp_section_serial = SimpleSNMPSection(
    name="switch_serial_section",
    parse_function=parse_switch_serial,
    detect=DETECT_LANCOM,
    fetch=SNMPTree(
        base=".1.3.6.1.4.1.2356.16.1.13.2.2.1",
        oids=[
            "1",  # index
            "19",  # switch serial
        ],
    ),
)


def discover_power(
    section_power_section: dict[str, dict[str, str]] | None,
    section_switch_serial_section: dict[str, str] | None,
) -> DiscoveryResult:
    for switch in section_power_section or {}:
        yield Service(item=f"Switch{switch}")
        yield Service(item=f"Power{switch}-1")
        yield Service(item=f"Power{switch}-2")


def check_power(
    item: str,
    section_power_section: dict[str, dict[str, str]] | None,
    section_switch_serial_section: dict[str, str] | None,
) -> CheckResult:
    if item.startswith("Switch"):
        switch = item[len("Switch"):]
        serial = (section_switch_serial_section or {}).get(switch, "Unknown")
        yield Result(state=State.OK, summary=f"Serial number: {serial}")
        return

    if not item.startswith("Power") or "-" not in item:
        return

    switch, psu = item[len("Power"):].split("-", 1)
    power = (section_power_section or {}).get(switch)
    if not power:
        yield Result(state=State.UNKNOWN, summary="No power data")
        return

    if psu not in ("1", "2"):
        yield Result(state=State.UNKNOWN, summary="Unknown PSU")
        return

    status = power[f"psu{psu}_state"]
    serial = power[f"psu{psu}_serial"]
    yield Result(
        state=State.OK if status.strip().lower() == "good" else State.CRIT,
        summary=f"Serial number: {serial} | Status: {status}",
    )


check_plugin_power = CheckPlugin(
    name="power_check",
    sections=["power_section", "switch_serial_section"],
    service_name="%s",
    discovery_function=discover_power,
    check_function=check_power,
)
