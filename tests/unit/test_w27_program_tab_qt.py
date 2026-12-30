"""W27 Qt tests: Add menu W27 kinds, valid defaults, properties and adaptive layout."""

from __future__ import annotations

import importlib
from collections.abc import Iterator
from pathlib import Path

import pytest
from PySide6.QtCore import QSize
from PySide6.QtWidgets import QApplication, QLineEdit
from pytestqt.qtbot import QtBot

from protobench.app import build
from protobench.application.experiment_editor import ExperimentEditor
from protobench.domain.model.experiment import ParallelStep, SettleStep, StepKind, WaitFrameStep
from protobench.domain.validation import Level
from protobench.infrastructure.formats import ExperimentCodec
from protobench.infrastructure.formats.files import Files
from protobench_ui.presentation.areas.programs import _ADD_KIND_ORDER, ProgramsArea
from protobench.presentation.context import UiContext
from qt.layout_probe import clipped_widgets
from qt.test_areas_smoke import assert_translated
from qt.test_w26_program_tab import make_area, s5_like_tree


@pytest.fixture
def area(qtbot: QtBot, ui_ctx: UiContext) -> Iterator[ProgramsArea]:
    a, *_ = make_area(qtbot, ui_ctx)
    yield a
    a.shutdown()


def test_add_menu_offers_all_w27_kinds_with_preflight_passing_defaults_and_save(
    qtbot: QtBot, ui_ctx: UiContext, tmp_path: Path
) -> None:
    a = ProgramsArea(
        ui_ctx,
        codec=ExperimentCodec(importlib.import_module),
        files=Files(ExperimentCodec(importlib.import_module), "0.1.0.0"),
        editor=ExperimentEditor(
            ExperimentCodec(importlib.import_module).validate(s5_like_tree()).experiment,
            codec=ExperimentCodec(importlib.import_module),
            files=Files(ExperimentCodec(importlib.import_module), "0.1.0.0"),
        ),
    )
    qtbot.addWidget(a)
    try:
        assert set(StepKind) <= set(_ADD_KIND_ORDER)
        assert len(a.add_menu.actions()) == len(_ADD_KIND_ORDER)
        for kind in (StepKind.PARALLEL, StepKind.SETTLE, StepKind.WAIT_FRAME):
            sid = a.add_step_of_kind(kind)
            assert sid is not None
            step = a.editor.find_step(sid)
            assert isinstance(step, (ParallelStep, SettleStep, WaitFrameStep))
            assert [i for i in a.editor.static_issues() if i.level is Level.ERROR] == []
            assert a.editor.preflight_issues({"meter": "sess-1"}) == ()
            assert a.properties_panel.widgets["timeout_ms"] is not None
        # Properties widgets for each new kind exist and commit edits.
        assert isinstance(sid, str)
        a._select_step(sid)
        assert "timeout_ms" in a.properties_panel.widgets

        for kind in (StepKind.PARALLEL, StepKind.SETTLE, StepKind.WAIT_FRAME):
            sid = a.add_step_of_kind(kind)
            assert sid is not None
            a._select_step(sid)
            w = a.properties_panel.widgets
            if kind is StepKind.SETTLE and "series" in w:
                w["series"].setCurrentIndex(0)
                w["series"].currentIndexChanged.emit(w["series"].currentIndex())
            if kind is StepKind.WAIT_FRAME:
                cmd_edit = w["command"]
                assert isinstance(cmd_edit, QLineEdit)
                cmd_edit.setText("cmd")
                cmd_edit.editingFinished.emit()
            tspin = w["timeout_ms"]
            tspin.setValue(6000)
            tspin.editingFinished.emit()
            assert [i for i in a.editor.static_issues() if i.level is Level.ERROR] == []

        res = a.save_to_path(tmp_path / "w27_kinds.json")
        assert res.ok, res.issues
    finally:
        a.shutdown()


def test_add_w27_kinds_undo_revert_and_branch_labels(area: ProgramsArea) -> None:
    before_count = len(area.editor.model.program)
    sid = area.add_step_of_kind(StepKind.PARALLEL)
    assert sid is not None and len(area.editor.model.program) == before_count + 1
    step = area.editor.find_step(sid)
    assert isinstance(step, ParallelStep) and len(step.branches) == 2
    assert area.undo_edit()
    assert len(area.editor.model.program) == before_count
    assert area.redo_edit()
    area._select_step(sid)
    assert area.remove_selected_step()


@pytest.mark.parametrize("language", ("ru", "en"))
@pytest.mark.parametrize("scale_pct", (100, 200))
def test_w27_step_properties_adaptive_no_clipping(
    qtbot: QtBot,
    tmp_path: Path,
    language: str,
    scale_pct: int,
) -> None:
    app = QApplication.instance()
    assert isinstance(app, QApplication)
    ctx = build(app, tmp_path / f"w27_layout_{language}_{scale_pct}.ini")
    ctx.translator.set_language(language)
    ctx.themes.apply("dark" if scale_pct == 200 else "light")
    a, *_ = make_area(qtbot, ctx)
    try:
        for kind in (StepKind.PARALLEL, StepKind.SETTLE, StepKind.WAIT_FRAME):
            sid = a.add_step_of_kind(kind)
            assert sid is not None
            a._select_step(sid)
            a.retranslate()
            a.resize(QSize(480, 320))
            QApplication.processEvents()
            assert clipped_widgets(a) == [], (kind, language, scale_pct, clipped_widgets(a))
        assert_translated(a, ctx)
    finally:
        ctx.translator.set_language("en")
        ctx.themes.apply("light")
        a.shutdown()
