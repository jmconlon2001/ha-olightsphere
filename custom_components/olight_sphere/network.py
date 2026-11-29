"""Mesh network manager: stored keys, the GATT proxy connection and the Sphere objects.

One persistent GATT connection to any Sphere advertising our Network ID reaches every Sphere,
because the lamps relay mesh traffic. Connections go through Home Assistant's Bluetooth stack,
so they work via local adapters and ESPHome Bluetooth proxies alike.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any

from bleak.exc import BleakError
from bleak_retry_connector import BleakClientWithServiceCache, establish_connection
from homeassistant.components import bluetooth
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.storage import Store

from .const import (
    AVAILABILITY_TIMEOUT,
    DOMAIN,
    HA_PROVISIONER_ADDRESS,
    IDLE_DISCONNECT,
    ISSUE_NO_CONTACT,
    KEEPALIVE_INTERVAL,
    LINK_FAILURES_BEFORE_RESET,
    POLL_INTERVAL,
    RECONNECT_BACKOFF,
    RECONNECT_GRACE,
    STORAGE_KEY,
    STORAGE_VERSION,
)
from .olight_mesh.bearer import GattBearer
from .olight_mesh.client import MeshClient, MeshTimeout
from .olight_mesh.models import Op, access_message
from .olight_mesh.network import NetworkKeys
from .olight_mesh.provisioning import Provisioner
from .olight_mesh.proxy import MESH_PROXY_SERVICE, FilterType, ProxyType, set_filter_type
from .olight_mesh.sphere import Sphere, SphereGroup, configure_new_sphere
from .olight_mesh.state import NetworkState, NodeInfo

_LOGGER = logging.getLogger(__name__)

PROXY_ADV_NETWORK_ID = 0x00
PROXY_ADV_NODE_IDENTITY = 0x01
CONNECT_ERRORS = (BleakError, TimeoutError, OSError, MeshTimeout, RuntimeError)


class MeshNotConnected(HomeAssistantError):
    """No GATT proxy connection to the mesh."""


def mac_from_device_uuid(device_uuid: bytes) -> str:
    """Tuya Device UUIDs start with the node's MAC address."""
    return ":".join(f"{b:02X}" for b in device_uuid[:6])


