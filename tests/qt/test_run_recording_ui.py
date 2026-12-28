"""Program recording lifecycle at the Qt run controls, with a simulated instrument."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import Mock

import pytest
from PySide6.QtWidgets import QApplication
from pytestqt.qtbot import QtBot

from protobench.app import build
from protobench.application.experiment_editor import EditMode, ExperimentEditor
from protobench.application.run_journal_recovery import read_journal
from protobench.domain.model.experiment import (
    ExperimentDocument,
    ProtocolRef,
    RecordStep,
    Role,
    SendSpec,
    SampleBlock,
    SendStep,
    Series,
    SeriesSource,
    WaitStep,
)
from protobench.domain.program.journal import JOURNAL_FILENAME
from protobench.domain.program.runner import RunState
from protobench.domain.transport import TxStatus
from protobench.domain.validation import issue
from protobench.presentation.areas.programs import ProgramsArea
from protobench.presentation.context import UiContext
from unit.test_w25_support import FakeHandle

pytestmark = pytest.mark.qt


@pytest.fixture
def context(qtbot: QtBot, tmp_path: Path) -> UiContext:
    app = QApplication.instance()
    assert isinstance(app, QApplication)
    return build(app, tmp_path / "settings.ini")


def _area(qtbot: QtBot, context: UiContext, wait_ms: int = 10) -> tuple[ProgramsArea, FakeHandle]:
    model = ExperimentDocument(
        id="measurement",
        name="Measurement",
        app_version="0.1.0.0",
        roles=(Role("meter", ProtocolRef("meter"), response_timeout_ms=100),),
        series=(Series("signal", source=SeriesSource("meter", "read", "v")),),
        program=(
            SendStep(id="read", send=SendSpec("meter", "read")),
            WaitStep(id="wait", duration_ms=wait_ms),
            RecordStep(id="save", series=("signal",)),
        ),
    )
    handle = FakeHandle("session", auto_status=TxStatus.ANSWERED, auto_values={"v": 2.5})
    area = ProgramsArea(
        context,
        editor=ExperimentEditor(model),
        handles={handle.session_id: handle},
        bindings={"meter": handle.session_id},
    )
    qtbot.addWidget(area)
    return area, handle


@pytest.mark.parametrize("action", ["stop", "emergency", "shutdown", "replace"])
def test_pending_start_never_sends_after_cancellation(
    qtbot: QtBot, context: UiContext, action: str
) -> None:
    job = Mock(ready=False, finished=False, problem=None)
    runs = Mock()
    runs.prepare.return_value = job
    context.runs = runs
    area, handle = _area(qtbot, context)
    area.buttons["run"].click()
    assert not handle.sent
    assert area.active and not area.start_run()
    assert area.editor.mode is EditMode.LOCKED and not area.dry_run.isEnabled()
    assert not area.rebind_role("meter", "other")
    assert area.buttons["stop"].isEnabled() and not area.buttons["pause"].isEnabled()
    assert context.t("programs.recording.preparing") in area.status_note.text()
    runs.prepare.assert_called_once()
    if action == "stop":
        area.buttons["stop"].click()
    elif action == "emergency":
        area.emergency_button.click()
    elif action == "shutdown":
        area.request_shutdown()
    else:
        area.set_handles({"session": FakeHandle("session")})
    job.ready = job.finished = True
    qtbot.waitUntil(lambda: not area.active)
    job.cancel.assert_called_once()
    assert not handle.sent and area.controller.state is RunState.IDLE
    if action == "replace":
        assert area.problem_label.text() == context.t("programs.recording.stale")
    area.shutdown()
    job.cancel.assert_called_once()


def test_preparation_failure_is_translated_and_blocks_send(
    qtbot: QtBot, context: UiContext
) -> None:
    problem = issue("journal.error.writer_failed", errno=28)
    job = Mock(ready=True, finished=True, problem=problem)
    runs = Mock()
    runs.prepare.return_value = job
    context.runs = runs
    area, handle = _area(qtbot, context)
    area.buttons["run"].click()
    qtbot.waitUntil(lambda: not area.problem_banner.isHidden(), timeout=1500)
    for language in ("ru", "en"):
        context.translator.set_language(language)
        assert context.issue_text(problem) in area.problem_label.text()
    assert not handle.sent and not area.active and area.buttons["run"].isEnabled()
    job.cancel.assert_called_once()


def test_simulated_run_records_once_across_pause_and_resume(
    qtbot: QtBot, context: UiContext, tmp_path: Path
) -> None:
    from protobench.infrastructure.run_runtime import create_run_coordinator

    context.runs = create_run_coordinator(context.settings_path, data_root=tmp_path / "data")
    area, handle = _area(qtbot, context, wait_ms=400)
    area.dry_run.setChecked(True)
    assert area.start_run() and not handle.sent
    assert not list(tmp_path.rglob(JOURNAL_FILENAME))
    area.dry_run.setChecked(False)
    area.buttons["run"].click()
    qtbot.waitUntil(lambda: area.controller.state is RunState.RUNNING)
    area.buttons["pause"].click()
    qtbot.waitUntil(lambda: area.controller.state is RunState.PAUSED)
    area.buttons["run"].click()
    qtbot.waitUntil(lambda: not area.active)
    assert area.controller.state is RunState.FINISHED
    assert len(handle.sent) == 1
    (journal,) = tmp_path.rglob(JOURNAL_FILENAME)
    result = read_journal(journal)
    assert result.is_clean_finished and not result.issues
    assert [row.values["signal"] for row in result.rows()] == [2.5]
    assert result.header is not None
    assert result.header.run_id in area.status_note.text()


def test_invalid_bindings_do_not_request_a_new_log(qtbot: QtBot, context: UiContext) -> None:
    runs = Mock()
    context.runs = runs
    area, handle = _area(qtbot, context)
    area.set_bindings({})
    assert not area.start_run()
    assert not area.problem_banner.isHidden() and not handle.sent
    runs.prepare.assert_not_called()


@pytest.mark.parametrize("emergency", [False, True])
def test_stop_during_hold_finishes_the_same_log(
    qtbot: QtBot, context: UiContext, tmp_path: Path, emergency: bool
) -> None:
    from protobench.infrastructure.run_runtime import create_run_coordinator

    context.runs = create_run_coordinator(context.settings_path, data_root=tmp_path / "data")
    area, handle = _area(qtbot, context)
    handle.auto_status = TxStatus.TIMEOUT
    assert area.start_run()
    qtbot.waitUntil(lambda: area.controller.state is RunState.HOLD)
    assert area.active and not area.start_run()
    (area.emergency_button if emergency else area.hold_panel.stop_button).click()
    qtbot.waitUntil(lambda: not area.active)
    assert len(handle.sent) == 1 and area.controller.state is RunState.FINISHED
    (journal,) = tmp_path.rglob(JOURNAL_FILENAME)
    assert read_journal(journal).is_clean_finished


def test_live_plots_follow_only_the_chosen_run_and_role(qtbot: QtBot, context: UiContext) -> None:
    from protobench.application.series_store import SeriesStore
    from protobench.domain.plot_settings import CurveSettings, PlotSettings
    from protobench.presentation.areas.plots import PlotsArea

    area, _ = _area(qtbot, context)
    plots = PlotsArea(context)
    qtbot.addWidget(plots)
    store = SeriesStore()
    job = Mock(store=store, run_id="first", t0_mono_ns=1_000_000_000)
    assert store.append(("first", "signal"), 1_500_000_000, 2.5)
    assert store.append(("second", "signal"), 1_200_000_000, 1.5)
    try:
        plots.bind_recording(area.editor.model, job)
        assert not plots.canvases
        canvas = plots.add_default_plot()
        plots.flush()
        plots.flush()
        assert canvas.series.points("signal") == ((0.5, 2.5),)
        another = plots.add_plot_widget(
            PlotSettings(curves=(CurveSettings(id="signal", field="signal", source="other"),))
        )
        job.run_id = "second"
        plots.bind_recording(area.editor.model, job)
        plots.flush()
        assert canvas.series.points("signal") == ((0.2, 1.5),)
        assert another.series.points("signal") == ()
    finally:
        plots.shutdown()


def test_tab_displays_live_samples_and_drains_on_window_shutdown(
    qtbot: QtBot, context: UiContext, tmp_path: Path
) -> None:
    from protobench.application.sessions import Session
    from protobench.infrastructure.run_runtime import create_run_coordinator
    from protobench.presentation.session_tab import SessionTab
    from protobench.presentation.undo_qt import QtHistory

    context.runs = create_run_coordinator(context.settings_path, data_root=tmp_path / "data")
    tab = SessionTab(context, Session("example", "Meter"), QtHistory(lambda key, _: key))
    qtbot.addWidget(tab)
    initial, handle = _area(qtbot, context, wait_ms=30_000)
    tab.programs._install_editor(ExperimentEditor(initial.editor.model))
    tab.programs.set_handles({"session": handle}, {"meter": "session"})
    try:
        tab.programs.buttons["run"].click()
        qtbot.waitUntil(lambda: tab.programs.controller.state is RunState.RUNNING)
        assert not tab.plots.canvases
        canvas = tab.plots.add_default_plot()
        qtbot.waitUntil(lambda: bool(canvas.series.points("signal")))
        assert [v for _, v in canvas.series.points("signal")] == [2.5]
        tab.programs.request_shutdown()
        qtbot.waitUntil(lambda: not tab.programs.active)
        assert not tab.programs.start_run()
        (journal,) = tmp_path.rglob(JOURNAL_FILENAME)
        assert read_journal(journal).is_clean_finished
    finally:
        tab.plots.shutdown()
        tab.shutdown()
        context.runs.shutdown()
        assert context.runs.wait(2)


def test_late_writer_error_blocks_restart_during_drain(
    qtbot: QtBot, context: UiContext, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from threading import Event

    from protobench.infrastructure.run_recording import RunRecording
    from protobench.infrastructure.run_runtime import create_run_coordinator

    closing, release = Event(), Event()
    original = RunRecording.close

    def delayed_failure(writer: RunRecording, timeout_s: float = 5.0) -> bool:
        closing.set()
        release.wait(3)
        original(writer, timeout_s)
        return False

    monkeypatch.setattr(RunRecording, "close", delayed_failure)
    context.runs = create_run_coordinator(context.settings_path, data_root=tmp_path / "data")
    area, handle = _area(qtbot, context)
    try:
        assert area.start_run()
        qtbot.waitUntil(closing.is_set)
        qtbot.waitUntil(
            lambda: area.status_note.text() == context.t("programs.recording.finishing")
        )
        assert area.active and not area.start_run() and not area.buttons["run"].isEnabled()
    finally:
        release.set()
    qtbot.waitUntil(lambda: not area.active)
    assert len(handle.sent) == 1 and not area.problem_banner.isHidden()
    reason = context.issue_text(issue("journal.error.writer_failed", errno=0))
    assert reason in area.problem_label.text()
    assert not area.status_note.text()


@pytest.mark.parametrize("already_stopping", [False, True])
def test_window_shutdown_completes_timed_cleanup(
    qtbot: QtBot, context: UiContext, tmp_path: Path, already_stopping: bool
) -> None:
    from protobench.application.settings.app_keys import CONFIRM_EXIT
    from protobench.domain.model.experiment import CleanupBlock
    from protobench.domain.program.runner import CleanupVerdict
    from protobench.infrastructure.run_runtime import create_run_coordinator
    from protobench.presentation.main_window import MainWindow

    context.settings.set(CONFIRM_EXIT, False)
    context.discovery = None
    context.runs = create_run_coordinator(context.settings_path, data_root=tmp_path / "data")
    window = MainWindow(context)
    qtbot.addWidget(window)
    area = window.tab_for(window.sessions.sessions[0]).programs
    cleanup = CleanupBlock(
        steps=(
            WaitStep(id="delay", duration_ms=10),
            SendStep(id="off", send=SendSpec("meter", "lamp_off")),
        )
    )
    model = ExperimentDocument(
        id="cleanup",
        name="Timed cleanup",
        app_version="0.1.0.0",
        roles=(Role("meter", ProtocolRef("meter"), response_timeout_ms=100, cleanup=cleanup),),
        program=(
            SendStep(id="on", send=SendSpec("meter", "lamp_on")),
            WaitStep(id="wait", duration_ms=30_000),
        ),
    )
    handle = FakeHandle("session", auto_status=TxStatus.ANSWERED)
    area._install_editor(ExperimentEditor(model))
    area.set_handles({"session": handle}, {"meter": "session"})
    try:
        assert area.start_run()
        qtbot.waitUntil(lambda: area.controller.current_step_id == "wait")
        if already_stopping:
            area.buttons["stop"].click()
            assert area.controller.state is RunState.STOPPING
        window.shutdown()
        assert [call.command_id for call in handle.sent] == ["lamp_on", "lamp_off"]
        assert area.controller.verdicts["meter"] is CleanupVerdict.DONE
        (journal,) = tmp_path.rglob(JOURNAL_FILENAME)
        assert read_journal(journal).is_clean_finished
    finally:
        window.shutdown()


@pytest.mark.parametrize("change", ["channel", "protocol"])
def test_pending_start_tracks_bound_channel_and_protocol_across_refreshes(
    qtbot: QtBot, context: UiContext, change: str
) -> None:
    from protobench.application.programs import ChannelSessionHandle
    from protobench.domain.model.protocol import Command, Protocol

    runs = Mock()
    job = Mock(ready=False, finished=False, problem=None)
    runs.prepare.return_value = job
    context.runs = runs
    area, _ = _area(qtbot, context)
    channel = Mock(session_id="session")
    first = ChannelSessionHandle(channel, "meter", Protocol((), (Command("read"),)))
    area.set_handles({"session": first})
    assert area.start_run()

    refreshed = ChannelSessionHandle(channel, "meter", Protocol((), (Command("read"),)))
    area.set_handles({"session": refreshed, "other": FakeHandle("other")})
    assert area.active
    job.cancel.assert_not_called()
    if change == "channel":
        replacement = ChannelSessionHandle(
            Mock(session_id="session"), "meter", Protocol((), (Command("read"),))
        )
    else:
        replacement = ChannelSessionHandle(channel, "meter", Protocol((), (Command("changed"),)))
    area.set_handles({"session": replacement})
    qtbot.waitUntil(lambda: not area.active)
    assert area.problem_label.text() == context.t("programs.recording.stale")
    job.cancel.assert_called_once()
    channel.acquire.assert_not_called()


@pytest.mark.parametrize("count", [3, 4])
def test_counted_samples_reach_both_run_and_journal(
    qtbot: QtBot, context: UiContext, tmp_path: Path, count: int
) -> None:
    from protobench.infrastructure.run_runtime import create_run_coordinator

    context.runs = create_run_coordinator(context.settings_path, data_root=tmp_path / "data")
    model = ExperimentDocument(
        id="capture",
        name="Capture",
        app_version="0.1.0.0",
        roles=(Role("meter", ProtocolRef("meter"), response_timeout_ms=500),),
        series=(
            Series("signal", source=SeriesSource("meter", "read", "packet", SampleBlock(1, count))),
        ),
        program=(
            SendStep(id="read", send=SendSpec("meter", "read")),
            RecordStep(id="save", series=("signal",)),
        ),
    )
    handle = FakeHandle(
        "session", auto_status=TxStatus.ANSWERED, auto_values={"packet": b"3,+2.75,1.25,-4.125"}
    )
    area = ProgramsArea(
        context,
        editor=ExperimentEditor(model),
        handles={"session": handle},
        bindings={"meter": "session"},
    )
    qtbot.addWidget(area)
    assert area.start_run()
    qtbot.waitUntil(lambda: not area.active)
    (journal,) = tmp_path.rglob(JOURNAL_FILENAME)
    result = read_journal(journal)
    assert result.is_clean_finished and not result.issues
    assert [row.values["signal"] for row in result.rows()] == [2.75]
    assert len(result.samples()) == 3
    if count == 4:
        assert (
            context.t("journal.error.incomplete_series", series="signal", actual=3, expected=4)
            in area.problem_label.text()
        )
    else:
        assert area.problem_banner.isHidden()
    area.open_catalog_program(model)
    assert area.controller.state is RunState.IDLE
    assert not area.controller.done_step_ids and not area.controller.current_step_id
    assert area.cleanup_panel.isHidden()
