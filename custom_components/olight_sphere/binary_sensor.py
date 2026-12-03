"""Charging sensor: on while the Sphere keeps publishing its battery level to a group.

A charging Sphere publishes DP 103 (battery) to a group address about once a minute; on battery it
does not. Placing it on, or lifting it off, the charger sends nothing, so the sensor turns off
when those reports stop for CHARGING_TIMEOUT.
"""

from __future__ import annotations

from datetime import timedelta

from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.event import async_track_time_interval

from . import OlightConfigEntry
from .const import CHARGING_TIMEOUT
from .entity import OlightSphereEntity

RECHECK_INTERVAL = timedelta(seconds=30)


async def async_setup_entry(
    hass: HomeAssistant, entry: OlightConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    network = entry.runtime_data
    async_add_entities(OlightSphereCharging(network, node) for node in network.state.nodes.values())


class OlightSphereCharging(OlightSphereEntity, BinarySensorEntity):
    _attr_device_class = BinarySensorDeviceClass.BATTERY_CHARGING

    def __init__(self, network, node) -> None:
        super().__init__(network, node, "charging")

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        # No message marks the end of charging: re-evaluate periodically so the sensor turns off.
        self.async_on_remove(async_track_time_interval(self.hass, self._async_recheck, RECHECK_INTERVAL))

    @callback
    def _async_recheck(self, _now) -> None:
        self.async_write_ha_state()

    @property
    def is_on(self) -> bool:
        return self.sphere.is_charging(CHARGING_TIMEOUT.total_seconds())
