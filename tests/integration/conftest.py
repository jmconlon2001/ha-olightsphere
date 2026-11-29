"""Fixtures: a real HA test instance with the Bluetooth link replaced by simulated Spheres."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.olight_sphere.const import DOMAIN, NETWORK_UNIQUE_ID
from custom_components.olight_sphere.network import MeshNotConnected, OlightMeshNetwork
from custom_components.olight_sphere.olight_mesh.proxy import ProxyType
from custom_components.olight_sphere.olight_mesh.state import NetworkState, NodeInfo

from ..sim_sphere import FakeSphere

SPHERE_UUID = bytes.fromhex("1122334455665014746e6c656c627a62")  # product key tnlelbzb (synthetic MAC)
SPHERE_MAC = "11:22:33:44:55:66"
DEVICE_KEY = bytes.fromhex("9d6dd0e96eb25dc19a40ed9914f8f03f")


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    yield


@pytest.fixture(autouse=True)
def skip_bluetooth_stack(hass):
    """Treat HA's bluetooth components as loaded: every Bluetooth call we make is mocked anyway.

    On Linux CI, really setting up `bluetooth` opens a BlueZ management socket, which the test
    harness blocks (it works on macOS, which has no such socket).
    """
    hass.config.components.update({"bluetooth", "bluetooth_adapters"})


@pytest.fixture(autouse=True)
def bluetooth_mocks(mock_bluetooth_adapters):
    """No real Bluetooth: no advertisement callbacks; 'connecting' wires up FakeSphere nodes."""
    sims = SimRegistry()

    async def fake_open(self: OlightMeshNetwork, prefer=None):
        sims.opens += 1
        if sims.fail_open:
            raise MeshNotConnected("simulated: no proxy in range")
        node = next(iter(self.state.nodes.values()), None)
        if node is None:
            raise RuntimeError("no nodes")
        for n in self.state.nodes.values():
            sim = sims.get(n.unicast)
            if sim is not None and sim.device_key != bytes.fromhex(n.device_key):
                sim = None
            if sim is None:
                sim = sims[n.unicast] = FakeSphere(self.keys, n.unicast, bytes.fromhex(n.device_key))
                sim.app_key = bytes.fromhex(self.state.app_key)
            sim.client = self.client
        target = sims[node.unicast]

        async def radio(proxy_type, data):
            # Proxy configuration is answered by the connected Sphere; mesh traffic reaches every Sphere.
            if proxy_type == ProxyType.CONFIG:
                await target.receive(proxy_type, data)
                return
            for unicast in [n.unicast for n in self.state.nodes.values()]:
                if unicast in sims:
                    await sims[unicast].receive(proxy_type, data)

        self._bearer = SimpleNamespace(send=radio)
        self._ble = SimpleNamespace(disconnect=_async_noop)
        self.connected_address = node.address
        self._last_seen[node.unicast] = __import__("time").monotonic()
        self._notify()

    with (
        patch.object(OlightMeshNetwork, "_register_bluetooth_callback", return_value=lambda: None),
        patch.object(OlightMeshNetwork, "_async_open", fake_open),
    ):
        yield sims


class SimRegistry(dict):
    """FakeSphere per unicast, plus knobs for connection behaviour."""

    fail_open = False  # simulate "no Sphere in range"
    opens = 0  # number of connection attempts


async def _async_noop(*args, **kwargs):
    return None


def network_state_with_sphere() -> NetworkState:
    state = NetworkState.create()
    state.provisioner_address = 0x0002
    unicast = state.allocate(6)
    state.add_node(NodeInfo(unicast, DEVICE_KEY.hex(), SPHERE_UUID.hex(), SPHERE_MAC, 6, "Olight Sphere 5566"))
    return state


@pytest.fixture
async def setup_sphere(hass, bluetooth_mocks):
    """A loaded config entry with one paired Sphere, connected via a simulated proxy."""
    await OlightMeshNetwork.async_create(hass, network_state_with_sphere())
    entry = MockConfigEntry(domain=DOMAIN, unique_id=NETWORK_UNIQUE_ID, title="Olight Sphere mesh", data={})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    return entry, bluetooth_mocks


SECOND_UUID = bytes.fromhex("aabbccddeeff5014") + b"tnlelbzb"


@pytest.fixture
async def setup_two_spheres(hass, bluetooth_mocks):
    state = network_state_with_sphere()
    unicast = state.allocate(6)
    state.add_node(NodeInfo(unicast, DEVICE_KEY.hex(), SECOND_UUID.hex(), "AA:BB:CC:DD:EE:FF", 6, "Olight Sphere EEFF"))
    await OlightMeshNetwork.async_create(hass, state)
    entry = MockConfigEntry(domain=DOMAIN, unique_id=NETWORK_UNIQUE_ID, title="Olight Sphere mesh", data={})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    return entry, bluetooth_mocks
