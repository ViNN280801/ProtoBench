"""Regression tests for W24 review findings F1-F5 (ES 4.3, 4.8, 8.3, E14)."""

from __future__ import annotations

import importlib
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from protobench.domain.formats.document import FormatError
from protobench.domain.model.experiment import (
    Branch,
    CleanupBlock,
    ExperimentDocument,
    IfStep,
    LogStep,
    LoopStep,
    ParallelStep,
    PlotAxis,
    PlotBinding,
    PromptStep,
    ProtocolRef,
    Role,
    SendSpec,
    SendStep,
    SetStep,
    SettleStep,
    Variable,
    VariableType,
    WaitFrameStep,
)
from protobench.domain.model.experiment_preflight import (
    path_escapes,
    preflight,
    validate_static,
)
from protobench.domain.validation import Level
from protobench.infrastructure.formats import Document, ExperimentCodec


def _codec() -> ExperimentCodec:
    return ExperimentCodec(lambda name: importlib.import_module(name))


def _send_doc(
    send: SendSpec, deadline_ms: int, *, role_timeout: int | None = 5000
) -> ExperimentDocument:
    blk = CleanupBlock(
        deadline_ms=deadline_ms,
        steps=(SendStep(id="c1", send=send),),
    )
    return ExperimentDocument(
        "e",
        "e",
        app_version="0.1.0.0",
        roles=(Role("r1", ProtocolRef("p1"), response_timeout_ms=role_timeout, cleanup=blk),),
    )


@pytest.mark.parametrize(
    ("retries", "timeout", "deadline", "refused"),
    [
        (3, 1000, 3500, True),
        (3, 1000, 3999, True),
        (3, 1000, 4000, False),
        (1, 1000, 1500, True),
        (1, 1000, 1999, True),
        (1, 1000, 2000, False),
        (0, 1000, 999, True),
        (0, 1000, 1000, False),
    ],
)
def test_f1_cleanup_worst_case_attempts(
    retries: int, timeout: int, deadline: int, refused: bool
) -> None:
    # ES 4.8 (lines 427-429): worst-case cleanup duration <= deadline_ms.
    # Transport attempts = 1 + retries (worker.py:522, 1065-1067).
    doc = _send_doc(
        SendSpec(role="r1", command="off", retries=retries, timeout_ms=timeout), deadline
    )
    codes = [i.code for i in validate_static(doc) if i.code == "experiment.cleanup_deadline"]
    assert bool(codes) is refused


def test_f1_cleanup_none_timeout_and_negative_retries() -> None:
    doc = _send_doc(
        SendSpec(role="r1", command="off", retries=1, timeout_ms=None), 9999, role_timeout=5000
    )
    # E13 chain resolves role default 5000; 2 attempts -> 10000 > 9999.
    assert "experiment.cleanup_deadline" in [i.code for i in validate_static(doc)]
    assert "experiment.cleanup_deadline" not in [
        i.code
        for i in validate_static(
            _send_doc(SendSpec(role="r1", command="off", timeout_ms=None), 5000)
        )
    ]

    neg = _send_doc(SendSpec(role="r1", command="off", retries=-3, timeout_ms=1000), 1500)
    neg_issues = validate_static(neg)
    assert "experiment.value_range" in {i.code for i in neg_issues}
    assert "experiment.cleanup_deadline" not in {i.code for i in neg_issues}


def _parallel_doc(branch_a: tuple[Any, ...], branch_b: tuple[Any, ...]) -> ExperimentDocument:
    return ExperimentDocument(
        "e",
        "e",
        app_version="0.1.0.0",
        roles=(Role("r", ProtocolRef("p")),),
        variables=(
            Variable("v", VariableType.FLOAT, 0.0),
            Variable("i", VariableType.INT, 0),
        ),
        program=(
            ParallelStep(
                id="par",
                timeout_ms=1000,
                branches=(Branch("b1", branch_a), Branch("b2", branch_b)),
            ),
        ),
    )


def test_f2_loop_index_scope_false_negative() -> None:
    # E14 (ES 4.8 line 426): branch must not read a variable a sibling assigns;
    # loop index is lexical to the loop body (c_loop scope, ES 4.8 / E14).
    branch_b = (
        SetStep(id="r", variable="v", value="i * 1.0"),
        LoopStep(id="lp", count=2, index="i", steps=(LogStep(id="lg", message="x"),)),
    )
    doc = _parallel_doc((SetStep(id="w", variable="i", value="1"),), branch_b)
    assert "experiment.parallel_read_write" in {i.code for i in validate_static(doc)}


