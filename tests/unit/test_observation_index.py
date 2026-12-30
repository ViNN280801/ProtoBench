"""Live and offline review use the same background filter."""

import time
from unittest.mock import patch

import pytest

from protobench.application.exchange import Exchange, Record
from protobench.application.observation import LiveFeed, Source, Trace
from protobench.application.observation_filters import Filters, Predicate, Rule
from protobench.application.observation_index import ObservationIndex
from protobench.domain.devices import ChannelKind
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
        assert index.page.rows is original.records
        assert not index._matches
        assert index.page.export().filtered
    finally:
        index.close()


def _manual_index(feed: LiveFeed, *, capacity: int = 256, budget: int = 65536) -> ObservationIndex:
    # Step the actual worker synchronously to inspect one publication at a time.
    with patch("protobench_observation.observation_index.Thread"):
        return ObservationIndex(
            Trace(Source("s", "Meter"), ()), feed, capacity=capacity, budget=budget
        )


def _decode(seq: int, command: str, *, matched: bool = False) -> Frame:
    answer = Received(b"x", b"x", seq, command_id=command)
    return Frame(seq, b"x", seq if matched else None, received=answer, chunk_id=seq)


def test_dropped_annotation_marks_the_published_page_incomplete_immediately() -> None:
    log = Exchange("s")
    feed = LiveFeed(log, queue_bytes=2048)
    index = _manual_index(feed)
    try:
        log.post(Rx(1, b"x", chunk_id=1))
        index._update()
        original = index.page
        assert not original.incomplete
        log.post(_decode(1, "x" * 4096))
        assert feed.incomplete
        index._update()
        page = index.page
        assert page.incomplete and page.export().incomplete
        assert page.rows == original.rows and page.lost == 0 and page.received == 1
        index._update()
        assert index.page is page
    finally:
        index.close()


def test_only_a_late_row_is_reweighed_and_filtered(monkeypatch: pytest.MonkeyPatch) -> None:
    checked: list[int] = []
    weighed: list[int] = []

    class CountingFilters(Filters):
        def compile(self) -> Predicate:
            matches = super().compile()

            def counted(source: Source, row: Record) -> bool:
                checked.append(row.seq)
                return matches(source, row)

            return counted

    log = Exchange("s")
    index = _manual_index(LiveFeed(log))
    try:
        index.search(CountingFilters(direction="rx"))
        for seq in range(1, 65):
            log.post(Rx(seq, b"x", chunk_id=seq))
        index._update()
        old = index.page
        checked.clear()
        log.post(_decode(17, "changed"))
        cost: property = vars(Record)["memory_cost"]

        def measured(row: Record) -> int:
            weighed.append(row.seq)
            return int(cost.__get__(row, Record))

        monkeypatch.setattr(Record, "memory_cost", property(measured))
        index._update()
        assert index.page.rows[16].command_id == "changed"
        assert old.rows[16].command_id is None
        assert checked == [17]
        assert weighed and set(weighed) == {17}
    finally:
        index.close()


def test_reordered_patches_change_membership_and_preserve_gaps_after_eviction() -> None:
    log = Exchange("s")
    feed = LiveFeed(log, queue_rows=4)
    index = _manual_index(feed, capacity=4)
    try:
        index.search(Filters(rules=(Rule("command", "keep"),)))
        for seq in range(1, 6):
            log.post(Rx(seq, b"x", chunk_id=seq))
        index._update()
        for seq in (5, 3, 4, 1):
            log.post(_decode(seq, "keep"))
        index._update()
        assert [row.seq for row in index.page.rows] == [3, 4, 5]
        log.post(_decode(2, "keep"))
        log.post(_decode(3, "drop", matched=True))
        log.post(_decode(4, "extra"))
        index._update()
        assert [(r.seq, len(r.frames)) for r in index.page.rows] == [(2, 1), (4, 2), (5, 1)]
        log.post(Rx(6, b"x", chunk_id=6))
        index._update()
        assert [r.seq for r in index.page.rows] == [4, 5]
        assert index.page.received == 6 and index.page.lost == 2
        index.search(Filters())
        index._update()
        assert [r.seq for r in index.page.rows] == [3, 4, 5, 6]
    finally:
        index.close()


def test_late_row_can_evict_itself_and_older_rows_without_reappearing() -> None:
    log = Exchange("s")
    index = _manual_index(LiveFeed(log), budget=4096)
    try:
        for seq in range(1, 4):
            log.post(Rx(seq, b"x", chunk_id=seq))
        index._update()
        log.post(_decode(2, "x" * 8192))
        index._update()
        assert [r.seq for r in index.page.rows] == [3]
        assert index.page.lost == 2 and index.page.received == 3
        log.post(_decode(1, "again"))
        index._update()
        assert [r.seq for r in index.page.rows] == [3]
        assert index.page.lost == 2
    finally:
        index.close()


def test_unfiltered_history_has_one_position_per_row_and_keeps_duplicate_sequences() -> None:
    feed = LiveFeed(Exchange("s"))
    index = _manual_index(feed, capacity=3)
    try:
        for i, seq in enumerate((9, 3, 3, 20)):
            feed._accept(Record("s", seq, i, i, ChannelKind.UDP, "rx", bytes([i])))
        index._update()
        assert [r.mono_ns for r in index.page.rows] == [1, 2, 3]
        assert not index._matches
        index.search(Filters(query="02", mode="hex"))
        index._update()
        assert [r.mono_ns for r in index.page.rows] == [2]
        index.search(Filters())
        index._update()
        assert [r.mono_ns for r in index.page.rows] == [1, 2, 3]
        assert not index._matches
        assert index.page.lost == 1
    finally:
        index.close()
