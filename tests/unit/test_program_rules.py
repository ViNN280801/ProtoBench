"""Editing experiment monitors and guards on one document history."""

from __future__ import annotations

import importlib
from dataclasses import replace
from pathlib import Path

import pytest

from protobench.application.experiment_editor import EditMode, ExperimentEditor
from protobench.domain.model.experiment import Guard, Monitor, SendSpec, SetStep
from protobench.domain.model.experiment_preflight import MAX_GUARDS, MAX_MONITORS
from protobench.infrastructure.formats import ExperimentCodec
from protobench.infrastructure.formats.files import Files

pytestmark = pytest.mark.unit

POLL = Monitor("meter", SendSpec(role="meter", command="read"))
GUARD = Guard("meter", "meter.read.v > 5")


@pytest.mark.parametrize("suffix", [".json", ".yaml", ".ini"])
def test_rule_extensions_follow_rename_removal_save_and_undo(tmp_path: Path, suffix: str) -> None:
    codec = ExperimentCodec(importlib.import_module)
    files = Files(codec, "0.1.0.0")
    path = tmp_path / ("program" + suffix)
    doc = replace(ExperimentEditor().model, monitors=(POLL,), guards=(GUARD,))
    tree = doc.to_tree()
    tree["roles"][0]["x-origin"] = "role"
    tree["monitors"][0]["x-origin"] = "monitor"
    tree["monitors"][0]["send"].update({"x-send": "keep", "await": "response", "retries": 3})
    tree["guards"][0]["x-origin"] = "guard"
    editor = ExperimentEditor(codec=codec, files=files, preserved_doc=codec.validate(tree))
    original = editor.model.monitors[0]
    updated = replace(original, id="poll", period_ms=250)

    assert editor.change_rule(original, updated) is None
    assert editor.change_rule(GUARD, None) is None
    assert editor.save(path).ok
    assert editor.undo()
    assert editor.save().ok
    result = files.read(path).root.tree()
    assert result["roles"][0]["x-origin"] == "role"
    assert result["guards"][0] == tree["guards"][0]
    assert result["monitors"][0] == {**tree["monitors"][0], "id": "poll", "period_ms": 250}

    assert editor.undo()
    assert editor.merged_tree()["monitors"] == tree["monitors"]
    assert editor.redo()
    assert editor.change_rule(updated, None) is None
    assert editor.change_rule(None, POLL) is None
    assert "x-origin" not in editor.merged_tree()["monitors"][0]


@pytest.mark.parametrize(
    "bad",
    [
        Guard("Upper", "v > 0"),
        Guard("alarm", "missing > 0"),
        Guard("a", "v +"),
        replace(POLL, period_ms=0),
        replace(POLL, max_misses=65537),
        Monitor("bad", SendSpec(role="missing", command="read")),
        Monitor("bad", SendSpec(role="meter", command="no spaces")),
        Monitor("bad", SendSpec(role="meter", command="read", params_expr=(("p", "v"),))),
    ],
)
def test_invalid_rule_does_not_dirty_document_or_history(bad: Monitor | Guard) -> None:
    base = replace(
        ExperimentEditor().model, program=(SetStep(id="write", variable="v", value="2"),)
    )
    editor = ExperimentEditor(base)
    assert editor.change_rule(None, bad) is not None
    assert not editor.document.modified and not editor.can_undo()


@pytest.mark.parametrize("rule", [POLL, GUARD])
def test_stale_duplicate_locked_and_redundant_changes(rule: Monitor | Guard) -> None:
    editor = ExperimentEditor()
    assert editor.change_rule(None, rule) is None
    assert editor.change_rule(None, rule) is not None
    assert editor.change_rule(rule, rule) is None
    assert editor.change_rule(replace(rule, id="wrong"), None) is not None
    for mode in (EditMode.LOCKED, EditMode.PARAMS_ONLY):
        editor.set_edit_mode(mode)
        assert editor.change_rule(rule, None) is not None
        assert not editor.can_undo()
    editor.set_edit_mode(EditMode.FREE)
    assert editor.undo()
    assert not editor.document.modified


def test_collection_limits() -> None:
    editor = ExperimentEditor(
        replace(
            ExperimentEditor().model,
            monitors=tuple(replace(POLL, id=f"m{i}") for i in range(MAX_MONITORS)),
            guards=tuple(replace(GUARD, id=f"g{i}") for i in range(MAX_GUARDS)),
        )
    )
    assert editor.change_rule(None, POLL) is not None
    assert editor.change_rule(None, GUARD) is not None
    assert not editor.can_undo()


def test_parameter_type_changes_mark_dirty_and_round_trip(tmp_path: Path) -> None:
    codec = ExperimentCodec(importlib.import_module)
    files = Files(codec, "0.1.0.0")
    path = tmp_path / "poll.json"
    editor = ExperimentEditor(codec=codec, files=files)
    previous = None
    for value in (True, 1, 1.0):
        current = replace(POLL, send=replace(POLL.send, params=(("p", value),)))
        assert editor.change_rule(previous, current) is None
        assert bool(editor.document.modified)
        assert editor.undo() and not bool(editor.document.modified)
        assert editor.redo() and bool(editor.document.modified)
        assert editor.save(path).ok
        stored = files.read(path).experiment.monitors[0].send.params_dict()
        assert type(stored["p"]) is type(value)
        previous = current
