"""A2 expfile fix unit tests: open limits, O(N) model index and batched updates."""

from __future__ import annotations

import gc
import importlib
import json
import subprocess
import sys
import time
from pathlib import Path
from unittest.mock import patch
from typing import Any

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from protobench.application.experiment_editor import ExperimentEditor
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
from protobench_ui.presentation.areas.programs import ProgramsArea, _early_step_limit_issue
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


def _write(path: Path, tree: dict[str, Any], *, warm: bool = False) -> Path:
    raw = json.dumps(tree, separators=(",", ":")).encode()
    path.write_bytes(raw)
    if warm:
        # Finish the first read of the newly created file before timing the UI.
        assert path.read_bytes() == raw
    return path


def _area(ctx: UiContext) -> ProgramsArea:
    codec = ExperimentCodec(importlib.import_module)
    return ProgramsArea(ctx, codec=codec, files=Files(codec, "0.1.0.0"))


def test_count_program_steps_nested_and_non_list_items() -> None:
    clean: list[Any] = [
        {
            "kind": "loop",
            "steps": [
                {"kind": "log"},
                {"kind": "if", "then": [{"kind": "log"}]},
            ],
        },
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
            ],
        },
    ]
    # loop subtree 4 + if subtree 4 + parallel subtree 4 = 12
    assert count_program_steps(clean) == 12
    assert count_program_steps([]) == 0
    assert count_program_steps([*clean, "junk", 42, None]) is None
    assert count_program_steps([{"kind": "loop", "steps": "bad"}]) is None
    assert count_program_steps([{"kind": "unknown_kind", "steps": []}]) is None
    # Extras container keys on a leaf kind are ignored, not descended into.
    assert count_program_steps([{"kind": "log", "steps": "ignored"}]) == 1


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
            path = _write(tmp_path / name, _tree(n, name), warm=True)
            gc.collect()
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
        assert area.open_from_path(max_path) is True
        assert area.editor.model.id == "max_doc"
        assert area.steps_model.step_id_at(area.steps.currentIndex()) == "s0"
        assert area.steps_model.rowCount() == MAX_STEPS
        last = area.steps_model.index_of_step(f"s{MAX_STEPS - 1}")
        assert last.isValid() and area.steps_model.step_id_at(last) == f"s{MAX_STEPS - 1}"
    finally:
        area.shutdown()
        area.deleteLater()
        QApplication.processEvents()


def test_open_from_path_2000_steps_fresh_area_under_200ms(
    settings_file: Path, tmp_path: Path
) -> None:
    _check_fresh_open(settings_file, tmp_path, 2000, 200.0)


def test_open_from_path_max_steps_under_three_seconds(settings_file: Path, tmp_path: Path) -> None:
    _check_fresh_open(settings_file, tmp_path, MAX_STEPS, 3000.0)


def _check_fresh_open(settings_file: Path, tmp_path: Path, steps: int, limit_ms: float) -> None:
    """Measure one fresh open without coverage tracing or leftover Qt events."""
    from protobench.infrastructure.profile_ini import atomic_write, render_ini

    atomic_write(
        settings_file, render_ini({"ui/language": "en", "ui/theme": "light"}).encode("utf-8")
    )
    path = _write(tmp_path / "fresh.json", _tree(steps, "fresh"), warm=True)
    result = tmp_path / "timing.json"
    subprocess.run(
        [sys.executable, str(Path(__file__).resolve()), str(settings_file), str(path), str(result)],
        timeout=60,
        check=True,
    )
    report = json.loads(result.read_text(encoding="utf-8"))
    assert report["ok"] is True
    elapsed_ms = report["elapsed_ms"]
    assert elapsed_ms < limit_ms, f"fresh {steps}-step open took {elapsed_ms:.1f} ms"
    assert report["rows"] == steps


def _measure_fresh_open(settings_file: Path, path: Path, result: Path) -> None:
    from protobench.app import build

    app = QApplication([])
    ctx = build(app, settings_file)
    area = _area(ctx)
    try:
        gc.collect()
        t0 = time.perf_counter()
        ok = area.open_from_path(path)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        report = {"ok": ok, "elapsed_ms": elapsed_ms, "rows": area.steps_model.rowCount()}
        result.write_text(json.dumps(report), encoding="utf-8")
    finally:
        area.shutdown()
        area.deleteLater()
        app.processEvents()
        ctx.settings.sync()


