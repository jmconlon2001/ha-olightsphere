"""Countdown timer (DP 7, seconds; exposed in minutes). The lamp turns off when it reaches zero."""

from __future__ import annotations

import math

from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.const import UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import OlightConfigEntry
from .entity import OlightSphereEntity


async def async_setup_entry(
    hass: HomeAssistant, entry: OlightConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    network = entry.runtime_data
    async_add_entities(OlightSphereCountdown(network, node) for node in network.state.nodes.values())


class OlightSphereCountdown(OlightSphereEntity, NumberEntity):
    _attr_translation_key = "countdown"
    _attr_native_min_value = 0
    _attr_native_max_value = 1440
    _attr_native_step = 1
    _attr_native_unit_of_measurement = UnitOfTime.MINUTES
    _attr_mode = NumberMode.BOX

    def __init__(self, network, node) -> None:
        super().__init__(network, node, "countdown")

    @property
    def native_value(self) -> float | None:
        seconds = self.sphere.state.countdown
        # Round up: with 29 s left the timer is still running, so show 1 min, not 0.
        return None if seconds is None else math.ceil(seconds / 60)

    async def async_set_native_value(self, value: float) -> None:
        async def apply(sphere) -> None:
            await sphere.set_countdown(int(value * 60))

        await self._command(apply)
