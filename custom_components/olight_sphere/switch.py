"""Sleep mode switch (DP 104)."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import OlightConfigEntry
from .entity import OlightSphereEntity


async def async_setup_entry(
    hass: HomeAssistant, entry: OlightConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    network = entry.runtime_data
    async_add_entities(OlightSphereSleep(network, node) for node in network.state.nodes.values())


class OlightSphereSleep(OlightSphereEntity, SwitchEntity):
    _attr_translation_key = "sleep_mode"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, network, node) -> None:
        super().__init__(network, node, "sleep_mode")

    @property
    def is_on(self) -> bool | None:
        return self.sphere.state.sleep

    async def async_turn_on(self, **kwargs: Any) -> None:
        async def apply(sphere) -> None:
            await sphere.set_sleep(True)

        await self._command(apply)

    async def async_turn_off(self, **kwargs: Any) -> None:
        async def apply(sphere) -> None:
            await sphere.set_sleep(False)

        await self._command(apply)
