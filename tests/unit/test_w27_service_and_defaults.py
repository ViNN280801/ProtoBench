"""W27 ProgramService shared-session bindings, frame feed, and default node helpers."""

from __future__ import annotations

import importlib
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

from protobench.application.experiment_editor import ExperimentEditor, default_experiment
from protobench.application.program_defaults import add_w27_default_step, w27_default_step
from protobench.application.programs import ProgramService
from protobench.domain.model.experiment import (
    Branch,
    CleanupBlock,
    ExperimentDocument,
    ParallelStep,
    Role,
    SendSpec,
    SendStep,
    Series,
    SettleStep,
    StepKind,
    WaitFrameStep,
    LogStep,
)
from protobench.domain.program.runner import FrameEvent, RunOutcome, RunState
from protobench.domain.transport import TxStatus
from protobench.domain.validation import Level
from protobench.infrastructure.formats import ExperimentCodec
from protobench.infrastructure.formats.files import Files
from unit.test_w25_support import FakeClock, FakeHandle, FakeTimer


def test_add_w27_defaults_pass_static_runner_preflight_save_and_undo_once(tmp_path: Path) -> None:
    codec = ExperimentCodec(importlib.import_module)
    files = Files(codec, "0.1.0.0")
    model = default_experiment()
    ed = ExperimentEditor(model, codec=codec, files=files)
    for kind in (StepKind.PARALLEL, StepKind.SETTLE, StepKind.WAIT_FRAME):
        before_series = ed.model.series
        sid = add_w27_default_step(ed, kind, role_id="meter")
        assert sid is not None
        assert [i for i in ed.static_issues() if i.level is Level.ERROR] == []
        assert ed.preflight_issues({"meter": "sess-a"}) == ()
        res = ed.save(tmp_path / f"{kind.value}.json")
        assert res.ok, res.issues
        assert ed.undo()
        assert ed.model.program == model.program and ed.model.series == before_series
        assert ed.redo()
        assert ed.undo()

    existing_series = (Series(id="s_existing", expression="1"),)
    m2 = replace(model, series=existing_series)
    node, extra_series = w27_default_step(StepKind.SETTLE, "s99", "meter", m2)
    assert isinstance(node, SettleStep)
    assert node.value == "s_existing" and extra_series == ()


def test_service_two_roles_shared_session_do_not_clobber_or_release_twice() -> None:
    clock = FakeClock(1_000_000_000)
    timer = FakeTimer(clock)
    shared = FakeHandle("sess_shared", auto_status=TxStatus.ANSWERED, finish_on_cancel=True)
    other = FakeHandle("sess_other", auto_status=TxStatus.ANSWERED, finish_on_cancel=True)
    roles = tuple(
        Role(
            id=rid,
            response_timeout_ms=500,
            cleanup=CleanupBlock(
                deadline_ms=1000,
                steps=(
                    SendStep(
                        id=f"c_{rid}", send=SendSpec(role=rid, command=f"off_{rid}", timeout_ms=100)
                    ),
                ),
            ),
        )
        for rid in ("r1", "r2", "r3")
    )
    doc = ExperimentDocument(
        id="t10unit",
        name="t10unit",
        roles=roles,
        program=(
            ParallelStep(
                id="p",
                timeout_ms=3000,
                branches=(
                    Branch(
                        "b1",
                        (
                            SendStep(
                                id="a", send=SendSpec(role="r1", command="c_a", timeout_ms=200)
                            ),
                        ),
                    ),
                    Branch(
                        "b2",
                        (
                            SendStep(
                                id="b", send=SendSpec(role="r2", command="c_b", timeout_ms=200)
                            ),
                        ),
                    ),
                    Branch(
                        "b3",
                        (
                            SendStep(
                                id="c", send=SendSpec(role="r3", command="c_c", timeout_ms=200)
                            ),
                        ),
                    ),
                ),
            ),
        ),
    )
    svc = ProgramService(clock, timer)
    svc.start(
        doc,
        {"r1": "sess_shared", "r2": "sess_shared", "r3": "sess_other"},
        {"sess_shared": shared, "sess_other": other},
    )
    assert svc.runner is not None and svc._bmap == {
        "r1": "sess_shared",
        "r2": "sess_shared",
        "r3": "sess_other",
    }
    assert set(svc._handles) == {"sess_shared", "sess_other"}

    for _step in range(1, 500):
        if svc.state is RunState.FINISHED:
            break
        clock.now_ns += 1_000_000
        timer.advance_to(clock.now_ns)
    assert svc.done is not None and svc.done.outcome is RunOutcome.COMPLETED, (
        svc.state,
        [s.command_id for s in shared.sent],
        [s.command_id for s in other.sent],
    )
    assert shared.release_calls == 1 and other.release_calls == 1
    shared_cmds = [c.command_id for c in shared.sent]
    assert shared_cmds.count("off_r1") == 1 and shared_cmds.count("off_r2") == 1
    assert (
        "c_a" in shared_cmds
        and "c_b" in shared_cmds
        and "c_c" in [c.command_id for c in other.sent]
    )


