"""Bluetooth Mesh security toolbox (Mesh Profile 1.0.1 §3.8.2) and provisioning crypto (§5.4.2)."""

from __future__ import annotations

from dataclasses import dataclass

from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.ciphers.aead import AESCCM
from cryptography.hazmat.primitives.cmac import CMAC

ZERO16 = bytes(16)


def _b(value: bytes | str) -> bytes:
    return value.encode() if isinstance(value, str) else value


def xor(a: bytes, b: bytes) -> bytes:
    return bytes(x ^ y for x, y in zip(a, b, strict=False))


def aes_ecb(key: bytes, block: bytes) -> bytes:
    enc = Cipher(algorithms.AES(key), modes.ECB()).encryptor()
    return enc.update(block) + enc.finalize()


def aes_cmac(key: bytes, data: bytes) -> bytes:
    mac = CMAC(algorithms.AES(key))
    mac.update(data)
    return mac.finalize()


def ccm_encrypt(key: bytes, nonce: bytes, plaintext: bytes, mic_len: int, aad: bytes | None = None) -> bytes:
    """Return ciphertext || MIC."""
    return AESCCM(key, tag_length=mic_len).encrypt(nonce, plaintext, aad)


def ccm_decrypt(key: bytes, nonce: bytes, ciphertext: bytes, mic_len: int, aad: bytes | None = None) -> bytes:
    """Decrypt ciphertext || MIC. Raises cryptography.exceptions.InvalidTag on failure."""
    return AESCCM(key, tag_length=mic_len).decrypt(nonce, ciphertext, aad)


def s1(m: bytes | str) -> bytes:
    return aes_cmac(ZERO16, _b(m))


def k1(n: bytes, salt: bytes, p: bytes | str) -> bytes:
    return aes_cmac(aes_cmac(salt, n), _b(p))


def k2(n: bytes, p: bytes = b"\x00") -> tuple[int, bytes, bytes]:
    """Return (NID, EncryptionKey, PrivacyKey)."""
    t = aes_cmac(s1("smk2"), n)
    t1 = aes_cmac(t, p + b"\x01")
    t2 = aes_cmac(t, t1 + p + b"\x02")
    t3 = aes_cmac(t, t2 + p + b"\x03")
    return t1[15] & 0x7F, t2, t3


def k3(n: bytes) -> bytes:
    """Network ID (8 bytes)."""
    t = aes_cmac(s1("smk3"), n)
    return aes_cmac(t, b"id64\x01")[8:]


def k4(n: bytes) -> int:
    """Application key identifier (AID, 6 bits)."""
    t = aes_cmac(s1("smk4"), n)
    return aes_cmac(t, b"id6\x01")[15] & 0x3F


def identity_key(net_key: bytes) -> bytes:
    return k1(net_key, s1("nkik"), b"id128\x01")


def beacon_key(net_key: bytes) -> bytes:
    return k1(net_key, s1("nkbk"), b"id128\x01")


# --- Provisioning (FIPS P-256, CMAC-AES128 algorithm, No OOB) ---------------------------------


def generate_p256_keypair() -> tuple[ec.EllipticCurvePrivateKey, bytes]:
    """Return (private key, 64-byte raw public key X||Y)."""
    priv = ec.generate_private_key(ec.SECP256R1())
    return priv, public_key_bytes(priv)


def public_key_bytes(priv: ec.EllipticCurvePrivateKey) -> bytes:
    nums = priv.public_key().public_numbers()
    return nums.x.to_bytes(32, "big") + nums.y.to_bytes(32, "big")


def ecdh_secret(priv: ec.EllipticCurvePrivateKey, peer_public: bytes) -> bytes:
    if len(peer_public) != 64:
        raise ValueError("peer public key must be 64 bytes")
    peer = ec.EllipticCurvePublicNumbers(
        int.from_bytes(peer_public[:32], "big"),
        int.from_bytes(peer_public[32:], "big"),
        ec.SECP256R1(),
    ).public_key()
    return priv.exchange(ec.ECDH(), peer)


@dataclass(frozen=True)
class ProvisioningSession:
    confirmation_salt: bytes
    confirmation_key: bytes
    ecdh: bytes

    @classmethod
    def create(cls, ecdh: bytes, confirmation_inputs: bytes) -> ProvisioningSession:
        salt = s1(confirmation_inputs)
        return cls(salt, k1(ecdh, salt, "prck"), ecdh)

    def confirmation(self, random: bytes, auth_value: bytes = ZERO16) -> bytes:
        return aes_cmac(self.confirmation_key, random + auth_value)

    def session_keys(self, random_provisioner: bytes, random_device: bytes) -> tuple[bytes, bytes, bytes]:
        """Return (SessionKey, SessionNonce(13), DeviceKey)."""
        prov_salt = s1(self.confirmation_salt + random_provisioner + random_device)
        session_key = k1(self.ecdh, prov_salt, "prsk")
        session_nonce = k1(self.ecdh, prov_salt, "prsn")[3:]
        device_key = k1(self.ecdh, prov_salt, "prdk")
        return session_key, session_nonce, device_key
