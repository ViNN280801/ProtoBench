"""Ownership of the event-loop timer used for program execution."""

from unittest.mock import create_autospec

from PySide6.QtCore import QEvent
from PySide6.QtWidgets import QApplication, QWidget
from pytestqt.qtbot import QtBot

from protobench_engine.runner import RunState
from protobench_ui import create_context, create_workspace
from protobench_ui.application.experiment_editor_run import ProgramRunController
from protobench_ui.presentation.areas.programs import ProgramsArea
from protobench_ui.presentation.program_tab.qt_timer import QtTimer


def test_removing_workspaces_releases_owned_timers(qapp: QApplication) -> None:
    for _ in range(2):
        initial = set(qapp.findChildren(QtTimer))
        host = QWidget()
        workspace = create_workspace(create_context(), host)
        workspace.new_session()
        owned = set(qapp.findChildren(QtTimer)) - initial
        assert len(owned) == 2
        host.deleteLater()
        qapp.sendPostedEvents(host, QEvent.Type.DeferredDelete)
        qapp.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        assert owned.isdisjoint(qapp.findChildren(QtTimer))


def test_active_run_releases_timer_after_cleanup(qtbot: QtBot, qapp: QApplication) -> None:
    initial = set(qapp.findChildren(QtTimer))
    controller = create_autospec(ProgramRunController, instance=True)
    controller.state = RunState.STOPPING
    area = ProgramsArea(create_context())
    area.controller = controller
    qtbot.addWidget(area)
    area.shutdown()
    controller.force_release_handles.assert_not_called()
    (owned,) = set(qapp.findChildren(QtTimer)) - initial
    qtbot.waitUntil(lambda: controller.force_release_handles.called)
    controller.force_release_handles.assert_called_once()
    qapp.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    assert owned not in qapp.findChildren(QtTimer)


def test_injected_timer_remains_usable_after_shutdown(qtbot: QtBot) -> None:
    timer = QtTimer()
    try:
        area = ProgramsArea(create_context(), timer=timer)
        qtbot.addWidget(area)
        area.shutdown()
        fired: list[bool] = []
        timer.call_at(0, lambda: fired.append(True))
        qtbot.waitUntil(lambda: bool(fired), timeout=1000)
    finally:
        timer.close()
        timer.deleteLater()
