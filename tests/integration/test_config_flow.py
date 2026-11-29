"""Config flow: discovery → pairing progress → entry; manual picker; import from bench CLI keys.json."""

from __future__ import annotations

import asyncio
import json
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch

from homeassistant import config_entries
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from custom_components.olight_sphere.config_flow import REDISCOVER_DELAY
from custom_components.olight_sphere.const import DOMAIN, NETWORK_UNIQUE_ID
from custom_components.olight_sphere.network import OlightMeshNetwork
from custom_components.olight_sphere.olight_mesh.proxy import MESH_PROVISIONING_SERVICE
from custom_components.olight_sphere.olight_mesh.state import NetworkState, NodeInfo

from .conftest import DEVICE_KEY, SPHERE_MAC, SPHERE_UUID


def service_info(uuid: bytes = SPHERE_UUID, address: str = SPHERE_MAC):
    return SimpleNamespace(
        address=address, name=None, rssi=-60, service_data={MESH_PROVISIONING_SERVICE: uuid + b"\x00\x00"}
    )


async def fake_provision(self: OlightMeshNetwork, address: str, device_uuid: bytes, name: str) -> NodeInfo:
    await asyncio.sleep(0.05)  # long enough that the flow really shows its progress step
    unicast = self.state.allocate(6)
    node = NodeInfo(unicast, DEVICE_KEY.hex(), device_uuid.hex(), address, 6, name)
    self.state.add_node(node)
    await self.async_save()
    self._add_sphere(node)
    return node


async def _finish_progress(hass, result):
    """Real pairing shows a progress step; the instant mock may finish before it is rendered."""
    if result["type"] is not FlowResultType.SHOW_PROGRESS:
        return result
    await hass.async_block_till_done()
    return await hass.config_entries.flow.async_configure(result["flow_id"])


async def test_bluetooth_discovery_pairs_and_creates_network(hass):
    with patch.object(OlightMeshNetwork, "async_provision", fake_provision):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_BLUETOOTH}, data=service_info()
        )
        assert result["type"] is FlowResultType.FORM and result["step_id"] == "bluetooth_confirm"
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
        result = await _finish_progress(hass, result)
        assert result["type"] is FlowResultType.CREATE_ENTRY
        await hass.async_block_till_done(wait_background_tasks=True)
    entry = result["result"]
    assert entry.unique_id == NETWORK_UNIQUE_ID
    assert hass.states.get("light.olight_sphere_5566") is not None


async def test_discovery_rejects_other_tuya_devices(hass):
    other = bytes.fromhex("1122334455665014") + b"abcdefgh"
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_BLUETOOTH}, data=service_info(other)
    )
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "not_supported"


async def test_second_sphere_is_added_to_existing_network(hass, setup_sphere):
    entry, _ = setup_sphere
    second = bytes.fromhex("aabbccddeeff5014") + b"tnlelbzb"
    with patch.object(OlightMeshNetwork, "async_provision", fake_provision):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_BLUETOOTH}, data=service_info(second, "AA:BB:CC:DD:EE:FF")
        )
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
        result = await _finish_progress(hass, result)
        assert result["type"] is FlowResultType.ABORT and result["reason"] == "device_added"
        await hass.async_block_till_done(wait_background_tasks=True)
    assert len(hass.config_entries.async_entries(DOMAIN)) == 1
    assert len(hass.config_entries.async_get_entry(entry.entry_id).runtime_data.state.nodes) == 2


async def test_provision_failure_aborts_with_reason(hass):
    async def boom(self, address, device_uuid, name):
        raise TimeoutError("no answer")

    with (
        patch.object(OlightMeshNetwork, "async_provision", boom),
        patch("custom_components.olight_sphere.config_flow.bluetooth.async_rediscover_address") as rediscover,
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_BLUETOOTH}, data=service_info()
        )
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
        result = await _finish_progress(hass, result)
        assert result["type"] is FlowResultType.ABORT and result["reason"] == "provision_failed"
        assert not hass.config_entries.async_entries(DOMAIN)
        # The discovery card comes back so the user can retry without restarting HA.
        rediscover.assert_not_called()
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=REDISCOVER_DELAY + 1))
        await hass.async_block_till_done()
        rediscover.assert_called_once_with(hass, SPHERE_MAC)


