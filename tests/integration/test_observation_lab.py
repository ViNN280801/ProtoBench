"""Follow synthetic driver events through the production observers and archive."""

from __future__ import annotations

from pathlib import Path
from threading import Event
from unittest.mock import Mock

import pytest

from observation_samples import (
    ANSWER,
    HOST_ENDPOINT,
    PORT,
    QUERY,
    ROUTER,
    ROUTER_ENDPOINT,
    mouse_capture,
    mouse_example,
    router_example,
)
from protobench.application.observation import LiveFeed, Source, Trace
from protobench.application.observation_external import Emit, External, Receiver, Request
from protobench.application.observation_filters import Filters, Rule, field_value
from protobench.domain.devices import ChannelKind
from protobench.infrastructure import observation_network as network
from protobench.infrastructure.observation import export_trace, read_trace
from unit.test_observation_network import api as api, choice, snapshot
from unit.test_observation_usb_provider import _Pipe, _Provider

pytestmark = pytest.mark.integration


def test_mouse_live_omits_reports_but_keeps_sizes_timing_and_pairs(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    provider = _Provider(monkeypatch)
    source = provider.mouse()
    pipe = provider.child.stdout = _Pipe(mouse_capture())
    receiver = provider.receiver(source)
    feed = LiveFeed(receiver)
    try:
        assert pipe.waiting.wait(3) and receiver.ready.is_set()
    finally:
        feed.close()
        assert receiver.done.wait(3)
    assert not receiver.error and provider.child.closed and not pipe.timed_out
    ready, *rows = feed.drain()
    assert ready.event == "observation.ready" and feed.lost == 0
    assert [(r.direction, r.tx_ref, r.elapsed) for r in rows] == [
        ("tx", 2, 0),
        ("rx", 2, 1_000_000),
        ("tx", 4, 8_000_000),
        ("rx", 4, 9_000_000),
    ]
    assert all(r.peer == "EP 0x81" and not r.raw and not r.decoded for r in rows)
    path = tmp_path / "metadata.pbtrace"
    export_trace(path, Trace(source, tuple(rows)))
    archive = read_trace(path)
    assert archive.source.coverage == "metadata" and archive.records == tuple(rows)
    assert '"hex":"0005fe"' not in path.read_text(encoding="utf-8").lower()
    assert [field_value("length", source, r) for r in rows] == ["0", "3", "0", "3"]
    for spec in (Filters(min_bytes=3, max_bytes=3), Filters(rules=(Rule("length", "3"),))):
        assert [r.seq for r in archive.records if spec.compile()(source, r)] == [3, 5]
    assert not any(Filters(query="00 05 FE", mode="hex").compile()(source, r) for r in rows)


def test_router_live_matches_only_direct_frames_and_keeps_both_headers(
    monkeypatch: pytest.MonkeyPatch, api: Mock, tmp_path: Path
) -> None:
    source = Source(choice(), "lab0")
    finished = Event()
    other = QUERY[:32] + b"\x02\x02" + QUERY[34:]
    packets = iter(((QUERY, 1000), (other, 2000), (ANSWER, 4000)))

    def read(_api: object, _handle: int) -> tuple[bytes, int] | None:
        packet = next(packets, None)
        if packet is None:
            finished.set()
        return packet

    monkeypatch.setattr(network, "_read", read)

    def run(request: Request, emit: Emit, stopped: Event) -> None:
        network.run(
            ChannelKind(request.mode),
            request.first.session,
            request.peer,
            request.number,
            emit,
            stopped,
            snapshot=snapshot,
        )

    request = Request("udp", source, peer=ROUTER, number=PORT)
    receiver = Receiver(External(lambda mode: (source,), run), request)
    feed = LiveFeed(receiver)
    try:
        assert finished.wait(3) and receiver.ready.is_set()
    finally:
        feed.close()
        assert receiver.done.wait(3)
    assert not receiver.error and feed.lost == 0
    api.pcap_close.assert_called_once()
    api.pcap_set_promisc.assert_called_once_with(9, 0)
    path = tmp_path / "router.pbtrace"
    export_trace(path, Trace(request.source, feed.drain()))
    ready, sent, reply = read_trace(path).records
    assert ready.event == "observation.ready"
    assert sent.local == reply.local == HOST_ENDPOINT
    assert sent.peer == reply.peer == ROUTER_ENDPOINT
    assert [(r.direction, r.raw, r.wall_ns) for r in (sent, reply)] == [
        ("tx", QUERY, 1000),
        ("rx", ANSWER, 4000),
    ]
    assert [r.raw for r in router_example().records] == [sent.raw, reply.raw]


def test_synthetic_boot_mouse_reports_are_signed_and_bound_to_their_submissions() -> None:
    first, right, second, left = mouse_example().records
    assert first.direction == second.direction == "tx" and first.raw == second.raw == b""
    assert first.seq == right.tx_ref and second.seq == left.tx_ref
    assert right.direction == left.direction == "rx"
    assert [(v.id, v.value, v.raw) for v in right.decoded] == [
        ("dX", 5, b"\x05"),
        ("dY", -2, b"\xfe"),
    ]
    assert [(v.id, v.value, v.raw) for v in left.decoded] == [
        ("dX", -4, b"\xfc"),
        ("dY", 3, b"\x03"),
    ]
