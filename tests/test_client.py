"""End-to-end tests of MeshClient, Sphere commands and provisioning against simulated devices."""

from __future__ import annotations

import asyncio
import itertools
import os

import pytest

from custom_components.olight_sphere.olight_mesh import tuya_vendor as tv
from custom_components.olight_sphere.olight_mesh.client import MeshClient
from custom_components.olight_sphere.olight_mesh.crypto import (
    ProvisioningSession,
    ccm_decrypt,
    ecdh_secret,
    generate_p256_keypair,
)
from custom_components.olight_sphere.olight_mesh.models import Op, access_message
from custom_components.olight_sphere.olight_mesh.network import NetworkKeys
from custom_components.olight_sphere.olight_mesh.provisioning import (
    CAPABILITIES,
    COMPLETE,
    CONFIRMATION,
    DATA,
    INVITE,
    PUBLIC_KEY,
    RANDOM,
    START,
    Provisioner,
)
from custom_components.olight_sphere.olight_mesh.proxy import FilterType, ProxyType, set_filter_type
from custom_components.olight_sphere.olight_mesh.sphere import Mode, Sphere, configure_new_sphere

from .sim_sphere import FakeSphere

NET_KEY = bytes.fromhex("7dd7364cd842ad18c17c2b820c84c3d6")
APP_KEY = bytes.fromhex("63964771734fbd76e3b40519d1d94a48")
DEV_KEY = bytes.fromhex("9d6dd0e96eb25dc19a40ed9914f8f03f")
CLIENT_ADDR = 0x0001
SPHERE_ADDR = 0x0002


def make_pair(drop_first: set[int] | None = None) -> tuple[MeshClient, FakeSphere]:
    keys = NetworkKeys.from_net_key(NET_KEY)
    sphere = FakeSphere(keys, SPHERE_ADDR, DEV_KEY, drop_first=drop_first)
    seq = itertools.count(1)
    client = MeshClient(
        net_keys=keys,
        app_key=APP_KEY,
        iv_index=0,
        address=CLIENT_ADDR,
        seq_source=lambda: next(seq),
        send=sphere.receive,
        seg_retry_interval=0.05,
        ack_delay=0.01,
    )
    client.device_keys[SPHERE_ADDR] = DEV_KEY
    sphere.client = client
    return client, sphere


async def test_configure_new_sphere_survives_segment_loss():
    client, sphere = make_pair(drop_first={0})  # first AppKey Add segment is lost once
    composition = await configure_new_sphere(client, SPHERE_ADDR)
    assert composition.cid == tv.TUYA_COMPANY_ID and len(composition.elements) == 6
    assert sphere.app_key == APP_KEY
    assert sphere.config_sets == [Op.BEACON_SET, Op.DEFAULT_TTL_SET, Op.GATT_PROXY_SET, Op.NETWORK_TRANSMIT_SET]
    assert Op.MODEL_APP_BIND not in [op for op, _ in sphere.received]


async def test_sphere_commands_follow_olight_app_sequences():
    client, sphere = make_pair()
    sphere.app_key = APP_KEY
    lamp = Sphere(client, SPHERE_ADDR)

    await lamp.set_power(True)
    assert sphere.on and lamp.state.on

    sphere.received.clear()
    await lamp.set_scene(3)
    assert [p for op, p in sphere.received if op == tv.OP_WRITE] == [b"\x01", bytes.fromhex("01660403")]
    assert lamp.state.mode == Mode.SCENE and sphere.dps[102][1] == 3

    sphere.received.clear()
    await lamp.set_lightness(0x2000)  # dimming a scene must use HSL, not Lightness
    assert [op for op, _ in sphere.received] == [Op.HSL_SET]

    sphere.received.clear()
    await lamp.set_colour(0x5555, 0xFFFF, 0x8000)
    assert [p for op, p in sphere.received if op == tv.OP_WRITE] == [bytes.fromhex("01660407")]
    assert sphere.hsl == (0x8000, 0x5555, 0xFFFF) and lamp.state.mode == Mode.COLOUR

    sphere.received.clear()
    await lamp.set_white(0x3000)
    assert [op for op, _ in sphere.received] == [tv.OP_WRITE, Op.LIGHTNESS_SET]
    assert sphere.received[0][1] == b"\x00" and lamp.state.mode == Mode.WHITE

    await lamp.set_countdown(600)
    await lamp.set_sleep(True)
    assert sphere.dps[7][1] == 600 and sphere.dps[104][1] == 1

    await lamp.refresh()
    assert lamp.state.battery == 80 and lamp.state.sleep is True and lamp.state.countdown == 600
    assert lamp.state.lightness == 0x3000  # white mode: lightness comes from Lightness, not stale HSL


async def test_listener_receives_status_and_proxy_filter():
    client, sphere = make_pair()
    sphere.app_key = APP_KEY
    seen = []
    client.add_listener(lambda src, dst, op, params: seen.append((src, op)))
    status = await client.send_proxy_config(set_filter_type(FilterType.REJECT_LIST))
    assert status[0] == FilterType.REJECT_LIST
    await Sphere(client, SPHERE_ADDR).set_power(False)
    assert (SPHERE_ADDR, Op.ONOFF_STATUS) in seen


