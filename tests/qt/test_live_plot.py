"""The live graph previews actual values without altering other plots or starting requests."""

from __future__ import annotations

from collections.abc import Iterator
import math
from unittest.mock import Mock

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from pytestqt.qtbot import QtBot

from protobench.application.photometer_example import (
    photometer_program_model,
    photometer_protocol_draft,
)
from protobench.application.protocol_editor import Row
from protobench.application.series_store import SeriesStore
from protobench.application.settings.app_keys import CONFIRM_EXIT
from protobench.domain.receive.fields import BlockValue
from protobench.domain.receive.stream import Received
from protobench.domain.transport import Frame
from protobench.domain.validation import issue
from protobench.presentation.areas.plots import PlotsArea
from protobench.presentation.context import UiContext
from protobench.presentation.main_window import MainWindow
from protobench.presentation.plots.exchange import PREVIEW_SAMPLES
from protobench.presentation.plots.live_buffer import LiveSeries
from protobench.presentation.plots.live_sources import HISTORY_LIMIT
from protobench.presentation.session_tab import SessionTab

pytestmark = pytest.mark.qt


@pytest.fixture
def plots(qtbot: QtBot, ui_ctx: UiContext) -> Iterator[PlotsArea]:
    area = PlotsArea(ui_ctx)
    qtbot.addWidget(area)
    area.show_workspace()
    area.show()
    yield area
    area.shutdown()


def test_preview_and_cancel_preserve_main_plot(plots: PlotsArea, qtbot: QtBot) -> None:
    plots.receive_fields("measure", {"a": 1.25, "b": 7}, 0)
    plots.action.click()
    (original,) = plots.canvases
    before = original.settings
    plots.field_combo.setCurrentIndex(1)
    QTest.mouseClick(plots.live_button, Qt.MouseButton.LeftButton)
    dialog = plots.live_dialog
    assert dialog is not None and not dialog.isModal() and dialog.isVisible()
    assert not dialog.timer.isActive()
    plots.live_button.click()
    assert dialog is plots.live_dialog
    assert dialog.source.currentIndex() == 1
    canvas = dialog.canvas
    assert list(canvas.curves["b"].getData()[1]) == [7]
    plots.receive_fields("measure", {"a": 3.5, "b": 9}, 1_000_000_000)
    dialog.grid.click()
    assert list(canvas.curves["b"].getData()[1]) == [7]
    assert not canvas.grid_major_x.isVisible()
    dialog.reset.click()
    assert canvas.grid_major_x.isVisible()
    QTest.keyClick(dialog, Qt.Key.Key_Escape)
    qtbot.waitUntil(lambda: plots.live_dialog is None)
    assert plots.canvases == (original,) and original.settings == before
    assert plots.field_combo.currentIndex() == 1 and not plots.undo_stack.count()


def test_refresh_pause_and_switch_equal_field_names(plots: PlotsArea, qtbot: QtBot) -> None:
    plots.live_button.click()
    dialog = plots.live_dialog
    assert dialog is not None and not dialog.primary.isEnabled() and dialog.empty.isVisible()
    plots.receive_fields("read", {"value": "5", "flag": True}, 1)
    assert dialog.source.count() == 0
    plots.receive_fields("read", {"value": 0}, 0)
    plots.receive_fields("other", {"value": 11}, 0)
    assert dialog.source.count() == 2 and dialog.primary.isEnabled()
    assert not dialog.timer.isActive()
    QTest.mouseClick(dialog.primary, Qt.MouseButton.LeftButton)
    canvas = dialog.canvas
    assert dialog.timer.isActive()
    plots.receive_fields("read", {"value": 1}, 1_000_000_000)
    qtbot.waitUntil(lambda: canvas.series.last_x("value") == 1.0)
    assert list(canvas.curves["value"].getData()[1]) == [0, 1]

    dialog.primary.click()
    assert not dialog.source.isEnabled()
    for i in range(2, 620):
        plots.receive_fields("read", {"value": i}, i * 1_000_000_000)
        if i % 40 == 0:
            dialog.refresh()
    dialog.color.setCurrentIndex(2)
    dialog.stroke.setCurrentIndex(1)
    dialog.marker.setCurrentIndex(2)
    dialog.width_box.setValue(4)
    assert list(canvas.curves["value"].getData()[1]) == [0, 1]
    assert canvas.curves["value"].opts["symbol"] == "s"
    pen = canvas.curves["value"].opts["pen"]
    assert pen.widthF() == 4 and pen.style() == Qt.PenStyle.DashLine
    assert canvas.settings.curves[0].color_slot == 2
    dialog.primary.click()
    assert dialog.source.isEnabled()
    dialog.seconds.setValue(10)
    start, end = canvas.vb.viewRange()[0]
    assert 608 < start < 609 and end > 619
    dialog.seconds.setValue(0)
    assert canvas.vb.viewRange()[0][0] < 0
    dialog.source.setCurrentIndex(1)
    assert list(canvas.curves["value"].getData()[1]) == [11]
    dialog.source.setCurrentIndex(0)
    assert list(canvas.curves["value"].getData()[1]) == list(range(620))
    dialog.grid.click()
    assert not canvas.grid_major_x.isVisible()
    canvas.pause_auto_scroll()
    dialog.follow.click()
    assert not canvas.auto_scroll_paused
    dialog.dismiss.click()
    assert not dialog.timer.isActive() and not dialog.primary.isVisible()
    plots.receive_fields("read", {"value": 999}, 620_000_000_000)
    dialog.refresh()
    assert list(canvas.curves["value"].getData()[1]) == list(range(620))
    dialog.dismiss.click()
    assert not plots.canvases and plots.live_dialog is None


