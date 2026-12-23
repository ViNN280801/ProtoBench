"""Session tab (start card): texts, language and theme combos."""

from __future__ import annotations

from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QComboBox, QFormLayout, QLabel
from pytestqt.qtbot import QtBot

from protobench.app import build
from protobench.application.sessions import Session
from protobench.application.settings import app_keys as keys
from protobench.application.themes import THEME_ORDER
from protobench.domain.devices import ChannelKind, DeviceInfo, ScanResult
from protobench.presentation.context import UiContext
from protobench.presentation.session_tab import SessionTab
from protobench.presentation.undo_qt import QtHistory

pytestmark = pytest.mark.qt


@pytest.fixture
def tab(qtbot: QtBot, ui_ctx: UiContext) -> SessionTab:
    session = Session("s1", "One")
    history = QtHistory(lambda key, args: ui_ctx.t(key, **args))
    widget = SessionTab(ui_ctx, session, history)
    qtbot.addWidget(widget)
    widget.show()
    return widget


def items(combo: QComboBox) -> list[tuple[str, object]]:
    """(text, data) of every combo item."""
    return [(combo.itemText(i), combo.itemData(i)) for i in range(combo.count())]


def test_texts_and_names(tab: SessionTab, ui_ctx: UiContext) -> None:
    assert tab.objectName() == "session_s1"
    assert tab._title.text() == ui_ctx.t("start.title")
    assert tab._hint.text() == ui_ctx.t("start.hint")
    assert tab.language.accessibleName() == ui_ctx.t("start.language")
    assert tab.theme.accessibleName() == ui_ctx.t("start.theme")
    assert tab.session.name == "One"


def test_combos_list_languages_and_themes(tab: SessionTab, ui_ctx: UiContext) -> None:
    assert items(tab.language) == [(ui_ctx.t(f"languages.{lang}"), lang) for lang in keys.LANGUAGES]
    assert items(tab.theme) == [(ui_ctx.t(f"theme.{t}"), t) for t in THEME_ORDER]
    assert tab.language.currentData() == "en"
    assert tab.theme.currentData() == "light"


def test_choosing_theme_writes_setting(tab: SessionTab, ui_ctx: UiContext) -> None:
    tab.theme.setCurrentIndex(tab.theme.findData("sepia"))
    tab.theme.activated.emit(tab.theme.currentIndex())
    assert ui_ctx.settings.get(keys.THEME) == "sepia"


def test_choosing_language_writes_setting(tab: SessionTab, ui_ctx: UiContext) -> None:
    index = tab.language.findData("ru")
    tab.language.setCurrentIndex(index)
    tab.language.activated.emit(index)
    registry_key = ui_ctx.settings.registry.get("ui/language")
    assert registry_key is not None
    assert ui_ctx.settings.text_of(registry_key) == "ru"


def test_programmatic_sync_does_not_write(tab: SessionTab, ui_ctx: UiContext) -> None:
    ui_ctx.settings.set(keys.THEME, "dark")
    before = ui_ctx.settings.get(keys.THEME)
    tab.sync_from_settings()
    assert tab.theme.currentData() == "dark"
    assert ui_ctx.settings.get(keys.THEME) == before


def test_retranslate_switches_language(tab: SessionTab, ui_ctx: UiContext) -> None:
    ui_ctx.translator.set_language("ru")
    tab.retranslate()
    assert tab._title.text() == ui_ctx.t("start.title")
    assert tab.language.currentData() == "ru"
    assert tab.theme.itemText(1) == ui_ctx.t("theme.light")
    label = tab._form.itemAt(0, QFormLayout.ItemRole.LabelRole).widget()
    assert isinstance(label, QLabel)
    assert label.text() == ui_ctx.t("start.language")


def test_invalid_item_data_is_ignored(tab: SessionTab, ui_ctx: UiContext) -> None:
    tab.theme.addItem("broken", 5)
    tab.theme.activated.emit(tab.theme.count() - 1)
    assert ui_ctx.settings.get(keys.THEME) == "light"
    tab.language.addItem("broken", None)
    tab.language.activated.emit(tab.language.count() - 1)


def make_tab(qtbot: QtBot, ctx: UiContext, session_id: str = "other") -> SessionTab:
    history = QtHistory(lambda key, args: ctx.t(key, **args))
    widget = SessionTab(ctx, Session(session_id, "Other"), history)
    qtbot.addWidget(widget)
    widget.show()
    return widget


