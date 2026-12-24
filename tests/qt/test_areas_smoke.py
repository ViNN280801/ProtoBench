"""Smoke tests of the session areas, the bottom dock and the profile manager."""

from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path

import pytest
from PySide6.QtCore import QAbstractItemModel, QAbstractListModel, QModelIndex, Qt
from PySide6.QtWidgets import (
    QToolButton,
    QAbstractButton,
    QAbstractItemView,
    QApplication,
    QComboBox,
    QDialog,
    QGroupBox,
    QLabel,
    QLineEdit,
    QTabBar,
    QWidget,
)
from pytestqt.qtbot import QtBot

from protobench.app import build
from protobench.application.settings.app_keys import language_key
from protobench.presentation.areas.exchange_dock import ExchangeDock
from protobench.presentation.areas.plots import PlotsArea
from protobench.presentation.areas.profiles_window import ProfilesWindow
from protobench.presentation.areas.programs import ProgramsArea
from protobench.presentation.areas.protocol_editor import ProtocolArea
from protobench.presentation.areas.terminal import TerminalArea
from protobench.presentation.context import UiContext

pytestmark = pytest.mark.qt

KEY_LIKE = re.compile(r"^[a-z_]+(\.[a-z0-9_]+)+$")
AREA_SIZES = ((480, 320), (1920, 1080))

Factory = Callable[[UiContext], QWidget]

FACTORIES: dict[str, Factory] = {
    "exchange": lambda ctx: ExchangeDock(ctx),
    "terminal": lambda ctx: TerminalArea(ctx),
    "protocol": lambda ctx: ProtocolArea(ctx),
    "programs": lambda ctx: ProgramsArea(ctx),
    "plots": lambda ctx: PlotsArea(ctx),
    "profiles": lambda ctx: ProfilesWindow(ctx),
}


@pytest.fixture
def ctx(qtbot: QtBot, tmp_path: Path) -> UiContext:
    app = QApplication.instance()
    assert isinstance(app, QApplication)
    context = build(app, tmp_path / "s.ini")
    return context


def header_texts(model: QAbstractItemModel | None) -> list[str]:
    """Horizontal header labels of a model."""
    if model is None or isinstance(model, QAbstractListModel):
        return []
    texts: list[str] = []
    for column in range(model.columnCount(QModelIndex())):
        value = model.headerData(column, Qt.Orientation.Horizontal, Qt.ItemDataRole.DisplayRole)
        texts.append(value if isinstance(value, str) else "")
    return texts


def visible_texts(root: QWidget) -> list[str]:
    """Every user-visible string below ``root``: texts, tips, names, headers, items."""
    texts: list[str] = []
    for widget in (root, *root.findChildren(QWidget)):
        texts += [widget.toolTip(), widget.accessibleName(), widget.windowTitle()]
        if isinstance(widget, (QLabel, QAbstractButton, QGroupBox)):
            texts.append(widget.text() if not isinstance(widget, QGroupBox) else widget.title())
        if isinstance(widget, QLineEdit):
            texts += [widget.placeholderText(), widget.text()]
        if isinstance(widget, QComboBox):
            texts += [widget.itemText(i) for i in range(widget.count())]
        if isinstance(widget, QTabBar):
            texts += [widget.tabText(i) for i in range(widget.count())]
        if isinstance(widget, QAbstractItemView):
            texts += header_texts(widget.model())
    return [text for text in texts if text]


def assert_translated(root: QWidget, ctx: UiContext) -> None:
    """No visible text looks like a dictionary key, and no key was missing."""
    bad = [text for text in visible_texts(root) if KEY_LIKE.match(text)]
    assert bad == []
    assert ctx.translator.missing == frozenset()


