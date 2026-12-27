"""Live and offline review use the same background filter."""

import time

from protobench.application.exchange import Exchange
from protobench.application.observation import LiveFeed, Source, Trace
from protobench.application.observation_filters import Filters, Rule
from protobench.application.observation_index import ObservationIndex
from protobench.domain.receive import Received
from protobench.domain.transport import ChannelState, Frame, Rx, StateChanged


def test_open_then_late_decode_updates_the_existing_row() -> None:
    log = Exchange("s")
    feed = LiveFeed(log)
    index = ObservationIndex(Trace(Source("s", "Meter"), ()), feed)
    try:
        revision = index.search(Filters(rules=(Rule("command", "read"),)))
        log.post(StateChanged(ChannelState.OPENING))
        assert not feed.ended
        log.post(StateChanged(ChannelState.OPEN))
        log.post(Rx(1, b"abc", chunk_id=42))
        wait_for(index, revision, 3)
        assert not index.page.rows
        received = Received(b"abc", b"abc", 1, command_id="read")
        log.post(Frame(1, b"abc", received=received, chunk_id=42))
        until = time.monotonic() + 3
        while not index.page.rows:
            assert time.monotonic() < until
            time.sleep(0.01)
        assert index.page.received == 3 and index.page.rows[0].seq == 3
        assert index.page.rows[0].command_id == "read"
    finally:
        index.close()


def wait_for(index: ObservationIndex, revision: int, count: int) -> None:
    until = time.monotonic() + 3
    while index.page.revision < revision or index.page.received < count:
        assert time.monotonic() < until
        time.sleep(0.01)


def test_bounded_view_reapplies_filters_after_end_and_preserves_export_origin() -> None:
    log = Exchange("a")
    source = Source("a", "Meter")
    feed = LiveFeed(log)
    index = ObservationIndex(Trace(source, ()), feed, capacity=2)
    try:
        log.post(Rx(0, b"old"))
        log.post(Rx(1, b"other"))
        log.post(Rx(2, b"new"))
        wait_for(index, 0, 3)
        feed.close()
        assert index.page.lost == 1
        revision = index.search(Filters(query="new"))
        wait_for(index, revision, 3)
        assert [row.raw for row in index.page.rows] == [b"new"]
        assert index.page.export().filtered and index.page.export().incomplete
        revision = index.search(Filters())
        wait_for(index, revision, 3)
        assert len(index.page.rows) == 2
    finally:
        index.close()


def test_offline_search_carries_incomplete_flag_and_never_changes_original() -> None:
    log = Exchange("s")
    log.post(Rx(1, b"abc"))
    original = Trace(Source("s", "A"), log.since(0).records, True, True, 4)
    index = ObservationIndex(original)
    try:
        index.search(Filters(query="abc"))
        rev = index.search(Filters(query="xyz"))
        wait_for(index, rev, 1)
        assert not index.page.rows
        assert index.page.lost == 4
        rev = index.search(Filters())
        wait_for(index, rev, 1)
        assert index.page.rows == original.records
        assert index.page.export().filtered
    finally:
        index.close()
