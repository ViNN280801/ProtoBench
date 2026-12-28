"""Import paths for an instrument photo and its association with a saved profile."""

from dataclasses import replace
from pathlib import Path

import pytest
from PySide6.QtCore import QBuffer, QIODevice, QTimer
from PySide6.QtGui import QColor, QImage, QImageWriter
from PySide6.QtWidgets import QDialog, QFileDialog, QWidget
from pytestqt.qtbot import QtBot

from protobench.application.photometer_example import (
    photometer_connection_profile,
    upsert_example_profile,
)
from protobench.application.protocol_editor import LibraryEntry
from protobench.application.settings import app_keys
from protobench.presentation import messages
from protobench.presentation.connection import profile_photo as photos
from protobench.presentation.connection.channel_workspace import ReferenceCard
from protobench.presentation.connection.photo_editor import PhotoEditor
from protobench.presentation.context import UiContext
from protobench.presentation.main_window import MainWindow

pytestmark = pytest.mark.qt


def sample(fmt: bytes = b"png", side: int = 400) -> bytes:
    image = QImage(side, 240, QImage.Format.Format_RGBA8888)
    image.fill(QColor("tomato"))
    image.setText("Description", "camera annotation")
    buffer = QBuffer()
    assert buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    assert QImageWriter(buffer, fmt).write(image)
    return bytes(buffer.data().data())


@pytest.mark.parametrize("fmt", [b"png", b"jpeg", b"webp"])
def test_file_to_card_and_edit_again(
    ui_ctx: UiContext, qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fmt: bytes
) -> None:
    source = tmp_path / "photo"
    raw = sample(fmt)
    source.write_bytes(raw)
    parent = QWidget()
    qtbot.addWidget(parent)
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *args: (str(source), ""))

    def accept(dialog: PhotoEditor) -> int:
        QTimer.singleShot(0, dialog, dialog.apply_button.click)
        return QDialog.exec(dialog)

    monkeypatch.setattr(PhotoEditor, "exec", accept)
    monkeypatch.setattr(messages, "inform", lambda *args, **kwargs: pytest.fail("invalid photo"))
    result = photos.choose_photo(ui_ctx, parent)
    assert result
    assert result != raw and source.read_bytes() == raw
    source.unlink()
    assert b"camera annotation" not in result
    assert not photos.photo_pixmap(result, 50, 45).isNull()
    before = replace(photometer_connection_profile("Sensor", 5000), image_png=result)
    path = tmp_path / "export.json"
    ui_ctx.connection_files.export(path, before)
    assert ui_ctx.connection_files.read(path)[0] == before
    monkeypatch.setattr(PhotoEditor, "exec", lambda self: 0)
    assert photos.edit_photo(ui_ctx, parent, result) is None


def test_cancel_and_read_failure(
    ui_ctx: UiContext, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    parent = QWidget()
    qtbot.addWidget(parent)
    warnings: list[str] = []
    monkeypatch.setattr(messages, "inform", lambda *args, **kwargs: warnings.append(args[2]))
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *args: ("", ""))
    assert photos.choose_photo(ui_ctx, parent) is None and not warnings
    path = tmp_path / "broken.png"
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *args: (str(path), ""))
    assert photos.choose_photo(ui_ctx, parent) is None
    for bad in (b"", b"<svg/>", b"\x89PNG\r\n\x1a\n", sample(b"png", 17000)):
        path.write_bytes(bad)
        assert photos.choose_photo(ui_ctx, parent) is None
    assert len(warnings) == 5
    assert photos.photo_pixmap(None, 54, 32).isNull()
    assert photos.photo_pixmap(b"bad", 54, 32).isNull()


def test_session_card_follows_saved_photo(ui_ctx: UiContext, qtbot: QtBot) -> None:
    ui_ctx.settings.set(app_keys.CONFIRM_EXIT, False)
    files = ui_ctx.connection_files
    profile = photometer_connection_profile("Meter", 5012)
    png = photos.encode_photo(QImage.fromData(sample(b"png", 360)))
    saved, _ = upsert_example_profile(files, replace(profile, image_png=png))
    updated, _ = upsert_example_profile(files, photometer_connection_profile("Meter", 5001))
    assert updated.profile.image_png == saved.profile.image_png
    window = MainWindow(ui_ctx)
    qtbot.addWidget(window)
    window.use_desktop()
    window.show()
    desktop = window.desktop
    assert desktop is not None
    desktop.navigate("connection")
    panel = desktop.tab.panel
    library_image = sample(b"png", 80)
    panel.set_reference(LibraryEntry("meter", "1", "", "", preview_png=library_image), "Earlier", 5)
    card = panel.findChild(ReferenceCard, "reference_card")
    assert card and card.picture.isVisible() and card.summary.isVisible()
    panel.apply_draft(updated.profile.channel, updated)
    assert card.summary.isHidden()
    assert card and card.picture.isVisible() and card.name.text() == "Meter"
    panel.set_profiles([replace(updated, profile=replace(updated.profile, name="Renamed"))])
    assert card.name.text() == "Renamed"
    panel.set_profiles([replace(updated, profile=replace(updated.profile, image_png=None))])
    assert card.picture.isHidden() and card.summary.isHidden()
    panel.set_profiles([])
    assert card.picture.isVisible() and card.name.text() == "Earlier" and card.summary.isVisible()
    window.shutdown()
