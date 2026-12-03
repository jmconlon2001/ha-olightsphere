"""Olight Sphere integration: local control over Bluetooth Mesh via HA Bluetooth / ESPHome proxies."""

from __future__ import annotations

import hashlib
import logging
from pathlib import Path

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryError
from homeassistant.helpers import device_registry as dr

from .const import CONF_KEEP_CONNECTED, DOMAIN
from .network import OlightMeshNetwork

_LOGGER = logging.getLogger(__name__)

PLATFORMS = [
    Platform.LIGHT,
    Platform.SENSOR,
    Platform.BINARY_SENSOR,
    Platform.SWITCH,
    Platform.NUMBER,
    Platform.BUTTON,
]
CARD_FILE = Path(__file__).parent / "frontend" / "olight-sphere-effects-card.js"
CARD_URL = f"/{DOMAIN}/olight-sphere-effects-card.js"
DATA_CARD_REGISTERED = f"{DOMAIN}_card_registered"

type OlightConfigEntry = ConfigEntry[OlightMeshNetwork]


async def async_register_card(hass: HomeAssistant) -> None:
    """Serve the effects card and load it on every dashboard (no manual resource needed)."""
    if hass.data.get(DATA_CARD_REGISTERED) or hass.http is None or "frontend" not in hass.config.components:
        return
    from homeassistant.components.frontend import add_extra_js_url
    from homeassistant.components.http import StaticPathConfig

    content = await hass.async_add_executor_job(CARD_FILE.read_bytes)
    version = hashlib.sha256(content).hexdigest()[:8]  # cache-busting: browsers fetch new versions at once
    await hass.http.async_register_static_paths([StaticPathConfig(CARD_URL, str(CARD_FILE), True)])
    add_extra_js_url(hass, f"{CARD_URL}?v={version}")
    hass.data[DATA_CARD_REGISTERED] = True
    _LOGGER.debug("Registered Olight Sphere effects card at %s?v=%s", CARD_URL, version)


async def async_setup_entry(hass: HomeAssistant, entry: OlightConfigEntry) -> bool:
    network = await OlightMeshNetwork.async_load(hass)
    if network is None:
        raise ConfigEntryError(
            "The Olight Sphere mesh keys are missing from storage; remove and re-add the integration"
        )
    entry.runtime_data = network
    network.keep_connected = entry.options.get(CONF_KEEP_CONNECTED, True)
    await async_register_card(hass)
    await network.async_start()
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_async_options_updated))
    return True


async def _async_options_updated(hass: HomeAssistant, entry: OlightConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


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
    if network.keys.network_id.hex() in uuids:
        return False  # the mesh hub device (All Spheres light) goes away with the integration only
    for node in list(network.state.nodes.values()):
        if node.uuid in uuids:
            await network.async_remove_node(node.unicast)
    return True
