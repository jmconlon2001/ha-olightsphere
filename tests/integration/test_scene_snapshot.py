"""A scene.create snapshot restores the Sphere after a temporary colour (flash-and-restore automations)."""

from __future__ import annotations

import pytest
from homeassistant.components.light import ColorMode
from homeassistant.setup import async_setup_component

LIGHT = "light.olight_sphere_5566"


async def _flash_red_and_restore(hass) -> None:
    await hass.services.async_call(
        "scene", "create", {"scene_id": "olight_before_alert", "snapshot_entities": [LIGHT]}, blocking=True
    )
    await hass.services.async_call(
        "light", "turn_on", {"entity_id": LIGHT, "rgb_color": [255, 0, 0], "brightness_pct": 100}, blocking=True
    )
    state = hass.states.get(LIGHT)
    assert state.state == "on" and state.attributes["hs_color"] == (0.0, 100.0)
    await hass.services.async_call("scene", "turn_on", {"entity_id": "scene.olight_before_alert"}, blocking=True)
    await hass.async_block_till_done()


@pytest.mark.parametrize(
    ("prior", "check"),
    [
        ({"effect": "Aurora"}, lambda s: s.attributes["effect"] == "Aurora"),
        ({"white": 128}, lambda s: s.attributes["color_mode"] == ColorMode.WHITE and s.attributes["brightness"] == 128),
        (
            {"hs_color": (120, 100), "brightness": 255},
            lambda s: s.attributes["color_mode"] == ColorMode.HS and round(s.attributes["hs_color"][0]) == 120,
        ),
        (None, lambda s: s.state == "off"),
    ],
)
async def test_snapshot_restores_prior_state(hass, setup_sphere, prior, check):
    assert await async_setup_component(hass, "scene", {})
    await hass.async_block_till_done()  # the homeassistant scene platform (scene.create) loads in a task
    if prior is not None:
        await hass.services.async_call("light", "turn_on", {"entity_id": LIGHT, **prior}, blocking=True)
    await _flash_red_and_restore(hass)
    state = hass.states.get(LIGHT)
    assert check(state), state.attributes
    if prior is not None:
        assert state.state == "on"
