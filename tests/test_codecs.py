"""Opcode, proxy SAR, lower transport and Tuya DP codecs."""

from custom_components.olight_sphere.olight_mesh import tuya_vendor as tv
from custom_components.olight_sphere.olight_mesh.models import (
    Op,
    access_message,
    appkey_add,
    decode_opcode,
    hsl_set,
)
from custom_components.olight_sphere.olight_mesh.proxy import ProxyReassembler, ProxyType, segment_proxy_pdu
from custom_components.olight_sphere.olight_mesh.sphere import Mode, SphereState, parse_composition
from custom_components.olight_sphere.olight_mesh.transport import (
    Reassembler,
    lower_access_pdus,
    parse_lower,
    parse_segment_ack,
    segment_ack_pdu,
    seq_auth_from,
)

h = bytes.fromhex


def test_opcodes():
    assert access_message(Op.APPKEY_ADD) == b"\x00"
    assert access_message(Op.ONOFF_SET, b"\x01\x05") == h("82020105")
    assert access_message(tv.OP_WRITE, b"\x00") == h("c9d00700")
    assert decode_opcode(h("c9d00701660407")) == (tv.OP_WRITE, h("01660407"))
    assert decode_opcode(h("8278aabb")) == (Op.HSL_STATUS, h("aabb"))
    assert decode_opcode(h("02ff")) == (Op.COMPOSITION_DATA_STATUS, h("ff"))


def test_appkey_add_is_segmented_into_two():
    msg = appkey_add(0, 0, bytes(range(16)))
    assert msg[:4] == h("00000000") and len(msg) == 20
    pdus = lower_access_pdus(msg + bytes(4), akf=False, aid=0, seq_zero=5)
    assert len(pdus) == 2 and all(p[0] & 0x80 for p in pdus)


def test_hsl_set_layout():
    assert hsl_set(0x1234, 0x5678, 0x9ABC, 7) == h("8276") + h("34127856bc9a07")


# --- Tuya vendor bytes captured from the Olight app (tuya-ble-mesh issue #4) -------------------


def test_tuya_scene_write_matches_capture():
    payload = tv.write_payload((tv.Dp.SCENE, tv.DpType.ENUM, 7))
    assert access_message(tv.OP_WRITE, payload) == h("c9d00701660407")


def test_tuya_work_modes_match_capture():
    assert access_message(tv.OP_WRITE, tv.work_mode_payload(False)) == h("c9d00700")
    assert access_message(tv.OP_WRITE, tv.work_mode_payload(True)) == h("c9d00701")


def test_tuya_read_matches_capture():
    assert access_message(tv.OP_READ, tv.read_payload()) == h("ccd007010b2165666725682669076a6b")


def test_tuya_parse_status():
    params = h("01660405670200000064680100")
    values, rest = tv.parse_status(params)
    assert rest == b""
    assert {v.dp: v.value for v in values} == {102: 5, 103: 100, 104: False}


def test_state_tracks_mode_and_dps():
    state = SphereState()
    state.apply(tv.OP_STATUS, h("01660403"))
    assert state.mode == Mode.SCENE and state.scene == 3
    state.apply(tv.OP_STATUS, h("01660407"))
    assert state.mode == Mode.COLOUR
    state.apply(tv.OP_STATUS, h("0167020000002a"))
    assert state.battery == 42


def test_brightness_mapping_monotonic_and_bounded():
    values = [tv.brightness_to_lightness(b) for b in range(1, 256)]
    assert values == sorted(values)
    assert values[0] == tv.LIGHTNESS_MIN and values[-1] == tv.LIGHTNESS_MAX
    assert all(tv.lightness_to_brightness(tv.brightness_to_lightness(b)) == b for b in range(1, 256))


# --- Proxy SAR ---------------------------------------------------------------------------------


def test_proxy_sar_roundtrip():
    data = bytes(range(70))  # e.g. provisioning public key PDU
    pdus = segment_proxy_pdu(ProxyType.PROVISIONING, data, max_len=20)
    assert len(pdus) == 4 and pdus[0][0] >> 6 == 1 and pdus[-1][0] >> 6 == 3
    r = ProxyReassembler()
    results = [r.feed(p) for p in pdus]
    assert results[:-1] == [None] * 3
    assert results[-1] == (ProxyType.PROVISIONING, data)
    assert r.feed(segment_proxy_pdu(ProxyType.NETWORK, b"abc")[0]) == (ProxyType.NETWORK, b"abc")


# --- Lower transport ---------------------------------------------------------------------------


def test_segment_roundtrip_out_of_order():
    upper = bytes(range(30))
    pdus = lower_access_pdus(upper, akf=True, aid=0x26, seq_zero=0x1234 & 0x1FFF)
    assert len(pdus) == 3
    r = Reassembler()
    seqs = [0x1234, 0x1235, 0x1236]
    order = [2, 0, 1]
    done = None
    for i in order:
        seg = parse_lower(False, pdus[i])
        assert seg.akf and seg.aid == 0x26 and seg.seg_n == 2 and seg.seg_o == i
        done, _, ack = r.add(0x0005, seqs[i], seg)
    assert done is not None and done.payload == upper and done.seq_auth == 0x1234 and ack == 0b111


def test_segment_ack_codec():
    pdu = segment_ack_pdu(0x0ABC, 0b101)
    lower = parse_lower(True, pdu)
    assert lower.opcode == 0 and not lower.segmented
    ack = parse_segment_ack(lower.payload)
    assert (ack.seq_zero, ack.block_ack, ack.obo) == (0x0ABC, 0b101, False)


def test_seq_auth_wraps():
    assert seq_auth_from(0x2005, 0x1FFE) == 0x1FFE
    assert seq_auth_from(0x0010, 0x000F) == 0x000F


def test_parse_composition_sphere_like():
    # CID 07D0, PID 0200, VID 3530, CRPL 0069, features 0003; elem0: 2 SIG + 1 vendor; elem1: 1 SIG
    params = h("00d00700023035690003000000020100000010d0070400000001000010")
    comp = parse_composition(params)
    assert comp.cid == 0x07D0 and comp.pid == 0x0200 and len(comp.elements) == 2
    assert comp.elements[0].vendor_models == (0x000407D0,)
    assert comp.elements[1].sig_models == (0x1000,)


def test_sphere_uuid_detection():
    users_sphere = bytes.fromhex("1122334455665014746e6c656c627a62")
    sphere_c = bytes.fromhex("dc23520511e250146430647067613068")
    assert tv.tuya_product_id(users_sphere) == b"tnlelbzb" and tv.is_olight_sphere(users_sphere)
    assert tv.is_olight_sphere(sphere_c)
    assert tv.tuya_product_id(bytes(16)) is None