class OlightMeshNetwork:
    def __init__(self, hass: HomeAssistant, store: Store, state: NetworkState) -> None:
        self.hass = hass
        self.store = store
        self.state = state
        state.on_reserve = self._schedule_save
        self.keys = NetworkKeys.from_net_key(bytes.fromhex(state.net_key))
        self.client = MeshClient(
            net_keys=self.keys,
            app_key=bytes.fromhex(state.app_key),
            iv_index=state.iv_index,
            address=state.provisioner_address,
            seq_source=state.next_seq,
            send=self._send,
        )
        self.client.add_listener(self._on_mesh_message)
        self.spheres: dict[int, Sphere] = {}
        self.group = SphereGroup(self.client, lambda: list(self.spheres.values()))
        self.connected_address: str | None = None
        self._last_seen: dict[int, float] = {}
        self._ble: Any = None
        self._bearer: Any = None
        self._connect_lock = asyncio.Lock()
        self._provision_lock = asyncio.Lock()  # one provisioning at a time: each takes next_unicast
        self._listeners: list[Callable[[], None]] = []
        self._unsubs: list[CALLBACK_TYPE] = []
        self._connect_task: asyncio.Task | None = None
        self._attempt = 0
        self._stopping = False
        self._wake = asyncio.Event()  # interrupts the reconnect back-off when the mesh is seen again
        self._disconnected_at: float | None = None
        self._link_failures = 0
        self.keep_connected = True  # False: connect on demand, close the link after IDLE_DISCONNECT
        self._busy = 0
        self._idle_handle: asyncio.TimerHandle | None = None
        self._started_at = time.monotonic()
        self._issue_raised = False
        for node in state.nodes.values():
            self._add_sphere(node)

    # ------------------------------------------------------------------ construction / storage

    @staticmethod
    def _store(hass: HomeAssistant) -> Store:
        return Store(hass, STORAGE_VERSION, STORAGE_KEY, private=True)

    @classmethod
    async def async_load(cls, hass: HomeAssistant) -> OlightMeshNetwork | None:
        store = cls._store(hass)
        if (data := await store.async_load()) is None:
            return None
        return cls(hass, store, NetworkState.from_dict(data))

    @classmethod
    async def async_load_state(cls, hass: HomeAssistant) -> NetworkState | None:
        data = await cls._store(hass).async_load()
        return None if data is None else NetworkState.from_dict(data)

    @classmethod
    async def async_create(cls, hass: HomeAssistant, state: NetworkState | None = None) -> OlightMeshNetwork:
        if state is None:
            state = NetworkState.create()
            state.provisioner_address = HA_PROVISIONER_ADDRESS
        store = cls._store(hass)
        await store.async_save(state.to_dict())
        return cls(hass, store, state)

    @classmethod
    async def async_remove_storage(cls, hass: HomeAssistant) -> None:
        await cls._store(hass).async_remove()

    async def async_save(self) -> None:
        await self.store.async_save(self.state.to_dict())

    @callback
    def _schedule_save(self) -> None:
        self.store.async_delay_save(self.state.to_dict, 0)

    def _add_sphere(self, node: NodeInfo) -> None:
        self.client.device_keys[node.unicast] = bytes.fromhex(node.device_key)
        sphere = Sphere(self.client, node.unicast)
        sphere.add_update_callback(self._notify)
        self.spheres[node.unicast] = sphere

    def node_by_address(self, address: str) -> NodeInfo | None:
        address = address.upper()
        return next((n for n in self.state.nodes.values() if n.address.upper() == address), None)

    # ------------------------------------------------------------------ state for entities

    @property
    def connected(self) -> bool:
        # connected_address is set only once notifications and the proxy filter are in place, so a
        # command racing an in-progress connect waits on the connect lock instead of sending early.
        return self._bearer is not None and self.connected_address is not None

    def is_available(self, unicast: int) -> bool:
        """Seen recently, and connected (or only briefly disconnected while reconnecting)."""
        now = time.monotonic()
        seen = self._last_seen.get(unicast)
        if seen is None or now - seen > AVAILABILITY_TIMEOUT.total_seconds():
            return False
        if self.connected or not self.keep_connected:  # on demand: disconnected is the normal state
            return True
        return self._disconnected_at is not None and now - self._disconnected_at < RECONNECT_GRACE.total_seconds()

    @callback
    def add_listener(self, listener: Callable[[], None]) -> CALLBACK_TYPE:
        self._listeners.append(listener)
        return lambda: self._listeners.remove(listener)

    @callback
    def _notify(self) -> None:
        for listener in list(self._listeners):
            listener()

    def _on_mesh_message(self, src: int, dst: int, opcode: int, params: bytes) -> None:
        for node in self.state.nodes.values():
            if node.unicast <= src < node.unicast + node.elements:
                self._last_seen[node.unicast] = time.monotonic()
                self._clear_repair()
                return

    # ------------------------------------------------------------------ repair issue

    def _check_repair(self) -> None:
        """Raise a repair issue when no Sphere has been heard from for AVAILABILITY_TIMEOUT."""
        if not self.state.nodes or self._issue_raised:
            return
        last_contact = max(self._last_seen.values(), default=self._started_at)
        if time.monotonic() - last_contact < AVAILABILITY_TIMEOUT.total_seconds():
            return
        self._issue_raised = True
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            ISSUE_NO_CONTACT,
            is_fixable=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key=ISSUE_NO_CONTACT,
            translation_placeholders={"minutes": str(int(AVAILABILITY_TIMEOUT.total_seconds() // 60))},
        )

    @callback
    def _clear_repair(self) -> None:
        if self._issue_raised:
            self._issue_raised = False
            ir.async_delete_issue(self.hass, DOMAIN, ISSUE_NO_CONTACT)

    # ------------------------------------------------------------------ on-demand idle disconnect

    def _touch(self) -> None:
        """Restart the idle timer (connect-on-demand mode only)."""
        if self.keep_connected or self._stopping:
            return
        if self._idle_handle is not None:
            self._idle_handle.cancel()
        self._idle_handle = self.hass.loop.call_later(IDLE_DISCONNECT, self._idle_timeout)

    @callback
    def _idle_timeout(self) -> None:
        self._idle_handle = None
        self.hass.async_create_task(self._async_idle_close(), eager_start=True)

    async def _async_idle_close(self) -> None:
        if self.keep_connected or not self.connected:
            return
        if self._busy:
            self._touch()
            return
        _LOGGER.debug("Closing idle Olight Sphere mesh link (connect on demand)")
        await self._async_close()
        self._notify()

    # ------------------------------------------------------------------ lifecycle

    async def async_start(self) -> None:
        self._stopping = False
        self._unsubs.append(self._register_bluetooth_callback())
        self._unsubs.append(async_track_time_interval(self.hass, self._async_poll, POLL_INTERVAL))
        self._unsubs.append(async_track_time_interval(self.hass, self._async_keepalive, KEEPALIVE_INTERVAL))
        self._schedule_connect(0)

    async def async_stop(self) -> None:
        self._stopping = True
        if self._idle_handle is not None:
            self._idle_handle.cancel()
            self._idle_handle = None
        for unsub in self._unsubs:
            unsub()
        self._unsubs.clear()
        if self._connect_task is not None:
            self._connect_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._connect_task
        await self._async_close()
        for sphere in self.spheres.values():
            sphere.close()
        self.client.close()
        await self.async_save()  # flush the sequence number reservation

    def _register_bluetooth_callback(self) -> CALLBACK_TYPE:
        return bluetooth.async_register_callback(
            self.hass,
            self._async_on_advertisement,
            bluetooth.BluetoothCallbackMatcher(service_uuid=MESH_PROXY_SERVICE, connectable=True),
            bluetooth.BluetoothScanningMode.PASSIVE,
        )

    @callback
    def _async_on_advertisement(self, service_info: Any, change: Any) -> None:
        if not self._is_our_proxy(service_info):
            return
        if (node := self.node_by_address(service_info.address)) is not None:
            self._last_seen[node.unicast] = time.monotonic()
            self._clear_repair()
        if not self.connected and self.keep_connected:
            self._wake.set()  # a sleeping back-off retries now
            self._schedule_connect(0)

    async def _async_poll(self, _now: Any = None) -> None:
        if self.connected:
            await self.async_refresh_all()
        elif not self.keep_connected:  # on demand: connect, refresh, then the idle timer closes the link
            try:
                await self.async_ensure_connected()
            except (MeshNotConnected, *CONNECT_ERRORS) as err:
                _LOGGER.debug("On-demand refresh could not connect: %s", err)
                return
            await self.async_refresh_all()
        else:
            self._schedule_connect(0)

    async def async_refresh_all(self) -> None:
        ok = 0
        self._busy += 1
        try:
            for unicast, sphere in list(self.spheres.items()):
                try:
                    await sphere.refresh()
                    ok += 1
                except (MeshTimeout, MeshNotConnected) as err:
                    _LOGGER.debug("Refresh of Sphere 0x%04X failed: %s", unicast, err)
        finally:
            self._busy -= 1
        if self.spheres:
            await self._async_record_link_result(ok > 0, "no Sphere answered a refresh")
        self._touch()
        self._notify()

    def _keepalive_target(self) -> int | None:
        """The Sphere we are connected through (cheapest to reach), else any Sphere."""
        if self.connected_address and (node := self.node_by_address(self.connected_address)) is not None:
            return node.unicast
        return next(iter(self.spheres), None)

    async def _async_keepalive(self, _now: Any = None) -> None:
        """Prove the link works; a GATT link can look connected while nothing gets through."""
        self._check_repair()
        if not self.keep_connected:
            return  # on demand: the link is closed most of the time; the 5-minute poll checks in
        if not self.connected:
            self._wake.set()
            self._schedule_connect(0)
            return
        if (unicast := self._keepalive_target()) is None:
            return
        try:
            params = await self.client.request(
                unicast, access_message(Op.ONOFF_GET), Op.ONOFF_STATUS, timeout=4.0, attempts=2
            )
        except (MeshTimeout, MeshNotConnected) as err:
            _LOGGER.debug("Keepalive to Sphere 0x%04X failed: %s", unicast, err)
            await self._async_record_link_result(False, "keepalive not answered")
            return
        self.spheres[unicast].state.apply(Op.ONOFF_STATUS, params)
        await self._async_record_link_result(True, "")
        self._notify()

    async def _async_record_link_result(self, ok: bool, reason: str) -> None:
        if ok:
            self._link_failures = 0
            return
        self._link_failures += 1
        if self._link_failures >= LINK_FAILURES_BEFORE_RESET and self.connected:
            await self._async_reset_link(reason)

    async def _async_reset_link(self, reason: str) -> None:
        _LOGGER.warning(
            "Olight Sphere mesh link via %s stopped responding (%s); reconnecting", self.connected_address, reason
        )
        self._link_failures = 0
        await self._async_close()
        self._notify()
        if self.keep_connected:  # on demand: the retrying command reconnects by itself
            self._disconnected_at = time.monotonic()
            self._schedule_connect(0)

    # ------------------------------------------------------------------ connection

    def _is_our_proxy(self, service_info: Any, prefer: str | None = None) -> bool:
        data = service_info.service_data.get(MESH_PROXY_SERVICE)
        if not data:
            return False
        if data[0] == PROXY_ADV_NETWORK_ID:
            return bytes(data[1:9]) == self.keys.network_id
        if data[0] == PROXY_ADV_NODE_IDENTITY:  # advertised for ~60 s right after provisioning
            address = service_info.address.upper()
            return address == (prefer or "").upper() or self.node_by_address(address) is not None
        return False

    def _proxy_candidates(self, prefer: str | None = None) -> list[Any]:
        infos = [
            info
            for info in bluetooth.async_discovered_service_info(self.hass, connectable=True)
            if self._is_our_proxy(info, prefer)
        ]
        infos.sort(key=lambda info: (info.address.upper() != (prefer or "").upper(), -info.rssi))
        return infos

    def _schedule_connect(self, delay: float) -> None:
        if self._stopping or self.connected or not self.state.nodes:  # nothing to connect to yet
            return
        if self._connect_task is not None and not self._connect_task.done():
            return
        self._connect_task = self.hass.async_create_background_task(
            self._async_connect_loop(delay), "olight_sphere_connect"
        )

    async def _async_connect_loop(self, delay: float) -> None:
        if delay:
            self._wake.clear()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._wake.wait(), delay)
        while not self._stopping and not self.connected:
            try:
                await self.async_ensure_connected()
            except (MeshNotConnected, *CONNECT_ERRORS) as err:
                wait = RECONNECT_BACKOFF[min(self._attempt, len(RECONNECT_BACKOFF) - 1)]
                self._attempt += 1
                _LOGGER.debug("Mesh connect failed (%s); retrying in %s s", err, wait)
                self._wake.clear()
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(self._wake.wait(), wait)
                continue
            self._attempt = 0
            await self.async_refresh_all()
            return

    async def async_ensure_connected(self, prefer: str | None = None) -> None:
        if self.connected:
            return
        async with self._connect_lock:
            if self.connected:
                return
            await self._async_open(prefer)

    async def _async_open(self, prefer: str | None = None) -> None:
        candidates = self._proxy_candidates(prefer)
        if not candidates:
            raise MeshNotConnected(
                "No Olight Sphere of this mesh is in range of a connectable Bluetooth adapter or proxy"
            )
        last_err: Exception | None = None
        for info in candidates[:3]:
            try:
                await self._async_connect_to(info)
                return
            except CONNECT_ERRORS as err:
                last_err = err
                _LOGGER.debug("Connecting to mesh proxy %s failed: %s", info.address, err)
                await self._async_close()
        raise MeshNotConnected(f"Could not connect to the Olight Sphere mesh: {last_err}")

    async def _async_connect_to(self, info: Any) -> None:
        ble_device = bluetooth.async_ble_device_from_address(self.hass, info.address, connectable=True) or info.device
        ble = await establish_connection(
            BleakClientWithServiceCache,
            ble_device,
            f"Olight Sphere {info.address}",
            disconnected_callback=self._on_disconnected,
            max_attempts=3,
        )
        bearer = GattBearer(ble, handler=self.client.handle_proxy_message)
        self._ble, self._bearer = ble, bearer
        await bearer.start()
        await self.client.send_proxy_config(set_filter_type(FilterType.REJECT_LIST))
        self.connected_address = info.address
        if (node := self.node_by_address(info.address)) is not None:
            self._last_seen[node.unicast] = time.monotonic()
        was_down = self._disconnected_at is not None
        self._disconnected_at = None
        self._link_failures = 0
        self._clear_repair()
        self._touch()
        (_LOGGER.info if was_down else _LOGGER.debug)("Connected to Olight Sphere mesh via %s", info.address)
        self._notify()

    @callback
    def _on_disconnected(self, client: Any) -> None:
        if self._ble is None or (client is not None and client is not self._ble):
            return  # already closed, or a late callback from an earlier (failed) connection
        self._ble = self._bearer = None
        address, self.connected_address = self.connected_address, None
        if not self.keep_connected:
            _LOGGER.debug("Olight Sphere mesh proxy %s disconnected (connect on demand)", address)
            self._notify()
            return
        _LOGGER.info("Disconnected from Olight Sphere mesh proxy %s; reconnecting", address)
        self._disconnected_at = time.monotonic()  # before notifying: entities use it for the grace period
        self._notify()
        self._schedule_connect(RECONNECT_BACKOFF[0])

    async def _async_close(self) -> None:
        ble, self._ble, self._bearer = self._ble, None, None
        self.connected_address = None
        if ble is not None:
            with contextlib.suppress(Exception):
                await ble.disconnect()

    async def _send(self, proxy_type: ProxyType, data: bytes) -> None:
        bearer = self._bearer
        if bearer is None:
            raise MeshNotConnected("Not connected to the Olight Sphere mesh")
        try:
            await bearer.send(proxy_type, data)
        except (BleakError, OSError) as err:
            raise MeshNotConnected(f"Bluetooth write failed: {err}") from err

    # ------------------------------------------------------------------ commands

    async def async_command(self, unicast: int, func: Callable[[Sphere], Awaitable[None]]) -> None:
        """Run a command on one Sphere; if it doesn't answer, rebuild the link once and retry."""
        sphere = self.spheres[unicast]
        await self._async_run(lambda: func(sphere), f"Olight Sphere 0x{unicast:04X}")
        self._last_seen[unicast] = time.monotonic()
        self._notify()

    async def async_group_command(self, func: Callable[[SphereGroup], Awaitable[None]]) -> None:
        """Broadcast a command to every Sphere at once."""
        await self._async_run(lambda: func(self.group), "The Olight Sphere mesh")
        self._notify()

    async def _async_run(self, call: Callable[[], Awaitable[None]], label: str) -> None:
        self._busy += 1
        try:
            for attempt in range(2):
                await self.async_ensure_connected()
                try:
                    await call()
                    break
                except (MeshTimeout, MeshNotConnected) as err:
                    if attempt == 1:
                        raise HomeAssistantError(f"{label} did not respond") from err
                    if self.connected:
                        await self._async_reset_link(f"{label} did not answer a command")
            self._link_failures = 0
        finally:
            self._busy -= 1
            self._touch()

    # ------------------------------------------------------------------ provisioning

    async def async_provision(self, address: str, device_uuid: bytes, name: str) -> NodeInfo:
        """Provision an unprovisioned Sphere into this network and run the Olight setup sequence."""
        ble_device = bluetooth.async_ble_device_from_address(self.hass, address, connectable=True)
        if ble_device is None:
            raise HomeAssistantError(f"{address} is not reachable from a connectable Bluetooth adapter or proxy")
        async with self._provision_lock:
            self._busy += 1  # keep an on-demand link from idling out during the 30 s setup window
            try:
                return await self._async_provision(ble_device, address, device_uuid, name)
            finally:
                self._busy -= 1
                self._touch()

    async def _async_provision(self, ble_device: Any, address: str, device_uuid: bytes, name: str) -> NodeInfo:
        unicast = self.state.next_unicast
        ble = await establish_connection(BleakClientWithServiceCache, ble_device, name, max_attempts=3)
        try:
            bearer = GattBearer(ble, provisioning=True)
            provisioner = Provisioner(bearer.send)
            bearer.set_handler(provisioner.handle_proxy_message)
            await bearer.start()
            result = await provisioner.provision(
                net_key=self.keys.net_key, key_index=0, iv_index=self.state.iv_index, unicast=unicast
            )
        finally:
            with contextlib.suppress(Exception):
                await ble.disconnect()

        # The Sphere unprovisions itself ~30 s after Provisioning Complete unless configured in time.
        # A failed earlier attempt may have used these addresses; the new node's SEQ restarts at 0.
        self.client.forget_replay(unicast, result.num_elements)
        self.client.device_keys[unicast] = result.device_key
        try:
            await self._async_connect_after_provisioning(address)
            await configure_new_sphere(self.client, unicast)
        except BaseException:
            self.client.device_keys.pop(unicast, None)
            raise
        self.state.allocate(result.num_elements)
        node = NodeInfo(unicast, result.device_key.hex(), device_uuid.hex(), address, result.num_elements, name)
        self.state.add_node(node)
        await self.async_save()
        self._add_sphere(node)
        self._last_seen[unicast] = time.monotonic()
        return node

    async def _async_connect_after_provisioning(self, address: str, timeout: float = 20.0) -> None:
        deadline = time.monotonic() + timeout
        while True:
            try:
                await self.async_ensure_connected(prefer=address)
                return
            except (MeshNotConnected, *CONNECT_ERRORS):
                if time.monotonic() > deadline:
                    raise
                await asyncio.sleep(1.0)

    async def async_adopt_nodes(self, nodes: list[NodeInfo]) -> None:
        """Store Spheres another provisioner (the bench CLI) paired into this network. Reload to use them."""
        for node in nodes:
            self.state.add_node(node)
            self.state.next_unicast = max(self.state.next_unicast, node.unicast + node.elements)
        await self.async_save()

    async def async_remove_node(self, unicast: int) -> None:
        """Factory-reset (best effort) and forget a Sphere."""
        with contextlib.suppress(MeshNotConnected, *CONNECT_ERRORS):  # on demand: the link is usually closed
            async with asyncio.timeout(20):  # bounded: device removal must not hang the UI
                await self.async_ensure_connected()
        if self.connected:
            with contextlib.suppress(MeshTimeout, MeshNotConnected):
                await self.client.request(
                    unicast, access_message(Op.NODE_RESET), Op.NODE_RESET_STATUS, device_key=True, timeout=4.0
                )
        if (sphere := self.spheres.pop(unicast, None)) is not None:
            sphere.close()
        self.client.device_keys.pop(unicast, None)
        self.state.remove_node(unicast)
        await self.async_save()
