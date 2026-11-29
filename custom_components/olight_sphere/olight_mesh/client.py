"""Async mesh client: sends/receives access messages through a GATT proxy bearer.

The bearer is abstract: the client calls ``send(proxy_type, message)`` with a complete proxy
message (the bearer does proxy-PDU SAR), and the bearer calls ``handle_proxy_message`` for each
complete message it receives. This keeps the client independent of bleak and Home Assistant.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

from .crypto import k4
from .models import decode_opcode
from .network import NetworkKeys, NonceType, decode_network_pdu, encode_network_pdu, is_unicast
from .proxy import ProxyConfigOpcode, ProxyType
from .transport import (
    CTL_SEGMENT_ACK,
    SEQ_ZERO_MASK,
    Reassembled,
    Reassembler,
    all_acked,
    decrypt_access,
    encrypt_access,
    lower_access_pdus,
    parse_lower,
    parse_segment_ack,
    segment_ack_pdu,
)

_LOGGER = logging.getLogger(__name__)

SendFn = Callable[[ProxyType, bytes], Awaitable[None]]
Listener = Callable[[int, int, int, bytes], None]  # (src, dst, opcode, params)

PROXY_CONFIG_SRC_KEY = -1  # pseudo source for pending proxy-config responses


class MeshTimeout(TimeoutError):
    """No response / acknowledgement from the mesh."""


@dataclass
class _Pending:
    src: int | None
    opcodes: frozenset[int]
    future: asyncio.Future[tuple[int, bytes]]


@dataclass
class _SegTx:
    dst: int
    seg_n: int
    acked: int = 0
    event: asyncio.Event = field(default_factory=asyncio.Event)
    cancelled: bool = False


class MeshClient:
    def __init__(
        self,
        *,
        net_keys: NetworkKeys,
        app_key: bytes,
        iv_index: int,
        address: int,
        seq_source: Callable[[], int],
        send: SendFn,
        default_ttl: int = 7,
        seg_retry_interval: float = 0.6,
        seg_retries: int = 4,
        ack_delay: float = 0.15,
    ) -> None:
        self.net_keys = net_keys
        self.app_key = app_key
        self.aid = k4(app_key)
        self.iv_index = iv_index
        self.address = address
        self.device_keys: dict[int, bytes] = {}
        self._seq = seq_source
        self._send = send
        self._ttl = default_ttl
        self._seg_retry_interval = seg_retry_interval
        self._seg_retries = seg_retries
        self._ack_delay = ack_delay
        self._tid = 0
        self._replay: dict[int, tuple[int, int]] = {}
        self._pending: list[_Pending] = []
        self._seg_tx: dict[int, _SegTx] = {}
        self._reassembler = Reassembler()
        self._ack_timers: dict[tuple[int, int], asyncio.TimerHandle] = {}
        self._listeners: list[Listener] = []
        self._tasks: set[asyncio.Task] = set()

    # ---------------------------------------------------------------- public API

    def next_tid(self) -> int:
        self._tid = (self._tid + 1) & 0xFF
        return self._tid

    def forget_replay(self, address: int, count: int = 1) -> None:
        """Drop replay-protection state for addresses being (re)assigned to a newly provisioned node."""
        for addr in range(address, address + count):
            self._replay.pop(addr, None)

    def add_listener(self, listener: Listener) -> Callable[[], None]:
        self._listeners.append(listener)
        return lambda: self._listeners.remove(listener)

    async def send_access(self, dst: int, access: bytes, *, device_key: bool = False, ttl: int | None = None) -> None:
        """Send an access message, segmenting and waiting for segment ACKs when needed."""
        ttl = self._ttl if ttl is None else ttl
        key = self.device_keys[dst] if device_key else self.app_key
        seq_auth = self._seq()
        upper = encrypt_access(
            key,
            device_key=device_key,
            seq_auth=seq_auth,
            src=self.address,
            dst=dst,
            iv_index=self.iv_index,
            access=access,
        )
        pdus = lower_access_pdus(upper, akf=not device_key, aid=0 if device_key else self.aid, seq_zero=seq_auth)
        if len(pdus) == 1:
            await self._send_network(ctl=False, ttl=ttl, seq=seq_auth, dst=dst, transport=pdus[0])
            return
        await self._send_segmented(dst, ttl, seq_auth, pdus)

    async def request(
        self,
        dst: int,
        access: bytes,
        response_opcode: int | frozenset[int],
        *,
        device_key: bool = False,
        timeout: float = 4.0,
        attempts: int = 1,
    ) -> bytes:
        """Send a message and wait for a response with the given opcode from dst. Returns params."""
        opcodes = frozenset([response_opcode]) if isinstance(response_opcode, int) else response_opcode
        src = dst if is_unicast(dst) else None
        last_exc: Exception | None = None
        for _ in range(attempts):
            pending = _Pending(src, opcodes, asyncio.get_running_loop().create_future())
            self._pending.append(pending)
            try:
                await self.send_access(dst, access, device_key=device_key)
                _, params = await asyncio.wait_for(pending.future, timeout)
                return params
            except (TimeoutError, MeshTimeout) as exc:
                last_exc = exc
            finally:
                if pending in self._pending:
                    self._pending.remove(pending)
        raise MeshTimeout(f"no response 0x{min(opcodes):X} from 0x{dst:04X}") from last_exc

    async def send_proxy_config(
        self, message: bytes, *, expect_status: bool = True, timeout: float = 3.0
    ) -> bytes | None:
        pending = None
        if expect_status:
            pending = _Pending(
                PROXY_CONFIG_SRC_KEY,
                frozenset([ProxyConfigOpcode.FILTER_STATUS]),
                asyncio.get_running_loop().create_future(),
            )
            self._pending.append(pending)
        try:
            pdu = encode_network_pdu(
                self.net_keys,
                self.iv_index,
                ctl=True,
                ttl=0,
                seq=self._seq(),
                src=self.address,
                dst=0x0000,
                transport_pdu=message,
                nonce_type=NonceType.PROXY,
            )
            await self._send(ProxyType.CONFIG, pdu)
            if pending is None:
                return None
            _, params = await asyncio.wait_for(pending.future, timeout)
            return params
        finally:
            if pending is not None and pending in self._pending:
                self._pending.remove(pending)

    def handle_proxy_message(self, proxy_type: ProxyType, data: bytes) -> None:
        """Entry point for every complete message received from the proxy."""
        if proxy_type == ProxyType.NETWORK:
            self._on_network(data)
        elif proxy_type == ProxyType.CONFIG:
            pdu = decode_network_pdu(self.net_keys, self.iv_index, data, nonce_type=NonceType.PROXY)
            if pdu and pdu.transport_pdu:
                self._dispatch(PROXY_CONFIG_SRC_KEY, 0, pdu.transport_pdu[0], pdu.transport_pdu[1:], notify=False)
        # Beacons (IV index updates) are ignored for now: HA owns the network and stays on IV index 0.

    # ---------------------------------------------------------------- sending internals

    async def _send_network(self, *, ctl: bool, ttl: int, seq: int, dst: int, transport: bytes) -> None:
        pdu = encode_network_pdu(
            self.net_keys, self.iv_index, ctl=ctl, ttl=ttl, seq=seq, src=self.address, dst=dst, transport_pdu=transport
        )
        await self._send(ProxyType.NETWORK, pdu)

    async def _send_segmented(self, dst: int, ttl: int, seq_auth: int, pdus: list[bytes]) -> None:
        seq_zero = seq_auth & SEQ_ZERO_MASK
        seg_n = len(pdus) - 1
        if not is_unicast(dst):  # no ACKs for group destinations: send twice
            for round_ in range(2):
                for i, pdu in enumerate(pdus):
                    seq = seq_auth if (round_ == 0 and i == 0) else self._seq()
                    await self._send_network(ctl=False, ttl=ttl, seq=seq, dst=dst, transport=pdu)
            return
        tx = self._seg_tx[seq_zero] = _SegTx(dst, seg_n)
        try:
            first = True
            for _ in range(self._seg_retries + 1):
                for i, pdu in enumerate(pdus):
                    if tx.acked & (1 << i):
                        continue
                    seq = seq_auth if first and i == 0 else self._seq()
                    await self._send_network(ctl=False, ttl=ttl, seq=seq, dst=dst, transport=pdu)
                first = False
                tx.event.clear()
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(tx.event.wait(), self._seg_retry_interval)
                if tx.cancelled:
                    raise MeshTimeout(f"segmented message to 0x{dst:04X} cancelled by receiver")
                if tx.acked == all_acked(seg_n):
                    return
            raise MeshTimeout(f"segmented message to 0x{dst:04X} not acknowledged (ack=0x{tx.acked:X})")
        finally:
            self._seg_tx.pop(seq_zero, None)

    # ---------------------------------------------------------------- receiving internals

    def _on_network(self, data: bytes) -> None:
        pdu = decode_network_pdu(self.net_keys, self.iv_index, data)
        if pdu is None or pdu.src == self.address:
            return
        last = self._replay.get(pdu.src)
        if last is not None and (pdu.iv_index, pdu.seq) <= last:
            return
        self._replay[pdu.src] = (pdu.iv_index, pdu.seq)
        lower = parse_lower(pdu.ctl, pdu.transport_pdu)
        if lower is None:
            return
        if pdu.ctl:
            if not lower.segmented and lower.opcode == CTL_SEGMENT_ACK:
                ack = parse_segment_ack(lower.payload)
                tx = self._seg_tx.get(ack.seq_zero) if ack else None
                if ack and tx and tx.dst == pdu.src:
                    if ack.block_ack == 0:
                        tx.cancelled = True
                    tx.acked |= ack.block_ack
                    tx.event.set()
            return
        if not lower.segmented:
            self._on_upper(pdu.src, pdu.dst, pdu.seq, lower.akf, lower.aid, False, lower.payload)
            return
        done, seq_zero, block_ack = self._reassembler.add(pdu.src, pdu.seq, lower)
        if pdu.dst == self.address:
            self._schedule_ack(pdu.src, seq_zero, block_ack, immediate=done is not None)
        if done is not None:
            self._on_reassembled(pdu.dst, done)

    def _on_reassembled(self, dst: int, msg: Reassembled) -> None:
        self._on_upper(msg.src, dst, msg.seq_auth, msg.lower.akf, msg.lower.aid, msg.lower.szmic, msg.payload)

    def _on_upper(self, src: int, dst: int, seq_auth: int, akf: bool, aid: int, szmic: bool, upper: bytes) -> None:
        if akf:
            if aid != self.aid:
                return
            key, device_key = self.app_key, False
        else:
            key, device_key = self.device_keys.get(src), True
            if key is None:
                return
        access = decrypt_access(
            key,
            device_key=device_key,
            szmic=szmic,
            seq_auth=seq_auth,
            src=src,
            dst=dst,
            iv_index=self.iv_index,
            upper=upper,
        )
        if access is None:
            return
        try:
            opcode, params = decode_opcode(access)
        except ValueError:
            return
        self._dispatch(src, dst, opcode, params)

    def _dispatch(self, src: int, dst: int, opcode: int, params: bytes, notify: bool = True) -> None:
        for pending in list(self._pending):
            if pending.future.done() or opcode not in pending.opcodes:
                continue
            if pending.src is not None and pending.src != src:
                continue
            pending.future.set_result((src, params))
            self._pending.remove(pending)
        if notify:
            for listener in list(self._listeners):
                try:
                    listener(src, dst, opcode, params)
                except Exception:  # noqa: BLE001 - a bad listener must not break the receive path
                    _LOGGER.exception("mesh listener failed")

    async def _send_ack(self, src: int, seq_zero: int, block_ack: int) -> None:
        """Segment ACKs are best effort: the sender retransmits if one is lost."""
        try:
            await self._send_network(
                ctl=True, ttl=self._ttl, seq=self._seq(), dst=src, transport=segment_ack_pdu(seq_zero, block_ack)
            )
        except Exception as err:  # noqa: BLE001 - e.g. link dropped; never leave an unretrieved task exception
            _LOGGER.debug("Segment ACK to 0x%04X not sent: %s", src, err)

    def close(self) -> None:
        """Cancel pending ACK timers, ACK tasks and waiting requests (on unload)."""
        for timer in self._ack_timers.values():
            timer.cancel()
        self._ack_timers.clear()
        for task in list(self._tasks):
            task.cancel()
        for pending in self._pending:
            if not pending.future.done():
                pending.future.cancel()
        self._pending.clear()

    def _schedule_ack(self, src: int, seq_zero: int, block_ack: int, *, immediate: bool) -> None:
        key = (src, seq_zero)
        if (timer := self._ack_timers.pop(key, None)) is not None:
            timer.cancel()

        def fire() -> None:
            self._ack_timers.pop(key, None)
            task = asyncio.get_running_loop().create_task(self._send_ack(src, seq_zero, block_ack))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)

        loop = asyncio.get_running_loop()
        if immediate:
            fire()
        else:
            self._ack_timers[key] = loop.call_later(self._ack_delay, fire)