def _structured_tree(program_target: int, cleanup_n: int, doc_id: str = "struct") -> dict[str, Any]:
    skeleton: list[dict[str, Any]] = [
        {
            "id": "lp0",
            "kind": "loop",
            "count": 2,
            "steps": [
                {
                    "id": "if0",
                    "kind": "if",
                    "when": "1 == 1",
                    "then": [
                        {
                            "id": "par0",
                            "kind": "parallel",
                            "timeout_ms": 1000,
                            "branches": [
                                {
                                    "id": "b0",
                                    "steps": [
                                        {"id": "pa0", "kind": "log", "message": "a"},
                                        {"id": "pa1", "kind": "log", "message": "b"},
                                    ],
                                },
                                {
                                    "id": "b1",
                                    "steps": [
                                        {"id": "pb0", "kind": "log", "message": "c"},
                                        {"id": "pb1", "kind": "log", "message": "d"},
                                    ],
                                },
                            ],
                        }
                    ],
                    "else": [
                        {"id": "el0", "kind": "log", "message": "e"},
                        {"id": "el1", "kind": "log", "message": "f"},
                        {"id": "el2", "kind": "log", "message": "g"},
                    ],
                }
            ],
        }
    ]
    # Skeleton official program steps: 1 loop + 1 if + 1 parallel + 4 branch logs + 3 else logs = 10
    fillers = program_target - 10
    assert fillers >= 0
    program = skeleton + [
        {"id": f"f{i}", "kind": "log", "message": f"m{i}"} for i in range(fillers)
    ]
    tree = _tree(0, doc_id)
    tree["program"] = program
    if cleanup_n:
        tree["roles"][0]["cleanup"] = {
            "deadline_ms": 5000,
            "steps": [
                {"id": f"c{i}", "kind": "log", "message": f"cm{i}"} for i in range(cleanup_n)
            ],
        }
    return tree


@pytest.mark.parametrize(
    ("n", "mode"),
    [
        (3, "steps"),
        (3, "then"),
        (MAX_STEPS, "steps"),
        (MAX_STEPS, "then"),
        (6000, "steps"),
    ],
)
def test_a2exp_r1_extras_keys_do_not_false_refuse(
    ui_ctx: UiContext, tmp_path: Path, n: int, mode: str
) -> None:
    name = f"extra_{mode}_{n}"
    tree = _tree(n, name)
    for i, step in enumerate(tree["program"]):
        fake = [{"id": f"x{i}_{k}", "kind": "log", "message": "x"} for k in range(2)]
        if mode == "steps":
            step["steps"] = fake
        else:
            step["then"] = fake
            step["branches"] = [{"id": f"bx{i}", "steps": fake}]
    path = _write(tmp_path / f"{name}.json", tree)
    assert json_step_limit_issue(path.read_bytes()) is None
    assert _early_step_limit_issue(path) is None
    if n == 3:
        _check_extras_open(ui_ctx, path, n)
    else:
        # Keep tracing and the shared Qt heap out of the parser's eight-second deadline.
        subprocess.run(
            [sys.executable, __file__, "--extras", str(ui_ctx.settings_path), str(path), str(n)],
            check=True,
            timeout=60,
        )


def _check_extras_open(ui_ctx: UiContext, path: Path, n: int) -> None:
    codec = ExperimentCodec(importlib.import_module)
    base_editor = ExperimentEditor.open_file(path, codec=codec, files=Files(codec, "0.1.0.0"))
    assert sum(1 for _ in base_editor.model.all_steps()) == n
    area = _area(ui_ctx)
    try:
        assert area.open_from_path(path) is True
        assert area.editor.model.id == path.stem
        assert area.steps_model.rowCount() == n
    finally:
        area.shutdown()
        area.deleteLater()
        QApplication.processEvents()


def test_a2exp_nested_boundary_official_codec_matches_precheck(tmp_path: Path) -> None:
    codec = ExperimentCodec(importlib.import_module)
    for program_n, cleanup_n in (
        (MAX_STEPS - 2, 2),
        (MAX_STEPS - 5, 5),
    ):
        tree = _structured_tree(program_n, cleanup_n, f"b{program_n}_{cleanup_n}")
        raw = json.dumps(tree, separators=(",", ":")).encode()
        codec.validate(tree)
        assert json_step_limit_issue(raw) is None

        over_tree = _structured_tree(program_n + 1, cleanup_n, f"o{program_n}_{cleanup_n}")
        over_raw = json.dumps(over_tree, separators=(",", ":")).encode()
        with pytest.raises(FormatError) as ei:
            codec.validate(over_tree)
        assert ei.value.problem.code == "experiment.limit"
        issue = json_step_limit_issue(over_raw)
        assert issue is not None
        assert issue.code == ei.value.problem.code
        assert issue.path == ei.value.problem.path
        assert issue.args == ei.value.problem.args


