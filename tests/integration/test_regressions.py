"""Regression tests for review findings in the Home Assistant layer."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from homeassistant import config_entries
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import device_registry as dr

from custom_components.olight_sphere import async_remove_config_entry_device
from custom_components.olight_sphere.const import DOMAIN
from custom_components.olight_sphere.light import parse_dp_value
from custom_components.olight_sphere.network import OlightMeshNetwork
from custom_components.olight_sphere.olight_mesh.state import NetworkState, NodeInfo

from .conftest import DEVICE_KEY, SPHERE_UUID


async def test_concurrent_pairings_are_serialised(hass, setup_sphere):
    entry, _ = setup_sphere
    network = entry.runtime_data
    active, overlap = 0, []

    async def fake(self, ble_device, address, device_uuid, name):
        nonlocal active
        active += 1
        overlap.append(active)
        await asyncio.sleep(0.05)
        active -= 1

    with (
        patch.object(OlightMeshNetwork, "_async_provision", fake),
        patch("custom_components.olight_sphere.network.bluetooth.async_ble_device_from_address", return_value=object()),
    ):
        await asyncio.gather(
            network.async_provision("AA:00:00:00:00:01", b"\x00" * 16, "a"),
            network.async_provision("AA:00:00:00:00:02", b"\x00" * 16, "b"),
        )
    assert max(overlap) == 1  # never two at once: each one takes next_unicast


async def test_late_disconnect_from_old_client_is_ignored(hass, setup_sphere):
    entry, _ = setup_sphere
    network = entry.runtime_data
    assert network.connected
    network._on_disconnected(SimpleNamespace())  # a different (stale) client object
    assert network.connected


@pytest.mark.parametrize(
    ("dp_type", "value"), [("enum", "300"), ("value", "-1"), ("value", "0x100000000"), ("raw", "zz"), ("bool", "maybe")]
)
def test_write_dp_rejects_out_of_range(dp_type, value):
    with pytest.raises(ServiceValidationError):
        parse_dp_value(dp_type, value)


def test_write_dp_accepts_valid():
    assert parse_dp_value("enum", "0x1f") == 31 and parse_dp_value("bool", "on") is True
    assert parse_dp_value("raw", "01 02") == b"\x01\x02"


async def test_import_rejects_bad_node_keys(hass):
    cli = NetworkState.create()
    cli.add_node(NodeInfo(0x10, "nothex", SPHERE_UUID.hex(), "x", 6))
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"next_step_id": "import_cli"})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"keys_json": json.dumps(cli.to_dict())})
    assert result["errors"] == {"base": "invalid_keys"}


def _device(registry, entry, identifier: str):
    """Works on every HA version (async_get_device is deprecated in 2026.10)."""
    return next(
        d for d in dr.async_entries_for_config_entry(registry, entry.entry_id) if (DOMAIN, identifier) in d.identifiers
    )


async def test_hub_device_cannot_be_removed(hass, setup_two_spheres):
    entry, _ = setup_two_spheres
    network = entry.runtime_data
    registry = dr.async_get(hass)
    hub = _device(registry, entry, network.keys.network_id.hex())
    assert hub is not None
    assert await async_remove_config_entry_device(hass, entry, hub) is False


async def test_removing_sphere_device_resets_and_forgets_it(hass, setup_sphere):
    entry, sims = setup_sphere
    network = entry.runtime_data
    registry = dr.async_get(hass)
    device = _device(registry, entry, SPHERE_UUID.hex())
    assert await async_remove_config_entry_device(hass, entry, device) is True
    assert not network.state.nodes and DEVICE_KEY not in network.client.device_keys.values()
