"""The last step and cleanup banner reflect the actual run outcome."""

from __future__ import annotations

import pytest
from PySide6.QtCore import Qt
from pytestqt.qtbot import QtBot

from protobench.application.experiment_editor_run import ProgramRunController
from protobench.domain.model.experiment import OnError, SendSpec, SendStep, WaitStep
from protobench.domain.program.runner import CleanupVerdict, FrameEvent, RunOutcome
from protobench.domain.transport import TxStatus
from protobench.presentation.context import UiContext
from protobench.presentation.program_tab.panels import CleanupPanel
from protobench.presentation.program_tab.step_model import StepTreeModel
from unit.test_w25_support import FakeClock, FakeHandle, FakeTimer, make_doc

pytestmark = pytest.mark.qt


@pytest.mark.parametrize(
    ("outcome", "status", "policy"),
    [
        (RunOutcome.COMPLETED, TxStatus.ANSWERED, OnError.STOP),
        (RunOutcome.COMPLETED, TxStatus.ERROR, OnError.SKIP),
        (RunOutcome.FAILED, TxStatus.ERROR, OnError.STOP),
        (RunOutcome.STOPPED, None, OnError.STOP),
    ],
)
def test_last_step_loses_current_marker(
    ui_ctx: UiContext, outcome: RunOutcome, status: TxStatus | None, policy: OnError
) -> None:
    clock = FakeClock(1_000_000_000)
    timer = FakeTimer(clock)
    controller = ProgramRunController(clock, timer)
    handle = FakeHandle("s1", finish_on_cancel=True)
    read = SendSpec(role="r1", command="read", retries=0)
    doc = make_doc((SendStep(id="last", send=read, on_error=policy),))
    model = StepTreeModel()
    model.set_translator(ui_ctx.t, "hold", [])
    model.set_document(doc)
    assert controller.start(doc, {"r1": "s1"}, {"s1": handle})
    timer.advance_to(clock.now_ns)
    model.set_run_progress(controller.current_step_id, controller.done_step_ids, {})
    index = model.index_of_step("last", 4)
    assert index.data() == ui_ctx.t("programs.progress.current")
    assert index.data(Qt.ItemDataRole.BackgroundRole) is not None

    if status is None:
        assert controller.stop(emergency=True)
    else:
        handle.txs[-1].finish(status)
        timer.advance_to(clock.now_ns)
    timer.advance_to(clock.now_ns + 2_000_000_000)
    controller.refresh()
    assert controller.outcome is outcome
    assert controller.current_step_id == ""
    model.set_run_progress(controller.current_step_id, controller.done_step_ids, {})
    expected = ui_ctx.t("programs.progress.done") if status is TxStatus.ANSWERED else ""
    assert index.data() == expected
    assert index.data(Qt.ItemDataRole.FontRole) is None
    assert index.data(Qt.ItemDataRole.BackgroundRole) is None


def test_done_survives_frame_compaction_between_refreshes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("protobench.domain.program.runner.MAX_FRAME_JOURNAL_ENTRIES", 1)
    monkeypatch.setattr("protobench.domain.program.runner.FRAME_JOURNAL_COMPACT_SLACK", 8)
    clock = FakeClock(1_000_000_000)
    controller = ProgramRunController(clock, FakeTimer(clock))
    doc = make_doc((WaitStep(id="last", duration_ms=1000),))
    assert controller.start(doc, {"r1": "s1"}, {"s1": FakeHandle("s1")})
    frame = FrameEvent("s1", "read", at_ns=clock.now_ns, role="r1")
    for _ in range(9):
        controller.service.on_event(frame)
    controller.refresh()
    current = controller.current_step_id
    assert current == "last"
    controller.service.on_event(frame)  # Shrink the journal before the terminal event.
    assert controller.stop()
    assert controller.outcome is RunOutcome.STOPPED
    assert controller.current_step_id == ""


@pytest.mark.parametrize("failure", [CleanupVerdict.FAILED, CleanupVerdict.NOT_REACHABLE])
def test_cleanup_banner_follows_verdicts(
    qtbot: QtBot, ui_ctx: UiContext, failure: CleanupVerdict
) -> None:
    panel = CleanupPanel()
    qtbot.addWidget(panel)
    panel.retranslate(ui_ctx.t)
    good = {"a": CleanupVerdict.DONE, "b": CleanupVerdict.NOT_NEEDED}
    panel.show_verdicts(good)
    assert panel.property("role") == "cleanupSuccess"
    assert ui_ctx.t("programs.cleanup.summary_ok") in panel.body_label.text()
    panel.ack_button.click()
    assert panel.isHidden()

    panel.show_verdicts({"a": CleanupVerdict.DONE, "b": failure})
    assert panel.property("role") == "banner"
    assert ui_ctx.t("programs.cleanup.summary_failed") in panel.body_label.text()
    panel.show_verdicts(good, {"a": ("stop",)})
    assert panel.property("role") == "banner"
    assert ui_ctx.t("programs.cleanup.summary_ok") not in panel.body_label.text()
    assert "stop" in panel.body_label.text()

    panel.show_progress(1, 2)
    panel.retranslate(ui_ctx.t)
    assert panel.property("role") == "card"
    assert not panel.body_label.text()
    panel.show_progress(2, 2, {"a": CleanupVerdict.DONE})
    assert panel.property("role") == "card"
    assert ui_ctx.t("programs.cleanup.summary_ok") not in panel.body_label.text()
    panel.show_verdicts({"a": CleanupVerdict.NOT_NEEDED})
    assert panel.property("role") == "card"
    assert panel.body_label.text()
    panel.show_verdicts(good)
    assert panel.property("role") == "cleanupSuccess"


def test_waiting_for_a_frame_moves_current_step() -> None:
    from protobench.domain.model.experiment import WaitFrameStep

    clock = FakeClock(1_000_000_000)
    timer = FakeTimer(clock)
    controller = ProgramRunController(clock, timer)
    handle = FakeHandle("s1", auto_status=TxStatus.ANSWERED)
    doc = make_doc(
        (
            SendStep(id="first", send=SendSpec("r1", "read")),
            WaitFrameStep(id="reply", role="r1", command="read", timeout_ms=1000),
        )
    )
    assert controller.start(doc, {"r1": "s1"}, {"s1": handle})
    timer.advance_to(clock.now_ns)
    controller.refresh()
    assert controller.current_step_id == "reply"
    assert "first" in controller.done_step_ids
    controller.service.on_event(FrameEvent("s1", "read", at_ns=clock.now_ns, role="r1"))
    timer.advance_to(clock.now_ns)
    controller.refresh()
    assert controller.current_step_id == ""
    assert "reply" in controller.done_step_ids