async def test_manual_pick_device(hass):
    with (
        patch(
            "custom_components.olight_sphere.config_flow.bluetooth.async_discovered_service_info",
            return_value=[service_info()],
        ),
        patch.object(OlightMeshNetwork, "async_provision", fake_provision),
    ):
        result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
        assert result["type"] is FlowResultType.MENU
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {"next_step_id": "pick_device"})
        assert result["step_id"] == "pick_device"
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {"address": SPHERE_MAC})
        result = await _finish_progress(hass, result)
        assert result["type"] is FlowResultType.CREATE_ENTRY
        await hass.async_block_till_done(wait_background_tasks=True)


async def test_import_cli_keys(hass, hass_storage):
    cli = NetworkState.create()
    unicast = cli.allocate(6)
    cli.add_node(NodeInfo(unicast, DEVICE_KEY.hex(), SPHERE_UUID.hex(), "00000000-1111-2222-3333-444455556666", 6))
    cli.seq_reserved = 1799
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"next_step_id": "import_cli"})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"keys_json": "not json"})
    assert result["errors"] == {"base": "invalid_keys"}
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"keys_json": json.dumps(cli.to_dict())})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done(wait_background_tasks=True)
    stored = hass_storage["olight_sphere.network"]["data"]
    assert stored["provisioner_address"] == 0x0002 and stored["net_key"] == cli.net_key
    assert stored["nodes"]["0x0010"]["address"] == SPHERE_MAC


async def test_discovery_of_already_paired_sphere_is_dismissed(hass, setup_sphere):
    """HA keeps old discoveries; one for a Sphere that is now in our network must not re-pair it."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_BLUETOOTH}, data=service_info()
    )
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "already_configured"


async def test_discovery_dismissed_when_paired_via_stored_keys_only(hass):
    """Same check before the entry is loaded, using the stored network keys."""
    from .conftest import network_state_with_sphere

    await OlightMeshNetwork.async_create(hass, network_state_with_sphere())
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_BLUETOOTH}, data=service_info()
    )
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "already_configured"


def _cli_copy(ha: NetworkState) -> NetworkState:
    """keys.json as the bench CLI would have it: same keys, its own source address, macOS BLE ids."""
    cli = NetworkState.from_dict(ha.to_dict())
    cli.provisioner_address = 0x0001
    for node in cli.nodes.values():
        node.address = "00000000-1111-2222-3333-444455556666"
    return cli


async def _import_nodes(hass, keys_json: str):
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    assert "import_cli_nodes" in result["menu_options"]
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"next_step_id": "import_cli_nodes"})
    return await hass.config_entries.flow.async_configure(result["flow_id"], {"keys_json": keys_json})


async def test_add_spheres_paired_by_cli(hass, setup_sphere):
    from .conftest import SECOND_UUID

    entry, _ = setup_sphere
    network = entry.runtime_data
    cli = _cli_copy(network.state)
    cli.add_node(NodeInfo(0x0100, DEVICE_KEY.hex(), SECOND_UUID.hex(), "AAAAAAAA-0000-0000-0000-000000000000", 6))

    result = await _import_nodes(hass, json.dumps(cli.to_dict()))
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "nodes_added"
    await hass.async_block_till_done(wait_background_tasks=True)

    network = hass.config_entries.async_get_entry(entry.entry_id).runtime_data
    added = network.state.node(0x0100)
    assert added is not None and added.address == "AA:BB:CC:DD:EE:FF" and added.name == "Olight Sphere EEFF"
    assert network.state.next_unicast == 0x0106  # HA never hands out the CLI's addresses
    assert network.state.provisioner_address == 0x0002
    assert hass.states.get("light.olight_sphere_eeff") is not None

    # Importing the same keys.json again adds nothing.
    result = await _import_nodes(hass, json.dumps(cli.to_dict()))
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "no_new_nodes"


async def test_add_cli_spheres_rejects_other_network_and_address_conflicts(hass, setup_sphere):
    from .conftest import SECOND_UUID

    entry, _ = setup_sphere
    other = NetworkState.create()
    result = await _import_nodes(hass, json.dumps(other.to_dict()))
    assert result["errors"] == {"base": "invalid_keys_or_network"}

    cli = _cli_copy(entry.runtime_data.state)
    cli.add_node(NodeInfo(0x0012, DEVICE_KEY.hex(), SECOND_UUID.hex(), "AA:BB:CC:DD:EE:FF", 6))  # overlaps 0x0010+6
    result = await _import_nodes(hass, json.dumps(cli.to_dict()))
    assert result["errors"] == {"base": "address_conflict"}
    assert entry.runtime_data.state.node(0x0012) is None