def test_program_preview_and_new_run_do_not_mix(plots: PlotsArea) -> None:
    doc = photometer_program_model("Photometer", "0.1.0.0")
    signal = doc.series[0].id
    store = SeriesStore()
    for i in range(300):
        assert store.append(("first", signal), (i + 1) * 1_000_000, float(i))
    plots.bind_recording(doc, Mock(store=store, run_id="first", t0_mono_ns=0))
    plots.action.click()
    plots.live_button.click()
    dialog = plots.live_dialog
    assert dialog is not None
    item = dialog.canvas.curves[signal]
    assert item.getData()[1][-1] == 299
    dialog.primary.click()
    assert store.append(("first", signal), 301_000_000, -2.0)
    dialog.refresh()
    assert item.getData()[1][-1] == -2.0
    plots.reset_fields()
    assert dialog.timer.isActive()
    assert store.append(("second", signal), 900_000_000, 91)
    plots.bind_recording(doc, Mock(store=store, run_id="second", t0_mono_ns=0))
    assert not dialog.timer.isActive()
    assert item.getData()[1][-1] == -2.0
    plots.flush()
    assert plots.canvases[0].series.points(plots.canvases[0].settings.curves[0].id) == (
        (0.9, 91.0),
    )


def test_protocol_before_first_frame_and_session_shutdown(qtbot: QtBot, ui_ctx: UiContext) -> None:
    ui_ctx.settings.set(CONFIRM_EXIT, False)
    window = MainWindow(ui_ctx)
    qtbot.addWidget(window, before_close_func=lambda _: window.shutdown())
    window.use_desktop()
    window.show()
    tab = window.tabs.currentWidget()
    assert isinstance(tab, SessionTab) and window.desktop is not None
    window.desktop.navigate("plots")
    tab.plots.live_button.click()
    dialog = tab.plots.live_dialog
    assert dialog is not None
    assert tab.protocol._push(photometer_protocol_draft("Photometer", ui_ctx.version), Row(), "new")
    qtbot.waitUntil(lambda: dialog.source.count() > 0, timeout=5000)
    assert dialog.primary.isEnabled() and tab.plots.field_combo.count() == 0
    label = ui_ctx.t("plot_input.exchange", command="measure", field="A")
    dialog.source.setCurrentIndex(dialog.source.findText(label))
    dialog.primary.click()
    assert dialog.readout.text() == ui_ctx.t("live_plot.waiting")
    window.desktop.navigate("terminal")
    assert dialog.isVisible()
    fields = (BlockValue("A", "A", "field", 0, 1, 19, b"\x13", field=True),)
    for error in (issue("receive.error.token"), None):
        reply = Received(b"\x13", b"\x13", 1, problem=error, values=fields, command_id="measure")
        assert tab.panel.channel is not None
        tab.panel.channel._notify(Frame(1, reply.wire, received=reply))
        dialog.refresh()
        assert len(dialog.canvas.series.points("A")) == int(error is None)
    assert list(dialog.canvas.curves["A"].getData()[1]) == [19]
    window.shutdown()
    assert tab.plots.live_dialog is None and not dialog.timer.isActive()


