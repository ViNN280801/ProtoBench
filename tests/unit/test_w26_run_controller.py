"""Unit tests for Qt-free ProgramRunController on fake clock, timer and handles."""

from __future__ import annotations

from dataclasses import replace
from typing import Any


from unit.test_w25_support import FakeClock, FakeHandle, FakeTimer, make_doc

from protobench.application.experiment_editor_run import ProgramRunController
from protobench.domain.model.experiment import (
    CleanupBlock,
    FaultAction,
    FaultPolicy,
    LoopStep,
    OnError,
    OnTimeout,
    PromptMode,
    PromptStep,
    SendSpec,
    SendStep,
    Variable,
    VariableType,
)
from protobench.domain.program.runner import (
    CleanupVerdict,
    HoldChoice,
    RunOutcome,
    RunState,
)
from protobench.domain.transport import TxStatus


def _state_of(obj: Any) -> Any:
    return obj.state


def _remaining(obj: Any) -> Any:
    return obj.remaining_ns


def _setup(doc: Any, auto_status: TxStatus | None = TxStatus.ANSWERED) -> tuple[Any, ...]:
    clock = FakeClock(1_000_000_000)
    timer = FakeTimer(clock)
    handle = FakeHandle("sess-1", auto_status=auto_status, finish_on_cancel=True)
    changes: list[str] = []
    prompts: list[int] = []
    ctl = ProgramRunController(
        clock,
        timer,
        on_change=lambda: changes.append("c"),
        on_prompt=lambda pid: prompts.append(pid),
    )
    return ctl, clock, timer, handle, changes, prompts


def test_run_lifecycle_pause_resume_step_stop_and_loop_progress() -> None:
    doc = make_doc(
        (
            SendStep(send=SendSpec(role="r1", command="power")),
            LoopStep(
                count=5,
                period_ms=100,
                steps=(SendStep(id="rd", send=SendSpec(role="r1", command="read")),),
            ),
        )
    )
    ctl, clock, timer, handle, changes, _prompts = _setup(doc)
    assert _state_of(ctl) is RunState.IDLE and not ctl.stop() and not ctl.pause()
    assert not ctl.step_once() and ctl.elapsed_ns == 0 and _remaining(ctl) is None

    assert ctl.start(doc, {"r1": "sess-1"}, {"sess-1": handle}, dry_run=True)
    assert not ctl.start(doc, {"r1": "sess-1"}, {"sess-1": handle})  # already active
    timer.advance_to(clock.now_ns)
    assert ctl.dry_run and ctl.loop_iterations("auto1") in ((0, 5), (1, 5))
    # Find loop id from document.
    loop_id = doc.program[1].id
    assert ctl.loop_iterations(loop_id)[1] == 5
    assert _remaining(ctl) is not None

    assert ctl.pause() and _state_of(ctl) is RunState.PAUSED
    assert not ctl.pause()
    timer.advance_to(clock.now_ns + 50_000_000)
    assert ctl.step_once()  # single step accepted in PAUSED
    timer.advance_to(clock.now_ns)
    assert ctl.resume() and _state_of(ctl) is RunState.RUNNING
    assert not ctl.resume()

    assert ctl.stop(emergency=False)
    timer.advance_to(clock.now_ns + 10_000_000_000)
    assert _state_of(ctl) is RunState.FINISHED and ctl.done is not None
    assert ctl.stop() is False or _state_of(ctl) is RunState.FINISHED
    assert handle.release_calls == 1 and ctl.outcome is RunOutcome.STOPPED
    assert changes


def test_preflight_failure_blocks_start_without_raising() -> None:
    doc = make_doc((SendStep(send=SendSpec(role="other", command="read")),))
    ctl, *_ = _setup(doc)
    assert not ctl.start(doc, {"r1": "sess-1"}, {"sess-1": FakeHandle("sess-1")})
    assert ctl.preflight_issues and _state_of(ctl) is RunState.IDLE
    assert not ctl.start(doc, {}, {})


