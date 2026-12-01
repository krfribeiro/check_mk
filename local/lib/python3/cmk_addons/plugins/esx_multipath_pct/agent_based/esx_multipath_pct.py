#!/usr/bin/env python3
"""ESX host system multipath check with count and percentage levels.

Replaces the built-in (legacy) check ``esx_vsphere_hostsystem_multipath`` of
Checkmk 2.4: in 2.4 an agent based v2 plug-in with the same name takes
precedence over a legacy check, so services and history are kept.
Levels come from the ruleset "ESX Multipath Count (count and percentage)"
(``esx_multipath_levels``, see rulesets/), not from the built-in
"ESX Multipath Count" (``multipath_count``).

Default behaviour (no rule) is identical to the built-in check:
  * CRIT if a path is dead or unknown, WARN if a path is disabled

With a "custom levels" rule only the configured levels are evaluated, now per
path state as absolute counts and/or as a percentage of all paths of the LUN.
Parameters in the format of the built-in ruleset (fixed count tuples) are
still understood.
"""

from collections.abc import Mapping, Sequence
from typing import Any

from cmk.agent_based.v2 import (
    CheckPlugin,
    CheckResult,
    DiscoveryResult,
    Result,
    Service,
    State,
)

PATH_STATES = ("active", "dead", "disabled", "standby", "unknown")

# State of a single path when no custom levels are configured (built-in behaviour)
DEFAULT_PATH_ALERT = {
    "active": 0,
    "dead": 2,
    "disabled": 1,
    "standby": 0,
    "unknown": 2,
}

MARKERS = ("", "(!)", "(!!)", "(?)")

Section = Mapping[str, Sequence[str]]


def parse_multipath(section: Section) -> dict[str, list[tuple[str, str]]]:
    """Group config.storageDevice.multipathInfo triplets by LUN

    >>> parse_multipath({"config.storageDevice.multipathInfo": [
    ...     "lun1", "vmhba1:C0:T0:L1", "active", "lun1", "vmhba2:C0:T0:L1", "dead"]})
    {'lun1': [('active', 'vmhba1:C0:T0:L1'), ('dead', 'vmhba2:C0:T0:L1')]}
    """
    raw = section.get("config.storageDevice.multipathInfo")
    if not raw:
        return {}
    paths: dict[str, list[tuple[str, str]]] = {}
    for lun_id, path, state in zip(raw[::3], raw[1::3], raw[2::3]):
        paths.setdefault(lun_id, []).append((state, path))
    return paths


def discover_esx_multipath(section: Section) -> DiscoveryResult:
    for lun_id in parse_multipath(section):
        yield Service(item=lun_id)


# .
#   .--Parameters----------------------------------------------------------.


def _fixed(levels: object) -> tuple[float, float] | None:
    """Accept ("fixed", (warn, crit)) / ("no_levels", None) / None"""
    if isinstance(levels, (tuple, list)) and len(levels) == 2 and levels[0] == "fixed":
        warn, crit = levels[1]
        return float(warn), float(crit)
    return None


def _convert_legacy_limits(limits: Sequence[int]) -> dict[str, Any]:
    """Old tuple format of the built-in ruleset -> new per state dict

    Old semantic: CRIT if count < crit_min / > crit_max, WARN if < warn_min / > warn_max.
    "more than X" for integer counts equals "X + 1 or more".

    >>> _convert_legacy_limits((1, 2, 4, 5))
    {'levels_lower': ('fixed', (2, 1)), 'levels_upper': ('fixed', (5, 6))}
    >>> _convert_legacy_limits((0, 1))
    {'levels_upper': ('fixed', (1, 2))}
    """
    if len(limits) == 2:
        crit_min, warn_min = 0, 0
        warn_max, crit_max = limits
    else:
        crit_min, warn_min, warn_max, crit_max = limits
    converted: dict[str, Any] = {}
    if warn_min > 0 or crit_min > 0:
        converted["levels_lower"] = ("fixed", (warn_min, crit_min))
    converted["levels_upper"] = ("fixed", (warn_max + 1, crit_max + 1))
    return converted


def normalize_levels_map(levels_map: object) -> dict[str, dict[str, Any]] | None:
    """Return None for the default behaviour, else {path_state: {levels...}}

    Understands the built-in format (None / list / dict of tuples) as well as the
    format of this package's ruleset (("default", None) / ("custom", {...})).

    >>> normalize_levels_map(None) is None
    True
    >>> normalize_levels_map(("default", None)) is None
    True
    >>> normalize_levels_map({"dead": (0, 0, 0, 0)})
    {'dead': {'levels_upper': ('fixed', (1, 1))}}
    >>> normalize_levels_map(("custom", {"dead": {"levels_upper_perc": ("fixed", (25.0, 50.0))}}))
    {'dead': {'levels_upper_perc': ('fixed', (25.0, 50.0))}}
    """
    if isinstance(levels_map, tuple) and len(levels_map) == 2 and isinstance(levels_map[0], str):
        if levels_map[0] != "custom":
            return None
        levels_map = levels_map[1]
    if not levels_map or not isinstance(levels_map, dict):
        return None
    result: dict[str, dict[str, Any]] = {}
    for path_state, levels in levels_map.items():
        if not levels:
            continue
        if isinstance(levels, (tuple, list)):
            result[path_state] = _convert_legacy_limits(levels)
        elif isinstance(levels, dict):
            result[path_state] = dict(levels)
    return result