def test_responsive_live_appearance_and_source_removal(plots: PlotsArea, qtbot: QtBot) -> None:
    plots.receive_fields("read", {"signal": 2.5}, 0)
    plots.live_button.click()
    dialog = plots.live_dialog
    assert dialog is not None
    dialog.primary.click()
    dialog.seconds.setValue(120)
    dialog.marker.setCurrentIndex(3)
    dialog.width_box.setValue(3)
    for theme, language in (("light", "en"), ("dark", "ru"), ("lagoon", "ru")):
        plots._ctx.themes.apply(theme)
        plots._ctx.translator.set_language(language)
        plots.retranslate()
        for w, h in ((620, 400), (1280, 800)):
            dialog.resize(w, h)
            qtbot.waitUntil(lambda: dialog.canvas.widget.isVisible())
            assert dialog.options.horizontalScrollBar().maximum() == 0
            assert dialog.canvas.widget.width() > dialog.fontMetrics().height() * 8
            assert dialog.primary.text() == plots._ctx.t("live_plot.pause")
            assert dialog.windowTitle() == plots._ctx.t("live_plot.title")
            assert dialog.seconds.value() == 120 and dialog.timer.isActive()
            assert dialog.canvas.curves["signal"].opts["symbol"] == "d"
            assert list(dialog.canvas.curves["signal"].getData()[1]) == [2.5]
    assert not plots._ctx.translator.missing
    plots.reset_fields()
    assert not dialog.timer.isActive()
    plots.receive_fields("read", {"signal": 7}, 0)
    dialog.reset.click()
    assert list(dialog.canvas.curves["signal"].getData()[1]) == [2.5]


@pytest.mark.parametrize("program", [False, True], ids=["exchange", "program"])
def test_live_bursts_catch_up_once_and_pause_in_place(plots: PlotsArea, program: bool) -> None:
    doc = photometer_program_model("Meter", "0.1.0.0")
    signal = doc.series[0].id
    store = SeriesStore()
    if program:
        plots.bind_recording(doc, Mock(store=store, run_id="run", t0_mono_ns=0))

    def feed(start: int, count: int) -> None:
        for i in range(start, start + count):
            if program:
                assert store.append(("run", signal), i * 1_000_000, float(i))
            else:
                plots.receive_fields("read", {signal: i, "other": -i}, i * 1_000_000)

    feed(0, 1)
    plots.live_button.click()
    dialog = plots.live_dialog
    assert dialog is not None
    dialog.primary.click()
    dialog.timer.stop()
    item = dialog.canvas.curves[signal]
    feed(1, 1200)
    dialog.refresh()
    assert list(item.getOriginalDataset()[1]) == list(range(1201))
    assert item.opts["symbol"] is None
    data = item.getOriginalDataset()[1]
    dialog.refresh()
    assert item.getOriginalDataset()[1] is data
    dialog.primary.click()
    feed(1201, 1200)
    dialog.refresh()
    assert list(item.getOriginalDataset()[1]) == list(range(1201))
    feed(2401, 500)
    dialog.primary.click()
    dialog.timer.stop()
    assert list(item.getOriginalDataset()[1]) == list(range(2901))
    if not program:
        assert plots._exchange._live_key == ("read", signal)
        assert plots._exchange._live_window.maxlen == HISTORY_LIMIT
        assert len(plots._exchange._history[("read", "other")]) == PREVIEW_SAMPLES
        plots.action.click()
        (normal,) = plots.canvases
        assert len(normal.series.points(normal.settings.curves[0].id)) == PREVIEW_SAMPLES
    feed(2901, HISTORY_LIMIT + 3)
    dialog.refresh()
    assert list(item.getOriginalDataset()[1]) == list(range(2904, 2904 + HISTORY_LIMIT))
    assert len(dialog.canvas.series.points(signal)) == HISTORY_LIMIT
    for lang in ("en", "ru"):
        plots._ctx.translator.set_language(lang)
        plots.retranslate()
        assert plots._ctx.t("live_plot.skipped", count=3) in dialog.guide.text()
    dialog.dismiss.click()
    assert plots._exchange._live_key is None
    assert not plots._exchange._live_window
    feed(2904 + HISTORY_LIMIT, 1)
    dialog.refresh()
    assert item.getOriginalDataset()[1][-1] == 2903 + HISTORY_LIMIT
    dialog.dismiss.click()
    assert plots.live_dialog is None


