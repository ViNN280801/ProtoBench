"""A2 expfile fix unit tests: open limits, O(N) model index and batched updates."""

from __future__ import annotations

import importlib
import json
import time
from pathlib import Path
from unittest.mock import patch
from typing import Any

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from protobench.application.experiment_open_index import (
    MAX_JSON_BYTES,
    count_program_steps,
    json_step_limit_issue,
)
from protobench.domain.formats.descriptors import EXPERIMENT_KIND
from protobench.domain.formats.document import FormatError
from protobench.domain.model.experiment import ExperimentDocument
from protobench.domain.model.experiment_preflight import MAX_STEPS
from protobench.infrastructure.formats import ExperimentCodec
from protobench.infrastructure.formats.files import Files
from protobench.presentation.areas.programs import ProgramsArea, _early_step_limit_issue
from protobench.presentation.context import UiContext
from protobench.presentation.program_tab.step_model import StepTreeModel


def _tree(n: int, doc_id: str = "exp") -> dict[str, Any]:
    return {
        "format": EXPERIMENT_KIND,
        "format_version": 1,
        "app": {"version": "0.1.0.0"},
        "id": doc_id,
        "name": doc_id,
        "roles": [{"id": "r1", "protocol": {"id": "p1", "file": "protocols/p.json"}}],
        "program": [{"id": f"s{i}", "kind": "log", "message": f"log {i}"} for i in range(n)],
    }


def _write(path: Path, tree: dict[str, Any]) -> Path:
    path.write_text(json.dumps(tree, separators=(",", ":")), encoding="utf-8")
    return path


def _area(ctx: UiContext) -> ProgramsArea:
    codec = ExperimentCodec(importlib.import_module)
    return ProgramsArea(ctx, codec=codec, files=Files(codec, "0.1.0.0"))


def test_count_program_steps_nested_and_non_list_items() -> None:
    program: list[Any] = [
        {"kind": "loop", "steps": [{"kind": "log"}, {"kind": "if", "then": [{"kind": "log"}]}]},
        {
            "kind": "if",
            "then": [{"kind": "log"}, {"kind": "log"}],
            "else": [{"kind": "log"}],
        },
        {
            "kind": "parallel",
            "branches": [
                {"id": "b1", "steps": [{"kind": "log"}, {"kind": "log"}]},
                {"id": "b2", "steps": [{"kind": "log"}]},
                "bad-branch",
            ],
        },
        "junk",
        42,
        None,
    ]
    # 6 top-level + 2 loop children + 1 nested then + 2 then + 1 else + 3 parallel = 15
    assert count_program_steps(program) == 15
    assert count_program_steps([]) == 0


def test_precheck_limit_boundaries_and_malformed_inputs() -> None:
    base = _tree(MAX_STEPS)
    raw = json.dumps(base, separators=(",", ":")).encode()
    assert len(raw) < MAX_JSON_BYTES
    assert json_step_limit_issue(raw) is None

    over = json.dumps(_tree(MAX_STEPS + 1), separators=(",", ":")).encode()
    issue = json_step_limit_issue(over)
    assert issue is not None
    assert issue.code == "experiment.limit"
    assert issue.path == "program"
    assert dict(issue.args) == {
        "count": str(MAX_STEPS + 1),
        "maximum": str(MAX_STEPS),
        "name": "steps",
    }

    for bad in (
        b"",
        b"not json",
        b"[]",
        b"null",
        b"\xff\xfe",
        b'{"format":"protobench.experiment","program":{}}',
    ):
        assert json_step_limit_issue(bad) is None

    wrong_kind = _tree(MAX_STEPS + 1)
    wrong_kind["format"] = "protobench.protocol"
    assert json_step_limit_issue(json.dumps(wrong_kind).encode()) is None

    deep = b'{"format":"protobench.experiment","program":' + b"[" * 5000 + b"]" * 5000 + b"}"
    assert json_step_limit_issue(deep) is None


def test_precheck_issue_matches_codec_limit_error() -> None:
    codec = ExperimentCodec(importlib.import_module)
    doc = codec.validate(_tree(MAX_STEPS))
    assert len(doc.experiment.program) == MAX_STEPS

    with pytest.raises(FormatError) as ei:
        codec.validate(_tree(MAX_STEPS + 1))
    assert ei.value.problem.code == "experiment.limit"
    early = json_step_limit_issue(json.dumps(_tree(MAX_STEPS + 1)).encode())
    assert early is not None
    assert early.code == ei.value.problem.code
    assert early.path == ei.value.problem.path
    assert early.args == ei.value.problem.args