def test_f2_loop_local_index_reads_and_writes_not_global() -> None:
    # Loop body reads its own loop-local index i: not a global variable read.
    doc = _parallel_doc(
        (SetStep(id="w", variable="i", value="1"),),
        (
            LoopStep(
                id="lp", count=2, index="i", steps=(SetStep(id="s", variable="v", value="i + 1"),)
            ),
        ),
    )
    codes = {i.code for i in validate_static(doc)}
    assert "experiment.parallel_read_write" not in codes

    # Outer index stays bound inside an inner loop with a different index name.
    nested = LoopStep(
        id="outer",
        count=2,
        index="j",
        steps=(
            LoopStep(
                id="inner",
                count=2,
                index="i",
                steps=(SetStep(id="s", variable="v", value="j + i"),),
            ),
        ),
    )
    doc2 = _parallel_doc(
        (SetStep(id="w1", variable="j", value="1"), SetStep(id="w2", variable="i", value="1")),
        (nested,),
    )
    # j is a global variable name too: j is bound inside outer loop body -> no read of global j.
    # i is bound only inside inner loop body -> no read of global i.
    codes2 = {i.code for i in validate_static(doc2)}
    assert "experiment.parallel_read_write" not in codes2

    # Assignment to loop-local index inside loop is not a global write (E14).
    local_set = LoopStep(
        id="lp2",
        count=2,
        index="k",
        steps=(SetStep(id="st", variable="k", value="2"),),
    )
    doc3 = ExperimentDocument(
        "e",
        "e",
        app_version="0.1.0.0",
        program=(
            ParallelStep(
                id="p2",
                timeout_ms=100,
                branches=(
                    Branch("x", (SetStep(id="g", variable="k", value="5"),)),
                    Branch("y", (local_set,)),
                ),
            ),
        ),
        variables=(Variable("k", VariableType.INT, 0),),
    )
    codes3 = {i.code for i in validate_static(doc3)}
    assert "experiment.parallel_write" not in codes3
    assert "experiment.parallel_read_write" not in codes3


def test_f3_app_version_consistency_and_save_roundtrip(tmp_path: Path) -> None:
    ec = _codec()
    base = ExperimentDocument(
        id="e",
        name="n",
        roles=(Role("r1", ProtocolRef("p1")),),
        program=(LogStep(id="l", message="x"),),
    )
    for bad in ("", "1.2.3"):
        model = replace(base, app_version=bad)
        st_issues = [
            i for i in validate_static(model) if i.level is Level.ERROR and i.path == "app.version"
        ]
        assert st_issues and all(i.code == "experiment.step_shape" for i in st_issues)
        with pytest.raises(FormatError) as ei:
            ec.validate(model.to_tree())
        assert ei.value.problem.code == "formats.value"
        assert ei.value.problem.path == "app.version"

    ok_model = replace(base, app_version="1.2.3.4")
    assert not [i for i in validate_static(ok_model) if i.level is Level.ERROR]
    assert ec.validate(ok_model.to_tree()).experiment.app_version == "1.2.3.4"

    # Default in-memory draft (app_version="") serializes/saves with default 4-part version.
    from protobench.infrastructure.formats import experiment_tree
    from protobench.infrastructure.formats.files import Files

    tree = experiment_tree(base)
    assert tree["app"]["version"] == "0.1.0.0"
    wrapped = ec.from_model(base)
    assert isinstance(wrapped, Document)
    saved = Files(ec, writer="0.1.0.0").save(wrapped, tmp_path / "exp.json")
    loaded = Files(ec, writer="0.1.0.0").read(tmp_path / "exp.json")
    assert loaded.experiment.app_version == saved.experiment.app_version == "0.1.0.0"
    assert loaded.digest == saved.digest


def test_f4_deep_direct_model_returns_issue_fast() -> None:
    inner: Any = LogStep(id="leaf")
    for k in range(1500):
        inner = IfStep(id=f"if{k}", when="1 > 0", then_steps=(inner,))
    t0 = time.monotonic()
    issues = validate_static(ExperimentDocument("e", "e", program=(inner,)))
    assert time.monotonic() - t0 < 3.0
    assert "experiment.depth_limit" in {i.code for i in issues}
    assert isinstance(preflight(ExperimentDocument("e", "e", program=(inner,))), list)


