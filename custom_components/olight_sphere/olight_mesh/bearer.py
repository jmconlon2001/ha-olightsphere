"""GATT bearer: carries proxy messages over a connected BleakClient (PB-GATT or GATT Proxy).

Takes an already-connected client so Home Assistant can supply one from
``bleak_retry_connector.establish_connection`` (works through ESPHome Bluetooth proxies),
and the bench CLI can supply a plain ``BleakClient``.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Callable
from typing import Any

from .proxy import (
    MESH_PROVISIONING_SERVICE,
    MESH_PROXY_SERVICE,
    PROVISIONING_DATA_IN,
    PROVISIONING_DATA_OUT,
    PROXY_DATA_IN,
    PROXY_DATA_OUT,
    ProxyReassembler,
    ProxyType,
    segment_proxy_pdu,
)

_LOGGER = logging.getLogger(__name__)

Handler = Callable[[ProxyType, bytes], None]


class GattBearer:
    def __init__(self, client: Any, *, provisioning: bool = False, handler: Handler | None = None) -> None:
        self.client = client
        self._service = MESH_PROVISIONING_SERVICE if provisioning else MESH_PROXY_SERVICE
        self._in: Any = PROVISIONING_DATA_IN if provisioning else PROXY_DATA_IN
        self._out: Any = PROVISIONING_DATA_OUT if provisioning else PROXY_DATA_OUT
        self._reassembler = ProxyReassembler()
        self._handler = handler
        self._lock = asyncio.Lock()

    def set_handler(self, handler: Handler) -> None:
        self._handler = handler

    @property
    def max_pdu(self) -> int:
        mtu = getattr(self.client, "mtu_size", 23) or 23
        return max(20, min(mtu - 3, 512))

    def _resolve_characteristics(self) -> None:
        """Pick Data In/Out from inside the mesh service: the Sphere repeats the UUIDs elsewhere."""
        services = getattr(self.client, "services", None)
        if services is None:
            return
        in_uuid, out_uuid = self._in, self._out
        for service in services:
            if str(service.uuid).lower() != self._service:
                continue
            chars = {str(c.uuid).lower(): c for c in service.characteristics}
            if in_uuid in chars and out_uuid in chars:
                self._in, self._out = chars[in_uuid], chars[out_uuid]
                return
        raise RuntimeError(f"device has no {self._service} service with Data In/Out characteristics")

    async def start(self) -> None:
        if isinstance(self._in, str):
            self._resolve_characteristics()
        await self.client.start_notify(self._out, self._on_notify)

    async def stop(self) -> None:
        with contextlib.suppress(Exception):  # already disconnected
            await self.client.stop_notify(self._out)

    def _on_notify(self, _char: Any, data: bytearray) -> None:
        # Runs inside the Bluetooth stack's callback: a malformed packet must never raise out of here.
        try:
            msg = self._reassembler.feed(bytes(data))
            if msg is not None and self._handler is not None:
                self._handler(*msg)
        except Exception:  # noqa: BLE001
            _LOGGER.exception("Error handling mesh proxy notification %s", bytes(data).hex())

    async def send(self, proxy_type: ProxyType, message: bytes) -> None:
        async with self._lock:  # never interleave the segments of two messages
            for pdu in segment_proxy_pdu(proxy_type, message, self.max_pdu):
                await self.client.write_gatt_char(self._in, pdu, response=False)
