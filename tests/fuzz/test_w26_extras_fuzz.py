"""Property fuzz: F6 extras survive real editor operations, undo/redo and 3-format round trips."""

from __future__ import annotations

import importlib
from typing import Any

from hypothesis import given, strategies as st

from protobench.application.experiment_editor import ExperimentEditor
from protobench.domain.model.experiment import ExperimentDocument, OnError, StepKind
from protobench.infrastructure.formats import ExperimentCodec


def _codec() -> ExperimentCodec:
    return ExperimentCodec(importlib.import_module)


_IDS = ("x-one", "x-two", "x-three")


@st.composite
def trees_with_extras(draw: st.DrawFn) -> dict[str, Any]:
    n_steps = draw(st.integers(min_value=1, max_value=6))
    tag = draw(st.text(alphabet="abcdefghijklmnopqrstuvwxyz0123456789", min_size=1, max_size=8))
    steps: list[dict[str, Any]] = []
    for i in range(n_steps):
        kind = draw(st.sampled_from(("send", "wait", "log")))
        if kind == "send":
            steps.append(
                {
                    "id": f"s{i}",
                    "kind": "send",
                    "x-step_tag": f"{tag}-{i}",
                    "send": {
                        "role": "meter",
                        "command": "read",
                        "params": {"n": i},
                        "x-send_tag": tag,
                    },
                }
            )
        elif kind == "wait":
            steps.append(
                {"id": f"s{i}", "kind": "wait", "duration_ms": 10 + i, "x-step_tag": f"{tag}-{i}"}
            )
        else:
            steps.append(
                {"id": f"s{i}", "kind": "log", "message": f"m{i}", "x-step_tag": f"{tag}-{i}"}
            )
    return {
        "format": "protobench.experiment",
        "format_version": 1,
        "app": {"version": "0.1.0.0"},
        "id": f"exp_{tag}",
        "name": "Generated extras program",
        "roles": [
            {
                "id": "meter",
                "protocol": {"id": "meter_proto"},
                "response_timeout_ms": 500,
                "x-role_tag": tag,
                "cleanup": {
                    "deadline_ms": 3000,
                    "steps": [
                        {"id": "c_off", "kind": "send", "send": {"role": "meter", "command": "off"}}
                    ],
                },
            }
        ],
        "program": steps,
        "x-root_tag": {"tag": tag, "nested": [tag, 1, False]},
    }


@given(
    tree=trees_with_extras(),
    actions=st.lists(
        st.tuples(
            st.integers(min_value=0, max_value=5),
            st.integers(min_value=0, max_value=10),
            st.integers(min_value=0, max_value=3),
        ),
        max_size=8,
    ),
)
def test_extras_survive_editor_ops_undo_redo_and_three_formats(
    tree: dict[str, Any], actions: list[tuple[int, int, int]]
) -> None:
    codec = _codec()
    preserved = codec.validate(tree)
    ed = ExperimentEditor(preserved_doc=preserved, codec=codec)

    original_step_ids = [s["id"] for s in tree["program"]]
    for op, a, b in actions:
        program_ids = [s.id for s in ed.model.program]
        target = program_ids[a % len(program_ids)] if program_ids else "none"
        if op == 0 and program_ids:
            ed.move_step(target, 1 if b % 2 else -1)
        elif op == 1:
            ed.add_step(StepKind.SEND, index=b)
        elif op == 2 and program_ids:
            ed.remove_step(target)
        elif op == 3 and program_ids:
            ed.set_send_param(target, "n", b * 3)
        elif op == 4 and program_ids:
            ed.set_on_error(target, OnError.SKIP)
        elif op == 5:
            ed.undo() if b % 2 else ed.redo()

    merged = ed.merged_tree()
    assert ExperimentDocument.from_tree(merged) == ed.model
    assert merged["x-root_tag"] == tree["x-root_tag"]
    assert merged["roles"][0]["x-role_tag"] == tree["roles"][0]["x-role_tag"]
    assert merged["roles"][0]["cleanup"]["steps"][0]["id"] == "c_off"

    doc = codec.validate(merged)
    for fmt in ("json", "yaml", "ini"):
        encoded = codec.encode(doc, fmt)
        decoded = codec.decode(encoded, fmt)
        assert decoded.root.tree() == doc.root.tree()
    # JSON -> YAML -> INI -> JSON chain retains exact preserved root tree too.
    cur = doc
    for fmt in ("yaml", "ini", "json"):
        cur = codec.decode(codec.encode(cur, fmt), fmt)
    assert cur.root.tree() == doc.root.tree()

    # Surviving original steps still carry their own tag (never another step's).
    survivors = {s["id"]: s for s in merged["program"]}
    for sid in original_step_ids:
        if sid in survivors:
            assert survivors[sid]["x-step_tag"] == next(
                s["x-step_tag"] for s in tree["program"] if s["id"] == sid
            )
