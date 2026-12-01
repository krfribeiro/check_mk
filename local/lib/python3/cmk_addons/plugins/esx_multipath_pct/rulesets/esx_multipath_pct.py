#!/usr/bin/env python3
"""Ruleset "ESX Multipath Count (count and percentage)" (esx_multipath_levels)

Extended version of the built-in "ESX Multipath Count" ruleset (multipath_count)
with percentage levels. It uses its own name because Checkmk 2.4 up to 2.4.0p15
keeps a built-in legacy ruleset when a rulesets v1 plug-in has the same name
(only 2.4.0p16+ lets the plug-in replace it). Rules of the built-in ruleset no
longer apply once this package is active and have to be recreated here.
"""

from collections.abc import Mapping, Sequence

from cmk.rulesets.v1 import Help, Title
from cmk.rulesets.v1.form_specs import (
    CascadingSingleChoice,
    CascadingSingleChoiceElement,
    DefaultValue,
    Dictionary,
    DictElement,
    FixedValue,
    Integer,
    LevelDirection,
    Percentage,
    SimpleLevels,
)
from cmk.rulesets.v1.rule_specs import CheckParameters, HostAndItemCondition, Topic

PATH_STATES = (
    ("active", Title("Active paths")),
    ("dead", Title("Dead paths")),
    ("disabled", Title("Disabled paths")),
    ("standby", Title("Standby paths")),
    ("unknown", Title("Unknown paths")),
)


def _migrate_legacy_limits(limits: Sequence[int]) -> dict[str, object]:
    """(crit_min, warn_min, warn_max, crit_max) or (warn_max, crit_max) -> new dict.

    Old semantic was "more than X"; for integer counts this is "X + 1 or more".
    """
    if len(limits) == 2:
        crit_min, warn_min = 0, 0
        warn_max, crit_max = limits
    else:
        crit_min, warn_min, warn_max, crit_max = limits
    new: dict[str, object] = {}
    if warn_min > 0 or crit_min > 0:
        new["levels_lower"] = ("fixed", (int(warn_min), int(crit_min)))
    new["levels_upper"] = ("fixed", (int(warn_max) + 1, int(crit_max) + 1))
    return new


def _migrate(value: object) -> Mapping[str, object]:
    if not isinstance(value, dict) or "levels_map" not in value:
        value = {"levels_map": value}
    levels_map = value["levels_map"]

    if isinstance(levels_map, tuple) and len(levels_map) == 2 and isinstance(levels_map[0], str):
        return value  # already new format
    if not levels_map or not isinstance(levels_map, dict):
        return {"levels_map": ("default", None)}

    custom: dict[str, object] = {}
    for path_state, levels in levels_map.items():
        if isinstance(levels, (tuple, list)):
            custom[path_state] = _migrate_legacy_limits(levels)
        elif isinstance(levels, dict):
            custom[path_state] = levels
    return {"levels_map": ("custom", custom)}


def _state_levels(title: Title) -> Dictionary:
    return Dictionary(
        title=title,
        help_text=Help(
            "Percentages are relative to the total number of paths of the LUN. "
            "Count and percentage levels can be combined, the worst state wins."
        ),
        elements={
            "levels_lower": DictElement(
                parameter_form=SimpleLevels(
                    title=Title("Lower levels (number of paths)"),
                    level_direction=LevelDirection.LOWER,
                    form_spec_template=Integer(unit_symbol="paths"),
                    prefill_fixed_levels=DefaultValue((2, 1)),
                ),
            ),
            "levels_upper": DictElement(
                parameter_form=SimpleLevels(
                    title=Title("Upper levels (number of paths)"),
                    level_direction=LevelDirection.UPPER,
                    form_spec_template=Integer(unit_symbol="paths"),
                    prefill_fixed_levels=DefaultValue((1, 2)),
                ),
            ),
            "levels_lower_perc": DictElement(
                parameter_form=SimpleLevels(
                    title=Title("Lower levels (percentage of all paths)"),
                    level_direction=LevelDirection.LOWER,
                    form_spec_template=Percentage(),
                    prefill_fixed_levels=DefaultValue((75.0, 50.0)),
                ),
            ),
            "levels_upper_perc": DictElement(
                parameter_form=SimpleLevels(
                    title=Title("Upper levels (percentage of all paths)"),
                    level_direction=LevelDirection.UPPER,
                    form_spec_template=Percentage(),
                    prefill_fixed_levels=DefaultValue((25.0, 50.0)),
                ),
            ),
        },
    )


def _parameter_form() -> Dictionary:
    return Dictionary(
        migrate=_migrate,
        elements={
            "levels_map": DictElement(
                required=True,
                parameter_form=CascadingSingleChoice(
                    title=Title("Match type"),
                    help_text=Help(
                        "Expected number of paths of a multipath LUN on ESX servers. With custom "
                        "levels only the configured levels are evaluated, either as absolute "
                        "number of paths or as percentage of all paths of the LUN."
                    ),
                    prefill=DefaultValue("default"),
                    elements=[
                        CascadingSingleChoiceElement(
                            name="default",
                            title=Title("OK if standby count is zero or equals active paths"),
                            parameter_form=FixedValue(value=None),
                        ),
                        CascadingSingleChoiceElement(
                            name="custom",
                            title=Title("Custom levels (count and/or percentage)"),
                            parameter_form=Dictionary(
                                elements={
                                    name: DictElement(parameter_form=_state_levels(title))
                                    for name, title in PATH_STATES
                                },
                            ),
                        ),
                    ],
                ),
            ),
        },
    )


rule_spec_esx_multipath_levels = CheckParameters(
    name="esx_multipath_levels",
    title=Title("ESX Multipath Count (count and percentage)"),
    topic=Topic.STORAGE,
    parameter_form=_parameter_form,
    condition=HostAndItemCondition(item_title=Title("Path ID")),
)