def test_details_uses_an_overlay_only_when_the_splitter_does_not_fit(
    tab: SessionTab,
) -> None:
    tab.resize(960, 600)
    QApplication.processEvents()
    tab.show_details()

    assert tab.details.isVisible()
    assert tab.details_overlay.isVisible(), (
        tab.splitter.width(),
        tab.panel.minimumSizeHint().width(),
        tab.details.minimumSizeHint().width(),
        tab.work.minimumSizeHint().width(),
        tab._needs_details_overlay(),
    )
    assert tab.details.parentWidget() is tab.details_overlay

    tab.resize(1920, 1080)
    QApplication.processEvents()
    assert tab.details.isVisible()
    assert not tab.details_overlay.isVisible()
    assert tab.details.parentWidget() is tab.splitter
    assert tab.splitter.widget(1) is tab.details

    tab.resize(960, 600)
    QApplication.processEvents()
    needs_overlay = tab._needs_details_overlay()
    assert tab.details_overlay.isVisible() is needs_overlay
    expected_parent = tab.details_overlay if needs_overlay else tab.splitter
    assert tab.details.parentWidget() is expected_parent


def select_device(tab: SessionTab) -> None:
    """Select a scanned device so the details button can receive keyboard focus."""
    kind = ChannelKind.SERIAL
    tab.panel.set_kind(kind)
    tab.bridge._arrived.emit(ScanResult(kind, (DeviceInfo(kind, (), "COM17", "COM17"),)))
    entry = tab.panel.entries()[0]
    tab.panel.select(entry.identity)
    assert tab.panel.current_entry() is not None
    assert tab.panel.details_button.isEnabled()


@pytest.mark.parametrize("use_escape", [True, False], ids=["escape", "close_button"])
def test_details_close_restores_focus_and_open_state(
    tab: SessionTab, ui_ctx: UiContext, use_escape: bool
) -> None:
    select_device(tab)
    tab.resize(960, 600)
    tab.panel.details_button.setFocus()
    tab.show_details()

    assert QApplication.focusWidget() is tab.details.tree
    assert ui_ctx.settings.get(keys.DETAILS_OPEN) is True
    if use_escape:
        QTest.keyClick(tab.details.tree, Qt.Key.Key_Escape)
    else:
        tab.details.close_button.click()

    assert not tab.details.isVisible()
    assert not tab.details_overlay.isVisible()
    assert ui_ctx.settings.get(keys.DETAILS_OPEN) is False
    expected_focus = tab.rail_button if tab._rail_mode else tab.panel.details_button
    assert QApplication.focusWidget() is expected_focus


def test_details_open_state_is_shared_by_session_tabs(
    qtbot: QtBot, tab: SessionTab, ui_ctx: UiContext
) -> None:
    other = make_tab(qtbot, ui_ctx)
    select_device(tab)
    select_device(other)
    settle_tab_size(other, 960)
    other.rail_button.click()
    assert other.panel_overlay.isVisible()
    tab.show_details()
    assert other.details.isVisible()
    assert not other.panel_overlay.isVisible()
    entry = other.panel.current_entry()
    assert entry is not None
    details_entry = other.details._entry
    assert details_entry is not None
    assert details_entry is entry
    assert details_entry.system_name == "COM17"
    assert other.details._title.text() == "COM17"

    other.hide_details()
    assert not tab.details.isVisible()
    assert not other.details.isVisible()

    closed = make_tab(qtbot, ui_ctx, "closed")
    assert not closed.details.isVisible()
    assert keys.DETAILS_OPEN.name not in ui_ctx.settings.profile_texts()


def test_details_open_state_survives_a_context_rebuild(
    qtbot: QtBot, tab: SessionTab, ui_ctx: UiContext
) -> None:
    tab.show_details()
    assert ui_ctx.settings.sync() is None

    app = QApplication.instance()
    assert isinstance(app, QApplication)
    rebuilt = build(app, ui_ctx.settings_path)
    restored = make_tab(qtbot, rebuilt, "restored")
    assert restored.details.isVisible()
    if rebuilt.discovery is not None:
        assert rebuilt.discovery.stop(2.0)


