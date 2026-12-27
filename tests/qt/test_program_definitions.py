"""Author a program on the Programs tab with no pre-existing program file."""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import Mock

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication
from PySide6.QtTest import QTest
from pytestqt.qtbot import QtBot

from protobench.app import build
from protobench.application.experiment_editor import default_experiment
from protobench.application.protocol_editor import Row
from protobench.application.settings.app_keys import CONFIRM_EXIT
from protobench.domain.devices import ChannelKind
from protobench.domain.model.experiment import RecordStep, Series, SeriesSource, StepKind
from protobench.domain.model.layout import Field
from protobench.domain.model.protocol import Command, Protocol
from protobench.domain.program.runner import RunState
from protobench.domain.transport import ChannelState, TxStatus
from protobench.presentation.areas.programs import ProgramsArea
from protobench.presentation.context import UiContext
from protobench.presentation.main_window import MainWindow
from qt.test_connection_panel import fake_channel_session
from qt.layout_probe import clipped_widgets
from qt.test_areas_smoke import assert_translated
from qt.test_w26_program_tab import make_area, s5_like_tree

pytestmark = pytest.mark.qt


@pytest.fixture
def ctx(qtbot: QtBot, tmp_path: Path) -> UiContext:
    app = QApplication.instance()
    assert isinstance(app, QApplication)
    return build(app, tmp_path / "settings.ini")


def test_from_default_to_bound_role_and_recorded_reply(
    qtbot: QtBot, ctx: UiContext, tmp_path: Path
) -> None:
    area, clock, timer, handle, *_ = make_area(
        qtbot, ctx, tree=default_experiment().to_tree(), auto_status=None
    )
    handle.current_snap = Protocol((), (Command("read", response=(Field("level", "f32"),)),))
    area.show()
    panel = area.definitions
    area.property_tabs.setCurrentWidget(panel)
    QTest.mouseClick(panel.edit, Qt.MouseButton.LeftButton)
    role = panel.dialog
    assert role is not None
    role.identifier.setText("probe")
    role.title.setText("Probe")
    role.timeout.setText("250")
    role.ok.click()
    assert area.editor.model.roles[0].id == "probe"
    assert area.bindings() == {"probe": "sess-1"}
    area.undo_button.click()
    assert area.bindings() == {"meter": "sess-1"}
    area.redo_button.click()
    assert area.editor.model.roles[0].response_timeout_ms == 250

    panel.category.setCurrentIndex(2)
    panel.add.click()
    series = panel.dialog
    assert series is not None
    series.identifier.setText("reading")
    series.unit.setText("V")
    series.command.setCurrentIndex(series.command.findText("read"))
    assert series.field.findText("level") >= 0
    series.field.setCurrentIndex(series.field.findText("level"))
    series.ok.click()
    assert area.editor.model.series[0].source == SeriesSource("probe", "read", "level")
    area.property_tabs.setCurrentIndex(0)
    area.add_kind_actions[StepKind.SEND].trigger()
    command = area.properties_panel.widgets["command"]
    command.setCurrentText("read")
    QTest.keyClick(command, Qt.Key.Key_Return)
    area.add_kind_actions[StepKind.RECORD].trigger()
    assert not area.editor.static_issues()
    path = tmp_path / "program.json"
    assert area.save_to_path(path).ok
    assert area.open_from_path(path, discard=True)
    area.buttons["run"].click()
    timer.advance_to(clock.now_ns)
    assert area.controller.state == RunState.RUNNING
    assert handle.sent[0].command_id == "read"
    assert not any(button.isEnabled() for button in (panel.add, panel.edit, panel.remove))
    handle.txs[0].finish(TxStatus.ANSWERED, {"level": 5.0})
    timer.advance_to(clock.now_ns)
    assert area.controller.state.value == RunState.FINISHED.value
    runner = area.controller.service.runner
    assert runner is not None and runner.scope["probe.read.level"] == 5.0
    assert any(entry.kind == "record" and entry.detail == "reading" for entry in runner.journal)
    assert panel.edit.isEnabled()
    area.property_tabs.setCurrentWidget(panel)
    panel.remove.click()
    assert panel.error.text() and area.editor.model.series


