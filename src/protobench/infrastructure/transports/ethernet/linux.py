"""Linux AF_PACKET. The protocol stays zero until bind selects the interface."""

from __future__ import annotations

import socket
import sys
import time
from collections.abc import Callable
from struct import pack, unpack_from
from typing import Any

from protobench.application.transport.ports import WriteNotStarted
from protobench.domain.devices import DeviceInfo
from protobench.domain.ethernet import MAX_FRAME
from protobench.infrastructure.transports.ethernet import EthernetError, rollback

_SOL_PACKET = 263
_PACKET_ADD_MEMBERSHIP = 1
_PACKET_MR_PROMISC = 1
_PACKET_AUXDATA = 8
_ETH_P_ALL = 3
_OUTGOING = 4
_VLAN_VALID = 1 << 4
_TPID_VALID = 1 << 6


def _socket() -> socket.socket:
    if str(sys.platform) != "linux":
        raise EthernetError("ethernet.error.platform", permanent=True)
    return socket.socket(vars(socket)["AF_PACKET"], socket.SOCK_RAW, 0)


class Packet:
    def __init__(
        self,
        info: DeviceInfo,
        promiscuous: bool,
        make: Callable[[], Any] = _socket,
        index: Callable[[str], int] = socket.if_nametoindex,
    ) -> None:
        name = info.open_target
        sock = self._socket = make()
        try:
            sock.setsockopt(_SOL_PACKET, _PACKET_AUXDATA, 1)
            sock.bind((name, _ETH_P_ALL))
            current, _, _, hardware, mac = sock.getsockname()
            if current != name or hardware != 1 or mac.hex(":") != info.prop("mac"):
                raise EthernetError("ethernet.error.interface")
            if promiscuous:
                membership = pack("=IHH8s", index(name), _PACKET_MR_PROMISC, 0, b"")
                sock.setsockopt(_SOL_PACKET, _PACKET_ADD_MEMBERSHIP, membership)
        except Exception:
            rollback(sock.close)
            raise

    def receive(self, timeout: float) -> bytes | None:
        sock = self._socket
        sock.settimeout(timeout)
        try:
            frame, ancillary, flags, address = sock.recvmsg(MAX_FRAME, 128)
        except (TimeoutError, BlockingIOError):
            return None
        if flags & 0x28:  # MSG_TRUNC or MSG_CTRUNC
            raise EthernetError("ethernet.error.read")
        if address[2] == _OUTGOING:
            return None
        # Hardware may strip a VLAN tag. Reinsert it only on explicit kernel evidence.
        for level, kind, aux in ancillary:
            if (level, kind) == (_SOL_PACKET, _PACKET_AUXDATA) and len(aux) >= 20:
                status, _, _, _, _, tci, tpid = unpack_from("=IIIHHHH", aux)
                if status & _VLAN_VALID and len(frame) >= 14:
                    tag = pack("!HH", tpid if status & _TPID_VALID else 0x8100, tci)
                    return bytes(frame[:12] + tag + frame[12:])
        return bytes(frame)

    def send(self, frame: bytes, timeout: float) -> int:
        return self.send_until(frame, time.monotonic() + timeout, lambda: False)

    def send_until(self, frame: bytes, deadline: float, cancelled: Callable[[], bool]) -> int:
        remaining = deadline - time.monotonic()
        if (stop := cancelled()) or remaining <= 0:
            raise WriteNotStarted(cancelled=stop)
        self._socket.settimeout(remaining)
        # A zero socket timeout permits a nonblocking write. Never dispatch it.
        if (stop := cancelled()) or time.monotonic() >= deadline:
            raise WriteNotStarted(cancelled=stop)
        return int(self._socket.send(frame))

    def close(self) -> None:
        self._socket.close()
