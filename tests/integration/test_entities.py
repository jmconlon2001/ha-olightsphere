"""Entities drive the simulated Sphere with the same mesh messages as the real lamp."""

from __future__ import annotations

from datetime import timedelta

from homeassistant.components.light import ColorMode
from homeassistant.config_entries import ConfigEntryState
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from custom_components.olight_sphere.const import CHARGING_TIMEOUT
from custom_components.olight_sphere.olight_mesh import tuya_vendor as tv
from custom_components.olight_sphere.olight_mesh.models import Op, access_message

LIGHT = "light.olight_sphere_5566"


def entity_id(hass, platform: str, key: str) -> str:
    registry = er.async_get(hass)
    return registry.async_get_entity_id(platform, "olight_sphere", f"1122334455665014746e6c656c627a62_{key}")


async def test_entities_created_with_state(hass, setup_sphere):
    entry, sims = setup_sphere
    assert entry.state is ConfigEntryState.LOADED
    light = hass.states.get(LIGHT)
    assert light is not None and light.state == "off"
    assert "Aurora" in light.attributes["effect_list"]
    battery = hass.states.get(entity_id(hass, "sensor", "battery"))
    assert battery.state == "80"
    assert hass.states.get(entity_id(hass, "switch", "sleep_mode")).state == "off"
    assert hass.states.get(entity_id(hass, "number", "countdown")).state == "0"


async def test_light_scene_colour_white_off(hass, setup_sphere):
    _, sims = setup_sphere
    sim = sims[0x0010]

    await hass.services.async_call("light", "turn_on", {"entity_id": LIGHT, "effect": "Aurora"}, blocking=True)
    state = hass.states.get(LIGHT)
    assert sim.on and sim.dps[102][1] == 2
    assert state.state == "on" and state.attributes["effect"] == "Aurora"

    await hass.services.async_call(
        "light", "turn_on", {"entity_id": LIGHT, "hs_color": (240, 100), "brightness": 255}, blocking=True
    )
    state = hass.states.get(LIGHT)
    assert sim.hsl == (tv.LIGHTNESS_MAX, round(240 / 360 * 0xFFFF), 0xFFFF)
    assert state.attributes["color_mode"] == ColorMode.HS and state.attributes["effect"] is None
    assert state.attributes["brightness"] == 255

    sim.received.clear()
    await hass.services.async_call("light", "turn_on", {"entity_id": LIGHT, "white": 128}, blocking=True)
    assert [op for op, _ in sim.received] == [tv.OP_WRITE, Op.LIGHTNESS_SET]
    state = hass.states.get(LIGHT)
    assert state.attributes["color_mode"] == ColorMode.WHITE and state.attributes["brightness"] == 128

    await hass.services.async_call("light", "turn_off", {"entity_id": LIGHT}, blocking=True)
    assert not sim.on and hass.states.get(LIGHT).state == "off"


async def test_sleep_countdown_identify(hass, setup_sphere):
    _, sims = setup_sphere
    sim = sims[0x0010]
    await hass.services.async_call(
        "switch", "turn_on", {"entity_id": entity_id(hass, "switch", "sleep_mode")}, blocking=True
    )
    assert sim.dps[104][1] == 1
    await hass.services.async_call(
        "number", "set_value", {"entity_id": entity_id(hass, "number", "countdown"), "value": 10}, blocking=True
    )
    assert sim.dps[7][1] == 600
    assert hass.states.get(entity_id(hass, "number", "countdown")).state == "10"
    await hass.services.async_call(
        "button", "press", {"entity_id": entity_id(hass, "button", "identify")}, blocking=True
    )
    assert any(op == Op.ATTENTION_SET for op, _ in sim.received)


async def test_unload_saves_sequence_number(hass, setup_sphere, hass_storage):
    entry, _ = setup_sphere
    network = entry.runtime_data
    used = network.state.next_seq()
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert hass_storage["olight_sphere.network"]["data"]["seq_reserved"] > used


async def test_countdown_rounds_up_while_running(hass, setup_sphere):
    """Seen on hardware: 29 s left displayed as 0 min. A running timer must show at least 1."""
    entry, _ = setup_sphere
    sphere = entry.runtime_data.spheres[0x0010]
    countdown = entity_id(hass, "number", "countdown")
    for seconds, minutes in ((29, "1"), (60, "1"), (61, "2"), (0, "0")):
        sphere.state.countdown = seconds
        entry.runtime_data._notify()
        await hass.async_block_till_done()
        assert hass.states.get(countdown).state == minutes


async def test_charging_follows_group_battery_reports(hass, setup_sphere):
    """Charging turns on with a battery report published to a group, and off once they stop."""
    entry, sims = setup_sphere
    charging = entity_id(hass, "binary_sensor", "charging")
    assert charging == "binary_sensor.olight_sphere_5566_charging"  # named "Charging" by device class
    assert hass.states.get(charging).state == "off"

    report = access_message(tv.OP_STATUS, b"\x01" + tv.encode_dp(tv.Dp.BATTERY, tv.DpType.VALUE, 96))
    sims[0x0010]._send_access(0xD000, report, False)
    await hass.async_block_till_done()
    assert hass.states.get(charging).state == "on"
    assert hass.states.get(entity_id(hass, "sensor", "battery")).state == "96"

    lamp = entry.runtime_data.spheres[0x0010]
    lamp.last_battery_publish -= CHARGING_TIMEOUT.total_seconds() + 1  # reports stopped
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=31))
    await hass.async_block_till_done()
    assert hass.states.get(charging).state == "off"
