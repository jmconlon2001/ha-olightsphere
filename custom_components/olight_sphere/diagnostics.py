"""Diagnostics: network layout and Sphere state, with all keys redacted."""

from __future__ import annotations

from dataclasses import asdict
from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.core import HomeAssistant

from . import OlightConfigEntry

TO_REDACT = {"net_key", "app_key", "device_key"}


async def async_get_config_entry_diagnostics(hass: HomeAssistant, entry: OlightConfigEntry) -> dict[str, Any]:
    network = entry.runtime_data
    spheres = {}
    for unicast, sphere in network.spheres.items():
        state = asdict(sphere.state)
        state["dps"] = {
            dp: {"type": int(v.type), "value": v.value if not isinstance(v.value, bytes) else v.value.hex()}
            for dp, v in sphere.state.dps.items()
        }
        spheres[f"0x{unicast:04X}"] = {"available": network.is_available(unicast), "state": state}
    return {
        "network": async_redact_data(network.state.to_dict(), TO_REDACT),
        "network_id": network.keys.network_id.hex(),
        "connected": network.connected,
        "connected_via": network.connected_address,
        "spheres": spheres,
    }