def test_invalid_details_open_state_defaults_to_closed(qtbot: QtBot, settings_file: Path) -> None:
    from protobench.infrastructure.profile_ini import atomic_write, render_ini

    atomic_write(
        settings_file,
        render_ini({"session/details_open": "not-a-boolean"}).encode("utf-8"),
    )
    app = QApplication.instance()
    assert isinstance(app, QApplication)
    ctx = build(app, settings_file)
    widget = make_tab(qtbot, ctx)
    assert not widget.details.isVisible()
    assert ctx.settings.get(keys.DETAILS_OPEN) is False


def settle_tab_size(tab: SessionTab, width: int) -> None:
    tab.resize(width, 600)
    QApplication.processEvents()
    QApplication.processEvents()


def test_connection_rail_replaces_panel_below_1200_and_restores_it(
    tab: SessionTab, ui_ctx: UiContext
) -> None:
    settle_tab_size(tab, 1199)
    assert tab.rail.isVisible()
    assert tab.rail.width() == 40
    assert tab.splitter.sizes()[0] == 40
    assert not tab.panel.isVisible()
    assert tab.rail_button.accessibleName() == ui_ctx.t("action.view_connection_panel")
    assert tab.rail_button.toolTip() == ui_ctx.t("action.view_connection_panel")
    assert not tab.rail_button.icon().isNull()
    assert tab.rail_mark.pixmap() is not None and not tab.rail_mark.pixmap().isNull()

    settle_tab_size(tab, 1200)
    assert not tab.rail.isVisible()
    assert tab.panel.isVisible()
    assert tab.panel.parentWidget() is tab.splitter
    assert not tab.panel_overlay.isVisible()


def test_rail_opens_panel_over_work_and_escape_restores_focus(tab: SessionTab) -> None:
    settle_tab_size(tab, 960)
    tab.rail_button.click()
    assert tab.panel_overlay.isVisible()
    assert tab.panel.parentWidget() is tab.panel_overlay
    assert tab.panel.isVisible()
    assert tab.work.contentsRect().contains(tab.panel_overlay.geometry())
    focus = QApplication.focusWidget()
    assert focus is not None
    assert focus is tab.panel or tab.panel.isAncestorOf(focus)

    QTest.keyClick(tab.panel, Qt.Key.Key_Escape)
    assert not tab.panel_overlay.isVisible()
    assert not tab.panel.isVisible()
    assert tab.panel.parentWidget() is tab.panel_overlay
    assert QApplication.focusWidget() is tab.rail_button


def test_connection_visibility_api_controls_rail_and_panel(tab: SessionTab) -> None:
    settle_tab_size(tab, 960)
    tab.set_connection_panel_visible(False)
    assert not tab.rail.isVisible()
    assert not tab.panel_overlay.isVisible()
    tab.set_connection_panel_visible(True)
    assert tab.rail.isVisible()

    settle_tab_size(tab, 1400)
    tab.set_connection_panel_visible(False)
    assert not tab.panel.isVisible()
    tab.set_connection_panel_visible(True)
    assert tab.panel.isVisible()


def test_connection_mark_is_a_transport_integration_seam(tab: SessionTab) -> None:
    settle_tab_size(tab, 960)
    disconnected = tab.rail_mark.pixmap().toImage()
    tab.set_connection_mark("connected")
    connected = tab.rail_mark.pixmap().toImage()
    assert connected != disconnected


def test_wide_transition_from_open_overlay_restores_full_panel(tab: SessionTab) -> None:
    settle_tab_size(tab, 960)
    tab.rail_button.click()
    assert tab.panel_overlay.isVisible()

    settle_tab_size(tab, 1400)
    assert not tab.panel_overlay.isVisible()
    assert tab.splitter.widget(0) is tab.panel
    assert tab.splitter.widget(1) is tab.details
    assert tab.splitter.widget(2) is tab.work
    assert tab.panel.parentWidget() is tab.splitter
    assert tab.panel.isVisible()
    assert not tab.rail.isVisible()


def test_wide_resize_preserves_a_user_adjusted_panel_width(tab: SessionTab) -> None:
    settle_tab_size(tab, 1400)
    user_width: int = tab.panel.minimumWidth() + 20
    tab.splitter.setSizes([user_width, 0, 1400 - user_width])
    QApplication.processEvents()
    assert tab.splitter.sizes()[0] == user_width

    settle_tab_size(tab, 1500)
    assert tab.splitter.sizes()[0] == user_width


