"""W23 end-to-end simulator checks: Lumex vectors, ES A-8 and ambient unsolicited traffic."""

from collections.abc import Callable
from functools import partial
import sys
from typing import Any
import time

import pytest

from lumex_samples import (
    RID_ACK,
    RID_AZ_EVENT,
    RID_DF_EXAMPLE,
    compiler,
    rid_device_tree,
    rid_protocol_tree,
    sfd_device_tree,
    sfd_error_bytes,
    sfd_measure_bytes,
    sfd_mode_bytes,
    sfd_param_bytes,
    sfd_protocol_tree,
)
from protobench import lazy
from protobench.application.exchange import Exchange
from protobench.application.transport.delivery import SessionDelivery
from protobench.application.transport.session import ChannelSession, Transaction
from protobench.domain.devices import ChannelKind
from protobench.domain.expr import Value
from protobench.domain.frame.builder import build
from protobench.domain.model.protocol import Protocol
from protobench.domain.network import TcpSettings, UdpSettings
from protobench.domain.receive import BlockValue, ResponsePlan
from protobench.domain.resolve.resolver import resolve
from protobench.domain.transport import ChannelState, TxStatus
from protobench.infrastructure.formats import Codec
from protobench.infrastructure.formats.device import DeviceCodec
from protobench.infrastructure.simulator_net import Server, tcp_server, udp_server
from protobench.infrastructure.transports.clock import PerfCounterClock
from protobench.infrastructure.transports.tcp.backend import TcpClientBackend
from protobench.infrastructure.transports.udp.backend import UdpBackend
from protobench.infrastructure.transports.worker import ChannelWorker

pytestmark = pytest.mark.integration

protocols = Codec(lazy.load)
devices = DeviceCodec(lazy.load)


def _tx_done(tx: Transaction) -> bool:
    return tx.status in (TxStatus.ANSWERED, TxStatus.TIMEOUT, TxStatus.ERROR)


def pump_until(
    server: Server | None,
    session: ChannelSession,
    predicate: Callable[[], bool],
    timeout_s: float = 4.0,
) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if server is not None:
            try:
                server.poll(0.005)
            except ConnectionError:
                server = None
        session.drain_control()
        session.drain_bulk(time.monotonic_ns(), force=True)
        if predicate():
            return True
        time.sleep(0.001)
    if server is not None:
        try:
            server.poll(0.01)
        except ConnectionError:
            pass
    session.drain_control()
    session.drain_bulk(time.monotonic_ns(), force=True)
    return predicate()


def open_udp_session(
    server: Server,
    session_id: str,
    log: Exchange,
    inbound: ResponsePlan | None,
) -> ChannelSession:
    def factory(delivery: SessionDelivery) -> ChannelWorker:
        return ChannelWorker(
            lambda: UdpBackend(
                UdpSettings(bind_port=0, remote_port=server.port), platform=sys.platform
            ),
            delivery,
            PerfCounterClock(),
            read_quantum_s=0.01,
        )

    session = ChannelSession(session_id, factory, PerfCounterClock())
    log.configure(ChannelKind.UDP, False)
    session.delivery.observer = log.post
    if inbound is not None:
        session.set_inbound(inbound)
    session.open()
    assert pump_until(server, session, lambda: session.state is ChannelState.OPEN)
    return session


def open_tcp_session(
    server: Server,
    session_id: str,
    log: Exchange,
    inbound: ResponsePlan | None,
) -> ChannelSession:
    def factory(delivery: SessionDelivery) -> ChannelWorker:
        return ChannelWorker(
            lambda: TcpClientBackend(TcpSettings(port=server.port), platform=sys.platform),
            delivery,
            PerfCounterClock(),
            read_quantum_s=0.01,
        )

    session = ChannelSession(session_id, factory, PerfCounterClock())
    log.configure(ChannelKind.TCP_CLIENT, False)
    session.delivery.observer = log.post
    if inbound is not None:
        session.set_inbound(inbound)
    session.open()
    assert pump_until(server, session, lambda: session.state is ChannelState.OPEN)
    return session


def val_of(items: tuple[BlockValue, ...], block_id: str) -> Value | None:
    for item in items:
        if item.id == block_id and item.field:
            return item.value
    return None


def ambient_for(protocol: Protocol, ids: list[str], kind: ChannelKind) -> ResponsePlan:
    plans = [
        ResponsePlan.for_command(
            resolve(protocol, cid, channel=kind),
            compiler=compiler(),
            message=True,
        )
        for cid in ids
    ]
    return ResponsePlan.for_ambient(
        resolve(protocol, ids[0], channel=kind).settings,
        plans,
        compiler=compiler(),
    )


