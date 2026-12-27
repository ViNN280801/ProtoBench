"""Every window of the GUI skeleton opens in both languages, in Light and Dark, at the
minimum and at a large size, with no untranslated key on screen (quality gates 4)."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from PySide6.QtCore import QSize
from PySide6.QtWidgets import QAbstractButton, QApplication, QGroupBox, QLabel, QMenu, QWidget
from pytestqt.qtbot import QtBot

from protobench.app import build
from protobench.application.settings.app_keys import CONFIRM_EXIT, THEME, language_key
from protobench.domain.devices import ChannelKind
from protobench.presentation.areas.profiles_window import ProfilesWindow
from protobench.presentation.connection.devices_window import DevicesWindow
from protobench.presentation.context import UiContext
from protobench.presentation.licences_window import LicencesWindow
from protobench.presentation.main_window import MIN_SIZE, MainWindow
from protobench.presentation.settings_window import SettingsWindow

pytestmark = pytest.mark.qt

KEY_LIKE = re.compile(r"^[a-z_]+(\.[a-z0-9_]+)+$")
LARGE = QSize(2400, 1400)


@pytest.fixture
def ctx(qtbot: QtBot, tmp_path: Path) -> Iterator[UiContext]:
    del qtbot
    app = QApplication.instance()
    assert isinstance(app, QApplication)
    context = build(app, tmp_path / "s.ini")
    yield context
    assert context.discovery is not None
    assert context.discovery.stop(2.0)


def visible_texts(root: QWidget) -> Iterator[str]:
    for widget in [root, *root.findChildren(QWidget)]:
        if isinstance(widget, (QLabel, QAbstractButton)):
            yield widget.text()
        elif isinstance(widget, QGroupBox):
            yield widget.title()
        elif isinstance(widget, QMenu):
            yield widget.title()
            yield from (a.text() for a in widget.actions())
        yield widget.toolTip()
        yield widget.accessibleName()


def check(ctx: UiContext, widget: QWidget, minimum: QSize) -> None:
    for lang in ("ru", "en"):
        ctx.settings.set(language_key(lang), lang)
        ctx.translator.set_language(lang)
        for theme in ("light", "dark"):
            ctx.settings.set(THEME, theme)
            ctx.themes.apply(theme)
            for size in (minimum, LARGE):
                widget.resize(size)
                QApplication.processEvents()
                bad = [t for t in visible_texts(widget) if KEY_LIKE.match(t)]
                assert bad == [], (lang, theme, bad)
    assert ctx.translator.missing == frozenset()


def test_main_window_with_real_discovery(qtbot: QtBot, ctx: UiContext) -> None:
    window = MainWindow(ctx)
    qtbot.addWidget(window)
    window.show()
    tab = window.tab_for(window.sessions.current())  # type: ignore[arg-type]
    for kind in (ChannelKind.SERIAL, ChannelKind.ETHERNET, ChannelKind.TCP_SERVER):
        tab.panel.set_kind(kind)

        def scanned(k: ChannelKind = kind) -> bool:
            return window.bridge.last(k) is not None

        qtbot.waitUntil(scanned, timeout=5000)
        assert tab.panel.device_combo.count() >= 1
    tab.show_details()
    assert tab.details.isVisible()
    check(ctx, window, MIN_SIZE)
    assert not tab.programs.buttons["run"].isEnabled()
    assert not window.actions_["program_run"].isEnabled()
    previous = window.statusBar().currentMessage()
    window.actions_["program_run"].trigger()
    assert window.statusBar().currentMessage() == previous
    assert not tab.programs.active
    window.actions_["view_exchange"].setChecked(False)
    assert not window.exchange.isVisible()
    window.actions_["view_connection_panel"].setChecked(False)
    assert not tab.panel.isVisible()
    ctx.settings.set(CONFIRM_EXIT, False)
    window.close()
    assert ctx.discovery is not None and not ctx.discovery.running  # type: ignore[attr-defined]


DIALOGS: dict[str, Callable[[UiContext], QWidget]] = {
    "settings": lambda c: SettingsWindow(c, None, None),
    "licences": lambda c: LicencesWindow(c, None),
    "profiles": lambda c: ProfilesWindow(c, None, None),
    "devices": lambda c: DevicesWindow(c, c.aliases, None),
}


@pytest.mark.parametrize("name", sorted(DIALOGS))
def test_dialogs(qtbot: QtBot, ctx: UiContext, name: str) -> None:
    dialog = DIALOGS[name](ctx)
    qtbot.addWidget(dialog)
    dialog.show()
    check(ctx, dialog, dialog.minimumSizeHint())