def test_global_hide_closes_an_open_connection_overlay(tab: SessionTab) -> None:
    settle_tab_size(tab, 960)
    tab.rail_button.click()
    assert tab.panel_overlay.isVisible()
    tab.set_connection_panel_visible(False)
    assert not tab.panel_overlay.isVisible()
    assert not tab.panel.isVisible()
    assert not tab.rail.isVisible()


@pytest.mark.parametrize("seed", (17, 29, 43, 71))
def test_connection_rail_chaos_sequences(tab: SessionTab, seed: int) -> None:
    import random

    rng = random.Random(seed)
    history: list[str] = []
    for _step in range(20):
        action = rng.choice(("open", "close", "hide", "show", "narrow", "wide", "mark"))
        history.append(action)
        if action == "open" and tab._connection_visible:
            if tab._rail_mode:
                tab.rail_button.click()
            else:
                tab.panel.setFocus()
        elif action == "close":
            tab.hide_connection_overlay()
        elif action == "hide":
            tab.set_connection_panel_visible(False)
        elif action == "show":
            tab.set_connection_panel_visible(True)
        elif action == "narrow":
            settle_tab_size(tab, 960)
        elif action == "wide":
            settle_tab_size(tab, 1400)
        else:
            tab.set_connection_mark("connected" if rng.randrange(2) else "disconnected")
        QApplication.processEvents()

        if not tab._connection_visible:
            assert not tab.rail.isVisible(), history
            assert not tab.panel.isVisible(), history
            assert not tab.panel_overlay.isVisible(), history
        elif tab._rail_mode:
            assert tab.rail.isVisible(), history
            assert tab.splitter.widget(0) is tab.rail, history
            assert tab.splitter.sizes()[0] == 40, history
            assert tab.panel.isVisible() is tab.panel_overlay.isVisible(), history
        else:
            assert not tab.rail.isVisible(), history
            assert tab.panel.isVisible(), history
            assert tab.splitter.widget(0) is tab.panel, history
        if tab.panel_overlay.isVisible():
            assert tab._rail_mode and tab._connection_visible, history
            assert tab.work.contentsRect().contains(tab.panel_overlay.geometry()), history


@pytest.mark.parametrize("use_escape", [True, False], ids=["escape", "close_button"])
def test_details_from_connection_overlay_restore_the_rail(
    tab: SessionTab, ui_ctx: UiContext, use_escape: bool
) -> None:
    select_device(tab)
    settle_tab_size(tab, 960)
    tab.rail_button.click()
    assert tab.panel_overlay.isVisible()

    tab.show_details()
    assert not tab.panel_overlay.isVisible()
    assert tab.details.isVisible()
    assert tab.details_overlay.isVisible() is tab._needs_details_overlay()
    assert ui_ctx.settings.get(keys.DETAILS_OPEN) is True
    assert QApplication.focusWidget() is tab.details.tree

    if use_escape:
        QTest.keyClick(tab.details.tree, Qt.Key.Key_Escape)
    else:
        tab.details.close_button.click()
    assert not tab.details.isVisible()
    assert not tab.details_overlay.isVisible()
    assert not tab.panel_overlay.isVisible()
    assert ui_ctx.settings.get(keys.DETAILS_OPEN) is False
    assert QApplication.focusWidget() is tab.rail_button


def test_connection_from_details_closes_details_and_escape_restores_focus(
    tab: SessionTab, ui_ctx: UiContext
) -> None:
    select_device(tab)
    settle_tab_size(tab, 960)
    tab.show_details()
    assert tab.details_overlay.isVisible()
    assert ui_ctx.settings.get(keys.DETAILS_OPEN) is True

    tab.rail_button.click()
    assert not tab.details.isVisible()
    assert not tab.details_overlay.isVisible()
    assert ui_ctx.settings.get(keys.DETAILS_OPEN) is False
    assert tab.panel_overlay.isVisible()
    focus = QApplication.focusWidget()
    assert focus is not None
    assert focus is tab.panel or tab.panel.isAncestorOf(focus)

    QTest.keyClick(tab.panel, Qt.Key.Key_Escape)
    assert not tab.panel_overlay.isVisible()
    assert QApplication.focusWidget() is tab.rail_button
