"""The observer can only subscribe, even with a concurrent capture."""

from unittest.mock import Mock

from protobench.application.exchange import Exchange
from protobench.application.observation import LiveFeed
from protobench.domain.transport import ChannelState, Rx, StateChanged, Tx


def test_observer_preserves_both_directions_and_stops_on_disconnect() -> None:
    log = Exchange("s")
    other = Mock()
    log.set_sink("bin", other)
    log.post(Rx(1, b"old"))
    feed = LiveFeed(log)
    sink = Mock()
    assert feed.record(sink)
    log.post(Tx(2, b"q", 7))
    log.post(Rx(3, b"a", matched_tx_id=7))
    log.post(StateChanged(ChannelState.RECONNECTING))
    log.post(Rx(4, b"next"))
    rows = feed.drain()
    assert [(r.seq, r.direction) for r in rows] == [(2, "tx"), (3, "rx"), (4, "event")]
    assert [call.args[0] for call in sink.offer.call_args_list] == list(rows)
    assert feed.ended and feed.received == 3 and not feed.record(Mock())
    assert other.offer.call_count == 5
    sink.stop.assert_called_once()
    feed.close()
    feed.close()
    assert not feed.drain()


def test_slow_display_never_filters_or_blocks_the_dump() -> None:
    log = Exchange("s")
    feed = LiveFeed(log, queue_rows=2)
    writer = Mock()
    assert feed.record(writer)
    assert not feed.record(Mock())
    for n in range(4):
        log.post(Rx(n, bytes([n])))
    assert feed.received == 4 and feed.lost == 2
    assert [r.seq for r in feed.drain()] == [3, 4]
    assert writer.offer.call_count == 4
    feed.stop_recording()
    log.post(Rx(5, b"keep viewing"))
    assert writer.offer.call_count == 4
    assert feed.drain()[0].seq == 5
    feed.close()
    log.post(Rx(6, b"ignored"))
    assert not feed.drain()
    writer.stop.assert_called_once()


def test_observer_survives_a_broken_sink_and_refuses_oversize_display() -> None:
    log = Exchange("s")
    feed = LiveFeed(log, queue_bytes=10)
    writer = Mock()
    writer.offer.side_effect = OSError()
    assert feed.record(writer)
    log.post(Rx(1, b"data"))
    assert feed.failed and feed.lost == 1
    assert log.since(0).records[0].raw == b"data"
    feed.close()