def test_live_active_field_switch_drains_pending_and_stops_capture(plots: PlotsArea) -> None:
    plots.receive_fields("read", {"a": 0, "b": 0}, 0)
    plots.live_button.click()
    dialog = plots.live_dialog
    assert dialog is not None
    dialog.primary.click()
    dialog.timer.stop()
    for i in range(1, 1201):
        plots.receive_fields("read", {"a": i, "b": -i}, i)
    dialog.source.setCurrentIndex(1)
    assert len(dialog.canvas.series.points("b")) == PREVIEW_SAMPLES
    dialog.source.setCurrentIndex(0)
    assert list(dialog.canvas.curves["a"].getOriginalDataset()[1]) == list(range(1201))
    dialog.marker.setCurrentIndex(2)
    dialog.source.setCurrentIndex(1)
    assert dialog.canvas.curves["b"].opts["symbol"] == "s"
    dialog.reset.click()
    assert dialog.canvas.curves["b"].opts["symbol"] is None
    plots.close_live_plot()
    closed = plots.live_dialog
    assert closed is None
    assert not plots._exchange._positions
    assert plots._exchange._live_key is None
    assert not plots._exchange._live_window
    for i in range(1201, 2501):
        plots.receive_fields("read", {"a": i, "b": -i}, i)
    plots.live_button.click()
    reopened = plots.live_dialog
    assert reopened is not None
    assert len(reopened.canvas.series.points("a")) == PREVIEW_SAMPLES


def test_live_line_keeps_timed_extrema_and_full_data_on_zoom(
    plots: PlotsArea, monkeypatch: pytest.MonkeyPatch
) -> None:
    plots.receive_fields("read", {"v": 0}, 0)
    plots.live_button.click()
    dialog = plots.live_dialog
    assert dialog is not None
    dialog.primary.click()
    dialog.timer.stop()
    canvas = dialog.canvas
    item = canvas.curves["v"]
    assert item.opts["symbol"] is None
    assert item.scatter.isVisible()
    special = {1: 20, 2: -30, 4100: 7, 4101: -12, 9998: 88, 9999: -44}
    for i in range(1, HISTORY_LIMIT):
        # Include tied timestamps, a long quiet gap and a spike on the penultimate sample.
        stamp = i // 3 + (200 if i >= 4000 else 0)
        plots.receive_fields("read", {"v": special.get(i, 0)}, stamp * 1_000_000)
    snapshot = Mock(wraps=canvas.series.xs_ys)
    monkeypatch.setattr(canvas.series, "xs_ys", snapshot)
    dialog.refresh()
    dialog.refresh()
    snapshot.assert_called_once_with("v")
    assert not item.scatter.isVisible()
    x, y = item.getOriginalDataset()
    assert len(x) == len(y) == HISTORY_LIMIT
    px, py = item.curve.getData()
    assert len(px) < len(x)
    assert (px[0], py[0]) == (0.0, 0.0)
    peaks = [(t, v) for t, v in zip(px, py, strict=True) if v]
    assert peaks == [(x[i], value) for i, value in special.items()]
    y_min, y_max = canvas.vb.viewRange()[1]
    assert y_min < -44 and y_max > 88
    canvas.pause_auto_scroll()
    canvas.vb.setXRange(1.5, 1.6, padding=0)
    assert list(item.curve.getData()[1]) == list(y)
    dialog.follow.click()
    assert len(item.curve.getData()[1]) < HISTORY_LIMIT
    dialog.marker.setCurrentIndex(1)
    assert len(item.scatter.getData()[1]) == HISTORY_LIMIT
    assert list(item.getOriginalDataset()[1]) == list(y)


def test_live_window_after_a_long_gap_uses_visible_time_scale(plots: PlotsArea) -> None:
    plots.receive_fields("read", {"v": 1}, 0)
    plots.live_button.click()
    dialog = plots.live_dialog
    assert dialog is not None
    dialog.primary.click()
    dialog.timer.stop()
    dialog.seconds.setValue(10)
    peaks = {1500: 1, 3200: 7, 8500: 2}
    for i in range(1, HISTORY_LIMIT):
        plots.receive_fields("read", {"v": peaks.get(i, 0)}, (10_000_000 + i) * 1_000_000)
    dialog.refresh()
    x, y = dialog.canvas.curves["v"].curve.getData()
    assert len(x) < HISTORY_LIMIT
    assert [(t, v) for t, v in zip(x, y, strict=True) if t > 0 and v] == [
        ((10_000_000 + i) / 1000, value) for i, value in peaks.items()
    ]


