"""Proxy protocol (Mesh Profile §6): proxy PDU SAR over GATT and proxy configuration messages."""

from __future__ import annotations

from enum import IntEnum

# GATT UUIDs
MESH_PROVISIONING_SERVICE = "00001827-0000-1000-8000-00805f9b34fb"
MESH_PROXY_SERVICE = "00001828-0000-1000-8000-00805f9b34fb"
PROVISIONING_DATA_IN = "00002adb-0000-1000-8000-00805f9b34fb"
PROVISIONING_DATA_OUT = "00002adc-0000-1000-8000-00805f9b34fb"
PROXY_DATA_IN = "00002add-0000-1000-8000-00805f9b34fb"
PROXY_DATA_OUT = "00002ade-0000-1000-8000-00805f9b34fb"


class ProxyType(IntEnum):
    NETWORK = 0x00
    BEACON = 0x01
    CONFIG = 0x02
    PROVISIONING = 0x03


class _Sar(IntEnum):
    COMPLETE = 0
    FIRST = 1
    CONTINUATION = 2
    LAST = 3


def segment_proxy_pdu(msg_type: ProxyType, data: bytes, max_len: int = 20) -> list[bytes]:
    """Split a message into proxy PDUs of at most max_len bytes (ATT MTU - 3)."""
    room = max_len - 1
    if len(data) <= room:
        return [bytes([(_Sar.COMPLETE << 6) | msg_type]) + data]
    chunks = [data[i : i + room] for i in range(0, len(data), room)]
    out = []
    for i, chunk in enumerate(chunks):
        sar = _Sar.FIRST if i == 0 else _Sar.LAST if i == len(chunks) - 1 else _Sar.CONTINUATION
        out.append(bytes([(sar << 6) | msg_type]) + chunk)
    return out


_KNOWN_TYPES = frozenset(int(t) for t in ProxyType)


class ProxyReassembler:
    def __init__(self) -> None:
        self._type: int | None = None
        self._buf = bytearray()

    def feed(self, pdu: bytes) -> tuple[ProxyType, bytes] | None:
        if not pdu:
            return None
        sar, msg_type = pdu[0] >> 6, pdu[0] & 0x3F
        if msg_type not in _KNOWN_TYPES:  # reserved/unknown type: drop, never raise into the BLE stack
            self._type = None
            self._buf.clear()
            return None
        body = pdu[1:]
        if sar == _Sar.COMPLETE:
            self._type = None
            self._buf.clear()
            return ProxyType(msg_type), body
        if sar == _Sar.FIRST:
            self._type = msg_type
            self._buf = bytearray(body)
            return None
        if self._type != msg_type:  # out-of-order or mixed types: drop
            self._type = None
            self._buf.clear()
            return None
        self._buf += body
        if sar == _Sar.LAST:
            data = bytes(self._buf)
            self._type = None
            self._buf.clear()
            return ProxyType(msg_type), data
        return None


# Proxy configuration messages (carried in a network PDU with CTL=1, TTL=0, DST=0, proxy nonce)
class ProxyConfigOpcode(IntEnum):
    SET_FILTER_TYPE = 0x00
    ADD_ADDRESSES = 0x01
    REMOVE_ADDRESSES = 0x02
    FILTER_STATUS = 0x03


class FilterType(IntEnum):
    ACCEPT_LIST = 0x00
    REJECT_LIST = 0x01


def set_filter_type(filter_type: FilterType) -> bytes:
    return bytes([ProxyConfigOpcode.SET_FILTER_TYPE, filter_type])


def add_addresses(addresses: list[int]) -> bytes:
    return bytes([ProxyConfigOpcode.ADD_ADDRESSES]) + b"".join(a.to_bytes(2, "big") for a in addresses)
