#!/usr/bin/env python3
# Copyright (C) 2026 Ricardo Ribeiro - License: GNU General Public License v2
"""Ruleset "Cisco power consumption (watts)" (cisco_power_watts)"""

from cmk.rulesets.v1 import Help, Label, Title
from cmk.rulesets.v1.form_specs import (
    BooleanChoice,
    DefaultValue,
    DictElement,
    Dictionary,
    Float,
    LevelDirection,
    SimpleLevels,
)
from cmk.rulesets.v1.rule_specs import CheckParameters, HostAndItemCondition, Topic


def _parameter_form() -> Dictionary:
    return Dictionary(
        help_text=Help(
            "Levels for the power sensors (watts) of Cisco devices "
            "(CISCO-ENTITY-SENSOR-MIB). Levels configured here replace the "
            "thresholds reported by the device for the same direction."
        ),
        elements={
            "levels_upper": DictElement(
                parameter_form=SimpleLevels(
                    title=Title("Upper levels"),
                    level_direction=LevelDirection.UPPER,
                    form_spec_template=Float(unit_symbol="W"),
                    prefill_fixed_levels=DefaultValue((500.0, 600.0)),
                ),
            ),
            "levels_lower": DictElement(
                parameter_form=SimpleLevels(
                    title=Title("Lower levels"),
                    level_direction=LevelDirection.LOWER,
                    form_spec_template=Float(unit_symbol="W"),
                    prefill_fixed_levels=DefaultValue((10.0, 5.0)),
                ),
            ),
            "device_levels": DictElement(
                parameter_form=BooleanChoice(
                    title=Title("Device thresholds"),
                    label=Label("Use the thresholds of the device when no levels are set here"),
                    prefill=DefaultValue(True),
                ),
            ),
        },
    )


rule_spec_cisco_power_watts = CheckParameters(
    name="cisco_power_watts",
    title=Title("Cisco power consumption (watts)"),
    topic=Topic.ENVIRONMENTAL,
    parameter_form=_parameter_form,
    condition=HostAndItemCondition(item_title=Title("Sensor name")),
)