@pytest.mark.parametrize("category", [0, 1, 2])
@pytest.mark.parametrize("theme", ["light", "dark"])
def test_dialog_layout_language_switch_and_cancel(
    qtbot: QtBot, ctx: UiContext, category: int, theme: str
) -> None:
    ctx.themes.apply(theme)
    area, *_ = make_area(qtbot, ctx)
    area.show()
    panel = area.definitions
    area.property_tabs.setCurrentWidget(panel)
    panel.category.setCurrentIndex(category)
    panel.add.click()
    dialog = panel.dialog
    assert dialog is not None
    try:
        dialog.identifier.setText("bad id")
        dialog.ok.click()
        assert dialog.error.text()
        for language in ("ru", "en"):
            ctx.translator.set_language(language)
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


@pytest.mark.parametrize(
    ("kind", "initial"),
    [("float", 3.25), ("int", 12), ("bool", True), ("string", "a\u00a0b\nc"), ("string", "")],
)
def test_variable_initial_value_and_removal(
    qtbot: QtBot, ctx: UiContext, kind: str, initial: object
) -> None:
    area, *_ = make_area(qtbot, ctx)
    area.show()
    panel = area.definitions
    area.property_tabs.setCurrentWidget(panel)
    panel.category.setCurrentIndex(1)
    panel.add.click()
    dialog = panel.dialog
    assert dialog is not None
    dialog.identifier.setText("temperature")
    dialog.value_type.setCurrentIndex(dialog.value_type.findData(kind))
    dialog.unit.setText("C")
    dialog.initialized.click()
    if kind == "bool":
        dialog.boolean.click()
    elif kind == "string":
        dialog.string.setPlainText(str(initial))
    else:
        dialog.value.setText("inf")
        dialog.ok.click()
        assert dialog.error.text() and not area.editor.document.modified
        dialog.value.setText(str(initial))
    dialog.ok.click()
    var = area.editor.model.variables[-1]
    assert var.id == "temperature" and var.unit == "C" and var.type.value == kind
    assert var.initial == initial and type(var.initial) is type(initial)
    panel.edit.click()
    dialog = panel.dialog
    assert dialog is not None
    dialog.initialized.click()
    dialog.ok.click()
    assert area.editor.model.variables[-1].initial is None
    panel.remove.click()
    assert area.editor.model.variables[-1].id != "temperature"
    area.undo_button.click()
    area.undo_button.click()
    assert area.editor.model.variables[-1] == var


def test_role_binding_and_expression_series(qtbot: QtBot, ctx: UiContext) -> None:
    area, *_ = make_area(qtbot, ctx)
    area.show()
    panel = area.definitions
    area.property_tabs.setCurrentWidget(panel)
    panel.edit.click()
    role = panel.dialog
    assert role is not None
    role.title.setText("Reading device")
    role.ok.click()
    assert area.editor.model.roles[0].cleanup
    panel.add.click()
    role = panel.dialog
    assert role is not None
    role.identifier.setText("other")
    role.protocol.setCurrentIndex(role.protocol.findText("meter_proto"))
    role.timeout.setText("0")
    role.ok.click()
    assert role.error.text()
    role.timeout.clear()
    role.ok.click()
    assert not area.bindings().get("other")
    area.property_tabs.setCurrentIndex(0)
    combo = area.binding_panel.combo_for_role("other")
    assert combo is not None
    combo.setCurrentIndex(combo.findData("sess-1"))
    assert area.bindings()["other"] == "sess-1"
    area.property_tabs.setCurrentWidget(panel)
    panel.edit.click()
    role = panel.dialog
    assert role is not None
    role.protocol.setCurrentText("new_proto")
    role.ok.click()
    assert not area.bindings().get("other")
    panel.remove.click()
    assert "other" not in area.bindings()
    panel.category.setCurrentIndex(2)
    panel.add.click()
    series = panel.dialog
    assert series is not None
    series.identifier.setText("adjusted")
    series.source.setCurrentIndex(1)
    series.expression.setPlainText("s1 + wl")
    series.base.setCurrentIndex(series.base.findData("s1"))
    series.ok.click()
    item = area.editor.model.series[-1]
    assert item.expression == "s1 + wl" and item.base == "s1" and not item.source
    panel.edit.click()
    series = panel.dialog
    assert series is not None
    series.source.setCurrentIndex(0)
    series.command.setCurrentText("read")
    series.field.setCurrentText("level")
    series.ok.click()
    current = area.editor.model.series[-1]
    assert current.source == SeriesSource("meter", "read", "level") and not current.expression
    panel.remove.click()
    assert area.editor.model.series[-1].id == "s1"