# .
#   .--Check---------------------------------------------------------------.


def _worse(current: tuple[int, str], new: tuple[int, str]) -> tuple[int, str]:
    return new if new[0] > current[0] else current


def _eval_upper(value: float, levels: object) -> tuple[int, float | None]:
    if (fixed := _fixed(levels)) is None:
        return 0, None
    warn, crit = fixed
    if value >= crit:
        return 2, crit
    if value >= warn:
        return 1, warn
    return 0, None


def _eval_lower(value: float, levels: object) -> tuple[int, float | None]:
    if (fixed := _fixed(levels)) is None:
        return 0, None
    warn, crit = fixed
    if value < crit:
        return 2, crit
    if value < warn:
        return 1, warn
    return 0, None


def evaluate_state_levels(count: int, total: int, levels: Mapping[str, Any]) -> tuple[int, str]:
    """Worst state of all configured levels for one path state, plus its text

    >>> evaluate_state_levels(1, 4, {"levels_upper_perc": ("fixed", (20.0, 50.0))})
    (1, '(!)(25.0% >= 20.0%)')
    >>> evaluate_state_levels(2, 4, {"levels_lower_perc": ("fixed", (75.0, 50.0))})
    (1, '(!)(50.0% < 75.0%)')
    >>> evaluate_state_levels(1, 4, {"levels_lower": ("fixed", (3, 2))})
    (2, '(!!)(less than 2)')
    >>> evaluate_state_levels(0, 4, {"levels_upper": ("fixed", (1, 2))})
    (0, '')
    """
    pct = 100.0 * count / total if total else 0.0
    worst = (0, "")

    state, thr = _eval_lower(count, levels.get("levels_lower"))
    if state:
        worst = _worse(worst, (state, "less than %d" % thr))
    state, thr = _eval_upper(count, levels.get("levels_upper"))
    if state:
        worst = _worse(worst, (state, "%d or more" % thr))
    state, thr = _eval_lower(pct, levels.get("levels_lower_perc"))
    if state:
        worst = _worse(worst, (state, "%.1f%% < %.1f%%" % (pct, thr)))
    state, thr = _eval_upper(pct, levels.get("levels_upper_perc"))
    if state:
        worst = _worse(worst, (state, "%.1f%% >= %.1f%%" % (pct, thr)))

    if not worst[0]:
        return 0, ""
    return worst[0], "%s(%s)" % (MARKERS[worst[0]], worst[1])


def check_esx_multipath(item: str, params: Mapping[str, Any], section: Section) -> CheckResult:
    if not (paths := parse_multipath(section).get(item)):
        return

    total = len(paths)
    counts = dict.fromkeys(PATH_STATES, 0)
    path_lines = []
    default_state = 0
    for path_state, path_name in paths:
        if path_state in counts:
            counts[path_state] += 1
            alert = DEFAULT_PATH_ALERT[path_state]
            default_state = max(default_state, alert)
            path_lines.append(path_name + MARKERS[alert])
        else:
            path_lines.append(path_name)

    levels_map = normalize_levels_map(params.get("levels_map"))
    infos = dict.fromkeys(PATH_STATES, "")

    if levels_map is None:
        # Built-in behaviour. Note: the built-in check also compares standby and
        # active counts, but raises the state to that of a standby path (OK), so
        # in practice a mismatch never alerts. Kept identical on purpose.
        state = default_state
    else:
        state = 0
        for path_state in PATH_STATES:
            if not (levels := levels_map.get(path_state)):
                continue
            st, text = evaluate_state_levels(counts[path_state], total, levels)
            state = max(state, st)
            infos[path_state] = text

    def _pct(count: int) -> str:
        return " (%.1f%%)" % (100.0 * count / total) if count else ""

    summary = ", ".join(
        "%d %s%s%s" % (counts[s], s, _pct(counts[s]), infos[s]) for s in PATH_STATES
    )
    details = "%s\nTotal paths: %d\nIncluded Paths:\n%s" % (summary, total, "\n".join(path_lines))
    yield Result(state=State(state), summary=summary, details=details)


check_plugin_esx_vsphere_hostsystem_multipath = CheckPlugin(
    # Same name as the built-in legacy check: this v2 plug-in takes precedence (Checkmk 2.4)
    name="esx_vsphere_hostsystem_multipath",
    service_name="Multipath %s",
    sections=["esx_vsphere_hostsystem"],
    discovery_function=discover_esx_multipath,
    check_function=check_esx_multipath,
    check_ruleset_name="esx_multipath_levels",
    check_default_parameters={"levels_map": None},
)
