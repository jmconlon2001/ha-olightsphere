"""Identify button (Health Attention: the lamp blinks)."""

from __future__ import annotations

from homeassistant.components.button import ButtonDeviceClass, ButtonEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import OlightConfigEntry
from .entity import OlightSphereEntity


async def async_setup_entry(
    hass: HomeAssistant, entry: OlightConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    network = entry.runtime_data
    async_add_entities(OlightSphereIdentify(network, node) for node in network.state.nodes.values())


class OlightSphereIdentify(OlightSphereEntity, ButtonEntity):
    _attr_device_class = ButtonDeviceClass.IDENTIFY
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, network, node) -> None:
        super().__init__(network, node, "identify")

    async def async_press(self) -> None:
        async def apply(sphere) -> None:
            await sphere.identify()

        await self._command(apply)