@pytest.mark.parametrize("chosen", ["second", "third"])
def test_record_primary_change_preserves_other_series(
    qtbot: QtBot, ctx: UiContext, chosen: str
) -> None:
    tree = s5_like_tree()
    tree["series"].extend([{"id": "second", "expression": "1"}, {"id": "third", "expression": "2"}])
    tree["program"] = [{"kind": "record", "id": "point", "series": ["s1", "second"]}]
    area, *_ = make_area(qtbot, ctx, tree=tree)
    area.show()
    combo = area.properties_panel.widgets["series"]
    combo.setCurrentIndex(combo.findData(chosen))
    record = area.editor.model.program[0]
    assert isinstance(record, RecordStep)
    assert record.series == (chosen, "s1" if chosen == "second" else "second")
    area.undo_button.click()
    restored = area.editor.model.program[0]
    assert isinstance(restored, RecordStep) and restored.series == ("s1", "second")


def test_record_add_and_remove_other_series_by_keyboard(qtbot: QtBot, ctx: UiContext) -> None:
    tree = s5_like_tree()
    tree["series"].append({"id": "adjusted", "expression": "s1 + 2"})
    tree["program"] = [{"kind": "record", "id": "point", "series": ["s1"]}]
    area, *_ = make_area(qtbot, ctx, tree=tree)
    area.show()
    for expected in (("s1", "adjusted"), ("s1",)):
        choices = area.properties_panel.widgets["additional_series"]
        choices.setCurrentRow(0)
        QTest.keyClick(choices, Qt.Key.Key_Space)
        point = area.editor.model.program[0]
        assert isinstance(point, RecordStep) and point.series == expected
    area.undo_button.click()
    restored = area.editor.model.program[0]
    assert isinstance(restored, RecordStep) and restored.series == ("s1", "adjusted")


def test_pause_and_stale_draft_cannot_modify_definitions(qtbot: QtBot, ctx: UiContext) -> None:
    area, clock, timer, *_ = make_area(qtbot, ctx, tree=default_experiment().to_tree())
    area.show()
    panel = area.definitions
    area.property_tabs.setCurrentWidget(panel)
    panel.edit.click()
    dialog = panel.dialog
    assert dialog is not None
    dialog.title.setText("stale")
    area.add_kind_actions[StepKind.WAIT].trigger()
    dialog.ok.click()
    assert dialog.error.text() and area.editor.model.roles[0].title != "stale"
    dialog.cancel.click()
    area.buttons["run"].click()
    timer.advance_to(clock.now_ns)
    area.buttons["pause"].click()
    timer.advance_to(clock.now_ns)
    assert area.controller.state == RunState.PAUSED
    assert not any(button.isEnabled() for button in (panel.add, panel.edit, panel.remove))
    area.buttons["stop"].click()


def test_missing_source_field_is_identified_and_can_be_corrected(
    qtbot: QtBot, ctx: UiContext
) -> None:
    area, *_ = make_area(qtbot, ctx)
    area.show()
    panel = area.definitions
    area.property_tabs.setCurrentWidget(panel)
    panel.category.setCurrentIndex(2)
    panel.add.click()
    dialog = panel.dialog
    assert dialog is not None
    dialog.identifier.setText("reading")
    dialog.command.setCurrentText("read")
    dialog.ok.click()
    assert dialog.field.property("invalid") and not area.editor.document.modified
    dialog.field.setCurrentText("signal")
    dialog.ok.click()
    assert area.editor.model.series[-1].id == "reading"


