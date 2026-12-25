"""A2 expfile fix fuzz: step counting, model index and progress signal oracles."""

from __future__ import annotations

import json
import time
from typing import Any

from hypothesis import example, given, strategies as st
from hypothesis.strategies import SearchStrategy
from PySide6.QtCore import QModelIndex

from protobench.application.experiment_open_index import (
    count_program_steps,
    json_step_limit_issue,
)
from protobench.domain.formats.descriptors import EXPERIMENT_KIND
from protobench.domain.model.experiment import (
    Branch,
    CleanupBlock,
    ExperimentDocument,
    IfStep,
    LogStep,
    LoopStep,
    ParallelStep,
    Role,
    Step,
    iter_steps,
    step_to_tree,
)
from protobench.domain.model.experiment_preflight import MAX_STEPS, validate_static
from protobench.domain.validation import Level
from protobench.presentation.program_tab.step_model import StepTreeModel

_ROOT = QModelIndex()
_SAFE_CHAR = st.characters(blacklist_categories=["Cs"])


def _ref_count(items: list[Any]) -> int:
    total = 0
    for item in items:
        total += 1
        if isinstance(item, dict):
            for key in ("steps", "then", "else"):
                child = item.get(key)
                if isinstance(child, list):
                    total += _ref_count(child)
            branches = item.get("branches")
            if isinstance(branches, list):
                for branch in branches:
                    if isinstance(branch, dict) and isinstance(branch.get("steps"), list):
                        total += _ref_count(branch["steps"])
    return total


def _junk_programs() -> SearchStrategy[list[Any]]:
    leaf = st.one_of(st.integers(), st.text(_SAFE_CHAR, max_size=8), st.none(), st.booleans())
    trees = st.recursive(
        leaf,
        lambda ch: st.one_of(
            st.lists(ch, max_size=8),
            st.dictionaries(st.text(_SAFE_CHAR, max_size=6), ch, max_size=6),
        ),
        max_leaves=60,
    )
    return st.lists(trees, max_size=40)


@st.composite
def _typed_steps(draw: st.DrawFn, prefix: str, depth: int) -> tuple[Step, ...]:
    width = draw(st.integers(0, 3))
    out: list[Step] = []
    for i in range(width):
        sid = f"s{prefix}_{i}"
        kind = draw(st.integers(0, 3 if depth < 4 else 0))
        if kind == 0:
            out.append(LogStep(id=sid, message=f"m{i}"))
        elif kind == 1:
            children = draw(_typed_steps(f"{prefix}{i}", depth + 1))
            out.append(LoopStep(id=sid, steps=children, count=2))
        elif kind == 2:
            then_steps = draw(_typed_steps(f"{prefix}{i}t", depth + 1))
            else_steps = draw(_typed_steps(f"{prefix}{i}e", depth + 1))
            out.append(IfStep(id=sid, when="1 == 1", then_steps=then_steps, else_steps=else_steps))
        else:
            bcount = draw(st.integers(2, 3))
            branches = tuple(
                Branch(
                    id=f"b{sid}_{b}",
                    steps=draw(_typed_steps(f"{prefix}{i}b{b}", depth + 1)),
                )
                for b in range(bcount)
            )
            out.append(ParallelStep(id=sid, branches=branches, timeout_ms=1000))
    return tuple(out)


@st.composite
def _model_cases(draw: st.DrawFn) -> tuple[ExperimentDocument, int]:
    flat_extra = draw(st.integers(0, 300))
    nested = draw(_typed_steps("n", 0))
    flat = tuple(LogStep(id=f"flat{i}", message="x") for i in range(flat_extra))
    program = nested + flat
    has_cleanup = draw(st.booleans())
    roles = (
        (
            Role(
                id="r1",
                cleanup=CleanupBlock(
                    steps=tuple(LogStep(id=f"c{i}", message="cleanup") for i in range(2)),
                ),
            ),
        )
        if has_cleanup
        else ()
    )
    doc = ExperimentDocument(id="doc", name="doc", roles=roles, program=program)
    cleanup_count = 2 if has_cleanup else 0
    return doc, cleanup_count


def _model_ids(model: StepTreeModel, parent: QModelIndex = _ROOT) -> list[str]:
    out: list[str] = []
    for row in range(model.rowCount(parent)):
        idx = model.index(row, 0, parent)
        sid = model.step_id_at(idx)
        if sid:
            out.append(sid)
        out.extend(_model_ids(model, idx))
    return out


@given(program=_junk_programs())
@example(program=[])
@example(
    program=[
        {"steps": [{"then": [1, 2], "else": []}], "branches": [{"steps": [3]}, "x"]},
        "leaf",
    ]
)
@example(program=[{"kind": "unknown", "steps": []}])
@example(program=[{"kind": "loop", "steps": "not-a-list"}])
def test_raw_count_and_precheck_oracles(program: list[Any]) -> None:
    t0 = time.perf_counter()
    count = count_program_steps(program)
    assert time.perf_counter() - t0 < 1.0
    payload = json.dumps({"format": EXPERIMENT_KIND, "program": program}, ensure_ascii=True).encode(
        "utf-8"
    )
    issue = json_step_limit_issue(payload)
    if any(not isinstance(item, dict) or "kind" not in item for item in program):
        assert count is None
        assert issue is None
    if issue is not None:
        assert issue.code == "experiment.limit"
        assert issue.path == "program"


