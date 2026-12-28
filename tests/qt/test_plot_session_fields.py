"""Session reply plots use real fields and never consume samples from a program."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from unittest.mock import Mock

import pytest
from PySide6.QtWidgets import QApplication
from pytestqt.qtbot import QtBot

from protobench.app import build
from protobench.application.series_store import SeriesStore
from protobench.domain.model.experiment import (
    ExperimentDocument,
    PlotAxis,
    PlotBinding,
    PlotCurve,
    ProtocolRef,
    Role,
    Series,
    SeriesSource,
)
from protobench.domain.plot_settings import PlotSettings
from protobench.presentation.areas.plots import PlotsArea
from protobench.presentation.plots.exchange import MAX_FIELDS, PREVIEW_SAMPLES

pytestmark = pytest.mark.qt


@pytest.fixture
def plots(qtbot: QtBot, tmp_path: Path) -> Iterator[PlotsArea]:
    app = QApplication.instance()
    assert isinstance(app, QApplication)
    area = PlotsArea(build(app, tmp_path / "plots.ini"))
    qtbot.addWidget(area)
    area.show_workspace()
    area.show()
    yield area
    area.shutdown()


def test_empty_workspace_guides_user_to_terminal(plots: PlotsArea, qtbot: QtBot) -> None:
    plots.receive_fields("read", {"ok": True, "raw": "5", "a": float("nan")}, 0)
    plots.receive_fields("read", {"x": float("inf"), "big": 10**500}, 1)
    assert plots.field_combo.count() == 0
    assert plots.card.isVisible() and not plots.field_combo.isVisible()
    with qtbot.waitSignal(plots.terminal_requested):
        plots.action.click()
    with qtbot.waitSignal(plots.terminal_requested):
        plots.add_plot.click()
    assert not plots.canvases


def test_choose_a_field_and_follow_only_that_command(plots: PlotsArea) -> None:
    plots.receive_fields("measure", {"state": 2, "signal": -3.25}, 1_000_000_000)
    plots.receive_fields("status", {"signal": 222}, 1_500_000_000)
    assert not plots.canvases
    assert plots.field_combo.isVisible() and plots.field_combo.count() == 3
    plots.field_combo.setCurrentIndex(1)
    assert "measure" in plots.field_combo.currentText()
    assert "signal" in plots.field_combo.currentText()
    plots.action.click()
    (canvas,) = plots.canvases
    (curve,) = canvas.settings.curves
    assert PlotSettings.from_dict(canvas.settings.to_dict()) == canvas.settings
    assert curve.field == "signal"
    assert canvas.series.points(curve.id) == ((0.0, -3.25),)
    assert curve.marker != "none"
    (x0, x1), (y0, y1) = canvas.vb.viewRange()
    assert x0 < 0.0 < x1 and y0 < -3.25 < y1
    plots.receive_fields("status", {"signal": 999}, 1_750_000_000)
    plots.receive_fields("measure", {"signal": 2.0, "new": 4}, 2_000_000_000)
    plots.flush()
    plots.flush()
    assert canvas.series.points(curve.id) == ((0.0, -3.25), (1.0, 2.0))
    (x0, x1), (y0, y1) = canvas.vb.viewRange()
    assert x0 < 0.0 < 1.0 < x1 and x1 - x0 < 2.0
    assert y0 < -3.25 < 2.0 < y1
    assert plots.field_combo.currentIndex() == 1
    assert plots._metrics[0][1].accessibleName() == "2"
    plots.field_combo.setCurrentIndex(2)
    plots.add_plot.click()
    other = plots.canvases[-1]
    assert other.series.points(other.settings.curves[0].id) == ((0.5, 222.0), (0.75, 999.0))
    plots.remove_button.click()
    assert list(plots.canvases) == [canvas]
    plots.reset_fields()
    assert len(plots.canvases) == 0
    assert plots.card.isVisible()
    assert plots.field_combo.count() == 0


def test_program_and_session_fields_do_not_mix(plots: PlotsArea) -> None:
    doc = ExperimentDocument(
        id="measurement",
        name="Measurement",
        app_version="0.1.0.0",
        roles=(Role("meter", ProtocolRef("meter")),),
        series=(Series("signal", source=SeriesSource("meter", "read", "signal")),),
    )
    store = SeriesStore()
    assert store.append(("run", "signal"), 500_000_000, 4.0)
    plots.bind_recording(doc, Mock(store=store, run_id="run", t0_mono_ns=0))
    plots.receive_fields("read", {"signal": 2.25}, 100_000_000)
    assert plots.field_combo.count() == 2
    plots.action.click()
    plots.field_combo.setCurrentIndex(1)
    plots.add_plot.click()
    program, exchange = plots.canvases
    assert program.series.points("signal") == ((0.5, 4.0),)
    assert exchange.series.points(exchange.settings.curves[0].id) == ((0.0, 2.25),)
    plots.reset_fields()
    assert plots.canvases == (program,)
    assert plots.field_combo.count() == 1
    assert program.series.points("signal") == ((0.5, 4.0),)


def test_history_before_first_plot_is_bounded_and_localized(plots: PlotsArea) -> None:
    for i in range(PREVIEW_SAMPLES + 3):
        plots.receive_fields("read", {"value": i}, i)
    plots.receive_fields("other", {str(i): i for i in range(MAX_FIELDS + 5)}, 1_000_000)
    assert not plots.canvases and plots.field_combo.count() == MAX_FIELDS
    for language in ("ru", "en"):
        plots._ctx.translator.set_language(language)
        assert "value" in plots.field_combo.currentText()
        assert not plots._ctx.translator.missing
    plots.add_plot.click()
    (canvas,) = plots.canvases
    points = canvas.series.points(canvas.settings.curves[0].id)
    assert len(points) == PREVIEW_SAMPLES
    assert points[0][1] == 3 and points[-1][1] == PREVIEW_SAMPLES + 2


def test_declared_time_plot_opens_lazily_and_reuses_canvas_on_repeat(plots: PlotsArea) -> None:
    plots.hide()
    doc = ExperimentDocument(
        id="reading",
        name="Reading",
        app_version="0.1.0.0",
        roles=(Role("meter", ProtocolRef("meter")),),
        series=(Series("signal", source=SeriesSource("meter", "read", "value")),),
        plots=(
            PlotBinding(
                "measurement",
                x=PlotAxis(time="run"),
                y=(PlotCurve("trace", "signal"),),
                title="Measurement",
            ),
        ),
    )
    store = SeriesStore()
    assert store.append(("first", "signal"), 1_200_000_000, 2.5)
    assert store.append(("next", "signal"), 1_500_000_000, 1.75)
    plots.bind_recording(doc, Mock(store=store, run_id="first", t0_mono_ns=1_000_000_000))
    QApplication.processEvents()
    assert not plots.canvases
    plots.show()
    QApplication.processEvents()
    (canvas,) = plots.canvases
    assert canvas.settings.title_text == "Measurement"
    assert canvas.series.points("trace") == ((0.2, 2.5),)
    plots.hide()
    plots.bind_recording(doc, Mock(store=store, run_id="next", t0_mono_ns=1_000_000_000))
    plots.show()
    QApplication.processEvents()
    assert list(plots.canvases) == [canvas]
    assert canvas.series.points("trace") == ((0.5, 1.75),)
    plots.remove_button.click()
    plots.hide()
    plots.show()
    assert not plots.canvases


def test_hidden_plot_consumes_replies_without_rendering(plots: PlotsArea) -> None:
    plots.receive_fields("read", {"value": 1.5}, 0)
    plots.action.click()
    (canvas,) = plots.canvases
    plots.hide()
    for i in range(10):
        plots.receive_fields("read", {"value": i}, (i + 1) * 1_000_000)
    plots._tick()
    assert len(canvas.series.points(canvas.settings.curves[0].id)) == 11
    assert plots._metrics[0][1].accessibleName() == "1.5"
    plots.show()
    plots._tick()
    assert plots._metrics[0][1].accessibleName() == "9"
