"""The public API in a Qt application with no desktop services or device drivers."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import create_autospec

import pytest
from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QKeySequence
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QProxyStyle,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)
from pytestqt.qtbot import QtBot

from protobench_ui import (
    MainWindow,
    MemorySettingsStore,
    UiContext,
    create_context,
    create_window,
    create_workspace,
)
from protobench_ui.application.devices.ports import DiscoveryService
from protobench_ui.application.settings import app_keys as keys


def test_import_needs_neither_qt_nor_desktop() -> None:
    subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys, protobench_ui\n"
            "assert 'PySide6' not in sys.modules and sys.modules.get('protobench') is None\n"
            "sys.modules['protobench'] = None\n"
            "try:\n"
            "    protobench_ui.create_context()\n"
            "except RuntimeError as error:\n"
            "    assert 'QApplication' in str(error)\n"
            "else:\n"
            "    raise AssertionError('Created a context without an application')",
        ],
        check=True,
        env=dict(os.environ, PYTHONPATH=os.pathsep.join(sys.path)),
        timeout=30,
    )


def test_standalone_edits_a_real_frame(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    context = create_context(language="en", workspace_dir=tmp_path)
    assert isinstance(context, UiContext)
    assert context.channel_sessions is None
    assert context.discovery is None
    assert context.runs is None
    assert context.protocol_files().entries() == ()
    window = create_window(context)
    qtbot.addWidget(window, before_close_func=lambda _: window.shutdown())
    assert isinstance(window, MainWindow) and window.isWindow()
    assert not window.isVisible() and window.desktop is not None
    assert not window.testAttribute(Qt.WidgetAttribute.WA_QuitOnClose)
    with qtbot.waitSignal(window.first_painted):
        window.show()
    assert window.ctx is context
    assert window.desktop.section == "home"
    window.actions_["view_protocol"].trigger()
    editor = window.tab_for(window.sessions.sessions[0]).protocol
    editor.add_command.click()
    assert editor.model.setData(editor.model.index(1, 3), "12 34")
    qtbot.waitUntil(lambda: editor.checked is not None and editor.checked.frame.wire == b"\x12\x34")
    target = tmp_path / "demo.json"

    def pick_file(*_args: object) -> tuple[str, str]:
        return str(target), ""

    monkeypatch.setattr(QFileDialog, "getSaveFileName", pick_file)
    qtbot.waitUntil(window.actions_["file_save"].isEnabled)
    window.actions_["file_save"].trigger()
    qtbot.waitUntil(lambda: target.is_file() and not editor.dirty)
    assert context.protocol_files().read(target).draft.record(editor.row)["code"] == "12 34"
    window.shutdown()
    assert window.close()


def _host_state(app: QApplication) -> tuple[object, ...]:
    return (
        app.applicationName(),
        app.applicationVersion(),
        app.organizationName(),
        app.windowIcon().cacheKey(),
        app.style(),
        app.styleSheet(),
        app.palette().cacheKey(),
        app.quitOnLastWindowClosed(),
    )


def test_embedding_keeps_host_appearance_and_input(qapp: QApplication, qtbot: QtBot) -> None:
    host = QWidget()
    qtbot.addWidget(host)
    layout = QVBoxLayout(host)
    host.setStyleSheet("QSpinBox { padding: 3px; }")
    sibling = QSpinBox(host)
    sibling.setFocusPolicy(Qt.FocusPolicy.WheelFocus)
    layout.addWidget(sibling)
    original_sheet = host.styleSheet()
    before = _host_state(qapp)
    context = create_context(language="en", theme="lagoon")
    workspace = create_workspace(context, host)
    assert workspace.parentWidget() is host and not workspace.isWindow()
    assert not workspace.actions_["view_full_screen"].isEnabled()
    assert workspace.desktop is not None
    layout.addWidget(workspace)
    with qtbot.waitSignal(workspace.first_painted):
        host.show()
    assert sibling.focusPolicy() == Qt.FocusPolicy.WheelFocus
    action = workspace.actions_["file_new_session"]
    assert action.shortcutContext() == Qt.ShortcutContext.WidgetWithChildrenShortcut
    sibling.setFocus()
    QTest.keySequence(sibling, QKeySequence("Ctrl+T"))
    assert workspace.tabs.count() == 1
    action.trigger()
    assert workspace.tabs.count() == 2
    original = action.text()
    context.settings.set(keys.language_key("en"), "ru")
    assert action.text() == context.t("action.file_new_session") != original
    initial = workspace.styleSheet()
    assert initial and context.themes.choice == "lagoon"
    context.settings.set(keys.THEME, "dark")
    assert workspace.styleSheet() != initial and context.themes.theme.id == "dark"
    assert _host_state(qapp) == before
    workspace.shutdown()
    workspace.shutdown()
    assert workspace.close()
    assert host.isVisible() and _host_state(qapp) == before
    assert host.styleSheet() == original_sheet


def test_embedding_preserves_standalone_geometry(qtbot: QtBot, tmp_path: Path) -> None:
    store = MemorySettingsStore()
    host = QWidget()
    qtbot.addWidget(host)
    context = create_context(settings_store=store, workspace_dir=tmp_path)
    context.settings.set(keys.MAIN_GEOMETRY, b"saved geometry")
    workspace = create_workspace(context, host)
    workspace.new_session()
    workspace.shutdown()
    assert context.settings.get(keys.MAIN_GEOMETRY) == b"saved geometry"
    restored = create_context(settings_store=store, workspace_dir=tmp_path)
    second = create_workspace(restored, host)
    assert second.tabs.count() == 2
    second.shutdown()


def test_parent_deletion_stops_injected_discovery(qapp: QApplication) -> None:
    host = QWidget()
    context = create_context()
    discovery = create_autospec(DiscoveryService, instance=True)
    context.discovery = discovery
    workspace = create_workspace(context, host)
    assert workspace.bridge.available
    host.deleteLater()
    qapp.sendPostedEvents(host, QEvent.Type.DeferredDelete)
    discovery.set_listener.assert_called_with(None)
    discovery.stop.assert_called_once()


def test_local_style_outlives_controls_and_is_released_on_removal(qapp: QApplication) -> None:
    host = QWidget()
    context = create_context()
    existing = set(qapp.findChildren(QProxyStyle))
    for theme in ("dark", "light"):
        workspace = create_workspace(context, host)
        workspace.ensurePolished()
        context.settings.set(keys.THEME, theme)
        (proxy,) = set(qapp.findChildren(QProxyStyle)) - existing
        assert proxy.parent() is qapp and proxy.baseStyle().parent() is proxy
        workspace.shutdown()
        workspace.deleteLater()
        qapp.sendPostedEvents(workspace, QEvent.Type.DeferredDelete)
        # Destruction of the root schedules release after all child widgets.
        assert proxy in qapp.findChildren(QProxyStyle)
        qapp.sendPostedEvents(proxy, QEvent.Type.DeferredDelete)
        assert set(qapp.findChildren(QProxyStyle)) == existing


def test_invalid_preferences_do_not_modify_the_store(qapp: QApplication) -> None:
    store = MemorySettingsStore()
    with pytest.raises(ValueError, match="theme"):
        create_context(settings_store=store, theme="unknown")
    with pytest.raises(ValueError, match="language"):
        create_context(settings_store=store, language="unknown")
    assert store.names() == []