def test_rid_starter_sequence_decodes_on_tcp_simulator_and_two_phase_event() -> None:
    pdoc = protocols.validate(rid_protocol_tree())
    ddoc = devices.validate(rid_device_tree())
    protocol = pdoc.protocol
    for fmt in ("json", "yaml", "ini"):
        imported = protocols.decode(protocols.encode(pdoc, fmt), fmt)
        assert imported.protocol == protocol and imported.digest == pdoc.digest

    sim = devices.bind(ddoc, pdoc, ChannelKind.TCP_CLIENT)
    with tcp_server(sim.device, faults=sim.faults) as server:
        log = Exchange("rid")
        ambient = ambient_for(protocol, ["az_done"], ChannelKind.TCP_CLIENT)
        session = open_tcp_session(server, "rid", log, ambient)
        try:
            lease = session.acquire("program")
            steps: list[tuple[str, dict[str, Any], bytes]] = [
                ("ts", {"temp": 40}, b"TS,40\n"),
                ("sv", {"purge": 1}, b"SV,1\n"),
                ("pl", {"sign": b"+"}, b"PL,+\n"),
                ("az", {}, b"AZ\n"),
                ("rp", {"rate": 4}, b"RP,4\n"),
            ]
            for cid, params, expected_wire in steps:
                assert build(resolve(protocol, cid), params).wire == expected_wire
                tx = session.send_command(lease, protocol, cid, params, compiler=compiler())
                assert pump_until(server, session, partial(_tx_done, tx))
                assert tx.status is TxStatus.ANSWERED and tx.response == RID_ACK, cid
                assert tx.command_id == cid

            sim.device.add_response(RID_AZ_EVENT)
            assert pump_until(
                server,
                session,
                lambda: any(r.command_id == "az_done" for r in log.since(0).records),
            )
            u_rows = [r for r in log.since(0).records if r.command_id == "az_done"]
            assert len(u_rows) == 1 and u_rows[0].tx_ref is None and u_rows[0].unsolicited
            assert val_of(u_rows[0].decoded, "result") == 0.0

            df_tx = session.send_command(lease, protocol, "df", {"number": 2}, compiler=compiler())
            assert pump_until(server, session, lambda: df_tx.status is TxStatus.ANSWERED)
            assert df_tx.response == RID_DF_EXAMPLE
            assert val_of(df_tx.decoded, "count") == 200
            assert val_of(df_tx.decoded, "d1") == pytest.approx(1000.0)
            assert val_of(df_tx.decoded, "d2") == pytest.approx(3200.0)
            assert [v.unit for v in df_tx.decoded if v.id == "d1"] == ["nRIU"]

            df_plan = ResponsePlan.for_command(resolve(protocol, "df"), compiler=compiler())
            assert df_plan.matches(RID_DF_EXAMPLE)
        finally:
            session.close()
            assert pump_until(server, session, lambda: session.state is ChannelState.CLOSED, 2.0)


def test_sfd_param_match_and_unsolicited_photometer_stream_on_udp_simulator() -> None:
    pdoc = protocols.validate(sfd_protocol_tree())
    ddoc = devices.validate(sfd_device_tree())
    protocol = pdoc.protocol
    sim = devices.bind(ddoc, pdoc, ChannelKind.UDP)
    with udp_server(sim.device, faults=sim.faults) as server:
        log = Exchange("sfd")
        ambient = ambient_for(protocol, ["measurement_result", "error_info"], ChannelKind.UDP)
        session = open_udp_session(server, "sfd", log, ambient)
        try:
            lease = session.acquire("test")
            tx = session.send_command(
                lease,
                protocol,
                "get_work_parameter",
                {"unit": 2, "param_id": 2},
                compiler=compiler(),
            )
            assert pump_until(server, session, lambda: tx.status is TxStatus.ANSWERED)
            assert val_of(tx.decoded, "value") == pytest.approx(123.4)
            assert val_of(tx.decoded, "param") == 2

            for raw in (10000, 12500, 15000):
                sim.device.add_response(sfd_measure_bytes(raw, t_ms=raw))
            assert pump_until(
                server,
                session,
                lambda: (
                    len([r for r in log.since(0).records if r.command_id == "measurement_result"])
                    == 3
                ),
            )
            m_rows = [r for r in log.since(0).records if r.command_id == "measurement_result"]
            assert all(r.tx_ref is None and r.unsolicited for r in m_rows)
            absorptions = sorted(float(val_of(r.decoded, "absorption") or 0) for r in m_rows)
            assert absorptions == [pytest.approx(10.0), pytest.approx(12.5), pytest.approx(15.0)]

            sim.device.add_response(sfd_error_bytes(257))
            assert pump_until(
                server,
                session,
                lambda: any(r.command_id == "error_info" for r in log.since(0).records),
            )
            sim.device.add_response(sfd_error_bytes(999))
            pump_until(server, session, lambda: False, 0.05)
            e_rows = [r for r in log.since(0).records if r.command_id == "error_info"]
            assert len(e_rows) == 1 and val_of(e_rows[0].decoded, "code") == 257
        finally:
            session.close()
            pump_until(server, session, lambda: session.state is ChannelState.CLOSED, 2.0)


