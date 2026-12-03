"""Olight Sphere specifics: post-provisioning setup, commands and state tracking."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum

from .client import MeshClient, MeshTimeout
from .models import (
    CONFIG_ECHO_STATES,
    STATUS_KEY_INDEX_ALREADY_STORED,
    STATUS_SUCCESS,
    Op,
    access_message,
    appkey_add,
    attention_set,
    hsl_set,
    lightness_set,
    onoff_set,
    parse_appkey_status,
    parse_hsl_status,
    parse_lightness_status,
    parse_onoff_status,
)
from .network import ALL_NODES, is_group
from .tuya_vendor import (
    APP_READ_DPS,
    OP_READ,
    OP_STATUS,
    OP_WRITE,
    SCENE_STATIC,
    Dp,
    DpType,
    DpValue,
    parse_status,
    read_payload,
    work_mode_payload,
    write_payload,
)

_LOGGER = logging.getLogger(__name__)

SPHERE_ELEMENTS = 6


# --- Composition data ------------------------------------------------------------------------


@dataclass(frozen=True)
class Element:
    location: int
    sig_models: tuple[int, ...]
    vendor_models: tuple[int, ...]


@dataclass(frozen=True)
class Composition:
    cid: int
    pid: int
    vid: int
    crpl: int
    features: int
    elements: tuple[Element, ...]


def parse_composition(params: bytes) -> Composition:
    """Parse Composition Data Status (page byte first)."""
    data = params[1:]  # skip page number
    cid, pid, vid, crpl, features = (int.from_bytes(data[i : i + 2], "little") for i in range(0, 10, 2))
    i, elements = 10, []
    while i + 4 <= len(data):
        loc = int.from_bytes(data[i : i + 2], "little")
        num_s, num_v = data[i + 2], data[i + 3]
        i += 4
        sig = tuple(int.from_bytes(data[i + 2 * n : i + 2 * n + 2], "little") for n in range(num_s))
        i += 2 * num_s
        vendor = tuple(int.from_bytes(data[i + 4 * n : i + 4 * n + 4], "little") for n in range(num_v))
        i += 4 * num_v
        elements.append(Element(loc, sig, vendor))
    return Composition(cid, pid, vid, crpl, features, tuple(elements))


# --- Post-provisioning configuration (must finish within ~30 s of Provisioning Complete) -------


async def configure_new_sphere(client: MeshClient, unicast: int, *, app_key_index: int = 0) -> Composition:
    """Replicates the Olight app sequence; without a 1-byte Config Set the lamp unprovisions itself."""
    comp_params = await client.request(
        unicast,
        access_message(Op.COMPOSITION_DATA_GET, b"\x00"),
        Op.COMPOSITION_DATA_STATUS,
        device_key=True,
        timeout=4.0,
        attempts=3,
    )
    composition = parse_composition(comp_params)

    status = None
    for attempt in range(4):
        try:
            params = await client.request(
                unicast, appkey_add(0, app_key_index, client.app_key), Op.APPKEY_STATUS, device_key=True, timeout=4.0
            )
        except MeshTimeout:
            _LOGGER.debug("AppKey Add attempt %s timed out", attempt + 1)
            continue
        status = parse_appkey_status(params).status
        break
    if status not in (STATUS_SUCCESS, STATUS_KEY_INDEX_ALREADY_STORED):
        raise MeshTimeout(f"AppKey Add failed (status={status})")

    echoed = 0
    for get_op, set_op, status_op in CONFIG_ECHO_STATES:
        try:
            value = await client.request(unicast, access_message(get_op), status_op, device_key=True, timeout=3.0)
            await client.request(unicast, access_message(set_op, value[:1]), status_op, device_key=True, timeout=3.0)
            echoed += 1
        except MeshTimeout:
            _LOGGER.debug("config echo 0x%04X timed out", get_op)
    if not echoed:
        raise MeshTimeout("no config state could be set; the Sphere will unprovision itself")

    await client.request(unicast, access_message(Op.ONOFF_GET), Op.ONOFF_STATUS, timeout=4.0, attempts=2)
    return composition


# --- State ------------------------------------------------------------------------------------


class Mode(StrEnum):
    WHITE = "white"
    COLOUR = "colour"
    SCENE = "scene"


@dataclass
class SphereState:
    on: bool | None = None
    mode: Mode = Mode.WHITE
    lightness: int | None = None
    hue: int = 0  # mesh units 0..65535
    saturation: int = 0
    scene: int | None = None
    battery: int | None = None
    countdown: int | None = None
    sleep: bool | None = None
    dps: dict[int, DpValue] = field(default_factory=dict)

    def apply(self, opcode: int, params: bytes) -> bool:
        """Update from a status message. Returns True if the message was understood."""
        try:
            if opcode == Op.ONOFF_STATUS:
                self.on = parse_onoff_status(params)
            elif opcode == Op.LIGHTNESS_STATUS:
                self.lightness = parse_lightness_status(params)
            elif opcode == Op.HSL_STATUS:
                hsl = parse_hsl_status(params)
                if self.mode != Mode.WHITE:  # in white mode the lamp's HSL status is stale; ignore it
                    self.lightness, self.hue, self.saturation = hsl.lightness, hsl.hue, hsl.saturation
            elif opcode == OP_STATUS:
                values, _ = parse_status(params)
                for value in values:
                    self._apply_dp(value)
            else:
                return False
        except (IndexError, ValueError):
            return False
        return True

    def _apply_dp(self, value: DpValue) -> None:
        self.dps[value.dp] = value
        if value.dp == Dp.SCENE:
            self.scene = int(value.value)
            if self.scene != SCENE_STATIC:
                self.mode = Mode.SCENE
            elif self.mode == Mode.SCENE:
                self.mode = Mode.COLOUR
        elif value.dp == Dp.BATTERY:
            self.battery = int(value.value)
        elif value.dp == Dp.COUNTDOWN:
            self.countdown = int(value.value)
        elif value.dp == Dp.SLEEP:
            self.sleep = bool(value.value)


# --- Commands ---------------------------------------------------------------------------------


def hue_to_mesh(degrees: float) -> int:
    return round((degrees % 360) / 360 * 0xFFFF)


def mesh_to_hue(value: int) -> float:
    return value / 0xFFFF * 360


def sat_to_mesh(percent: float) -> int:
    return round(max(0.0, min(100.0, percent)) / 100 * 0xFFFF)


def mesh_to_sat(value: int) -> float:
    return value / 0xFFFF * 100


class Sphere:
    """Commands for one Sphere at a primary unicast address. Updates `state` optimistically."""

    def __init__(self, client: MeshClient, unicast: int, state: SphereState | None = None) -> None:
        self.client = client
        self.unicast = unicast
        self.state = state or SphereState()
        self._callbacks: list[Callable[[], None]] = []
        self._dp_event = asyncio.Event()
        # monotonic time of the last battery report published to a group. The lamp publishes its
        # battery level to a group (0xD000) about once a minute only while it is charging; replies
        # to our own polls are addressed to us and do not count.
        self.last_battery_publish: float | None = None
        self._unsub = client.add_listener(self._on_message)

    def close(self) -> None:
        self._unsub()

    def is_charging(self, timeout: float, now: float | None = None) -> bool:
        """True while group battery reports (sent only when charging) keep arriving."""
        if self.last_battery_publish is None:
            return False
        return (time.monotonic() if now is None else now) - self.last_battery_publish < timeout

    def add_update_callback(self, callback: Callable[[], None]) -> Callable[[], None]:
        """Called whenever the lamp reports state (including button presses on the lamp)."""
        self._callbacks.append(callback)
        return lambda: self._callbacks.remove(callback)

    def _on_message(self, src: int, dst: int, opcode: int, params: bytes) -> None:
        if src != self.unicast:  # elements 1-5 (unknown purpose) are only shown by `watch`
            return
        if self.state.apply(opcode, params):
            if opcode == OP_STATUS:
                self._dp_event.set()
                if is_group(dst) and any(v.dp == Dp.BATTERY for v in parse_status(params)[0]):
                    self.last_battery_publish = time.monotonic()
            for callback in list(self._callbacks):
                callback()

    async def _vendor_write(self, payload: bytes) -> None:
        # The vendor write is acknowledged with a status; tolerate a missing reply (seen on proxies).
        try:
            params = await self.client.request(self.unicast, access_message(OP_WRITE, payload), OP_STATUS, timeout=2.0)
            self.state.apply(OP_STATUS, params)
        except MeshTimeout:
            _LOGGER.debug("no vendor status after write %s", payload.hex())

    async def set_power(self, on: bool) -> None:
        params = await self.client.request(
            self.unicast, onoff_set(on, self.client.next_tid()), Op.ONOFF_STATUS, timeout=3.0, attempts=2
        )
        self.state.on = parse_onoff_status(params)

    async def set_white(self, lightness: int) -> None:
        await self._vendor_write(work_mode_payload(colour=False))
        self.state.mode = Mode.WHITE
        params = await self.client.request(
            self.unicast, lightness_set(lightness, self.client.next_tid()), Op.LIGHTNESS_STATUS, timeout=3.0, attempts=2
        )
        self.state.lightness = parse_lightness_status(params)
        self.state.on = True

    async def set_colour(self, hue: int, saturation: int, lightness: int) -> None:
        """hue/saturation/lightness in mesh units (0..65535)."""
        if self.state.mode == Mode.WHITE:
            await self._vendor_write(work_mode_payload(colour=True))
        if self.state.mode != Mode.COLOUR:
            await self._vendor_write(write_payload((Dp.SCENE, DpType.ENUM, SCENE_STATIC)))
        self.state.mode = Mode.COLOUR
        self.state.scene = SCENE_STATIC
        await self._hsl(lightness, hue, saturation)

    async def set_scene(self, scene: int) -> None:
        if self.state.mode == Mode.WHITE:
            await self._vendor_write(work_mode_payload(colour=True))
        await self._vendor_write(write_payload((Dp.SCENE, DpType.ENUM, scene)))
        self.state.mode = Mode.SCENE if scene != SCENE_STATIC else Mode.COLOUR
        self.state.scene = scene
        self.state.on = True

    async def set_lightness(self, lightness: int) -> None:
        """Dim without changing mode (Lightness Set would force white mode)."""
        if self.state.mode == Mode.WHITE:
            params = await self.client.request(
                self.unicast, lightness_set(lightness, self.client.next_tid()), Op.LIGHTNESS_STATUS, timeout=3.0
            )
            self.state.lightness = parse_lightness_status(params)
        else:
            await self._hsl(lightness, self.state.hue, self.state.saturation)

    async def _hsl(self, lightness: int, hue: int, saturation: int) -> None:
        params = await self.client.request(
            self.unicast,
            hsl_set(lightness, hue, saturation, self.client.next_tid()),
            Op.HSL_STATUS,
            timeout=3.0,
            attempts=2,
        )
        hsl = parse_hsl_status(params)
        self.state.lightness, self.state.hue, self.state.saturation = hsl.lightness, hue, saturation
        self.state.on = True

    async def set_countdown(self, seconds: int) -> None:
        await self._vendor_write(write_payload((Dp.COUNTDOWN, DpType.VALUE, max(0, min(86400, seconds)))))
        self.state.countdown = seconds

    async def set_sleep(self, enabled: bool) -> None:
        await self._vendor_write(write_payload((Dp.SLEEP, DpType.BOOL, enabled)))
        self.state.sleep = enabled

    async def write_dp(self, dp: int, dp_type: DpType, value: int | bool | bytes) -> None:
        await self._vendor_write(write_payload((dp, dp_type, value)))

    async def refresh(self, settle: float = 0.8, timeout: float = 4.0) -> None:
        """Read on/off, HSL and the DPs the app reads.

        The lamp answers a DP read with one status per DP spread over ~2 s; the listener applies
        them, and we return once no new DP has arrived for `settle` seconds (or after `timeout`).
        """
        await self.client.request(self.unicast, access_message(Op.ONOFF_GET), Op.ONOFF_STATUS, timeout=3.0, attempts=2)
        if self.state.mode == Mode.WHITE:
            await self.client.request(
                self.unicast, access_message(Op.LIGHTNESS_GET), Op.LIGHTNESS_STATUS, timeout=3.0, attempts=2
            )
        else:
            await self.client.request(self.unicast, access_message(Op.HSL_GET), Op.HSL_STATUS, timeout=3.0, attempts=2)
        await self._read(APP_READ_DPS, settle, timeout)

    async def read_dps(
        self, dps: tuple[int, ...] = APP_READ_DPS, settle: float = 0.8, timeout: float = 4.0
    ) -> dict[int, DpValue]:
        """Read specific data points; returns those the lamp reported (unsupported ones are absent)."""
        for dp in dps:
            self.state.dps.pop(dp, None)
        await self._read(dps, settle, timeout)
        return {dp: self.state.dps[dp] for dp in dps if dp in self.state.dps}

    async def _read(self, dps: tuple[int, ...], settle: float, timeout: float) -> None:
        self._dp_event.clear()
        await self.client.send_access(self.unicast, access_message(OP_READ, read_payload(tuple(dps))))
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        wait = timeout
        while (remaining := deadline - loop.time()) > 0:
            try:
                await asyncio.wait_for(self._dp_event.wait(), min(wait, remaining))
            except TimeoutError:
                break
            self._dp_event.clear()
            wait = settle

    async def identify(self, seconds: int = 5) -> None:
        await self.client.request(
            self.unicast, attention_set(seconds), Op.ATTENTION_STATUS, device_key=False, timeout=3.0
        )


class SphereGroup:
    """Broadcast commands to every Sphere at once, so all lamps change in the same instant.

    Messages go to the all-nodes address; every Sphere answers with its own status, which the
    per-Sphere listeners apply. Each message is sent twice (same TID) for reliability.
    """

    def __init__(self, client: MeshClient, members: Callable[[], list[Sphere]], address: int = ALL_NODES) -> None:
        self.client = client
        self._members = members
        self.address = address

    @property
    def members(self) -> list[Sphere]:
        return self._members()

    async def _broadcast(self, access: bytes, repeats: int = 2) -> None:
        for i in range(repeats):
            await self.client.send_access(self.address, access)
            if i < repeats - 1:
                await asyncio.sleep(0.15)

    async def _vendor(self, payload: bytes) -> None:
        await self._broadcast(access_message(OP_WRITE, payload))

    async def set_power(self, on: bool) -> None:
        await self._broadcast(onoff_set(on, self.client.next_tid()))
        for sphere in self.members:
            sphere.state.on = on

    async def set_scene(self, scene: int) -> None:
        if any(s.state.mode == Mode.WHITE for s in self.members):
            await self._vendor(work_mode_payload(colour=True))
        await self._vendor(write_payload((Dp.SCENE, DpType.ENUM, scene)))
        for sphere in self.members:
            sphere.state.mode = Mode.SCENE if scene != SCENE_STATIC else Mode.COLOUR
            sphere.state.scene = scene
            sphere.state.on = True

    async def set_colour(self, hue: int, saturation: int, lightness: int) -> None:
        if any(s.state.mode == Mode.WHITE for s in self.members):
            await self._vendor(work_mode_payload(colour=True))
        if any(s.state.mode != Mode.COLOUR for s in self.members):
            await self._vendor(write_payload((Dp.SCENE, DpType.ENUM, SCENE_STATIC)))
        await self._broadcast(hsl_set(lightness, hue, saturation, self.client.next_tid()))
        for sphere in self.members:
            st = sphere.state
            st.mode, st.scene, st.on = Mode.COLOUR, SCENE_STATIC, True
            st.lightness, st.hue, st.saturation = lightness, hue, saturation

    async def set_white(self, lightness: int) -> None:
        await self._vendor(work_mode_payload(colour=False))
        await self._broadcast(lightness_set(lightness, self.client.next_tid()))
        for sphere in self.members:
            sphere.state.mode, sphere.state.lightness, sphere.state.on = Mode.WHITE, lightness, True

    async def set_lightness(self, lightness: int) -> None:
        """Dim every lamp, keeping each one's own mode and colour."""
        members = self.members
        if members and all(s.state.mode == Mode.WHITE for s in members):
            await self._broadcast(lightness_set(lightness, self.client.next_tid()))
            for sphere in members:
                sphere.state.lightness = lightness
            return
        await asyncio.gather(*(sphere.set_lightness(lightness) for sphere in members))

    async def write_dp(self, dp: int, dp_type: DpType, value: int | bool | bytes) -> None:
        await self._vendor(write_payload((dp, dp_type, value)))
