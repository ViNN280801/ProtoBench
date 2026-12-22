"""Loopback exchange through the worker and real TCP and UDP channels."""

import sys
import time

import pytest

from protobench.application.transport.delivery import SessionDelivery
from protobench.domain.model.layout import Code, Length, SpanRange
from protobench.domain.model.protocol import Escaping, Receive, Settings
from protobench.domain.network import TcpSettings, UdpSettings
from protobench.domain.receive import ReceivePlan
from protobench.domain.simulator import Echo, Fragmented
from protobench.domain.transport import (
    ChannelState,
    Frame,
    SendRequest,
    StateChanged,
    TransactionDone,
    TxStatus,
)
from protobench.infrastructure.simulator_net import tcp_server, udp_server
from protobench.infrastructure.transports.clock import PerfCounterClock
from protobench.infrastructure.transports.tcp.backend import TcpClientBackend
from protobench.infrastructure.transports.udp.backend import UdpBackend
from protobench.infrastructure.transports.worker import ChannelWorker


class _SplitEcho(Fragmented):
    def consume(self, data: bytes, now_ns: int, ready_ns: int = 0) -> None:
        self.add_response(data, ready_ns)
        super().consume(data, now_ns, ready_ns)


@pytest.mark.parametrize("datagram", [True, False])
def test_escaped_reply_through_worker(datagram: bool) -> None:
    wire = b"\x02}^"
    mode = Receive() if datagram else Receive("length", size=1, offset=0)
    plan = ReceivePlan(
        Settings(receive=mode, escaping=Escaping(True, "hdlc")),
        (Length("n", SpanRange("n", "code"), 1), Code("code")),
        code=b"~",
        match="echo",
    )
    request = SendRequest(1, wire, expect_response=True, timeout_ms=2000, receive=plan)
    delivery = SessionDelivery(lambda _: None)
    endpoint = udp_server(Echo()) if datagram else tcp_server(_SplitEcho())
    with endpoint as server:
        client = (
            UdpBackend(UdpSettings(bind_port=0, remote_port=server.port), platform=sys.platform)
            if datagram
            else TcpClientBackend(TcpSettings(port=server.port), platform=sys.platform)
        )
        worker = ChannelWorker(lambda: client, delivery, PerfCounterClock())
        worker.start()
        try:
            events: list[object] = []
            until = time.monotonic() + 3
            while time.monotonic() < until:
                for event in delivery.drain_control():
                    if isinstance(event, StateChanged) and event.state is ChannelState.OPEN:
                        worker.submit(request)
                    events.append(event)
                if any(isinstance(e, TransactionDone) for e in events):
                    break
                server.poll(0.01)
            (done,) = [e for e in events if isinstance(e, TransactionDone)]
            assert done.status is TxStatus.ANSWERED and done.response == wire
            (frame,) = [e for e in events if isinstance(e, Frame)]
            assert frame.received and frame.received.logical == b"\x02~"
            assert frame.received.blocks[1].value == b"~"
        finally:
            worker.close()
            assert worker.join(1)