_RESERVED_KEYS = {
    "loop": {"steps"},
    "if": {"then", "else"},
    "parallel": {"branches"},
}
_EXTRA_KEYS = ("steps", "then", "else", "branches")


def _with_extras(raw_step: dict[str, Any], draw: st.DrawFn) -> dict[str, Any]:
    out = dict(raw_step)
    kind = str(out["kind"])
    if kind == "loop":
        out["steps"] = [_with_extras(s, draw) for s in raw_step.get("steps", [])]
    elif kind == "if":
        out["then"] = [_with_extras(s, draw) for s in raw_step.get("then", [])]
        out["else"] = [_with_extras(s, draw) for s in raw_step.get("else", [])]
    elif kind == "parallel":
        out["branches"] = [
            {"id": b["id"], "steps": [_with_extras(s, draw) for s in b["steps"]]}
            for b in raw_step.get("branches", [])
        ]
    reserved = _RESERVED_KEYS.get(kind, set())
    candidates = [k for k in _EXTRA_KEYS if k not in reserved]
    keys = draw(st.lists(st.sampled_from(candidates), unique=True, max_size=4))
    for key in keys:
        value_kind = draw(st.integers(0, 3))
        if value_kind == 0:
            out[key] = [{"id": "fake1", "kind": "log", "message": "fake"}]
        elif value_kind == 1:
            out[key] = [{"id": "fake2", "kind": "loop", "steps": "junk-extra"}]
        else:
            out[key] = draw(st.one_of(st.text(max_size=5), st.integers(), st.none()))
    return out


def _raw_extras_tree(
    program: list[dict[str, Any]], cleanup_n: int, doc_id: str = "exp"
) -> dict[str, Any]:
    roles: list[dict[str, Any]] = [
        {"id": "r1", "protocol": {"id": "p1", "file": "protocols/p.json"}}
    ]
    if cleanup_n:
        roles[0]["cleanup"] = {
            "deadline_ms": 100000,
            "steps": [{"id": f"c{i}", "kind": "log", "message": "c"} for i in range(cleanup_n)],
        }
    return {
        "format": EXPERIMENT_KIND,
        "format_version": 1,
        "app": {"version": "0.1.0.0"},
        "id": doc_id,
        "name": doc_id,
        "roles": roles,
        "program": program,
    }


@st.composite
def _small_typed_steps(draw: st.DrawFn, depth: int) -> tuple[Step, ...]:
    width = draw(st.integers(0, 2))
    out: list[Step] = []
    for i in range(width):
        sid = f"s{depth}_{i}"
        kind = draw(st.integers(0, 2 if depth < 2 else 0))
        if kind == 0:
            out.append(LogStep(id=sid, message="m"))
        elif kind == 1:
            out.append(LoopStep(id=sid, steps=(LogStep(id=f"{sid}c", message="m"),), count=2))
        else:
            out.append(
                IfStep(
                    id=sid,
                    when="1 == 1",
                    then_steps=(LogStep(id=f"{sid}t", message="m"),),
                    else_steps=(),
                )
            )
    return tuple(out)


@st.composite
def _random_extras_tree(draw: st.DrawFn) -> dict[str, Any]:
    steps = draw(_small_typed_steps(0))
    raw_program = [_with_extras(step_to_tree(s), draw) for s in steps]
    cleanup_n = draw(st.integers(0, 3))
    return _raw_extras_tree(raw_program, cleanup_n, f"e{draw(st.integers(0, 10000))}")


def _reviewer_10k_extra_steps() -> dict[str, Any]:
    fake = [{"id": "fx", "kind": "log", "message": "extra"}]
    program = [
        {"id": f"s{i}", "kind": "log", "message": "m", "steps": fake} for i in range(MAX_STEPS)
    ]
    return _raw_extras_tree(program, 0, "extra10k")


def _over_limit_extras_with_cleanup() -> dict[str, Any]:
    fake = [{"id": "fx", "kind": "log", "message": "extra"}]
    program = [
        {"id": f"s{i}", "kind": "log", "message": "m", "then": fake, "branches": fake}
        for i in range(MAX_STEPS + 1)
    ]
    return _raw_extras_tree(program, 5, "over_extras")


def _tail_loop_past_crossing() -> dict[str, Any]:
    fake = [{"id": "fx", "kind": "log", "message": "extra"}]
    program: list[dict[str, Any]] = [
        {"id": f"s{i}", "kind": "log", "message": "m", "else": fake} for i in range(MAX_STEPS)
    ]
    program.append(
        {
            "id": "tail_loop",
            "kind": "loop",
            "count": 2,
            "steps": [{"id": f"tl{i}", "kind": "log", "message": "x"} for i in range(500)],
        }
    )
    return _raw_extras_tree(program, 0, "tail_loop")


