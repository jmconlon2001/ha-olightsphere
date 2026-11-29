"""Reconnection and availability: drops, dead links, back-off wake-up, command retry."""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace
from unittest.mock import patch

from custom_components.olight_sphere import network as network_module
from custom_components.olight_sphere.olight_mesh.client import MeshTimeout
from custom_components.olight_sphere.olight_mesh.proxy import MESH_PROXY_SERVICE

LIGHT = "light.olight_sphere_5566"
UNICAST = 0x0010


async def _settle(network, timeout: float = 3.0) -> None:
    task = network._connect_task
    if task is not None:
        await asyncio.wait_for(asyncio.shield(task), timeout)


async def test_reconnects_after_disconnect_and_stays_available(hass, setup_sphere):
    entry, sims = setup_sphere
    network = entry.runtime_data
    assert sims.opens == 1 and network.connected
    with patch.object(network_module, "RECONNECT_BACKOFF", (0.01,) * 6):
        network._on_disconnected(None)
        assert not network.connected
        assert hass.states.get(LIGHT).state != "unavailable"  # grace period while reconnecting
        await _settle(network)
    assert network.connected and sims.opens == 2
    assert hass.states.get(LIGHT).state != "unavailable"


async def test_unavailable_when_reconnect_keeps_failing(hass, setup_sphere):
    entry, sims = setup_sphere
    network = entry.runtime_data
    sims.fail_open = True
    with patch.object(network_module, "RECONNECT_BACKOFF", (100,) * 6):
        network._on_disconnected(None)
        network._disconnected_at = time.monotonic() - 1000  # grace period long over
        network._notify()
        await hass.async_block_till_done()
        assert hass.states.get(LIGHT).state == "unavailable"
        await network.async_stop()


async def test_advertisement_wakes_reconnect_backoff(hass, setup_sphere):
    entry, sims = setup_sphere
    network = entry.runtime_data
    sims.fail_open = True
    with patch.object(network_module, "RECONNECT_BACKOFF", (100,) * 6):
        network._on_disconnected(None)
        await asyncio.sleep(0.05)
        sims.fail_open = False  # the Sphere is back...
        advert = SimpleNamespace(
            address="AA:AA:AA:AA:AA:AA", rssi=-70, service_data={MESH_PROXY_SERVICE: b"\x00" + network.keys.network_id}
        )
        network._async_on_advertisement(advert, None)  # ...and its advertisement ends the 100 s wait
        await _settle(network)
    assert network.connected


async def test_dead_link_is_detected_and_rebuilt(hass, setup_sphere):
    entry, sims = setup_sphere
    network = entry.runtime_data
    with patch.object(network.client, "request", side_effect=MeshTimeout("silent link")):
        await network._async_keepalive()
        assert network.connected  # one miss is tolerated
        await network._async_keepalive()
    assert sims.opens >= 2  # second miss forced a reconnect
    await _settle(network)
    assert network.connected
    await network._async_keepalive()
    assert network._link_failures == 0


async def test_command_retries_once_after_rebuilding_link(hass, setup_sphere):
    entry, sims = setup_sphere
    network = entry.runtime_data
    calls = []

    async def flaky(sphere):
        calls.append(1)
        if len(calls) == 1:
            raise MeshTimeout("first try lost")
        await sphere.set_power(True)

    await network.async_command(UNICAST, flaky)
    assert len(calls) == 2 and sims.opens == 2 and sims[UNICAST].on


async def test_keepalive_when_disconnected_schedules_connect(hass, setup_sphere):
    entry, sims = setup_sphere
    network = entry.runtime_data
    await network._async_close()
    await network._async_keepalive()
    await _settle(network)
    assert network.connected