async def test_group_battery_publish_marks_charging():
    """Only battery reports published to a group (sent while charging) count, not poll replies."""
    client, sphere = make_pair()
    sphere.app_key = APP_KEY
    lamp = Sphere(client, SPHERE_ADDR)
    battery = access_message(tv.OP_STATUS, b"\x01" + tv.encode_dp(tv.Dp.BATTERY, tv.DpType.VALUE, 96))

    sphere._send_access(CLIENT_ADDR, battery, False)  # reply to our own poll
    sphere._send_access(0xD000, access_message(tv.OP_STATUS, b"\x01" + tv.encode_dp(102, tv.DpType.ENUM, 3)), False)
    await asyncio.sleep(0.05)
    assert lamp.state.battery == 96 and lamp.last_battery_publish is None
    assert not lamp.is_charging(150)

    sphere._send_access(0xD000, battery, False)
    await asyncio.sleep(0.05)
    assert lamp.last_battery_publish is not None
    assert lamp.is_charging(150)
    assert not lamp.is_charging(150, now=lamp.last_battery_publish + 151)


class FakeUnprovisioned:
    """Device side of PB-GATT provisioning."""

    def __init__(self) -> None:
        self.provisioner: Provisioner | None = None
        self.data: bytes | None = None
        self.device_key: bytes | None = None
        self._inputs = b""
        self._priv, self._pub = generate_p256_keypair()
        self._random = os.urandom(16)

    async def receive(self, proxy_type: ProxyType, pdu: bytes) -> None:
        assert proxy_type == ProxyType.PROVISIONING
        kind, body = pdu[0], pdu[1:]
        caps = bytes.fromhex("0600010000000000000000")
        if kind == INVITE:
            self._inputs = body + caps
            self._reply(bytes([CAPABILITIES]) + caps)
        elif kind == START:
            self._inputs += body
        elif kind == PUBLIC_KEY:
            self._inputs += body + self._pub
            self._session = ProvisioningSession.create(ecdh_secret(self._priv, body), self._inputs)
            self._reply(bytes([PUBLIC_KEY]) + self._pub)
        elif kind == CONFIRMATION:
            self._their_conf = body
            self._reply(bytes([CONFIRMATION]) + self._session.confirmation(self._random))
        elif kind == RANDOM:
            assert self._session.confirmation(body) == self._their_conf
            self._rand_p = body
            self._reply(bytes([RANDOM]) + self._random)
        elif kind == DATA:
            key, nonce, self.device_key = self._session.session_keys(self._rand_p, self._random)
            self.data = ccm_decrypt(key, nonce, body, 8)
            self._reply(bytes([COMPLETE]))

    def _reply(self, pdu: bytes) -> None:
        asyncio.get_running_loop().call_soon(self.provisioner.handle_proxy_message, ProxyType.PROVISIONING, pdu)


async def test_provisioning_no_oob():
    device = FakeUnprovisioned()
    prov = Provisioner(device.receive, step_timeout=2.0)
    device.provisioner = prov
    result = await prov.provision(net_key=NET_KEY, key_index=0, iv_index=0, unicast=0x0010)
    assert result.num_elements == 6 and result.device_key == device.device_key
    assert device.data == NET_KEY + bytes.fromhex("000000000000000010")


@pytest.mark.parametrize("brightness", [1, 128, 255])
def test_brightness_roundtrip(brightness):
    assert tv.lightness_to_brightness(tv.brightness_to_lightness(brightness)) == brightness


async def test_group_broadcast_reaches_every_sphere_once_per_command():
    from custom_components.olight_sphere.olight_mesh.sphere import SphereGroup

    keys = NetworkKeys.from_net_key(NET_KEY)
    sims = [FakeSphere(keys, 0x0010, DEV_KEY), FakeSphere(keys, 0x0016, DEV_KEY)]
    seq = itertools.count(1)

    async def radio(proxy_type, data):  # the mesh relays every network PDU to every node
        for sim in sims:
            await sim.receive(proxy_type, data)

    client = MeshClient(
        net_keys=keys,
        app_key=APP_KEY,
        iv_index=0,
        address=CLIENT_ADDR,
        seq_source=lambda: next(seq),
        send=radio,
        seg_retry_interval=0.05,
        ack_delay=0.01,
    )
    for sim in sims:
        sim.client, sim.app_key = client, APP_KEY
    lamps = [Sphere(client, sim.address) for sim in sims]
    group = SphereGroup(client, lambda: lamps)

    await group.set_power(True)
    await group.set_scene(29)  # Christmas on every lamp
    await asyncio.sleep(0.05)
    assert all(sim.on and sim.dps[102][1] == 29 for sim in sims)
    assert all(lamp.state.mode == Mode.SCENE and lamp.state.scene == 29 for lamp in lamps)

    await group.set_colour(0x5555, 0xFFFF, 0x8000)
    await asyncio.sleep(0.05)
    assert all(sim.hsl == (0x8000, 0x5555, 0xFFFF) and sim.dps[102][1] == 7 for sim in sims)

    await group.set_white(0x3000)
    await group.set_lightness(0x2000)  # all white -> one broadcast Lightness Set
    await asyncio.sleep(0.05)
    assert all(sim.lightness == 0x2000 for sim in sims)

    await group.set_power(False)
    await asyncio.sleep(0.05)
    assert not any(sim.on for sim in sims) and not any(lamp.state.on for lamp in lamps)


async def test_read_dps_returns_only_reported_points():
    client, sphere = make_pair()
    sphere.app_key = APP_KEY
    lamp = Sphere(client, SPHERE_ADDR)
    result = await lamp.read_dps((103, 106), settle=0.05)
    assert {dp: v.value for dp, v in result.items()} == {103: 80}  # 106 unsupported -> absent
