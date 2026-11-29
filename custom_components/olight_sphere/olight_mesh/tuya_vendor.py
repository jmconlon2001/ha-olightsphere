"""Tuya vendor model (company 0x07D0) as used by the Olight Sphere.

Byte layouts come from Olight-app captures in tuya-ble-mesh issue #4. Anything marked
PROVISIONAL is inferred and must be confirmed on hardware (plan phase 3).
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import IntEnum

TUYA_COMPANY_ID = 0x07D0
OLIGHT_SPHERE_PRODUCT_ID = b"d0dpga0h"  # Sphere C (tuya-ble-mesh #4, tuya-local)
# Tuya product keys seen in Olight Sphere Device UUIDs (bytes 8..15). "tnlelbzb": user's Sphere, 2026-11-28.
OLIGHT_SPHERE_PRODUCT_IDS = frozenset({OLIGHT_SPHERE_PRODUCT_ID, b"tnlelbzb"})


def tuya_product_id(device_uuid: bytes) -> bytes | None:
    """Tuya SIG Mesh Device UUID = MAC(6) + 2 flag bytes + 8-char ASCII product key. Returns the key."""
    key = device_uuid[8:16]
    if len(key) == 8 and all(0x30 <= c <= 0x39 or 0x61 <= c <= 0x7A for c in key):
        return bytes(key)
    return None


def is_olight_sphere(device_uuid: bytes) -> bool:
    return tuya_product_id(device_uuid) in OLIGHT_SPHERE_PRODUCT_IDS


# Vendor opcodes in wire order (6-bit opcode | 0xC0, then company id little-endian D0 07)
OP_WRITE = 0xC9D007
OP_TIMESTAMP = 0xCAD007
OP_READ = 0xCCD007
OP_STATUS = 0xCDD007


class DpType(IntEnum):
    RAW = 0
    BOOL = 1
    VALUE = 2
    STRING = 3
    ENUM = 4
    BITMAP = 5


class Dp(IntEnum):
    COUNTDOWN = 7  # seconds, 0..86400, VALUE
    COUNTDOWN_REMAINING = 101  # VALUE; mirrors DP7 (seconds remaining), confirmed on hardware
    SCENE = 102  # ENUM, see SCENES; 7 = static colour / white
    BATTERY = 103  # percent, VALUE
    SLEEP = 104  # BOOL
    UNKNOWN_105 = 105  # BOOL, reported False; purpose unknown


# DPs the Olight app reads on connect, in the app's order.
APP_READ_DPS = (33, 101, 102, 103, 37, 104, 38, 105, 7, 106, 107)

SCENE_STATIC = 7

SCENES: dict[int, str] = {
    0: "Fireplace",
    1: "Colorful",
    2: "Aurora",
    3: "Fireworks",
    4: "Fountain",
    6: "Spiral",
    8: "Red lightning",
    9: "Confetti",
    10: "Butterflies",
    11: "Flow",
    12: "Gradient",
    13: "Carousel",
    15: "Magic ball",
    16: "Lilac",
    17: "Sunset",
    18: "Vibrant",
    20: "Red light",
    21: "Blue sky",
    24: "Harvest",
    25: "Ghost fire",
    26: "Zombie",
    28: "Purple ghost",
    29: "Christmas",
    30: "Candy cane",
    31: "Snow",
}
SCENE_BY_NAME = {name: value for value, name in SCENES.items()}

_FIXED_SIZES = {DpType.BOOL: 1, DpType.ENUM: 1, DpType.VALUE: 4}


@dataclass(frozen=True)
class DpValue:
    dp: int
    type: DpType
    value: int | bool | bytes


def encode_dp(dp: int, dp_type: DpType, value: int | bool | bytes) -> bytes:
    if dp_type in _FIXED_SIZES:
        return bytes([dp, dp_type]) + int(value).to_bytes(_FIXED_SIZES[dp_type], "big")
    # PROVISIONAL: assume variable-length types carry a 1-byte length prefix.
    data = value if isinstance(value, bytes) else str(value).encode()
    return bytes([dp, dp_type, len(data)]) + data


def write_payload(*dps: tuple[int, DpType, int | bool | bytes]) -> bytes:
    """Parameters for OP_WRITE: 0x01 then one or more DP records. e.g. 01 66 04 07."""
    return b"\x01" + b"".join(encode_dp(*d) for d in dps)


def work_mode_payload(colour: bool) -> bytes:
    """Parameters for OP_WRITE that switch white (00) / colour-scene (01) mode, as sent by the app."""
    return b"\x01" if colour else b"\x00"


def read_payload(dps: tuple[int, ...] = APP_READ_DPS) -> bytes:
    """Parameters for OP_READ: 0x01, count, DP ids."""
    return bytes([0x01, len(dps)]) + bytes(dps)


def parse_dps(data: bytes) -> tuple[list[DpValue], bytes]:
    """Parse consecutive DP records. Returns (values, unparsed remainder)."""
    out: list[DpValue] = []
    i = 0
    while i + 2 <= len(data):
        dp, raw_type = data[i], data[i + 1]
        try:
            dp_type = DpType(raw_type)
        except ValueError:
            break
        if dp_type in _FIXED_SIZES:
            size = _FIXED_SIZES[dp_type]
            if i + 2 + size > len(data):
                break
            raw = int.from_bytes(data[i + 2 : i + 2 + size], "big")
            value: int | bool | bytes = bool(raw) if dp_type == DpType.BOOL else raw
            i += 2 + size
        else:  # PROVISIONAL length-prefixed
            if i + 3 > len(data) or i + 3 + data[i + 2] > len(data):
                break
            size = data[i + 2]
            value = bytes(data[i + 3 : i + 3 + size])
            i += 3 + size
        out.append(DpValue(dp, dp_type, value))
    return out, bytes(data[i:])


def parse_status(params: bytes) -> tuple[list[DpValue], bytes]:
    """Parse OP_STATUS parameters: 0x01 then DP records (confirmed on hardware, one DP per status).

    A DP read is answered with one status per DP over ~2 s, e.g. 01 66 04 03 (scene 3),
    01 67 02 00000064 (battery 100). The lamp also broadcasts OP_TIMESTAMP "8b01" bursts to
    0xFFFF after a read, presumably requesting a time sync (reply format not yet known).
    """
    if params[:1] == b"\x01":
        values, rest = parse_dps(params[1:])
        if values and not rest:
            return values, rest
    return parse_dps(params)


# --- Brightness mapping -----------------------------------------------------------------------
# The lamp's visible range is roughly 3%..84% of Light Lightness (ebw44/olight-mesh).
LIGHTNESS_MIN = round(0.03 * 0xFFFF)
LIGHTNESS_MAX = round(0.84 * 0xFFFF)


def brightness_to_lightness(brightness: int) -> int:
    """HA brightness 1..255 -> mesh lightness."""
    brightness = max(1, min(255, brightness))
    return LIGHTNESS_MIN + round((brightness - 1) * (LIGHTNESS_MAX - LIGHTNESS_MIN) / 254)


def lightness_to_brightness(lightness: int) -> int:
    if lightness <= LIGHTNESS_MIN:
        return 1
    if lightness >= LIGHTNESS_MAX:
        return 255
    return 1 + round((lightness - LIGHTNESS_MIN) * 254 / (LIGHTNESS_MAX - LIGHTNESS_MIN))
