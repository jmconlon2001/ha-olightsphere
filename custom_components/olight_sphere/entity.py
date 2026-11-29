"""Base entity for Olight Sphere entities."""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from homeassistant.helpers.device_registry import CONNECTION_BLUETOOTH, DeviceInfo
from homeassistant.helpers.entity import Entity

from .const import DOMAIN, MANUFACTURER, MODEL
from .network import OlightMeshNetwork
from .olight_mesh.sphere import Sphere
from .olight_mesh.state import NodeInfo
from .olight_mesh.tuya_vendor import tuya_product_id


class OlightSphereEntity(Entity):
    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, network: OlightMeshNetwork, node: NodeInfo, key: str) -> None:
        self.network = network
        self.node = node
        self.sphere: Sphere = network.spheres[node.unicast]
        self._attr_unique_id = f"{node.uuid}_{key}"
        product = tuya_product_id(bytes.fromhex(node.uuid))
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, node.uuid)},
            connections={(CONNECTION_BLUETOOTH, node.address)},
            manufacturer=MANUFACTURER,
            model=MODEL,
            model_id=product.decode() if product else None,
            name=node.name or f"Olight Sphere {node.unicast:04X}",
        )

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(self.network.add_listener(self.async_write_ha_state))

    @property
    def available(self) -> bool:
        return self.network.is_available(self.node.unicast)

    async def _command(self, func: Callable[[Sphere], Awaitable[None]]) -> None:
        await self.network.async_command(self.node.unicast, func)
