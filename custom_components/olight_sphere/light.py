"""Light entity: on/off, brightness, colour (HS), white mode and the app's scenes as effects."""

from __future__ import annotations

from typing import Any

from homeassistant.components.light import (
    ATTR_BRIGHTNESS,
    ATTR_EFFECT,
    ATTR_HS_COLOR,
    ATTR_WHITE,
    ColorMode,
    LightEntity,
    LightEntityFeature,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import OlightConfigEntry
from .entity import OlightSphereEntity
from .olight_mesh.sphere import Mode, hue_to_mesh, mesh_to_hue, mesh_to_sat, sat_to_mesh
from .olight_mesh.tuya_vendor import (
    LIGHTNESS_MAX,
    SCENE_BY_NAME,
    SCENES,
    brightness_to_lightness,
    lightness_to_brightness,
)


async def async_setup_entry(
    hass: HomeAssistant, entry: OlightConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    network = entry.runtime_data
    async_add_entities(OlightSphereLight(network, node) for node in network.state.nodes.values())


class OlightSphereLight(OlightSphereEntity, LightEntity):
    _attr_name = None
    _attr_supported_color_modes = {ColorMode.HS, ColorMode.WHITE}
    _attr_supported_features = LightEntityFeature.EFFECT
    _attr_effect_list = list(SCENES.values())

    def __init__(self, network, node) -> None:
        super().__init__(network, node, "light")

    @property
    def is_on(self) -> bool | None:
        return self.sphere.state.on

    @property
    def color_mode(self) -> ColorMode:
        return ColorMode.WHITE if self.sphere.state.mode == Mode.WHITE else ColorMode.HS

    @property
    def brightness(self) -> int | None:
        lightness = self.sphere.state.lightness
        return None if lightness is None else lightness_to_brightness(lightness)

    @property
    def hs_color(self) -> tuple[float, float] | None:
        state = self.sphere.state
        if state.mode == Mode.WHITE:
            return None
        return (round(mesh_to_hue(state.hue), 1), round(mesh_to_sat(state.saturation), 1))

    @property
    def effect(self) -> str | None:
        state = self.sphere.state
        if state.mode != Mode.SCENE or state.scene is None:
            return None
        return SCENES.get(state.scene, f"Scene {state.scene}")

    def _lightness(self, kwargs: dict[str, Any], key: str = ATTR_BRIGHTNESS) -> int:
        if key in kwargs:
            return brightness_to_lightness(kwargs[key])
        return self.sphere.state.lightness or LIGHTNESS_MAX

    async def async_turn_on(self, **kwargs: Any) -> None:
        state = self.sphere.state

        async def apply(sphere) -> None:
            if not state.on:
                await sphere.set_power(True)
            if ATTR_EFFECT in kwargs:
                name = kwargs[ATTR_EFFECT]
                scene = SCENE_BY_NAME.get(name)
                if scene is None and name.startswith("Scene ") and name[6:].isdigit():
                    scene = int(name[6:])
                if scene is not None:
                    await sphere.set_scene(scene)
                if ATTR_BRIGHTNESS in kwargs:
                    await sphere.set_lightness(self._lightness(kwargs))
            elif ATTR_HS_COLOR in kwargs:
                hue, sat = kwargs[ATTR_HS_COLOR]
                await sphere.set_colour(hue_to_mesh(hue), sat_to_mesh(sat), self._lightness(kwargs))
            elif ATTR_WHITE in kwargs:
                await sphere.set_white(self._lightness(kwargs, ATTR_WHITE))
            elif ATTR_BRIGHTNESS in kwargs:
                await sphere.set_lightness(self._lightness(kwargs))

        await self._command(apply)

    async def async_turn_off(self, **kwargs: Any) -> None:
        async def apply(sphere) -> None:
            await sphere.set_power(False)

        await self._command(apply)
