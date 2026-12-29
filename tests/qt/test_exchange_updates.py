"""Incremental exchange snapshots and late frame notifications in the Qt table."""

from PySide6.QtCore import QObject
import pytest

from protobench.application.exchange import Exchange
from protobench.domain.transport import Rx
from protobench.presentation.areas.records import Records
from protobench.presentation.context import UiContext

pytestmark = pytest.mark.qt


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