def check_scaled_dialogs(settings: Path) -> None:
    app = QApplication([])
    ctx = build(app, settings)
    area = ProgramsArea(ctx)
    area.show()
    assert area.devicePixelRatioF() == 2.0
    panel = area.definitions
    area.property_tabs.setCurrentWidget(panel)
    for theme in ("light", "dark"):
        ctx.themes.apply(theme)
        for language in ("ru", "en"):
            ctx.translator.set_language(language)
            for category in range(3):
                panel.category.setCurrentIndex(category)
                panel.add.click()
                dialog = panel.dialog
                assert dialog is not None
                if category == 2:
                    dialog.source.setCurrentIndex(1)
                for width, height in ((400, 320), (1200, 800)):
                    dialog.resize(width, height)
                    app.processEvents()
                    assert clipped_widgets(dialog) == []
                dialog.cancel.click()
    area.shutdown()


def test_definition_dialogs_at_double_scale(tmp_path: Path) -> None:
    root = Path(__file__).resolve().parents[2]
    env = {
        **os.environ,
        "QT_SCALE_FACTOR": "2",
        "QT_QPA_PLATFORM": "offscreen",
        "PYTHONPATH": os.pathsep.join(
            [str(root / "tests"), str(root / "src"), os.environ.get("PYTHONPATH", "")]
        ),
    }
    probe = (
        "import sys, pathlib\n"
        "from qt.test_program_definitions import check_scaled_dialogs\n"
        "check_scaled_dialogs(pathlib.Path(sys.argv[1]))"
    )
    result = subprocess.run(
        [sys.executable, "-c", probe, str(tmp_path / "scale.ini")],
        env=env,
        timeout=60,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr


def test_main_window_protocol_id_controls_binding_and_real_run(
    qtbot: QtBot, ctx: UiContext
) -> None:
    ctx.channel_sessions = fake_channel_session
    ctx.settings.set(CONFIRM_EXIT, False)
    window = MainWindow(ctx)
    qtbot.addWidget(window)
    window.show()
    tab = window.tab_for(window.sessions.sessions[0])
    area = tab.programs
    tab.work.setCurrentWidget(area)
    try:
        tab.protocol.change(Row(), "protocol.id", "thermometer")
        panel = tab.panel
        panel.set_kind(ChannelKind.TCP_CLIENT)
        panel.net_host.setText("127.0.0.1")
        panel.net_port.setValue(31415)
        panel.connect_button.click()
        channel = panel.channel
        assert channel is not None
        qtbot.waitUntil(lambda: channel.state is ChannelState.OPEN)
        assert not area.bindings().get("meter")
        combo = area.binding_panel.combo_for_role("meter")
        assert combo is not None and combo.findData(channel.session_id) == -1
        area.property_tabs.setCurrentWidget(area.definitions)
        area.definitions.edit.click()
        dialog = area.definitions.dialog
        assert dialog is not None
        assert dialog.protocol.findText("thermometer") >= 0
        dialog.protocol.setCurrentIndex(dialog.protocol.findText("thermometer"))
        dialog.ok.click()
        window._sync_program_sessions()
        assert area.bindings() == {"meter": ""}
        area.property_tabs.setCurrentIndex(0)
        combo = area.binding_panel.combo_for_role("meter")
        assert combo is not None
        combo.setCurrentIndex(combo.findData(channel.session_id))
        assert area.bindings().get("meter") == channel.session_id
        area.add_kind_actions[StepKind.WAIT].trigger()
        tab.protocol.change(Row(), "protocol.id", "different")
        assert not area.start_run()
        assert not area.active and area.problem_label.text()
        mismatch = area.binding_panel.table.item(0, 5)
        assert mismatch is not None and mismatch.text() != ctx.t("programs.bind.compat.ok")
        tab.history.stack.undo()
        restored = area.binding_panel.table.item(0, 5)
        assert restored is not None and restored.text() == ctx.t("programs.bind.compat.ok")
        combo = area.binding_panel.combo_for_role("meter")
        assert combo is not None
        combo.setCurrentIndex(0)
        window._sync_program_sessions()
        assert not area.bindings().get("meter")
    finally:
        window.shutdown()
        window._closing_confirmed = True
        window.close()


@pytest.mark.parametrize("recording", [False, True])
@pytest.mark.parametrize("missing", ["command", "field", "binding", "session"])
def test_main_window_refuses_incomplete_setup_before_first_send(
    qtbot: QtBot,
    ctx: UiContext,
    monkeypatch: pytest.MonkeyPatch,
    recording: bool,
    missing: str,
) -> None:
    from integration.w26_s5_fixtures import protocol_tree

    ctx.channel_sessions = fake_channel_session
    ctx.settings.set(CONFIRM_EXIT, False)
    window = MainWindow(ctx)
    qtbot.addWidget(window)
    window.show()
    tab = window.tab_for(window.sessions.sessions[0])
    area = tab.programs
    tab.work.setCurrentWidget(area)
    runs = Mock()
    runs.prepare.return_value.ready = False
    try:
        tab.protocol.change(Row(), "protocol.id", "meter_proto")
        tab.protocol.change(Row(), "commands", protocol_tree()["commands"])
        panel = tab.panel
        panel.set_kind(ChannelKind.TCP_CLIENT)
        panel.net_host.setText("127.0.0.1")
        panel.net_port.setValue(31415)
        panel.connect_button.click()
        channel = panel.channel
        assert channel is not None
        qtbot.waitUntil(lambda: channel.state is ChannelState.OPEN)
        assert area.bindings()["meter"] == channel.session_id
        sent = Mock(wraps=channel.send_command)
        monkeypatch.setattr(channel, "send_command", sent)
        ctx.runs = runs if recording else None
        first = area.add_step_of_kind(StepKind.SEND)
        assert first and area.editor.update_step(first, command="start")
        if missing == "binding":
            combo = area.binding_panel.combo_for_role("meter")
            assert combo is not None
            combo.setCurrentIndex(0)
            window._sync_program_sessions()
            assert area.bindings() == {"meter": ""}
            expected = ctx.t("experiment.unbound_role", role="meter")
        elif missing == "session":
            area.set_bindings({"meter": "closed"})
            expected = ctx.t("experiment.session_closed", role="meter", session="closed")
        elif missing == "command":
            second = area.add_step_of_kind(StepKind.SEND)
            assert second and area.editor.update_step(second, command="missing_command")
            expected = ctx.t("experiment.compat_command", role="meter", command="missing_command")
        else:
            source = SeriesSource("meter", "read", "missing_field")
            assert area.editor.change_definition(None, Series("reading", source=source)) is None
            assert area.add_step_of_kind(StepKind.RECORD)
            expected = ctx.t(
                "experiment.compat_field", role="meter", command="read", field="missing_field"
            )
        assert not area.start_run()
        sent.assert_not_called()
        runs.prepare.assert_not_called()
        assert expected in area.problem_label.text()
        assert not area.active and area.controller.state == RunState.IDLE
    finally:
        window.shutdown()
        window._closing_confirmed = True
        window.close()


def test_hold_rebind_refuses_identical_commands_from_wrong_protocol(
    qtbot: QtBot, ctx: UiContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    from protobench.application.programs import ChannelSessionHandle
    from protobench.presentation.program_tab.panels import SessionChoice

    tree = default_experiment().to_tree()
    tree["program"] = [{"id": "s", "kind": "send", "send": {"role": "meter", "command": "read"}}]
    area, clock, timer, old, *_ = make_area(qtbot, ctx, tree=tree, auto_status=None)
    area.show()
    protocol = Protocol((), (Command("read"),))
    old.current_snap = protocol
    channel = fake_channel_session("candidate")
    channel.open()
    channel.drain_control()
    candidate = ChannelSessionHandle(channel, "program", protocol)
    sent = Mock(wraps=channel.send_command)
    monkeypatch.setattr(channel, "send_command", sent)
    try:
        area.set_handles({old.session_id: old, channel.session_id: candidate})
        area.set_session_choices(
            [SessionChoice(channel.session_id, "Replacement", protocol_id="other")]
        )
        assert area.start_run()
        timer.advance_to(clock.now_ns + 2_000_000_000)
        assert area.controller.state == RunState.HOLD
        combo = area.hold_panel.rebind_combo
        combo.setCurrentIndex(combo.findData(channel.session_id))
        area.hold_panel.rebind_button.click()
        sent.assert_not_called()
        assert area.bindings()["meter"] == old.session_id
        assert area.controller.state == RunState.HOLD
        assert "other" in area.hold_panel.rebind_feedback_label.text()
    finally:
        area.shutdown()
        channel.close()
        channel.drain_control()
