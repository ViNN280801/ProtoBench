"""Builders for A3 program-file prompt banner and step tooltip markup probes."""

from __future__ import annotations

import importlib
from unittest.mock import patch
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from security.a3_widgets import markup_font_payload
from protobench.application.experiment_editor import ExperimentEditor
from protobench.infrastructure.formats import ExperimentCodec
from protobench.infrastructure.formats.files import Files
from protobench.presentation.areas.programs import ProgramsArea
from protobench.presentation.context import UiContext
from protobench.presentation.program_tab.panels import SessionChoice
from unit.test_w25_support import FakeClock, FakeHandle, FakeTimer

ROLE = "meter"


def program_tree(message: str) -> dict[str, Any]:
    return {
        "format": "protobench.experiment",
        "format_version": 1,
        "app": {"version": "0.1.0.0"},
        "id": "a3_prog",
        "name": "A3 prompt markup probe",
        "roles": [
            {
                "id": ROLE,
                "protocol": {"id": "meter_proto"},
                "response_timeout_ms": 500,
            }
        ],
        "series": [],
        "variables": [{"id": "wl", "type": "float", "initial": 540.0}],
        "program": [
            {
                "id": "p_msg",
                "kind": "prompt",
                "message": message,
                "mode": "confirm",
            },
            {"id": "p_log", "kind": "log", "message": message},
        ],
    }


def make_program_area(ctx: UiContext) -> ProgramsArea:
    codec = ExperimentCodec(importlib.import_module)
    files = Files(codec, "0.1.0.0")
    model = codec.validate(program_tree(markup_font_payload())).experiment
    clock = FakeClock(1_000_000_000)
    timer = FakeTimer(clock)
    handle = FakeHandle("sess-a3", auto_status=None, finish_on_cancel=True)
    return ProgramsArea(
        ctx,
        codec=codec,
        files=files,
        handles={"sess-a3": handle},
        bindings={ROLE: "sess-a3"},
        session_choices=[
            SessionChoice(
                session_id="sess-a3",
                title="A3 session",
                protocol_id="meter_proto",
                channel="TCP",
            )
        ],
        command_names=lambda _r, _c: ("wl",),
        command_ids=lambda _r: ("read",),
        clock=clock,
        timer=timer,
        editor=ExperimentEditor(model, codec=codec, files=files),
    )


def start_to_prompt(app: QApplication, area: ProgramsArea) -> None:
    with patch.object(QApplication, "alert", staticmethod(lambda *_a, **_k: None)):
        area.start_run()
        app.processEvents()


def prompt_step_tooltip(area: ProgramsArea) -> str:
    model = area.steps_model
    for row in range(model.rowCount()):
        index = model.index(row, 0)
        tip = model.data(index, int(Qt.ItemDataRole.ToolTipRole))
        if isinstance(tip, str) and "QZLEG7" in tip:
            return tip
    return ""


def close_area(app: QApplication, area: ProgramsArea) -> None:
    area.shutdown()
    area.close()
    area.deleteLater()
    app.processEvents()
