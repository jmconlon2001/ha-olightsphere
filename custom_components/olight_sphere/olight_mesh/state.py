"""Persistent mesh network state (keys, sequence number, address allocation, nodes)."""

from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import asdict, dataclass, field, fields

SEQ_BLOCK = 256  # sequence numbers reserved per persisted write
SEQ_MARGIN = 64  # reserve the next block this early, so a delayed save can't lead to reuse
SEQ_MAX = 0xFFFFFF


@dataclass
class NodeInfo:
    unicast: int
    device_key: str  # hex
    uuid: str  # hex Device UUID (16 bytes)
    address: str  # BLE address (MAC, or CoreBluetooth UUID on macOS)
    elements: int = 1
    name: str = ""


@dataclass
class NetworkState:
    net_key: str  # hex
    app_key: str  # hex
    iv_index: int = 0
    seq_reserved: int = 0  # persisted high-water mark; seq never goes below this after a restart
    provisioner_address: int = 0x0001
    next_unicast: int = 0x0010
    nodes: dict[str, NodeInfo] = field(default_factory=dict)  # key: unicast as "0x0010"
    _seq: int = field(default=-1, repr=False, compare=False)
    on_reserve: Callable[[], None] | None = field(default=None, repr=False, compare=False)

    @classmethod
    def create(cls) -> NetworkState:
        return cls(net_key=os.urandom(16).hex(), app_key=os.urandom(16).hex())

    def next_seq(self) -> int:
        if self._seq < 0:
            self._seq = self.seq_reserved
        if self._seq >= SEQ_MAX:
            raise RuntimeError("sequence numbers exhausted; IV update required")
        seq = self._seq
        self._seq += 1
        if self._seq + SEQ_MARGIN >= self.seq_reserved:
            self.seq_reserved = self._seq + SEQ_BLOCK
            if self.on_reserve:
                self.on_reserve()
        return seq

    def allocate(self, elements: int) -> int:
        unicast = self.next_unicast
        if unicast + elements > 0x7FFF:
            raise RuntimeError("unicast address space exhausted")
        self.next_unicast += elements
        return unicast

    def add_node(self, node: NodeInfo) -> None:
        self.nodes[f"0x{node.unicast:04X}"] = node

    def remove_node(self, unicast: int) -> None:
        self.nodes.pop(f"0x{unicast:04X}", None)

    def node(self, unicast: int) -> NodeInfo | None:
        return self.nodes.get(f"0x{unicast:04X}")

    def to_dict(self) -> dict:
        # Not asdict(self): that would deep-copy the on_reserve callback (and whatever it is bound to).
        data = {f.name: getattr(self, f.name) for f in fields(self) if f.name not in ("_seq", "on_reserve", "nodes")}
        data["nodes"] = {key: asdict(node) for key, node in self.nodes.items()}
        return data

    @classmethod
    def from_dict(cls, data: dict) -> NetworkState:
        data = dict(data)
        nodes = {k: NodeInfo(**v) for k, v in data.pop("nodes", {}).items()}
        return cls(nodes=nodes, **data)
