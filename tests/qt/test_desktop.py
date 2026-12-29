"""Navigation exercises the same window composition as the interactive launcher."""

from collections.abc import Iterator
import gc

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, Qt
from PySide6.QtTest import QSignalSpy, QTest
from PySide6.QtWidgets import QDialog, QListWidget
from pytestqt.qtbot import QtBot

from protobench.application.settings import app_keys
from protobench.domain.transport import ChannelState
from protobench.infrastructure.protocol_editor import EditorFiles
from protobench.infrastructure.run_runtime import create_run_coordinator
from protobench.presentation.areas.profiles_window import ProfilesWindow
from protobench.presentation.connection.device_catalog import DeviceCatalog
from protobench.presentation.context import UiContext
from protobench.presentation.desktop import Desktop
from protobench.presentation.main_window import MainWindow
from protobench.presentation.settings_window import SettingsWindow
from qt.layout_probe import clipped_widgets
from qt.test_device_catalog import catalog as catalog

pytestmark = pytest.mark.qt


@pytest.fixture
def desktop(qtbot: QtBot, ui_ctx: UiContext) -> Iterator[Desktop]:
    # A global style change visits even hidden widgets from previous Qt tests.
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    gc.collect()
    ui_ctx.settings.set(app_keys.CONFIRM_EXIT, False)
    ui_ctx.settings.set(app_keys.THEME, "lagoon")
    ui_ctx.themes.apply("lagoon")
    ui_ctx.runs = create_run_coordinator(ui_ctx.settings_path)
    owner = MainWindow(ui_ctx)
    qtbot.addWidget(owner)
    owner.use_desktop()
    owner.resize(960, 600)
    owner.show()
    shell = owner.desktop
    assert shell is not None
    qtbot.waitUntil(owner.run_logs.isEnabled)
    try:
        yield shell
    finally:
        owner.shutdown()


def test_client_has_useful_starting_actions_and_menu(desktop: Desktop) -> None:
    assert desktop.section == "home"
    assert desktop.home.isVisible() and desktop.nav["catalog"].isChecked()
    assert len(desktop.menu.actions()) == 6
    assert not desktop.owner.menuBar().isVisible()
    assert desktop.session.isVisible()
    sessions = desktop.home.findChild(QListWidget, "recent_sessions")
    assert sessions is not None
    previous = sessions.item(0).text()
    desktop.owner.rename_session(desktop.tab.session, "Edited name")
    assert sessions.item(0).text() == sessions.item(0).toolTip() == "Edited name"
    desktop.owner.actions_["edit_undo"].trigger()
    assert sessions.item(0).text() == previous
    desktop.owner.actions_["view_protocol"].trigger()
    assert desktop.tab.protocol.isVisible()
    desktop.owner.actions_["view_connection_panel"].trigger()
    assert desktop.tab.panel.isVisible() and not desktop.tab.protocol.isVisible()


def test_inline_catalog_stages_only_the_active_session(
    catalog: EditorFiles, desktop: Desktop, qtbot: QtBot
) -> None:
    picker = desktop.stack.currentWidget()
    assert isinstance(picker, DeviceCatalog)
    assert not picker.isWindow()
    picker.search.setText("Optical")
    picker.serial_port.setText("COM5")
    assert picker.devices.count() == 1
    desktop.tools["new"].click()
    second = desktop.tab
    assert second.protocol.reference_entry is None
    assert desktop.stack.currentWidget() is not picker
    desktop.owner.tabs.setCurrentIndex(0)
    assert desktop.stack.currentWidget() is picker
    assert picker.search.text() == "Optical"
    desktop.primary.click()
    tab = desktop.tab
    assert tab.protocol.reference_entry == catalog.entries()[0]
    assert desktop.section == "connection" and tab.panel.isVisible()
    calls = QSignalSpy(desktop.primary.clicked)
    QTest.mouseDClick(desktop.primary, Qt.MouseButton.LeftButton)
    QTest.mouseRelease(desktop.primary, Qt.MouseButton.LeftButton)
    assert calls.count() == 0
    assert tab.panel.channel and tab.panel.channel.state == ChannelState.CLOSED
    assert not tab.programs.active and second.protocol.reference_entry is None
    desktop.nav["protocol"].click()
    qtbot.waitUntil(lambda: not desktop.primary.isEnabled())
    desktop.nav["catalog"].click()
    assert desktop.stack.currentWidget() is not picker


def test_theme_switch_updates_catalog_icons_without_replacing_the_selection(
    catalog: EditorFiles, qtbot: QtBot, ui_ctx: UiContext
) -> None:
    ui_ctx.discovery = None
    ui_ctx.channel_sessions = None
    ui_ctx.settings.set(app_keys.CONFIRM_EXIT, False)
    window = MainWindow(ui_ctx)
    qtbot.addWidget(window)
    window.use_desktop()
    window.show()
    desktop = window.desktop
    assert desktop is not None
    picker = desktop.stack.currentWidget()
    assert isinstance(picker, DeviceCatalog)
    picker.search.setText("Meter B")
    picker.serial_port.setText("COM5")
    (search,) = picker.search.actions()
    selected = picker.devices.currentItem()
    assert selected is not None
    example = desktop.tab.example_button
    example_icon = "play" if ui_ctx.icons.has_file("play") else "run"

    for theme in ("nord", "light"):
        ui_ctx.themes.apply(theme)
        assert picker.search.actions() == [search]
        assert picker.devices.currentItem() is selected
        assert picker.serial_port.text() == "COM5"
        icons = {
            "search": search.icon(),
            "settings": picker.parameters.icon(),
            "profile-reset": picker.reset_button.icon(),
            "filter": picker.category.itemIcon(0),
            "conn-profile": selected.icon(),
            example_icon: example.icon(),
        }
        stale = [
            name
            for name, icon in icons.items()
            if icon.pixmap(16).toImage() != ui_ctx.icons.icon(name).pixmap(16).toImage()
        ]
        assert not stale
        badge = picker.class_icon.pixmap()
        assert badge.toImage() == ui_ctx.icons.icon("conn-profile").pixmap(badge.size()).toImage()