@given(raw_tree=_random_extras_tree())
@example(raw_tree=_reviewer_10k_extra_steps())
@example(raw_tree=_over_limit_extras_with_cleanup())
@example(raw_tree=_tail_loop_past_crossing())
def test_extras_and_boundary_official_preflight_oracle(raw_tree: dict[str, Any]) -> None:
    doc = ExperimentDocument.from_tree(raw_tree)
    preflight = validate_static(doc)
    errors = [i for i in preflight if i.level is Level.ERROR]
    payload = json.dumps(raw_tree, separators=(",", ":")).encode("utf-8")
    t0 = time.perf_counter()
    issue = json_step_limit_issue(payload)
    assert time.perf_counter() - t0 < 1.0

    # Official preflight accepts (within MAX_STEPS and valid): precheck must never refuse.
    if not errors:
        assert issue is None
    # Whenever precheck returns an Issue, official preflight has the exact same limit Issue.
    if issue is not None:
        assert issue.code == "experiment.limit"
        assert issue.path == "program"
        assert any(
            i.code == "experiment.limit" and i.path == issue.path and i.args == issue.args
            for i in errors
        )
    if sum(1 for _ in doc.all_steps()) <= MAX_STEPS:
        assert count_program_steps(raw_tree["program"]) == sum(1 for _ in iter_steps(doc.program))


@given(case=_model_cases())
@example(case=(ExperimentDocument(id="d", name="d"), 0))
@example(
    case=(
        ExperimentDocument(
            id="d2000",
            name="d2000",
            program=tuple(LogStep(id=f"b{i}", message="x") for i in range(2000)),
        ),
        0,
    )
)
def test_model_index_and_progress_linear_oracles(
    case: tuple[ExperimentDocument, int],
) -> None:
    doc, cleanup_count = case
    expected_steps = list(iter_steps(doc.program))
    for role in doc.roles:
        if role.cleanup is not None:
            expected_steps.extend(iter_steps(role.cleanup.steps))
    expected_ids = [s.id for s in expected_steps]
    assert len(expected_ids) == len(set(expected_ids))

    t0 = time.perf_counter()
    model = StepTreeModel()
    model.set_document(doc)
    expected_root_rows = len(doc.program) + (1 if cleanup_count else 0)
    assert model.rowCount() == expected_root_rows
    assert _model_ids(model) == expected_ids

    for i, step in enumerate(expected_steps):
        idx = model.index_of_step(step.id, i % 5)
        assert idx.isValid()
        assert model.step_id_at(idx) == step.id
        node = model.node_at(idx)
        assert node is not None and node.step is step
    assert not model.index_of_step("missing-id").isValid()

    events: list[Any] = []
    model.dataChanged.connect(lambda *args: events.append(args))
    target = expected_ids[0] if expected_ids else "cur"
    model.set_run_progress(target, frozenset(), {}, cleanup_active=False)
    events.clear()
    model.set_run_progress(target, frozenset(), {}, cleanup_active=False)
    assert events == []

    next_target = expected_ids[-1] if expected_ids else "other"
    if next_target != target and expected_ids:
        model.set_run_progress(next_target, frozenset(), {}, cleanup_active=False)
        assert 0 < len(events) <= 2

    assert time.perf_counter() - t0 < 1.0
    # Raw tree roundtrip count must agree with domain iter_steps on the clean program tree.
    raw_program = [step_to_tree(s) for s in doc.program]
    assert count_program_steps(raw_program) == sum(1 for _ in iter_steps(doc.program))


@given(count=st.one_of(st.integers(MAX_STEPS - 2, MAX_STEPS + 20), st.just(40000)))
@example(count=MAX_STEPS)
@example(count=MAX_STEPS + 1)
@example(count=40000)
def test_precheck_boundary_and_hostile_limit(count: int) -> None:
    unit = b'{"kind":"log"}'
    body = (unit + b",") * (count - 1) + unit
    payload = b'{"format":"protobench.experiment","roles":[],"program":[' + body + b"]}"
    t0 = time.perf_counter()
    issue = json_step_limit_issue(payload)
    elapsed = time.perf_counter() - t0
    assert elapsed < 1.0
    if count > MAX_STEPS:
        assert issue is not None
        assert issue.code == "experiment.limit"
        assert issue.path == "program"
        assert dict(issue.args)["count"] == str(count)
        assert dict(issue.args)["maximum"] == str(MAX_STEPS)
    else:
        assert issue is None


@given(tail=st.binary(max_size=200), program_prefix=st.booleans())
@example(tail=b"\xff\xfe", program_prefix=True)
@example(tail=b"[]" * 5000, program_prefix=False)
def test_malformed_json_precheck_total(tail: bytes, program_prefix: bool) -> None:
    prefix = (
        b'{"format":"protobench.experiment","program":'
        if program_prefix
        else b'{"format":"protobench.experiment",'
    )
    issue = json_step_limit_issue(prefix + tail)
    if issue is not None:
        assert issue.code == "experiment.limit"