@pytest.mark.parametrize(
    "values", [(-1e308, 1e308), (1.79e308,), (1e308,), (-1.79e308,), (0.0, 5e-324)]
)
def test_live_unrepresentable_range_retains_measurements(
    plots: PlotsArea, values: tuple[float, ...]
) -> None:
    for i, value in enumerate(values):
        plots.receive_fields("read", {"v": value}, i * 1_000_000_000)
    plots.open_live_plot()
    dialog = plots.live_dialog
    assert dialog is not None
    dialog.primary.click()
    dialog.timer.stop()
    item = dialog.canvas.curves["v"]
    assert tuple(item.getOriginalDataset()[1]) == values
    assert tuple(y for _, y in dialog.canvas.series.points("v")) == values
    assert f"{values[-1]:.7g}" in dialog.readout.accessibleName()
    bottom, top = dialog.canvas.vb.viewRange()[1]
    assert math.isfinite(top - bottom) and bottom < top
    assert not item.isVisible()
    for language in ("en", "ru"):
        plots._ctx.translator.set_language(language)
        assert dialog.canvas.dropped_label.isVisible()
        assert dialog.canvas.dropped_label.text() == plots._ctx.t("live_plot.range_unavailable")
    plots.receive_fields("read", {"v": 5.0}, 100_000_000_000)
    dialog.refresh()
    assert item.isVisible()
    assert not dialog.canvas.dropped_label.isVisible()
    assert tuple(item.getOriginalDataset()[1]) == (*values, 5.0)
    bottom, top = dialog.canvas.vb.viewRange()[1]
    assert bottom < 5.0 < top


def test_live_tail_snapshots_are_isolated_and_rebuild_after_skips(
    plots: PlotsArea, monkeypatch: pytest.MonkeyPatch
) -> None:
    def feed(start: int, stop: int) -> None:
        for i in range(start, stop):
            plots.receive_fields("read", {"v": i}, (i // 3) * 1_000_000)

    feed(0, 1)
    plots.open_live_plot()
    dialog = plots.live_dialog
    assert dialog is not None
    dialog.primary.click()
    dialog.timer.stop()
    item = dialog.canvas.curves["v"]
    feed(1, HISTORY_LIMIT)
    dialog.refresh()
    first_x, first_y = item.getOriginalDataset()
    series = dialog.canvas.series
    assert isinstance(series, LiveSeries)
    snapshot = Mock(wraps=series.snapshot)
    monkeypatch.setattr(series, "snapshot", snapshot)
    full = Mock(wraps=series.xs_ys)
    monkeypatch.setattr(series, "xs_ys", full)

    feed(HISTORY_LIMIT, HISTORY_LIMIT + 50)
    dialog.refresh()
    dialog.refresh()
    snapshot.assert_called_once()
    full.assert_not_called()
    x, y = item.getOriginalDataset()
    assert list(zip(x, y, strict=True)) == list(series.points("v"))
    assert list(y) == list(range(50, HISTORY_LIMIT + 50))
    assert list(first_y) == list(range(HISTORY_LIMIT))
    assert list(first_x) == [(i // 3) / 1000 for i in range(HISTORY_LIMIT)]

    # Two unread batches invalidate the last painted revision.
    for start in (HISTORY_LIMIT + 50, HISTORY_LIMIT + 100):
        feed(start, start + 50)
        assert dialog._input is not None
        assert dialog._histories.pull(dialog._input)
    dialog.canvas.refresh_data()
    full.assert_called_once_with("v")
    assert list(item.getOriginalDataset()[1]) == list(range(150, HISTORY_LIMIT + 150))
    assert list(y) == list(range(50, HISTORY_LIMIT + 50))

    # Losing more than the complete window must discard the previous trace.
    feed(HISTORY_LIMIT + 150, HISTORY_LIMIT * 2 + 153)
    dialog.refresh()
    assert list(item.getOriginalDataset()[1]) == list(
        range(HISTORY_LIMIT + 153, HISTORY_LIMIT * 2 + 153)
    )
    assert full.call_count == 2


def test_live_snapshot_obeys_rejected_rows_and_intervening_writes() -> None:
    from protobench.domain.plot_settings import CurveSettings

    series = LiveSeries(16)
    assert not series.add_series(CurveSettings(id="x", field="x"))
    series.ingest_live("x", [(float(i), -float(i)) for i in range(10)])
    before = (series.series_revision("x"),)
    prior = series.snapshot("x", None, (None, None))
    series.ingest_live("x", [(10.0, 1.0), (8.0, 2.0), (10.0, math.inf)])
    x, y = series.snapshot("x", before, prior)
    assert tuple(zip(x, y, strict=True)) == series.points("x")
    assert len(y) == 11 and y[-1] == 1.0
    assert series.per_series_stats("x").dropped_samples == 2
    before = (series.series_revision("x"),)
    series.ingest_live("x", [(11.0, -1.0)])
    assert series.ingest_values("x", [(11.0, -2.0)]) == 1
    next_x, next_y = series.snapshot("x", before, (x, y))
    assert tuple(zip(next_x, next_y, strict=True)) == series.points("x")
    assert list(next_y[-2:]) == [-1.0, -2.0]