@pytest.mark.parametrize("bad", [None, "x", True, float("nan"), float("inf"), -1.0, 0.0])
def test_f4_malformed_tolerance_no_raise(bad: Any) -> None:
    stp = SettleStep(id="s", timeout_ms=100)
    object.__setattr__(stp, "tolerance", bad)
    issues = validate_static(ExperimentDocument("e", "e", program=(stp,)))
    assert "experiment.value_range" in {i.code for i in issues}


def test_f4_malformed_fields_and_cycle_no_raise() -> None:
    loop = LoopStep(id="lp", count=1)
    object.__setattr__(loop, "count", "bad")
    object.__setattr__(loop, "steps", None)
    send = SendSpec(role="r", command="c")
    object.__setattr__(send, "timeout_ms", "x")
    object.__setattr__(send, "retries", "bad")
    wait_bad = LoopStep(id="w", count=None, until=None)
    object.__setattr__(wait_bad, "duration_ms", "x")
    cond_bad = IfStep(id="ic")
    object.__setattr__(cond_bad, "then_steps", None)
    object.__setattr__(cond_bad, "when", None)
    set_bad = SetStep(id="sb", variable="missing", value="1")
    object.__setattr__(set_bad, "value", ["not", "str"])
    child_list: list[Any] = [LogStep(id="lg")]
    cyc_loop = LoopStep(id="cyc", count=1)
    object.__setattr__(cyc_loop, "steps", child_list)
    child_list.append(cyc_loop)

    prog: tuple[Any, ...] = (
        loop,
        SendStep(id="snd", send=send),
        wait_bad,
        cond_bad,
        set_bad,
        cyc_loop,
    )
    doc = ExperimentDocument("e", "e", app_version="0.1.0.0", program=prog)
    t0 = time.monotonic()
    issues = validate_static(doc)
    assert time.monotonic() - t0 < 3.0
    assert issues
    assert all(isinstance(i.code, str) and "." in i.code for i in issues)


@pytest.mark.parametrize(
    "bad",
    [" a.json", "a.json ", "a\tb.json", "a\nb.json", "a\x00b", "a\x7fb", "a\x1fb", "a\r\nb.json"],
)
def test_f5_path_escapes_controls_and_whitespace(bad: str) -> None:
    assert path_escapes(bad) is True


@pytest.mark.parametrize("ok", ["protocols/foo.json", "a.json", "dir/sub dir/file.yaml", ""])
def test_f5_path_normal_accepted(ok: str) -> None:
    assert path_escapes(ok) is False


def test_f4_defensive_top_level_and_branch_guards() -> None:
    v = Variable("v", VariableType.INT, 1)
    object.__setattr__(v, "type", "custom_type")
    v2 = Variable("v2", VariableType.INT, "ok")
    object.__setattr__(v2, "type", "custom_type")
    b = Branch("b1")
    object.__setattr__(b, "steps", (1,))
    par = ParallelStep(id="p", timeout_ms=100)
    object.__setattr__(par, "branches", (b, object()))
    wf = WaitFrameStep(id="wf", role="r", command="c")
    object.__setattr__(wf, "send", "not-a-send")
    pr1 = PromptStep(id="pr1", variable="")
    object.__setattr__(pr1, "variable", 123)
    pr2 = PromptStep(id="pr2", variable="")
    object.__setattr__(pr2, "variable", [])
    plot = PlotBinding("pl", x=PlotAxis(time="t"), y=())
    object.__setattr__(plot, "y", (object(),))
    object.__setattr__(plot, "template", 42)
    empty: tuple[Any, ...] = (object(),)
    doc = ExperimentDocument(
        "e",
        "e",
        app_version="0.1.0.0",
        roles=(),
        variables=(v, v2, *empty),
        series=empty,
        program=(),
        plots=(plot, *empty),
        monitors=empty,
        guards=empty,
    )
    object.__setattr__(doc, "roles", (None,))
    object.__setattr__(doc, "program", (par, wf, pr1, pr2, "not-a-step"))
    issues = validate_static(doc)
    codes = {i.code for i in issues}
    assert "experiment.unknown_id" in codes
    assert "experiment.step_shape" in codes
