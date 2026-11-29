"""PB-GATT provisioner (Mesh Profile §5.4), No-OOB authentication, FIPS P-256 + CMAC-AES128."""

from __future__ import annotations

import asyncio
import os
from dataclasses import dataclass

from .crypto import ProvisioningSession, ccm_decrypt, ccm_encrypt, ecdh_secret, generate_p256_keypair
from .proxy import ProxyType

INVITE = 0x00
CAPABILITIES = 0x01
START = 0x02
PUBLIC_KEY = 0x03
CONFIRMATION = 0x05
RANDOM = 0x06
DATA = 0x07
COMPLETE = 0x08
FAILED = 0x09

FAILURE_REASONS = {
    0x01: "invalid PDU",
    0x02: "invalid format",
    0x03: "unexpected PDU",
    0x04: "confirmation failed",
    0x05: "out of resources",
    0x06: "decryption failed",
    0x07: "unexpected error",
    0x08: "cannot assign addresses",
}


class ProvisioningError(Exception):
    pass


@dataclass(frozen=True)
class Capabilities:
    raw: bytes  # 11 bytes, needed for ConfirmationInputs

    @property
    def num_elements(self) -> int:
        return self.raw[0]

    @property
    def algorithms(self) -> int:
        return int.from_bytes(self.raw[1:3], "big")

    @property
    def public_key_type(self) -> int:
        return self.raw[3]


@dataclass(frozen=True)
class ProvisioningResult:
    device_key: bytes
    unicast: int
    num_elements: int


def provisioning_data_plaintext(net_key: bytes, key_index: int, flags: int, iv_index: int, unicast: int) -> bytes:
    return (
        net_key
        + key_index.to_bytes(2, "big")
        + bytes([flags])
        + iv_index.to_bytes(4, "big")
        + unicast.to_bytes(2, "big")
    )


class Provisioner:
    """Drives one provisioning session over a connected PB-GATT bearer."""

    def __init__(self, send, *, step_timeout: float = 10.0) -> None:
        self._send = send
        self._timeout = step_timeout
        self._queue: asyncio.Queue[bytes] = asyncio.Queue()

    def handle_proxy_message(self, proxy_type: ProxyType, data: bytes) -> None:
        if proxy_type == ProxyType.PROVISIONING:
            self._queue.put_nowait(data)

    async def _exchange(self, pdu: bytes, expect: int) -> bytes:
        await self._send(ProxyType.PROVISIONING, pdu)
        return await self._receive(expect)

    async def _receive(self, expect: int) -> bytes:
        try:
            reply = await asyncio.wait_for(self._queue.get(), self._timeout)
        except TimeoutError as exc:
            raise ProvisioningError(f"timeout waiting for provisioning PDU 0x{expect:02X}") from exc
        if reply[:1] == bytes([FAILED]):
            reason = FAILURE_REASONS.get(reply[1] if len(reply) > 1 else 0, "unknown")
            raise ProvisioningError(f"device reported provisioning failure: {reason}")
        if reply[:1] != bytes([expect]):
            raise ProvisioningError(f"expected PDU 0x{expect:02X}, got {reply[:1].hex()}")
        return reply[1:]

    async def provision(
        self, *, net_key: bytes, key_index: int, iv_index: int, unicast: int, attention: int = 5
    ) -> ProvisioningResult:
        invite = bytes([attention])
        caps = Capabilities(await self._exchange(bytes([INVITE]) + invite, CAPABILITIES))
        if len(caps.raw) != 11:
            raise ProvisioningError("malformed capabilities")
        if caps.public_key_type & 0x01:
            raise ProvisioningError("device requires OOB public key (not supported)")

        start = bytes([0x00, 0x00, 0x00, 0x00, 0x00])  # P-256/CMAC, no OOB public key, no OOB auth
        await self._send(ProxyType.PROVISIONING, bytes([START]) + start)

        priv, our_pub = generate_p256_keypair()
        dev_pub = await self._exchange(bytes([PUBLIC_KEY]) + our_pub, PUBLIC_KEY)
        if len(dev_pub) != 64:
            raise ProvisioningError("malformed device public key")
        session = ProvisioningSession.create(ecdh_secret(priv, dev_pub), invite + caps.raw + start + our_pub + dev_pub)

        random_p = os.urandom(16)
        dev_confirmation = await self._exchange(bytes([CONFIRMATION]) + session.confirmation(random_p), CONFIRMATION)
        random_d = await self._exchange(bytes([RANDOM]) + random_p, RANDOM)
        if session.confirmation(random_d) != dev_confirmation:
            raise ProvisioningError("device confirmation mismatch")

        session_key, session_nonce, device_key = session.session_keys(random_p, random_d)
        plaintext = provisioning_data_plaintext(net_key, key_index, 0x00, iv_index, unicast)
        await self._exchange(bytes([DATA]) + ccm_encrypt(session_key, session_nonce, plaintext, 8), COMPLETE)
        return ProvisioningResult(device_key, unicast, caps.num_elements)


def decrypt_provisioning_data(session_key: bytes, session_nonce: bytes, data: bytes) -> bytes:
    """Device-side helper (used by tests)."""
    return ccm_decrypt(session_key, session_nonce, data, 8)
