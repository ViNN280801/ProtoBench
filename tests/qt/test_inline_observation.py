"""Embedded observation stays live when switching panels and handling dialog keys."""

from __future__ import annotations

from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QVBoxLayout, QWidget
from pytestqt.qtbot import QtBot

from protobench.application.exchange import Exchange
from protobench.application.observation import Source
from protobench.application.observation_filters import Filters
from protobench.application.settings import app_keys
from protobench.domain.transport import Rx, Tx
from protobench.presentation.context import UiContext
from protobench.presentation.main_window import MainWindow
from protobench.presentation.observation import ObservationWindow
from qt.layout_probe import clipped_widgets

pytestmark = pytest.mark.qt


def _page(parent: QWidget, ctx: UiContext, events: Exchange) -> ObservationWindow:
    source = Source("s", "Bench", address="COM8", manufacturer="Example")
    page = ObservationWindow(ctx, lambda: [(source, events)], "s", parent)
    page.setParent(parent, Qt.WindowType.Widget)
    page.prepare_workspace()
    page.prepare_workspace()
    layout = QVBoxLayout(parent)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.addWidget(page)
    parent.resize(730, 415)
    parent.show()
    QApplication.processEvents()
    return page


@pytest.mark.parametrize("language", ("ru", "en"))
def test_inline_controls_fit_and_filter_state_survives(
    qtbot: QtBot, ui_ctx: UiContext, language: str
) -> None:
    ui_ctx.themes.apply("lagoon")
    ui_ctx.translator.set_language(language)
    parent = QWidget()
    qtbot.addWidget(parent)
    page = _page(parent, ui_ctx, Exchange("s"))
    try:
        assert not page.isWindow()
        assert not page.open_file.isVisible() and not page.export.isVisible()
        assert page.table.isVisible()
        assert not page.filters.manufacturer.isVisible()
        for w, h in ((1146, 560), (730, 415)):
            parent.resize(w, h)
            # A toolbar changing from one row to two posts a second layout request.
            qtbot.waitUntil(lambda: not clipped_widgets(page))
            assert page.session_label.isVisible() and page.session_label.buddy() is page.devices
            assert page.session_label.text() == ui_ctx.t("observation.session")
            assert page.external.isVisible() and page.external.isEnabled()
            assert page.external.text() == ui_ctx.t("observation_page.source")
            assert page.width() <= w
            assert page.height() <= h
            page.filters.expanded.click()
            page.filters.add_rule("direction", "rx")
            page.filters.manufacturer.setText("meter")
            assert page.filters.expanded.text() == ui_ctx.t("observation_page.active", n=2)
            page.filters.rule_enabled.click()
            assert page.filters.expanded.text() == ui_ctx.t("observation_page.active", n=1)
            page.filters.rule_enabled.click()
            QApplication.processEvents()
            assert page.filters.manufacturer.isVisible() and not page.table.isVisible()
            assert not clipped_widgets(page)
            page.filters.expanded.click()
            assert page.filters.filters().manufacturer == "meter"
            assert page.filters.filters().rules
            assert page.table.isVisible()
            page.filters.clear_button.click()
            assert page.filters.filters() == Filters()
    finally:
        page.shutdown()


def test_theme_switch_refreshes_visible_and_hidden_workspace_icons(
    qtbot: QtBot, ui_ctx: UiContext
) -> None:
    ui_ctx.discovery = None
    ui_ctx.channel_sessions = None
    ui_ctx.settings.set(app_keys.CONFIRM_EXIT, False)
    window = MainWindow(ui_ctx)
    qtbot.addWidget(window)
    window.use_desktop()
    window.show()
    window.activateWindow()
    qtbot.waitUntil(window.isActiveWindow)
    desktop = window.desktop
    assert desktop is not None
    desktop.navigate("observation")
    page = window.observation
    assert page is not None
    query = page.filters.query
    query.setText("meter")
    query.setFocus()
    query.setSelection(1, 3)
    qtbot.waitUntil(query.hasFocus)
    filters = page.filters.filters()
    actions = query.actions()
    (search,) = actions
    panel = desktop.tab.panel
    reference = panel._reference
    controls = (
        (page.external, "session-new"),
        (page.reset_limits, "profile-reset"),
        (page.record, "save"),
        (page.pause, "pause"),
        (page.filters.expanded, "filter"),
        (page.filters.clear_button, "profile-reset"),
        (search, "search"),
        (panel.profile_button, "conn-profile"),
        (panel.reconnect_button, "reconnect"),
        (reference.protocol, "frame-preview"),
        (reference.programs, "run"),
        (reference.devices, "discover"),
    )
    for section, theme in (("observation", "nord"), ("connection", "light")):
        if section == "connection":
            desktop.navigate(section)
        assert page.isVisible() == (section == "observation")
        action = next(a for a in window._theme_group.actions() if a.data() == theme)
        action.trigger()
        QApplication.processEvents()

        assert ui_ctx.themes.choice == theme
        assert window.observation is page
        assert query.actions() == actions
        assert page.filters.filters() == filters
        if page.isVisible():
            assert query.hasFocus() and query.selectedText() == "ete"
        stale = [
            name
            for control, name in controls
            if control.icon().pixmap(16).toImage() != ui_ctx.icons.icon(name).pixmap(16).toImage()
        ]
        assert not stale


def test_inline_escape_during_recording_and_related_rows(
    qtbot: QtBot, ui_ctx: UiContext, tmp_path: Path
) -> None:
    ui_ctx.themes.apply("lagoon")
    parent = QWidget()
    qtbot.addWidget(parent)
    events = Exchange("s")
    page = _page(parent, ui_ctx, events)
    try:
        page.start.click()
        path = tmp_path / "session.pbtrace"
        page.record_to(path)
        qtbot.waitUntil(lambda: page.writing)
        page.pause.click()
        page.filters.expanded.click()
        for target in (page.filters.manufacturer, page.filters.query, page):
            QTest.keyClick(target, Qt.Key.Key_Escape)
        assert page.live and page.writing and page.isVisible()
        page.filters.expanded.setChecked(False)
        events.post(Tx(1, b"abc", 8))
        events.post(Rx(2, b"xyz", matched_tx_id=8))
        qtbot.waitUntil(lambda: page.model.rowCount() == 2)
        page.table.selectRow(0)
        for row in (0, 1):
            direction = page.model.index(row, 3)
            assert page.model.data(direction, Qt.ItemDataRole.DecorationRole) is not None
        assert page.related.isVisible()
        page.related.click()
        assert page.table.currentIndex().row() == 1
        assert page.inspector.text.toPlainText() == "xyz"
        assert not page.inspector.next_page.isVisible()
        events.post(Rx(3, b"a" * 4096 + b"end"))
        qtbot.waitUntil(lambda: page.model.rowCount() == 3)
        page.table.selectRow(2)
        assert page.inspector.next_page.isVisible()
        page.inspector.next_page.click()
        assert page.inspector.text.toPlainText() == "end"
        page.inspector.previous.click()
        assert page.inspector.text.toPlainText() == "a" * 4096
        qtbot.waitUntil(lambda: not clipped_widgets(page))
        page.stop_recording()
        qtbot.waitUntil(lambda: not page.writing)
        assert page.live
        page.start.click()
    finally:
        page.shutdown()
