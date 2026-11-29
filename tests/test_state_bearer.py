"""NetworkState persistence/sequence reservation and the GATT bearer's proxy SAR handling."""

from __future__ import annotations

from custom_components.olight_sphere.olight_mesh.bearer import GattBearer
from custom_components.olight_sphere.olight_mesh.proxy import (
    PROVISIONING_DATA_IN,
    PROXY_DATA_IN,
    PROXY_DATA_OUT,
    ProxyType,
    segment_proxy_pdu,
)
from custom_components.olight_sphere.olight_mesh.state import SEQ_BLOCK, NetworkState, NodeInfo


def test_seq_never_reused_after_restart():
    saves = []
    state = NetworkState.create()
    state.on_reserve = lambda: saves.append(state.seq_reserved)
    used = [state.next_seq() for _ in range(SEQ_BLOCK + 5)]
    assert used == list(range(SEQ_BLOCK + 5)) and len(saves) == 2
    restored = NetworkState.from_dict(state.to_dict())  # simulates restart from last persisted value
    assert restored.next_seq() > used[-1]


def test_roundtrip_and_allocation():
    state = NetworkState.create()
    first = state.allocate(6)
    second = state.allocate(6)
    assert (first, second) == (0x0010, 0x0016)
    state.add_node(NodeInfo(first, "00" * 16, "11" * 16, "AA:BB", 6, "Sphere"))
    restored = NetworkState.from_dict(state.to_dict())
    assert restored.node(0x0010).elements == 6 and restored.next_unicast == 0x001C
    assert restored.net_key == state.net_key and len(bytes.fromhex(restored.app_key)) == 16


class FakeBleak:
    def __init__(self, mtu: int = 23) -> None:
        self.mtu_size = mtu
        self.writes: list[tuple[str, bytes]] = []
        self.callback = None

    async def start_notify(self, char, callback):
        assert char == PROXY_DATA_OUT
        self.callback = callback

    async def write_gatt_char(self, char, data, response=False):
        self.writes.append((char, bytes(data)))


async def test_bearer_segments_to_mtu_and_reassembles():
    ble = FakeBleak(mtu=23)
    got = []
    bearer = GattBearer(ble, handler=lambda t, d: got.append((t, d)))
    await bearer.start()
    await bearer.send(ProxyType.NETWORK, bytes(45))
    assert all(char == PROXY_DATA_IN and len(d) <= 20 for char, d in ble.writes) and len(ble.writes) == 3
    for pdu in segment_proxy_pdu(ProxyType.NETWORK, b"x" * 50, 20):
        ble.callback(None, bytearray(pdu))
    assert got == [(ProxyType.NETWORK, b"x" * 50)]


async def test_provisioning_bearer_uses_provisioning_chars():
    ble = FakeBleak(mtu=69)
    bearer = GattBearer(ble, provisioning=True)
    await bearer.send(ProxyType.PROVISIONING, bytes(65))
    assert [c for c, _ in ble.writes] == [PROVISIONING_DATA_IN] and len(ble.writes[0][1]) == 66