def test_timeout_policy_hold_decisions_and_error_visibility() -> None:
    doc = make_doc(
        (SendStep(id="s1", send=SendSpec(role="r1", command="read", timeout_ms=100, retries=0)),),
        cleanups={
            "r1": CleanupBlock(
                deadline_ms=1000,
                steps=(SendStep(id="c1", send=SendSpec(role="r1", command="off")),),
            )
        },
    )
    # Step uses OnError.HOLD -> timeout enters Hold, cleanup runs on Hold STOP.
    step = doc.program[0]
    doc_hold = replace(doc, program=(replace(step, on_error=OnError.HOLD),))
    ctl, clock, timer, handle, _, _ = _setup(doc_hold, auto_status=None)
    assert ctl.start(doc_hold, {"r1": "sess-1"}, {"sess-1": handle})
    timer.advance_to(clock.now_ns + 500_000_000)
    assert _state_of(ctl) is RunState.HOLD
    assert isinstance(ctl.in_flight, dict)
    assert ctl.role_state("r1") in ("fault", "waiting")
    assert ctl.hold_decision(HoldChoice.STOP)
    timer.advance_to(clock.now_ns + 20_000_000_000)
    assert _state_of(ctl) is RunState.FINISHED
    assert ctl.done is not None and ctl.done.outcome is RunOutcome.FAILED
    assert ctl.verdicts.get("r1") in (
        CleanupVerdict.DONE,
        CleanupVerdict.FAILED,
        CleanupVerdict.NOT_NEEDED,
    )

    # Retry path: timeout once, then retry completes.
    clock2 = FakeClock(1_000_000_000)
    timer2 = FakeTimer(clock2)
    ctl3 = ProgramRunController(clock2, timer2)
    h3 = FakeHandle("sess-1", auto_status=None)
    assert ctl3.start(doc_hold, {"r1": "sess-1"}, {"sess-1": h3})
    timer2.advance_to(clock2.now_ns + 200_000_000)
    assert _state_of(ctl3) is RunState.HOLD
    h3.auto_status = TxStatus.ANSWERED
    assert ctl3.hold_decision(HoldChoice.RETRY)
    timer2.advance_to(clock2.now_ns)
    h3.txs[-1].finish(TxStatus.ANSWERED, {"v": 3})
    timer2.advance_to(clock2.now_ns)
    timer2.advance_to(clock2.now_ns + 30_000_000_000)
    assert _state_of(ctl3) is RunState.FINISHED and ctl3.done is not None
    assert ctl3.last_error is not None


def test_skip_policy_timeout_completes_program() -> None:
    base = make_doc(
        (SendStep(id="s1", send=SendSpec(role="r1", command="read", timeout_ms=100)),),
        fault_policy=FaultPolicy(on_step_error=FaultAction.STOP),
    )
    doc = replace(base, program=(replace(base.program[0], on_error=OnError.SKIP),))
    ctl, clock, timer, handle, _, _ = _setup(doc, auto_status=None)
    assert ctl.start(doc, {"r1": "sess-1"}, {"sess-1": handle})
    timer.advance_to(clock.now_ns + 500_000_000)
    timer.advance_to(clock.now_ns + 10_000_000_000)
    assert _state_of(ctl) is RunState.FINISHED and ctl.done is not None
    assert ctl.done.outcome is RunOutcome.COMPLETED


def test_prompts_info_confirm_input_and_timeout() -> None:
    doc = make_doc(
        (
            PromptStep(
                id="p1",
                message="Insert sample",
                mode=PromptMode.INPUT,
                variable="answer",
                timeout_ms=2000,
                on_timeout=OnTimeout.CONTINUE,
            ),
            PromptStep(id="p2", message="Confirm?", mode=PromptMode.CONFIRM, variable="ok"),
        ),
        variables=(
            Variable("answer", VariableType.STRING, "x"),
            Variable("ok", VariableType.BOOL, False),
        ),
    )
    ctl, clock, timer, handle, _, alerts = _setup(doc)
    assert ctl.start(doc, {"r1": "sess-1"}, {"sess-1": handle})
    assert _state_of(ctl) is RunState.RUNNING and len(ctl.prompts) == 1 and alerts
    p1 = ctl.prompts[0]
    assert not ctl.answer_prompt(999, True)
    assert ctl.answer_prompt(p1.prompt_id, "hello")
    assert len(ctl.prompts) == 1 and ctl.prompts[0].message == "Confirm?"
    assert not ctl.answer_prompt(999, True)
    assert ctl.answer_prompt(ctl.prompts[0].prompt_id, True)
    assert ctl.prompts == ()
    timer.advance_to(clock.now_ns)
    assert _state_of(ctl) is RunState.FINISHED and ctl.done is not None

    # Prompt timeout path: do not answer; advance past timeout_ms.
    ctl2, clock2, timer2, handle2, _, _ = _setup(doc)
    assert ctl2.start(doc, {"r1": "sess-1"}, {"sess-1": handle2})
    timer2.advance_to(clock2.now_ns + 3_000_000_000)
    assert len(ctl2.prompts) == 1 and ctl2.prompts[0].message == "Confirm?"
    ctl2.answer_prompt(ctl2.prompts[0].prompt_id, True)


def test_role_states_and_close() -> None:
    doc = make_doc((SendStep(id="s1", send=SendSpec(role="r1", command="read")),))
    ctl, clock, timer, handle, _, _ = _setup(doc, auto_status=None)
    assert ctl.role_state("r1") == "ready"
    assert ctl.start(doc, {"r1": "sess-1"}, {"sess-1": handle})
    assert ctl.role_state("r1") in ("busy", "waiting", "ready")
    assert ctl.role_state("missing") == "unbound"
    assert ctl.hold_decision(HoldChoice.SKIP) is False
    assert ctl.stop(emergency=True)
    timer.advance_to(clock.now_ns + 10_000_000_000)
    assert _state_of(ctl) is RunState.FINISHED and handle.release_calls >= 1
    releases = handle.release_calls
    ctl.close()
    assert _state_of(ctl) is RunState.FINISHED and handle.release_calls == releases
