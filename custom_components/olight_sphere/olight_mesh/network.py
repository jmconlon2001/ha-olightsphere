"""Network layer (Mesh Profile §3.4): network PDU encryption, obfuscation, nonces."""

from __future__ import annotations

from dataclasses import dataclass
from enum import IntEnum

from cryptography.exceptions import InvalidTag

from .crypto import aes_ecb, ccm_decrypt, ccm_encrypt, k2, k3, xor

UNASSIGNED = 0x0000
ALL_PROXIES = 0xFFFC
ALL_FRIENDS = 0xFFFD
ALL_RELAYS = 0xFFFE
ALL_NODES = 0xFFFF


def is_unicast(addr: int) -> bool:
    return 0x0001 <= addr <= 0x7FFF


def is_group(addr: int) -> bool:
    return 0xC000 <= addr <= 0xFFFF


class NonceType(IntEnum):
    NETWORK = 0x00
    APPLICATION = 0x01
    DEVICE = 0x02
    PROXY = 0x03


@dataclass(frozen=True)
class NetworkKeys:
    net_key: bytes
    nid: int
    encryption_key: bytes
    privacy_key: bytes
    network_id: bytes

    @classmethod
    def from_net_key(cls, net_key: bytes) -> NetworkKeys:
        nid, enc, priv = k2(net_key)
        return cls(net_key, nid, enc, priv, k3(net_key))


@dataclass(frozen=True)
class NetworkPdu:
    iv_index: int
    ctl: bool
    ttl: int
    seq: int
    src: int
    dst: int
    transport_pdu: bytes


def network_nonce(nonce_type: NonceType, ctl: bool, ttl: int, seq: int, src: int, iv_index: int) -> bytes:
    second = 0 if nonce_type == NonceType.PROXY else int(ctl) << 7 | ttl & 127
    return (
        bytes([nonce_type, second])
        + seq.to_bytes(3, "big")
        + src.to_bytes(2, "big")
        + b"\x00\x00"
        + iv_index.to_bytes(4, "big")
    )


def _pecb(keys: NetworkKeys, iv_index: int, privacy_random: bytes) -> bytes:
    return aes_ecb(keys.privacy_key, bytes(5) + iv_index.to_bytes(4, "big") + privacy_random)


def encode_network_pdu(
    keys: NetworkKeys,
    iv_index: int,
    *,
    ctl: bool,
    ttl: int,
    seq: int,
    src: int,
    dst: int,
    transport_pdu: bytes,
    nonce_type: NonceType = NonceType.NETWORK,
) -> bytes:
    mic_len = 8 if ctl else 4
    nonce = network_nonce(nonce_type, ctl, ttl, seq, src, iv_index)
    enc = ccm_encrypt(keys.encryption_key, nonce, dst.to_bytes(2, "big") + transport_pdu, mic_len)
    header = bytes([(int(ctl) << 7) | (ttl & 0x7F)]) + seq.to_bytes(3, "big") + src.to_bytes(2, "big")
    obfuscated = xor(header, _pecb(keys, iv_index, enc[:7]))
    return bytes([((iv_index & 1) << 7) | keys.nid]) + obfuscated + enc


def decode_network_pdu(
    keys: NetworkKeys,
    iv_index: int,
    data: bytes,
    *,
    nonce_type: NonceType = NonceType.NETWORK,
) -> NetworkPdu | None:
    """Decrypt a network PDU. Returns None if it is not for this network or fails authentication."""
    if len(data) < 14 or (data[0] & 0x7F) != keys.nid:
        return None
    ivi = data[0] >> 7
    iv = iv_index if (iv_index & 1) == ivi else iv_index - 1
    if iv < 0:
        return None
    enc = data[7:]
    header = xor(data[1:7], _pecb(keys, iv, enc[:7]))
    ctl = bool(header[0] >> 7)
    ttl = header[0] & 0x7F
    seq = int.from_bytes(header[1:4], "big")
    src = int.from_bytes(header[4:6], "big")
    mic_len = 8 if ctl else 4
    if len(enc) < 2 + mic_len + 1:
        return None
    nonce = network_nonce(nonce_type, ctl, ttl, seq, src, iv)
    try:
        plain = ccm_decrypt(keys.encryption_key, nonce, enc, mic_len)
    except InvalidTag:
        return None
    return NetworkPdu(iv, ctl, ttl, seq, src, int.from_bytes(plain[:2], "big"), plain[2:])