def test_inline_settings_finish_once(desktop: Desktop) -> None:
    desktop.nav["plots"].click()
    desktop.tools["settings"].click()
    settings = desktop.stack.currentWidget()
    assert isinstance(settings, SettingsWindow)
    spy = QSignalSpy(settings.finished)
    desktop.primary.click()
    assert spy.count() == 1 and spy.at(0)[0] == QDialog.DialogCode.Accepted.value
    assert desktop.tab.plots.isVisible()
    desktop.owner.open_settings("keys")
    desktop.nav["programs"].click()
    assert desktop.tab.programs.isVisible()
    desktop.owner.actions_["view_layout_protocol"].trigger()
    assert desktop.tab.protocol.isVisible()


def test_listen_from_disconnected_profile_does_not_open_channel(
    desktop: Desktop, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    from threading import Event

    from protobench.application.connection_profiles import ChannelDraft
    from protobench.application.observation import Source
    from protobench.application.observation_external import Emit, External, Request
    from protobench.domain.serial import SerialSettings
    from protobench.presentation.observation_inputs import InputDialog

    started: list[Request] = []

    def listen(request: Request, emit: Emit, stopped: Event) -> None:
        started.append(request)
        stopped.wait(5)

    def pick(dialog: InputDialog) -> int:
        assert dialog.mode.currentData() == "tap"
        qtbot.waitUntil(lambda: dialog.first.findData("COM8") >= 0)
        assert not started and dialog.first.currentIndex() == -1
        dialog.first.setCurrentIndex(0)
        assert not dialog.start.isEnabled()
        dialog.confirm.setChecked(True)
        assert dialog.start.isEnabled()
        return QDialog.DialogCode.Accepted.value

    monkeypatch.setattr(InputDialog, "exec", pick)
    desktop.ctx.external = External(lambda mode: (Source("COM8", "COM8"),), listen)
    panel = desktop.tab.panel
    panel.apply_draft(ChannelDraft(SerialSettings(port="COM8")), None)
    desktop.nav["connection"].click()
    assert desktop.secondary.text() == desktop.ctx.t("observation.external")
    assert desktop.secondary.isEnabled()
    desktop.secondary.click()
    qtbot.waitUntil(lambda: bool(started))
    assert desktop.section == "observation"
    observer = desktop.owner.observation
    assert observer is not None and observer.live
    assert started[0].first.session == "COM8"
    assert panel.channel is not None and panel.channel.state == ChannelState.CLOSED
    observer.start.click()
    qtbot.waitUntil(lambda: not observer.live)
    assert panel.channel.state == ChannelState.CLOSED


def test_hidden_observer_stops_when_its_session_disappears(desktop: Desktop) -> None:
    desktop.owner.new_session()
    desktop.nav["observation"].click()
    view = desktop.owner.observation
    assert view is not None
    view.start.click()
    assert view.live
    desktop.nav["terminal"].click()
    assert view.live and not view.isVisible()
    desktop.owner.close_current_session()
    assert not view.live


def test_hidden_editors_are_revealed_before_actions(
    desktop: Desktop, monkeypatch: pytest.MonkeyPatch
) -> None:
    tab = desktop.tab
    called: list[bool] = []
    monkeypatch.setattr(
        tab.protocol, "file_action", lambda _key: called.append(tab.protocol.isVisible())
    )
    desktop.nav["protocol"].click()
    desktop.nav["settings"].click()
    desktop.owner.actions_["file_open_protocol"].trigger()
    assert called == [True]
    desktop.nav["programs"].click()
    desktop.nav["terminal"].click()
    desktop.nav["programs"].click()
    desktop.nav["connection"].click()
    desktop.owner.actions_["view_programs"].trigger()
    assert tab.programs.isVisible()


def test_profile_acceptance_opens_connection(
    desktop: Desktop, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ProfilesWindow, "exec", lambda self: QDialog.DialogCode.Accepted.value)
    desktop.owner.actions_["session_profiles"].trigger()
    assert desktop.tab.panel.isVisible()


@pytest.mark.parametrize("language", ("ru", "en"))
@pytest.mark.parametrize("theme", ("lagoon", "dark"))
def test_navigation_at_minimum_size(
    desktop: Desktop, qtbot: QtBot, language: str, theme: str
) -> None:
    desktop.ctx.translator.set_language(language)
    desktop.ctx.settings.set(app_keys.THEME, theme)
    for name, button in desktop.nav.items():
        button.click()
        qtbot.wait(15)
        assert desktop.section == ("home" if name == "catalog" else name)
        assert button.isChecked() and button.isVisible()
        assert not clipped_widgets(desktop.owner), (name, clipped_widgets(desktop.owner))
        assert desktop.owner.width() <= 960
    desktop.nav["history"].click()
    QTest.keyClick(desktop.stack.currentWidget(), Qt.Key.Key_Escape)
    assert desktop.stack.currentWidget().isVisible()
