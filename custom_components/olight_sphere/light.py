"""Lights: one per Sphere, plus an "All Spheres" light that changes every lamp at the same instant."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

import voluptuous as vol
from homeassistant.components.light import (
    ATTR_BRIGHTNESS,
    ATTR_EFFECT,
    ATTR_HS_COLOR,
    ATTR_WHITE,
    ColorMode,
    LightEntity,
    LightEntityFeature,
)
from homeassistant.core import HomeAssistant, ServiceResponse, SupportsResponse
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import entity_platform
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import OlightConfigEntry
from .const import DOMAIN, MANUFACTURER
from .entity import OlightSphereEntity
from .network import OlightMeshNetwork
from .olight_mesh.sphere import Mode, SphereState, hue_to_mesh, mesh_to_hue, mesh_to_sat, sat_to_mesh
from .olight_mesh.tuya_vendor import (
    APP_READ_DPS,
    LIGHTNESS_MAX,
    SCENE_BY_NAME,
    SCENES,
    DpType,
    brightness_to_lightness,
    lightness_to_brightness,
)

SERVICE_WRITE_DP = "write_dp"
SERVICE_READ_DPS = "read_dps"
DP_TYPES = {"bool": DpType.BOOL, "value": DpType.VALUE, "enum": DpType.ENUM, "raw": DpType.RAW}


async def async_setup_entry(
    hass: HomeAssistant, entry: OlightConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    network = entry.runtime_data
    entities: list[LightEntity] = [OlightSphereLight(network, node) for node in network.state.nodes.values()]
    if len(network.state.nodes) >= 2:
        entities.append(OlightAllSpheresLight(network))
    async_add_entities(entities)

    platform = entity_platform.async_get_current_platform()
    platform.async_register_entity_service(
        SERVICE_WRITE_DP,
        {
            vol.Required("dp"): vol.All(vol.Coerce(int), vol.Range(min=1, max=255)),
            vol.Required("type"): vol.In(list(DP_TYPES)),
            vol.Required("value"): cv.string,
        },
        "async_write_dp",
    )
    platform.async_register_entity_service(
        SERVICE_READ_DPS,
        {vol.Optional("dps"): vol.All(cv.ensure_list, [vol.All(vol.Coerce(int), vol.Range(min=1, max=255))])},
        "async_read_dps",
        supports_response=SupportsResponse.ONLY,
    )


DP_VALUE_MAX = {"value": 0xFFFFFFFF, "enum": 0xFF}  # encoded as 4-byte / 1-byte unsigned big-endian


def parse_dp_value(dp_type: str, value: str) -> int | bool | bytes:
    try:
        if dp_type == "bool":
            return cv.boolean(value)
        if dp_type == "raw":
            raw = bytes.fromhex(value.replace(" ", ""))
            if len(raw) > 0xFF:  # 1-byte length prefix
                raise ValueError("too long")
            return raw
        number = int(value, 0)
        if not 0 <= number <= DP_VALUE_MAX[dp_type]:
            raise ValueError("out of range")
        return number
    except (ValueError, vol.Invalid) as err:
        raise ServiceValidationError(f"Invalid {dp_type} value: {value!r}") from err


def dps_to_response(dps: dict) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for dp, v in sorted(dps.items()):
        value = v.value.hex() if isinstance(v.value, bytes) else v.value
        out[str(dp)] = {"type": DpType(v.type).name.lower(), "value": value}
    return out


class _OlightLightBase(LightEntity):
    """Shared light behaviour; subclasses provide the states to show and how commands are run."""

    _attr_supported_color_modes = {ColorMode.HS, ColorMode.WHITE}
    _attr_supported_features = LightEntityFeature.EFFECT
    _attr_effect_list = list(SCENES.values())

    def _states(self) -> list[SphereState]:
        raise NotImplementedError

    async def _run(self, func: Callable[[Any], Awaitable[None]]) -> None:
        raise NotImplementedError

    def _shown(self) -> list[SphereState]:
        states = self._states()
        return [s for s in states if s.on] or states

    @property
    def is_on(self) -> bool | None:
        states = self._states()
        if not states or all(s.on is None for s in states):
            return None
        return any(s.on for s in states)

    @property
    def color_mode(self) -> ColorMode:
        shown = self._shown()
        return ColorMode.WHITE if shown and shown[0].mode == Mode.WHITE else ColorMode.HS

    @property
    def brightness(self) -> int | None:
        values = [s.lightness for s in self._shown() if s.lightness is not None]
        return lightness_to_brightness(round(sum(values) / len(values))) if values else None

    @property
    def hs_color(self) -> tuple[float, float] | None:
        shown = self._shown()
        if not shown or shown[0].mode == Mode.WHITE:
            return None
        return (round(mesh_to_hue(shown[0].hue), 1), round(mesh_to_sat(shown[0].saturation), 1))

    @property
    def effect(self) -> str | None:
        shown = self._shown()
        scenes = {s.scene for s in shown if s.mode == Mode.SCENE}
        if len(scenes) != 1 or any(s.mode != Mode.SCENE for s in shown):
            return None
        scene = scenes.pop()
        return None if scene is None else SCENES.get(scene, f"Scene {scene}")

    def _lightness(self, kwargs: dict[str, Any], key: str = ATTR_BRIGHTNESS) -> int:
        if key in kwargs:
            return brightness_to_lightness(kwargs[key])
        values = [s.lightness for s in self._shown() if s.lightness]
        return max(values) if values else LIGHTNESS_MAX

    async def async_turn_on(self, **kwargs: Any) -> None:
        was_on = bool(self.is_on) and all(s.on for s in self._states())

        async def apply(target) -> None:
            if not was_on:
                await target.set_power(True)
            if ATTR_EFFECT in kwargs:
                name = kwargs[ATTR_EFFECT]
                scene = SCENE_BY_NAME.get(name)
                if scene is None and name.startswith("Scene ") and name[6:].isdigit():
                    scene = int(name[6:])
                if scene is not None:
                    await target.set_scene(scene)
                if ATTR_BRIGHTNESS in kwargs:
                    await target.set_lightness(self._lightness(kwargs))
            elif ATTR_HS_COLOR in kwargs:
                hue, sat = kwargs[ATTR_HS_COLOR]
                await target.set_colour(hue_to_mesh(hue), sat_to_mesh(sat), self._lightness(kwargs))
            elif ATTR_WHITE in kwargs:
                await target.set_white(self._lightness(kwargs, ATTR_WHITE))
            elif ATTR_BRIGHTNESS in kwargs:
                await target.set_lightness(self._lightness(kwargs))

        await self._run(apply)

    async def async_turn_off(self, **kwargs: Any) -> None:
        async def apply(target) -> None:
            await target.set_power(False)

        await self._run(apply)

    async def async_write_dp(self, dp: int, type: str, value: str) -> None:  # noqa: A002 - service field name
        parsed = parse_dp_value(type, value)

        async def apply(target) -> None:
            await target.write_dp(dp, DP_TYPES[type], parsed)

        await self._run(apply)


class OlightSphereLight(OlightSphereEntity, _OlightLightBase):
    _attr_name = None

    def __init__(self, network: OlightMeshNetwork, node) -> None:
        super().__init__(network, node, "light")

    def _states(self) -> list[SphereState]:
        return [self.sphere.state]

    async def _run(self, func: Callable[[Any], Awaitable[None]]) -> None:
        await self._command(func)

    async def async_read_dps(self, dps: list[int] | None = None) -> ServiceResponse:
        result: dict = {}

        async def apply(sphere) -> None:
            result.update(await sphere.read_dps(tuple(dps or APP_READ_DPS)))

        await self._command(apply)
        return {"dps": dps_to_response(result)}


class OlightAllSpheresLight(_OlightLightBase):
    """Every Sphere as one light. Commands are broadcast, so all lamps change together."""

    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_translation_key = "all_spheres"

    def __init__(self, network: OlightMeshNetwork) -> None:
        self.network = network
        network_id = network.keys.network_id.hex()
        self._attr_unique_id = f"{network_id}_all_spheres"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, network_id)},
            manufacturer=MANUFACTURER,
            model="Bluetooth Mesh network",
            name="Olight Sphere mesh",
        )

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(self.network.add_listener(self.async_write_ha_state))

    @property
    def available(self) -> bool:
        return any(self.network.is_available(unicast) for unicast in self.network.spheres)

    def _states(self) -> list[SphereState]:
        return [
            sphere.state for unicast, sphere in self.network.spheres.items() if self.network.is_available(unicast)
        ] or [sphere.state for sphere in self.network.spheres.values()]

    async def _run(self, func: Callable[[Any], Awaitable[None]]) -> None:
        await self.network.async_group_command(func)

    async def async_read_dps(self, dps: list[int] | None = None) -> ServiceResponse:
        out: dict[str, Any] = {}
        for node in self.network.state.nodes.values():
            result: dict = {}

            async def apply(sphere, result=result) -> None:
                result.update(await sphere.read_dps(tuple(dps or APP_READ_DPS)))

            await self.network.async_command(node.unicast, apply)
            out[node.name or f"0x{node.unicast:04X}"] = dps_to_response(result)
        return {"spheres": out}
