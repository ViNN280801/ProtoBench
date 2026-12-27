"""Real buttons and dialogs on the Program tab."""

from __future__ import annotations

from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication
from pytestqt.qtbot import QtBot

from protobench.app import build
from protobench.domain.model.experiment import GuardAction
from protobench.presentation.context import UiContext
from protobench.domain.program.runner import RunState
from protobench.domain.transport import TxStatus
from qt.layout_probe import clipped_widgets
from qt.test_areas_smoke import assert_translated
from qt.test_w26_program_tab import make_area, s5_like_tree

pytestmark = pytest.mark.qt


@pytest.fixture
def ctx(qtbot: QtBot, tmp_path: Path) -> UiContext:
    app = QApplication.instance()
    assert isinstance(app, QApplication)
    return build(app, tmp_path / "settings.ini")


def test_poll_and_guard_edit_history_and_reopen(
    qtbot: QtBot, ctx: UiContext, tmp_path: Path
) -> None:
    area, *_ = make_area(qtbot, ctx)
    area.show()
    panel = area.monitors
    area.property_tabs.setCurrentWidget(panel)
    panel.add.click()
    poll = panel.dialog
    assert poll is not None
    poll.identifier.setText("poll")
    poll.command.setCurrentText("read")
    poll.period.setText("150")
    poll.timeout.setText("125")
    poll.misses.setText("7")
    poll.during_pause.click()
    poll.params.setPlainText('{"wl": 3.5}')
    poll.ok.click()
    saved = area.editor.model.monitors[0]
    assert saved.id == "poll" and saved.period_ms == 150 and saved.max_misses == 7
    assert not saved.during_pause
    assert saved.send.params_dict() == {"wl": 3.5}
    assert saved.send.role == "meter" and saved.send.command == "read"
    assert saved.send.timeout_ms == 125

    panel.edit.click()
    poll = panel.dialog
    assert poll is not None
    assert poll.period.text() == "150"
    poll.period.setText("200")
    poll.ok.click()
    assert area.editor.model.monitors[0].period_ms == 200
    area.undo_button.click()
    restored = area.editor.model
    assert restored.monitors == (saved,)
    area.redo_button.click()

    guards = area.guards
    area.property_tabs.setCurrentWidget(guards)
    guards.add.click()
    guard = guards.dialog
    assert guard is not None
    guard.identifier.setText("limit")
    guard.when.setPlainText("s1 > 5")
    guard.action.setCurrentIndex(guard.action.findData("pause"))
    guard.message.setPlainText("Check the\nreading")
    guard.ok.click()
    rule = area.editor.model.guards[0]
    assert rule.action == GuardAction.PAUSE and rule.message == "Check the\nreading"
    guards.edit.click()
    guard = guards.dialog
    assert guard is not None and guard.message.toPlainText() == rule.message
    guard.action.setCurrentIndex(guard.action.findData("emergency_stop"))
    guard.ok.click()
    assert area.editor.model.guards[0].action == GuardAction.EMERGENCY_STOP
    before = area.editor.model
    path = tmp_path / "rules.json"
    assert area.save_to_path(path).ok
    guards.remove.click()
    panel.remove.click()
    empty = area.editor.model
    assert not empty.guards and not empty.monitors
    assert area.open_from_path(path, discard=True)
    assert area.editor.model == before
    assert guards.rules.count() == panel.rules.count() == 1


