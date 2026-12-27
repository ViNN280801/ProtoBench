"""Observation runs independently of the active channel and of UI filters."""

from pathlib import Path

import pytest
from pytestqt.qtbot import QtBot

from protobench.application.exchange import Exchange
from protobench.application.observation import Source
from protobench.application.settings import app_keys
from protobench.domain.transport import Rx, Tx
from protobench.presentation.context import UiContext
from protobench.presentation.main_window import MainWindow
from protobench.presentation.observation import ObservationWindow

pytestmark = pytest.mark.qt


def test_observe_pause_dump_filter_reopen_and_export(
    qtbot: QtBot, ui_ctx: UiContext, tmp_path: Path
) -> None:
    exchange = Exchange("s")
    source = Source("s", "Bench", manufacturer="Acme", address="COM4")
    window = ObservationWindow(ui_ctx, lambda: [(source, exchange)], "s")
    qtbot.addWidget(window)
    window.show()
    columns = window.column_menu()
    columns.actions()[8].trigger()
    assert window.table.isColumnHidden(8)
    columns.actions()[8].trigger()
    assert not window.table.isColumnHidden(8)
    window.start.click()
    assert not window.devices.isEnabled()
    output = tmp_path / "run.pbtrace"
    window.record_to(output)
    window.pause.click()
    exchange.post(Tx(1, b"abc", 8))
    exchange.post(Rx(2, b"xyz", matched_tx_id=8))
    qtbot.waitUntil(lambda: window.model.rowCount() == 2)
    window.table.selectRow(0)
    assert "61 62 63" in window.hex_view.toPlainText()
    window.related.click()
    assert window.table.currentIndex().row() == 1
    window.filters.query.setText("xyz")
    qtbot.waitUntil(lambda: window.model.rowCount() == 1)
    window.stop_recording()
    qtbot.waitUntil(lambda: not window.writing)
    window.start.click()
    assert window.devices.isEnabled()
    subset = tmp_path / "subset.pbtrace"
    window.export_to(subset)
    qtbot.waitUntil(lambda: not window.busy)
    assert ui_ctx.trace_files is not None
    visible = ui_ctx.trace_files.read(subset, lambda: False)
    assert visible.filtered and [r.raw for r in visible.records] == [b"xyz"]
    window.filters.reset()
    window.open_path(output)
    qtbot.waitUntil(lambda: not window.busy and window.model.rowCount() == 2)
    assert [r.raw for r in window.model.rows] == [b"abc", b"xyz"]
    window.filters.manufacturer.setText("other")
    qtbot.waitUntil(lambda: window.model.rowCount() == 0)
    window.filters.reset()
    qtbot.waitUntil(lambda: window.model.rowCount() == 2)
    window.open_path(tmp_path / "missing")
    qtbot.waitUntil(lambda: not window.busy)
    assert window.model.rowCount() == 2
    window.close()


def test_main_menu_uses_existing_sessions_and_tracks_language(
    qtbot: QtBot, ui_ctx: UiContext
) -> None:
    ui_ctx.settings.set(app_keys.CONFIRM_EXIT, False)
    main = MainWindow(ui_ctx)
    qtbot.addWidget(main)
    main.observe_action.trigger()
    window = main.observation
    assert window and window.isVisible()
    assert window.devices.count() == 1
    new = main.new_session()
    assert new and window.devices.count() == 2
    main.rename_session(new, "Meter")
    assert "Meter" in window.devices.itemText(1)
    main.close_current_session()
    assert window.devices.count() == 1
    ui_ctx.translator.set_language("ru")
    assert window.windowTitle() == ui_ctx.t("observation.title")
    window.start.click()
    assert window.live
    main.observe_action.trigger()
    assert main.observation is window
    main.shutdown()
    assert not window.live


def test_observer_will_not_follow_edited_address(qtbot: QtBot, ui_ctx: UiContext) -> None:
    exchange = Exchange("s")
    source = Source("s", "Meter", address="COM1")
    window = ObservationWindow(ui_ctx, lambda: [(source, exchange)], "s")
    qtbot.addWidget(window)
    window.start.click()
    source = Source("s", "Meter", address="COM2")
    window.refresh()
    assert not window.live
    window.close()
