"""Connection mode option (always connected / on demand) and the no-contact repair issue."""

from __future__ import annotations

import asyncio
import time
from unittest.mock import patch

from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import issue_registry as ir
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.olight_sphere import network as network_module
from custom_components.olight_sphere.const import DOMAIN, NETWORK_UNIQUE_ID
from custom_components.olight_sphere.network import OlightMeshNetwork

from .conftest import network_state_with_sphere

LIGHT = "light.olight_sphere_5566"


async def test_options_flow_switches_to_on_demand(hass, setup_sphere):
    entry, _ = setup_sphere
    assert entry.runtime_data.keep_connected is True
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.FORM and result["step_id"] == "init"
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"keep_connected": False})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done(wait_background_tasks=True)
    assert entry.options == {"keep_connected": False}
    assert entry.runtime_data.keep_connected is False  # reloaded with the new option


async def test_on_demand_closes_idle_link_and_reconnects_for_commands(hass, bluetooth_mocks):
    sims = bluetooth_mocks
    await OlightMeshNetwork.async_create(hass, network_state_with_sphere())
    entry = MockConfigEntry(
        domain=DOMAIN, unique_id=NETWORK_UNIQUE_ID, title="mesh", data={}, options={"keep_connected": False}
    )
    entry.add_to_hass(hass)
    with patch.object(network_module, "IDLE_DISCONNECT", 0.05):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
        network = entry.runtime_data
        await asyncio.sleep(0.15)
        await hass.async_block_till_done()
        assert not network.connected  # idle link closed
        assert hass.states.get(LIGHT).state != "unavailable"  # disconnected is normal in this mode

        opens = sims.opens
        await hass.services.async_call("light", "turn_on", {"entity_id": LIGHT, "effect": "Snow"}, blocking=True)
        assert sims.opens == opens + 1 and sims[0x0010].dps[102][1] == 31

        await asyncio.sleep(0.15)
        await hass.async_block_till_done()
        assert not network.connected

        network._on_disconnected(None)  # a drop in on-demand mode must not start a reconnect loop
        assert network._connect_task is None or network._connect_task.done()


async def test_repair_issue_raised_and_cleared(hass, setup_sphere):
    entry, _ = setup_sphere
    network = entry.runtime_data
    registry = ir.async_get(hass)
    long_ago = time.monotonic() - 100_000
    network._last_seen = {0x0010: long_ago}
    network._started_at = long_ago
    network._check_repair()  # runs on every keepalive tick
    assert registry.async_get_issue(DOMAIN, "no_contact") is not None
    network._check_repair()  # raised only once

    network._on_mesh_message(0x0010, 0x0002, 0x8204, b"\x01")  # any message from a Sphere clears it
    assert registry.async_get_issue(DOMAIN, "no_contact") is None
