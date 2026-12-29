"""Persistent widths for the resizable columns in the Events and Problems tabs."""

from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication, QTableView
from pytestqt.qtbot import QtBot

from protobench.app import build
from protobench.application.settings import monitor
from protobench.infrastructure.profile_ini import atomic_write, render_ini
from protobench.presentation.areas.exchange_dock import ExchangeDock
from protobench.presentation.context import UiContext

pytestmark = pytest.mark.qt


def _open(qtbot: QtBot, ctx: UiContext) -> ExchangeDock:
    dock = ExchangeDock(ctx)
    qtbot.addWidget(dock)
    dock.resize(960, 400)
    dock.show()
    return dock


def _widths(view: QTableView) -> tuple[int, int]:
    return view.columnWidth(0), view.columnWidth(1)


def test_log_widths_survive_restart_and_reset_with_display_defaults(
    qtbot: QtBot, ui_ctx: UiContext, settings_file: Path
) -> None:
    dock = _open(qtbot, ui_ctx)
    dock.events_list.view.setColumnWidth(0, 173)
    dock.events_list.view.setColumnWidth(1, 219)
    dock.problems_list.view.setColumnWidth(0, 196)
    dock.problems_list.view.setColumnWidth(1, 243)
    ui_ctx.settings.set(monitor.SIZE, 7)
    assert ui_ctx.settings.sync() is None

    app = QApplication.instance()
    assert isinstance(app, QApplication)
    restored = build(app, settings_file)
    reopened = _open(qtbot, restored)
    assert _widths(reopened.events_list.view) == (173, 219)
    assert _widths(reopened.problems_list.view) == (196, 243)

    reopened._reset_view()
    for view in (reopened.events_list.view, reopened.problems_list.view):
        default = view.horizontalHeader().defaultSectionSize()
        assert _widths(view) == (default, default)
    for key in (*monitor.EVENT_WIDTHS, *monitor.PROBLEM_WIDTHS):
        assert not restored.settings.has(key)
    assert restored.settings.get(monitor.SIZE) == 7


def test_only_manual_widths_are_saved(qtbot: QtBot, ui_ctx: UiContext) -> None:
    dock = _open(qtbot, ui_ctx)
    for index, page in enumerate((dock.events_list, dock.problems_list), start=1):
        dock.tabs.setCurrentIndex(index)
        QApplication.processEvents()
        assert page.view.horizontalHeader().stretchLastSection()
        before = page.view.columnWidth(2)
        dock.resize(dock.width() + 120, dock.height())
        QApplication.processEvents()
        assert page.view.columnWidth(2) > before
    keys = (*monitor.EVENT_WIDTHS, *monitor.PROBLEM_WIDTHS)
    assert not any(ui_ctx.settings.has(key) for key in keys)

    dock.events_list.view.setColumnWidth(1, 224)
    assert ui_ctx.settings.get(monitor.EVENT_WIDTHS[1]) == 224
    assert sum(ui_ctx.settings.has(key) for key in keys) == 1
    ui_ctx.settings.set(monitor.PROBLEM_WIDTHS[0], 300)
    assert dock.problems_list.view.columnWidth(0) == 300
    assert dock.events_list.view.columnWidth(1) == 224


def test_invalid_widths_default_independently(qtbot: QtBot, settings_file: Path) -> None:
    values = {
        "exchange/event_time_width": "-1",
        "exchange/event_source_width": "214",
        "exchange/problem_severity_width": "8193",
        "exchange/problem_where_width": "old",
    }
    atomic_write(settings_file, render_ini(values).encode("utf-8"))
    app = QApplication.instance()
    assert isinstance(app, QApplication)

    dock = _open(qtbot, build(app, settings_file))
    events = dock.events_list.view
    problems = dock.problems_list.view
    assert _widths(events) == (events.horizontalHeader().defaultSectionSize(), 214)
    default = problems.horizontalHeader().defaultSectionSize()
    assert _widths(problems) == (default, default)
