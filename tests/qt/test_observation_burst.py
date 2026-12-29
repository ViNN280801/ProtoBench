"""A paused and filtered view still records both directions in their original order."""

from pathlib import Path

import pytest
from pytestqt.qtbot import QtBot

from observation_samples import ANSWER, QUERY, router_example
from protobench.application.exchange import Exchange
from protobench.domain.devices import ChannelKind
from protobench.domain.transport import Rx, Tx
from protobench.infrastructure.observation import export_trace
from protobench.presentation.context import UiContext
from protobench.presentation.observation import ObservationWindow

pytestmark = pytest.mark.qt


def test_reopen_recording_with_an_unfinished_hex_filter(
    qtbot: QtBot, ui_ctx: UiContext, tmp_path: Path
) -> None:
    source = router_example().source
    log = Exchange(source.session)
    log.channel = ChannelKind.UDP
    window = ObservationWindow(ui_ctx, lambda: [(source, log)], source.session)
    qtbot.addWidget(window)
    window.show()
    window.start.click()
    path = tmp_path / "burst.pbtrace"
    window.size_limit.setValue(1)
    window.segments.setValue(4)
    window.record_to(path)
    window.pause.click()
    window.filters.direction.setCurrentIndex(window.filters.direction.findData("rx"))
    window.filters.mode.setCurrentIndex(1)
    window.filters.query.setText("02")
    payload = ANSWER * 1000
    expected: list[tuple[str, bytes]] = []
    for pair in range(1, 17):
        reply = payload + bytes([pair])
        log.post(Tx(pair * 2, QUERY, pair))
        log.post(Rx(pair * 2 + 1, reply, matched_tx_id=pair))
        expected.extend((("tx", QUERY), ("rx", reply)))

    count = ui_ctx.t("observation.count", shown=16, total=32, lost=0)
    qtbot.waitUntil(lambda: count in window.summary.text())
    assert window.pause.isChecked()
    assert [row.seq for row in window.model.rows] == list(range(2, 33, 2))
    window.pause.click()
    window.stop_recording()
    qtbot.waitUntil(lambda: not window.writing)
    progress = ui_ctx.t(
        "observation.progress", state=ui_ctx.t("observation.writer.done"), count=32, part=2, lost=0
    )
    qtbot.waitUntil(lambda: window.file_status.text() == progress)
    window.start.click()
    assert (tmp_path / "burst.002.pbtrace").is_file()
    window.filters.query.setText("02 A")
    warning = ui_ctx.t("observation.invalid", position=4)
    assert warning in window.summary.text()
    window.open_path(path)
    qtbot.waitUntil(lambda: not window.busy)
    qtbot.waitUntil(lambda: count in window.summary.text())
    assert path.name in window.info.text()
    assert warning in window.summary.text() and not window.export.isEnabled()
    assert [(row.direction, row.raw) for row in window.model.rows] == expected[1::2]

    window.filters.reset()
    qtbot.waitUntil(lambda: window.model.rowCount() == 32)
    assert [(row.direction, row.raw) for row in window.model.rows] == expected
    assert ui_ctx.t("observation.count", shown=32, total=32, lost=0) in window.summary.text()
    assert window.export.isEnabled()
    window.close()


def test_new_dump_does_not_reapply_cleared_times_during_invalid_input(
    qtbot: QtBot, ui_ctx: UiContext, tmp_path: Path
) -> None:
    trace = router_example()
    path = tmp_path / "router.pbtrace"
    export_trace(path, trace)
    log = Exchange(trace.source.session)
    window = ObservationWindow(ui_ctx, lambda: [(trace.source, log)], trace.source.session)
    qtbot.addWidget(window)
    window.start.click()
    window.filters.mode.setCurrentIndex(1)
    window.filters.query.setText("02")
    window.filters.set_range(0, 1)
    window.filters.query.setText("0")
    window.filters.since.check.setChecked(False)
    window.filters.until.check.setChecked(False)
    window.start.click()

    window.open_path(path)
    qtbot.waitUntil(lambda: not window.busy and window.filters.period.isEnabled())
    assert ui_ctx.t("observation.invalid", position=1) in window.summary.text()
    assert window.model.rows == trace.records
    window.filters.query.setText("02")
    window.filters.period.setCurrentIndex(1)
    assert window.filters.filters().before_ns == trace.records[-1].wall_ns
    window.close()
