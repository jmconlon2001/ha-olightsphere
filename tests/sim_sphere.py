"""A simulated Olight Sphere node used to exercise the client end to end without hardware."""

from __future__ import annotations

import asyncio
import itertools

from custom_components.olight_sphere.olight_mesh import tuya_vendor as tv
from custom_components.olight_sphere.olight_mesh.client import MeshClient
from custom_components.olight_sphere.olight_mesh.crypto import k4
from custom_components.olight_sphere.olight_mesh.models import Op, access_message, decode_opcode
from custom_components.olight_sphere.olight_mesh.network import (
    NetworkKeys,
    NonceType,
    decode_network_pdu,
    encode_network_pdu,
)
from custom_components.olight_sphere.olight_mesh.proxy import FilterType, ProxyConfigOpcode, ProxyType
from custom_components.olight_sphere.olight_mesh.transport import (
    Reassembler,
    decrypt_access,
    encrypt_access,
    lower_access_pdus,
    parse_lower,
    segment_ack_pdu,
)

COMPOSITION = bytes.fromhex(
    "00d0070002303569000300000004020000001000130713d0070400d0070500" + "".join("000001000010" for _ in range(5))
)


class FakeSphere:
    def __init__(self, net_keys: NetworkKeys, address: int, device_key: bytes, *, drop_first: set[int] | None = None):
        self.net_keys = net_keys
        self.address = address
        self.device_key = device_key
        self.app_key: bytes | None = None
        self.client: MeshClient | None = None
        self._seq = itertools.count(1)
        self._reassembler = Reassembler()
        self._drop_first = set(drop_first or ())
        self.received: list[tuple[int, bytes]] = []
        self.config = {Op.BEACON_SET: 1, Op.DEFAULT_TTL_SET: 8, Op.GATT_PROXY_SET: 1, Op.NETWORK_TRANSMIT_SET: 0x0C}
        self.config_sets: list[int] = []
        self.on = False
        self.lightness = 0x4000
        self.hsl = (0x4000, 0, 0)
        self.dps: dict[int, tuple[tv.DpType, int]] = {
            102: (tv.DpType.ENUM, 7),
            103: (tv.DpType.VALUE, 80),
            104: (tv.DpType.BOOL, 0),
            7: (tv.DpType.VALUE, 0),
        }
        self.filter_type: int | None = None
        self.muted = False  # simulate a Sphere that stopped answering

    # The client's send() goes here.
    async def receive(self, proxy_type: ProxyType, data: bytes) -> None:
        if self.muted:
            return
        if proxy_type == ProxyType.CONFIG:
            pdu = decode_network_pdu(self.net_keys, 0, data, nonce_type=NonceType.PROXY)
            if pdu and pdu.transport_pdu[0] == ProxyConfigOpcode.SET_FILTER_TYPE:
                self.filter_type = pdu.transport_pdu[1]
                reply = encode_network_pdu(
                    self.net_keys,
                    0,
                    ctl=True,
                    ttl=0,
                    seq=next(self._seq),
                    src=self.address,
                    dst=0,
                    transport_pdu=bytes([ProxyConfigOpcode.FILTER_STATUS, self.filter_type, 0, 0]),
                    nonce_type=NonceType.PROXY,
                )
                self._deliver(ProxyType.CONFIG, reply)
            return
        pdu = decode_network_pdu(self.net_keys, 0, data)
        if pdu is None or pdu.dst not in (self.address, 0xFFFF) or pdu.ctl:
            return
        lower = parse_lower(False, pdu.transport_pdu)
        if lower.segmented:
            if lower.seg_o in self._drop_first:
                self._drop_first.discard(lower.seg_o)
                return
            done, seq_zero, block = self._reassembler.add(pdu.src, pdu.seq, lower)
            if done is not None or lower.seg_o == lower.seg_n:
                self._send(pdu.src, ctl=True, transport=segment_ack_pdu(seq_zero, block))
            if done is None:
                return
            upper, seq_auth = done.payload, done.seq_auth
        else:
            upper, seq_auth = lower.payload, pdu.seq
        device = not lower.akf
        key = self.device_key if device else self.app_key
        if key is None or (lower.akf and lower.aid != k4(key)):
            return
        access = decrypt_access(
            key,
            device_key=device,
            szmic=lower.szmic,
            seq_auth=seq_auth,
            src=pdu.src,
            dst=pdu.dst,
            iv_index=0,
            upper=upper,
        )
        if access is None:
            return
        opcode, params = decode_opcode(access)
        self.received.append((opcode, params))
        self._handle(pdu.src, opcode, params, device)

    def _handle(self, src: int, opcode: int, params: bytes, device: bool) -> None:
        reply = None
        if opcode == Op.COMPOSITION_DATA_GET:
            reply = access_message(Op.COMPOSITION_DATA_STATUS, COMPOSITION)
        elif opcode == Op.APPKEY_ADD:
            self.app_key = params[3:19]
            reply = access_message(Op.APPKEY_STATUS, b"\x00" + params[:3])
        elif opcode in (Op.BEACON_GET, Op.DEFAULT_TTL_GET, Op.GATT_PROXY_GET, Op.NETWORK_TRANSMIT_GET):
            set_op = opcode + 1
            reply = access_message(opcode + 2, bytes([self.config[set_op]]))
        elif opcode in self.config:
            self.config[opcode] = params[0]
            self.config_sets.append(opcode)
            reply = access_message(opcode + 1, params[:1])
        elif opcode in (Op.ONOFF_GET, Op.ONOFF_SET):
            if opcode == Op.ONOFF_SET:
                self.on = bool(params[0])
            reply = access_message(Op.ONOFF_STATUS, bytes([int(self.on)]))
        elif opcode == Op.LIGHTNESS_SET:
            self.lightness = int.from_bytes(params[:2], "little")
            self.on = True
            reply = access_message(Op.LIGHTNESS_STATUS, params[:2])
        elif opcode == Op.LIGHTNESS_GET:
            reply = access_message(Op.LIGHTNESS_STATUS, self.lightness.to_bytes(2, "little"))
        elif opcode in (Op.HSL_SET, Op.HSL_GET):
            if opcode == Op.HSL_SET:
                self.hsl = tuple(int.from_bytes(params[i : i + 2], "little") for i in (0, 2, 4))
                self.on = True
            reply = access_message(Op.HSL_STATUS, b"".join(v.to_bytes(2, "little") for v in self.hsl))
        elif opcode == Op.ATTENTION_SET:
            reply = access_message(Op.ATTENTION_STATUS, params[:1])
        elif opcode == tv.OP_WRITE:
            if params[:1] == b"\x01" and len(params) > 1:
                for v in tv.parse_dps(params[1:])[0]:
                    self.dps[v.dp] = (v.type, int(v.value))
                reply = access_message(tv.OP_STATUS, params)
            else:
                reply = access_message(tv.OP_STATUS, b"\x01" + tv.encode_dp(102, tv.DpType.ENUM, self.dps[102][1]))
        elif opcode == tv.OP_READ:
            ids = params[2 : 2 + params[1]]
            body = b"".join(tv.encode_dp(d, *self.dps[d]) for d in ids if d in self.dps)
            reply = access_message(tv.OP_STATUS, b"\x01" + body)
        if reply is not None:
            self._send_access(src, reply, device)

    def _send_access(self, dst: int, access: bytes, device: bool) -> None:
        seq_auth = next(self._seq)
        key = self.device_key if device else self.app_key
        upper = encrypt_access(
            key, device_key=device, seq_auth=seq_auth, src=self.address, dst=dst, iv_index=0, access=access
        )
        pdus = lower_access_pdus(upper, akf=not device, aid=0 if device else k4(key), seq_zero=seq_auth)
        for i, lower in enumerate(pdus):
            self._send(dst, ctl=False, transport=lower, seq=seq_auth if i == 0 else None)

    def _send(self, dst: int, *, ctl: bool, transport: bytes, seq: int | None = None) -> None:
        pdu = encode_network_pdu(
            self.net_keys,
            0,
            ctl=ctl,
            ttl=5,
            seq=seq if seq is not None else next(self._seq),
            src=self.address,
            dst=dst,
            transport_pdu=transport,
        )
        self._deliver(ProxyType.NETWORK, pdu)

    def _deliver(self, proxy_type: ProxyType, pdu: bytes) -> None:
        assert self.client is not None
        asyncio.get_running_loop().call_soon(self.client.handle_proxy_message, proxy_type, pdu)


__all__ = ["FakeSphere", "FilterType"]
