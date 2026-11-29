"""Config flow: discover unprovisioned Spheres, pair them into the HA-owned mesh, or import CLI keys."""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

import voluptuous as vol
from homeassistant.components import bluetooth
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigEntryState,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.const import CONF_ADDRESS
from homeassistant.core import callback
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.selector import TextSelector, TextSelectorConfig

from .const import CONF_KEEP_CONNECTED, DOMAIN, HA_PROVISIONER_ADDRESS, IMPORT_SEQ_MARGIN, NETWORK_UNIQUE_ID
from .network import OlightMeshNetwork, mac_from_device_uuid
from .olight_mesh.proxy import MESH_PROVISIONING_SERVICE
from .olight_mesh.state import NetworkState, NodeInfo
from .olight_mesh.tuya_vendor import is_olight_sphere

_LOGGER = logging.getLogger(__name__)

REDISCOVER_DELAY = 2  # seconds; lets the failed flow finish before a new discovery flow starts

CONF_KEYS_JSON = "keys_json"
ENTRY_TITLE = "Olight Sphere mesh"


def sphere_device_uuid(service_info: Any) -> bytes | None:
    """Device UUID of an unprovisioned Olight Sphere, or None."""
    data = service_info.service_data.get(MESH_PROVISIONING_SERVICE)
    if not data or len(data) < 16:
        return None
    device_uuid = bytes(data[:16])
    return device_uuid if is_olight_sphere(device_uuid) else None


def default_name(address: str) -> str:
    return f"Olight Sphere {address.replace(':', '')[-4:]}"


def imported_state(cli: NetworkState) -> NetworkState:
    """Adopt a network provisioned with tools/olight_cli.py, using a separate source address."""
    state = NetworkState.from_dict(cli.to_dict())
    if cli.provisioner_address != HA_PROVISIONER_ADDRESS:
        state.provisioner_address = HA_PROVISIONER_ADDRESS
    else:  # same address as the CLI: jump far ahead so sequence numbers are never reused
        state.seq_reserved = cli.seq_reserved + IMPORT_SEQ_MARGIN
    for node in state.nodes.values():
        mac = mac_from_device_uuid(bytes.fromhex(node.uuid))
        if ":" not in node.address:  # macOS CoreBluetooth ids are not usable by HA
            node.address = mac
        node.name = node.name or default_name(mac)
    return state


class AddressConflictError(ValueError):
    """A CLI-paired Sphere uses mesh addresses that Home Assistant already gave to another Sphere."""


def nodes_to_adopt(ha: NetworkState, cli: NetworkState) -> list[NodeInfo]:
    """Spheres in a bench CLI keys.json that this network does not have yet, ready to add.

    Raises ValueError if keys.json belongs to another network, AddressConflictError on overlapping addresses.
    """
    if cli.net_key.lower() != ha.net_key.lower() or cli.app_key.lower() != ha.app_key.lower():
        raise ValueError("different network")
    known = {node.uuid for node in ha.nodes.values()}
    taken = [(n.unicast, n.unicast + n.elements) for n in ha.nodes.values()]
    taken.append((ha.provisioner_address, ha.provisioner_address + 1))
    adopted = []
    for node in imported_state(cli).nodes.values():
        if node.uuid in known:
            continue
        start, end = node.unicast, node.unicast + node.elements
        if any(start < t_end and t_start < end for t_start, t_end in taken):
            raise AddressConflictError(f"0x{node.unicast:04X}")
        taken.append((start, end))
        adopted.append(node)
    return adopted


class OlightSphereConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return OlightSphereOptionsFlow()

    def __init__(self) -> None:
        self._address: str | None = None
        self._device_uuid: bytes | None = None
        self._candidates: dict[str, bytes] = {}
        self._task: asyncio.Task | None = None
        self._error = ""

    # ------------------------------------------------------------------ helpers

    async def _known_device_uuids(self) -> set[str]:
        """Device UUIDs already paired into our network (loaded entry, or stored keys)."""
        entry = self._network_entry()
        if entry is not None and entry.state is ConfigEntryState.LOADED:
            state = entry.runtime_data.state
        elif (state := await OlightMeshNetwork.async_load_state(self.hass)) is None:
            return set()
        return {node.uuid for node in state.nodes.values()}

    def _network_entry(self) -> ConfigEntry | None:
        return next(
            (e for e in self._async_current_entries(include_ignore=False) if e.unique_id == NETWORK_UNIQUE_ID),
            None,
        )

    # ------------------------------------------------------------------ discovery

    async def async_step_bluetooth(self, discovery_info: Any) -> ConfigFlowResult:
        device_uuid = sphere_device_uuid(discovery_info)
        if device_uuid is None:
            return self.async_abort(reason="not_supported")
        await self.async_set_unique_id(device_uuid.hex())
        self._abort_if_unique_id_configured()
        # HA keeps discoveries around: a Sphere seen in pairing mode earlier may since have been paired.
        if device_uuid.hex() in await self._known_device_uuids():
            return self.async_abort(reason="already_configured")
        self._address, self._device_uuid = discovery_info.address, device_uuid
        self.context["title_placeholders"] = {"name": default_name(discovery_info.address)}
        return await self.async_step_bluetooth_confirm()

    async def async_step_bluetooth_confirm(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        assert self._address is not None
        if user_input is None:
            self._set_confirm_only()
            return self.async_show_form(
                step_id="bluetooth_confirm", description_placeholders={"name": default_name(self._address)}
            )
        if self._device_uuid is not None and self._device_uuid.hex() in await self._known_device_uuids():
            return self.async_abort(reason="already_configured")
        return await self.async_step_provision()

    # ------------------------------------------------------------------ manual

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        options = ["pick_device", "import_cli_nodes"] if self._network_entry() else ["pick_device", "import_cli"]
        return self.async_show_menu(step_id="user", menu_options=options)

    async def async_step_pick_device(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            self._address = user_input[CONF_ADDRESS]
            self._device_uuid = self._candidates[self._address]
            await self.async_set_unique_id(self._device_uuid.hex(), raise_on_progress=False)
            self._abort_if_unique_id_configured()
            return await self.async_step_provision()
        current = self._async_current_ids(include_ignore=False) | await self._known_device_uuids()
        for info in bluetooth.async_discovered_service_info(self.hass, connectable=True):
            device_uuid = sphere_device_uuid(info)
            if device_uuid is not None and device_uuid.hex() not in current:
                self._candidates[info.address] = device_uuid
        if not self._candidates:
            return self.async_abort(reason="no_devices_found")
        names = {address: f"{default_name(address)} ({address})" for address in self._candidates}
        return self.async_show_form(
            step_id="pick_device", data_schema=vol.Schema({vol.Required(CONF_ADDRESS): vol.In(names)})
        )

    # ------------------------------------------------------------------ provisioning

    async def async_step_provision(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if self._task is None:
            self._task = self.hass.async_create_task(self._async_provision())
        if not self._task.done():
            return self.async_show_progress(step_id="provision", progress_action="provision", progress_task=self._task)
        try:
            self._task.result()
        except Exception as err:  # noqa: BLE001 - shown to the user
            _LOGGER.warning("Pairing Olight Sphere %s failed: %s", self._address, err)
            self._error = str(err) or type(err).__name__
            return self.async_show_progress_done(next_step_id="provision_failed")
        return self.async_show_progress_done(next_step_id="finish")

    async def _async_provision(self) -> None:
        assert self._address is not None and self._device_uuid is not None
        name = default_name(self._address)
        entry = self._network_entry()
        if entry is not None and entry.state is ConfigEntryState.LOADED:
            await entry.runtime_data.async_provision(self._address, self._device_uuid, name)
            return
        network = await OlightMeshNetwork.async_load(self.hass) or await OlightMeshNetwork.async_create(self.hass)
        try:
            await network.async_provision(self._address, self._device_uuid, name)
        finally:
            await network.async_stop()

    async def async_step_finish(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if (entry := self._network_entry()) is not None:
            self.hass.config_entries.async_schedule_reload(entry.entry_id)
            return self.async_abort(reason="device_added")
        await self.async_set_unique_id(NETWORK_UNIQUE_ID, raise_on_progress=False)
        return self.async_create_entry(title=ENTRY_TITLE, data={})

    async def async_step_provision_failed(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        # HA's Bluetooth matcher fires once per device while its advertisement is unchanged, so after a
        # failed pairing the discovery card would not come back. Ask for it again once this flow is gone.
        if self._address is not None:
            address = self._address

            @callback
            def _rediscover(_now: Any) -> None:
                bluetooth.async_rediscover_address(self.hass, address)

            async_call_later(self.hass, REDISCOVER_DELAY, _rediscover)
        return self.async_abort(reason="provision_failed", description_placeholders={"error": self._error})

    # ------------------------------------------------------------------ import from bench CLI

    async def async_step_import_cli(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                cli = NetworkState.from_dict(json.loads(user_input[CONF_KEYS_JSON]))
                bytes.fromhex(cli.net_key)
                bytes.fromhex(cli.app_key)
                for node in cli.nodes.values():
                    bytes.fromhex(node.device_key)
                state = imported_state(cli)  # also parses each node's Device UUID
            except (ValueError, TypeError, KeyError, AttributeError):
                errors["base"] = "invalid_keys"
            else:
                await self.async_set_unique_id(NETWORK_UNIQUE_ID)
                self._abort_if_unique_id_configured()
                await OlightMeshNetwork.async_create(self.hass, state)
                return self.async_create_entry(title=ENTRY_TITLE, data={})
        return self.async_show_form(
            step_id="import_cli",
            data_schema=vol.Schema({vol.Required(CONF_KEYS_JSON): TextSelector(TextSelectorConfig(multiline=True))}),
            errors=errors,
        )

    async def async_step_import_cli_nodes(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Add Spheres that tools/olight_cli.py paired into this network (useful when no proxy reaches them)."""
        entry = self._network_entry()
        if entry is None:
            return await self.async_step_import_cli()
        if entry.state is not ConfigEntryState.LOADED:
            return self.async_abort(reason="not_loaded")
        errors: dict[str, str] = {}
        placeholders = {"address": ""}
        if user_input is not None:
            network: OlightMeshNetwork = entry.runtime_data
            try:
                cli = NetworkState.from_dict(json.loads(user_input[CONF_KEYS_JSON]))
                for node in cli.nodes.values():
                    bytes.fromhex(node.device_key)
                nodes = nodes_to_adopt(network.state, cli)
            except AddressConflictError as err:
                errors["base"] = "address_conflict"
                placeholders["address"] = str(err)
            except (ValueError, TypeError, KeyError, AttributeError):
                errors["base"] = "invalid_keys_or_network"
            else:
                if not nodes:
                    return self.async_abort(reason="no_new_nodes")
                await network.async_adopt_nodes(nodes)
                self.hass.config_entries.async_schedule_reload(entry.entry_id)
                return self.async_abort(reason="nodes_added", description_placeholders={"count": str(len(nodes))})
        return self.async_show_form(
            step_id="import_cli_nodes",
            data_schema=vol.Schema({vol.Required(CONF_KEYS_JSON): TextSelector(TextSelectorConfig(multiline=True))}),
            errors=errors,
            description_placeholders=placeholders,
        )


class OlightSphereOptionsFlow(OptionsFlow):
    """Connection mode: always connected (instant updates) or connect on demand (saves battery)."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            return self.async_create_entry(data=user_input)
        current = self.config_entry.options.get(CONF_KEEP_CONNECTED, True)
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema({vol.Required(CONF_KEEP_CONNECTED, default=current): bool}),
        )
