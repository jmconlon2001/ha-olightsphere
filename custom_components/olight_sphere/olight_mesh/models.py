"""Access-layer opcodes and message codecs for the SIG models the Sphere implements."""

from __future__ import annotations

from dataclasses import dataclass


def encode_opcode(opcode: int) -> bytes:
    """Opcodes are written as ints in wire order: 0x00..0x7E, 0x8000..0xBFFF, 0xC00000..0xFFFFFF."""
    if opcode < 0x7F:
        return bytes([opcode])
    if 0x8000 <= opcode <= 0xBFFF:
        return opcode.to_bytes(2, "big")
    if 0xC00000 <= opcode <= 0xFFFFFF:
        return opcode.to_bytes(3, "big")
    raise ValueError(f"invalid opcode 0x{opcode:X}")


def decode_opcode(access: bytes) -> tuple[int, bytes]:
    """Return (opcode, parameters). Raises ValueError on malformed input."""
    if not access:
        raise ValueError("empty access payload")
    b0 = access[0]
    if b0 >> 7 == 0:
        if b0 == 0x7F:
            raise ValueError("reserved opcode 0x7F")
        return b0, access[1:]
    size = 2 if b0 >> 6 == 0b10 else 3
    if len(access) < size:
        raise ValueError("truncated opcode")
    return int.from_bytes(access[:size], "big"), access[size:]


def access_message(opcode: int, params: bytes = b"") -> bytes:
    return encode_opcode(opcode) + params


class Op:
    # Configuration
    APPKEY_ADD = 0x00
    COMPOSITION_DATA_STATUS = 0x02
    APPKEY_STATUS = 0x8003
    COMPOSITION_DATA_GET = 0x8008
    BEACON_GET = 0x8009
    BEACON_SET = 0x800A
    BEACON_STATUS = 0x800B
    DEFAULT_TTL_GET = 0x800C
    DEFAULT_TTL_SET = 0x800D
    DEFAULT_TTL_STATUS = 0x800E
    GATT_PROXY_GET = 0x8012
    GATT_PROXY_SET = 0x8013
    GATT_PROXY_STATUS = 0x8014
    MODEL_SUB_ADD = 0x801B
    MODEL_SUB_STATUS = 0x801F
    NETWORK_TRANSMIT_GET = 0x8023
    NETWORK_TRANSMIT_SET = 0x8024
    NETWORK_TRANSMIT_STATUS = 0x8025
    MODEL_APP_BIND = 0x803D
    MODEL_APP_STATUS = 0x803E
    NODE_RESET = 0x8049
    NODE_RESET_STATUS = 0x804A
    # Health
    ATTENTION_SET = 0x8005
    ATTENTION_STATUS = 0x8007
    # Generic OnOff
    ONOFF_GET = 0x8201
    ONOFF_SET = 0x8202
    ONOFF_SET_UNACK = 0x8203
    ONOFF_STATUS = 0x8204
    # Light Lightness
    LIGHTNESS_GET = 0x824B
    LIGHTNESS_SET = 0x824C
    LIGHTNESS_SET_UNACK = 0x824D
    LIGHTNESS_STATUS = 0x824E
    # Light HSL
    HSL_GET = 0x826D
    HSL_SET = 0x8276
    HSL_SET_UNACK = 0x8277
    HSL_STATUS = 0x8278


# Single-byte config states that the Sphere wants "set" after AppKey Add (get opcode, set opcode, status opcode)
CONFIG_ECHO_STATES: tuple[tuple[int, int, int], ...] = (
    (Op.BEACON_GET, Op.BEACON_SET, Op.BEACON_STATUS),
    (Op.DEFAULT_TTL_GET, Op.DEFAULT_TTL_SET, Op.DEFAULT_TTL_STATUS),
    (Op.GATT_PROXY_GET, Op.GATT_PROXY_SET, Op.GATT_PROXY_STATUS),
    (Op.NETWORK_TRANSMIT_GET, Op.NETWORK_TRANSMIT_SET, Op.NETWORK_TRANSMIT_STATUS),
)


def appkey_add(net_key_index: int, app_key_index: int, app_key: bytes) -> bytes:
    packed = (net_key_index & 0xFFF) | ((app_key_index & 0xFFF) << 12)
    return access_message(Op.APPKEY_ADD, packed.to_bytes(3, "little") + app_key)


def model_sub_add(element: int, group: int, model_id: int) -> bytes:
    params = element.to_bytes(2, "little") + group.to_bytes(2, "little")
    params += model_id.to_bytes(4 if model_id > 0xFFFF else 2, "little")
    return access_message(Op.MODEL_SUB_ADD, params)


def onoff_set(on: bool, tid: int, ack: bool = True) -> bytes:
    return access_message(Op.ONOFF_SET if ack else Op.ONOFF_SET_UNACK, bytes([int(on), tid & 0xFF]))


def lightness_set(lightness: int, tid: int, ack: bool = True) -> bytes:
    op = Op.LIGHTNESS_SET if ack else Op.LIGHTNESS_SET_UNACK
    return access_message(op, lightness.to_bytes(2, "little") + bytes([tid & 0xFF]))


def hsl_set(lightness: int, hue: int, saturation: int, tid: int, ack: bool = True) -> bytes:
    op = Op.HSL_SET if ack else Op.HSL_SET_UNACK
    params = lightness.to_bytes(2, "little") + hue.to_bytes(2, "little") + saturation.to_bytes(2, "little")
    return access_message(op, params + bytes([tid & 0xFF]))


def attention_set(seconds: int) -> bytes:
    return access_message(Op.ATTENTION_SET, bytes([min(seconds, 255)]))


@dataclass(frozen=True)
class HslState:
    lightness: int
    hue: int
    saturation: int


def parse_onoff_status(params: bytes) -> bool:
    """Present on/off (target state is ignored)."""
    return bool(params[0])


def parse_lightness_status(params: bytes) -> int:
    return int.from_bytes(params[0:2], "little")


def parse_hsl_status(params: bytes) -> HslState:
    return HslState(
        int.from_bytes(params[0:2], "little"),
        int.from_bytes(params[2:4], "little"),
        int.from_bytes(params[4:6], "little"),
    )


@dataclass(frozen=True)
class AppKeyStatus:
    status: int
    net_key_index: int
    app_key_index: int


STATUS_SUCCESS = 0x00
STATUS_KEY_INDEX_ALREADY_STORED = 0x06


def parse_appkey_status(params: bytes) -> AppKeyStatus:
    packed = int.from_bytes(params[1:4], "little")
    return AppKeyStatus(params[0], packed & 0xFFF, packed >> 12)
