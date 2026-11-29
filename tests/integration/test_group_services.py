"""All Spheres group light (broadcast) and the write_dp / read_dps services."""

from __future__ import annotations

import pytest
from homeassistant.exceptions import ServiceValidationError

from custom_components.olight_sphere.olight_mesh import tuya_vendor as tv

GROUP = "light.olight_sphere_mesh_all_spheres"
ONE = "light.olight_sphere_5566"


async def test_group_light_only_with_two_or_more(hass, setup_sphere):
    assert hass.states.get(GROUP) is None


async def test_group_light_changes_every_sphere(hass, setup_two_spheres):
    _, sims = setup_two_spheres
    assert set(sims) == {0x0010, 0x0016}
    assert hass.states.get(GROUP).state == "off"

    await hass.services.async_call("light", "turn_on", {"entity_id": GROUP, "effect": "Christmas"}, blocking=True)
    assert all(sim.on and sim.dps[102][1] == 29 for sim in sims.values())
    state = hass.states.get(GROUP)
    assert state.state == "on" and state.attributes["effect"] == "Christmas"
    assert hass.states.get(ONE).attributes["effect"] == "Christmas"

    await hass.services.async_call(
        "light", "turn_on", {"entity_id": GROUP, "hs_color": (120, 100), "brightness": 255}, blocking=True
    )
    assert all(sim.hsl == (tv.LIGHTNESS_MAX, round(120 / 360 * 0xFFFF), 0xFFFF) for sim in sims.values())
    assert hass.states.get(GROUP).attributes["effect"] is None

    await hass.services.async_call("light", "turn_off", {"entity_id": GROUP}, blocking=True)
    assert not any(sim.on for sim in sims.values()) and hass.states.get(GROUP).state == "off"


async def test_mixed_effects_show_no_group_effect(hass, setup_two_spheres):
    await hass.services.async_call("light", "turn_on", {"entity_id": ONE, "effect": "Aurora"}, blocking=True)
    await hass.services.async_call(
        "light", "turn_on", {"entity_id": "light.olight_sphere_eeff", "effect": "Snow"}, blocking=True
    )
    state = hass.states.get(GROUP)
    assert state.state == "on" and state.attributes["effect"] is None


async def test_write_dp_and_read_dps_services(hass, setup_sphere):
    _, sims = setup_sphere
    await hass.services.async_call(
        "olight_sphere", "write_dp", {"entity_id": ONE, "dp": 104, "type": "bool", "value": "on"}, blocking=True
    )
    assert sims[0x0010].dps[104][1] == 1
    response = await hass.services.async_call(
        "olight_sphere", "read_dps", {"entity_id": ONE, "dps": [103, 104, 106]}, blocking=True, return_response=True
    )
    assert response[ONE] == {"dps": {"103": {"type": "value", "value": 80}, "104": {"type": "bool", "value": True}}}
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            "olight_sphere", "write_dp", {"entity_id": ONE, "dp": 7, "type": "value", "value": "soon"}, blocking=True
        )


async def test_group_write_and_read(hass, setup_two_spheres):
    _, sims = setup_two_spheres
    await hass.services.async_call(
        "olight_sphere", "write_dp", {"entity_id": GROUP, "dp": 7, "type": "value", "value": "600"}, blocking=True
    )
    assert all(sim.dps[7][1] == 600 for sim in sims.values())
    response = await hass.services.async_call(
        "olight_sphere", "read_dps", {"entity_id": GROUP, "dps": [7]}, blocking=True, return_response=True
    )
    spheres = response[GROUP]["spheres"]
    assert set(spheres) == {"Olight Sphere 5566", "Olight Sphere EEFF"}
    assert all(v == {"7": {"type": "value", "value": 600}} for v in spheres.values())
