"""Lower and upper transport layers (Mesh Profile §3.5, §3.6): segmentation, reassembly, ACKs."""

from __future__ import annotations

from dataclasses import dataclass, field

from cryptography.exceptions import InvalidTag

from .crypto import ccm_decrypt, ccm_encrypt
from .network import NonceType

UNSEG_MAX_UPPER_ACCESS = 15  # access payload + 4-byte TransMIC
SEG_ACCESS_CHUNK = 12
UNSEG_MAX_CONTROL = 11
SEG_CONTROL_CHUNK = 8
SEQ_ZERO_MASK = 0x1FFF

CTL_SEGMENT_ACK = 0x00


# --- Upper transport --------------------------------------------------------------------------


def _access_nonce(nonce_type: NonceType, szmic: bool, seq_auth: int, src: int, dst: int, iv_index: int) -> bytes:
    return (
        bytes([nonce_type, int(szmic) << 7])
        + (seq_auth & 0xFFFFFF).to_bytes(3, "big")
        + src.to_bytes(2, "big")
        + dst.to_bytes(2, "big")
        + iv_index.to_bytes(4, "big")
    )


def encrypt_access(
    key: bytes, *, device_key: bool, seq_auth: int, src: int, dst: int, iv_index: int, access: bytes
) -> bytes:
    """Return upper transport access PDU (encrypted access payload || 4-byte TransMIC)."""
    nonce_type = NonceType.DEVICE if device_key else NonceType.APPLICATION
    return ccm_encrypt(key, _access_nonce(nonce_type, False, seq_auth, src, dst, iv_index), access, 4)


def decrypt_access(
    key: bytes,
    *,
    device_key: bool,
    szmic: bool,
    seq_auth: int,
    src: int,
    dst: int,
    iv_index: int,
    upper: bytes,
) -> bytes | None:
    nonce_type = NonceType.DEVICE if device_key else NonceType.APPLICATION
    nonce = _access_nonce(nonce_type, szmic, seq_auth, src, dst, iv_index)
    try:
        return ccm_decrypt(key, nonce, upper, 8 if szmic else 4)
    except InvalidTag:
        return None


# --- Lower transport encoding ----------------------------------------------------------------


def _seg_header(first: int, flag: bool, seq_zero: int, seg_o: int, seg_n: int) -> bytes:
    word = (int(flag) << 23) | ((seq_zero & SEQ_ZERO_MASK) << 10) | (seg_o << 5) | seg_n
    return bytes([first]) + word.to_bytes(3, "big")


def lower_access_pdus(
    upper: bytes, *, akf: bool, aid: int, seq_zero: int, force_segmented: bool = False
) -> list[bytes]:
    """Split an upper transport access PDU into lower transport PDUs (one per network PDU)."""
    first = (int(akf) << 6) | (aid & 0x3F)
    if len(upper) <= UNSEG_MAX_UPPER_ACCESS and not force_segmented:
        return [bytes([first]) + upper]
    chunks = [upper[i : i + SEG_ACCESS_CHUNK] for i in range(0, len(upper), SEG_ACCESS_CHUNK)]
    if len(chunks) > 32:
        raise ValueError("access message too long")
    seg_n = len(chunks) - 1
    return [_seg_header(0x80 | first, False, seq_zero, o, seg_n) + c for o, c in enumerate(chunks)]


def lower_control_pdus(opcode: int, params: bytes, *, seq_zero: int) -> list[bytes]:
    if len(params) <= UNSEG_MAX_CONTROL:
        return [bytes([opcode & 0x7F]) + params]
    chunks = [params[i : i + SEG_CONTROL_CHUNK] for i in range(0, len(params), SEG_CONTROL_CHUNK)]
    seg_n = len(chunks) - 1
    return [_seg_header(0x80 | (opcode & 0x7F), False, seq_zero, o, seg_n) + c for o, c in enumerate(chunks)]


def segment_ack_pdu(seq_zero: int, block_ack: int, obo: bool = False) -> bytes:
    """Lower transport control PDU for a Segment Acknowledgment (unsegmented, opcode 0x00)."""
    word = (int(obo) << 15) | ((seq_zero & SEQ_ZERO_MASK) << 2)
    return bytes([CTL_SEGMENT_ACK]) + word.to_bytes(2, "big") + block_ack.to_bytes(4, "big")


