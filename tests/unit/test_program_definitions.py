"""Program definitions, their references and their extension data share one history."""

from __future__ import annotations

import importlib
from dataclasses import replace
from pathlib import Path

import pytest

from protobench.application.experiment_editor import EditMode, ExperimentEditor
from protobench.domain.model.experiment import (
    Guard,
    Monitor,
    SendSpec,
    ProtocolRef,
    RecordStep,
    Role,
    Series,
    SeriesSource,
    StepKind,
    Variable,
    VariableType,
)
from protobench.infrastructure.formats import ExperimentCodec
from protobench.infrastructure.formats.files import Files

pytestmark = pytest.mark.unit

READING = Series("sample", source=SeriesSource("meter", "read", "value"))
ROLE = Role("second", ProtocolRef("probe"))
VALUE = Variable("temp", VariableType.INT, 3)


@pytest.mark.parametrize("suffix", [".json", ".yaml", ".ini"])
def test_definition_extensions_follow_rename_delete_save_and_undo(
    tmp_path: Path, suffix: str
) -> None:
    codec = ExperimentCodec(importlib.import_module)
    files = Files(codec, "0.1.0.0")
    model = replace(ExperimentEditor().model, variables=(VALUE,), series=(READING,))
    tree = model.to_tree()
    tree["roles"][0]["protocol"]["x-origin"] = "protocol"
    tree["variables"][0]["x-origin"] = "variable"
    tree["series"][0]["source"]["x-origin"] = "source"
    editor = ExperimentEditor(codec=codec, files=files, preserved_doc=codec.validate(tree))
    assert editor.change_definition(READING, Series("sample", expression="temp")) is not None
    renamed = replace(READING, id="meter", unit="V")
    assert editor.change_definition(READING, renamed) is None
    assert editor.change_definition(VALUE, None) is None
    path = tmp_path / ("program" + suffix)
    assert editor.save(path).ok
    assert editor.undo()
    assert editor.save().ok
    result = files.read(path).root.tree()
    assert result["variables"] == tree["variables"]
    assert result["roles"] == tree["roles"]
    assert result["series"] == [{**tree["series"][0], "id": "meter", "unit": "V"}]
    assert editor.undo()
    assert editor.merged_tree() == tree
    assert editor.redo()
    assert editor.change_definition(renamed, None) is None
    assert editor.change_definition(None, READING) is None
    assert "x-origin" not in editor.merged_tree()["series"][0]["source"]


def test_references_in_rules_expressions_and_steps_block_destructive_changes() -> None:
    editor = ExperimentEditor(
        replace(
            ExperimentEditor().model,
            variables=(VALUE,),
            series=(READING, Series("total", expression="sample + temp")),
            guards=(Guard("alarm", "total > 50"),),
            program=(RecordStep(id="point", series=("sample",)),),
        )
    )
    items: tuple[Role | Variable | Series, ...] = (
        *editor.model.roles,
        *editor.model.variables,
        *editor.model.series,
    )
    for original in items:
        assert editor.change_definition(original, None)
        assert editor.change_definition(original, replace(original, id="new"))
    assert not editor.can_undo()


@pytest.mark.parametrize("definition", [READING, ROLE, VALUE])
def test_duplicate_invalid_stale_and_locked_edits(definition: Role | Variable | Series) -> None:
    editor = ExperimentEditor()
    assert editor.change_definition(None, replace(definition, id="Not valid"))
    assert editor.change_definition(definition, None)
    assert editor.change_definition(None, definition) is None
    assert editor.change_definition(None, definition)
    assert editor.change_definition(definition, definition) is None
    for mode in (EditMode.LOCKED, EditMode.PARAMS_ONLY):
        editor.set_edit_mode(mode)
        assert editor.change_definition(definition, None)
        assert not editor.undo()
    editor.set_edit_mode(EditMode.FREE)
    assert editor.undo()
    assert not editor.document.modified


def test_variable_and_series_share_namespace_including_generated_defaults() -> None:
    editor = ExperimentEditor()
    assert editor.change_definition(None, Series("v", expression="0"))
    assert editor.change_definition(None, Variable("series_1")) is None
    assert editor.add_step(StepKind.RECORD)
    assert editor.static_issues() == ()
    assert editor.change_definition(None, Variable(editor.model.series[0].id))
    assert editor.change_definition(None, Series("bad", expression="unknown + 1"))
    assert editor.change_definition(None, Role("role"))
    assert editor.change_definition(None, Series("bad", source=SeriesSource("meter", "read", "")))
    assert editor.change_definition(None, Variable("bad", VariableType.INT, False))


@pytest.mark.parametrize("collection", ["series", "monitors"])
@pytest.mark.parametrize("extended", [False, True])
def test_extension_only_dirty_status_survives_save_then_undo(
    tmp_path: Path, collection: str, extended: bool
) -> None:
    codec = ExperimentCodec(importlib.import_module)
    files = Files(codec, "0.1.0.0")
    poll = Monitor("poll", SendSpec(role="meter", command="read"))
    model = replace(ExperimentEditor().model, series=(READING,), monitors=(poll,))
    tree = model.to_tree()
    nested = "source" if collection == "series" else "send"
    if extended:
        tree[collection][0][nested]["x-origin"] = "sensor"
    editor = ExperimentEditor(codec=codec, files=files, preserved_doc=codec.validate(tree))
    if collection == "series":
        assert editor.change_definition(READING, None) is None
        assert editor.change_definition(None, READING) is None
    else:
        assert editor.change_rule(poll, None) is None
        assert editor.change_rule(None, poll) is None
    assert editor.model == model
    assert editor.document.modified == extended
    assert editor.save(tmp_path / "new.json").ok
    assert not editor.document.modified
    assert editor.undo() and editor.undo()
    assert editor.merged_tree() == tree
    assert editor.document.modified == extended
    assert editor.redo() and editor.redo()
    assert not editor.document.modified
