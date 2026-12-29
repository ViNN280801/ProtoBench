"""Incremental exchange snapshots and late frame notifications in the Qt table."""

from PySide6.QtCore import QObject
import pytest

from protobench.application.exchange import Exchange, Record
from protobench.domain.receive import Received
from protobench.domain.transport import Frame, Rx
from protobench.presentation.areas.records import Records
from protobench.presentation.context import UiContext

pytestmark = pytest.mark.qt


def _decode(log: Exchange, chunk: int, command: str) -> None:
    received = Received(b"x", b"x", chunk, command_id=command)
    log.post(Frame(chunk, b"x", received=received, chunk_id=chunk))


def test_decode_during_model_reset_reaches_next_refresh(ui_ctx: UiContext) -> None:
    parent = QObject()
    table = Records(ui_ctx, parent)
    log = Exchange("s")
    log.post(Rx(1, b"x", chunk_id=1))
    # Simulate the producer publishing a frame after the snapshot, during its installation.
    table.modelReset.connect(lambda: _decode(log, 1, "late"))

    table.collect([log], reset=True)
    assert table.rows[0].command_id is None
    assert table.collect([log]) == 0
    assert table.rows[0].command_id == "late"


def test_refresh_enriches_only_new_and_changed_rows(ui_ctx: UiContext) -> None:
    visits: list[int] = []

    class CountingExchange(Exchange):
        def _enrich_locked(self, record: Record) -> Record:
            visits.append(record.seq)
            return super()._enrich_locked(record)

    parent = QObject()
    table = Records(ui_ctx, parent)
    log = CountingExchange("s")
    for i in range(1, 1001):
        log.post(Rx(i, b"x", chunk_id=i))
        _decode(log, i, "initial")
    table.collect([log], reset=True)
    visits.clear()

    log.post(Rx(1001, b"x", chunk_id=1001))
    _decode(log, 1001, "new")
    assert table.collect([log]) == 1
    assert visits == [1001]
    assert table.rows[-1].command_id == "new"

    visits.clear()
    _decode(log, 900, "second")
    _decode(log, 900, "third")
    assert table.collect([log]) == 0
    assert [f.command_id for f in table.rows[899].frames] == ["initial", "second", "third"]
    assert table.collect([log]) == 0
    assert visits == [900]


def test_independent_readers_merge_late_decodes_and_skip_filtered_rows(ui_ctx: UiContext) -> None:
    parent = QObject()
    fast = Records(ui_ctx, parent)
    slow = Records(ui_ctx, parent)
    fast.filter.client = "A"
    a, b = Exchange("a"), Exchange("b")
    a.post(Rx(1, b"x", "A", chunk_id=1))
    a.post(Rx(3, b"x", "B", chunk_id=2))
    a.post(Rx(4, b"x", "A", chunk_id=3))
    b.post(Rx(1, b"x", "A", chunk_id=1))
    logs = [a, b]
    fast.collect(logs, reset=True)
    slow.collect(logs, reset=True)
    changed: list[tuple[int, int]] = []
    fast.dataChanged.connect(lambda lo, hi, roles: changed.append((lo.row(), hi.row())))

    _decode(a, 1, "first")
    _decode(a, 2, "hidden")
    fast.collect(logs)
    assert changed == [(0, 0)]
    assert slow.rows[0].command_id is None
    changed.clear()

    _decode(a, 3, "last")
    _decode(a, 1, "again")
    _decode(b, 1, "other")
    b.post(Rx(2, b"x", "A", chunk_id=2))
    _decode(b, 2, "inserted")
    assert fast.collect(logs) == 1
    assert changed == [(0, 1), (3, 3)]
    assert [r.command_id for r in fast.rows] == ["first", "other", "inserted", "last"]
    assert slow.collect(logs) == 1
    assert [r.command_id for r in slow.rows] == ["first", "other", "inserted", "hidden", "last"]
    for table in fast, slow:
        assert [f.command_id for f in table.rows[0].frames] == ["first", "again"]
    changed.clear()
    fast.collect(logs)
    assert not changed


def test_eviction_when_timestamps_reorder_sequences(ui_ctx: UiContext) -> None:
    parent = QObject()
    table = Records(ui_ctx, parent)
    log = Exchange("s", limit=2)
    log.post(Rx(20, b"x", chunk_id=1))
    log.post(Rx(10, b"x", chunk_id=2))
    table.collect([log], reset=True)
    assert [r.seq for r in table.rows] == [2, 1]

    for chunk, timestamp, expected in ((3, 30, [2, 3]), (4, 15, [4, 3]), (5, 40, [4, 5])):
        log.post(Rx(timestamp, b"x", chunk_id=chunk))
        table.collect([log])
        assert [r.seq for r in table.rows] == expected

    log.resize(4)
    log.post(Rx(60, b"x", chunk_id=6))
    log.post(Rx(50, b"x", chunk_id=7))
    table.collect([log])
    assert [r.seq for r in table.rows] == [4, 5, 7, 6]
    log.resize(1)
    table.collect([log])
    assert [r.seq for r in table.rows] == [7]


def test_eviction_and_clear_discard_pending_updates(ui_ctx: UiContext) -> None:
    parent = QObject()
    table = Records(ui_ctx, parent)
    log = Exchange("s", limit=2)
    log.post(Rx(1, b"x", chunk_id=1))
    log.post(Rx(2, b"x", chunk_id=2))
    table.collect([log], reset=True)
    _decode(log, 1, "expired")
    _decode(log, 2, "kept")
    log.post(Rx(3, b"x", chunk_id=3))
    table.collect([log])
    assert [(r.seq, r.command_id) for r in table.rows] == [(2, "kept"), (3, None)]
    assert table.lost == 1

    _decode(log, 3, "cleared")
    log.clear()
    log.post(Rx(4, b"x", chunk_id=3))
    _decode(log, 3, "fresh")
    table.collect([log])
    assert [(r.seq, r.command_id) for r in table.rows] == [(4, "fresh")]
    assert table.lost == 0