def test_service_role_keyed_handles_map_to_bound_sessions() -> None:
    clock = FakeClock(2_000_000_000)
    timer = FakeTimer(clock)
    h_shared = FakeHandle("sess_one", auto_status=TxStatus.ANSWERED)
    doc = ExperimentDocument(
        id="rkey",
        name="rkey",
        roles=(Role(id="r1", response_timeout_ms=200), Role(id="r2", response_timeout_ms=200)),
        program=(
            ParallelStep(
                id="p",
                timeout_ms=1000,
                branches=(
                    Branch(
                        "b1",
                        (
                            SendStep(
                                id="s1", send=SendSpec(role="r1", command="c1", timeout_ms=100)
                            ),
                        ),
                    ),
                    Branch(
                        "b2",
                        (
                            SendStep(
                                id="s2", send=SendSpec(role="r2", command="c2", timeout_ms=100)
                            ),
                        ),
                    ),
                ),
            ),
        ),
    )
    svc = ProgramService(clock, timer)
    svc.start(
        doc,
        {"r1": "sess_one", "r2": "sess_one"},
        {"r1": h_shared, "r2": h_shared},  # role-keyed handles input -> normalized to session id
    )
    for _ in range(100):
        if svc.state is RunState.FINISHED:
            break
        clock.now_ns += 1_000_000
        timer.advance_to(clock.now_ns)
    assert svc.done is not None and svc.done.outcome is RunOutcome.COMPLETED
    assert h_shared.release_calls == 1


def test_service_frame_event_via_on_event_completes_wait_frame() -> None:
    clock = FakeClock(5_000_000_000)
    timer = FakeTimer(clock)
    h = FakeHandle("sess_wf")
    doc = ExperimentDocument(
        id="wf",
        name="wf",
        roles=(Role(id="r1", response_timeout_ms=500),),
        program=(
            WaitFrameStep(id="wf1", role="r1", command="push", timeout_ms=2000),
            LogStep(id="lg", message="got"),
        ),
    )
    svc = ProgramService(clock, timer)
    svc.start(doc, {"r1": "sess_wf"}, {"sess_wf": h})
    svc.on_event(FrameEvent("sess_wf", "push", {"v": 3}, at_ns=5_010_000_000, role="r1"))
    assert svc.done is not None and svc.done.outcome is RunOutcome.COMPLETED
    assert h.release_calls == 1


def test_service_frame_subscription_adapter_feeds_wait_frame() -> None:
    from protobench.domain.transport import Frame

    class _SubHandle(FakeHandle):
        def __init__(self, sid: str) -> None:
            super().__init__(sid)
            self._listeners: list[Any] = []
            self.unsub_calls = 0

        def subscribe_frames(self, listener: Any) -> Any:
            self._listeners.append(listener)

            def _unsub() -> None:
                self.unsub_calls += 1
                if listener in self._listeners:
                    self._listeners.remove(listener)

            return _unsub

    class _Recv:
        t_ns = 1_000_500_000
        command_id = "push"
        values = (type("BV", (), {"id": "temp", "field": True, "value": 31.5})(),)

    clock = FakeClock(1_000_000_000)
    timer = FakeTimer(clock)
    h = _SubHandle("sess_sub")
    doc = ExperimentDocument(
        id="wf2",
        name="wf2",
        roles=(Role(id="r1", response_timeout_ms=500),),
        program=(WaitFrameStep(id="wf", role="r1", command="push", timeout_ms=2000),),
    )
    svc = ProgramService(clock, timer)
    svc.start(doc, {"r1": "sess_sub"}, {"sess_sub": h})
    assert len(h._listeners) == 1
    h._listeners[0](Frame(1_000_400_000, b"\x01", matched_tx_id=99, received=None))
    timer.advance_to(clock.now_ns)
    done_mid = svc.done
    assert done_mid is None
    h._listeners[0](
        Frame(1_000_500_000, b"\x01", matched_tx_id=None, received=cast("Any", _Recv()))
    )
    timer.advance_to(clock.now_ns + 10_000_000)
    done_end = svc.done
    assert done_end is not None and done_end.outcome is RunOutcome.COMPLETED
    assert h.unsub_calls == 1
