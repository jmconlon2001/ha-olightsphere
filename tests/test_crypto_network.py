"""Sample data from Mesh Profile 1.0.1 §8 (8.1 toolbox, 8.2 keys, 8.3.1 message #1)."""

from custom_components.olight_sphere.olight_mesh.crypto import k1, k2, k3, k4, s1
from custom_components.olight_sphere.olight_mesh.network import (
    NetworkKeys,
    NonceType,
    decode_network_pdu,
    encode_network_pdu,
)

h = bytes.fromhex


def test_s1():
    assert s1("test") == h("b73cefbd641ef2ea598c2b6efb62f79c")


def test_k1():
    assert k1(
        h("3216d1509884b533248541792b877f98"),
        h("2ba14ffa0df84a2831938d57d276cab4"),
        h("5a09d60797eeb4478aada59db3352a0d"),
    ) == h("f6ed15a8934afbe7d83e8dcb57fcf5d7")


def test_k2():
    nid, enc, priv = k2(h("f7a2a44f8e8a8029064f173ddc1e2b00"), b"\x00")
    assert nid == 0x7F
    assert enc == h("9f589181a0f50de73c8070c7a6d27f46")
    assert priv == h("4c715bd4a64b938f99b453351653124f")


def test_k3():
    assert k3(h("f7a2a44f8e8a8029064f173ddc1e2b00")) == h("ff046958233db014")


def test_k4():
    assert k4(h("3216d1509884b533248541792b877f98")) == 0x38


NET_KEY = h("7dd7364cd842ad18c17c2b820c84c3d6")


def test_sample_network_keys():
    keys = NetworkKeys.from_net_key(NET_KEY)
    assert keys.nid == 0x68
    assert keys.encryption_key == h("0953fa93e7caac9638f58820220a398e")
    assert keys.privacy_key == h("8b84eedec100067d670971dd2aa700cf")
    assert keys.network_id == h("3ecaff672f673370")
    assert k4(h("63964771734fbd76e3b40519d1d94a48")) == 0x26


def test_sample_message_1():
    keys = NetworkKeys.from_net_key(NET_KEY)
    pdu = encode_network_pdu(
        keys,
        0x12345678,
        ctl=True,
        ttl=0,
        seq=1,
        src=0x1201,
        dst=0xFFFD,
        transport_pdu=h("034b50057e400000010000"),
    )
    assert pdu == h("68eca487516765b5e5bfdacbaf6cb7fb6bff871f035444ce83a670df")
    decoded = decode_network_pdu(keys, 0x12345678, pdu)
    assert decoded is not None
    assert (decoded.ctl, decoded.ttl, decoded.seq, decoded.src, decoded.dst) == (True, 0, 1, 0x1201, 0xFFFD)
    assert decoded.transport_pdu == h("034b50057e400000010000")


def test_roundtrip_access_and_proxy_nonce():
    keys = NetworkKeys.from_net_key(NET_KEY)
    for nonce_type, ctl in ((NonceType.NETWORK, False), (NonceType.PROXY, True)):
        pdu = encode_network_pdu(
            keys,
            0,
            ctl=ctl,
            ttl=5 if not ctl else 0,
            seq=0x123456,
            src=0x0001,
            dst=0x0002 if not ctl else 0,
            transport_pdu=b"\x26hello",
            nonce_type=nonce_type,
        )
        out = decode_network_pdu(keys, 0, pdu, nonce_type=nonce_type)
        assert out is not None and out.transport_pdu == b"\x26hello" and out.seq == 0x123456


def test_wrong_key_rejected():
    pdu = encode_network_pdu(
        NetworkKeys.from_net_key(NET_KEY), 0, ctl=False, ttl=5, seq=1, src=1, dst=2, transport_pdu=b"\x00abc"
    )
    other = NetworkKeys.from_net_key(bytes(16))
    assert decode_network_pdu(other, 0, pdu) is None
