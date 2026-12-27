from __future__ import annotations

import pytest
from pytestqt.qtbot import QtBot

from protobench.application.settings import app_keys as keys, monitor
from protobench.presentation.main_window import MainWindow
from protobench.presentation.panel_layouts import Layout
from protobench.presentation.context import UiContext


def test_named_and_builtin(qtbot: QtBot, ui_ctx: UiContext) -> None:
    ui_ctx.settings.set(keys.CONFIRM_EXIT, False)
    window = MainWindow(ui_ctx)
    qtbot.addWidget(window)
    window.show()
    layouts = window.layouts
    actions = window.actions_
    actions["view_layout_protocol"].trigger()
    assert not actions["view_connection_panel"].isChecked()
    assert window.exchange.strip.isVisible()
    layouts.save("Workbench")
    with pytest.raises(ValueError):
        layouts.save(" workbench ")
    with pytest.raises(ValueError):
        layouts.save(" ")
    with pytest.raises(ValueError):
        layouts.save(actions.label("view_layout_terminal"))
    actions["view_layout_terminal"].trigger()
    assert not window.exchange.isHidden()
    layouts.apply("Workbench")
    assert window.exchange.strip.isVisible()
    layouts.rename("Workbench", "New name")
    actions["view_layout_measure"].trigger()
    assert window.tab_for(window.sessions.sessions[0]).work.currentIndex() == 3
    actions["view_reset_layout"].trigger()
    assert not window.exchange.isHidden()
    window.close()
    other = MainWindow(ui_ctx)
    qtbot.addWidget(other)
    other.show()
    other.layouts.apply("New name")
    assert other.exchange.strip.isVisible()
    other.layouts.remove("New name")
    assert not ui_ctx.settings.get(monitor.LAYOUTS)
    with pytest.raises(ValueError):
        other.layouts.remove("Builtin")
    other.close()


def test_hostile_saved_layout(qtbot: QtBot, ui_ctx: UiContext) -> None:
    ui_ctx.settings.set(keys.CONFIRM_EXIT, False)
    ui_ctx.settings.set(monitor.LAYOUTS, ("a|0", "a|1|2|3|4|5|6", "b|" + "9" * 900))
    window = MainWindow(ui_ctx)
    qtbot.addWidget(window)
    assert not window.layouts.saved


@pytest.mark.parametrize("language", ["ru", "en"])
def test_new_layout_keeps_status_and_collapsed_exchange_available(
    qtbot: QtBot, ui_ctx: UiContext, language: str
) -> None:
    ui_ctx.settings.set(keys.CONFIRM_EXIT, False)
    ui_ctx.translator.set_language(language)
    ui_ctx.themes.apply("lagoon")
    window = MainWindow(ui_ctx)
    qtbot.addWidget(window)
    window.resize(960, 600)
    window.show()
    qtbot.waitExposed(window)
    dock = window.exchange
    toggle = window.actions_["view_exchange"]
    assert dock.isHidden() and dock.strip.isVisible() and not toggle.isChecked()
    assert window.statusBar().currentMessage() == ui_ctx.t("status.ready")
    assert window.tabs.height() > window.height() * 0.7
    dock.strip_tabs[1].click()
    assert dock.tabs.currentIndex() == 1 and dock.isVisible() and toggle.isChecked()
    dock.collapse.click()
    toggle.trigger()
    assert dock.isVisible() and dock.strip.isHidden()
    window.close()
    reopened = MainWindow(ui_ctx)
    qtbot.addWidget(reopened)
    reopened.show()
    assert reopened.exchange.isVisible() and reopened.exchange.strip.isHidden()


def test_saved_expanded_layout_without_collapse_key_is_preserved(
    qtbot: QtBot, ui_ctx: UiContext
) -> None:
    ui_ctx.settings.set(keys.CONFIRM_EXIT, False)
    ui_ctx.settings.set(monitor.LAST_LAYOUT, Layout("current").pack())
    window = MainWindow(ui_ctx)
    qtbot.addWidget(window)
    window.show()
    assert window.exchange.isVisible() and not window.exchange.strip.isVisible()
