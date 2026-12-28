"""User photos follow the same file and history operations as the profile."""

import json
from dataclasses import replace
from pathlib import Path

import pytest
from PySide6.QtCore import QBuffer, QIODevice
from PySide6.QtGui import QAction, QColor, QImage, QImageWriter
from PySide6.QtWidgets import QApplication
from pytestqt.qtbot import QtBot

from protobench.application.settings import app_keys
from protobench.domain.devices import ChannelKind
from protobench.presentation import messages
from protobench.presentation.areas import profiles_window as area
from protobench.presentation.context import UiContext
from protobench.presentation.main_window import MainWindow
from protobench.presentation.session_tab import SessionTab


def _photo(color: str) -> bytes:
    image = QImage(64, 48, QImage.Format.Format_RGBA8888)
    image.fill(QColor(color))
    buffer = QBuffer()
    assert buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    assert QImageWriter(buffer, b"png").write(image)
    return bytes(buffer.data().data())


@pytest.fixture
def owner(qtbot: QtBot, ui_ctx: UiContext) -> MainWindow:
    ui_ctx.settings.set(app_keys.CONFIRM_EXIT, False)
    window = MainWindow(ui_ctx)
    qtbot.addWidget(window)
    return window


def test_photo_actions_update_preview_and_use_dialog_history(
    owner: MainWindow, monkeypatch: pytest.MonkeyPatch
) -> None:
    tab = owner.tabs.currentWidget()
    assert isinstance(tab, SessionTab)
    tab.panel.set_kind(ChannelKind.TCP_CLIENT)
    first = _photo("red")
    second = _photo("blue")
    edited = _photo("green")
    choices = iter((None, first, second))
    confirmations = iter((1, 0))
    monkeypatch.setattr(area, "choose_photo", lambda *_: next(choices))
    monkeypatch.setattr(messages, "ask", lambda *args, **kwargs: next(confirmations))

    def manage(dialog: area.ProfilesWindow) -> int:
        buttons = dialog.buttons
        assert not buttons["photo"].isEnabled()
        monkeypatch.setattr(dialog, "ask_name", lambda _: "Probe")
        buttons["new"].click()
        assert buttons["photo"].isEnabled() and not buttons["photo_edit"].isEnabled()
        previous = list(dialog.backups)
        buttons["photo"].click()
        assert dialog.backups == previous
        dialog.search.setText("rob")
        buttons["photo"].click()
        assert dialog.search.text() == "rob"
        assert dialog.photo_preview.pixmap().toImage().pixelColor(1, 1) == QColor("red")
        item = dialog.profiles.item(0)
        assert item.icon().pixmap(32, 24).toImage().pixelColor(1, 1) == QColor("red")
        assert buttons["photo_edit"].isEnabled()
        buttons["photo"].click()
        assert dialog.entries[0].profile.image_png == second
        monkeypatch.setattr(area, "edit_photo", lambda *_: None)
        buttons["photo_edit"].click()
        assert dialog.entries[0].profile.image_png == second

        def crop(ctx: UiContext, parent: object, source: bytes) -> bytes:
            assert ctx is owner.ctx and parent is dialog and source == second
            return edited

        monkeypatch.setattr(area, "edit_photo", crop)
        buttons["photo_edit"].click()
        assert dialog.entries[0].profile.image_png == edited
        tab.panel.net_port.setValue(5321)
        buttons["save"].click()
        assert dialog.entries[0].profile.image_png == edited
        buttons["photo_remove"].click()
        assert dialog.entries[0].profile.image_png == edited
        buttons["photo_remove"].click()
        assert not any(e.profile.image_png for e in dialog.entries)
        assert not buttons["photo_remove"].isEnabled()
        undo = dialog.findChild(QAction, "window_edit_undo")
        redo = dialog.findChild(QAction, "window_edit_redo")
        assert undo and redo
        undo.trigger()
        assert tab.panel.saved and tab.panel.saved.profile.image_png == edited
        assert dialog.photo_preview.pixmap().toImage().pixelColor(1, 1) == QColor("green")
        redo.trigger()
        assert not any(e.profile.image_png for e in dialog.entries)
        assert not buttons["photo_edit"].isEnabled()
        return 0

    monkeypatch.setattr(area.ProfilesWindow, "exec", manage)
    owner.open_profiles()