def test_step_model_lookup_progress_diff_and_editability_cache() -> None:
    tree = _tree(0)
    tree["program"] = [
        {
            "id": "lp",
            "kind": "loop",
            "count": 2,
            "steps": [
                {"id": "a", "kind": "log", "message": "a"},
                {
                    "id": "if1",
                    "kind": "if",
                    "when": "x",
                    "then": [{"id": "b", "kind": "log", "message": "b"}],
                    "else": [{"id": "c", "kind": "log", "message": "c"}],
                },
            ],
        },
        {
            "id": "par",
            "kind": "parallel",
            "timeout_ms": 1000,
            "branches": [
                {"id": "r1", "steps": [{"id": "p1", "kind": "log", "message": "p1"}]},
                {"id": "r2", "steps": [{"id": "p2", "kind": "log", "message": "p2"}]},
            ],
        },
    ]
    tree["roles"][0]["cleanup"] = {
        "deadline_ms": 1000,
        "steps": [{"id": "cl", "kind": "log", "message": "cl"}],
    }
    doc = ExperimentDocument.from_tree(tree)
    model = StepTreeModel()
    model.set_document(doc)

    expected_ids = ["lp", "a", "if1", "b", "c", "par", "p1", "p2", "cl"]
    for sid in expected_ids:
        idx = model.index_of_step(sid, 4)
        assert idx.isValid()
        assert model.step_id_at(idx) == sid
    assert model.has_program_step("a") is True
    assert model.has_program_step("cl") is False
    assert not model.index_of_step("missing").isValid()

    with patch.object(model, "index", wraps=model.index) as spy:
        for sid in expected_ids:
            model.index_of_step(sid)
    assert spy.call_count <= 12 * len(expected_ids)

    emitted: list[Any] = []
    model.dataChanged.connect(lambda *args: emitted.append(args))
    model.set_run_progress("a", frozenset(), {}, cleanup_active=False)
    assert emitted
    assert model.index_of_step("a", 0) in [args[0] for args in emitted]
    emitted.clear()
    model.set_run_progress("a", frozenset(), {}, cleanup_active=False)
    assert emitted == []
    model.set_run_progress("b", frozenset({"a"}), {}, cleanup_active=False)
    assert emitted
    assert all(top.row() >= 0 for top, _bottom, _roles in emitted)
    assert not model.index_of_step("cl", 3).flags() & Qt.ItemFlag.ItemIsEditable

    flags_calls = [0]
    model.dataChanged.connect(lambda *args: flags_calls.__setitem__(0, flags_calls[0] + 1))
    flags_calls[0] = 0
    model.emit_error_flags_changed()
    assert flags_calls[0] == 0

    editable = [True]
    model.set_translator(
        lambda key, **kw: key,
        "hold",
        ["c0", "c1", "c2", "c3", "c4"],
        can_edit_error=lambda _sid: editable[0],
    )
    flags_calls[0] = 0
    model.emit_error_flags_changed()
    assert flags_calls[0] == 0
    editable[0] = False
    model.emit_error_flags_changed()
    assert flags_calls[0] == 1
    assert not (model.index_of_step("a", 3).flags() & Qt.ItemFlag.ItemIsEditable)


def test_open_from_path_boundaries_and_atomic_refusal(ui_ctx: UiContext, tmp_path: Path) -> None:
    area = _area(ui_ctx)
    try:
        base_path = _write(tmp_path / "base.json", _tree(3, "base"))
        assert area.open_from_path(base_path) is True
        base_editor = area.editor

        for name, n in (("over_one.json", MAX_STEPS + 1), ("hostile_40k.json", 40000)):
            path = _write(tmp_path / name, _tree(n, name))
            t0 = time.perf_counter()
            ok = area.open_from_path(path)
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            assert ok is False
            assert elapsed_ms < 200.0, f"{name} refusal took {elapsed_ms:.1f} ms"
            assert area.editor is base_editor
            assert area.steps_model.rowCount() == 3
            assert area.problem_label.text()

        wrong_kind = _tree(40000, "wrong_kind")
        wrong_kind["format"] = "protobench.other"
        assert area.open_from_path(_write(tmp_path / "wrong.json", wrong_kind)) is False
        assert area.editor is base_editor

        non_json = _write(tmp_path / "over.txt", _tree(40000, "non_json"))
        assert area.open_from_path(non_json) is False
        assert area.editor is base_editor
        assert _early_step_limit_issue(tmp_path / "missing.json") is None
        directory = tmp_path / "folder.json"
        directory.mkdir()
        assert _early_step_limit_issue(directory) is None

        max_path = _write(tmp_path / "max.json", _tree(MAX_STEPS, "max_doc"))
        t0 = time.perf_counter()
        ok = area.open_from_path(max_path)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        assert ok is True
        assert elapsed_ms < 3000.0
        assert area.editor.model.id == "max_doc"
        assert area.steps_model.rowCount() == MAX_STEPS
        last = area.steps_model.index_of_step(f"s{MAX_STEPS - 1}")
        assert last.isValid() and area.steps_model.step_id_at(last) == f"s{MAX_STEPS - 1}"
    finally:
        area.shutdown()
        area.deleteLater()
        QApplication.processEvents()


def test_open_from_path_2000_steps_fresh_area_under_200ms(
    ui_ctx: UiContext, tmp_path: Path
) -> None:
    area = _area(ui_ctx)
    try:
        path = _write(tmp_path / "v2000.json", _tree(2000, "fresh"))
        t0 = time.perf_counter()
        ok = area.open_from_path(path)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        assert ok is True
        assert elapsed_ms < 200.0, f"fresh 2000-step open took {elapsed_ms:.1f} ms"
        assert area.steps_model.rowCount() == 2000
    finally:
        area.shutdown()
        area.deleteLater()
        QApplication.processEvents()
