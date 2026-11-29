"""Olight Sphere integration: local control over Bluetooth Mesh via HA Bluetooth / ESPHome proxies."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryError
from homeassistant.helpers import device_registry as dr

from .const import DOMAIN
from .network import OlightMeshNetwork

PLATFORMS = [Platform.LIGHT, Platform.SENSOR, Platform.SWITCH, Platform.NUMBER, Platform.BUTTON]

type OlightConfigEntry = ConfigEntry[OlightMeshNetwork]


async def async_setup_entry(hass: HomeAssistant, entry: OlightConfigEntry) -> bool:
    network = await OlightMeshNetwork.async_load(hass)
    if network is None:
        raise ConfigEntryError(
            "The Olight Sphere mesh keys are missing from storage; remove and re-add the integration"
        )
    entry.runtime_data = network
    await network.async_start()
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: OlightConfigEntry) -> bool:
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        await entry.runtime_data.async_stop()
    return unloaded


async def async_remove_entry(hass: HomeAssistant, entry: OlightConfigEntry) -> None:
    """Deleting the integration deletes the mesh keys: the Spheres must be factory-reset to re-pair."""
    await OlightMeshNetwork.async_remove_storage(hass)


async def async_remove_config_entry_device(
    hass: HomeAssistant, entry: OlightConfigEntry, device: dr.DeviceEntry
) -> bool:
    """Removing a Sphere device factory-resets it (if reachable) and forgets its keys."""
    network = entry.runtime_data
    uuids = {identifier for domain, identifier in device.identifiers if domain == DOMAIN}
    for node in list(network.state.nodes.values()):
        if node.uuid in uuids:
            await network.async_remove_node(node.unicast)
    return True
