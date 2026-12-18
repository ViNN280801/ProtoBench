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
    assert tab.details_overlay.isVisible()
    assert tab.details.parentWidget() is tab.details_overlay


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
    assert QApplication.focusWidget() is tab.panel.details_button


def test_details_open_state_is_shared_by_session_tabs(
    qtbot: QtBot, tab: SessionTab, ui_ctx: UiContext
) -> None:
    other = make_tab(qtbot, ui_ctx)
    select_device(tab)
    select_device(other)
    tab.show_details()
    assert other.details.isVisible()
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
