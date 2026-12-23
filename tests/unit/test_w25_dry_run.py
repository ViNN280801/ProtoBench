"""A69 / E31 virtual time dry run and ES T11 (time scale) on virtual clock."""

from __future__ import annotations

import pytest

from protobench.domain.model.experiment import (
    ExperimentDocument,
    LoopStep,
    PromptMode,
    PromptStep,
    SendSpec,
    SendStep,
    Variable,
    VariableType,
    WaitStep,
)
from unit.test_w25_support import make_doc

from protobench.domain.program.runner import (
    DryRunDriver,
    RunOutcome,
    RunnerPreflightError,
)


def _build_doc() -> ExperimentDocument:
    return make_doc(
        (
            LoopStep(
                count=3,
                period_ms=100,
                steps=(
                    SendStep(send=SendSpec(role="r1", command="set", params=(("v", 25),))),
                    WaitStep(duration_ms=50),
                ),
            ),
            PromptStep(message="Check lamp", mode=PromptMode.CONFIRM, variable="confirmed"),
            SendStep(send=SendSpec(role="r1", command="finish")),
        ),
        variables=(Variable(id="confirmed", type=VariableType.BOOL, initial=False),),
    )


def test_t11_dry_run_time_scale_same_journal_apart_from_wall_times() -> None:
    # ES T11 (specs/2026-12-08-protobench-experiments-design.md line 1537):
    # "Dry run with time scale | The same journal (apart from wall times) as the unscaled run".
    # E31 (line 1754): virtual clock with a time scale checks a 10 min experiment in seconds.
    # Also use a 10-minute scale duration check via long wait document below.
    doc = _build_doc()
    unscaled = DryRunDriver.run_document(doc, time_scale=1.0, latency_ms=10)
    scaled = DryRunDriver.run_document(doc, time_scale=100.0, latency_ms=10)

    assert unscaled.outcome is RunOutcome.COMPLETED
    assert scaled.outcome is RunOutcome.COMPLETED
    # Exact T11: identical semantic journal apart from wall times.
    assert scaled.journal == unscaled.journal
    assert scaled.verdicts == unscaled.verdicts
    assert scaled.virtual_elapsed_ns == unscaled.virtual_elapsed_ns
    # Simulated wall time on the wall clock drops by the scale factor.
    assert scaled.wall_elapsed_ns < unscaled.wall_elapsed_ns // 50


def test_e31_ten_minute_experiment_checked_in_tiny_wall_time() -> None:

    doc = make_doc((WaitStep(duration_ms=600_000),))  # 10 min virtual duration
    result = DryRunDriver.run_document(doc, time_scale=1000.0)
    assert result.outcome is RunOutcome.COMPLETED
    assert result.virtual_elapsed_ns == 600_000_000_000
    assert result.wall_elapsed_ns <= 600_000_000  # 0.6 s simulated wall time or less


def test_dry_run_rejects_non_positive_scale_and_iter_cap() -> None:
    doc = _build_doc()
    with pytest.raises(ValueError):
        DryRunDriver.run_document(doc, time_scale=0.0)
    with pytest.raises(ValueError):
        DryRunDriver.run_document(doc, time_scale=-2.0)
    with pytest.raises(RuntimeError):
        DryRunDriver.run_document(doc, max_ticks=1)


def test_dry_run_unsupported_step_raises_preflight() -> None:
    from protobench.domain.model.experiment import ParallelStep

    with pytest.raises(RunnerPreflightError):
        DryRunDriver.run_document(make_doc((ParallelStep(),)), time_scale=10.0)
