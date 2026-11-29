"""Library robustness: nothing malformed may raise into the Bluetooth stack or leak task exceptions."""

from __future__ import annotations

import asyncio
import contextlib
import itertools

from custom_components.olight_sphere.olight_mesh.bearer import GattBearer
from custom_components.olight_sphere.olight_mesh.client import MeshClient
from custom_components.olight_sphere.olight_mesh.models import Op, access_message
from custom_components.olight_sphere.olight_mesh.network import NetworkKeys
from custom_components.olight_sphere.olight_mesh.proxy import ProxyReassembler, ProxyType
from custom_components.olight_sphere.olight_mesh.sphere import Sphere

from .sim_sphere import FakeSphere
from .test_client import APP_KEY, CLIENT_ADDR, DEV_KEY, NET_KEY, SPHERE_ADDR, make_pair


def test_unknown_proxy_type_is_dropped_not_raised():
    r = ProxyReassembler()
    assert r.feed(bytes([0x3F, 1, 2, 3])) is None  # type 0x3F is reserved
    assert r.feed(bytes([0x00]) + b"ok") == (ProxyType.NETWORK, b"ok")


async def test_bearer_contains_handler_exceptions():
    class Ble:
        mtu_size = 23

        async def start_notify(self, char, cb):
            self.cb = cb

    def boom(proxy_type, data):
        raise RuntimeError("handler bug")

    ble = Ble()
    bearer = GattBearer(ble, handler=boom)
    await bearer.start()
    ble.cb(None, bytearray(b"\x00abc"))  # must not raise into the caller (the BLE stack)
    ble.cb(None, bytearray(b"\x7f"))  # garbage too


async def test_failed_ack_send_leaves_no_unretrieved_task_exception():
    loop = asyncio.get_running_loop()
    errors = []
    loop.set_exception_handler(lambda _loop, ctx: errors.append(ctx))
    keys = NetworkKeys.from_net_key(NET_KEY)
    sphere = FakeSphere(keys, SPHERE_ADDR, DEV_KEY)
    seq = itertools.count(1)

    async def dead_link(proxy_type, data):
        raise ConnectionError("link down")

    client = MeshClient(
        net_keys=keys, app_key=APP_KEY, iv_index=0, address=CLIENT_ADDR, seq_source=lambda: next(seq), send=dead_link
    )
    sphere.client = client
    client.device_keys[SPHERE_ADDR] = DEV_KEY
    # A segmented message from the Sphere makes the client schedule an ACK, whose send then fails.
    sphere._handle(CLIENT_ADDR, Op.COMPOSITION_DATA_GET, b"\x00", True)
    await asyncio.sleep(0.3)
    client.close()
    await asyncio.sleep(0)
    assert not errors


async def test_forget_replay_accepts_restarted_sequence_numbers():
    client, sphere = make_pair()
    sphere.app_key = APP_KEY
    lamp = Sphere(client, SPHERE_ADDR)
    await lamp.set_power(True)  # the Sphere's SEQ advances
    sphere._seq = itertools.count(1)  # re-provisioned node starts again at SEQ 1
    replies = []
    client.add_listener(lambda src, dst, op, params: replies.append(op))
    sphere._send_access(CLIENT_ADDR, access_message(Op.ONOFF_STATUS, b"\x01"), False)
    await asyncio.sleep(0.05)
    assert Op.ONOFF_STATUS not in replies  # dropped as a replay
    client.forget_replay(SPHERE_ADDR, 6)
    sphere._send_access(CLIENT_ADDR, access_message(Op.ONOFF_STATUS, b"\x01"), False)
    await asyncio.sleep(0.05)
    assert Op.ONOFF_STATUS in replies


async def test_close_cancels_waiting_requests():
    client, _ = make_pair()
    client._send = lambda *a: asyncio.sleep(0)  # nothing ever answers
    task = asyncio.create_task(client.request(SPHERE_ADDR, access_message(Op.ONOFF_GET), Op.ONOFF_STATUS, timeout=30))
    await asyncio.sleep(0.01)
    client.close()
    with contextlib.suppress(asyncio.CancelledError, TimeoutError, Exception):
        await asyncio.wait_for(task, 1)
    assert task.done()