def _check_exact_limit(path: Path) -> None:
    codec = ExperimentCodec(importlib.import_module)
    with pytest.raises(FormatError) as ei:
        ExperimentEditor.open_file(path, codec=codec, files=Files(codec, "0.1.0.0"))
    base = ei.value.problem
    assert base.code == "experiment.limit"
    early = json_step_limit_issue(path.read_bytes())
    assert early is not None
    assert early.code == base.code
    assert early.path == base.path
    assert early.args == base.args, f"{path.name}: {early.args} != {base.args}"


def test_a2exp_r2_exact_count_args_match_base(ui_ctx: UiContext, tmp_path: Path) -> None:
    def with_cleanup(n_prog: int, n_clean: int) -> dict[str, Any]:
        t = _tree(n_prog)
        t["roles"][0]["cleanup"] = {
            "deadline_ms": 100000,
            "steps": [{"id": f"c{i}", "kind": "log", "message": "c"} for i in range(n_clean)],
        }
        return t

    # The full 40k decode has an eight-second deadline, including any tracing overhead.
    large = _write(tmp_path / "over_exact_40k.json", with_cleanup(40000, 5))
    subprocess.run([sys.executable, __file__, "--limit", str(large)], check=True, timeout=30)

    cases: list[dict[str, Any]] = [
        with_cleanup(10001, 10),
        with_cleanup(10000, 5),
    ]
    loop_after = _tree(10001)
    loop_after["program"].append(
        {
            "id": "lp_after",
            "kind": "loop",
            "count": 2,
            "steps": [{"id": f"lc{i}", "kind": "log", "message": "x"} for i in range(500)],
        }
    )
    cases.append(loop_after)
    par_after = _tree(10001)
    par_after["program"].append(
        {
            "id": "par_after",
            "kind": "parallel",
            "timeout_ms": 1000,
            "branches": [
                {
                    "id": "pb",
                    "steps": [{"id": f"pc{i}", "kind": "log", "message": "x"} for i in range(200)],
                }
            ],
        }
    )
    cases.append(par_after)

    for idx, tree in enumerate(cases):
        _check_exact_limit(_write(tmp_path / f"over_exact_{idx}.json", tree))

    area = _area(ui_ctx)
    try:
        for n in (40000, 150000):
            p = _write(tmp_path / f"t{n}.json", _tree(n), warm=True)
            gc.collect()
            t0 = time.perf_counter()
            ok = area.open_from_path(p)
            ms = (time.perf_counter() - t0) * 1000.0
            assert ok is False and ms < 2000.0
    finally:
        area.shutdown()
        area.deleteLater()
        QApplication.processEvents()


def test_a2exp_r3_bom_over_limit_matches_base(ui_ctx: UiContext, tmp_path: Path) -> None:
    from protobench.application.experiment_editor import ExperimentEditor

    codec = ExperimentCodec(importlib.import_module)
    files = Files(codec, "0.1.0.0")
    raw = b"\xef\xbb\xbf" + json.dumps(_tree(40000), separators=(",", ":")).encode("utf-8")
    path = tmp_path / "bom40k.json"
    path.write_bytes(raw)
    with pytest.raises(FormatError) as ei:
        ExperimentEditor.open_file(path, codec=codec, files=files)
    base = ei.value.problem
    assert base.code == "formats.syntax"
    assert json_step_limit_issue(raw) is None
    area = _area(ui_ctx)
    try:
        assert area.open_from_path(path) is False
        expected_text = area._ctx.t("programs.file.error", reason=area._ctx.issue_text(base))
        assert area.problem_label.text() == expected_text
    finally:
        area.shutdown()
        area.deleteLater()
        QApplication.processEvents()


if __name__ == "__main__":
    if sys.argv[1] == "--limit":
        _check_exact_limit(Path(sys.argv[2]))
    elif sys.argv[1] == "--extras":
        from protobench.app import build

        app = QApplication([])
        _check_extras_open(build(app, Path(sys.argv[2])), Path(sys.argv[3]), int(sys.argv[4]))
    else:
        _measure_fresh_open(Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3]))