def test_poll_reply_pauses_running_program_without_declared_series(
    qtbot: QtBot, ctx: UiContext
) -> None:
    tree = s5_like_tree()
    tree.pop("series")
    tree.pop("variables")
    tree["roles"][0].pop("cleanup")
    tree["program"] = [{"kind": "wait", "id": "wait", "duration_ms": 10000}]
    area, clock, timer, handle, *_ = make_area(qtbot, ctx, tree=tree, auto_status=None)
    area.show()
    area.property_tabs.setCurrentWidget(area.monitors)
    area.monitors.add.click()
    poll = area.monitors.dialog
    assert poll is not None
    poll.identifier.setText("poll")
    poll.command.setCurrentIndex(poll.command.findText("read"))
    poll.timeout.setText("500")
    poll.expressions.setPlainText('{"wl": "2 + 1"}')
    poll.ok.click()
    area.property_tabs.setCurrentWidget(area.guards)
    area.guards.add.click()
    guard = area.guards.dialog
    assert guard is not None
    guard.identifier.setText("limit")
    guard.when.setPlainText("meter.read.v > 5")
    guard.action.setCurrentIndex(guard.action.findData("pause"))
    guard.ok.click()

    area.buttons["run"].click()
    timer.advance_to(clock.now_ns)
    assert area.controller.state == RunState.RUNNING
    assert handle.sent[0].command_id == "read" and handle.sent[0].params == {"wl": 3}
    assert not area.guards.add.isEnabled()
    handle.txs[0].finish(TxStatus.ANSWERED, {"v": 6})
    timer.advance_to(clock.now_ns)
    assert area.controller.state.value == RunState.PAUSED.value
    for panel in (area.monitors, area.guards):
        assert not any(button.isEnabled() for button in (panel.add, panel.edit, panel.remove))
    area.buttons["stop"].click()
    assert area.guards.edit.isEnabled()


@pytest.mark.parametrize("theme", ["light", "dark"])
@pytest.mark.parametrize("monitor", [True, False])
def test_dialog_layout_language_change_and_cancel(
    qtbot: QtBot, ctx: UiContext, theme: str, monitor: bool
) -> None:
    ctx.themes.apply(theme)
    area, *_ = make_area(qtbot, ctx)
    area.show()
    panel = area.monitors if monitor else area.guards
    area.property_tabs.setCurrentWidget(panel)
    panel.add.click()
    dialog = panel.dialog
    assert dialog is not None
    try:
        dialog.identifier.setText("bad id")
        if monitor:
            dialog.command.setCurrentText("read")
            dialog.period.setText("0")
        else:
            dialog.when.setPlainText("s1 >")
        dialog.ok.click()
        assert dialog.error.text() and dialog.isVisible()
        for language in ("ru", "en"):
            ctx.translator.set_language(language)
            assert dialog.windowTitle() == ctx.t(
                "programs.rules.monitor" if monitor else "programs.rules.guard"
            )
            assert dialog.identifier.text() == "bad id" and dialog.error.text()
            for width, height in ((400, 320), (1200, 800)):
                dialog.resize(width, height)
                QApplication.processEvents()
                assert_translated(dialog, ctx)
                assert clipped_widgets(dialog) == []
        dialog.cancel.click()
        assert not area.editor.document.modified and not area.undo_stack.count()
    finally:
        ctx.themes.apply("light")
        ctx.translator.set_language("en")


@pytest.mark.parametrize("params", ['{"wl":', "[]", '{"a":1,"a":2}', '{"a":NaN}', '{"wl":3}'])
def test_invalid_json_or_conflicting_expression_is_atomic(
    qtbot: QtBot, ctx: UiContext, params: str
) -> None:
    area, *_ = make_area(qtbot, ctx)
    area.show()
    area.monitors.add.click()
    dialog = area.monitors.dialog
    assert dialog is not None
    dialog.identifier.setText("poll")
    dialog.command.setCurrentText("read")
    dialog.params.setPlainText(params)
    dialog.expressions.setPlainText('{"wl":"1"}')
    dialog.ok.click()
    assert dialog.error.text() and not area.editor.document.modified
    dialog.params.clear()
    dialog.ok.click()
    assert area.editor.model.monitors[0].send.params_expr_dict() == {"wl": "1"}


def test_edit_keeps_extra_send_fields_and_large_period(qtbot: QtBot, ctx: UiContext) -> None:
    tree = s5_like_tree()
    send = {
        "role": "meter",
        "command": "read",
        "await": "response",
        "retries": 3,
        "params": {"s": "a\u00a0b"},
    }
    tree["monitors"] = [{"id": "poll", "send": send, "period_ms": 31622400000}]
    area, *_ = make_area(qtbot, ctx, tree=tree)
    area.show()
    area.monitors.edit.click()
    dialog = area.monitors.dialog
    assert dialog is not None and dialog.period.text() == "31622400000"
    dialog.misses.setText("2")
    dialog.ok.click()
    assert area.editor.model.to_tree()["monitors"] == [{**tree["monitors"][0], "max_misses": 2}]
