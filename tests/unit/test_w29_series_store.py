"""SeriesStore AD 7.3 / ES 6.1 / D17 unit tests."""

from __future__ import annotations

import threading

import pytest

from protobench.application.series_store import SeriesStore
from protobench.domain.program.journal import SeriesKey


class ListSink:
    def __init__(self, fail: bool = False) -> None:
        self.items: list[tuple[SeriesKey, int, float]] = []
        self.fail = fail

    def append(self, key: SeriesKey, t_ns: int, value: float) -> None:
        if self.fail:
            raise OSError("disk full")
        self.items.append((key, t_ns, value))


def test_param_validation() -> None:
    for bad in (0, -1):
        with pytest.raises(ValueError):
            SeriesStore(max_points_per_series=bad)
    with pytest.raises(ValueError):
        SeriesStore(chunk_size=0)


def test_chunk_eviction_and_sink_sees_every_point() -> None:
    sink = ListSink()
    store = SeriesStore(max_points_per_series=10, chunk_size=4, sink=sink)
    key = ("run-1", "A")
    for i in range(27):
        assert store.append(key, 1_000 + i, float(i))
    s = store.slice(key)
    assert 0 < store.count(key) <= 10
    assert store.stats.retained_points == store.count(key)
    assert store.stats.evicted_points == s.first_available_cursor
    assert s.first_available_cursor % 4 == 0
    # Sink got all 27 points even though memory kept only a bounded tail.
    assert len(sink.items) == 27
    assert s.evicted_before
    assert s.first_available_cursor + store.count(key) == 27
    assert [v for _t, v in s.points] == [float(i) for i in range(s.first_available_cursor, 27)]
    assert s.next_cursor == 27 and s.end_cursor == 27


def test_exact_t_ns_precision_at_high_uptime() -> None:
    store = SeriesStore(max_points_per_series=50, chunk_size=7)
    key = ("run-1", "x")
    base = 5 * 10**18  # far beyond 2**53 ns absolute perf counter values
    for i in range(10):
        store.append(key, base + i, i * 0.5)
    pts = store.slice(key).points
    assert [t for t, _v in pts] == [base + i for i in range(10)]


def test_incremental_cursors_limit_and_missing_key() -> None:
    store = SeriesStore(max_points_per_series=100, chunk_size=3)
    key = ("s1", "temp")
    for i in range(10):
        store.append(key, i * 10, i)
    s1 = store.slice(key, 0, limit=4)
    assert (
        [t for t, _ in s1.points] == [0, 10, 20, 30]
        and s1.next_cursor == 4
        and not s1.evicted_before
    )
    s2 = store.slice(key, s1.next_cursor)
    assert [v for _, v in s2.points] == [4, 5, 6, 7, 8, 9] and s2.next_cursor == 10
    s3 = store.slice(key, s2.next_cursor)
    assert s3.points == () and s3.next_cursor == 10
    s0 = store.slice(key, 4, limit=0)
    assert s0.points == () and s0.next_cursor == 4
    missing = store.slice(("s1", "absent"), 5)
    assert missing.points == () and missing.next_cursor == 0 and missing.end_cursor == 0
    assert missing.first_available_cursor == 0


def test_types_order_and_sink_error_handling() -> None:
    sink = ListSink(fail=True)
    store = SeriesStore(sink=sink)
    key = ("run", "f")
    assert store.append(key, 10, True)
    assert store.append(key, 10, 3)  # equal t allowed (non-decreasing)
    assert not store.append(key, 9, 4)
    assert not store.append(key, 11, float("nan"))
    assert not store.append(key, 11, "text")  # type: ignore[arg-type]
    assert not store.append(key, 12, float("inf"))
    st = store.stats
    assert st.retained_points == 2 and st.out_of_order_dropped == 1 and st.invalid_dropped == 3
    assert st.sink_errors == 2  # two valid appends reached failing sink
    assert store.series_keys() == (("run", "f"),)


def test_batch_slices_share_one_snapshot_for_multiple_sources() -> None:
    store = SeriesStore(max_points_per_series=100)
    k1, k2 = ("run-a", "A"), ("run-b", "A")
    for i in range(5):
        store.append(k1, i, i * 1.0)
        store.append(k2, i, i * 2.0)
    batch = store.slices([k1, k2, ("missing", "z")], {k2: 3}, limit=2)
    assert [p[1] for p in batch[k1].points] == [0.0, 1.0]
    assert [p[1] for p in batch[k2].points] == [6.0, 8.0] and batch[k2].next_cursor == 5
    assert batch[("missing", "z")].points == ()


def test_concurrent_append_and_incremental_reads() -> None:
    store = SeriesStore(max_points_per_series=500, chunk_size=64)
    key = ("run", "A")
    done = threading.Event()

    def writer() -> None:
        for i in range(3000):
            store.append(key, i * 100, float(i))
        done.set()

    wt = threading.Thread(target=writer)
    wt.start()
    cursor = 0
    collected: list[tuple[int, float]] = []
    while not done.is_set():
        s = store.slice(key, cursor)
        collected.extend(s.points)
        cursor = s.next_cursor
        if cursor < s.first_available_cursor:
            cursor = s.first_available_cursor
    wt.join(timeout=5.0)
    tail = store.slice(key, cursor)
    if not tail.evicted_before:
        collected.extend(tail.points)
    assert all(store.count(key) <= 500 for _ in [0])
    times = [t for t, _ in store.slice(key).points]
    assert times == sorted(times)
    assert store.stats.retained_points <= 500
