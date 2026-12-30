"""A program tab can gain or lose desktop file services without losing its edits."""

from collections.abc import Callable
from pathlib import Path
from typing import assert_type

import pytest
from pytestqt.qtbot import QtBot

from protobench.application.experiment_editor import FilesPort, ProgramCodecPort
from protobench.application.photometer_example import photometer_program_model
from protobench.presentation.areas.programs import ProgramsArea
from protobench.presentation.context import UiContext

pytestmark = pytest.mark.qt


def test_program_file_ports_are_optional_and_can_be_reattached(
    qtbot: QtBot, ui_ctx: UiContext, tmp_path: Path
) -> None:
    factory = assert_type(ui_ctx.experiment_codec_factory, Callable[[], ProgramCodecPort] | None)
    files = assert_type(ui_ctx.experiment_files, FilesPort | None)
    assert factory is not None and files is not None
    codec = factory()
    model = photometer_program_model("Example", ui_ctx.version)
    doc = codec.from_model(model)
    decoded = codec.decode(codec.encode(doc), "json")
    assert decoded.experiment == model
    path = tmp_path / "program.json"
    files.save(decoded, path)

    area = ProgramsArea(ui_ctx, codec=codec)
    qtbot.addWidget(area)
    editor = area.editor
    assert not area.open_from_path(path, discard=True)
    assert area.editor is editor and editor.save(path).needs_services
    area.set_file_services(None, files)
    assert not area.open_from_path(path, discard=True)
    assert area.editor is editor and editor.save(path).needs_services

    area.set_file_services(codec, files)
    assert area.open_from_path(path, discard=True)
    assert area.editor.model == model
    area.set_file_services(None, None)
    assert area.editor.save().needs_services
    assert area.editor.model == files.read(path).experiment