@pytest.mark.parametrize("name", sorted(FACTORIES))
def test_areas_in_all_languages_themes_and_sizes(qtbot: QtBot, ctx: UiContext, name: str) -> None:
    widget = FACTORIES[name](ctx)
    qtbot.addWidget(widget)
    widget.show()
    is_dialog = isinstance(widget, QDialog)
    hint = widget.minimumSizeHint()
    sizes = ((hint.width(), hint.height()), (1600, 1000)) if is_dialog else AREA_SIZES
    for language in ("ru", "en"):
        ctx.settings.set(language_key(language), language)
        ctx.translator.set_language(language)
        for theme in ("light", "dark"):
            ctx.themes.apply(theme)
            retranslate = getattr(widget, "retranslate")  # noqa: B009
            retranslate()
            for width, height in sizes:
                widget.resize(width, height)
                QApplication.processEvents()
                assert_translated(widget, ctx)
                assert widget.isVisible()


def test_hidden_parts_start_hidden(qtbot: QtBot, ctx: UiContext) -> None:
    terminal = TerminalArea(ctx)
    programs = ProgramsArea(ctx)
    qtbot.addWidget(terminal)
    qtbot.addWidget(programs)
    assert terminal.target_row.isHidden()
    terminal.set_server_mode(True)
    assert not terminal.target_row.isHidden()
    assert programs.prompt.isHidden()
    assert programs.prompt.property("role") == "banner"
    assert all(not button.isEnabled() for button in programs.buttons.values())


def test_not_implemented_callback(qtbot: QtBot, ctx: UiContext) -> None:
    calls: list[int] = []
    plots = PlotsArea(ctx, on_not_implemented=lambda: calls.append(1))
    silent = PlotsArea(ctx)
    qtbot.addWidget(plots)
    qtbot.addWidget(silent)
    plots.action.click()
    assert len(plots.canvases) == 1
    silent.action.click()
    assert calls == []


def test_terminal_repeat_toggle_is_one_button_that_releases_itself(
    qtbot: QtBot, ctx: UiContext
) -> None:
    calls: list[int] = []
    terminal = TerminalArea(ctx, on_not_implemented=lambda: calls.append(1))
    qtbot.addWidget(terminal)
    toggle = terminal.repeat_toggle
    assert toggle.objectName() == "terminal_repeat_toggle"
    assert toggle.isCheckable() and not toggle.isChecked()
    assert toggle.text() == ctx.t("terminal.repeat.start")
    assert terminal.findChild(QWidget, "terminal_repeat_start") is None
    assert terminal.findChild(QWidget, "terminal_repeat_stop") is None
    toggle.click()
    assert not calls and not toggle.isEnabled() and not toggle.isChecked()
    toggle.setChecked(True)
    assert toggle.text() == ctx.t("terminal.repeat.stop")
    assert terminal.mode.itemText(0) == "HEX"


def test_exchange_dock_buttons_and_detail_pane(qtbot: QtBot, ctx: UiContext) -> None:
    calls: list[int] = []
    dock = ExchangeDock(ctx, on_not_implemented=lambda: calls.append(1))
    qtbot.addWidget(dock)
    dock.show()
    names = ("exchange_filter", "exchange_copy", "exchange_save", "exchange_float")
    for name in names:
        button = dock.findChild(QToolButton, name)
        assert button is not None
        assert button.toolTip() and button.accessibleName() and not button.icon().isNull()
        button.click()
    assert not calls and dock.isFloating()
    assert dock.detail.isVisible() and dock.decode.isChecked()
    assert dock.detail_title.text() == ctx.t("exchange.detail.title")
    dock.decode.setChecked(False)
    assert not dock.detail.isVisible()
    assert dock.view.isColumnHidden(5)
    dock.decode.setChecked(True)
    assert dock.detail.isVisible()
    assert not dock.view.isColumnHidden(5)
    dock.detail_copy.click()
    assert not calls


def test_protocol_status_header_has_a_tooltip_and_no_text(qtbot: QtBot, ctx: UiContext) -> None:
    area = ProtocolArea(ctx)
    qtbot.addWidget(area)
    item = area.model.horizontalHeaderItem(0)
    assert item.text() == "" and item.toolTip() == ctx.t("protocol.column.problem")