def test_es_a8_simulator_interleaved_out_of_order_timeout_and_concurrent_sessions() -> None:
    tree = sfd_protocol_tree()
    tree["defaults"]["timing"]["response_timeout_ms"] = 1200
    pdoc = protocols.validate(tree)
    ddoc = devices.validate(sfd_device_tree())
    protocol = pdoc.protocol
    sim1 = devices.bind(ddoc, pdoc, ChannelKind.UDP)
    sim2 = devices.bind(ddoc, pdoc, ChannelKind.UDP)
    with (
        udp_server(sim1.device, faults=sim1.faults) as server1,
        udp_server(sim2.device, faults=sim2.faults) as server2,
    ):
        log1, log2 = Exchange("s1"), Exchange("s2")
        amb = ambient_for(protocol, ["measurement_result", "error_info"], ChannelKind.UDP)
        s1 = open_udp_session(server1, "s1", log1, amb)
        s2 = open_udp_session(server2, "s2", log2, amb)
        try:
            l1, l2 = s1.acquire("p1"), s2.acquire("p2")
            sim1.device.add_response(sfd_param_bytes(9, 999), ready_ns=150_000_000)
            sim1.device.add_response(sfd_measure_bytes(7777), ready_ns=200_000_000)
            sim1.device.add_response(sfd_param_bytes(9, 999), ready_ns=250_000_000)

            tx1 = s1.send_command(
                l1, protocol, "get_work_parameter", {"unit": 2, "param_id": 2}, compiler=compiler()
            )
            tx2 = s2.send_command(
                l2, protocol, "get_work_parameter", {"unit": 2, "param_id": 5}, compiler=compiler()
            )
            sim2.device.add_response(sfd_param_bytes(2, 4321))

            # Keep the matching fourth reply queued until the client has drained all three.
            assert pump_until(server1, s1, lambda: sim1.device.frames_sent == 3)
            assert pump_until(
                None,
                s1,
                lambda: (
                    len(
                        [
                            r
                            for r in log1.since(0).records
                            if r.direction == "rx" and r.tx_ref is None
                        ]
                    )
                    >= 3
                ),
            )
            assert tx1.status is TxStatus.SENT, "mismatched frames must not complete request 1"
            assert pump_until(server1, s1, lambda: tx1.status is TxStatus.ANSWERED)
            assert val_of(tx1.decoded, "param") == 2
            assert val_of(tx1.decoded, "value") == pytest.approx(123.4)

            assert tx2.status is not TxStatus.ANSWERED
            assert pump_until(server2, s2, lambda: tx2.status is TxStatus.TIMEOUT, 2.5)
            assert any(
                r.tx_ref is None and r.raw == sfd_param_bytes(2, 4321)
                for r in log2.since(0).records
            )

            tx_silent = s1.send_command(
                l1, protocol, "silent_read", {"unit": 2, "param_id": 3}, compiler=compiler()
            )
            time.sleep(0.03)
            sim1.device.add_response(b"\xe6\x05\x02\x09\x10\x00")
            sim1.device.add_response(b"\xe6\x05\x02\x07\x20\x00")
            assert pump_until(server1, s1, lambda: tx_silent.status is TxStatus.TIMEOUT, 2.0)
            assert any(
                r.raw == b"\xe6\x05\x02\x09\x10\x00" and r.tx_ref is None
                for r in log1.since(0).records
            )

            tx_next = s1.send_command(
                l1, protocol, "get_work_parameter", {"unit": 2, "param_id": 2}, compiler=compiler()
            )
            sim1.device.add_response(sfd_mode_bytes(2))
            assert pump_until(server1, s1, lambda: tx_next.status is TxStatus.ANSWERED)
            assert val_of(tx_next.decoded, "param") == 2
        finally:
            s1.close()
            s2.close()
            pump_until(server1, s1, lambda: s1.state is ChannelState.CLOSED, 2.0)
            pump_until(server2, s2, lambda: s2.state is ChannelState.CLOSED, 2.0)