# --- Lower transport decoding ----------------------------------------------------------------


@dataclass(frozen=True)
class LowerPdu:
    ctl: bool
    segmented: bool
    akf: bool = False
    aid: int = 0
    opcode: int = 0  # control only
    szmic: bool = False
    seq_zero: int = 0
    seg_o: int = 0
    seg_n: int = 0
    payload: bytes = b""


def parse_lower(ctl: bool, data: bytes) -> LowerPdu | None:
    if not data:
        return None
    segmented = bool(data[0] & 0x80)
    if ctl:
        opcode = data[0] & 0x7F
        if not segmented:
            return LowerPdu(True, False, opcode=opcode, payload=data[1:])
    else:
        akf = bool(data[0] & 0x40)
        aid = data[0] & 0x3F
        if not segmented:
            return LowerPdu(False, False, akf=akf, aid=aid, payload=data[1:])
    if len(data) < 5:
        return None
    word = int.from_bytes(data[1:4], "big")
    common = dict(
        segmented=True,
        szmic=bool(word >> 23) if not ctl else False,
        seq_zero=(word >> 10) & SEQ_ZERO_MASK,
        seg_o=(word >> 5) & 0x1F,
        seg_n=word & 0x1F,
        payload=data[4:],
    )
    if ctl:
        return LowerPdu(True, opcode=data[0] & 0x7F, **common)
    return LowerPdu(False, akf=bool(data[0] & 0x40), aid=data[0] & 0x3F, **common)


@dataclass(frozen=True)
class SegmentAck:
    obo: bool
    seq_zero: int
    block_ack: int


def parse_segment_ack(params: bytes) -> SegmentAck | None:
    if len(params) != 6:
        return None
    word = int.from_bytes(params[:2], "big")
    return SegmentAck(bool(word >> 15), (word >> 2) & SEQ_ZERO_MASK, int.from_bytes(params[2:], "big"))


def seq_auth_from(seq: int, seq_zero: int) -> int:
    """Recover the 24-bit SeqAuth (SEQ of the first segment) from a segment's SEQ and SeqZero."""
    candidate = (seq & ~SEQ_ZERO_MASK) | seq_zero
    if candidate > seq:
        candidate -= SEQ_ZERO_MASK + 1
    return candidate


def all_acked(seg_n: int) -> int:
    return (1 << (seg_n + 1)) - 1


# --- Reassembly ------------------------------------------------------------------------------


@dataclass
class _Session:
    seg_n: int
    seq_auth: int
    lower: LowerPdu
    segments: dict[int, bytes] = field(default_factory=dict)
    complete: bool = False

    @property
    def block_ack(self) -> int:
        mask = 0
        for o in self.segments:
            mask |= 1 << o
        return mask


@dataclass(frozen=True)
class Reassembled:
    src: int
    seq_auth: int
    lower: LowerPdu  # header of the first-seen segment (akf/aid/szmic/opcode)
    payload: bytes


class Reassembler:
    """Collects segments per (src, SeqAuth). Caller is responsible for sending ACKs."""

    def __init__(self, max_sessions: int = 32) -> None:
        self._sessions: dict[tuple[int, int], _Session] = {}
        self._max = max_sessions

    def add(self, src: int, seq: int, seg: LowerPdu) -> tuple[Reassembled | None, int, int]:
        """Add a segment. Returns (completed message or None, seq_zero, block_ack to report)."""
        seq_auth = seq_auth_from(seq, seg.seq_zero)
        key = (src, seq_auth)
        session = self._sessions.get(key)
        if session is None:
            if len(self._sessions) >= self._max:
                self._sessions.pop(next(iter(self._sessions)))
            session = self._sessions[key] = _Session(seg.seg_n, seq_auth, seg)
        if session.complete:
            return None, seg.seq_zero, session.block_ack  # duplicate after completion: re-ACK only
        if seg.seg_o > session.seg_n:
            return None, seg.seq_zero, session.block_ack
        session.segments[seg.seg_o] = seg.payload
        if len(session.segments) == session.seg_n + 1:
            session.complete = True
            payload = b"".join(session.segments[i] for i in range(session.seg_n + 1))
            return Reassembled(src, seq_auth, session.lower, payload), seg.seq_zero, session.block_ack
        return None, seg.seq_zero, session.block_ack