def test_photo_copy_and_transfer(
    owner: MainWindow, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    tab = owner.tabs.currentWidget()
    assert isinstance(tab, SessionTab)
    tab.panel.set_kind(ChannelKind.TCP_CLIENT)
    dialog = area.ProfilesWindow(owner.ctx, owner, panel=tab.panel)
    qtbot.addWidget(dialog)
    names = iter(("A", "B", "C"))
    image = _photo("green")
    path = tmp_path / "transfer.json"
    monkeypatch.setattr(dialog, "ask_name", lambda _: next(names))
    monkeypatch.setattr(area, "choose_photo", lambda *_: image)
    monkeypatch.setattr(area, "choose_json", lambda *_: path)
    for action in ("new", "photo", "duplicate", "export", "import"):
        dialog.buttons[action].click()
    assert [e.profile.name for e in dialog.entries] == ["A", "B", "C"]
    assert all(e.profile.image_png == image for e in dialog.entries)
    entry = dialog.entries[0]
    files = owner.ctx.connection_files
    files.change(entry.path, entry.profile, replace(entry.profile, image_png=None))
    dialog.profiles.setCurrentRow(0)
    monkeypatch.setattr(area, "choose_photo", lambda *_: _photo("red"))
    dialog.buttons["photo"].click()
    assert dialog.notice.text() == owner.ctx.t("connection_profiles.write_conflict")
    assert files.read(entry.path)[0].image_png is None


def test_photo_card_adapts_to_selection_and_language(
    owner: MainWindow, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    tab = owner.tabs.currentWidget()
    assert isinstance(tab, SessionTab)
    tab.panel.set_kind(ChannelKind.TCP_CLIENT)
    dialog = area.ProfilesWindow(owner.ctx, owner, panel=tab.panel)
    qtbot.addWidget(dialog)
    monkeypatch.setattr(dialog, "ask_name", lambda _: "Probe")
    monkeypatch.setattr(area, "choose_photo", lambda *_: _photo("blue"))
    dialog.buttons["new"].click()
    dialog.buttons["photo"].click()
    owner.ctx.themes.apply("lagoon")
    dialog.show()
    for language in ("ru", "en"):
        owner.ctx.translator.set_language(language)
        dialog.resize(960, 600)
        QApplication.processEvents()
        assert dialog.width() <= 960 and dialog.height() <= 600
        assert dialog.buttons["photo"].text() == owner.ctx.t("profile_card.replace")
        for key in ("photo", "photo_edit", "photo_remove"):
            button = dialog.buttons[key]
            assert button.isVisible() and button.width() >= button.minimumSizeHint().width()
        dialog.search.setText("absent")
        assert not dialog.buttons["photo"].isEnabled()
        assert dialog.photo_preview.pixmap().isNull()
        dialog.search.clear()
        assert dialog.buttons["photo_edit"].isEnabled()
        assert not dialog.photo_preview.pixmap().isNull()


def test_changing_photo_keeps_filter_selection_and_protocol_export_choice(
    owner: MainWindow, qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tab = owner.tabs.currentWidget()
    assert isinstance(tab, SessionTab)
    tab.panel.set_kind(ChannelKind.TCP_CLIENT)
    dialog = area.ProfilesWindow(owner.ctx, owner, panel=tab.panel)
    qtbot.addWidget(dialog)
    names = iter(("Meter A", "Meter B"))
    monkeypatch.setattr(dialog, "ask_name", lambda _: next(names))
    photo = _photo("red")
    monkeypatch.setattr(area, "choose_photo", lambda *_: photo)
    path = tmp_path / "transfer.json"
    path.write_text(
        json.dumps(
            {
                "format": "protobench.protocol",
                "format_version": 1,
                "app": {"version": owner.ctx.version},
                "commands": [{"id": "read"}],
            }
        )
    )
    monkeypatch.setattr(area, "choose_json", lambda *_: path)
    for key in ("new", "new", "attach"):
        dialog.buttons[key].click()
    dialog.search.setText("Meter")
    dialog.profiles.setCurrentRow(1)
    assert dialog.include.isChecked()
    dialog.include.setChecked(False)
    dialog.buttons["photo"].click()
    assert dialog.entries[1].profile.image_png == photo
    assert dialog.profiles.currentRow() == 1 and dialog.search.text() == "Meter"
    assert not dialog.include.isChecked()
    dialog.buttons["export"].click()
    data = json.loads(path.read_bytes())
    assert "protocol" not in data and "image_png" in data and data["name"] == "Meter B"
